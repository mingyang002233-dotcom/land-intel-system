#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build address reverse-search cache from the Windows USB HousePro derived DB."""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DB = PROJECT_ROOT / "database" / "usb_imports" / "housepro_derived_intel_windows_full_20260601.db"
SEARCH_DB = PROJECT_ROOT / "database" / "housepro_usb_address_search.db"
BATCH_SIZE = 10000
ADDRESS_KINDS = ("old_address", "other_address", "company_address")


def compact_text(value: str | None) -> str:
    text = (value or "").replace("臺", "台").replace("巿", "市")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def admin_tokens(address: str | None) -> tuple[str, str]:
    text = compact_text(address)
    city_m = re.search(r"(.{2,3}[市縣])", text)
    rest = text[city_m.end():] if city_m else text
    district_m = re.search(r"(.{1,4}[區鄉鎮市])", rest)
    city = city_m.group(1) if city_m else ""
    district = district_m.group(1) if district_m else ""

    old_new = {
        ("台北縣", "蘆洲市"): ("新北市", "蘆洲區"),
        ("台北縣", "蘆洲鄉"): ("新北市", "蘆洲區"),
        ("臺北縣", "蘆洲市"): ("新北市", "蘆洲區"),
        ("臺北縣", "蘆洲鄉"): ("新北市", "蘆洲區"),
    }
    if (city, district) in old_new:
        return old_new[(city, district)]
    if city in {"蘆洲市", "蘆洲鄉"} and not district:
        return "新北市", "蘆洲區"
    if city == "台北縣":
        city = "新北市"
    return city, district


def doorplate(address: str | None) -> str:
    text = compact_text(address)
    m = re.search(r"([0-9]+(?:之[0-9]+)?號)", text)
    return m.group(1) if m else ""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS usb_address_search;
        CREATE TABLE usb_address_search (
            id_no TEXT NOT NULL,
            name TEXT,
            kind TEXT NOT NULL,
            city TEXT NOT NULL,
            district TEXT NOT NULL,
            doorplate TEXT NOT NULL,
            address TEXT NOT NULL,
            address_norm TEXT NOT NULL,
            ext_id INTEGER,
            source_field TEXT,
            source TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.commit()


def create_indexes(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE INDEX idx_usb_address_search_key
            ON usb_address_search(city, district, doorplate);
        CREATE INDEX idx_usb_address_search_key_id
            ON usb_address_search(city, district, doorplate, id_no);
        CREATE INDEX idx_usb_address_search_id
            ON usb_address_search(id_no);
        CREATE INDEX idx_usb_address_search_kind
            ON usb_address_search(kind);
        """
    )
    conn.commit()


def build(limit: int = 0, rebuild: bool = False) -> None:
    if not SOURCE_DB.exists():
        raise SystemExit(f"[ERROR] missing source DB: {SOURCE_DB}")
    if SEARCH_DB.exists() and not rebuild:
        with sqlite3.connect(str(SEARCH_DB)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM usb_address_search").fetchone()[0]
        print(f"exists: {SEARCH_DB} rows={count}; use --rebuild to rebuild")
        return

    SEARCH_DB.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{SOURCE_DB}?mode=ro", uri=True, timeout=60)
    src.row_factory = sqlite3.Row
    dst = sqlite3.connect(str(SEARCH_DB))
    try:
        dst.execute("PRAGMA journal_mode=OFF")
        dst.execute("PRAGMA synchronous=OFF")
        dst.execute("PRAGMA temp_store=MEMORY")
        init_schema(dst)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows: list[tuple[object, ...]] = []
        scanned = inserted = 0
        remaining = limit
        for kind in ADDRESS_KINDS:
            sql = """
                SELECT ext_id, id_no, name, kind, value, source_field, source
                FROM housepro_contact_methods_ext INDEXED BY idx_cme_kind
                WHERE kind = ?
            """
            params: tuple[object, ...] = (kind,)
            if remaining:
                sql += " LIMIT ?"
                params = (kind, remaining)
            cursor = src.execute(sql, params)
            kind_scanned = kind_inserted = 0
            for row in cursor:
                scanned += 1
                kind_scanned += 1
                address_norm = compact_text(row["value"])
                city, district = admin_tokens(address_norm)
                door = doorplate(address_norm)
                if city and district and door:
                    rows.append(
                        (
                            row["id_no"] or "",
                            row["name"] or "",
                            row["kind"] or "",
                            city,
                            district,
                            door,
                            row["value"] or "",
                            address_norm,
                            row["ext_id"],
                            row["source_field"] or "",
                            row["source"] or "",
                            now,
                        )
                    )
                    kind_inserted += 1
                if len(rows) >= BATCH_SIZE:
                    dst.executemany(
                        """
                        INSERT INTO usb_address_search (
                            id_no, name, kind, city, district, doorplate,
                            address, address_norm, ext_id, source_field, source, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                    inserted += len(rows)
                    rows.clear()
                    if inserted and inserted % 500000 == 0:
                        print(f"scanned={scanned} inserted={inserted} kind={kind}", flush=True)
                if remaining:
                    remaining -= 1
                    if remaining <= 0:
                        break
            print(
                f"kind_done={kind} scanned={kind_scanned} inserted={kind_inserted} total_inserted={inserted + len(rows)}",
                flush=True,
            )
            if remaining is not None and limit and remaining <= 0:
                break
        if rows:
            dst.executemany(
                """
                INSERT INTO usb_address_search (
                    id_no, name, kind, city, district, doorplate,
                    address, address_norm, ext_id, source_field, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    parser = argparse.ArgumentParser(description="Build HousePro USB address reverse-search cache")
    parser.add_argument("--limit", type=int, default=0, help="debug limit; 0 means all")
    parser.add_argument("--rebuild", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    build(limit=args.limit, rebuild=args.rebuild)


if __name__ == "__main__":
    main()
