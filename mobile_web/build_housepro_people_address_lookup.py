#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a fast HousePro people address lookup table for masked-owner resolution."""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import laoxiao_visit_map as app  # noqa: E402


BATCH_SIZE = 50000


def clean_phone(*values: object) -> str:
    phones: list[str] = []
    for value in values:
        phone = app.display_phone_text(value)
        if phone and phone not in phones:
            phones.append(phone)
    return "、".join(phones[:5])


def build(limit: int = 0) -> dict[str, object]:
    db = app.HOUSEPRO_DB
    if not db.exists():
        raise SystemExit(f"missing HousePro DB: {db}")
    started = datetime.now().isoformat(timespec="seconds")
    processed = 0
    inserted = 0
    with sqlite3.connect(db, timeout=60) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS housepro_new_people_address_lookup (
                id_no TEXT PRIMARY KEY,
                owner_name TEXT,
                surname TEXT,
                address TEXT,
                address_key TEXT,
                road_door_key TEXT,
                road_door_short_key TEXT,
                phone TEXT,
                source_people_id INTEGER,
                updated_at TEXT
            )
            """
        )
        existing_cols = {row[1] for row in con.execute("PRAGMA table_info(housepro_new_people_address_lookup)")}
        if "road_door_short_key" not in existing_cols:
            con.execute("ALTER TABLE housepro_new_people_address_lookup ADD COLUMN road_door_short_key TEXT")
        con.execute("CREATE INDEX IF NOT EXISTS idx_hp_people_addr_lookup_surname_road ON housepro_new_people_address_lookup(surname, road_door_key)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_hp_people_addr_lookup_surname_short ON housepro_new_people_address_lookup(surname, road_door_short_key)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_hp_people_addr_lookup_short ON housepro_new_people_address_lookup(road_door_short_key)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_hp_people_addr_lookup_road ON housepro_new_people_address_lookup(road_door_key)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_hp_people_addr_lookup_name ON housepro_new_people_address_lookup(owner_name)")
        last_id = ""
        while True:
            rows = con.execute(
                """
                SELECT id_no, owner_name, 住址, 電話, 手機, 市話, 原始people_id
                FROM housepro_new_people_first
                WHERE id_no > ?
                ORDER BY id_no
                LIMIT ?
                """,
                (last_id, BATCH_SIZE),
            ).fetchall()
            if not rows:
                break
            payload = []
            for row in rows:
                last_id = str(row["id_no"] or "")
                owner_name = app.clean(row["owner_name"])
                address = app.clean(row["住址"])
                id_no = app.clean(row["id_no"])
                if not (id_no and owner_name and address):
                    continue
                road_door = app.address_road_door_key(address)
                if not road_door:
                    continue
                payload.append(
                    (
                        id_no,
                        owner_name,
                        owner_name[:1],
                        address,
                        app.address_match_key(address),
                        road_door,
                        "|".join(app.road_door_terms(address)),
                        clean_phone(row["電話"], row["手機"], row["市話"]),
                        row["原始people_id"],
                        started,
                    )
                )
            con.executemany(
                """
                INSERT OR REPLACE INTO housepro_new_people_address_lookup(
                    id_no, owner_name, surname, address, address_key, road_door_key,
                    road_door_short_key, phone, source_people_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
            processed += len(rows)
            inserted += len(payload)
            con.commit()
            print({"processed": processed, "inserted": inserted, "last_id": last_id}, flush=True)
            if limit and processed >= limit:
                break
        totals = {
            "status": "OK",
            "started_at": started,
            "processed": processed,
            "inserted_or_replaced": inserted,
            "lookup_total": con.execute("SELECT COUNT(*) FROM housepro_new_people_address_lookup").fetchone()[0],
        }
    return totals


def main() -> int:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    print(build(limit), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
