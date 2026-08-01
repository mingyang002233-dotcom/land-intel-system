#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Query HousePro candidates for one land_master row using:

surname + compact 5-char masked ID + address fallback cascade.

Read-only:
- Layer 1: data/database/land_master.db
- Layer 2: database/housepro_active_v2.db

Cascade:
1. exactish full address
2. same city/district + road + doorplate
3. same city/district + road
4. same city/district
5. surname + masked ID only
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from collections import defaultdict
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
HOUSEPRO_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
COMPACT_MASK = re.compile(r"^[A-Z]\d{4}$")
LEVELS = ["exactish", "road_doorplate", "road", "admin", "base"]
LEVEL_LABELS = {
    "exactish": "完整/近似地址",
    "road_doorplate": "同區 + 路名 + 門牌",
    "road": "同區 + 路名/巷弄",
    "admin": "縣市 + 區域",
    "base": "只用姓氏 + 五碼",
}


def connect_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"[ERROR] DB not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def compact_text(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　]", "", text)


def visible_name(value: str | None) -> str:
    return compact_text(value).replace("＊", "").replace("○", "").replace("*", "")


def surname(value: str | None) -> str:
    return visible_name(value)[:1]


def mask_like(mask: str | None) -> str:
    text = compact_text(mask).upper()
    if not COMPACT_MASK.match(text):
        raise SystemExit(f"[ERROR] unsupported compact mask: {mask}")
    return f"{text[:4]}_____{text[-1]}"


def display_id(value: str | None, show_full: bool) -> str:
    text = compact_text(value).upper()
    if show_full:
        return text or "-"
    if re.match(r"^[A-Z]\d{9}$", text):
        return f"{text[:4]}***{text[-2:]}"
    return text or "-"


def admin_tokens(address: str | None) -> tuple[str, str]:
    text = compact_text(address)
    city_m = re.search(r"(.{2,3}[市縣])", text)
    rest = text[city_m.end():] if city_m else text
    district_m = re.search(r"(.{1,4}[區鄉鎮市])", rest)
    return city_m.group(1) if city_m else "", district_m.group(1) if district_m else ""


def road_tokens(address: str | None) -> list[str]:
    text = compact_text(address)
    city, district = admin_tokens(text)
    if city:
        text = text.replace(city, "", 1)
    if district:
        text = text.replace(district, "", 1)
    text = re.sub(r"^.*?[里村]\d*鄰?", "", text)
    text = re.sub(r"^.*?鄰", "", text)
    tokens: list[str] = []
    road_m = re.search(r"([^0-9]{1,12}(?:大道|路|街)(?:[一二三四五六七八九十]+段)?)", text)
    road = road_m.group(1) if road_m else ""
    if road:
        tokens.append(road)
        base = re.sub(r"[一二三四五六七八九十]+段$", "", road)
        if base and base != road:
            tokens.append(base)
    lane_m = re.search(r"([0-9]+巷)", text)
    alley_m = re.search(r"([0-9]+弄)", text)
    if road and lane_m:
        tokens.insert(0, road + lane_m.group(1))
    if road and lane_m and alley_m:
        tokens.insert(0, road + lane_m.group(1) + alley_m.group(1))
    if lane_m:
        tokens.append(lane_m.group(1))
    if alley_m:
        tokens.append(alley_m.group(1))
    tokens = [token for token in tokens if len(token) >= 2]
    tokens = list(dict.fromkeys(tokens))
    return tokens


def doorplate_token(address: str | None) -> str:
    text = compact_text(address)
    m = re.search(r"([0-9]+(?:之[0-9]+)?號)", text)
    return m.group(1) if m else ""


def fetch_master(conn: sqlite3.Connection, land_master_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT id, city, district, section_raw, sub_section, land_no_raw,
               owner_name, owner_id_masked, owner_id_full, address
        FROM land_master_active
        WHERE id = ?
        """,
        (land_master_id,),
    ).fetchone()
    if not row:
        raise SystemExit(f"[ERROR] active land_master row not found: {land_master_id}")
    return row


def fetch_candidates(conn: sqlite3.Connection, master: sqlite3.Row, limit: int) -> list[sqlite3.Row]:
    s = surname(master["owner_name"])
    if not s:
        return []
    rows = conn.execute(
        """
        SELECT person_key, id_no, name, name_norm, best_source_tier, source_count
        FROM active_people
        WHERE id_no LIKE ?
          AND name_norm LIKE ?
          AND name_norm NOT IN ('', '(空白)', '空白', '無', '未知')
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT ?
        """,
        (mask_like(master["owner_id_masked"]), f"{s}%", limit),
    ).fetchall()
    return rows


def fetch_contacts(conn: sqlite3.Connection, id_nos: list[str]) -> dict[str, list[sqlite3.Row]]:
    if not id_nos:
        return {}
    ph = ",".join("?" for _ in id_nos)
    rows = conn.execute(
        f"""
        SELECT id_no, kind, value
        FROM active_contact_methods
        WHERE id_no IN ({ph})
        ORDER BY id_no,
          CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
          value
        """,
        tuple(id_nos),
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    seen = set()
    for row in rows:
        key = (row["id_no"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        grouped[row["id_no"]].append(row)
    return grouped


def contact_values(contacts: list[sqlite3.Row], kind: str) -> list[str]:
    return [row["value"] for row in contacts if row["kind"] == kind and row["value"]]


def match_levels(master: sqlite3.Row, contacts: list[sqlite3.Row]) -> dict[str, str]:
    master_addr = compact_text(master["address"])
    m_city, m_dist = admin_tokens(master_addr)
    m_roads = road_tokens(master_addr)
    m_door = doorplate_token(master_addr)
    matches = {"base": "-"}
    for raw_addr in contact_values(contacts, "address"):
        addr = compact_text(raw_addr)
        c_city, c_dist = admin_tokens(addr)
        same_admin = bool(m_city and m_dist and m_city == c_city and m_dist == c_dist)
        road_hit = bool(same_admin and m_roads and any(token in addr for token in m_roads))
        door_hit = bool(road_hit and m_door and m_door in addr)
        if master_addr and (master_addr == addr or master_addr in addr or addr in master_addr):
            matches.setdefault("exactish", raw_addr)
        if door_hit:
            matches.setdefault("road_doorplate", raw_addr)
        if road_hit:
            matches.setdefault("road", raw_addr)
        if same_admin:
            matches.setdefault("admin", raw_addr)
    return matches


def summarize_contacts(contacts: list[sqlite3.Row]) -> str:
    chunks = []
    for label, kind in (("手機", "mobile"), ("電話", "phone"), ("地址", "address")):
        values = contact_values(contacts, kind)
        if values:
            chunks.append(f"{label}:{'、'.join(values[:2])}")
    return " | ".join(chunks) if chunks else "-"


def query(land_master_id: int, candidate_limit: int, show_full_id: bool) -> str:
    with connect_ro(LAND_MASTER_DB) as lm, connect_ro(HOUSEPRO_DB) as hp:
        master = fetch_master(lm, land_master_id)
        candidates = fetch_candidates(hp, master, candidate_limit)
        contact_map = fetch_contacts(hp, [row["id_no"] for row in candidates])

        buckets: dict[str, list[tuple[sqlite3.Row, list[sqlite3.Row], str]]] = {level: [] for level in LEVELS}
        for row in candidates:
            contacts = contact_map.get(row["id_no"], [])
            matches = match_levels(master, contacts)
            for level, addr in matches.items():
                buckets[level].append((row, contacts, addr if addr != "-" else ""))

        selected_level = next((level for level in LEVELS if buckets[level]), "base")
        selected = buckets[selected_level]

        master_addr = compact_text(master["address"])
        city, district = admin_tokens(master_addr)
        roads = road_tokens(master_addr)
        door = doorplate_token(master_addr)
        lines = [
            "身分證比對查詢（只讀）",
            "=" * 28,
            f"主清冊ID：{master['id']}",
            f"地主：{master['owner_name']}  五碼：{master['owner_id_masked']} -> {mask_like(master['owner_id_masked'])}",
            f"土地：{master['city'] or ''}{master['district'] or ''} {master['section_raw'] or ''} {master['land_no_raw'] or ''}",
            f"地址：{master['address'] or '-'}",
            f"地址拆解：縣市={city or '-'}，區域={district or '-'}，路名={','.join(roads) or '-'}，門牌={door or '-'}",
            "",
            "各層候選人數：",
        ]
        for level in LEVELS:
            lines.append(f"- {LEVEL_LABELS[level]}：{len(buckets[level])}")
        lines.extend(
            [
                "",
                f"採用層級：{LEVEL_LABELS[selected_level]}",
                f"候選人數：{len(selected)}",
            ]
        )
        for idx, (row, contacts, matched_addr) in enumerate(selected[:30], 1):
            lines.append(
                f"{idx}. {row['name']} {display_id(row['id_no'], show_full_id)}"
                f"｜matched_addr:{matched_addr or '-'}"
            )
            lines.append(f"   {summarize_contacts(contacts)}")
        if len(selected) > 30:
            lines.append(f"... 另 {len(selected) - 30} 人未列出")
        lines.append("")
        lines.append("安全規則：本查詢不寫回主清冊；候選身分證需再做官方/人工驗證。")
        return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only masked ID identity query")
    parser.add_argument("--land-master-id", "--id", type=int, required=True, help="land_master_active.id")
    parser.add_argument("--candidate-limit", type=int, default=500, help="surname+mask candidate pool limit")
    parser.add_argument("--show-full-id", action="store_true", help="display full HousePro candidate IDs for official/manual verification")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print(query(args.land_master_id, args.candidate_limit, args.show_full_id))


if __name__ == "__main__":
    main()
