#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a normalized cadastral-key index for realprice land matching.

Layer 3 only: writes to db/land_intel.db, never to land_master.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = PROJECT_ROOT / "db/land_intel.db"


def clean(value: Any) -> str:
    return str(value or "").strip()


def normalize_city(value: Any) -> str:
    return clean(value).replace("臺", "台")


def normalize_section(value: Any) -> str:
    text = clean(value)
    text = re.sub(r"[\(（][^\)）]*[\)）]", "", text).strip()
    return re.sub(r"\s+", "", text)


def normalize_land_no(value: Any) -> str:
    text = clean(value).replace("－", "-").replace("之", "-")
    text = re.sub(r"[^0-9-]", "", text)
    if not text:
        return ""
    if "-" in text:
        main, sub = text.split("-", 1)
        sub = sub or "0"
    elif len(text) == 8 and text.isdigit():
        main, sub = text[:4], text[4:]
    else:
        main, sub = text, "0"
    if not main.isdigit() or not sub.isdigit():
        return text
    return f"{int(main):04d}-{int(sub):04d}"


def land_key(city: Any, district: Any, section: Any, land_no: Any) -> str:
    parts = [
        normalize_city(city),
        clean(district),
        normalize_section(section),
        normalize_land_no(land_no),
    ]
    if not all(parts):
        return ""
    return "|".join(parts)


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS realprice_land_key_index;
        CREATE TABLE realprice_land_key_index (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_key TEXT NOT NULL,
            city TEXT,
            district TEXT,
            section_lookup_name TEXT,
            land_no_norm TEXT,
            trade_date TEXT NOT NULL,
            total_price_wan REAL,
            unit_price_per_ping_wan REAL,
            transaction_target TEXT,
            source_kind TEXT,
            record_id TEXT,
            transaction_id INTEGER,
            detail_id INTEGER,
            match_source TEXT NOT NULL,
            source_file TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
        CREATE INDEX idx_rp_land_key_lookup
            ON realprice_land_key_index(land_key, trade_date DESC);
        CREATE INDEX idx_rp_land_key_sale_lookup
            ON realprice_land_key_index(land_key, source_kind, trade_date DESC);
        CREATE INDEX idx_rp_land_key_cadastral
            ON realprice_land_key_index(city, district, section_lookup_name, land_no_norm, trade_date DESC);
        CREATE INDEX idx_rp_land_key_record
            ON realprice_land_key_index(record_id);
        CREATE INDEX idx_rp_land_key_source_kind
            ON realprice_land_key_index(source_kind, trade_date DESC);
        """
    )


def insert_detail_rows(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT
            t.id AS transaction_id,
            t.record_id,
            t.city,
            t.district,
            COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name) AS section_name,
            d.land_number,
            t.trade_date,
            t.total_price_wan,
            t.unit_price_per_ping_wan,
            t.transaction_target,
            t.source_kind,
            d.id AS detail_id,
            t.source_file
        FROM land_transactions t
        JOIN land_details d ON d.record_id = t.record_id
        WHERE t.trade_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
          AND t.trade_date BETWEEN '1990-01-01' AND date('now', 'localtime')
          AND d.land_number IS NOT NULL
          AND TRIM(d.land_number) <> ''
        """
    ).fetchall()
    payload = []
    for row in rows:
        key = land_key(row["city"], row["district"], row["section_name"], row["land_number"])
        if not key:
            continue
        payload.append(
            (
                key,
                normalize_city(row["city"]),
                clean(row["district"]),
                normalize_section(row["section_name"]),
                normalize_land_no(row["land_number"]),
                row["trade_date"],
                row["total_price_wan"],
                row["unit_price_per_ping_wan"],
                row["transaction_target"],
                row["source_kind"],
                row["record_id"],
                row["transaction_id"],
                row["detail_id"],
                "detail",
                row["source_file"],
            )
        )
    conn.executemany(
        """
        INSERT INTO realprice_land_key_index (
            land_key, city, district, section_lookup_name, land_no_norm,
            trade_date, total_price_wan, unit_price_per_ping_wan,
            transaction_target, source_kind, record_id, transaction_id,
            detail_id, match_source, source_file
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        payload,
    )
    return len(payload)


def insert_main_rows_without_details(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT
            t.id AS transaction_id,
            t.record_id,
            t.city,
            t.district,
            t.section_name,
            t.land_number,
            t.trade_date,
            t.total_price_wan,
            t.unit_price_per_ping_wan,
            t.transaction_target,
            t.source_kind,
            t.source_file
        FROM land_transactions t
        WHERE t.trade_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
          AND t.trade_date BETWEEN '1990-01-01' AND date('now', 'localtime')
          AND t.section_name IS NOT NULL
          AND TRIM(t.section_name) <> ''
          AND t.land_number IS NOT NULL
          AND TRIM(t.land_number) <> ''
          AND NOT EXISTS (
              SELECT 1 FROM land_details d WHERE d.record_id = t.record_id
          )
        """
    ).fetchall()
    payload = []
    for row in rows:
        key = land_key(row["city"], row["district"], row["section_name"], row["land_number"])
        if not key:
            continue
        payload.append(
            (
                key,
                normalize_city(row["city"]),
                clean(row["district"]),
                normalize_section(row["section_name"]),
                normalize_land_no(row["land_number"]),
                row["trade_date"],
                row["total_price_wan"],
                row["unit_price_per_ping_wan"],
                row["transaction_target"],
                row["source_kind"],
                row["record_id"],
                row["transaction_id"],
                None,
                "main",
                row["source_file"],
            )
        )
    conn.executemany(
        """
        INSERT INTO realprice_land_key_index (
            land_key, city, district, section_lookup_name, land_no_norm,
            trade_date, total_price_wan, unit_price_per_ping_wan,
            transaction_target, source_kind, record_id, transaction_id,
            detail_id, match_source, source_file
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        payload,
    )
    return len(payload)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()

    if not args.db.exists():
        raise SystemExit(f"DB not found: {args.db}")

    backup = None
    if not args.no_backup:
        backup = args.db.with_name(f"{args.db.stem}_before_realprice_land_key_index_{datetime.now():%Y%m%d_%H%M%S}.db")
        shutil.copy2(args.db, backup)

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")
        create_schema(conn)
        detail_count = insert_detail_rows(conn)
        main_count = insert_main_rows_without_details(conn)
        conn.execute(
            """
            INSERT INTO import_logs (source_file, records_added, records_skipped, status, message, source_kind, rows_total)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "realprice_land_key_index",
                detail_count + main_count,
                0,
                "ok",
                "normalized cadastral key index for city+district+section+land_no matching",
                "index",
                detail_count + main_count,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f"detail rows indexed: {detail_count:,}")
    print(f"main rows indexed: {main_count:,}")
    print(f"total rows indexed: {detail_count + main_count:,}")
    if backup:
        print(f"backup: {backup}")


if __name__ == "__main__":
    main()
