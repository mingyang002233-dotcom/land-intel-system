#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Import HousePro no-ID contact leads into active v2.

This stores CRM leads that have usable name/phone/address but no valid ROC ID.
They are for fuzzy/case/manual tracing only and must never be treated as
land_master identity confirmation.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ACTIVE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"

REQUIRED_COLUMNS = {"name", "phone"}


def digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def normalize_name(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "").strip()


def normalized_phone_candidates(value: str | None) -> str:
    phone = digits(value)
    if not phone:
        return ""
    variants = [phone]
    if phone.startswith("0") and len(phone) >= 4:
        variants.append(phone[1:])
    elif 7 <= len(phone) <= 11:
        variants.insert(0, "0" + phone)
    return ",".join(dict.fromkeys(variants))


def connect() -> sqlite3.Connection:
    if not ACTIVE_DB.exists():
        raise SystemExit(f"[ERROR] active v2 DB not found: {ACTIVE_DB}")
    conn = sqlite3.connect(str(ACTIVE_DB), timeout=60)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS no_id_contacts (
            no_id_contact_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            name_norm TEXT,
            phone TEXT,
            mobile TEXT,
            phone_norm TEXT,
            mobile_norm TEXT,
            address TEXT,
            id_no_raw TEXT,
            cardid_type TEXT,
            source_db_path TEXT,
            source_table TEXT,
            source_pk TEXT,
            source_group TEXT,
            lead_type TEXT DEFAULT 'no_id_contact',
            source_count INTEGER DEFAULT 1,
            confidence TEXT DEFAULT 'no-id-lead',
            note TEXT,
            imported_at TEXT NOT NULL,
            UNIQUE(name_norm, phone_norm, mobile_norm, address, id_no_raw, source_db_path, source_table, source_pk)
        );

        CREATE INDEX IF NOT EXISTS idx_noid_name_norm ON no_id_contacts(name_norm);
        CREATE INDEX IF NOT EXISTS idx_noid_phone_norm ON no_id_contacts(phone_norm);
        CREATE INDEX IF NOT EXISTS idx_noid_mobile_norm ON no_id_contacts(mobile_norm);
        CREATE INDEX IF NOT EXISTS idx_noid_address ON no_id_contacts(address);
        """
    )


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return bool(row)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = set(reader.fieldnames or [])
        missing = REQUIRED_COLUMNS - fieldnames
        if missing:
            raise SystemExit(f"[ERROR] CSV missing required columns: {', '.join(sorted(missing))}")
        return [{k: (v or "").strip() for k, v in row.items()} for row in reader]


def normalize_row(row: dict[str, str], imported_at: str) -> dict[str, object]:
    phone = row.get("phone", "")
    mobile = row.get("mobile", "")
    id_no_raw = row.get("id_no_raw", "").strip()
    source_group_text = row.get("source_group", "").strip()
    note = row.get("note", "").strip()
    lead_type = row.get("lead_type", "").strip()
    if not lead_type:
        broker_text = f"{id_no_raw} {source_group_text} {note}"
        lead_type = "broker_contact" if "仲介" in broker_text else "no_id_contact"
    source_count = row.get("source_count", "1") or "1"
    try:
        source_count_int = max(1, int(float(source_count)))
    except ValueError:
        source_count_int = 1
    return {
        "name": row.get("name", "").strip(),
        "name_norm": normalize_name(row.get("name", "")),
        "phone": phone,
        "mobile": mobile,
        "phone_norm": normalized_phone_candidates(phone),
        "mobile_norm": normalized_phone_candidates(mobile),
        "address": row.get("address", "").strip(),
        "id_no_raw": id_no_raw,
        "cardid_type": row.get("cardid_type", "").strip(),
        "source_db_path": row.get("source_db_path", "").strip(),
        "source_table": row.get("source_table", "").strip(),
        "source_pk": row.get("source_pk", "").strip(),
        "source_group": source_group_text,
        "lead_type": lead_type,
        "source_count": source_count_int,
        "confidence": row.get("confidence", "").strip() or "no-id-lead",
        "note": note,
        "imported_at": imported_at,
    }


def import_rows(conn: sqlite3.Connection, rows: list[dict[str, str]], *, apply: bool) -> tuple[int, int]:
    imported_at = datetime.now().isoformat(timespec="seconds")
    normalized = [normalize_row(row, imported_at) for row in rows]
    valid = [
        row for row in normalized
        if row["name_norm"] and (row["phone_norm"] or row["mobile_norm"])
    ]
    if not apply:
        return len(valid), 0

    ensure_schema(conn)
    before = conn.total_changes
    conn.executemany(
        """
        INSERT OR IGNORE INTO no_id_contacts (
            name, name_norm, phone, mobile, phone_norm, mobile_norm, address,
            id_no_raw, cardid_type, source_db_path, source_table, source_pk,
            source_group, lead_type, source_count, confidence, note, imported_at
        ) VALUES (
            :name, :name_norm, :phone, :mobile, :phone_norm, :mobile_norm, :address,
            :id_no_raw, :cardid_type, :source_db_path, :source_table, :source_pk,
            :source_group, :lead_type, :source_count, :confidence, :note, :imported_at
        )
        """,
        valid,
    )
    conn.commit()
    return len(valid), conn.total_changes - before


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import no-ID HousePro contact leads")
    parser.add_argument("csv_path", type=Path, help="UTF-8 CSV exported from Windows/raw HousePro search")
    parser.add_argument("--apply", action="store_true", help="write into database/housepro_active_v2.db")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    rows = read_csv(args.csv_path)
    with connect() as conn:
        existed = table_exists(conn, "no_id_contacts")
        valid_count, inserted_count = import_rows(conn, rows, apply=args.apply)
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"HousePro no-ID import {mode}")
    print(f"csv: {args.csv_path}")
    print(f"target: {ACTIVE_DB}")
    print(f"table_existed_before: {existed}")
    print(f"valid_rows: {valid_count}")
    if args.apply:
        print(f"inserted_rows: {inserted_count}")
    else:
        print("land_master_written: false")
        print("Use --apply to import into no_id_contacts.")


if __name__ == "__main__":
    main()
