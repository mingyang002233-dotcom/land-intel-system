#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Promote exact-name + core-address HousePro hits into land_master_enrichment.

This is for cases already shown in /地主 as "同名核心地址候選（高信心，未寫入）".
It writes only the enrichment layer and never modifies raw land_master fields.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
HOUSEPRO_DB = PROJECT_ROOT / "database" / "housepro_sync.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
SOURCE = "same_name_core_address_match"
FULL_ID = re.compile(r"^[A-Z][12]\d{8}$")
GENERIC_NAMES = {
    "先生", "小姐", "女士", "太太",
    "林先生", "陳先生", "張先生", "李先生", "王先生", "黃先生", "吳先生",
    "劉先生", "蔡先生", "楊先生", "郭先生", "許先生", "鄭先生",
    "林小姐", "陳小姐", "張小姐", "李小姐", "王小姐", "黃小姐", "吳小姐",
}


def compact_addr(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def admin_tokens(address: str | None) -> tuple[str, str]:
    text = compact_addr(address)
    m = re.search(r"([\u4e00-\u9fff]{2,3}[縣市])([\u4e00-\u9fff]{1,6}[區鄉鎮市])", text)
    return (m.group(1), m.group(2)) if m else ("", "")


def strip_addr_admin(address: str | None) -> str:
    text = compact_addr(address)
    city, district = admin_tokens(text)
    if city:
        text = text.replace(city, "", 1)
    if district:
        text = text.replace(district, "", 1)
    text = re.sub(r"^.*?[里村]\d*鄰?", "", text)
    text = re.sub(r"^.*?鄰", "", text)
    return text


def strip_aux_locality_prefix(text: str) -> str:
    text = compact_addr(text)
    return re.sub(r"^(?:[^0-9]*?工業區|工[一二三四五六七八九十0-9]+區)(?=[^0-9]*(?:大道|路|街))", "", text)


def road_tokens(address: str | None) -> list[str]:
    text = strip_aux_locality_prefix(strip_addr_admin(address))
    tokens: list[str] = []
    road_matches = re.findall(r"([^0-9巷弄號]{1,12}(?:大道|路|街)(?:[一二三四五六七八九十]+段)?)", text)
    road = strip_aux_locality_prefix(road_matches[-1]) if road_matches else ""
    lane = re.search(r"([0-9]+巷)", text)
    alley = re.search(r"([0-9]+弄)", text)
    if road and lane and alley:
        tokens.append(road + lane.group(1) + alley.group(1))
    if road and lane:
        tokens.append(road + lane.group(1))
    if road:
        tokens.append(road)
        base = re.sub(r"[一二三四五六七八九十]+段$", "", road)
        if base and base != road:
            tokens.append(base)
    return list(dict.fromkeys(token for token in tokens if len(token) >= 2))


def doorplate(address: str | None) -> str:
    m = re.search(r"([0-9]+(?:之[0-9]+)?號)", compact_addr(address))
    return m.group(1) if m else ""


def core_address_match(master_addr: str | None, candidate_addr: str | None) -> tuple[bool, str]:
    master = compact_addr(master_addr)
    candidate = compact_addr(candidate_addr)
    if not master or not candidate:
        return False, "no_address"
    if len(candidate) < 10 or not doorplate(candidate):
        return False, "候選地址不足"
    if master == candidate or master in candidate:
        return True, "完整地址互含"
    m_city, m_dist = admin_tokens(master)
    c_city, c_dist = admin_tokens(candidate)
    if not (m_city and m_dist and m_city == c_city and m_dist == c_dist):
        return False, "縣市區不符"
    roads = road_tokens(master)
    door = doorplate(master)
    if roads and door and any(token in candidate for token in roads) and door in candidate:
        return True, "路名門牌核心命中"
    return False, "路名門牌未命中"


def connect(path: Path, ro: bool = False) -> sqlite3.Connection:
    if ro:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    else:
        conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_masters(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    sql = """
        SELECT lm.id, lm.owner_name, lm.owner_id_masked, lm.owner_id_full,
               lm.phone, lm.address, lm.city, lm.district, lm.section_raw,
               lm.sub_section, lm.land_no_raw
        FROM land_master_active lm
        WHERE COALESCE(lm.owner_name, '') != ''
          AND lm.owner_name NOT IN (
            '先生','小姐','女士','太太',
            '林先生','陳先生','張先生','李先生','王先生','黃先生','吳先生',
            '劉先生','蔡先生','楊先生','郭先生','許先生','鄭先生',
            '林小姐','陳小姐','張小姐','李小姐','王小姐','黃小姐','吳小姐'
          )
          AND COALESCE(lm.address, '') != ''
          AND (
            COALESCE(lm.owner_id_full, '') = ''
            OR COALESCE(lm.phone, '') = ''
          )
          AND NOT EXISTS (
            SELECT 1
            FROM land_master_enrichment e
            WHERE e.land_master_id = lm.id
              AND e.status = 'active'
              AND (
                COALESCE(e.enriched_id_full, e.candidate_id_full, '') != ''
                OR COALESCE(e.enriched_phone, e.enriched_mobile, e.enriched_landline, '') != ''
              )
          )
        ORDER BY lm.id
    """
    if limit:
        sql += " LIMIT ?"
        return conn.execute(sql, (limit,)).fetchall()
    return conn.execute(sql).fetchall()


def fetch_owner_contacts(hp: sqlite3.Connection, name: str) -> list[sqlite3.Row]:
    return hp.execute(
        """
        SELECT contact_id, name, id_no, phone, mobile, address
        FROM owner_contacts
        WHERE name = ?
          AND id_no GLOB '[A-Z][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
        ORDER BY id_no, contact_id
        LIMIT 100
        """,
        (name,),
    ).fetchall()


def choose_phone(row: sqlite3.Row) -> tuple[str, str, str]:
    mobile = (row["mobile"] or "").strip()
    phone = (row["phone"] or "").strip()
    primary = mobile or phone
    return primary, mobile, phone


def collect(limit: int) -> list[dict[str, object]]:
    changes: list[dict[str, object]] = []
    with connect(LAND_MASTER_DB, ro=True) as lm, connect(HOUSEPRO_DB, ro=True) as hp:
        for master in fetch_masters(lm, limit):
            if (master["owner_name"] or "").strip() in GENERIC_NAMES:
                continue
            seen: set[str] = set()
            for candidate in fetch_owner_contacts(hp, master["owner_name"]):
                candidate_id = (candidate["id_no"] or "").strip().upper()
                if not FULL_ID.match(candidate_id) or candidate_id in seen:
                    continue
                old_full = (master["owner_id_full"] or "").strip().upper()
                if old_full and old_full != candidate_id:
                    continue
                ok, reason = core_address_match(master["address"], candidate["address"])
                if not ok:
                    continue
                phone, mobile, landline = choose_phone(candidate)
                if not (candidate_id or phone or candidate["address"]):
                    continue
                seen.add(candidate_id)
                changes.append({
                    "action": "insert_enrichment",
                    "land_master_id": master["id"],
                    "owner_name": master["owner_name"] or "",
                    "old_owner_id_full": old_full,
                    "owner_id_masked": master["owner_id_masked"] or "",
                    "candidate_name": candidate["name"] or "",
                    "candidate_id_full": candidate_id,
                    "candidate_phone": phone,
                    "candidate_mobile": mobile,
                    "candidate_landline": landline,
                    "candidate_address": candidate["address"] or "",
                    "address_match_level": reason,
                    "city": master["city"] or "",
                    "district": master["district"] or "",
                    "section_raw": master["section_raw"] or "",
                    "sub_section": master["sub_section"] or "",
                    "land_no_raw": master["land_no_raw"] or "",
                    "master_address": master["address"] or "",
                    "source_contact_id": candidate["contact_id"],
                })
                break
    return changes


def export_report(changes: list[dict[str, object]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"同名核心地址補強_{batch_id}.csv"
    fields = [
        "action", "land_master_id", "owner_name", "old_owner_id_full",
        "owner_id_masked", "candidate_name", "candidate_id_full",
        "candidate_phone", "candidate_mobile", "candidate_landline",
        "candidate_address", "address_match_level", "city", "district",
        "section_raw", "sub_section", "land_no_raw", "master_address",
        "source_contact_id",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(changes)
    return path


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_same_name_core_address_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def apply_changes(changes: list[dict[str, object]], batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = 0
    with connect(LAND_MASTER_DB) as conn:
        for change in changes:
            exists = conn.execute(
                """
                SELECT 1
                FROM land_master_enrichment
                WHERE land_master_id = ?
                  AND source = ?
                  AND candidate_id_full = ?
                  AND status = 'active'
                LIMIT 1
                """,
                (change["land_master_id"], SOURCE, change["candidate_id_full"]),
            ).fetchone()
            if exists:
                continue
            evidence = dict(change)
            evidence["batch_id"] = batch_id
            note = (
                f"同名核心地址補強：{change['candidate_id_full']}；"
                f"地址={change['address_match_level']}；"
                "主清冊/電傳姓名地址優先，小白僅作比對參考"
            )
            conn.execute(
                """
                INSERT INTO land_master_enrichment (
                    land_master_id, source, confidence, status,
                    enriched_id_full, enriched_phone, enriched_mobile,
                    enriched_landline, enriched_secondary_address,
                    candidate_name, candidate_id_full, candidate_phone,
                    candidate_address, evidence_json, evidence_note,
                    review_status, batch_id, created_at, updated_at
                ) VALUES (?, ?, 'high', 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'auto_same_name_core_address', ?, ?, ?)
                """,
                (
                    change["land_master_id"],
                    SOURCE,
                    change["candidate_id_full"],
                    change["candidate_phone"],
                    change["candidate_mobile"],
                    change["candidate_landline"],
                    change["candidate_address"],
                    change["candidate_name"],
                    change["candidate_id_full"],
                    change["candidate_phone"],
                    change["candidate_address"],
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply same-name core-address enrichment")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    batch_id = "same_name_core_address_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    changes = collect(args.limit)
    report = export_report(changes, batch_id)
    print("同名核心地址補強")
    print("=" * 72)
    print(f"changes={len(changes)}")
    print(f"report={report}")
    if not args.apply:
        print("dry-run：未寫入 land_master_enrichment")
        return 0
    backup = backup_db(batch_id)
    inserted = apply_changes(changes, batch_id)
    print(f"backup={backup}")
    print(f"inserted={inserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
