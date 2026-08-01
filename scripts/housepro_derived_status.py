#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Report HousePro derived-intel DB import status."""

from __future__ import annotations

import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"
FULL_USB_DB = PROJECT_ROOT / "database" / "usb_imports" / "housepro_derived_intel_windows_full_20260601.db"


TABLES = [
    "import_batches",
    "family_person",
    "family_slots",
    "spouse_edges",
    "parent_child_edges",
    "sibling_edges",
    "household_edges",
    "contact_methods_ext",
    "id_quality",
    "web_query_workorders",
    "web_query_results_staging",
]


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def report_full_usb_db() -> None:
    if not FULL_USB_DB.exists():
        return
    print()
    print(f"Full USB-derived source DB: {FULL_USB_DB}")
    print("=" * 72)
    print(f"size_gb={FULL_USB_DB.stat().st_size / (1024 ** 3):.2f}")
    conn = sqlite3.connect(str(FULL_USB_DB))
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        print("tables=" + ", ".join(tables))
        export_state_exists = "export_state" in tables
        if export_state_exists:
            print("export_state:")
            for key, value in conn.execute("SELECT key, value FROM export_state ORDER BY key"):
                print(f"- {key}: {value}")
        for table in [
            "housepro_family_person",
            "housepro_family_slots",
            "housepro_contact_methods_ext",
            "housepro_id_quality",
        ]:
            if table in tables:
                print(f"{table:32s} {count(conn, table):>12,}")
        print("note=full source is read-only; do not simplify/drop fields when building derived indexes")
    finally:
        conn.close()


def main() -> int:
    if not DB.exists():
        print(f"[MISSING] {DB}")
        print("Run: python3 scripts/migration_housepro_derived_intel.py")
        return 1
    conn = sqlite3.connect(str(DB))
    try:
        print(f"HousePro derived-intel DB: {DB}")
        print("=" * 72)
        for table in TABLES:
            print(f"{table:28s} {count(conn, table):>12,}")
        print()
        print("id_quality by type:")
        for id_type, c in conn.execute(
            "SELECT id_type, COUNT(*) FROM id_quality GROUP BY id_type ORDER BY COUNT(*) DESC"
        ):
            print(f"- {id_type or '(blank)'}: {c:,}")
        print()
        missing = []
        full_source_note = "full USB source exists; local compact staging not populated yet" if FULL_USB_DB.exists() else "waiting for Windows export"
        if count(conn, "family_slots") == 0 and (
            count(conn, "spouse_edges") == 0
            and count(conn, "parent_child_edges") == 0
            and count(conn, "household_edges") == 0
        ):
            missing.append(f"family_slots / relationship edges: {full_source_note}")
        if count(conn, "contact_methods_ext") == 0:
            missing.append(f"contact_methods_ext: {full_source_note}")
        if count(conn, "web_query_results_staging") == 0:
            missing.append("web_query_results_staging: no Windows web_*.exe results imported yet")
        if missing:
            print("Missing inputs:")
            for item in missing:
                print(f"- {item}")
        report_full_usb_db()
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
