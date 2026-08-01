#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Query the scoped HousePro derived relationship layer.

This reads database/housepro_derived_intel.db, not the 57GB USB source.
It is intended for identity resolution, candidate review, and Telegram clues.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"
FULL_ID = re.compile(r"^[A-Z][12]\d{8}$")


def normalize_id(value: str | None) -> str:
    return (value or "").strip().upper()


def mask_id(value: str | None, *, full: bool) -> str:
    text = normalize_id(value)
    if not text:
        return "—"
    if full:
        return text
    return f"{text[:2]}***{text[-3:]}" if len(text) > 5 else text


def connect() -> sqlite3.Connection:
    if not DB.exists():
        raise SystemExit(f"[ERROR] missing derived DB: {DB}")
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def rows_to_dict(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [{key: row[key] for key in row.keys()} for row in rows]


def fetch(conn: sqlite3.Connection, id_no: str, limit: int) -> dict[str, Any]:
    spouse = conn.execute(
        """
        SELECT person_id_no, person_name, spouse_id_no, spouse_name,
               confidence, evidence, source_row_id, slot_no
        FROM spouse_edges
        WHERE person_id_no = ?
        ORDER BY edge_id
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()
    parents = conn.execute(
        """
        SELECT child_id_no, child_name, parent_id_no, parent_name,
               parent_role_hint, confidence, evidence, source_row_id, slot_no
        FROM parent_child_edges
        WHERE child_id_no = ?
        ORDER BY slot_no, edge_id
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()
    reverse = conn.execute(
        """
        SELECT person_id_no, person_name, related_id_no, related_name,
               household_role, confidence, evidence, source_row_id, slot_no
        FROM household_edges
        WHERE person_id_no = ?
        ORDER BY slot_no, edge_id
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()
    return {
        "query_id": id_no,
        "spouse_edges": rows_to_dict(spouse),
        "parent_child_edges": rows_to_dict(parents),
        "household_edges": rows_to_dict(reverse),
    }


def print_payload(payload: dict[str, Any], *, full_id: bool) -> None:
    print("HousePro Derived Relationship Layer")
    print("=" * 72)
    print(f"查詢ID：{mask_id(payload['query_id'], full=full_id)}")
    print()
    if payload["spouse_edges"]:
        print("配偶線索")
        for row in payload["spouse_edges"]:
            print(
                f"- {row['spouse_name'] or '—'} {mask_id(row['spouse_id_no'], full=full_id)}"
                f"｜{row['confidence']}｜source_row_id {row['source_row_id']}"
            )
    else:
        print("配偶線索：查無")
    print()
    if payload["parent_child_edges"]:
        print("父母 / 上層線索")
        for row in payload["parent_child_edges"]:
            print(
                f"- {row['parent_name'] or '—'} {mask_id(row['parent_id_no'], full=full_id)}"
                f"｜{row['parent_role_hint']}｜source_row_id {row['source_row_id']}"
            )
    else:
        print("父母 / 上層線索：查無")
    print()
    if payload["household_edges"]:
        print("反向 / 家戶關聯")
        for row in payload["household_edges"]:
            print(
                f"- {row['related_name'] or '—'} {mask_id(row['related_id_no'], full=full_id)}"
                f"｜{row['household_role']}｜source_row_id {row['source_row_id']}"
            )
    else:
        print("反向 / 家戶關聯：查無")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Query scoped HousePro derived relationship layer")
    parser.add_argument("id_no")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--full-id", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    id_no = normalize_id(args.id_no)
    if not FULL_ID.match(id_no):
        raise SystemExit("[ERROR] 請輸入完整身分證字號。")
    with connect() as conn:
        payload = fetch(conn, id_no, args.limit)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_payload(payload, full_id=args.full_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
