#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Query official land identity verification staging results."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Query official land identity verification status")
    parser.add_argument("query", nargs="?", default="", help="owner name / candidate ID / land_master ID")
    parser.add_argument("--status", default="", help="filter official_status")
    parser.add_argument("--limit", type=int, default=20)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    where = ["1=1"]
    params: list[object] = []
    q = args.query.strip()
    if q:
        if q.isdigit():
            where.append("land_master_id = ?")
            params.append(int(q))
        elif len(q) >= 5 and q[0].isalpha():
            where.append("candidate_id_no LIKE ?")
            params.append(q.upper() + "%")
        else:
            where.append("(owner_name LIKE ? OR candidate_name LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])
    if args.status:
        where.append("official_status = ?")
        params.append(args.status)
    params.append(args.limit)
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_land_identity_verifications'"
        ).fetchone()
        if not exists:
            print("public_land_identity_verifications table not found")
            return
        rows = conn.execute(
            f"""
            SELECT *
            FROM public_land_identity_verifications
            WHERE {' AND '.join(where)}
            ORDER BY updated_at DESC, verification_id DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
    if not rows:
        print("查無土增稅試算身分驗證紀錄")
        return
    for row in rows:
        print(
            f"LM#{row['land_master_id']} {row['owner_name'] or row['candidate_name']} "
            f"{row['candidate_id_no']}｜{row['official_status']}｜"
            f"{row['city'] or ''}{row['district'] or ''} {row['section_raw'] or ''} {row['land_no_raw'] or ''}"
        )
        if row["evidence_note"]:
            print(f"  證據/備註：{row['evidence_note']}")
        if row["next_action"]:
            print(f"  下一步：{row['next_action']}")


if __name__ == "__main__":
    main()
