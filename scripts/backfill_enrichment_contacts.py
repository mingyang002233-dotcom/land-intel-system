#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Backfill first-layer enrichment contact fields from HousePro active v2.

This writes only land_master_enrichment operational contact fields. It does not
change raw land_master phone/address/name/id fields. The raw master/transcript
address remains the primary address; HousePro address is stored as secondary.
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
HOUSEPRO_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")


def connect(path: Path, ro: bool = False) -> sqlite3.Connection:
    if ro:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    else:
        conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def compact_phone(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def choose_contacts(rows: list[sqlite3.Row]) -> dict[str, str]:
    mobiles: list[str] = []
    phones: list[str] = []
    company: list[str] = []
    addresses: list[str] = []
    notes: list[str] = []
    for row in rows:
        kind = row["kind"]
        value = (row["value"] or "").strip()
        if not value:
            continue
        note = (row["quality_note"] or "").strip()
        if kind == "mobile":
            if value not in mobiles:
                mobiles.append(value)
        elif kind == "phone":
            if "#" in value or "分機" in note or "公司" in note or "總機" in note:
                if value not in company:
                    company.append(value)
            elif value not in phones:
                phones.append(value)
        elif kind == "address":
            if value not in addresses:
                addresses.append(value)
        if note and note not in notes:
            notes.append(note)

    primary_phone = mobiles[0] if mobiles else (phones[0] if phones else (company[0] if company else ""))
    return {
        "enriched_phone": primary_phone,
        "enriched_mobile": mobiles[0] if mobiles else "",
        "enriched_landline": phones[0] if phones else "",
        "enriched_company_phone": company[0] if company else "",
        "enriched_secondary_address": addresses[0] if addresses else "",
        "enriched_contact_note": "；".join(notes[:5]),
    }


def ensure_columns(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(land_master_enrichment)")}
    missing = {
        "enriched_mobile",
        "enriched_landline",
        "enriched_company_phone",
        "enriched_secondary_address",
        "enriched_contact_note",
    } - columns
    if missing:
        raise RuntimeError(f"missing enrichment contact columns: {sorted(missing)}")


def fetch_targets(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    sql = """
        SELECT enrichment_id, land_master_id,
               COALESCE(NULLIF(enriched_id_full, ''), NULLIF(candidate_id_full, '')) AS id_no,
               enriched_phone, enriched_mobile, enriched_landline,
               enriched_company_phone, enriched_secondary_address, enriched_contact_note
        FROM land_master_enrichment
        WHERE status = 'active'
          AND COALESCE(NULLIF(enriched_id_full, ''), NULLIF(candidate_id_full, '')) IS NOT NULL
          AND (
            enriched_phone IS NULL OR TRIM(enriched_phone) = ''
            OR enriched_mobile IS NULL OR TRIM(enriched_mobile) = ''
            OR enriched_landline IS NULL OR TRIM(enriched_landline) = ''
            OR enriched_secondary_address IS NULL OR TRIM(enriched_secondary_address) = ''
          )
        ORDER BY enrichment_id
    """
    if limit:
        sql += " LIMIT ?"
        return conn.execute(sql, (limit,)).fetchall()
    return conn.execute(sql).fetchall()


def fetch_housepro_contacts(hp: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for start in range(0, len(ids), 900):
        chunk = ids[start:start + 900]
        if not chunk:
            continue
        ph = ",".join("?" for _ in chunk)
        rows = hp.execute(
            f"""
            SELECT id_no, kind, value, quality_note, source_tier, contact_method_id
            FROM active_contact_methods
            WHERE id_no IN ({ph})
              AND kind IN ('mobile', 'phone', 'address')
              AND value IS NOT NULL
              AND TRIM(value) <> ''
            ORDER BY id_no,
                     CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
                     source_tier,
                     contact_method_id
            """,
            tuple(chunk),
        ).fetchall()
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(row["id_no"], []).append(row)
        for id_no, values in grouped.items():
            out[id_no] = choose_contacts(values)
    return out


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_enrichment_contacts_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def export_report(rows: list[dict[str, object]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"第一層補強聯絡欄位_{batch_id}.csv"
    headers = [
        "action",
        "enrichment_id",
        "land_master_id",
        "id_no",
        "enriched_phone",
        "enriched_mobile",
        "enriched_landline",
        "enriched_company_phone",
        "enriched_secondary_address",
        "enriched_contact_note",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def run(limit: int, apply: bool) -> None:
    batch_id = f"enrichment_contacts_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    with connect(LAND_MASTER_DB) as lm:
        ensure_columns(lm)
        targets = fetch_targets(lm, limit)
    ids = [row["id_no"] for row in targets if row["id_no"]]
    with connect(HOUSEPRO_DB, ro=True) as hp:
        contact_map = fetch_housepro_contacts(hp, list(dict.fromkeys(ids)))

    changes: list[dict[str, object]] = []
    for row in targets:
        contacts = contact_map.get(row["id_no"]) or {}
        if not contacts:
            continue
        change = {
            "action": "update_enrichment_contacts",
            "enrichment_id": row["enrichment_id"],
            "land_master_id": row["land_master_id"],
            "id_no": row["id_no"],
            **contacts,
        }
        if any(contacts.values()):
            changes.append(change)

    report = export_report(changes, batch_id)
    print("第一層補強聯絡欄位")
    print(f"targets={len(targets)} changes={len(changes)}")
    print(f"report={report}")
    if not apply:
        print("dry-run：未寫入 land_master_enrichment")
        return

    backup = backup_db(batch_id)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with connect(LAND_MASTER_DB) as lm:
        ensure_columns(lm)
        updated = 0
        for change in changes:
            note_payload = {
                "source": "housepro_active_v2",
                "batch_id": batch_id,
                "contact_fields": {
                    key: change.get(key) or ""
                    for key in (
                        "enriched_phone",
                        "enriched_mobile",
                        "enriched_landline",
                        "enriched_company_phone",
                        "enriched_secondary_address",
                    )
                },
            }
            cur = lm.execute(
                """
                UPDATE land_master_enrichment
                SET enriched_phone = COALESCE(NULLIF(enriched_phone, ''), ?),
                    enriched_mobile = COALESCE(NULLIF(enriched_mobile, ''), ?),
                    enriched_landline = COALESCE(NULLIF(enriched_landline, ''), ?),
                    enriched_company_phone = COALESCE(NULLIF(enriched_company_phone, ''), ?),
                    enriched_secondary_address = COALESCE(NULLIF(enriched_secondary_address, ''), ?),
                    enriched_contact_note = CASE
                        WHEN enriched_contact_note IS NULL OR TRIM(enriched_contact_note) = ''
                        THEN ?
                        ELSE enriched_contact_note
                    END,
                    evidence_json = CASE
                        WHEN evidence_json IS NULL OR TRIM(evidence_json) = ''
                        THEN ?
                        ELSE evidence_json
                    END,
                    updated_at = ?
                WHERE enrichment_id = ?
                """,
                (
                    change.get("enriched_phone") or "",
                    change.get("enriched_mobile") or "",
                    change.get("enriched_landline") or "",
                    change.get("enriched_company_phone") or "",
                    change.get("enriched_secondary_address") or "",
                    change.get("enriched_contact_note") or "HousePro 聯絡欄位補強；主地址仍以電傳/主清冊為準",
                    json.dumps(note_payload, ensure_ascii=False, sort_keys=True),
                    now,
                    change["enrichment_id"],
                ),
            )
            updated += cur.rowcount
        lm.commit()
    print(f"backup={backup}")
    print(f"updated={updated}")
    print("未改 raw land_master；HousePro 地址只寫 enriched_secondary_address")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backfill enrichment contact fields from HousePro")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run(args.limit, args.apply)


if __name__ == "__main__":
    main()
