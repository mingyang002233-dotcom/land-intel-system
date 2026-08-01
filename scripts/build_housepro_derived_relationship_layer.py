#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a scoped HousePro relationship layer from the full USB-derived DB.

The full USB DB stays read-only. This script extracts only IDs that are useful
to land operations into database/housepro_derived_intel.db:
- active/enriched master-list full IDs
- pending candidate full IDs
- optional manually supplied IDs

It does not write land_master.db.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterable

from migration_housepro_derived_intel import DEFAULT_DB as DERIVED_DB
from migration_housepro_derived_intel import create_db


PROJECT_ROOT = Path(__file__).resolve().parent.parent
USB_DB = PROJECT_ROOT / "database" / "usb_imports" / "housepro_derived_intel_windows_full_20260601.db"
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
BATCH_PREFIX = "usb_scoped_relationship_"
FULL_ID = re.compile(r"^[A-Z][12]\d{8}$")


def normalize_id(value: str | None) -> str:
    return (value or "").strip().upper()


def is_full_id(value: str | None) -> bool:
    return bool(FULL_ID.match(normalize_id(value)))


def connect(path: Path, *, ro: bool = False) -> sqlite3.Connection:
    if ro:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    else:
        conn = sqlite3.connect(str(path), timeout=60)
    conn.row_factory = sqlite3.Row
    return conn


def chunks(values: list[str], size: int) -> Iterable[list[str]]:
    for idx in range(0, len(values), size):
        yield values[idx : idx + size]


def collect_target_ids(extra_ids: list[str]) -> list[str]:
    ids: set[str] = {normalize_id(value) for value in extra_ids if is_full_id(value)}
    with connect(LAND_MASTER_DB, ro=True) as conn:
        queries = [
            """
            SELECT display_owner_id_full AS id_no
            FROM land_master_enriched_active
            WHERE display_owner_id_full GLOB '[A-Z][12][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
            """,
            """
            SELECT candidate_id_full AS id_no
            FROM land_master_identity_candidates
            WHERE candidate_id_full GLOB '[A-Z][12][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
              AND status = 'active'
            """,
        ]
        for sql in queries:
            for row in conn.execute(sql):
                value = normalize_id(row["id_no"])
                if is_full_id(value):
                    ids.add(value)
    return sorted(ids)


def fetch_direct_slots(src: sqlite3.Connection, id_batch: list[str]) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in id_batch)
    return src.execute(
        f"""
        SELECT source_row_id, person_id_no, person_name, marital_status,
               relative_title, slot_no, related_id_no, related_name,
               slot_semantic_hint, exported_at
        FROM housepro_family_slots
        WHERE person_id_no IN ({placeholders})
          AND slot_no IN (1, 2, 3)
          AND (
            TRIM(COALESCE(related_id_no, '')) != ''
            OR TRIM(COALESCE(related_name, '')) != ''
          )
        """,
        id_batch,
    ).fetchall()


def fetch_reverse_slots(src: sqlite3.Connection, id_batch: list[str]) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in id_batch)
    return src.execute(
        f"""
        SELECT source_row_id, person_id_no, person_name, marital_status,
               relative_title, slot_no, related_id_no, related_name,
               slot_semantic_hint, exported_at
        FROM housepro_family_slots
        WHERE related_id_no IN ({placeholders})
          AND slot_no IN (2, 3)
          AND TRIM(COALESCE(person_id_no, '')) != ''
        """,
        id_batch,
    ).fetchall()


def parent_role_hint(slot_no: int, related_id: str | None) -> str:
    sex = normalize_id(related_id)[1:2]
    if slot_no == 2:
        return "slot2_parent_or_upper_male" if sex == "1" else "slot2_parent_or_upper"
    if slot_no == 3:
        return "slot3_parent_or_upper_female" if sex == "2" else "slot3_parent_or_upper"
    return f"slot{slot_no}_upper"


def backup_db(batch_id: str) -> Path:
    backup = DERIVED_DB.with_name(f"housepro_derived_intel_backup_{batch_id}.db")
    shutil.copy2(DERIVED_DB, backup)
    return backup


def clear_previous_batches(conn: sqlite3.Connection) -> int:
    batches = [
        row["batch_id"]
        for row in conn.execute(
            "SELECT batch_id FROM import_batches WHERE batch_id LIKE ?",
            (BATCH_PREFIX + "%",),
        )
    ]
    if not batches:
        return 0
    placeholders = ",".join("?" for _ in batches)
    for table in ("spouse_edges", "parent_child_edges", "household_edges", "source_files"):
        conn.execute(f"DELETE FROM {table} WHERE batch_id IN ({placeholders})", batches)
    conn.execute(f"DELETE FROM import_batches WHERE batch_id IN ({placeholders})", batches)
    return len(batches)


def insert_rows(
    dst: sqlite3.Connection,
    *,
    batch_id: str,
    direct_rows: list[sqlite3.Row],
    reverse_rows: list[sqlite3.Row],
    imported_at: str,
) -> dict[str, int]:
    spouse_rows = []
    parent_rows = []
    household_rows = []
    for row in direct_rows:
        slot_no = int(row["slot_no"])
        related_name = (row["related_name"] or "").strip()
        related_id = normalize_id(row["related_id_no"])
        marital = (row["marital_status"] or "").strip()
        if slot_no == 1 and marital in {"有偶", "已婚"} and (related_name or related_id):
            spouse_rows.append(
                (
                    batch_id,
                    normalize_id(row["person_id_no"]),
                    row["person_name"],
                    related_id,
                    related_name,
                    "spouse_name_slot1",
                    "slot1 with marital_status; spouse ID may be blank; source remains USB family slot",
                    str(row["source_row_id"]),
                    slot_no,
                    imported_at,
                )
            )
        elif slot_no in {2, 3}:
            parent_rows.append(
                (
                    batch_id,
                    normalize_id(row["person_id_no"]),
                    row["person_name"],
                    related_id,
                    related_name,
                    parent_role_hint(slot_no, related_id),
                    "parent_or_upper_slot_inferred",
                    "slot2/slot3 upper-family clue; preserve source evidence, do not treat name as canonical",
                    str(row["source_row_id"]),
                    slot_no,
                    imported_at,
                )
            )

    for row in reverse_rows:
        household_rows.append(
            (
                batch_id,
                normalize_id(row["related_id_no"]),
                row["related_name"],
                normalize_id(row["person_id_no"]),
                row["person_name"],
                f"reverse_slot{row['slot_no']}_{row['relative_title'] or 'related'}",
                "reverse_family_slot",
                "reverse lookup from USB family slot; relation direction depends on original household title",
                str(row["source_row_id"]),
                int(row["slot_no"]),
                imported_at,
            )
        )

    if spouse_rows:
        dst.executemany(
            """
            INSERT INTO spouse_edges (
                batch_id, person_id_no, person_name, spouse_id_no, spouse_name,
                confidence, evidence, source_row_id, slot_no, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            spouse_rows,
        )
    if parent_rows:
        dst.executemany(
            """
            INSERT INTO parent_child_edges (
                batch_id, child_id_no, child_name, parent_id_no, parent_name,
                parent_role_hint, confidence, evidence, source_row_id, slot_no, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            parent_rows,
        )
    if household_rows:
        dst.executemany(
            """
            INSERT INTO household_edges (
                batch_id, person_id_no, person_name, related_id_no, related_name,
                household_role, confidence, evidence, source_row_id, slot_no, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            household_rows,
        )
    return {
        "spouse_edges": len(spouse_rows),
        "parent_child_edges": len(parent_rows),
        "household_edges": len(household_rows),
    }


def build(args: argparse.Namespace) -> dict[str, object]:
    if not USB_DB.exists():
        raise SystemExit(f"[ERROR] missing USB DB: {USB_DB}")
    create_db(DERIVED_DB)
    target_ids = collect_target_ids(args.id)
    if args.limit:
        target_ids = target_ids[: args.limit]
    batch_id = BATCH_PREFIX + datetime.now().strftime("%Y%m%d_%H%M%S")
    imported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    totals = {"spouse_edges": 0, "parent_child_edges": 0, "household_edges": 0}
    sample: list[dict[str, object]] = []

    if args.dry_run:
        with connect(USB_DB, ro=True) as src:
            for id_batch in chunks(target_ids, args.chunk_size):
                direct = fetch_direct_slots(src, id_batch)
                reverse = fetch_reverse_slots(src, id_batch)
                for row in direct:
                    slot_no = int(row["slot_no"])
                    if slot_no == 1 and (row["marital_status"] or "").strip() in {"有偶", "已婚"}:
                        totals["spouse_edges"] += 1
                    elif slot_no in {2, 3}:
                        totals["parent_child_edges"] += 1
                totals["household_edges"] += len(reverse)
                for row in (direct + reverse)[: max(0, args.sample - len(sample))]:
                    sample.append({key: row[key] for key in row.keys()})
                if args.sample and len(sample) >= args.sample and args.fast_sample:
                    break
        return {"batch_id": batch_id, "target_ids": len(target_ids), **totals, "sample": sample}

    backup = backup_db(batch_id)
    with connect(DERIVED_DB) as dst, connect(USB_DB, ro=True) as src:
        cleared_batches = clear_previous_batches(dst) if args.replace else 0
        dst.execute(
            """
            INSERT INTO import_batches(batch_id, imported_at, source_label, source_path, note)
            VALUES (?, ?, 'USB scoped relationship layer', ?, ?)
            """,
            (
                batch_id,
                imported_at,
                str(USB_DB),
                f"target_ids={len(target_ids)}; replace_previous={args.replace}; cleared_batches={cleared_batches}",
            ),
        )
        dst.execute(
            """
            INSERT INTO source_files(batch_id, file_role, file_path, row_count, imported_at)
            VALUES (?, 'target_ids', 'land_master_enriched_active + land_master_identity_candidates', ?, ?)
            """,
            (batch_id, len(target_ids), imported_at),
        )
        for id_batch in chunks(target_ids, args.chunk_size):
            counts = insert_rows(
                dst,
                batch_id=batch_id,
                direct_rows=fetch_direct_slots(src, id_batch),
                reverse_rows=fetch_reverse_slots(src, id_batch),
                imported_at=imported_at,
            )
            for key, value in counts.items():
                totals[key] += value
        dst.commit()
    return {"batch_id": batch_id, "backup": str(backup), "target_ids": len(target_ids), **totals}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build scoped USB HousePro relationship layer")
    parser.add_argument("--apply", action="store_true", help="write derived relationship rows")
    parser.add_argument("--replace", action="store_true", help="replace previous usb_scoped_relationship batches")
    parser.add_argument("--id", action="append", default=[], help="extra full ID to include; can repeat")
    parser.add_argument("--limit", type=int, default=0, help="limit target IDs for testing")
    parser.add_argument("--chunk-size", type=int, default=500)
    parser.add_argument("--sample", type=int, default=8)
    parser.add_argument("--fast-sample", action="store_true", help="dry-run only first chunk once sample is filled")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.dry_run = not args.apply
    result = build(args)
    print("USB HousePro scoped relationship layer")
    print("=" * 72)
    for key, value in result.items():
        if key == "sample":
            print("sample:")
            for row in value:  # type: ignore[assignment]
                print(f"- {row}")
        else:
            print(f"{key}={value}")
    if args.dry_run:
        print("dry-run：未寫入 housepro_derived_intel.db")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
