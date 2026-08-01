#!/usr/bin/env python3
"""Flag Taoyuan airport-city / Guolin replot missing-value candidates.

This script only flags active rows that match section names directly mentioned
in official public project materials. It does not archive rows and does not
guess broader nearby sections.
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

JUDGMENT = "公告現值未補：疑似桃園航空城/菓林重劃徵收影響，待逐筆清冊確認"
SOURCE = "taoyuan_airport_city_guolin_official_pages"

RULES = [
    ("桃園市", "蘆竹區", "坑子口段", "頭前小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "竹圍段", "崁下小段", "桃園市大園區菓林市地重劃官方範圍"),
    ("桃園市", "大園區", "竹圍段", "拔子林小段", "桃園市大園區菓林市地重劃官方範圍"),
    ("桃園市", "大園區", "沙崙段", "沙崙小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "竹圍段", "崁腳小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "埔心段", "埔心小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "竹圍段", "田寮小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "埔心段", "海豐坡小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "竹圍段", "海口小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "大園區", "竹圍段", "海方厝小段", "桃園航空城區段徵收公告列示地段"),
    ("桃園市", "蘆竹區", "新庄子段", "", "桃園航空城附近地區第一期官方範圍"),
]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def create_rules_table(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.tmp_airport_replot_rules")
    conn.execute(
        """
        CREATE TEMP TABLE tmp_airport_replot_rules (
            city TEXT,
            district TEXT,
            section_raw TEXT,
            sub_section TEXT,
            reason TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO tmp_airport_replot_rules VALUES (?, ?, ?, ?, ?)",
        RULES,
    )


def fetch_candidates(conn: sqlite3.Connection) -> list[dict[str, object]]:
    create_rules_table(conn)
    rows = conn.execute(
        """
        SELECT
            lm.id, lm.city, lm.district, lm.section_raw, lm.sub_section,
            lm.land_no_raw, lm.normalized_land_no, lm.land_match_key,
            lm.owner_name, lm.owner_id_masked, lm.announced_value,
            lm.announced_land_price, r.reason,
            COALESCE(lm.sys_judgment, '') AS old_sys_judgment,
            COALESCE(lm.sys_source, '') AS old_sys_source
        FROM land_master lm
        JOIN tmp_airport_replot_rules r
          ON lm.city = r.city
         AND lm.district = r.district
         AND lm.section_raw = r.section_raw
         AND COALESCE(lm.sub_section, '') = r.sub_section
        WHERE (lm.sys_status IS NULL OR TRIM(lm.sys_status) = '' OR lm.sys_status NOT LIKE 'archived_%')
          AND (lm.announced_value IS NULL OR lm.announced_land_price IS NULL)
          AND (lm.sys_judgment IS NULL OR TRIM(lm.sys_judgment) = '')
        ORDER BY lm.city, lm.district, lm.section_raw, lm.sub_section, lm.normalized_land_no, lm.id
        """
    ).fetchall()
    out: list[dict[str, object]] = []
    for row in rows:
        item = dict(row)
        item["new_sys_judgment"] = JUDGMENT
        item["new_sys_source"] = SOURCE
        out.append(item)
    return out


def export_candidates(rows: list[dict[str, object]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"桃園航空城菓林重劃疑似公告現值缺值_{batch_id}.csv"
    fieldnames = [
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
        "announced_value",
        "announced_land_price",
        "reason",
        "old_sys_judgment",
        "new_sys_judgment",
        "old_sys_source",
        "new_sys_source",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})
    return path


def print_group_summary(conn: sqlite3.Connection) -> None:
    create_rules_table(conn)
    for row in conn.execute(
        """
        SELECT lm.city, lm.district, lm.section_raw, COALESCE(lm.sub_section, '') AS sub_section,
               COUNT(*) AS cnt, COUNT(DISTINCT lm.normalized_land_no) AS land_nos,
               MAX(r.reason) AS reason
        FROM land_master lm
        JOIN tmp_airport_replot_rules r
          ON lm.city = r.city
         AND lm.district = r.district
         AND lm.section_raw = r.section_raw
         AND COALESCE(lm.sub_section, '') = r.sub_section
        WHERE (lm.sys_status IS NULL OR TRIM(lm.sys_status) = '' OR lm.sys_status NOT LIKE 'archived_%')
          AND (lm.announced_value IS NULL OR lm.announced_land_price IS NULL)
          AND (lm.sys_judgment IS NULL OR TRIM(lm.sys_judgment) = '')
        GROUP BY lm.city, lm.district, lm.section_raw, lm.sub_section
        ORDER BY cnt DESC
        """
    ):
        sub = f" {row['sub_section']}" if row["sub_section"] else ""
        print(f"  {row['district']} {row['section_raw']}{sub}: {row['cnt']:,} 筆 / {row['land_nos']:,} 地號")


def backup_db(batch_id: str) -> Path:
    path = DB_PATH.with_name(f"land_master_backup_taoyuan_airport_flags_{batch_id}.db")
    shutil.copy2(DB_PATH, path)
    return path


def apply_flags(conn: sqlite3.Connection, batch_id: str) -> int:
    create_rules_table(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
        WHERE id IN (
            SELECT lm.id
            FROM land_master lm
            JOIN tmp_airport_replot_rules r
              ON lm.city = r.city
             AND lm.district = r.district
             AND lm.section_raw = r.section_raw
             AND COALESCE(lm.sub_section, '') = r.sub_section
            WHERE (lm.sys_status IS NULL OR TRIM(lm.sys_status) = '' OR lm.sys_status NOT LIKE 'archived_%')
              AND (lm.announced_value IS NULL OR lm.announced_land_price IS NULL)
              AND (lm.sys_judgment IS NULL OR TRIM(lm.sys_judgment) = '')
        )
        """,
        (JUDGMENT, SOURCE, now, batch_id),
    )
    conn.commit()
    return cur.rowcount


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write flags after DB backup")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    with connect() as conn:
        rows = fetch_candidates(conn)
        output = export_candidates(rows, batch_id)
        print(f"DB: {DB_PATH}")
        print(f"候選輸出: {output}")
        print(f"待標記總數: {len(rows):,}")
        print_group_summary(conn)
        if not args.apply:
            print("DRY-RUN only; add --apply to write Taoyuan airport-city candidate flags.")
            return 0
        backup = backup_db(batch_id)
        updated = apply_flags(conn, batch_id)
        print(f"備份: {backup}")
        print(f"已標記: {updated:,}")
        print(f"批次: {batch_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
