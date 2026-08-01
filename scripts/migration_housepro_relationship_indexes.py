#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Add compound indexes for HousePro relationship graph traversal.

This migration is intentionally index-only:
- no source rows are modified
- no tables are dropped
- safe to rerun with CREATE INDEX IF NOT EXISTS
"""

from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ACTIVE_V2_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
HOUSEPRO_SYNC_DB = PROJECT_ROOT / "database" / "housepro_sync.db"


INDEXES = {
    ACTIVE_V2_DB: [
        (
            "active_relationship_edges",
            "idx_are_person_related",
            "CREATE INDEX IF NOT EXISTS idx_are_person_related ON active_relationship_edges(person_id_no, related_id_no)",
        ),
        (
            "active_relationship_edges",
            "idx_are_related_person",
            "CREATE INDEX IF NOT EXISTS idx_are_related_person ON active_relationship_edges(related_id_no, person_id_no)",
        ),
        (
            "active_relationship_edges",
            "idx_are_person_type_related",
            "CREATE INDEX IF NOT EXISTS idx_are_person_type_related ON active_relationship_edges(person_id_no, relation_type, related_id_no)",
        ),
        (
            "active_relationship_edges",
            "idx_are_related_type_person",
            "CREATE INDEX IF NOT EXISTS idx_are_related_type_person ON active_relationship_edges(related_id_no, relation_type, person_id_no)",
        ),
        (
            "active_relationship_edges",
            "idx_are_name_type_person",
            "CREATE INDEX IF NOT EXISTS idx_are_name_type_person ON active_relationship_edges(related_name, relation_type, person_id_no)",
        ),
        (
            "active_relationship_contact_methods",
            "idx_arcm_edge",
            "CREATE INDEX IF NOT EXISTS idx_arcm_edge ON active_relationship_contact_methods(edge_id)",
        ),
        (
            "active_relationship_contact_methods",
            "idx_arcm_person_kind_value",
            "CREATE INDEX IF NOT EXISTS idx_arcm_person_kind_value ON active_relationship_contact_methods(person_id_no, kind, value)",
        ),
        (
            "active_relationship_contact_methods",
            "idx_arcm_related_kind_value",
            "CREATE INDEX IF NOT EXISTS idx_arcm_related_kind_value ON active_relationship_contact_methods(related_id_no, kind, value)",
        ),
        (
            "active_relationship_contact_methods",
            "idx_arcm_kind_value_person",
            "CREATE INDEX IF NOT EXISTS idx_arcm_kind_value_person ON active_relationship_contact_methods(kind, value, person_id_no)",
        ),
    ],
    HOUSEPRO_SYNC_DB: [
        (
            "relationships",
            "idx_rel_person_related",
            "CREATE INDEX IF NOT EXISTS idx_rel_person_related ON relationships(person_id_no, related_id_no)",
        ),
        (
            "relationships",
            "idx_rel_related_person",
            "CREATE INDEX IF NOT EXISTS idx_rel_related_person ON relationships(related_id_no, person_id_no)",
        ),
        (
            "relationships",
            "idx_rel_person_type_related",
            "CREATE INDEX IF NOT EXISTS idx_rel_person_type_related ON relationships(person_id_no, relation_type, related_id_no)",
        ),
        (
            "relationships",
            "idx_rel_related_type_person",
            "CREATE INDEX IF NOT EXISTS idx_rel_related_type_person ON relationships(related_id_no, relation_type, person_id_no)",
        ),
        (
            "relationships",
            "idx_rel_name_type_person",
            "CREATE INDEX IF NOT EXISTS idx_rel_name_type_person ON relationships(related_name, relation_type, person_id_no)",
        ),
    ],
}


def existing_indexes(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA index_list({table})").fetchall()}


def table_count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def run(apply: bool) -> None:
    for db_path, specs in INDEXES.items():
        if not db_path.exists():
            print(f"skip missing db: {db_path}")
            continue
        print(f"\nDB: {db_path}")
        conn = sqlite3.connect(str(db_path), timeout=60)
        try:
            conn.execute("PRAGMA busy_timeout=60000")
            for table in sorted({spec[0] for spec in specs}):
                try:
                    print(f"  {table}: rows={table_count(conn, table):,}")
                except sqlite3.Error as exc:
                    print(f"  {table}: unavailable ({exc})")
            for table, name, sql in specs:
                exists = name in existing_indexes(conn, table)
                status = "exists" if exists else "missing"
                print(f"  {name}: {status}")
                if apply and not exists:
                    start = time.time()
                    print(f"    creating...")
                    conn.execute(sql)
                    conn.commit()
                    print(f"    done seconds={time.time() - start:.2f}")
            if not apply:
                print("  dry-run: no indexes created")
        finally:
            conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create HousePro relationship compound indexes")
    parser.add_argument("--apply", action="store_true", help="create missing indexes")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run(apply=args.apply)


if __name__ == "__main__":
    main()
