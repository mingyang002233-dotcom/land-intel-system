#!/usr/bin/env python3
"""
Read-only LAND system dashboard.

This is the daily operator view: it summarizes the three DB layers, scheduled
update status, Telegram process state, and the latest Git handoff point.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MASTER_DB = PROJECT_ROOT / "data/database/land_master.db"
INTEL_DB = PROJECT_ROOT / "db/land_intel.db"
HOUSEPRO_DIR = PROJECT_ROOT / "database"
HOUSEPRO_SYNC_DB = PROJECT_ROOT / "database/housepro_sync.db"
HOUSEPRO_ACTIVE_V2_DB = PROJECT_ROOT / "database/housepro_active_v2.db"
HOUSEPRO_DERIVED_INTEL_DB = PROJECT_ROOT / "database/housepro_derived_intel.db"
HOUSEPRO_USB_ADDRESS_SEARCH_DB = PROJECT_ROOT / "database/housepro_usb_address_search.db"
HOUSEPRO_IDENTITY_SEARCH_DB = PROJECT_ROOT / "database/housepro_identity_search.db"
HOUSEPRO_ADDRESS_SEARCH_DB = PROJECT_ROOT / "database/housepro_address_search.db"
HOUSEPRO_WINDOWS_FULL_DERIVED_DB = PROJECT_ROOT / "database/usb_imports/housepro_derived_intel_windows_full_20260601.db"
TELEGRAM_LOCK = PROJECT_ROOT / "logs/telegram-query-bot.lock"


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> object:
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else None


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?",
            (table,),
        ).fetchone()
    )


def table_count(path: Path, table: str) -> object:
    if not path.exists():
        return None
    with connect_ro(path) as conn:
        if not table_exists(conn, table):
            return None
        return scalar(conn, f'SELECT COUNT(*) FROM "{table}"')


def fmt_count(value: object) -> str:
    if value is None:
        return "—"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def db_size(path: Path) -> str:
    if not path.exists():
        return "missing"
    size = path.stat().st_size
    if size >= 1024**3:
        return f"{size / 1024**3:.1f}G"
    if size >= 1024**2:
        return f"{size / 1024**2:.1f}M"
    return f"{size / 1024:.1f}K"


def git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "log", "-1", "--oneline"],
            cwd=PROJECT_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "—"


def git_dirty() -> str:
    try:
        out = subprocess.check_output(
            ["git", "status", "--short"],
            cwd=PROJECT_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        lines = [line for line in out.splitlines() if line.strip()]
        return "clean" if not lines else f"dirty ({len(lines)} changes)"
    except Exception:
        return "—"


def process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def telegram_status() -> str:
    if not TELEGRAM_LOCK.exists():
        return "no lock"
    text = TELEGRAM_LOCK.read_text(encoding="utf-8", errors="replace").strip()
    if not text.isdigit():
        return f"bad lock: {text!r}"
    pid = int(text)
    return f"alive pid {pid}" if process_alive(pid) else f"stale pid {pid}"


def master_summary() -> list[tuple[str, str]]:
    if not MASTER_DB.exists():
        return [("Layer 1 land_master.db", "missing")]
    with connect_ro(MASTER_DB) as conn:
        total = scalar(conn, "SELECT COUNT(*) FROM land_master")
        active = scalar(conn, "SELECT COUNT(*) FROM land_master_active")
        archived = scalar(conn, "SELECT COUNT(*) FROM land_master WHERE sys_status LIKE 'archived_%'")
        dup_events = scalar(
            conn,
            """
            SELECT COUNT(*) FROM (
                SELECT event_key
                FROM land_master
                WHERE event_key IS NOT NULL AND TRIM(event_key) != ''
                GROUP BY event_key
                HAVING COUNT(*) > 1
            )
            """,
        )
        return [
            ("Layer 1 land_master.db", db_size(MASTER_DB)),
            ("land_master rows", fmt_count(total)),
            ("land_master_active rows", fmt_count(active)),
            ("archived rows", fmt_count(archived)),
            ("duplicate event_key groups", fmt_count(dup_events)),
        ]


def intel_summary() -> list[tuple[str, str]]:
    if not INTEL_DB.exists():
        return [("Layer 3 land_intel.db", "missing")]
    with connect_ro(INTEL_DB) as conn:
        trade_count = scalar(conn, "SELECT COUNT(*) FROM land_transactions")
        latest_trade = scalar(
            conn,
            """
            SELECT MAX(trade_date)
            FROM land_transactions
            WHERE trade_date BETWEEN '1990-01-01' AND '2100-01-01'
            """,
        )
        listing_count = scalar(conn, "SELECT COUNT(*) FROM land_listings") if table_exists(conn, "land_listings") else None
        snapshot_count = scalar(conn, "SELECT COUNT(*) FROM listing_snapshots") if table_exists(conn, "listing_snapshots") else None
        latest_snapshot = (
            scalar(conn, "SELECT MAX(snapshot_date) FROM listing_snapshots")
            if table_exists(conn, "listing_snapshots")
            else None
        )
        latest_action = scalar(
            conn,
            """
            SELECT action_required
            FROM update_history
            WHERE action_required IS NOT NULL AND TRIM(action_required) != ''
            ORDER BY id DESC
            LIMIT 1
            """,
        )
        return [
            ("Layer 3 land_intel.db", db_size(INTEL_DB)),
            ("land_transactions", fmt_count(trade_count)),
            ("latest valid trade_date", str(latest_trade or "—")),
            ("591 land_listings", fmt_count(listing_count)),
            ("591 listing_snapshots", fmt_count(snapshot_count)),
            ("591 latest snapshot", str(latest_snapshot or "—")),
            ("latest update_history action", str(latest_action or "—")),
        ]


def housepro_summary() -> list[tuple[str, str]]:
    rows = [
        ("Layer 2 housepro_sync.db", db_size(HOUSEPRO_SYNC_DB)),
        ("HousePro active v2 DB", db_size(HOUSEPRO_ACTIVE_V2_DB)),
        ("Windows full derived DB", db_size(HOUSEPRO_WINDOWS_FULL_DERIVED_DB)),
        ("USB address search DB", db_size(HOUSEPRO_USB_ADDRESS_SEARCH_DB)),
        ("identity search DB", db_size(HOUSEPRO_IDENTITY_SEARCH_DB)),
        ("address search DB", db_size(HOUSEPRO_ADDRESS_SEARCH_DB)),
        ("derived relationship DB", db_size(HOUSEPRO_DERIVED_INTEL_DB)),
    ]
    if HOUSEPRO_SYNC_DB.exists():
        with connect_ro(HOUSEPRO_SYNC_DB) as conn:
            for table in ("person_index", "owner_contacts", "person_candidates", "relationships", "person_tags"):
                if table_exists(conn, table):
                    rows.append((f"sync {table}", fmt_count(scalar(conn, f'SELECT COUNT(*) FROM "{table}"'))))
    if HOUSEPRO_ACTIVE_V2_DB.exists():
        with connect_ro(HOUSEPRO_ACTIVE_V2_DB) as conn:
            rows.extend(
                [
                    ("active_people", fmt_count(scalar(conn, "SELECT COUNT(*) FROM active_people"))),
                    ("active_contact_methods", fmt_count(scalar(conn, "SELECT COUNT(*) FROM active_contact_methods"))),
                    ("active_relationship_edges", fmt_count(scalar(conn, "SELECT COUNT(*) FROM active_relationship_edges"))),
                    ("active_relationship_contact_methods", fmt_count(scalar(conn, "SELECT COUNT(*) FROM active_relationship_contact_methods"))),
                ]
            )
            if table_exists(conn, "no_id_contacts"):
                rows.append(("no_id_contacts", fmt_count(scalar(conn, "SELECT COUNT(*) FROM no_id_contacts"))))
    rows.extend(
        [
            ("usb_address_search", fmt_count(table_count(HOUSEPRO_USB_ADDRESS_SEARCH_DB, "usb_address_search"))),
            ("identity_search", fmt_count(table_count(HOUSEPRO_IDENTITY_SEARCH_DB, "identity_search"))),
            ("address_search", fmt_count(table_count(HOUSEPRO_ADDRESS_SEARCH_DB, "address_search"))),
            ("spouse_edges", fmt_count(table_count(HOUSEPRO_DERIVED_INTEL_DB, "spouse_edges"))),
            ("parent_child_edges", fmt_count(table_count(HOUSEPRO_DERIVED_INTEL_DB, "parent_child_edges"))),
            ("household_edges", fmt_count(table_count(HOUSEPRO_DERIVED_INTEL_DB, "household_edges"))),
            ("relationship_id_candidates", fmt_count(table_count(HOUSEPRO_DERIVED_INTEL_DB, "relationship_id_candidates"))),
        ]
    )
    return rows


def evidence_summary() -> list[tuple[str, str]]:
    manifest = PROJECT_ROOT / "evidence/official/manifest.yaml"
    return [
        ("official evidence manifest", "present" if manifest.exists() else "missing"),
        ("official evidence README", "present" if (PROJECT_ROOT / "evidence/official/README.md").exists() else "missing"),
    ]


def backup_policy_summary() -> list[tuple[str, str]]:
    general = list(MASTER_DB.parent.glob("land_master_backup_[0-9]*_[0-9]*.db"))
    named = [
        path
        for path in MASTER_DB.parent.glob("land_master_backup_*.db")
        if path not in general
    ]
    intel_backups = list((PROJECT_ROOT / "db/backups").glob("*.db"))
    zero_sidecars = [
        path
        for base in (MASTER_DB.parent, HOUSEPRO_DIR)
        for pattern in ("*.db-wal", "*.empty_placeholder_*")
        for path in base.glob(pattern)
        if path.exists() and path.stat().st_size == 0
    ]
    return [
        ("general master backups", f"{len(general)} / keep 5"),
        ("named master backups", str(len(named))),
        ("land_intel backup DBs", str(len(intel_backups))),
        ("zero-byte sidecars", str(len(zero_sidecars))),
    ]


def print_section(title: str, rows: list[tuple[str, str]]) -> None:
    print(f"\n{title}")
    print("-" * len(title))
    width = max((len(k) for k, _ in rows), default=0)
    for key, value in rows:
        print(f"{key.ljust(width)} : {value}")


def main() -> int:
    print("LAND System Dashboard")
    print(f"generated_at : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"project      : {PROJECT_ROOT}")
    print(f"git          : {git_head()} / {git_dirty()}")

    print_section("Layer 1 Master", master_summary())
    print_section("Layer 2 HousePro", housepro_summary())
    print_section("Layer 3 Intel", intel_summary())
    print_section("Backup Policy", backup_policy_summary())
    print_section("Runtime", [("Telegram bot", telegram_status())])
    print_section("Evidence", evidence_summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
