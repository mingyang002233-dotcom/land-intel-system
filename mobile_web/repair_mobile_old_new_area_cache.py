#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repair mobile map missing land area through official old/new land-number maps."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
HOUSEPRO_DB = ROOT / "database" / "housepro_new_20260723_holdings.db"
REPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告")
NTPC_CSV = Path(
    "/Users/xiaomingyang/Desktop/名揚EXCEL/可套用資訊檔案_資料確認後使用/"
    "04_官方地籍資料_地段新舊地號核對/官方查證資料夾/newtaipei_xinzhuang/"
    "新北市新莊地政事務所新舊地號對照表_官方_全量.csv"
)
NLSC_SCRIPT = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/一鍵工具/系統腳本_勿動/補HousePro新增土地_NLSC土地標示資料.py")
SOURCE_ID_NTPC = "newtaipei_xinzhuang_old_new_open_data_114"
SOURCE_PAGE_NTPC = "https://data.ntpc.gov.tw/datasets/00c1324c-05b4-4497-bb32-4fca669ad6e7"


def clean(value: Any) -> str:
    return str(value or "").strip().replace("\ufeff", "")


def norm_section(value: Any) -> str:
    text = clean(value)
    if "(" in text:
        text = text.split("(", 1)[0].strip()
    return text


def split_section(value: Any) -> tuple[str, str]:
    text = norm_section(value)
    if not text or "段" not in text:
        return text, ""
    main, tail = text.split("段", 1)
    return f"{main}段", tail


def norm_land_no(value: Any) -> str:
    text = clean(value).replace("地號", "").replace("之", "-").replace("－", "-")
    if not text:
        return ""
    if "-" in text:
        main, sub = text.split("-", 1)
        main_digits = re.sub(r"\D", "", main)
        sub_digits = re.sub(r"\D", "", sub)
    else:
        digits = re.sub(r"\D", "", text)
        if not digits:
            return ""
        padded = digits.zfill(8)
        main_digits, sub_digits = padded[:4], padded[4:8]
    if not main_digits:
        return ""
    return f"{int(main_digits):04d}-{int(sub_digits or 0):04d}"


def section_display(section: str, code: str) -> str:
    code = clean(code).zfill(4) if clean(code).isdigit() else clean(code)
    return f"{section}({code})" if section and code else section


def load_nlsc_module():
    spec = importlib.util.spec_from_file_location("hp_nlsc_land_info_oldnew", NLSC_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {NLSC_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    else:
        con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def ensure_old_new_schema(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS housepro_new_official_old_new_landno_map (
            source_id TEXT NOT NULL,
            city TEXT NOT NULL,
            district_code TEXT,
            district TEXT NOT NULL,
            old_section_code TEXT,
            old_section TEXT NOT NULL,
            old_sub_section TEXT,
            old_land_no TEXT NOT NULL,
            new_section_code TEXT,
            new_section TEXT NOT NULL,
            new_section_display TEXT NOT NULL,
            new_sub_section TEXT,
            new_land_no TEXT NOT NULL,
            source_page_url TEXT,
            source_file TEXT,
            imported_at TEXT NOT NULL,
            raw_json TEXT,
            PRIMARY KEY (source_id, city, district, old_section_code, old_section, old_sub_section, old_land_no, new_section_code, new_section, new_sub_section, new_land_no)
        );
        CREATE INDEX IF NOT EXISTS idx_hp_old_new_lookup
            ON housepro_new_official_old_new_landno_map(city, district, old_section, old_sub_section, old_land_no);
        CREATE INDEX IF NOT EXISTS idx_hp_old_new_target
            ON housepro_new_official_old_new_landno_map(city, district, new_section, new_sub_section, new_land_no);
        """
    )


def import_ntpc_mapping(con: sqlite3.Connection, csv_path: Path) -> int:
    ensure_old_new_schema(con)
    imported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con.execute("DELETE FROM housepro_new_official_old_new_landno_map WHERE source_id=?", (SOURCE_ID_NTPC,))
    rows: list[tuple[Any, ...]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for item in reader:
            old_section, old_sub = split_section(item.get("section_old"))
            new_section, new_sub = split_section(item.get("section_new"))
            old_land_no = norm_land_no(item.get("num_old"))
            new_land_no = norm_land_no(item.get("num_new"))
            district = clean(item.get("district_old"))
            if not (district and old_section and old_land_no and new_section and new_land_no):
                continue
            payload = {key: clean(value) for key, value in item.items()}
            rows.append(
                (
                    SOURCE_ID_NTPC,
                    "新北市",
                    "",
                    district,
                    clean(item.get("sectionnumber_old_stationid")).zfill(4),
                    old_section,
                    old_sub,
                    old_land_no,
                    clean(item.get("sectionnumber_new_stationid")).zfill(4),
                    new_section,
                    section_display(new_section, clean(item.get("sectionnumber_new_stationid"))),
                    new_sub,
                    new_land_no,
                    SOURCE_PAGE_NTPC,
                    str(csv_path),
                    imported_at,
                    json.dumps(payload, ensure_ascii=False),
                )
            )
    con.executemany(
        """
        INSERT OR IGNORE INTO housepro_new_official_old_new_landno_map (
            source_id, city, district_code, district, old_section_code, old_section,
            old_sub_section, old_land_no, new_section_code, new_section,
            new_section_display, new_sub_section, new_land_no, source_page_url,
            source_file, imported_at, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    con.commit()
    return len(rows)


def build_unique_map(con: sqlite3.Connection, city: str = "新北市") -> tuple[
    dict[tuple[str, str, str, str, str], sqlite3.Row],
    set[tuple[str, str, str, str, str]],
    dict[tuple[str, str, str, str, str], list[sqlite3.Row]],
]:
    grouped: dict[tuple[str, str, str, str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in con.execute(
        """
        SELECT city, district, old_section, COALESCE(old_sub_section,'') old_sub_section, old_land_no,
               new_section_code, new_section, new_section_display, COALESCE(new_sub_section,'') new_sub_section,
               new_land_no, source_id, source_page_url
        FROM housepro_new_official_old_new_landno_map
        WHERE city=?
        """,
        (city,),
    ):
        key = (row["city"], row["district"], row["old_section"], row["old_sub_section"], row["old_land_no"])
        grouped[key].append(row)
    unique: dict[tuple[str, str, str, str, str], sqlite3.Row] = {}
    ambiguous: set[tuple[str, str, str, str, str]] = set()
    for key, rows in grouped.items():
        targets = {
            (row["new_section_code"], row["new_section"], row["new_sub_section"], row["new_land_no"])
            for row in rows
        }
        if len(targets) == 1:
            unique[key] = rows[0]
        else:
            ambiguous.add(key)
    return unique, ambiguous, grouped


def find_nlsc_area(hp: sqlite3.Connection, key: tuple[str, str, str, str, str]) -> dict[str, Any] | None:
    city, district, section, sub_section, land_no = key
    row = hp.execute(
        """
        SELECT area_ping, use_zone, use_category, announced_current_value, announced_land_price
        FROM housepro_nlsc_land_info_cache
        WHERE city=? AND district=? AND section=? AND sub_section=? AND land_no=?
        """,
        (city, district, section, sub_section, land_no),
    ).fetchone()
    if not row or row["area_ping"] is None:
        return None
    return {
        "area_ping": clean(row["area_ping"]),
        "category": "/".join(part for part in [clean(row["use_zone"]), clean(row["use_category"])] if part),
        "source": "official_old_new_to_nlsc_land_info_exact",
        "confidence": "官方新舊地號唯一對照；NLSC現行地籍精準命中",
    }


def fetch_target_nlsc(hp: sqlite3.Connection, nlsc: Any, target: sqlite3.Row, sleep: float, timeout: int) -> tuple[dict[str, Any] | None, str]:
    candidate = nlsc.Candidate(
        "新北市",
        clean(target["district"]),
        clean(target["new_section"]),
        clean(target["new_sub_section"]),
        clean(target["new_land_no"]),
        1,
    )
    row, status = nlsc.fetch_land_info(hp, candidate, timeout=timeout)
    if row:
        nlsc.save_rows(hp, [row])
        hp.commit()
    if sleep > 0:
        time.sleep(sleep)
    if not row:
        return None, status
    return find_nlsc_area(hp, ("新北市", clean(target["district"]), clean(target["new_section"]), clean(target["new_sub_section"]), clean(target["new_land_no"]))), status


def sum_ambiguous_target_areas(
    hp: sqlite3.Connection,
    nlsc: Any,
    targets: list[sqlite3.Row],
    fetch_missing_targets: bool,
    fetched_targets: set[tuple[str, str, str, str, str]],
    sleep: float,
    timeout: int,
) -> tuple[dict[str, Any] | None, str]:
    area_sum = 0.0
    categories: list[str] = []
    target_labels: list[str] = []
    missing_statuses: list[str] = []
    seen_targets: set[tuple[str, str, str, str, str]] = set()
    for target in targets:
        new_key = (
            clean(target["city"]),
            clean(target["district"]),
            clean(target["new_section"]),
            clean(target["new_sub_section"]),
            clean(target["new_land_no"]),
        )
        if new_key in seen_targets:
            continue
        seen_targets.add(new_key)
        result = find_nlsc_area(hp, new_key)
        fetch_status = ""
        if not result and fetch_missing_targets and new_key not in fetched_targets:
            fetched_targets.add(new_key)
            result, fetch_status = fetch_target_nlsc(hp, nlsc, target, sleep=sleep, timeout=timeout)
        if not result:
            missing_statuses.append(fetch_status or "target_area_missing")
            continue
        try:
            area_sum += float(clean(result["area_ping"]).replace(",", ""))
        except ValueError:
            missing_statuses.append("target_area_not_numeric")
            continue
        if clean(result.get("category")):
            categories.append(clean(result["category"]))
        target_labels.append(f"{target['new_section_display']}{target['new_sub_section']} {target['new_land_no']}")
    if missing_statuses:
        return None, "ambiguous_targets_area_incomplete:" + ",".join(sorted(set(missing_statuses))[:5])
    if area_sum <= 0:
        return None, "ambiguous_targets_area_empty"
    category = ""
    if categories:
        category_counts = Counter(categories)
        category = category_counts.most_common(1)[0][0]
    return {
        "area_ping": f"{area_sum:.4f}",
        "category": category,
        "source": "official_old_new_multi_target_nlsc_area_sum",
        "confidence": "官方新舊地號一對多；NLSC現行地籍面積合計候選，僅供手機篩選/顯示，非正式主清冊回填；" + " / ".join(target_labels[:6]),
    }, "resolved_multi_target_sum"


def infer_neighbor_target(hp: sqlite3.Connection, old_key: tuple[str, str, str, str, str]) -> sqlite3.Row | None:
    city, district, section, sub_section, land_no = old_key
    try:
        main_text, sub_text = land_no.split("-", 1)
        main_no = int(main_text)
        sub_no = int(sub_text)
    except Exception:
        return None
    rows = hp.execute(
        """
        SELECT city, district, old_land_no, new_section_code, new_section,
               new_section_display, COALESCE(new_sub_section,'') new_sub_section,
               new_land_no, source_id, source_page_url
        FROM housepro_new_official_old_new_landno_map
        WHERE city=? AND district=? AND old_section=? AND COALESCE(old_sub_section,'')=?
          AND old_land_no LIKE ?
        """,
        (city, district, section, sub_section, f"{main_no:04d}-%"),
    ).fetchall()
    lower: list[tuple[int, sqlite3.Row]] = []
    upper: list[tuple[int, sqlite3.Row]] = []
    for row in rows:
        try:
            row_main, row_sub = row["old_land_no"].split("-", 1)
            if int(row_main) != main_no:
                continue
            row_sub_int = int(row_sub)
        except Exception:
            continue
        if row_sub_int == sub_no:
            continue
        if row_sub_int < sub_no:
            lower.append((row_sub_int, row))
        else:
            upper.append((row_sub_int, row))
    if not lower or not upper:
        return None
    lo = max(lower, key=lambda item: item[0])[1]
    hi = min(upper, key=lambda item: item[0])[1]
    lo_target = (lo["new_section_code"], lo["new_section"], lo["new_sub_section"], lo["new_land_no"])
    hi_target = (hi["new_section_code"], hi["new_section"], hi["new_sub_section"], hi["new_land_no"])
    if lo_target != hi_target:
        return None
    return lo


def repair(apply: bool, fetch_missing_targets: bool, limit: int, sleep: float, timeout: int) -> dict[str, Any]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_csv = REPORT_DIR / f"手機拜訪地圖新舊地號補面積_{stamp}.csv"
    stats: Counter[str] = Counter()
    updates: list[tuple[str, str, str, str, int]] = []
    fetched_targets: set[tuple[str, str, str, str, str]] = set()
    nlsc = load_nlsc_module()

    with connect(CACHE_DB, readonly=not apply) as cache, connect(HOUSEPRO_DB) as hp:
        nlsc.ensure_schema(hp)
        imported_rows = import_ntpc_mapping(hp, NTPC_CSV) if apply else 0
        unique_map, ambiguous, grouped_map = build_unique_map(hp, "新北市")
        rows = cache.execute(
            """
            SELECT rowid, *
            FROM mobile_visit_address_assets
            WHERE asset_type='土地'
              AND city='新北市'
              AND COALESCE(area_ping,'')=''
            ORDER BY district, section, sub_section, land_no, owner_name
            """
        ).fetchall()
        if limit > 0:
            rows = rows[:limit]
        with report_csv.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow([
                "狀態", "地主", "舊縣市", "舊區域", "舊地段", "舊小段", "舊地號",
                "新地段", "新小段", "新地號", "補面積坪", "補分類", "備註",
            ])
            for row in rows:
                old_key = (
                    clean(row["city"]),
                    clean(row["district"]),
                    norm_section(row["section"]),
                    clean(row["sub_section"]),
                    norm_land_no(row["land_no"]),
                )
                target = unique_map.get(old_key)
                if not target:
                    if old_key in ambiguous:
                        result, status = sum_ambiguous_target_areas(
                            hp,
                            nlsc,
                            grouped_map[old_key],
                            fetch_missing_targets,
                            fetched_targets,
                            sleep,
                            timeout,
                        )
                        if result:
                            stats["resolved_multi_target_sum"] += 1
                            category = clean(row["category"]) or clean(result["category"])
                            updates.append((clean(result["area_ping"]), category, clean(result["source"]), clean(result["confidence"]), int(row["rowid"])))
                            first_target = grouped_map[old_key][0]
                            writer.writerow([
                                "resolved_multi_target_sum",
                                clean(row["owner_name"]),
                                *old_key,
                                first_target["new_section_display"],
                                first_target["new_sub_section"],
                                "多新號合計",
                                result["area_ping"],
                                category,
                                result["confidence"],
                            ])
                            continue
                    else:
                        neighbor = infer_neighbor_target(hp, old_key)
                        if neighbor:
                            new_key = (
                                clean(neighbor["city"]),
                                clean(neighbor["district"]),
                                clean(neighbor["new_section"]),
                                clean(neighbor["new_sub_section"]),
                                clean(neighbor["new_land_no"]),
                            )
                            result = find_nlsc_area(hp, new_key)
                            fetch_status = ""
                            if not result and fetch_missing_targets and new_key not in fetched_targets:
                                fetched_targets.add(new_key)
                                result, fetch_status = fetch_target_nlsc(hp, nlsc, neighbor, sleep=sleep, timeout=timeout)
                            if result:
                                stats["resolved_neighbor_inferred"] += 1
                                category = clean(row["category"]) or clean(result["category"])
                                updates.append((
                                    clean(result["area_ping"]),
                                    category,
                                    "official_old_new_neighbor_inferred_to_nlsc_area",
                                    "官方新舊地號缺精準子號；上下鄰接子號同一新地號推定，僅供手機篩選/顯示，非正式主清冊回填",
                                    int(row["rowid"]),
                                ))
                                writer.writerow([
                                    "resolved_neighbor_inferred",
                                    clean(row["owner_name"]),
                                    *old_key,
                                    neighbor["new_section_display"],
                                    neighbor["new_sub_section"],
                                    neighbor["new_land_no"],
                                    result["area_ping"],
                                    category,
                                    "上下鄰接子號同一新地號推定",
                                ])
                                continue
                            status = "neighbor_inferred_target_area_missing" + (f":{fetch_status}" if fetch_status else "")
                        else:
                            status = "old_new_not_found"
                    stats[status] += 1
                    writer.writerow([status, clean(row["owner_name"]), *old_key, "", "", "", "", "", ""])
                    continue
                new_key = (
                    clean(target["city"]),
                    clean(target["district"]),
                    clean(target["new_section"]),
                    clean(target["new_sub_section"]),
                    clean(target["new_land_no"]),
                )
                result = find_nlsc_area(hp, new_key)
                fetch_status = ""
                if not result and fetch_missing_targets and new_key not in fetched_targets:
                    fetched_targets.add(new_key)
                    result, fetch_status = fetch_target_nlsc(hp, nlsc, target, sleep=sleep, timeout=timeout)
                if not result:
                    status = "mapped_target_area_missing" + (f":{fetch_status}" if fetch_status else "")
                    stats[status] += 1
                    writer.writerow([status, clean(row["owner_name"]), *old_key, target["new_section_display"], target["new_sub_section"], target["new_land_no"], "", "", ""])
                    continue
                stats["resolved"] += 1
                category = clean(row["category"]) or clean(result["category"])
                updates.append((clean(result["area_ping"]), category, clean(result["source"]), clean(result["confidence"]), int(row["rowid"])))
                writer.writerow([
                    "resolved",
                    clean(row["owner_name"]),
                    *old_key,
                    target["new_section_display"],
                    target["new_sub_section"],
                    target["new_land_no"],
                    result["area_ping"],
                    category,
                    result["confidence"],
                ])
        if apply and updates:
            cache.executemany(
                """
                UPDATE mobile_visit_address_assets
                SET area_ping=?,
                    category=CASE WHEN COALESCE(category,'')='' THEN ? ELSE category END,
                    area_source=?,
                    area_confidence=?
                WHERE rowid=?
                """,
                updates,
            )
            from repair_mobile_area_cache import refresh_point_area_summaries

            refresh_point_area_summaries(cache)
            cache.commit()
        missing_after = cache.execute(
            "SELECT COUNT(*) FROM mobile_visit_address_assets WHERE asset_type='土地' AND COALESCE(area_ping,'')=''"
        ).fetchone()[0]
        point_thresholds = {
            str(threshold): cache.execute("SELECT COUNT(*) FROM mobile_visit_points WHERE COALESCE(max_area_ping,0) >= ?", (threshold,)).fetchone()[0]
            for threshold in (50, 100, 200, 300, 500)
        }
    return {
        "apply": apply,
        "imported_ntpc_rows": imported_rows,
        "processed_rows": len(rows),
        "stats": dict(stats),
        "updates": len(updates),
        "missing_after": missing_after,
        "point_thresholds": point_thresholds,
        "report_csv": str(report_csv),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--fetch-missing-targets", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--sleep", type=float, default=0.02)
    parser.add_argument("--timeout", type=int, default=15)
    args = parser.parse_args()
    print(repair(args.apply, args.fetch_missing_targets, args.limit, args.sleep, args.timeout))


if __name__ == "__main__":
    main()
