#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repair mobile map area/category cache from official HousePro review layers."""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
HOUSEPRO_DB = ROOT / "database" / "housepro_new_20260723_holdings.db"
REPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告")


def clean(value: Any) -> str:
    return str(value or "").strip()


def norm_section(value: Any) -> str:
    return re.sub(r"\([^)]*\)", "", clean(value))


def norm_land_no(value: Any) -> str:
    return clean(value).replace("地號", "")


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    else:
        con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def lookup_official_area(hp: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    city = clean(row["city"])
    district = clean(row["district"])
    section = norm_section(row["section"])
    sub_section = clean(row["sub_section"])
    land_no = norm_land_no(row["land_no"])
    if not (city and district and section and land_no):
        return {"status": "missing_key"}

    review = hp.execute(
        """
        SELECT area_ping, review_category, review_source, review_confidence
        FROM housepro_land_review_index
        WHERE city=? AND district=? AND section=? AND sub_section=? AND land_no=?
        """,
        (city, district, section, sub_section, land_no),
    ).fetchone()
    if review and clean(review["area_ping"]):
        return {
            "status": "resolved",
            "area_ping": clean(review["area_ping"]),
            "category": clean(review["review_category"]),
            "source": "housepro_land_review_index_exact",
            "confidence": clean(review["review_confidence"]),
        }
    if review:
        return {"status": "exact_review_area_null", "category": clean(review["review_category"])}

    official = hp.execute(
        """
        SELECT 官方土地面積坪, 土地用途分類, 官方校正狀態
        FROM housepro_new_master27_official_indexed
        WHERE 縣市=? AND 地區=? AND 地段=? AND 小段=? AND 地號=?
          AND 官方土地面積坪 IS NOT NULL
        LIMIT 1
        """,
        (city, district, section, sub_section, land_no),
    ).fetchone()
    if official and clean(official["官方土地面積坪"]):
        return {
            "status": "resolved",
            "area_ping": clean(official["官方土地面積坪"]),
            "category": clean(official["土地用途分類"]),
            "source": "housepro_new_master27_official_indexed_exact",
            "confidence": clean(official["官方校正狀態"]),
        }

    nlsc = hp.execute(
        """
        SELECT area_ping, use_zone, use_category, announced_current_value, announced_land_price
        FROM housepro_nlsc_land_info_cache
        WHERE city=? AND district=? AND section=? AND sub_section=? AND land_no=?
          AND area_ping IS NOT NULL
        LIMIT 1
        """,
        (city, district, section, sub_section, land_no),
    ).fetchone()
    if nlsc and clean(nlsc["area_ping"]):
        category_parts = [clean(nlsc["use_zone"]), clean(nlsc["use_category"])]
        return {
            "status": "resolved",
            "area_ping": clean(nlsc["area_ping"]),
            "category": "/".join(part for part in category_parts if part),
            "source": "housepro_nlsc_land_info_cache_exact",
            "confidence": "NLSC土地標示精準地籍命中",
        }

    same_section = hp.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN area_ping IS NOT NULL THEN 1 ELSE 0 END) AS with_area
        FROM housepro_land_review_index
        WHERE city=? AND district=? AND section=? AND land_no=?
        """,
        (city, district, section, land_no),
    ).fetchone()
    if same_section and int(same_section["total"] or 0) > 0:
        unique_rows = hp.execute(
            """
            SELECT DISTINCT area_ping, review_category
            FROM housepro_land_review_index
            WHERE city=? AND district=? AND section=? AND land_no=?
              AND area_ping IS NOT NULL
            """,
            (city, district, section, land_no),
        ).fetchall()
        unique_areas = {round(float(candidate["area_ping"]), 3) for candidate in unique_rows if candidate["area_ping"] is not None}
        if len(unique_areas) == 1:
            candidate = unique_rows[0]
            return {
                "status": "resolved_candidate",
                "area_ping": clean(candidate["area_ping"]),
                "category": clean(candidate["review_category"]),
                "source": "housepro_land_review_same_section_unique_area_subsection_pending",
                "confidence": "小段不一致；同段同地號唯一面積候選，僅供手機篩選/顯示，非正式主清冊回填",
            }
        return {
            "status": "same_section_land_different_subsection",
            "same_section_total": int(same_section["total"] or 0),
            "same_section_with_area": int(same_section["with_area"] or 0),
        }
    return {"status": "not_covered_by_housepro_official_review"}


def refresh_point_area_summaries(cache: sqlite3.Connection) -> None:
    asset_cols = {row[1] for row in cache.execute("PRAGMA table_info(mobile_visit_address_assets)").fetchall()}
    for col_name, col_type in (
        ("area_source", "TEXT"),
        ("area_confidence", "TEXT"),
    ):
        if col_name not in asset_cols:
            cache.execute(f"ALTER TABLE mobile_visit_address_assets ADD COLUMN {col_name} {col_type}")
    cols = {row[1] for row in cache.execute("PRAGMA table_info(mobile_visit_points)").fetchall()}
    for col_name, col_type in (
        ("max_area_ping", "REAL DEFAULT 0"),
        ("large_asset_count_50", "INTEGER DEFAULT 0"),
        ("large_asset_count_100", "INTEGER DEFAULT 0"),
        ("large_asset_count_200", "INTEGER DEFAULT 0"),
        ("large_asset_count_300", "INTEGER DEFAULT 0"),
        ("large_asset_count_500", "INTEGER DEFAULT 0"),
        ("area_source", "TEXT"),
        ("area_confidence", "TEXT"),
    ):
        if col_name not in cols:
            cache.execute(f"ALTER TABLE mobile_visit_points ADD COLUMN {col_name} {col_type}")
    cache.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_points_max_area ON mobile_visit_points(max_area_ping)")
    cache.execute(
        """
        WITH asset_area AS (
            SELECT
                address_key,
                MAX(CAST(REPLACE(area_ping, ',', '') AS REAL)) AS max_area_ping,
                SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 50 THEN 1 ELSE 0 END) AS c50,
                SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 100 THEN 1 ELSE 0 END) AS c100,
                SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 200 THEN 1 ELSE 0 END) AS c200,
                SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 300 THEN 1 ELSE 0 END) AS c300,
                SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 500 THEN 1 ELSE 0 END) AS c500
            FROM mobile_visit_address_assets
            WHERE COALESCE(area_ping, '') <> ''
            GROUP BY address_key
        )
        UPDATE mobile_visit_points
        SET
            max_area_ping = COALESCE((SELECT max_area_ping FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
            large_asset_count_50 = COALESCE((SELECT c50 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
            large_asset_count_100 = COALESCE((SELECT c100 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
            large_asset_count_200 = COALESCE((SELECT c200 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
            large_asset_count_300 = COALESCE((SELECT c300 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
            large_asset_count_500 = COALESCE((SELECT c500 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0)
        WHERE point_id LIKE 'master_addr_%'
        """
    )


def repair(apply: bool = False) -> dict[str, Any]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    gap_path = REPORT_DIR / f"手機拜訪地圖缺坪數原因分類_{stamp}.csv"
    sample_path = REPORT_DIR / f"手機拜訪地圖坪數回補抽樣_{stamp}.csv"
    stats: Counter[str] = Counter()
    samples: list[list[Any]] = []
    updates: list[tuple[str, str, str, str, int]] = []

    with connect(CACHE_DB, readonly=not apply) as cache, connect(HOUSEPRO_DB, readonly=True) as hp:
        if apply:
            refresh_point_area_summaries(cache)
        rows = cache.execute(
            """
            SELECT rowid, *
            FROM mobile_visit_address_assets
            WHERE COALESCE(area_ping, '') = ''
              AND asset_type='土地'
            ORDER BY city, district, section, sub_section, land_no, source_label
            """
        ).fetchall()
        with gap_path.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["狀態", "縣市", "區域", "地段", "小段", "地號", "來源", "地主", "地址", "補面積坪", "補分類", "補來源", "備註"])
            for row in rows:
                result = lookup_official_area(hp, row)
                status = clean(result.get("status"))
                stats[status] += 1
                if status in {"resolved", "resolved_candidate"}:
                    area = clean(result.get("area_ping"))
                    category = clean(row["category"]) or clean(result.get("category"))
                    updates.append((area, category, clean(result.get("source")), clean(result.get("confidence")), int(row["rowid"])))
                    if len(samples) < 80:
                        samples.append([
                            clean(row["city"]),
                            clean(row["district"]),
                            clean(row["section"]),
                            clean(row["sub_section"]),
                            clean(row["land_no"]),
                            clean(row["owner_name"]),
                            area,
                            category,
                            clean(result.get("source")),
                        ])
                writer.writerow([
                    status,
                    clean(row["city"]),
                    clean(row["district"]),
                    clean(row["section"]),
                    clean(row["sub_section"]),
                    clean(row["land_no"]),
                    clean(row["source_label"]),
                    clean(row["owner_name"]),
                    clean(row["address"]),
                    clean(result.get("area_ping")),
                    clean(result.get("category")),
                    clean(result.get("source")),
                    clean(result.get("confidence")) or f"same_section_total={result.get('same_section_total', '')};same_section_with_area={result.get('same_section_with_area', '')}",
                ])
        with sample_path.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["縣市", "區域", "地段", "小段", "地號", "地主", "補面積坪", "補分類", "補來源"])
            writer.writerows(samples)
        if apply and updates:
            cache.executemany(
                """
                UPDATE mobile_visit_address_assets
                SET area_ping=?,
                    category=CASE WHEN COALESCE(category, '')='' THEN ? ELSE category END,
                    area_source=?,
                    area_confidence=?
                WHERE rowid=?
                """,
                updates,
            )
            refresh_point_area_summaries(cache)
            cache.commit()
        missing_after = cache.execute(
            "SELECT COUNT(*) FROM mobile_visit_address_assets WHERE COALESCE(area_ping, '')='' AND asset_type='土地'"
        ).fetchone()[0]
        point_thresholds = {
            str(threshold): cache.execute("SELECT COUNT(*) FROM mobile_visit_points WHERE COALESCE(max_area_ping, 0) >= ?", (threshold,)).fetchone()[0]
            for threshold in (50, 100, 200, 300, 500)
        }

    return {
        "apply": apply,
        "stats": dict(stats),
        "updates": len(updates),
        "missing_after": missing_after,
        "point_thresholds": point_thresholds,
        "gap_report": str(gap_path),
        "sample_report": str(sample_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(repair(apply=args.apply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
