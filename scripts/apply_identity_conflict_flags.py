#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Materialize identity/name conflict notes into land_master.db.

The source is the final CSV from audit_housepro_usb_name_conflicts.py. This
table is a reference layer for future enrichment. It must not block automatic
identity matching by itself: master/transcript data, full ID, address reverse
lookup, and relationship verification decide the match. USB family names from
conflicted rows are reference-only and must not become canonical names.
"""

from __future__ import annotations

import argparse
import csv
import os
import shutil
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
DEFAULT_OUT = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")

MASTER_ACTIVE_NAME_NOTE = {"MASTER_ACTIVE_CONFLICT"}
USB_NAME_NOTE = {"USB_FAMILY_NAME_CONFLICT", "USB_INTERNAL_MULTI_NAME", "USB_NAME_CONFLICT"}
REFERENCE_ONLY = {"USB_NO_NAME"}


DDL = [
    """
    CREATE TABLE IF NOT EXISTS land_master_identity_conflict_flags (
        flag_id INTEGER PRIMARY KEY AUTOINCREMENT,
        id_no TEXT NOT NULL,
        status TEXT NOT NULL,
        guard_action TEXT NOT NULL,
        recommended_name TEXT,
        master_names TEXT,
        active_names TEXT,
        usb_family_names TEXT,
        usb_contact_name_counts TEXT,
        reason TEXT,
        source_csv TEXT,
        batch_id TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_lmicf_id_active ON land_master_identity_conflict_flags(id_no, active)",
    "CREATE INDEX IF NOT EXISTS idx_lmicf_action_active ON land_master_identity_conflict_flags(guard_action, active)",
]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(LAND_MASTER_DB), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def guard_action(status: str) -> str:
    if status in MASTER_ACTIVE_NAME_NOTE:
        return "name_conflict_reference"
    if status in USB_NAME_NOTE:
        return "usb_family_name_reference_only"
    if status in REFERENCE_ONLY:
        return "reference_only"
    return "review"


def read_flags(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    flags = []
    for row in rows:
        status = row.get("status", "")
        flags.append({
            "id_no": (row.get("id_no") or "").strip().upper(),
            "status": status,
            "guard_action": guard_action(status),
            "recommended_name": row.get("recommended_name", ""),
            "master_names": row.get("master_names", ""),
            "active_names": row.get("active_names", ""),
            "usb_family_names": row.get("usb_family_names", ""),
            "usb_contact_name_counts": row.get("usb_contact_name_counts", ""),
            "reason": row.get("reason", ""),
        })
    return [flag for flag in flags if flag["id_no"]]


def export_dryrun(flags: list[dict[str, str]], batch_id: str) -> Path:
    DEFAULT_OUT.mkdir(parents=True, exist_ok=True)
    path = DEFAULT_OUT / f"身份姓名衝突註記_dryrun_{batch_id}.csv"
    fields = [
        "id_no",
        "status",
        "guard_action",
        "recommended_name",
        "master_names",
        "active_names",
        "usb_family_names",
        "usb_contact_name_counts",
        "reason",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(flags)
    return path


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_identity_conflict_flags_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def apply_flags(conn: sqlite3.Connection, flags: list[dict[str, str]], source_csv: Path, batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with conn:
        for ddl in DDL:
            conn.execute(ddl)
        conn.execute("UPDATE land_master_identity_conflict_flags SET active = 0, updated_at = ? WHERE active = 1", (now,))
        conn.executemany(
            """
            INSERT INTO land_master_identity_conflict_flags (
                id_no, status, guard_action, recommended_name, master_names,
                active_names, usb_family_names, usb_contact_name_counts, reason,
                source_csv, batch_id, active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            [
                (
                    flag["id_no"],
                    flag["status"],
                    flag["guard_action"],
                    flag["recommended_name"],
                    flag["master_names"],
                    flag["active_names"],
                    flag["usb_family_names"],
                    flag["usb_contact_name_counts"],
                    flag["reason"],
                    str(source_csv),
                    batch_id,
                    now,
                    now,
                )
                for flag in flags
            ],
        )
    return len(flags)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply identity/name conflict guard flags.")
    parser.add_argument("--summary-csv", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = "identity_conflict_flags_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    flags = read_flags(args.summary_csv)
    dryrun = export_dryrun(flags, batch_id)
    counts = Counter(flag["guard_action"] for flag in flags)
    print("Identity conflict flags")
    print("=" * 72)
    print(f"summary_csv={args.summary_csv}")
    print(f"dryrun={dryrun}")
    print(f"flags={len(flags)}")
    for action, count in counts.most_common():
        print(f"- {action}: {count}")
    if not args.apply:
        print("land_master.db：未寫入（dry-run）")
        return 0
    if os.environ.get("ALLOW_IDENTITY_CONFLICT_FLAGS") != "1":
        raise SystemExit("[ERROR] --apply requires ALLOW_IDENTITY_CONFLICT_FLAGS=1")
    backup = backup_db(batch_id)
    conn = connect()
    try:
        inserted = apply_flags(conn, flags, args.summary_csv, batch_id)
    finally:
        conn.close()
    print(f"backup={backup}")
    print(f"inserted={inserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
