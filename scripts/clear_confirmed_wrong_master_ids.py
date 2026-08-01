#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dry-run/apply cleanup for confirmed wrong owner_id_full values.

Input is the detail CSV from audit_housepro_usb_name_conflicts.py. Rows marked
CONFIRMED_WRONG_ID_CLEAR_CANDIDATE are eligible by default. For duplicate full
IDs with no canonical name, pass --clear-review-no-canonical to clear every row
for those unresolved duplicated IDs instead of guessing. Default mode is dry-run;
--apply also requires ALLOW_MASTER_ID_CLEANUP=1 and creates a DB backup first.
"""

from __future__ import annotations

import argparse
import csv
import os
import shutil
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
DEFAULT_OUT = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
ELIGIBLE_DECISION = "CONFIRMED_WRONG_ID_CLEAR_CANDIDATE"
NO_CANONICAL_DECISION = "REVIEW_NO_CANONICAL_NAME"


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(LAND_MASTER_DB), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def read_candidates(path: Path, clear_review_no_canonical: bool) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    allowed = {ELIGIBLE_DECISION}
    if clear_review_no_canonical:
        allowed.add(NO_CANONICAL_DECISION)
    return [row for row in rows if row.get("row_decision") in allowed]


def classify(conn: sqlite3.Connection, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    changes = []
    for row in rows:
        row_id = int(row["row_id"])
        current = conn.execute(
            """
            SELECT id, owner_name, owner_id_full, owner_id_masked,
                   city, district, section_raw, sub_section, land_no_raw,
                   sys_source, sys_note, sys_status
            FROM land_master
            WHERE id = ?
            """,
            (row_id,),
        ).fetchone()
        action = "clear_wrong_id"
        if row.get("row_decision") == NO_CANONICAL_DECISION:
            action = "clear_unresolved_duplicate_id"
            reason = "完整身分證唯一鍵重複污染且無可信姓名可保留；清除該重複身分證避免錯補"
        else:
            reason = "完整身分證唯一鍵重複污染；該列地主姓名不符可信姓名，清除錯掛 owner_id_full"
        if not current:
            action = "skip_missing_row"
            reason = "land_master row_id 不存在"
        elif (current["owner_id_full"] or "").strip().upper() != (row["id_no"] or "").strip().upper():
            action = "skip_id_changed"
            reason = "DB owner_id_full 已與工作單不同，避免覆蓋新狀態"
        elif (current["owner_name"] or "").strip() != (row["owner_name"] or "").strip():
            action = "skip_name_changed"
            reason = "DB owner_name 已與工作單不同，避免覆蓋新狀態"
        changes.append({
            "action": action,
            "reason": reason,
            "row_id": str(row_id),
            "owner_name": row.get("owner_name", ""),
            "recommended_name": row.get("recommended_name", ""),
            "old_owner_id_full": row.get("id_no", ""),
            "old_owner_id_masked": (current["owner_id_masked"] if current else row.get("owner_id_masked", "")) or "",
            "new_owner_id_full": "" if action.startswith("clear_") else row.get("id_no", ""),
            "new_owner_id_masked": "" if action.startswith("clear_") and ((current["owner_id_masked"] if current else "") or "").strip().upper() == (row.get("id_no", "") or "").strip().upper() else ((current["owner_id_masked"] if current else row.get("owner_id_masked", "")) or ""),
            "city": (current["city"] if current else row.get("city", "")) or "",
            "district": (current["district"] if current else row.get("district", "")) or "",
            "section_raw": (current["section_raw"] if current else row.get("section_raw", "")) or "",
            "sub_section": (current["sub_section"] if current else row.get("sub_section", "")) or "",
            "land_no_raw": (current["land_no_raw"] if current else row.get("land_no_raw", "")) or "",
            "old_sys_source": (current["sys_source"] if current else "") or "",
            "old_sys_note": (current["sys_note"] if current else "") or "",
            "sys_status": (current["sys_status"] if current else row.get("sys_status", "")) or "",
        })
    return changes


def write_change_log(changes: list[dict[str, str]], batch_id: str) -> Path:
    DEFAULT_OUT.mkdir(parents=True, exist_ok=True)
    path = DEFAULT_OUT / f"清除主清冊錯掛身分證_dryrun_change_log_{batch_id}.csv"
    fields = [
        "action",
        "reason",
        "row_id",
        "owner_name",
        "recommended_name",
        "old_owner_id_full",
        "old_owner_id_masked",
        "new_owner_id_full",
        "new_owner_id_masked",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "sys_status",
        "old_sys_source",
        "old_sys_note",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(changes)
    return path


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_clear_wrong_ids_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def apply_changes(conn: sqlite3.Connection, changes: list[dict[str, str]], batch_id: str) -> int:
    eligible = [change for change in changes if change["action"] in {"clear_wrong_id", "clear_unresolved_duplicate_id"}]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0
    with conn:
        for change in eligible:
            note = (
                f"清除錯掛身分證 {change['old_owner_id_full']}；"
                f"可信姓名={change['recommended_name'] or '無'}；批次={batch_id}"
            )
            cur = conn.execute(
                """
                UPDATE land_master
                SET owner_id_full = '',
                    owner_id_masked = CASE
                        WHEN UPPER(TRIM(COALESCE(owner_id_masked, ''))) = ? THEN ''
                        ELSE owner_id_masked
                    END,
                    sys_source = CASE
                        WHEN COALESCE(sys_source, '') = '' THEN ?
                        ELSE sys_source || ';' || ?
                    END,
                    sys_note = CASE
                        WHEN COALESCE(sys_note, '') = '' THEN ?
                        ELSE sys_note || '；' || ?
                    END,
                    sys_updated_at = ?,
                    sys_batch_id = ?,
                    sys_judgment = CASE
                        WHEN COALESCE(sys_judgment, '') = '' THEN '身分證錯掛已清除'
                        ELSE sys_judgment
                    END
                WHERE id = ?
                  AND UPPER(TRIM(COALESCE(owner_id_full, ''))) = ?
                  AND TRIM(COALESCE(owner_name, '')) = ?
                """,
                (
                    change["old_owner_id_full"].upper(),
                    "clear_wrong_master_id",
                    "clear_wrong_master_id",
                    note,
                    note,
                    now,
                    batch_id,
                    int(change["row_id"]),
                    change["old_owner_id_full"].upper(),
                    change["owner_name"].strip(),
                ),
            )
            updated += cur.rowcount
    return updated


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clear confirmed wrong land_master owner_id_full values.")
    parser.add_argument("--detail-csv", type=Path, required=True)
    parser.add_argument(
        "--clear-review-no-canonical",
        action="store_true",
        help="also clear REVIEW_NO_CANONICAL_NAME duplicate IDs instead of leaving unresolved duplicates",
    )
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = "clear_wrong_master_id_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    rows = read_candidates(args.detail_csv, clear_review_no_canonical=args.clear_review_no_canonical)
    conn = connect()
    try:
        changes = classify(conn, rows)
        change_log = write_change_log(changes, batch_id)
        counts = Counter(change["action"] for change in changes)
        print("Clear confirmed wrong master IDs")
        print("=" * 72)
        print(f"detail_csv={args.detail_csv}")
        print(f"change_log={change_log}")
        for action, count in counts.most_common():
            print(f"- {action}: {count}")
        if not args.apply:
            print("land_master.db：未寫入（dry-run）")
            return 0
        if os.environ.get("ALLOW_MASTER_ID_CLEANUP") != "1":
            raise SystemExit("[ERROR] --apply requires ALLOW_MASTER_ID_CLEANUP=1")
        backup = backup_db(batch_id)
        updated = apply_changes(conn, changes, batch_id)
        print(f"backup={backup}")
        print(f"updated={updated}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
