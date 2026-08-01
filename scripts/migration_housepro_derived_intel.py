#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Create the HousePro derived intelligence database.

This DB is a Layer 2 derived-index receiver for Windows HousePro exports. It
does not replace housepro_sync.db or housepro_active_v2.db, and it must never
write land_master.db directly.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS import_batches (
    batch_id TEXT PRIMARY KEY,
    imported_at TEXT NOT NULL,
    source_label TEXT,
    source_path TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS source_files (
    source_file_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    file_role TEXT NOT NULL,
    file_path TEXT NOT NULL,
    row_count INTEGER DEFAULT 0,
    imported_at TEXT NOT NULL,
    UNIQUE(batch_id, file_role, file_path)
);

CREATE TABLE IF NOT EXISTS family_person (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    source_row_id TEXT NOT NULL,
    id_no TEXT,
    name TEXT,
    birth_date TEXT,
    marital_status TEXT,
    relative_title TEXT,
    snapshot_rank INTEGER,
    exported_at TEXT,
    imported_at TEXT NOT NULL,
    UNIQUE(batch_id, source_row_id)
);

CREATE TABLE IF NOT EXISTS family_slots (
    slot_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    source_row_id TEXT NOT NULL,
    person_id_no TEXT,
    person_name TEXT,
    marital_status TEXT,
    relative_title TEXT,
    slot_no INTEGER NOT NULL,
    related_id_no TEXT,
    related_name TEXT,
    slot_semantic_hint TEXT,
    exported_at TEXT,
    imported_at TEXT NOT NULL,
    UNIQUE(batch_id, source_row_id, slot_no)
);

CREATE TABLE IF NOT EXISTS spouse_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    person_id_no TEXT,
    person_name TEXT,
    spouse_id_no TEXT,
    spouse_name TEXT,
    confidence TEXT,
    evidence TEXT,
    source_row_id TEXT,
    slot_no INTEGER,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parent_child_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    child_id_no TEXT,
    child_name TEXT,
    parent_id_no TEXT,
    parent_name TEXT,
    parent_role_hint TEXT,
    confidence TEXT,
    evidence TEXT,
    source_row_id TEXT,
    slot_no INTEGER,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sibling_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    person_id_no TEXT,
    person_name TEXT,
    sibling_id_no TEXT,
    sibling_name TEXT,
    confidence TEXT,
    evidence TEXT,
    source_row_id TEXT,
    slot_no INTEGER,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS household_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    person_id_no TEXT,
    person_name TEXT,
    related_id_no TEXT,
    related_name TEXT,
    household_role TEXT,
    confidence TEXT,
    evidence TEXT,
    source_row_id TEXT,
    slot_no INTEGER,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_methods_ext (
    contact_ext_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    id_no TEXT,
    name TEXT,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    normalized_value TEXT,
    source_field TEXT,
    source TEXT,
    remarks TEXT,
    source_pk TEXT,
    quality_note TEXT,
    exported_at TEXT,
    imported_at TEXT NOT NULL,
    UNIQUE(batch_id, id_no, kind, value, source_field, source_pk)
);

CREATE TABLE IF NOT EXISTS id_quality (
    id_quality_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    id_no_raw TEXT NOT NULL,
    id_type TEXT NOT NULL,
    frequency INTEGER DEFAULT 1,
    reason TEXT,
    source_table TEXT,
    exported_at TEXT,
    imported_at TEXT NOT NULL,
    UNIQUE(batch_id, id_no_raw, source_table)
);

CREATE TABLE IF NOT EXISTS web_query_workorders (
    workorder_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    city TEXT,
    district TEXT,
    section TEXT,
    land_no TEXT,
    building_no TEXT,
    candidate_id_no TEXT,
    candidate_name TEXT,
    purpose TEXT,
    source_ref TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS web_query_results_staging (
    result_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT,
    workorder_id INTEGER,
    imported_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review',
    city TEXT,
    district TEXT,
    section TEXT,
    land_no TEXT,
    candidate_id_no TEXT,
    candidate_name TEXT,
    result_type TEXT,
    result_summary TEXT,
    result_payload TEXT,
    source_file TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS relationship_id_candidates (
    candidate_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    source TEXT NOT NULL DEFAULT 'master_scoped_relationship_resolution',
    anchor_id_no TEXT NOT NULL,
    anchor_name TEXT,
    relation_type TEXT NOT NULL,
    related_name TEXT NOT NULL,
    candidate_related_id_no TEXT,
    candidate_related_name TEXT,
    candidate_count INTEGER DEFAULT 0,
    confidence TEXT,
    score INTEGER DEFAULT 0,
    evidence_json TEXT,
    evidence_note TEXT,
    source_edge_table TEXT,
    source_edge_id INTEGER,
    UNIQUE(source, anchor_id_no, relation_type, related_name, candidate_related_id_no, source_edge_table, source_edge_id)
);
"""


INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_fp_id_no ON family_person(id_no);
CREATE INDEX IF NOT EXISTS idx_fp_name ON family_person(name);
CREATE INDEX IF NOT EXISTS idx_fp_title ON family_person(relative_title);
CREATE INDEX IF NOT EXISTS idx_fp_batch ON family_person(batch_id);

CREATE INDEX IF NOT EXISTS idx_fs_person ON family_slots(person_id_no);
CREATE INDEX IF NOT EXISTS idx_fs_related ON family_slots(related_id_no);
CREATE INDEX IF NOT EXISTS idx_fs_related_name ON family_slots(related_name);
CREATE INDEX IF NOT EXISTS idx_fs_slot ON family_slots(slot_no);
CREATE INDEX IF NOT EXISTS idx_fs_hint ON family_slots(slot_semantic_hint);
CREATE INDEX IF NOT EXISTS idx_fs_batch ON family_slots(batch_id);

CREATE INDEX IF NOT EXISTS idx_spouse_person ON spouse_edges(person_id_no);
CREATE INDEX IF NOT EXISTS idx_spouse_spouse ON spouse_edges(spouse_id_no);
CREATE INDEX IF NOT EXISTS idx_spouse_name ON spouse_edges(spouse_name);

CREATE INDEX IF NOT EXISTS idx_parent_child ON parent_child_edges(child_id_no);
CREATE INDEX IF NOT EXISTS idx_parent_parent ON parent_child_edges(parent_id_no);
CREATE INDEX IF NOT EXISTS idx_sibling_person ON sibling_edges(person_id_no);
CREATE INDEX IF NOT EXISTS idx_sibling_sibling ON sibling_edges(sibling_id_no);
CREATE INDEX IF NOT EXISTS idx_household_person ON household_edges(person_id_no);
CREATE INDEX IF NOT EXISTS idx_household_related ON household_edges(related_id_no);

CREATE INDEX IF NOT EXISTS idx_cme_id_no ON contact_methods_ext(id_no);
CREATE INDEX IF NOT EXISTS idx_cme_kind_value ON contact_methods_ext(kind, normalized_value);
CREATE INDEX IF NOT EXISTS idx_cme_value ON contact_methods_ext(value);
CREATE INDEX IF NOT EXISTS idx_cme_name ON contact_methods_ext(name);
CREATE INDEX IF NOT EXISTS idx_cme_source_field ON contact_methods_ext(source_field);

CREATE INDEX IF NOT EXISTS idx_idq_raw ON id_quality(id_no_raw);
CREATE INDEX IF NOT EXISTS idx_idq_type ON id_quality(id_type);

CREATE INDEX IF NOT EXISTS idx_web_work_status ON web_query_workorders(status);
CREATE INDEX IF NOT EXISTS idx_web_work_land ON web_query_workorders(city, district, section, land_no);
CREATE INDEX IF NOT EXISTS idx_web_result_status ON web_query_results_staging(status);
CREATE INDEX IF NOT EXISTS idx_web_result_land ON web_query_results_staging(city, district, section, land_no);

CREATE INDEX IF NOT EXISTS idx_rel_candidate_anchor ON relationship_id_candidates(anchor_id_no);
CREATE INDEX IF NOT EXISTS idx_rel_candidate_related_name ON relationship_id_candidates(related_name);
CREATE INDEX IF NOT EXISTS idx_rel_candidate_related_id ON relationship_id_candidates(candidate_related_id_no);
CREATE INDEX IF NOT EXISTS idx_rel_candidate_status ON relationship_id_candidates(status, confidence, score);
CREATE INDEX IF NOT EXISTS idx_rel_candidate_type ON relationship_id_candidates(relation_type);
"""


def create_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=60)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(INDEX_SQL)
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT OR IGNORE INTO import_batches(batch_id, imported_at, source_label, note)
            VALUES('schema_bootstrap', ?, 'migration_housepro_derived_intel.py',
                   'Schema bootstrap only; no Windows-derived data imported')
            """,
            (now,),
        )
        conn.commit()
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create HousePro derived intelligence DB")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    create_db(args.db)
    print(f"[OK] ensured derived DB schema: {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
