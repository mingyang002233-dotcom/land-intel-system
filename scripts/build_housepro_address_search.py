#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a compact address reverse-search DB from housepro_active_v2.

The strict identity resolver needs fast reverse lookup by:
  city + district + doorplate + any road/lane token

Scanning active_contact_methods with LIKE '%token%' per owner row is too slow.
This script scans HousePro addresses once and writes a small indexed cache.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
SEARCH_DB = PROJECT_ROOT / "database" / "housepro_address_search.db"
BATCH_SIZE = 5000


def compact_text(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def admin_tokens(address: str | None) -> tuple[str, str]:
    text = compact_text(address)
    city_m = re.search(r"(.{2,3}[市縣])", text)
    rest = text[city_m.end():] if city_m else text
    district_m = re.search(r"(.{1,4}[區鄉鎮市])", rest)
    return city_m.group(1) if city_m else "", district_m.group(1) if district_m else ""


def doorplate(address: str | None) -> str:
    text = compact_text(address)
    m = re.search(r"([0-9]+(?:之[0-9]+)?號)", text)
    return m.group(1) if m else ""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS address_search;
        CREATE TABLE address_search (
            id_no TEXT NOT NULL,
            city TEXT NOT NULL,
            district TEXT NOT NULL,
            doorplate TEXT NOT NULL,
            address TEXT NOT NULL,
            address_norm TEXT NOT NULL,
            contact_method_id INTEGER,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.commit()


def create_indexes(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE INDEX idx_address_search_key
            ON address_search(city, district, doorplate);
        CREATE INDEX idx_address_search_id
            ON address_search(id_no);
        """
    )
    conn.commit()


def build(limit: int = 0, rebuild: bool = False) -> None:
    if SEARCH_DB.exists() and not rebuild:
        count = sqlite3.connect(str(SEARCH_DB)).execute("SELECT COUNT(*) FROM address_search").fetchone()[0]
        print(f"exists: {SEARCH_DB} rows={count}; use --rebuild to rebuild")
        return

    SEARCH_DB.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{SOURCE_DB}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    dst = sqlite3.connect(str(SEARCH_DB))
    try:
        dst.execute("PRAGMA journal_mode=OFF")
        dst.execute("PRAGMA synchronous=OFF")
        dst.execute("PRAGMA temp_store=MEMORY")
        init_schema(dst)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sql = """
            SELECT contact_method_id, id_no, value
            FROM active_contact_methods
            WHERE kind = 'address'
            ORDER BY contact_method_id
        """
        if limit:
            sql += " LIMIT ?"
            cursor = src.execute(sql, (limit,))
        else:
            cursor = src.execute(sql)

        rows = []
        scanned = inserted = 0
        for row in cursor:
            scanned += 1
            address_norm = compact_text(row["value"])
            city, district = admin_tokens(address_norm)
            door = doorplate(address_norm)
            if city and district and door:
                rows.append(
                    (
                        row["id_no"],
                        city,
                        district,
                        door,
                        row["value"],
                        address_norm,
                        row["contact_method_id"],
                        now,
                    )
                )
            if len(rows) >= BATCH_SIZE:
                dst.executemany(
                    """
                    INSERT INTO address_search (
                        id_no, city, district, doorplate, address, address_norm,
                        contact_method_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                inserted += len(rows)
                rows.clear()
                if inserted and inserted % 100000 == 0:
                    print(f"scanned={scanned} inserted={inserted}")
        if rows:
            dst.executemany(
                """
                INSERT INTO address_search (
                    id_no, city, district, doorplate, address, address_norm,
                    contact_method_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            inserted += len(rows)
        dst.commit()
        create_indexes(dst)
        print(f"done scanned={scanned} inserted={inserted} db={SEARCH_DB}")
    finally:
        src.close()
        dst.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build HousePro address reverse-search cache")
    parser.add_argument("--limit", type=int, default=0, help="debug limit; 0 means all")
    parser.add_argument("--rebuild", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    build(limit=args.limit, rebuild=args.rebuild)


if __name__ == "__main__":
    main()
