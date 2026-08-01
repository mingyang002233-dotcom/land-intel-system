#!/usr/bin/env python3
"""Flag active land_master rows that need manual data confirmation.

This script intentionally does not infer missing parcel numbers or owner names.
It only writes system judgment fields so active master-list defects stay visible
without corrupting cadastral keys.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "database" / "land_master.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")

ACTIVE_WHERE = """
    (sys_status IS NULL OR TRIM(sys_status) = '' OR sys_status NOT LIKE 'archived_%')
"""

ISSUES = [
    {
        "code": "missing_land_no",
        "judgment": "地號缺漏待人工確認",
        "where": f"""
            {ACTIVE_WHERE}
            AND (normalized_land_no IS NULL OR TRIM(normalized_land_no) = '')
        """,
        "overwrite": ["", "地號格式異常"],
    },
    {
        "code": "bad_land_no_format",
        "judgment": "地號格式異常待人工確認",
        "where": f"""
            {ACTIVE_WHERE}
            AND normalized_land_no IS NOT NULL
            AND TRIM(normalized_land_no) <> ''
            AND normalized_land_no NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9]'
        """,
        "overwrite": ["", "地號格式異常"],
    },
    {
        "code": "missing_owner_name",
        "judgment": "地主姓名缺漏待人工確認",
        "where": f"""
            {ACTIVE_WHERE}
            AND (owner_name IS NULL OR TRIM(owner_name) = '')
        """,
        "overwrite": [""],
    },
]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_issue_rows(conn: sqlite3.Connection) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for issue in ISSUES:
        found = conn.execute(
            f"""
            SELECT
                id, city, district, section_raw, sub_section, land_no_raw,
                normalized_land_no, land_match_key, owner_name, owner_id_masked,
                address, announced_value, announced_land_price,
                COALESCE(sys_judgment, '') AS old_sys_judgment,
                COALESCE(sys_source, '') AS old_sys_source,
                COALESCE(sys_batch_id, '') AS old_sys_batch_id
            FROM land_master
            WHERE {issue["where"]}
            ORDER BY city, district, section_raw, sub_section, normalized_land_no, id
            """
        ).fetchall()
        for row in found:
            item = dict(row)
            item["issue_code"] = issue["code"]
            item["new_sys_judgment"] = issue["judgment"]
            rows.append(item)
    return rows


def export_rows(rows: list[dict[str, str]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"主清冊品質待人工確認_{batch_id}.csv"
    fieldnames = [
        "issue_code",
        "id",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "normalized_land_no",
        "land_match_key",
        "owner_name",
        "owner_id_masked",
        "address",
        "announced_value",
        "announced_land_price",
        "old_sys_judgment",
        "new_sys_judgment",
        "old_sys_source",
        "old_sys_batch_id",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})
    return path


def backup_db(batch_id: str) -> Path:
    backup = DB_PATH.with_name(f"land_master_backup_quality_flags_{batch_id}.db")
    shutil.copy2(DB_PATH, backup)
    return backup


def apply_flags(conn: sqlite3.Connection, batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = 0
    for issue in ISSUES:
        placeholders = ",".join("?" for _ in issue["overwrite"])
        params = [
            issue["judgment"],
            "quality_manual_review",
            now,
            batch_id,
            *issue["overwrite"],
        ]
        cur = conn.execute(
            f"""
            UPDATE land_master
            SET
                sys_judgment = ?,
                sys_source = CASE
                    WHEN sys_source IS NULL OR TRIM(sys_source) = ''
                    THEN ?
                    ELSE sys_source
                END,
                sys_updated_at = ?,
                sys_batch_id = ?
            WHERE {issue["where"]}
              AND COALESCE(sys_judgment, '') IN ({placeholders})
            """,
            params,
        )
        total += cur.rowcount
    conn.commit()
    return total


def summarize(rows: list[dict[str, str]]) -> dict[str, int]:
    summary: dict[str, int] = {}
    for row in rows:
        summary[row["issue_code"]] = summary.get(row["issue_code"], 0) + 1
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write flags after backup")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    with connect() as conn:
        rows = fetch_issue_rows(conn)
        output = export_rows(rows, batch_id)
        summary = summarize(rows)

        print(f"DB: {DB_PATH}")
        print(f"待確認輸出: {output}")
        print(f"總待確認列數: {len(rows)}")
        for code in sorted(summary):
            print(f"  {code}: {summary[code]}")

        if not args.apply:
            print("DRY-RUN only; add --apply to write sys_judgment flags.")
            return 0

        backup = backup_db(batch_id)
        updated = apply_flags(conn, batch_id)
        print(f"備份: {backup}")
        print(f"已更新 sys_judgment: {updated}")
        print(f"批次: {batch_id}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
