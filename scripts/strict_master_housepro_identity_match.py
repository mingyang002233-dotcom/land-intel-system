#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Strict identity match between land_master_active and HousePro active v2.

Designed for high-confidence candidates only:
- surname + compact 5-char masked ID or full ID must match
- candidate must have a strong address match against land_master/transcript address:
  exactish OR same city/district + road token + doorplate
- reverse lookup from land_master/transcript address must find the candidate,
  same surname+ID-mask person, or a relationship edge to that address group

By default this is read-only. With --apply, strict results are written to
land_master_enrichment, not to the frozen/raw land_master fields.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
HOUSEPRO_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
HOUSEPRO_ADDRESS_SEARCH_DB = PROJECT_ROOT / "database" / "housepro_address_search.db"
HOUSEPRO_IDENTITY_SEARCH_DB = PROJECT_ROOT / "database" / "housepro_identity_search.db"
HOUSEPRO_DERIVED_INTEL_DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
COMPACT_MASK = re.compile(r"^[A-Z]\d{4}$")
FULL_ID = re.compile(r"^[A-Z]\d{9}$")
SOURCE = "strict_sql_identity_match"


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def connect_ro_optional(path: Path) -> sqlite3.Connection | None:
    if not path.exists() or path.stat().st_size == 0:
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone())


def compact_text(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def visible_name(value: str | None) -> str:
    return compact_text(value).replace("＊", "").replace("○", "").replace("*", "")


def surname(value: str | None) -> str:
    return visible_name(value)[:1]


def normalized_full_id(value: str | None) -> str:
    text = compact_text(value).upper()
    return text if FULL_ID.match(text) else ""


def mask_like(mask: str | None) -> str:
    text = compact_text(mask).upper()
    if COMPACT_MASK.match(text):
        return f"{text[:4]}_____{text[-1]}"
    full = normalized_full_id(mask)
    if full:
        return full
    return ""


def id_matches(master: sqlite3.Row, candidate_id: str) -> bool:
    candidate_id = compact_text(candidate_id).upper()
    full = normalized_full_id(master["owner_id_full"])
    if full:
        return candidate_id == full
    like = mask_like(master["owner_id_masked"]) or mask_like(master["owner_id_full"])
    if not like:
        return False
    return sqlite_like(candidate_id, like)


def sqlite_like(value: str, pattern: str) -> bool:
    regex = "^" + re.escape(pattern).replace("%", ".*").replace("_", ".") + "$"
    return bool(re.match(regex, value))


def display_id(value: str | None, show_full: bool) -> str:
    text = compact_text(value).upper()
    if show_full:
        return text or "-"
    if FULL_ID.match(text):
        return f"{text[:4]}***{text[-2:]}"
    return text or "-"


def admin_tokens(address: str | None) -> tuple[str, str]:
    text = compact_text(address)
    city_m = re.search(r"(.{2,3}[市縣])", text)
    rest = text[city_m.end():] if city_m else text
    district_m = re.search(r"(.{1,4}[區鄉鎮市])", rest)
    return city_m.group(1) if city_m else "", district_m.group(1) if district_m else ""


def strip_admin(address: str | None) -> str:
    text = compact_text(address)
    city, district = admin_tokens(text)
    if city:
        text = text.replace(city, "", 1)
    if district:
        text = text.replace(district, "", 1)
    text = re.sub(r"^.*?[里村]\d*鄰?", "", text)
    text = re.sub(r"^.*?鄰", "", text)
    return text


def strip_aux_locality_prefix(text: str) -> str:
    """Remove locality labels before the real road, e.g. 工二區工六路 -> 工六路."""
    text = compact_text(text)
    text = re.sub(r"^(?:[^0-9]*?工業區|工[一二三四五六七八九十0-9]+區)(?=[^0-9]*(?:大道|路|街))", "", text)
    return text


def road_tokens(address: str | None) -> list[str]:
    text = strip_aux_locality_prefix(strip_admin(address))
    tokens: list[str] = []
    road_matches = re.findall(r"([^0-9巷弄號]{1,12}(?:大道|路|街)(?:[一二三四五六七八九十]+段)?)", text)
    road = road_matches[-1] if road_matches else ""
    road = strip_aux_locality_prefix(road)
    lane_m = re.search(r"([0-9]+巷)", text)
    alley_m = re.search(r"([0-9]+弄)", text)
    if road and lane_m and alley_m:
        tokens.append(road + lane_m.group(1) + alley_m.group(1))
    if road and lane_m:
        tokens.append(road + lane_m.group(1))
    if road:
        tokens.append(road)
        base = re.sub(r"[一二三四五六七八九十]+段$", "", road)
        if base and base != road:
            tokens.append(base)
    return list(dict.fromkeys([token for token in tokens if len(token) >= 2]))


def doorplate(address: str | None) -> str:
    text = compact_text(address)
    m = re.search(r"([0-9]+(?:之[0-9]+)?號)", text)
    return m.group(1) if m else ""


def strong_address_match(master_addr: str | None, candidate_addr: str | None) -> tuple[bool, str]:
    master_addr_c = compact_text(master_addr)
    candidate_addr_c = compact_text(candidate_addr)
    if not master_addr_c or not candidate_addr_c:
        return False, "no_address"
    if master_addr_c == candidate_addr_c or master_addr_c in candidate_addr_c or candidate_addr_c in master_addr_c:
        return True, "exactish"
    m_city, m_dist = admin_tokens(master_addr_c)
    c_city, c_dist = admin_tokens(candidate_addr_c)
    if not (m_city and m_dist and m_city == c_city and m_dist == c_dist):
        return False, "admin_miss"
    roads = road_tokens(master_addr_c)
    required_road = roads[0] if roads else ""
    road_hit = bool(required_road and required_road in candidate_addr_c)
    if not road_hit:
        return False, "road_miss"
    m_door = doorplate(master_addr_c)
    if m_door and m_door in candidate_addr_c:
        return True, "road_doorplate"
    return False, "road_only"


def fetch_master_rows(conn: sqlite3.Connection, ids: list[int], limit: int) -> list[sqlite3.Row]:
    base_sql = """
        SELECT id, city, district, section_raw, sub_section, land_no_raw,
               owner_name, owner_id_masked, owner_id_full, address
        FROM land_master_active
        WHERE address IS NOT NULL
          AND trim(address) <> ''
          AND owner_name IS NOT NULL
          AND (
            owner_id_masked GLOB '[A-Z][0-9][0-9][0-9][0-9]'
            OR owner_id_full GLOB '[A-Z][0-9][0-9][0-9][0-9]'
            OR owner_id_full GLOB '[A-Z][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
          )
    """
    if ids:
        ph = ",".join("?" for _ in ids)
        return conn.execute(base_sql + f" AND id IN ({ph}) ORDER BY id", tuple(ids)).fetchall()
    return conn.execute(base_sql + " ORDER BY id LIMIT ?", (limit,)).fetchall()


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
            (name,),
        ).fetchone()
    )


def fetch_active_enrichment_ids(conn: sqlite3.Connection, land_master_id: int) -> set[str]:
    if not table_exists(conn, "land_master_enrichment"):
        return set()
    rows = conn.execute(
        """
        SELECT candidate_id_full, enriched_id_full
        FROM land_master_enrichment
        WHERE land_master_id = ?
          AND source = ?
          AND status = 'active'
        """,
        (land_master_id, SOURCE),
    ).fetchall()
    ids: set[str] = set()
    for row in rows:
        for value in (row["candidate_id_full"], row["enriched_id_full"]):
            full = normalized_full_id(value)
            if full:
                ids.add(full)
    return ids


def fetch_candidates(hp: sqlite3.Connection, master: sqlite3.Row, candidate_limit: int) -> list[sqlite3.Row]:
    s = surname(master["owner_name"])
    full = normalized_full_id(master["owner_id_full"])
    if full:
        rows = hp.execute(
            """
            SELECT person_key, id_no, name, name_norm, best_source_tier, source_count
            FROM active_people
            WHERE id_no = ?
            LIMIT 1
            """,
            (full,),
        ).fetchall()
        return rows
    like = mask_like(master["owner_id_masked"])
    if not (s and like):
        return []
    return hp.execute(
        """
        SELECT person_key, id_no, name, name_norm, best_source_tier, source_count
        FROM active_people
        WHERE id_no LIKE ?
          AND name_norm LIKE ?
          AND name_norm NOT IN ('', '(空白)', '空白', '無', '未知')
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT ?
        """,
        (like, f"{s}%", candidate_limit),
    ).fetchall()


def fetch_candidates_fast(
    hp: sqlite3.Connection,
    identity_search: sqlite3.Connection | None,
    master: sqlite3.Row,
    candidate_limit: int,
) -> list[sqlite3.Row | dict[str, object]]:
    full = normalized_full_id(master["owner_id_full"])
    if full:
        return fetch_candidates(hp, master, candidate_limit)
    s = surname(master["owner_name"])
    compact = compact_text(master["owner_id_masked"]).upper()
    if identity_search is None or not (s and COMPACT_MASK.match(compact)):
        return fetch_candidates(hp, master, candidate_limit)
    rows = identity_search.execute(
        """
        SELECT id_no, name, name_norm, best_source_tier, source_count
        FROM identity_search
        WHERE compact_id = ?
          AND surname = ?
        ORDER BY best_source_tier, source_count DESC, id_no
        LIMIT ?
        """,
        (compact, s, candidate_limit),
    ).fetchall()
    return rows


def compact_id_for_master(master: sqlite3.Row) -> str:
    full = normalized_full_id(master["owner_id_full"])
    if full:
        return f"{full[:4]}{full[-1]}"
    compact = compact_text(master["owner_id_masked"]).upper()
    if not COMPACT_MASK.match(compact):
        compact = compact_text(master["owner_id_full"]).upper()
    return compact if COMPACT_MASK.match(compact) else ""


def row_id_set(rows: list[sqlite3.Row | dict[str, object]]) -> set[str]:
    return {str(row["id_no"]) for row in rows if row["id_no"]}


def fetch_contacts(hp: sqlite3.Connection, id_nos: list[str]) -> dict[str, dict[str, list[str]]]:
    if not id_nos:
        return {}
    ph = ",".join("?" for _ in id_nos)
    rows = hp.execute(
        f"""
        SELECT id_no, kind, value
        FROM active_contact_methods
        WHERE id_no IN ({ph})
        ORDER BY id_no, kind, value
        """,
        tuple(id_nos),
    ).fetchall()
    grouped: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    seen = set()
    for row in rows:
        key = (row["id_no"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        grouped[row["id_no"]][row["kind"]].append(row["value"])
    return grouped


def fetch_people_by_ids(hp: sqlite3.Connection, id_nos: list[str]) -> dict[str, sqlite3.Row]:
    if not id_nos:
        return {}
    ph = ",".join("?" for _ in id_nos)
    rows = hp.execute(
        f"""
        SELECT id_no, name, name_norm, best_source_tier, source_count
        FROM active_people
        WHERE id_no IN ({ph})
        """,
        tuple(id_nos),
    ).fetchall()
    return {row["id_no"]: row for row in rows}


def address_search_people(
    hp: sqlite3.Connection,
    search: sqlite3.Connection,
    master_addr: str | None,
    limit: int,
) -> list[dict[str, object]]:
    city, district = admin_tokens(master_addr)
    roads = road_tokens(master_addr)
    m_door = doorplate(master_addr)
    if not (city and district and roads and m_door):
        return []
    rows = search.execute(
        """
        SELECT id_no, address, address_norm, contact_method_id
        FROM address_search
        WHERE city = ?
          AND district = ?
          AND doorplate = ?
        ORDER BY contact_method_id
        LIMIT ?
        """,
        (city, district, m_door, max(limit * 10, 200)),
    ).fetchall()
    matches = []
    seen = set()
    for row in rows:
        addr = row["address_norm"] or compact_text(row["address"])
        if not any(token in addr for token in roads):
            continue
        if row["id_no"] in seen:
            continue
        seen.add(row["id_no"])
        matches.append(row)
        if len(matches) >= limit:
            break
    people = fetch_people_by_ids(hp, [row["id_no"] for row in matches])
    hydrated: list[dict[str, object]] = []
    for row in matches:
        person = people.get(row["id_no"])
        hydrated.append(
            {
                "id_no": row["id_no"],
                "name": person["name"] if person else "",
                "name_norm": person["name_norm"] if person else "",
                "address": row["address"],
            }
        )
    return hydrated


def reverse_address_people(
    hp: sqlite3.Connection,
    master_addr: str | None,
    limit: int,
    address_search: sqlite3.Connection | None = None,
) -> list[sqlite3.Row | dict[str, object]]:
    if address_search is not None:
        rows = address_search_people(hp, address_search, master_addr, limit)
        if rows:
            return rows
    city, district = admin_tokens(master_addr)
    roads = road_tokens(master_addr)
    m_door = doorplate(master_addr)
    if not (city and district and roads and m_door):
        return []
    rows_by_id: dict[str, sqlite3.Row] = {}
    per_token_limit = max(limit, 50)
    for road in roads:
        rows = hp.execute(
            """
            SELECT DISTINCT p.id_no, p.name, p.name_norm, c.value AS address
            FROM active_contact_methods c
            JOIN active_people p ON p.id_no = c.id_no
            WHERE c.kind = 'address'
              AND replace(c.value, '臺', '台') LIKE ?
              AND replace(c.value, '臺', '台') LIKE ?
              AND replace(c.value, '臺', '台') LIKE ?
              AND replace(c.value, '臺', '台') LIKE ?
            ORDER BY p.best_source_tier, p.source_count DESC, p.person_key
            LIMIT ?
            """,
            (f"%{city}%", f"%{district}%", f"%{road}%", f"%{m_door}%", per_token_limit),
        ).fetchall()
        for row in rows:
            rows_by_id.setdefault(row["id_no"], row)
        if len(rows_by_id) >= limit:
            break
    return list(rows_by_id.values())[:limit]


def relationship_hits(hp: sqlite3.Connection, candidate_id: str, address_ids: list[str]) -> list[str]:
    if not address_ids:
        return []
    ph = ",".join("?" for _ in address_ids)
    rows = hp.execute(
        f"""
        SELECT person_id_no, related_id_no, related_name, relation_type
        FROM active_relationship_edges
        WHERE person_id_no = ? AND related_id_no IN ({ph})
        UNION ALL
        SELECT related_id_no AS person_id_no, person_id_no AS related_id_no, related_name, relation_type
        FROM active_relationship_edges
        WHERE related_id_no = ? AND person_id_no IN ({ph})
        """,
        tuple([candidate_id] + address_ids + [candidate_id] + address_ids),
    ).fetchall()
    return [
        f"{row['relation_type'] or '關係'}->{row['related_id_no'] or ''}{row['related_name'] or ''}"
        for row in rows
    ]


def relationship_hits_derived(
    derived: sqlite3.Connection | None,
    candidate_id: str,
    address_ids: list[str],
) -> list[str]:
    if derived is None or not address_ids:
        return []
    ph = ",".join("?" for _ in address_ids)
    params = tuple([candidate_id] + address_ids + [candidate_id] + address_ids)
    rows = []
    rows.extend(
        derived.execute(
            f"""
            SELECT 'spouse' AS rel, spouse_id_no AS related_id, spouse_name AS related_name, confidence
            FROM spouse_edges
            WHERE person_id_no = ? AND spouse_id_no IN ({ph})
            UNION ALL
            SELECT 'spouse' AS rel, person_id_no AS related_id, person_name AS related_name, confidence
            FROM spouse_edges
            WHERE spouse_id_no = ? AND person_id_no IN ({ph})
            """,
            params,
        ).fetchall()
    )
    rows.extend(
        derived.execute(
            f"""
            SELECT 'parent_child' AS rel, parent_id_no AS related_id, parent_name AS related_name, confidence
            FROM parent_child_edges
            WHERE child_id_no = ? AND parent_id_no IN ({ph})
            UNION ALL
            SELECT 'parent_child' AS rel, child_id_no AS related_id, child_name AS related_name, confidence
            FROM parent_child_edges
            WHERE parent_id_no = ? AND child_id_no IN ({ph})
            """,
            params,
        ).fetchall()
    )
    rows.extend(
        derived.execute(
            f"""
            SELECT household_role AS rel, related_id_no AS related_id, related_name AS related_name, confidence
            FROM household_edges
            WHERE person_id_no = ? AND related_id_no IN ({ph})
            UNION ALL
            SELECT household_role AS rel, person_id_no AS related_id, person_name AS related_name, confidence
            FROM household_edges
            WHERE related_id_no = ? AND person_id_no IN ({ph})
            """,
            params,
        ).fetchall()
    )
    return [
        f"derived:{row['rel'] or '關係'}->{row['related_id'] or ''}{row['related_name'] or ''}"
        for row in rows
    ]


def evaluate_master(
    hp: sqlite3.Connection,
    master: sqlite3.Row,
    candidate_limit: int,
    reverse_limit: int,
    address_search: sqlite3.Connection | None = None,
    identity_search: sqlite3.Connection | None = None,
    derived_relationships: sqlite3.Connection | None = None,
) -> list[dict[str, object]]:
    address_people = reverse_address_people(hp, master["address"], reverse_limit, address_search)
    address_ids = [row["id_no"] for row in address_people]
    if address_search is not None and identity_search is not None and not address_ids:
        return []
    candidates = fetch_candidates_fast(hp, identity_search, master, candidate_limit)
    if address_search is not None and identity_search is not None and address_ids:
        address_id_set = set(address_ids)
        candidates = [row for row in candidates if row["id_no"] in address_id_set]
    if not candidates:
        return []
    contact_map = fetch_contacts(hp, [row["id_no"] for row in candidates])
    results = []
    for row in candidates:
        addresses = contact_map.get(row["id_no"], {}).get("address", [])
        strong_matches = []
        weak_reasons = []
        for addr in addresses:
            ok, reason = strong_address_match(master["address"], addr)
            if ok:
                strong_matches.append((reason, addr))
            else:
                weak_reasons.append(reason)
        if not strong_matches:
            continue
        same_reverse_person = row["id_no"] in address_ids
        same_surname_mask_reverse = [
            p for p in address_people
            if surname(p["name_norm"] or p["name"]) == surname(master["owner_name"])
            and id_matches(master, p["id_no"])
        ]
        rel_hits = relationship_hits(hp, row["id_no"], address_ids)
        rel_hits.extend(relationship_hits_derived(derived_relationships, row["id_no"], address_ids))
        reverse_ok = same_reverse_person or bool(same_surname_mask_reverse) or bool(rel_hits)
        results.append(
            {
                "candidate": row,
                "address_match": strong_matches[0],
                "reverse_ok": reverse_ok,
                "same_reverse_person": same_reverse_person,
                "same_surname_mask_reverse": same_surname_mask_reverse,
                "relation_hits": rel_hits,
                "reverse_people_count": len(address_people),
            }
        )
    return results


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_strict_identity_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def export_report(matches: list[dict[str, object]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"嚴格SQL身份命中_{batch_id}.csv"
    headers = [
        "action",
        "reason",
        "land_master_id",
        "owner_name",
        "owner_id_masked",
        "old_owner_id_full",
        "new_owner_id_full",
        "candidate_name",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "master_address",
        "candidate_address",
        "address_match_level",
        "reverse_evidence",
        "identity_conflict_note",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(matches)
    return path


def load_identity_conflict_notes(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    if not table_exists(conn, "land_master_identity_conflict_flags"):
        return {}
    return {
        row["id_no"]: row
        for row in conn.execute(
            """
            SELECT id_no, status, guard_action, recommended_name, master_names,
                   active_names, usb_family_names, usb_contact_name_counts, reason
            FROM land_master_identity_conflict_flags
            WHERE active = 1
            """
        )
    }


def classify_action(
    master: sqlite3.Row,
    candidate_id: str,
    enriched_ids: set[str] | None = None,
) -> tuple[str, str]:
    enriched_ids = enriched_ids or set()
    old_full = normalized_full_id(master["owner_id_full"])
    if not FULL_ID.match(candidate_id):
        return "skip_invalid_id", "候選身分證不是完整自然人身分證"
    if old_full and old_full == candidate_id:
        return "already_same", "主清冊已是同一完整身分證"
    if candidate_id in enriched_ids:
        return "already_enriched", "分析補強層已存在同一完整身分證"
    if old_full and old_full != candidate_id:
        return "skip_existing_conflict", f"主清冊已有不同完整身分證：{old_full}"
    if not id_matches(master, candidate_id):
        return "skip_mask_conflict", "候選身分證與主清冊五碼/全碼不符"
    return "insert_enrichment", "嚴格SQL命中，寫入分析補強層"


def collect_matches(
    ids: list[int],
    scan_limit: int,
    hit_limit: int,
    candidate_limit: int,
    reverse_limit: int,
) -> list[dict[str, object]]:
    if not ids and HOUSEPRO_ADDRESS_SEARCH_DB.exists() and HOUSEPRO_IDENTITY_SEARCH_DB.exists():
        return collect_matches_sql_fast(scan_limit, hit_limit)
    matches: list[dict[str, object]] = []
    with connect_ro(LAND_MASTER_DB) as lm, connect_ro(HOUSEPRO_DB) as hp:
        conflict_notes = load_identity_conflict_notes(lm)
        address_search = connect_ro_optional(HOUSEPRO_ADDRESS_SEARCH_DB)
        identity_search = connect_ro_optional(HOUSEPRO_IDENTITY_SEARCH_DB)
        derived_relationships = connect_ro_optional(HOUSEPRO_DERIVED_INTEL_DB)
        masters = fetch_master_rows(lm, ids, scan_limit)
        try:
            for master in masters:
                enriched_ids = fetch_active_enrichment_ids(lm, int(master["id"]))
                results = evaluate_master(
                    hp,
                    master,
                    candidate_limit,
                    reverse_limit,
                    address_search,
                    identity_search,
                    derived_relationships,
                )
                for item in results:
                    row = item["candidate"]
                    reason, addr = item["address_match"]
                    reverse_bits = []
                    if item["same_reverse_person"]:
                        reverse_bits.append("地址反查同一人")
                    if item["same_surname_mask_reverse"]:
                        reverse_bits.append("地址反查同姓+ID")
                    if item["relation_hits"]:
                        reverse_bits.append("地址戶籍圈親屬關係")
                    if not reverse_bits:
                        continue
                    action, action_reason = classify_action(master, row["id_no"], enriched_ids)
                    conflict_note = conflict_notes.get(row["id_no"])
                    conflict_note_text = ""
                    if conflict_note:
                        conflict_note_text = (
                            f"{conflict_note['guard_action']}:{conflict_note['status']}; "
                            f"master={conflict_note['master_names']}; "
                            f"active={conflict_note['active_names']}; "
                            f"usb_family={conflict_note['usb_family_names']}"
                        )
                    matches.append(
                        {
                            "action": action,
                            "reason": action_reason,
                            "land_master_id": master["id"],
                            "owner_name": master["owner_name"] or "",
                            "owner_id_masked": master["owner_id_masked"] or "",
                            "old_owner_id_full": master["owner_id_full"] or "",
                            "new_owner_id_full": row["id_no"],
                            "candidate_name": row["name"] or "",
                            "city": master["city"] or "",
                            "district": master["district"] or "",
                            "section_raw": master["section_raw"] or "",
                            "sub_section": master["sub_section"] or "",
                            "land_no_raw": master["land_no_raw"] or "",
                            "master_address": master["address"] or "",
                            "candidate_address": addr,
                            "address_match_level": reason,
                            "reverse_evidence": "、".join(reverse_bits),
                            "identity_conflict_note": conflict_note_text,
                        }
                    )
                if not ids and sum(1 for item in matches if item["action"] == "insert_enrichment") >= hit_limit:
                    break
        finally:
            if address_search is not None:
                address_search.close()
            if identity_search is not None:
                identity_search.close()
            if derived_relationships is not None:
                derived_relationships.close()
    return matches


def collect_matches_sql_fast(scan_limit: int, hit_limit: int) -> list[dict[str, object]]:
    masters: list[sqlite3.Row]
    with connect_ro(LAND_MASTER_DB) as lm:
        masters = fetch_master_rows(lm, [], scan_limit)

    temp = sqlite3.connect(":memory:")
    temp.row_factory = sqlite3.Row
    try:
        temp.execute("ATTACH DATABASE ? AS land", (str(LAND_MASTER_DB),))
        temp.execute("ATTACH DATABASE ? AS ident", (str(HOUSEPRO_IDENTITY_SEARCH_DB),))
        temp.execute("ATTACH DATABASE ? AS addr", (str(HOUSEPRO_ADDRESS_SEARCH_DB),))
        has_conflict_flags = bool(temp.execute(
            """
            SELECT 1
            FROM land.sqlite_master
            WHERE type='table'
              AND name='land_master_identity_conflict_flags'
            LIMIT 1
            """
        ).fetchone())
        temp.executescript(
            """
            CREATE TEMP TABLE master_probe (
                land_master_id INTEGER PRIMARY KEY,
                compact_id TEXT NOT NULL,
                surname TEXT NOT NULL,
                addr_city TEXT NOT NULL,
                addr_district TEXT NOT NULL,
                doorplate TEXT NOT NULL,
                road1 TEXT,
                road2 TEXT,
                road3 TEXT,
                owner_name TEXT,
                owner_id_masked TEXT,
                old_owner_id_full TEXT,
                city TEXT,
                district TEXT,
                section_raw TEXT,
                sub_section TEXT,
                land_no_raw TEXT,
                master_address TEXT
            );
            CREATE INDEX idx_master_probe_key
                ON master_probe(compact_id, surname, addr_city, addr_district, doorplate);
            """
        )
        probe_rows = []
        for master in masters:
            if normalized_full_id(master["owner_id_full"]):
                continue
            compact = compact_id_for_master(master)
            s = surname(master["owner_name"])
            a_city, a_dist = admin_tokens(master["address"])
            door = doorplate(master["address"])
            roads = road_tokens(master["address"])[:3]
            if not (compact and s and a_city and a_dist and door and roads):
                continue
            probe_rows.append(
                (
                    master["id"],
                    compact,
                    s,
                    a_city,
                    a_dist,
                    door,
                    roads[0] if len(roads) > 0 else "",
                    roads[1] if len(roads) > 1 else "",
                    roads[2] if len(roads) > 2 else "",
                    master["owner_name"] or "",
                    master["owner_id_masked"] or "",
                    master["owner_id_full"] or "",
                    master["city"] or "",
                    master["district"] or "",
                    master["section_raw"] or "",
                    master["sub_section"] or "",
                    master["land_no_raw"] or "",
                    master["address"] or "",
                )
            )
        temp.executemany(
            """
            INSERT INTO master_probe (
                land_master_id, compact_id, surname, addr_city, addr_district, doorplate,
                road1, road2, road3, owner_name, owner_id_masked, old_owner_id_full,
                city, district, section_raw, sub_section, land_no_raw, master_address
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            probe_rows,
        )
        sql = f"""
            WITH raw_matches AS (
            SELECT DISTINCT
                m.land_master_id,
                m.owner_name,
                m.owner_id_masked,
                m.old_owner_id_full,
                m.city,
                m.district,
                m.section_raw,
                m.sub_section,
                m.land_no_raw,
                m.master_address,
                i.id_no AS new_owner_id_full,
                i.name AS candidate_name,
                a.address AS candidate_address,
                CASE
                    WHEN m.master_address = a.address_norm OR instr(a.address_norm, m.master_address) > 0
                    THEN 'exactish'
                    ELSE 'road_doorplate'
                END AS address_match_level,
                i.best_source_tier,
                i.source_count
            FROM master_probe m
            CROSS JOIN addr.address_search AS a INDEXED BY idx_address_search_key
            CROSS JOIN ident.identity_search AS i INDEXED BY idx_identity_search_id
            WHERE a.city = m.addr_city
              AND a.district = m.addr_district
              AND a.doorplate = m.doorplate
              AND m.road1 IS NOT NULL
              AND m.road1 <> ''
              AND instr(a.address_norm, m.road1) > 0
              AND i.id_no = a.id_no
              AND i.compact_id = m.compact_id
              AND i.surname = m.surname
              AND NOT EXISTS (
                SELECT 1
                FROM land.land_master_enrichment e
                WHERE e.land_master_id = m.land_master_id
                  AND e.source = ?
                  AND e.status = 'active'
              )
            ),
            ranked AS (
            SELECT
                raw_matches.*,
                ROW_NUMBER() OVER (
                    PARTITION BY land_master_id
                    ORDER BY best_source_tier, source_count DESC, new_owner_id_full
                ) AS rn,
                COUNT(*) OVER (
                    PARTITION BY land_master_id
                ) AS candidate_count
            FROM raw_matches
            )
            SELECT *
            FROM ranked
            WHERE rn = 1
              AND candidate_count = 1
            ORDER BY land_master_id
            LIMIT ?
            """
        rows = temp.execute(
            sql,
            (SOURCE, hit_limit),
        ).fetchall()
        matches = []
        for row in rows:
            conflict_note = ""
            if has_conflict_flags:
                flag = temp.execute(
                    """
                    SELECT status, guard_action, master_names, active_names, usb_family_names
                    FROM land.land_master_identity_conflict_flags
                    WHERE id_no = ?
                      AND active = 1
                    LIMIT 1
                    """,
                    (row["new_owner_id_full"],),
                ).fetchone()
                if flag:
                    conflict_note = (
                        f"{flag['guard_action']}:{flag['status']}; "
                        f"master={flag['master_names']}; "
                        f"active={flag['active_names']}; "
                        f"usb_family={flag['usb_family_names']}"
                    )
            matches.append(
                {
                    "action": "insert_enrichment",
                    "reason": "嚴格SQL命中，寫入分析補強層",
                    "land_master_id": row["land_master_id"],
                    "owner_name": row["owner_name"] or "",
                    "owner_id_masked": row["owner_id_masked"] or row["old_owner_id_full"] or "",
                    "old_owner_id_full": row["old_owner_id_full"] or "",
                    "new_owner_id_full": row["new_owner_id_full"],
                    "candidate_name": row["candidate_name"] or "",
                    "city": row["city"] or "",
                    "district": row["district"] or "",
                    "section_raw": row["section_raw"] or "",
                    "sub_section": row["sub_section"] or "",
                    "land_no_raw": row["land_no_raw"] or "",
                    "master_address": row["master_address"] or "",
                    "candidate_address": row["candidate_address"] or "",
                    "address_match_level": row["address_match_level"] or "road_doorplate",
                    "reverse_evidence": "地址反查同一人、地址反查同姓+ID",
                    "identity_conflict_note": conflict_note,
                }
            )
        return matches
    finally:
        temp.close()


def require_enrichment_schema(conn: sqlite3.Connection) -> None:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='land_master_enrichment'"
    ).fetchone()
    if not exists:
        raise RuntimeError("缺少 land_master_enrichment；請先跑 scripts/migration_land_master_enrichment.py --apply")


def apply_matches(conn: sqlite3.Connection, matches: list[dict[str, object]], batch_id: str) -> int:
    require_enrichment_schema(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = 0
    for match in matches:
        if match["action"] != "insert_enrichment":
            continue
        existing = conn.execute(
            """
            SELECT 1
            FROM land_master_enrichment
            WHERE land_master_id = ?
              AND source = ?
              AND candidate_id_full = ?
              AND status = 'active'
            LIMIT 1
            """,
            (match["land_master_id"], SOURCE, match["new_owner_id_full"]),
        ).fetchone()
        if existing:
            continue
        note = (
            f"嚴格SQL身份命中補強完整身分證：{match['new_owner_id_full']}；"
            f"候選={match['candidate_name']}；地址={match['address_match_level']}；"
            f"反查={match['reverse_evidence']}；"
            f"姓名衝突註記={match.get('identity_conflict_note') or '無'}；批次={batch_id}"
        )
        evidence = {
            "land_master_id": match["land_master_id"],
            "owner_name": match["owner_name"],
            "owner_id_masked": match["owner_id_masked"],
            "master_address": match["master_address"],
            "candidate_name": match["candidate_name"],
            "candidate_id_full": match["new_owner_id_full"],
            "candidate_address": match["candidate_address"],
            "address_match_level": match["address_match_level"],
            "reverse_evidence": match["reverse_evidence"],
            "identity_conflict_note": match.get("identity_conflict_note") or "",
            "batch_id": batch_id,
        }
        conn.execute(
            """
            INSERT INTO land_master_enrichment (
                land_master_id, source, confidence, status,
                enriched_id_full, candidate_name, candidate_id_full, candidate_address,
                evidence_json, evidence_note, review_status, batch_id, created_at, updated_at
            ) VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, 'auto_strict', ?, ?, ?)
            """,
            (
                match["land_master_id"],
                SOURCE,
                "strict",
                match["new_owner_id_full"],
                match["candidate_name"],
                match["new_owner_id_full"],
                match["candidate_address"],
                json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                note,
                batch_id,
                now,
                now,
            ),
        )
        inserted += 1
    conn.commit()
    return inserted


def run(
    ids: list[int],
    scan_limit: int,
    hit_limit: int,
    candidate_limit: int,
    reverse_limit: int,
    show_full_id: bool,
) -> str:
    lines = [
        "主清冊 vs 小白嚴格身份命中 dry-run（只讀）",
        "=" * 48,
        "規則：姓氏+五碼/全碼 + 強地址命中(exactish 或 同區+路+門牌) + 電傳/主清冊地址反查交叉驗證。",
        "",
    ]
    total_strong = 0
    total_reverse_ok = 0
    with connect_ro(LAND_MASTER_DB) as lm, connect_ro(HOUSEPRO_DB) as hp:
        address_search = connect_ro_optional(HOUSEPRO_ADDRESS_SEARCH_DB)
        identity_search = connect_ro_optional(HOUSEPRO_IDENTITY_SEARCH_DB)
        derived_relationships = connect_ro_optional(HOUSEPRO_DERIVED_INTEL_DB)
        masters = fetch_master_rows(lm, ids, scan_limit)
        try:
            iterable = masters
            for master in iterable:
                results = evaluate_master(
                    hp,
                    master,
                    candidate_limit,
                    reverse_limit,
                    address_search,
                    identity_search,
                    derived_relationships,
                )
                if not results and not ids:
                    continue
                lines.append(
                    f"LM#{master['id']} {master['owner_name']} {master['owner_id_masked'] or master['owner_id_full']} "
                    f"{master['city']}{master['district']} {master['section_raw']}{master['sub_section'] or ''} {master['land_no_raw']}"
                )
                lines.append(f"  地址：{master['address']}")
                if not results:
                    lines.append("  嚴格命中：0")
                    lines.append("")
                    continue
                for item in results[:5]:
                    total_strong += 1
                    if item["reverse_ok"]:
                        total_reverse_ok += 1
                    row = item["candidate"]
                    reason, addr = item["address_match"]
                    reverse_bits = []
                    if item["same_reverse_person"]:
                        reverse_bits.append("地址反查同一人")
                    if item["same_surname_mask_reverse"]:
                        reverse_bits.append("地址反查同姓+ID")
                    if item["relation_hits"]:
                        reverse_bits.append("地址戶籍圈親屬關係")
                    reverse_text = "、".join(reverse_bits) if reverse_bits else "未通過反查交叉驗證"
                    lines.append(
                        f"  - {row['name']} {display_id(row['id_no'], show_full_id)} "
                        f"強地址={reason} matched={addr}｜反查:{reverse_text}"
                    )
                    if item["relation_hits"]:
                        lines.append(f"    關係：{'、'.join(item['relation_hits'][:3])}")
                lines.append("")
                if not ids and total_reverse_ok >= hit_limit:
                    break
        finally:
            if address_search is not None:
                address_search.close()
            if identity_search is not None:
                identity_search.close()
            if derived_relationships is not None:
                derived_relationships.close()
    lines.append(f"統計：強地址命中 {total_strong}；其中反查交叉驗證通過 {total_reverse_ok}")
    lines.append("安全：未寫資料；--apply 也只寫 land_master_enrichment，不改 raw land_master。")
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Strict master/HousePro identity match dry-run")
    parser.add_argument("--ids", default="", help="comma-separated land_master_active IDs")
    parser.add_argument("--limit", type=int, default=5, help="number of reverse-verified hits to display in scan mode")
    parser.add_argument("--scan-limit", type=int, default=500, help="number of land_master rows to scan when --ids is not provided")
    parser.add_argument("--candidate-limit", type=int, default=500)
    parser.add_argument("--reverse-limit", type=int, default=100)
    parser.add_argument("--show-full-id", action="store_true")
    parser.add_argument("--apply", action="store_true", help="write strict matches to land_master_enrichment")
    parser.add_argument("--report-only", action="store_true", help="write CSV report and do not print verbose text")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    ids = [int(x) for x in args.ids.split(",") if x.strip()]
    batch_id = f"strict_identity_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if args.apply or args.report_only:
        matches = collect_matches(ids, args.scan_limit, args.limit, args.candidate_limit, args.reverse_limit)
        report = export_report(matches, batch_id)
        counts: dict[str, int] = defaultdict(int)
        for match in matches:
            counts[str(match["action"])] += 1
        print("嚴格SQL身份命中")
        print(f"報告：{report}")
        print(f"actions：{dict(counts)}")
        if not args.apply:
            print("dry-run：未寫入 land_master_enrichment")
            return
        backup = backup_db(batch_id)
        conn = sqlite3.connect(str(LAND_MASTER_DB), timeout=20)
        try:
            inserted = apply_matches(conn, matches, batch_id)
        finally:
            conn.close()
        print(f"備份：{backup}")
        print(f"實際寫入 land_master_enrichment：{inserted}")
        print("未改 land_master raw 欄位；未寫電話/地址/姓名；不覆蓋既有完整身分證")
        return
    print(run(ids, args.scan_limit, args.limit, args.candidate_limit, args.reverse_limit, args.show_full_id))


if __name__ == "__main__":
    main()
