#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Create the identity candidate review table.

This table is for non-strict but useful identity clues. It never changes raw
land_master rows and does not affect /地主 display until a separate verified
workflow promotes evidence into land_master_enrichment.
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"


OPTIONAL_COLUMNS = {
    "reviewed_by": "ALTER TABLE land_master_identity_candidates ADD COLUMN reviewed_by TEXT",
    "reviewed_at": "ALTER TABLE land_master_identity_candidates ADD COLUMN reviewed_at TEXT",
    "review_note": "ALTER TABLE land_master_identity_candidates ADD COLUMN review_note TEXT",
    "candidate_phone": "ALTER TABLE land_master_identity_candidates ADD COLUMN candidate_phone TEXT",
    "candidate_phone_kind": "ALTER TABLE land_master_identity_candidates ADD COLUMN candidate_phone_kind TEXT",
}


def run(apply: bool) -> None:
    conn = sqlite3.connect(str(LAND_MASTER_DB), timeout=20)
    try:
        if not apply:
            exists = conn.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type='table' AND name='land_master_identity_candidates'
                """
            ).fetchone()
            print(f"db={LAND_MASTER_DB}")
            print(f"land_master_identity_candidates={'exists' if exists else 'missing'}")
            print("dry-run: no schema changes")
            return
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS land_master_identity_candidates (
                candidate_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                land_master_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                confidence TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                review_status TEXT NOT NULL DEFAULT 'pending',
                candidate_name TEXT,
                candidate_id_full TEXT,
                candidate_address TEXT,
                match_level TEXT,
                score INTEGER,
                evidence_json TEXT,
                evidence_note TEXT,
                batch_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (land_master_id) REFERENCES land_master(id)
            )
            """
        )
        existing_columns = {row[1] for row in conn.execute("PRAGMA table_info(land_master_identity_candidates)")}
        for column, ddl in OPTIONAL_COLUMNS.items():
            if column not in existing_columns:
                conn.execute(ddl)
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_lmic_land_master_status
                ON land_master_identity_candidates(land_master_id, status, review_status);

            CREATE INDEX IF NOT EXISTS idx_lmic_source_status
                ON land_master_identity_candidates(source, status, review_status);

            CREATE INDEX IF NOT EXISTS idx_lmic_candidate_id
                ON land_master_identity_candidates(candidate_id_full);

            CREATE INDEX IF NOT EXISTS idx_lmic_review_score
                ON land_master_identity_candidates(review_status, status, score DESC, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_lmic_match_review
                ON land_master_identity_candidates(match_level, review_status, status);

            CREATE INDEX IF NOT EXISTS idx_lmic_candidate_name
                ON land_master_identity_candidates(candidate_name);

            CREATE INDEX IF NOT EXISTS idx_lmic_candidate_phone
                ON land_master_identity_candidates(candidate_phone);

            CREATE INDEX IF NOT EXISTS idx_lmic_owner_display
                ON land_master_identity_candidates(
                    land_master_id, status, review_status, score DESC, created_at DESC
                );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_lmic_unique_active_source_candidate
                ON land_master_identity_candidates(land_master_id, source, candidate_id_full, match_level, status)
                WHERE status = 'active'
                  AND candidate_id_full IS NOT NULL
                  AND TRIM(candidate_id_full) <> '';
            """
        )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM land_master_identity_candidates").fetchone()[0]
        print(f"created/verified land_master_identity_candidates rows={count}")
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create identity candidate review table")
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run(apply=args.apply)


if __name__ == "__main__":
    main()
