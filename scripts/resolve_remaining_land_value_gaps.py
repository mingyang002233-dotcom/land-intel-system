#!/usr/bin/env python3
"""Resolve remaining unjudged active land-value gaps row by row.

Rows with official MOI land-value matches get announced_value /
announced_land_price filled. Rows without a match are flagged with a reason.
Rows whose section cannot be resolved are flagged for cadastral manual review.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from query_land_value import (
    CITY_CODES,
    DEFAULT_OUTPUT_DIR,
    LAND_MASTER_DB,
    fetch_section_land_values,
    load_section_codes,
    normalize_city_for_compare,
    pick_land_value,
    resolve_section_code,
    to_int,
)


SOURCE = "moi_landprice_row_level_remaining_gaps"
JUDGMENT_MISSING = "公告現值未補：官方最新資料未含清冊地號，待地號變更/重劃確認"
JUDGMENT_EMPTY = "公告現值未補：官方段代碼回傳0筆，待官方資料/段代碼確認"
JUDGMENT_CADASTRAL = "公告現值未補：段名/小段需人工確認"


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(LAND_MASTER_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def load_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT id, city, district, section_raw, sub_section,
                   COALESCE(normalized_land_no, land_no_raw) AS land_no,
                   announced_value, announced_land_price,
                   COALESCE(sys_judgment, '') AS old_sys_judgment,
                   COALESCE(sys_source, '') AS old_sys_source
            FROM land_master_active
            WHERE (announced_value IS NULL OR announced_land_price IS NULL)
              AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
              AND COALESCE(normalized_land_no, land_no_raw) IS NOT NULL
              AND TRIM(COALESCE(normalized_land_no, land_no_raw)) <> ''
            ORDER BY city, district, section_raw, sub_section, land_no, id
            """
        )
    ]


def classify_rows(conn: sqlite3.Connection, timeout: int) -> list[dict[str, Any]]:
    rows = load_rows(conn)
    section_codes = load_section_codes()
    fetched: dict[tuple[str, str], list[dict[str, Any]]] = {}
    section_cache: dict[tuple[str, str, str, str], tuple[str, str, list[dict[str, Any]] | None, str]] = {}
    out: list[dict[str, Any]] = []

    for row in rows:
        key = (
            row["city"],
            row["district"],
            row["section_raw"],
            row["sub_section"] or "",
        )
        if key not in section_cache:
            try:
                section = resolve_section_code(
                    row["city"],
                    row["district"],
                    row["section_raw"],
                    row["sub_section"] or "",
                    section_codes,
                )
                city_code = CITY_CODES[normalize_city_for_compare(section.city)]
                fetch_key = (city_code, section.section_code)
                if fetch_key not in fetched:
                    fetched[fetch_key] = fetch_section_land_values(
                        city_code,
                        section.section_code,
                        timeout=timeout,
                    )
                section_cache[key] = (
                    f"{city_code}-{section.section_code}",
                    "",
                    fetched[fetch_key],
                    "",
                )
            except Exception as exc:  # noqa: BLE001 - classify as manual review.
                section_cache[key] = ("", "", None, str(exc))

        section_code, _unused, official_rows, error = section_cache[key]
        item = {
            **row,
            "section_code": section_code,
            "official_rows": "" if official_rows is None else len(official_rows),
            "new_announced_value": "",
            "new_announced_land_price": "",
            "action": "",
            "new_sys_judgment": "",
            "message": "",
        }
        if error:
            item["action"] = "flag_cadastral_manual_review"
            item["new_sys_judgment"] = JUDGMENT_CADASTRAL
            item["message"] = error
        elif official_rows == []:
            item["action"] = "flag_official_section_empty"
            item["new_sys_judgment"] = JUDGMENT_EMPTY
            item["message"] = "official section payload has zero rows"
        else:
            result = pick_land_value(official_rows or [], str(row["land_no"]))
            if result:
                item["action"] = "update_land_value"
                item["new_announced_value"] = result.announced_value or ""
                item["new_announced_land_price"] = result.announced_land_price or ""
                item["message"] = "official land number matched"
            else:
                item["action"] = "flag_official_land_no_missing"
                item["new_sys_judgment"] = JUDGMENT_MISSING
                item["message"] = "official section payload exists but land number was not found"
        out.append(item)
    return out


def export_rows(rows: list[dict[str, Any]], batch_id: str) -> Path:
    path = DEFAULT_OUTPUT_DIR / f"公告現值剩餘缺值逐筆處理_{batch_id}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "id",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no",
        "section_code",
        "official_rows",
        "announced_value",
        "announced_land_price",
        "new_announced_value",
        "new_announced_land_price",
        "action",
        "new_sys_judgment",
        "message",
        "old_sys_source",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def backup_db(batch_id: str) -> Path:
    path = LAND_MASTER_DB.with_name(f"land_master_backup_remaining_land_value_gaps_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, path)
    return path


def apply_rows(conn: sqlite3.Connection, rows: list[dict[str, Any]], batch_id: str) -> tuple[int, int]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated_values = 0
    flagged = 0
    for row in rows:
        if row["action"] == "update_land_value":
            cur = conn.execute(
                """
                UPDATE land_master
                SET announced_value = CASE
                        WHEN ? IS NOT NULL THEN ?
                        ELSE announced_value
                    END,
                    announced_land_price = CASE
                        WHEN ? IS NOT NULL THEN ?
                        ELSE announced_land_price
                    END,
                    sys_source = CASE
                        WHEN sys_source IS NULL OR TRIM(sys_source) = ''
                        THEN ?
                        ELSE sys_source
                    END,
                    sys_updated_at = ?,
                    sys_batch_id = ?
                WHERE id = ?
                  AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
                """,
                (
                    to_int(row["new_announced_value"]),
                    to_int(row["new_announced_value"]),
                    to_int(row["new_announced_land_price"]),
                    to_int(row["new_announced_land_price"]),
                    SOURCE,
                    now,
                    batch_id,
                    row["id"],
                ),
            )
            updated_values += cur.rowcount
        elif row["action"].startswith("flag_"):
            cur = conn.execute(
                """
                UPDATE land_master
                SET sys_judgment = ?,
                    sys_source = CASE
                        WHEN sys_source IS NULL OR TRIM(sys_source) = ''
                        THEN ?
                        ELSE sys_source
                    END,
                    sys_updated_at = ?,
                    sys_batch_id = ?
                WHERE id = ?
                  AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
                """,
                (
                    row["new_sys_judgment"],
                    SOURCE,
                    now,
                    batch_id,
                    row["id"],
                ),
            )
            flagged += cur.rowcount
    conn.commit()
    return updated_values, flagged


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    with connect() as conn:
        rows = classify_rows(conn, args.timeout)
        output = export_rows(rows, batch_id)
        summary: dict[str, int] = {}
        for row in rows:
            summary[row["action"]] = summary.get(row["action"], 0) + 1
        print(f"待處理列數: {len(rows):,}")
        print(f"輸出: {output}")
        for action, count in sorted(summary.items()):
            print(f"  {action}: {count:,}")
        if not args.apply:
            print("DRY-RUN only; add --apply to update values and flags.")
            return 0
        backup = backup_db(batch_id)
        updated_values, flagged = apply_rows(conn, rows, batch_id)
        print(f"備份: {backup}")
        print(f"已補公告現值/公告地價: {updated_values:,}")
        print(f"已標記原因: {flagged:,}")
        print(f"批次: {batch_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
