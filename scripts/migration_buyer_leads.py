#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Create Layer 3 buyer lead tables in db/land_intel.db.

Buyer leads are market / business development intelligence only. They must not
be joined back into land_master as ownership truth.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "db" / "land_intel.db"

DDL = """
CREATE TABLE IF NOT EXISTS buyer_leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_name TEXT NOT NULL,
    lead_type TEXT NOT NULL DEFAULT 'unknown',
    tier TEXT NOT NULL DEFAULT 'C',
    source_type TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT '',
    source_url TEXT,
    contact_name TEXT,
    phone TEXT,
    email TEXT,
    website TEXT,
    city TEXT,
    district TEXT,
    preferred_land_type TEXT,
    budget_min_wan REAL,
    budget_max_wan REAL,
    area_min_ping REAL,
    area_max_ping REAL,
    confidence INTEGER NOT NULL DEFAULT 50,
    last_seen TEXT,
    note TEXT,
    raw_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(lead_name, source_type, source_name)
);

CREATE TABLE IF NOT EXISTS buyer_interest_areas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_lead_id INTEGER NOT NULL,
    city TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    section_raw TEXT NOT NULL DEFAULT '',
    land_type TEXT NOT NULL DEFAULT '',
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(buyer_lead_id) REFERENCES buyer_leads(id) ON DELETE CASCADE,
    UNIQUE(buyer_lead_id, city, district, section_raw, land_type)
);

CREATE TABLE IF NOT EXISTS buyer_lead_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_lead_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    event_date TEXT,
    city TEXT,
    district TEXT,
    section_raw TEXT,
    land_no TEXT,
    amount_wan REAL,
    source_type TEXT,
    source_name TEXT,
    source_url TEXT,
    note TEXT,
    raw_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(buyer_lead_id) REFERENCES buyer_leads(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_buyer_leads_tier ON buyer_leads(tier);
CREATE INDEX IF NOT EXISTS idx_buyer_leads_source ON buyer_leads(source_type);
CREATE INDEX IF NOT EXISTS idx_buyer_leads_area ON buyer_leads(city, district, preferred_land_type);
CREATE INDEX IF NOT EXISTS idx_buyer_interest_area ON buyer_interest_areas(city, district, section_raw, land_type);
CREATE INDEX IF NOT EXISTS idx_buyer_events_area ON buyer_lead_events(city, district, section_raw, event_date);
"""


def backup_db() -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = DB_PATH.parent / "backups" / f"land_intel_backup_buyer_leads_{ts}.db"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DB_PATH, backup)
    return backup


def run(apply: bool) -> int:
    if not DB_PATH.exists():
        raise SystemExit(f"[錯誤] 找不到 DB：{DB_PATH}")

    print(f"DB: {DB_PATH}")
    print(f"模式: {'APPLY' if apply else 'DRY-RUN'}")
    print("將建立/確認 tables: buyer_leads, buyer_interest_areas, buyer_lead_events")

    if not apply:
        print("[dry-run] 不寫入 DB")
        return 0

    backup = backup_db()
    print(f"備份: {backup}")

    con = sqlite3.connect(DB_PATH)
    try:
        con.executescript(DDL)
        con.commit()
        con.execute("PRAGMA optimize")
        con.commit()
    finally:
        con.close()

    con = sqlite3.connect(DB_PATH)
    try:
        for table in ("buyer_leads", "buyer_interest_areas", "buyer_lead_events"):
            count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"驗證: {table}={count:,}")
    finally:
        con.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="建立買方來源池 Layer 3 tables")
    parser.add_argument("--apply", action="store_true", help="正式寫入 db/land_intel.db（預設 dry-run）")
    args = parser.parse_args()
    return run(apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
