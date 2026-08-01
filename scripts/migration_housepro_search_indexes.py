#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ensure HousePro search-cache indexes used by identity matching."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ADDRESS_DB = PROJECT_ROOT / "database" / "housepro_address_search.db"
IDENTITY_DB = PROJECT_ROOT / "database" / "housepro_identity_search.db"


INDEXES = [
    (
        ADDRESS_DB,
        "idx_address_search_key_id",
        "CREATE INDEX IF NOT EXISTS idx_address_search_key_id ON address_search(city, district, doorplate, id_no)",
    ),
    (
        IDENTITY_DB,
        "idx_identity_search_id_compact_surname",
        "CREATE INDEX IF NOT EXISTS idx_identity_search_id_compact_surname ON identity_search(id_no, compact_id, surname)",
    ),
]


def index_exists(conn: sqlite3.Connection, index_name: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
        (index_name,),
    ).fetchone())


def run(apply: bool) -> None:
    for db_path, index_name, ddl in INDEXES:
        if not db_path.exists():
            print(f"{db_path}: missing")
            continue
        conn = sqlite3.connect(str(db_path), timeout=60)
        try:
            before = index_exists(conn, index_name)
            if apply and not before:
                conn.execute(ddl)
                conn.commit()
            after = index_exists(conn, index_name)
            print(f"{db_path.name}: {index_name} before={before} after={after}")
        finally:
            conn.close()
    if not apply:
        print("dry-run: no index changes")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ensure HousePro search-cache indexes")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    run(apply=args.apply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
