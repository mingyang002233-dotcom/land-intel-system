#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Import Windows HousePro derived CSV exports into housepro_derived_intel.db.

Expected CSV filenames are optional; import whatever exists:
- family_person.csv
- family_slots.csv
- spouse_edges.csv
- parent_child_edges.csv
- sibling_edges.csv
- household_edges.csv
- contact_methods_ext.csv
- id_quality.csv
- web_query_results_staging.csv
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from migration_housepro_derived_intel import DEFAULT_DB, create_db


PROJECT_ROOT = Path(__file__).resolve().parent.parent
HOUSEPRO_SYNC_DB = PROJECT_ROOT / "database" / "housepro_sync.db"


TABLE_COLUMNS: dict[str, list[str]] = {
    "family_person": [
        "batch_id", "source_row_id", "id_no", "name", "birth_date",
        "marital_status", "relative_title", "snapshot_rank", "exported_at",
        "imported_at",
    ],
    "family_slots": [
        "batch_id", "source_row_id", "person_id_no", "person_name",
        "marital_status", "relative_title", "slot_no", "related_id_no",
        "related_name", "slot_semantic_hint", "exported_at", "imported_at",
    ],
    "spouse_edges": [
        "batch_id", "person_id_no", "person_name", "spouse_id_no",
        "spouse_name", "confidence", "evidence", "source_row_id",
        "slot_no", "imported_at",
    ],
    "parent_child_edges": [
        "batch_id", "child_id_no", "child_name", "parent_id_no",
        "parent_name", "parent_role_hint", "confidence", "evidence",
        "source_row_id", "slot_no", "imported_at",
    ],
    "sibling_edges": [
        "batch_id", "person_id_no", "person_name", "sibling_id_no",
        "sibling_name", "confidence", "evidence", "source_row_id",
        "slot_no", "imported_at",
    ],
    "household_edges": [
        "batch_id", "person_id_no", "person_name", "related_id_no",
        "related_name", "household_role", "confidence", "evidence",
        "source_row_id", "slot_no", "imported_at",
    ],
    "contact_methods_ext": [
        "batch_id", "id_no", "name", "kind", "value", "normalized_value",
        "source_field", "source", "remarks", "source_pk", "quality_note",
        "exported_at", "imported_at",
    ],
    "id_quality": [
        "batch_id", "id_no_raw", "id_type", "frequency", "reason",
        "source_table", "exported_at", "imported_at",
    ],
    "web_query_results_staging": [
        "batch_id", "workorder_id", "imported_at", "status", "city",
        "district", "section", "land_no", "candidate_id_no",
        "candidate_name", "result_type", "result_summary", "result_payload",
        "source_file", "note",
    ],
}


FILENAME_TO_TABLE = {f"{table}.csv": table for table in TABLE_COLUMNS}


ROC_ID_RE = re.compile(r"^[A-Z][0-9]{9}$")
COMPANY_ID_RE = re.compile(r"^[0-9]{8}$")


def classify_id(value: str) -> tuple[str, str]:
    raw = (value or "").strip()
    if not raw:
        return "empty", "blank id"
    upper = raw.upper()
    if ROC_ID_RE.match(upper):
        if upper in {"R120127178"}:
            return "placeholder", "known high-frequency placeholder"
        return "roc_id", "valid ROC id format"
    if COMPANY_ID_RE.match(raw):
        return "company_id", "valid company uniform-number format"
    if upper in {"NULL", "NONE", "N/A"}:
        return "invalid", "literal null placeholder"
    if raw in {"住家", "公司", "電話", "手機"}:
        return "invalid", "field mapping error"
    if re.match(r"^[0-9]{8}[A-Z]{1,2}$", upper):
        return "invalid", "date-like/card mapping error"
    return "unknown", "unrecognized id format"


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return [dict(row) for row in reader]


def normalize_row(table: str, row: dict[str, str], batch_id: str, imported_at: str) -> dict[str, str]:
    out = {col: (row.get(col, "") or "").strip() for col in TABLE_COLUMNS[table]}
    out["batch_id"] = out.get("batch_id") or batch_id
    out["imported_at"] = out.get("imported_at") or imported_at
    if table == "family_slots" and not out.get("slot_semantic_hint"):
        slot_no = out.get("slot_no")
        out["slot_semantic_hint"] = {
            "2": "child_lookup_hint",
            "3": "spouse_or_sibling_lookup_hint",
        }.get(slot_no, f"unknown_slot_{slot_no}" if slot_no else "")
    if table == "id_quality" and not out.get("id_type"):
        out["id_type"], out["reason"] = classify_id(out.get("id_no_raw", ""))
    return out


def insert_rows(conn: sqlite3.Connection, table: str, rows: list[dict[str, str]], batch_id: str, path: Path, imported_at: str) -> int:
    if not rows:
        return 0
    cols = TABLE_COLUMNS[table]
    sql = f"""
        INSERT OR IGNORE INTO {table} ({",".join(cols)})
        VALUES ({",".join(["?"] * len(cols))})
    """
    normalized = [normalize_row(table, row, batch_id, imported_at) for row in rows]
    before = conn.total_changes
    conn.executemany(sql, [[row.get(col, "") for col in cols] for row in normalized])
    inserted = conn.total_changes - before
    conn.execute(
        """
        INSERT OR IGNORE INTO source_files(batch_id, file_role, file_path, row_count, imported_at)
        VALUES(?,?,?,?,?)
        """,
        (batch_id, table, str(path), len(rows), imported_at),
    )
    return inserted


def import_directory(conn: sqlite3.Connection, input_dir: Path, batch_id: str, source_label: str, note: str) -> dict[str, int]:
    imported_at = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT OR IGNORE INTO import_batches(batch_id, imported_at, source_label, source_path, note)
        VALUES(?,?,?,?,?)
        """,
        (batch_id, imported_at, source_label, str(input_dir), note),
    )
    result: dict[str, int] = {}
    for filename, table in FILENAME_TO_TABLE.items():
        path = input_dir / filename
        if not path.exists():
            continue
        rows = read_csv_rows(path)
        result[table] = insert_rows(conn, table, rows, batch_id, path, imported_at)
    conn.commit()
    return result


def bootstrap_id_quality(
    conn: sqlite3.Connection,
    batch_id: str,
    include_candidates: bool = False,
    include_relationships: bool = False,
) -> int:
    if not HOUSEPRO_SYNC_DB.exists():
        raise SystemExit(f"[ERROR] missing source DB: {HOUSEPRO_SYNC_DB}")
    imported_at = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT OR IGNORE INTO import_batches(batch_id, imported_at, source_label, source_path, note)
        VALUES(?,?,?,?,?)
        """,
        (
            batch_id,
            imported_at,
            "local_housepro_sync_id_quality",
            str(HOUSEPRO_SYNC_DB),
            "Derived from existing Mac housepro_sync id_no columns; no raw Windows export",
        ),
    )
    conn.execute("ATTACH DATABASE ? AS hp", (str(HOUSEPRO_SYNC_DB),))
    ids: dict[str, int] = {}
    sources = [
        ("owner_contacts", "id_no"),
        ("person_index", "id_no"),
    ]
    if include_candidates:
        sources.append(("person_candidates", "id_no"))
    if include_relationships:
        sources.extend([
            ("relationships", "person_id_no"),
            ("relationships", "related_id_no"),
        ])
    for table, col in sources:
        for raw, freq in conn.execute(
            f"""
            SELECT {col}, COUNT(*)
            FROM hp.{table}
            WHERE {col} IS NOT NULL AND {col} <> ''
            GROUP BY {col}
            """
        ):
            ids[raw] = ids.get(raw, 0) + int(freq)
    rows = []
    for raw, freq in ids.items():
        id_type, reason = classify_id(raw)
        rows.append((batch_id, raw, id_type, freq, reason, "housepro_sync", "", imported_at))
    before = conn.total_changes
    conn.executemany(
        """
        INSERT OR IGNORE INTO id_quality(
            batch_id, id_no_raw, id_type, frequency, reason, source_table,
            exported_at, imported_at
        )
        VALUES(?,?,?,?,?,?,?,?)
        """,
        rows,
    )
    conn.commit()
    conn.execute("DETACH DATABASE hp")
    return conn.total_changes - before


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import HousePro derived exports")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--input-dir", type=Path, help="Directory with derived CSV exports")
    parser.add_argument("--batch-id", default=datetime.now().strftime("housepro_derived_%Y%m%d_%H%M%S"))
    parser.add_argument("--source-label", default="windows_housepro_derived_export")
    parser.add_argument("--note", default="")
    parser.add_argument(
        "--bootstrap-id-quality",
        action="store_true",
        help="Build id_quality from existing local housepro_sync.db",
    )
    parser.add_argument(
        "--include-relationship-ids",
        action="store_true",
        help="Also scan 60M-row relationships for id_quality; slower, not needed for first bootstrap",
    )
    parser.add_argument(
        "--include-candidate-ids",
        action="store_true",
        help="Also scan person_candidates for id_quality; slower, optional",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    create_db(args.db)
    conn = sqlite3.connect(str(args.db), timeout=60)
    try:
        did_work = False
        if args.input_dir:
            if not args.input_dir.exists():
                raise SystemExit(f"[ERROR] input dir not found: {args.input_dir}")
            result = import_directory(conn, args.input_dir, args.batch_id, args.source_label, args.note)
            did_work = True
            print("Imported CSV exports:")
            if result:
                for table, inserted in sorted(result.items()):
                    print(f"- {table}: {inserted:,} inserted")
            else:
                print("- no expected CSV files found")
        if args.bootstrap_id_quality:
            inserted = bootstrap_id_quality(
                conn,
                f"{args.batch_id}_id_quality",
                include_candidates=args.include_candidate_ids,
                include_relationships=args.include_relationship_ids,
            )
            did_work = True
            print(f"Bootstrapped id_quality: {inserted:,} inserted")
        if not did_work:
            print("[OK] schema ensured; no import requested")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
