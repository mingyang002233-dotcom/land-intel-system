#!/usr/bin/env python3
"""Flag unresolved active land-value gaps after full official-section compare.

For each unjudged missing-value cadastral group, this script fetches the latest
MOI land-value payload for the official section and compares every distinct
land number in that group. It only flags a group when there are zero matches.
Mixed groups are exported but not written.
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
    normalize_land_no,
    resolve_section_code,
)


SOURCE = "moi_landprice_full_group_compare"
JUDGMENT_MISSING = "公告現值未補：官方最新資料未含清冊地號，待地號變更/重劃確認"
JUDGMENT_EMPTY = "公告現值未補：官方段代碼回傳0筆，待官方資料/段代碼確認"


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(LAND_MASTER_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def load_groups(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT city, district, section_raw, sub_section,
                   COUNT(*) AS row_count,
                   COUNT(DISTINCT normalized_land_no) AS land_no_count,
                   MIN(id) AS min_id,
                   MAX(id) AS max_id
            FROM land_master_active
            WHERE (announced_value IS NULL OR announced_land_price IS NULL)
              AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
              AND normalized_land_no IS NOT NULL
              AND TRIM(normalized_land_no) <> ''
            GROUP BY city, district, section_raw, sub_section
            ORDER BY row_count DESC
            LIMIT ?
            """,
            (limit,),
        )
    ]


def land_nos_for_group(conn: sqlite3.Connection, group: dict[str, Any]) -> list[str]:
    return [
        str(row["normalized_land_no"])
        for row in conn.execute(
            """
            SELECT DISTINCT normalized_land_no
            FROM land_master_active
            WHERE (announced_value IS NULL OR announced_land_price IS NULL)
              AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
              AND city = ?
              AND district = ?
              AND section_raw = ?
              AND COALESCE(sub_section, '') = COALESCE(?, '')
              AND normalized_land_no IS NOT NULL
              AND TRIM(normalized_land_no) <> ''
            ORDER BY normalized_land_no
            """,
            (
                group["city"],
                group["district"],
                group["section_raw"],
                group["sub_section"],
            ),
        )
    ]


def row_ids_for_group(conn: sqlite3.Connection, group: dict[str, Any]) -> list[int]:
    return [
        int(row["id"])
        for row in conn.execute(
            """
            SELECT id
            FROM land_master_active
            WHERE (announced_value IS NULL OR announced_land_price IS NULL)
              AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
              AND city = ?
              AND district = ?
              AND section_raw = ?
              AND COALESCE(sub_section, '') = COALESCE(?, '')
              AND normalized_land_no IS NOT NULL
              AND TRIM(normalized_land_no) <> ''
            ORDER BY id
            """,
            (
                group["city"],
                group["district"],
                group["section_raw"],
                group["sub_section"],
            ),
        )
    ]


def diagnose_groups(conn: sqlite3.Connection, limit: int, timeout: int) -> list[dict[str, Any]]:
    section_codes = load_section_codes()
    groups = load_groups(conn, limit)
    fetched: dict[tuple[str, str], list[dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []

    for group in groups:
        land_nos = land_nos_for_group(conn, group)
        result = {
            **group,
            "sub_section": group["sub_section"] or "",
            "section_code": "",
            "official_rows": "",
            "match_land_no_count": 0,
            "missing_land_no_count": len(land_nos),
            "status": "",
            "new_sys_judgment": "",
            "message": "",
            "sample_missing_land_nos": ";".join(land_nos[:20]),
        }
        try:
            section = resolve_section_code(
                group["city"],
                group["district"],
                group["section_raw"],
                group["sub_section"] or "",
                section_codes,
            )
            city_code = CITY_CODES[normalize_city_for_compare(section.city)]
            key = (city_code, section.section_code)
            if key not in fetched:
                fetched[key] = fetch_section_land_values(city_code, section.section_code, timeout=timeout)
            official_rows = fetched[key]
            official_land_nos = {
                normalize_land_no(str(row.get("LANDNO", "")))
                for row in official_rows
                if str(row.get("LANDNO", "")).strip()
            }
            matches = [land_no for land_no in land_nos if normalize_land_no(land_no) in official_land_nos]
            result["section_code"] = f"{city_code}-{section.section_code}"
            result["official_rows"] = len(official_rows)
            result["match_land_no_count"] = len(matches)
            result["missing_land_no_count"] = len(land_nos) - len(matches)
            if not official_rows:
                result["status"] = "flag_official_section_empty"
                result["new_sys_judgment"] = JUDGMENT_EMPTY
                result["message"] = "official section payload has zero rows"
            elif matches:
                result["status"] = "skip_mixed_official_matches"
                result["message"] = "some land numbers exist in official payload; do not flag whole group"
            else:
                result["status"] = "flag_official_land_no_missing"
                result["new_sys_judgment"] = JUDGMENT_MISSING
                result["message"] = "official section payload exists but no group land number matched"
        except Exception as exc:  # noqa: BLE001 - continue diagnostic.
            result["status"] = "skip_error"
            result["message"] = str(exc)
        results.append(result)
    return results


def export_results(results: list[dict[str, Any]], batch_id: str) -> Path:
    path = DEFAULT_OUTPUT_DIR / f"公告現值未判定缺值完整比對_{batch_id}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "city",
        "district",
        "section_raw",
        "sub_section",
        "row_count",
        "land_no_count",
        "min_id",
        "max_id",
        "section_code",
        "official_rows",
        "match_land_no_count",
        "missing_land_no_count",
        "status",
        "new_sys_judgment",
        "message",
        "sample_missing_land_nos",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        writer.writerows(results)
    return path


def backup_db(batch_id: str) -> Path:
    path = LAND_MASTER_DB.with_name(f"land_master_backup_land_value_gap_reasons_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, path)
    return path


def apply_flags(conn: sqlite3.Connection, results: list[dict[str, Any]], batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    count = 0
    for group in results:
        judgment = group.get("new_sys_judgment") or ""
        if group["status"] not in ("flag_official_section_empty", "flag_official_land_no_missing"):
            continue
        if not judgment:
            continue
        ids = row_ids_for_group(conn, group)
        for row_id in ids:
            cur = conn.execute(
                """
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
                WHERE id = ?
                  AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
                """,
                (judgment, SOURCE, now, batch_id, row_id),
            )
            count += cur.rowcount
    conn.commit()
    return count


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    with connect() as conn:
        results = diagnose_groups(conn, args.limit, args.timeout)
        output = export_results(results, batch_id)
        print(f"完整比對群組: {len(results):,}")
        print(f"輸出: {output}")
        summary: dict[str, int] = {}
        rows_to_flag = 0
        for row in results:
            summary[row["status"]] = summary.get(row["status"], 0) + 1
            if row["status"].startswith("flag_"):
                rows_to_flag += int(row["row_count"])
        for status, count in sorted(summary.items()):
            print(f"  {status}: {count}")
        print(f"可標記列數: {rows_to_flag:,}")
        if not args.apply:
            print("DRY-RUN only; add --apply to write sys_judgment flags.")
            return 0
        backup = backup_db(batch_id)
        updated = apply_flags(conn, results, batch_id)
        print(f"備份: {backup}")
        print(f"已標記: {updated:,}")
        print(f"批次: {batch_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
