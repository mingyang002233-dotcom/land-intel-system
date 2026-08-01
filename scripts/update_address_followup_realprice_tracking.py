#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Update realprice tracking status for address follow-up records."""

from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
PRICE_DB = PROJECT_ROOT / "db" / "land_intel.db"


def norm_text(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def norm_section(raw: object) -> str:
    s = norm_text(raw)
    return re.sub(r"[\(（][^)\）]*[\)）]", "", s)


def cadastral_section_with_sub(section: object, sub_section: object) -> str:
    section_norm = norm_section(section)
    sub_norm = norm_text(sub_section)
    if not sub_norm:
        return section_norm
    if sub_norm == section_norm or sub_norm in section_norm:
        return section_norm
    return f"{section_norm}{sub_norm}"


def norm_land_no(raw: object) -> str:
    s = str(raw or "").strip()
    s = re.sub(r"之", "-", s)
    s = re.sub(r"[^\d\-]", "", s)
    if not s:
        return ""
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:]}"
    m = re.match(r"^(\d+)-(\d+)$", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):04d}"
    if re.fullmatch(r"\d+", s):
        return f"{int(s):04d}-0000"
    return s


def parse_date(raw: object) -> date | None:
    s = str(raw or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def build_city_alias() -> dict[str, str]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        l_cities = {str(r[0]) for r in con.execute("SELECT DISTINCT city FROM land_master_address_followups WHERE city IS NOT NULL")}
    with sqlite3.connect(f"file:{PRICE_DB}?mode=ro", uri=True) as con:
        p_cities = {str(r[0]) for r in con.execute("SELECT DISTINCT city FROM land_transactions WHERE city IS NOT NULL")}
    alias = {city: city for city in l_cities}
    for city in l_cities:
        alt = city.replace("臺", "台") if "臺" in city else city.replace("台", "臺")
        if alt in p_cities:
            alias[alt] = city
    return alias


def build_district_city_lookup() -> dict[str, str]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        rows = con.execute("""
            SELECT district, city, COUNT(*) AS c
            FROM land_master_active
            WHERE TRIM(COALESCE(district, '')) <> ''
              AND TRIM(COALESCE(city, '')) <> ''
            GROUP BY district, city
            ORDER BY district, c DESC
        """).fetchall()
    lookup: dict[str, str] = {}
    for district, city, _ in rows:
        district = norm_text(district)
        city = norm_text(city)
        if district and city and district not in lookup:
            lookup[district] = city
    return lookup


def key(row: dict, alias: dict[str, str], district_city_lookup: dict[str, str], section_col: str, land_no_col: str) -> tuple[str, str, str, str]:
    district = norm_text(row.get("district"))
    raw_city = str(row.get("city") or "").strip()
    city = alias.get(raw_city, raw_city)
    if not city and district:
        city = district_city_lookup.get(district, "")
    return (
        city,
        district,
        cadastral_section_with_sub(row.get(section_col), row.get("sub_section")),
        norm_land_no(row.get(land_no_col)),
    )


def load_followups(alias: dict[str, str], district_city_lookup: dict[str, str]) -> list[dict]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='land_master_address_followups'"
        ).fetchone()
        if not exists:
            return []
        rows = [dict(r) for r in con.execute("""
            SELECT id, source_sheet, followup_key, city, district,
                   normalized_section, section_raw, sub_section, normalized_land_no, land_no_raw,
                   owner_name, mail_status, realprice_tracking_status
            FROM land_master_address_followups
            WHERE realprice_tracking_status IS NULL
               OR realprice_tracking_status IN ('pending', 'matched', 'no_match', 'untrackable_missing_key')
        """)]
    for row in rows:
        row["_key"] = key(row, alias, district_city_lookup, "normalized_section", "normalized_land_no")
    return rows


def load_transactions(alias: dict[str, str], district_city_lookup: dict[str, str], from_date: date | None, through_date: date) -> dict[tuple[str, str, str, str], list[dict]]:
    with sqlite3.connect(f"file:{PRICE_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        main_rows = [dict(r) for r in con.execute("""
            SELECT id, city, district, section_name, land_number, trade_date,
                   area_ping, total_price_wan, unit_price_per_ping_wan, unique_key,
                   record_id, 'main' AS match_source, NULL AS detail_id
            FROM land_transactions
            WHERE section_name IS NOT NULL
              AND TRIM(section_name) <> ''
              AND land_number IS NOT NULL
              AND TRIM(land_number) <> ''
        """)]
        detail_rows = [dict(r) for r in con.execute("""
            SELECT t.id, t.city, t.district,
                   COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name) AS section_name,
                   d.land_number AS land_number,
                   t.trade_date,
                   COALESCE(d.area_sqm / 3.305785, t.area_ping) AS area_ping,
                   t.total_price_wan, t.unit_price_per_ping_wan, t.unique_key,
                   t.record_id, 'detail' AS match_source, d.id AS detail_id
            FROM land_transactions t
            JOIN land_details d
              ON d.record_id = t.record_id
            WHERE COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name) IS NOT NULL
              AND TRIM(COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name)) <> ''
              AND d.land_number IS NOT NULL
              AND TRIM(d.land_number) <> ''
        """)]
    detail_record_ids = {
        str(row.get("record_id") or "").strip()
        for row in detail_rows
        if str(row.get("record_id") or "").strip()
    }
    rows = [
        row for row in main_rows
        if str(row.get("record_id") or "").strip() not in detail_record_ids
    ] + detail_rows
    idx: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        dt = parse_date(row.get("trade_date"))
        if not dt or dt > through_date:
            continue
        if from_date and dt < from_date:
            continue
        k = key(row, alias, district_city_lookup, "section_name", "land_number")
        if all(k):
            idx[k].append(row)
    return idx


def backup_db(batch_id: str) -> Path:
    backup = LAND_DB.with_name(f"land_master_backup_address_followup_realprice_{batch_id}.db")
    shutil.copy2(LAND_DB, backup)
    return backup


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-date", default="2024-01-01")
    ap.add_argument("--through-date", default=date.today().isoformat())
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    from_dt = parse_date(args.from_date) if args.from_date else None
    through_dt = parse_date(args.through_date) or date.today()
    alias = build_city_alias()
    district_city_lookup = build_district_city_lookup()
    followups = load_followups(alias, district_city_lookup)
    tx_idx = load_transactions(alias, district_city_lookup, from_dt, through_dt)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updates = []
    matched = 0
    untrackable = 0
    for row in followups:
        if not all(row["_key"]):
            untrackable += 1
            updates.append(("untrackable_missing_key", now, 0, row["id"]))
            continue
        txs = tx_idx.get(row["_key"], [])
        count = len(txs)
        status = "matched" if count else "no_match"
        if count:
            matched += 1
        updates.append((status, now, count, row["id"]))

    print(f"followup_rows={len(followups):,}")
    print(f"matched_followup_rows={matched:,}")
    print(f"untrackable_missing_key={untrackable:,}")
    print(f"no_match_followup_rows={len(followups) - matched - untrackable:,}")
    print(f"apply={1 if args.apply else 0}")
    if not args.apply:
        return 0

    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    print(f"backup={backup_db(batch_id)}")
    with sqlite3.connect(LAND_DB) as con:
        con.executemany(
            """
            UPDATE land_master_address_followups
            SET realprice_tracking_status=?,
                last_realprice_check_at=?,
                realprice_match_count=?,
                updated_at=datetime('now')
            WHERE id=?
            """,
            updates,
        )
        con.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
