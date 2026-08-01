#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Create the official land identity verification staging table.

This table stores official land identity verification results separately from
land_master. It does not overwrite owner IDs, phones, names, or addresses.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"


DDL = """
CREATE TABLE IF NOT EXISTS public_land_identity_verifications (
    verification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    land_master_id INTEGER NOT NULL,
    owner_name TEXT,
    owner_id_masked TEXT,
    candidate_name TEXT,
    candidate_id_no TEXT NOT NULL,
    candidate_score INTEGER,
    candidate_reason TEXT,
    city TEXT,
    district TEXT,
    section_raw TEXT,
    sub_section TEXT,
    land_no_raw TEXT,
    master_address TEXT,
    candidate_address TEXT,
    official_query_text TEXT,
    official_status TEXT NOT NULL DEFAULT '未查',
    verification_source TEXT NOT NULL DEFAULT 'public_land_identity',
    verified_at TEXT,
    verified_by TEXT,
    evidence_note TEXT,
    next_action TEXT,
    manual_note TEXT,
    source_workorder TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(land_master_id, candidate_id_no, verification_source)
);

CREATE INDEX IF NOT EXISTS idx_pliv_land_master_id
    ON public_land_identity_verifications(land_master_id);
CREATE INDEX IF NOT EXISTS idx_pliv_candidate_id
    ON public_land_identity_verifications(candidate_id_no);
CREATE INDEX IF NOT EXISTS idx_pliv_status
    ON public_land_identity_verifications(official_status);
CREATE INDEX IF NOT EXISTS idx_pliv_cadastral
    ON public_land_identity_verifications(city, district, section_raw, sub_section, land_no_raw);
"""


def backup_db() -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = MASTER_DB.with_name(f"land_master_backup_public_land_identity_verifications_{stamp}.db")
    shutil.copy2(MASTER_DB, target)
    return target


def table_exists(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_land_identity_verifications'"
    ).fetchone())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create official land identity verification table")
    parser.add_argument("--apply", action="store_true", help="create table and indexes")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not MASTER_DB.exists():
        raise SystemExit(f"[ERROR] DB not found: {MASTER_DB}")
    with sqlite3.connect(str(MASTER_DB)) as conn:
        before_exists = table_exists(conn)
    print("Official land identity verification migration")
    print(f"db: {MASTER_DB}")
    print(f"table_exists_before: {before_exists}")
    if not args.apply:
        print("dry_run: true")
        print("Use --apply to create the table.")
        return

    backup = backup_db()
    with sqlite3.connect(str(MASTER_DB)) as conn:
        conn.executescript(DDL)
        after_exists = table_exists(conn)
        count = conn.execute("SELECT COUNT(*) FROM public_land_identity_verifications").fetchone()[0]
    print(f"backup: {backup}")
    print(f"table_exists_after: {after_exists}")
    print(f"rows: {count}")


if __name__ == "__main__":
    main()
