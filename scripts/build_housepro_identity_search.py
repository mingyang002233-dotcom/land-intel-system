#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build compact identity candidate search DB from housepro_active_v2.

Strict identity matching repeatedly needs:
  surname + compact 5-char ID (letter + first 3 digits + last digit)

Doing LIKE/GLOB against active_people for every land_master row is too slow.
This cache turns it into an indexed lookup.
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
SEARCH_DB = PROJECT_ROOT / "database" / "housepro_identity_search.db"


def build(rebuild: bool = False) -> None:
    if SEARCH_DB.exists() and not rebuild:
        count = sqlite3.connect(str(SEARCH_DB)).execute("SELECT COUNT(*) FROM identity_search").fetchone()[0]
        print(f"exists: {SEARCH_DB} rows={count}; use --rebuild to rebuild")
        return
    SEARCH_DB.parent.mkdir(parents=True, exist_ok=True)
    if SEARCH_DB.exists():
        SEARCH_DB.unlink()
    conn = sqlite3.connect(str(SEARCH_DB))
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("ATTACH DATABASE ? AS src", (str(SOURCE_DB),))
        conn.executescript(
            """
            DROP TABLE IF EXISTS identity_search;
            CREATE TABLE identity_search AS
            SELECT
                substr(id_no, 1, 4) || substr(id_no, 10, 1) AS compact_id,
                substr(replace(replace(replace(name_norm, '＊', ''), '*', ''), '○', ''), 1, 1) AS surname,
                id_no,
                name,
                name_norm,
                best_source_tier,
                source_count
            FROM src.active_people
            WHERE id_no GLOB '[A-Z][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
              AND name_norm IS NOT NULL
              AND trim(name_norm) NOT IN ('', '(空白)', '空白', '無', '未知');
            CREATE INDEX idx_identity_search_key
                ON identity_search(compact_id, surname, best_source_tier, source_count DESC);
            CREATE UNIQUE INDEX idx_identity_search_id
                ON identity_search(id_no);
            """
        )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM identity_search").fetchone()[0]
        print(f"done rows={count} db={SEARCH_DB}")
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build HousePro compact identity search cache")
    parser.add_argument("--rebuild", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    build(rebuild=args.rebuild)


if __name__ == "__main__":
    main()
