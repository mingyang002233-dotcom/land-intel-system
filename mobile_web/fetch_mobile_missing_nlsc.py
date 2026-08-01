#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch NLSC land attributes for mobile-map asset rows still missing area."""

from __future__ import annotations

import argparse
import importlib.util
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
HOUSEPRO_DB = ROOT / "database" / "housepro_new_20260723_holdings.db"
NLSC_SCRIPT = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/一鍵工具/系統腳本_勿動/補HousePro新增土地_NLSC土地標示資料.py")


def load_nlsc_module():
    spec = importlib.util.spec_from_file_location("hp_nlsc_land_info", NLSC_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {NLSC_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def clean(value) -> str:
    return str(value or "").strip()


def norm_section(value) -> str:
    text = clean(value)
    if "(" in text:
        text = text.split("(", 1)[0].strip()
    return text


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="0 means all missing distinct mobile land keys")
    parser.add_argument("--sleep", type=float, default=0.03)
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()

    nlsc = load_nlsc_module()
    run_id = "mobile_missing_nlsc_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    fetched = 0
    found = 0
    no_result = 0
    errors = 0
    rows_to_save = []
    by_status: dict[str, int] = {}

    cache = sqlite3.connect(CACHE_DB)
    cache.row_factory = sqlite3.Row
    hp = sqlite3.connect(HOUSEPRO_DB, timeout=60)
    hp.row_factory = sqlite3.Row
    nlsc.ensure_schema(hp)

    sql = """
        SELECT city, district, section, sub_section, REPLACE(land_no, '地號', '') AS land_no, COUNT(*) AS holding_rows
        FROM mobile_visit_address_assets
        WHERE asset_type='土地' AND COALESCE(area_ping, '')=''
        GROUP BY city, district, section, sub_section, REPLACE(land_no, '地號', '')
        ORDER BY holding_rows DESC, city, district, section, sub_section, land_no
    """
    if args.limit > 0:
        sql += " LIMIT ?"
        source_rows = cache.execute(sql, (args.limit,)).fetchall()
    else:
        source_rows = cache.execute(sql).fetchall()

    candidates = [
        nlsc.Candidate(
            clean(row["city"]),
            clean(row["district"]),
            norm_section(row["section"]),
            clean(row["sub_section"]),
            clean(row["land_no"]),
            int(row["holding_rows"] or 0),
        )
        for row in source_rows
    ]

    hp.execute(
        """
        INSERT OR REPLACE INTO housepro_nlsc_land_info_runs(
            run_id, started_at, requested_keys, message
        ) VALUES (?, ?, ?, ?)
        """,
        (run_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), len(candidates), "mobile_missing_area_started"),
    )
    hp.commit()

    for idx, candidate in enumerate(candidates, 1):
        cached = hp.execute(
            """
            SELECT 1 FROM housepro_nlsc_land_info_cache
            WHERE city=? AND district=? AND section=? AND sub_section=? AND land_no=?
            """,
            (candidate.city.replace("台", "臺"), candidate.district, candidate.section, candidate.sub_section, nlsc.display_land_no(candidate.land_no)),
        ).fetchone()
        if cached:
            continue
        try:
            row, status = nlsc.fetch_land_info(hp, candidate, timeout=args.timeout)
            by_status[status] = by_status.get(status, 0) + 1
            fetched += 1
            if row:
                rows_to_save.append(row)
                found += 1
            else:
                no_result += 1
        except Exception as exc:
            errors += 1
            status = type(exc).__name__
            by_status[status] = by_status.get(status, 0) + 1
        if len(rows_to_save) >= 100:
            nlsc.save_rows(hp, rows_to_save)
            hp.commit()
            rows_to_save.clear()
        if idx % 200 == 0:
            print({"idx": idx, "fetched": fetched, "found": found, "no_result": no_result, "errors": errors, "by_status": by_status}, flush=True)
        if args.sleep > 0:
            time.sleep(args.sleep)

    if rows_to_save:
        nlsc.save_rows(hp, rows_to_save)
        hp.commit()
    hp.execute(
        """
        UPDATE housepro_nlsc_land_info_runs
        SET finished_at=?, found_keys=?, no_result_keys=?, error_keys=?, message=?
        WHERE run_id=?
        """,
        (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            found,
            no_result,
            errors,
            "mobile_missing_area_completed " + str(by_status),
            run_id,
        ),
    )
    hp.commit()
    cache.close()
    hp.close()
    print({"run_id": run_id, "requested": len(candidates), "fetched": fetched, "found": found, "no_result": no_result, "errors": errors, "by_status": by_status})


if __name__ == "__main__":
    main()
