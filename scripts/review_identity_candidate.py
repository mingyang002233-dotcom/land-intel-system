#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Review identity candidate rows.

This updates only land_master_identity_candidates.review_status / review note.
It does not promote to land_master_enrichment and never changes raw land_master.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from query_identity_candidates import format_rows, mask_id


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
VALID_ACTIONS = {"verified", "rejected", "needs_official_check", "pending"}


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_identity_candidate_review_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def connect(readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{LAND_MASTER_DB}?mode=ro", uri=True, timeout=20)
    else:
        conn = sqlite3.connect(str(LAND_MASTER_DB), timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def require_schema(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(land_master_identity_candidates)")}
    missing = {"reviewed_by", "reviewed_at", "review_note"} - columns
    if missing:
        raise RuntimeError(
            "缺少 review 欄位；請先跑 scripts/migration_land_master_identity_candidates.py --apply"
        )


def fetch_candidate(conn: sqlite3.Connection, candidate_row_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT
            c.candidate_row_id,
            c.land_master_id,
            c.source,
            c.confidence,
            c.status,
            c.review_status,
            c.candidate_name,
            c.candidate_id_full,
            c.candidate_address,
            c.match_level,
            c.score,
            c.evidence_note,
            c.batch_id,
            c.created_at,
            c.reviewed_by,
            c.reviewed_at,
            c.review_note,
            m.owner_name,
            m.owner_id_masked,
            m.owner_id_full,
            m.city,
            m.district,
            m.section_raw,
            m.sub_section,
            m.land_no_raw,
            m.address AS master_address,
            m.sys_status,
            COALESCE(m.is_sold, 0) AS is_sold
        FROM land_master_identity_candidates c
        JOIN land_master m ON m.id = c.land_master_id
        WHERE c.candidate_row_id = ?
        """,
        (candidate_row_id,),
    ).fetchone()


def update_candidate(
    candidate_row_id: int,
    action: str,
    reviewed_by: str,
    note: str,
    apply: bool,
) -> tuple[sqlite3.Row, Path | None]:
    if action not in VALID_ACTIONS:
        raise ValueError(f"invalid action: {action}; valid={sorted(VALID_ACTIONS)}")
    with connect(readonly=True) as ro:
        row = fetch_candidate(ro, candidate_row_id)
        if row is None:
            raise RuntimeError(f"candidate_row_id not found: {candidate_row_id}")

    if not apply:
        return row, None

    batch_id = f"identity_candidate_review_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    backup = backup_db(batch_id)
    conn = connect()
    try:
        require_schema(conn)
        current = fetch_candidate(conn, candidate_row_id)
        if current is None:
            raise RuntimeError(f"candidate_row_id not found after backup: {candidate_row_id}")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        review_note = note.strip()
        if current["review_note"]:
            review_note = f"{current['review_note']}\n{now} {reviewed_by}: {review_note}" if review_note else current["review_note"]
        elif review_note:
            review_note = f"{now} {reviewed_by}: {review_note}"
        conn.execute(
            """
            UPDATE land_master_identity_candidates
            SET review_status = ?,
                reviewed_by = ?,
                reviewed_at = ?,
                review_note = ?,
                updated_at = ?
            WHERE candidate_row_id = ?
              AND status = 'active'
            """,
            (action, reviewed_by, now, review_note, now, candidate_row_id),
        )
        conn.commit()
    finally:
        conn.close()
    with connect(readonly=True) as ro:
        updated = fetch_candidate(ro, candidate_row_id)
    return updated, backup


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Review a land_master identity candidate")
    parser.add_argument("candidate_row_id", type=int)
    parser.add_argument(
        "action",
        choices=sorted(VALID_ACTIONS),
        help="new review_status",
    )
    parser.add_argument("--reviewed-by", default="laoxiao")
    parser.add_argument("--note", default="")
    parser.add_argument("--apply", action="store_true", help="actually update review_status")
    parser.add_argument("--show-full-id", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    row, backup = update_candidate(
        args.candidate_row_id,
        args.action,
        args.reviewed_by,
        args.note,
        args.apply,
    )
    print("身份候選 review")
    print("=" * 24)
    print(format_rows([row], args.show_full_id))
    print("")
    if args.apply:
        print(f"已更新 review_status={args.action}")
        print(f"備份：{backup}")
        print("未改 land_master raw；未寫 land_master_enrichment；不影響 /地主 顯示")
    else:
        print(f"dry-run：將把 #{args.candidate_row_id} 標為 {args.action}，未寫入")
        print("加 --apply 才會更新 review_status")


if __name__ == "__main__":
    main()
