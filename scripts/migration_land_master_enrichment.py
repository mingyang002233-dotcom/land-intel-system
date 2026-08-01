#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Create the analyzed/enriched master-list layer.

Raw layer:
  land_master / land_master_active stay as the frozen source of truth.

Enriched layer:
  land_master_enrichment stores derived identity/contact candidates.
  land_master_enriched_active exposes display_* fields for operational use.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "database" / "land_master.db"


DDL = [
    """
    CREATE TABLE IF NOT EXISTS land_master_enrichment (
        enrichment_id INTEGER PRIMARY KEY AUTOINCREMENT,
        land_master_id INTEGER NOT NULL,
        source TEXT NOT NULL,
        confidence TEXT,
        status TEXT NOT NULL DEFAULT 'active',
        enriched_name TEXT,
        enriched_id_full TEXT,
        enriched_phone TEXT,
        enriched_address TEXT,
        candidate_name TEXT,
        candidate_id_full TEXT,
        candidate_phone TEXT,
        candidate_address TEXT,
        evidence_json TEXT,
        evidence_note TEXT,
        review_status TEXT,
        batch_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (land_master_id) REFERENCES land_master(id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_lme_land_master_status
    ON land_master_enrichment(land_master_id, status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_lme_source_status
    ON land_master_enrichment(source, status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_lme_candidate_id_full
    ON land_master_enrichment(candidate_id_full)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_lme_unique_active_source_candidate
    ON land_master_enrichment(land_master_id, source, candidate_id_full, status)
    WHERE status = 'active' AND candidate_id_full IS NOT NULL AND TRIM(candidate_id_full) <> ''
    """,
    "DROP VIEW IF EXISTS land_master_enriched_active",
    """
    CREATE VIEW land_master_enriched_active AS
    WITH active_enrichment AS (
        SELECT e.*
        FROM land_master_enrichment e
        JOIN (
            SELECT land_master_id, MAX(enrichment_id) AS enrichment_id
            FROM land_master_enrichment
            WHERE status = 'active'
            GROUP BY land_master_id
        ) latest ON latest.enrichment_id = e.enrichment_id
    )
    SELECT
        lm.*,
        lm.owner_name AS raw_owner_name,
        lm.owner_id_full AS raw_owner_id_full,
        lm.phone AS raw_phone,
        lm.address AS raw_address,
        e.enriched_name,
        e.enriched_id_full,
        e.enriched_phone,
        e.enriched_address,
        COALESCE(NULLIF(e.enriched_name, ''), lm.owner_name) AS display_owner_name,
        COALESCE(NULLIF(e.enriched_id_full, ''), lm.owner_id_full, lm.owner_id_masked) AS display_owner_id,
        COALESCE(NULLIF(e.enriched_id_full, ''), lm.owner_id_full) AS display_owner_id_full,
        COALESCE(NULLIF(e.enriched_phone, ''), lm.phone) AS display_phone,
        COALESCE(NULLIF(e.enriched_address, ''), lm.address) AS display_address,
        e.source AS enrichment_source,
        e.confidence AS enrichment_confidence,
        e.evidence_note AS enrichment_evidence_note,
        e.updated_at AS enrichment_updated_at
    FROM land_master_active lm
    LEFT JOIN active_enrichment e ON e.land_master_id = lm.id
    """,
]

OPTIONAL_COLUMNS = {
    "enriched_mobile": "ALTER TABLE land_master_enrichment ADD COLUMN enriched_mobile TEXT",
    "enriched_landline": "ALTER TABLE land_master_enrichment ADD COLUMN enriched_landline TEXT",
    "enriched_company_phone": "ALTER TABLE land_master_enrichment ADD COLUMN enriched_company_phone TEXT",
    "enriched_secondary_address": "ALTER TABLE land_master_enrichment ADD COLUMN enriched_secondary_address TEXT",
    "enriched_contact_note": "ALTER TABLE land_master_enrichment ADD COLUMN enriched_contact_note TEXT",
}


VIEW_SQL = """
CREATE VIEW land_master_enriched_active AS
WITH active_enrichment AS (
    SELECT e.*
    FROM land_master_enrichment e
    JOIN (
        SELECT land_master_id, MAX(enrichment_id) AS enrichment_id
        FROM land_master_enrichment
        WHERE status = 'active'
        GROUP BY land_master_id
    ) latest ON latest.enrichment_id = e.enrichment_id
)
SELECT
    lm.*,
    lm.owner_name AS raw_owner_name,
    lm.owner_id_full AS raw_owner_id_full,
    lm.phone AS raw_phone,
    lm.address AS raw_address,
    e.enriched_name,
    e.enriched_id_full,
    e.enriched_phone,
    e.enriched_address,
    e.enriched_mobile,
    e.enriched_landline,
    e.enriched_company_phone,
    e.enriched_secondary_address,
    e.enriched_contact_note,
    COALESCE(NULLIF(e.enriched_name, ''), lm.owner_name) AS display_owner_name,
    COALESCE(NULLIF(e.enriched_id_full, ''), lm.owner_id_full, lm.owner_id_masked) AS display_owner_id,
    COALESCE(NULLIF(e.enriched_id_full, ''), lm.owner_id_full) AS display_owner_id_full,
    COALESCE(NULLIF(e.enriched_phone, ''), NULLIF(e.enriched_mobile, ''), NULLIF(e.enriched_landline, ''), lm.phone) AS display_phone,
    COALESCE(NULLIF(e.enriched_address, ''), lm.address) AS display_address,
    e.source AS enrichment_source,
    e.confidence AS enrichment_confidence,
    e.evidence_note AS enrichment_evidence_note,
    e.updated_at AS enrichment_updated_at
FROM land_master_active lm
LEFT JOIN active_enrichment e ON e.land_master_id = lm.id
"""


def backup_db(db_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = db_path.with_name(f"{db_path.stem}_backup_enrichment_{stamp}{db_path.suffix}")
    shutil.copy2(db_path, backup)
    return backup


def run(apply: bool, db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path), timeout=20)
    try:
        active_count = conn.execute("SELECT COUNT(*) FROM land_master_active").fetchone()[0]
        existing = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name IN ('land_master_enrichment', 'land_master_enriched_active')"
        ).fetchone()[0]
        print("land_master enrichment migration")
        print(f"DB: {db_path}")
        print(f"land_master_active rows: {active_count}")
        print(f"existing enrichment objects: {existing}")
        if not apply:
            print("dry-run: schema not changed")
            return

        backup = backup_db(db_path)
        for sql in DDL:
            conn.execute(sql)
        existing_columns = {row[1] for row in conn.execute("PRAGMA table_info(land_master_enrichment)")}
        for column, ddl in OPTIONAL_COLUMNS.items():
            if column not in existing_columns:
                conn.execute(ddl)
        conn.execute("DROP VIEW IF EXISTS land_master_enriched_active")
        conn.execute(VIEW_SQL)
        conn.commit()
        enriched_count = conn.execute("SELECT COUNT(*) FROM land_master_enriched_active").fetchone()[0]
        table_count = conn.execute("SELECT COUNT(*) FROM land_master_enrichment").fetchone()[0]
        print(f"backup: {backup}")
        print(f"land_master_enrichment rows: {table_count}")
        print(f"land_master_enriched_active rows: {enriched_count}")
        if enriched_count != active_count:
            raise RuntimeError(f"view row count mismatch: active={active_count}, enriched={enriched_count}")
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create land_master enrichment table/view")
    parser.add_argument("--apply", action="store_true", help="write schema changes")
    parser.add_argument("--db", default=str(DB_PATH))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run(apply=args.apply, db_path=Path(args.db))


if __name__ == "__main__":
    main()
