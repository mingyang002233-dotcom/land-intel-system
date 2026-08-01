#!/usr/bin/env python3
"""Flag Linkou old-section active rows whose land values cannot be resolved.

Official NTPC material confirms Linkou New Town phase 3/4 replotting covers
parts of Nangshipu, Jingpu, and Xiaonanwan sections. Because the public page
does not provide parcel-by-parcel allocation rows, this script only flags
active missing-value rows as suspected candidates. It never archives rows.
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

JUDGMENT = "公告現值未補：疑似林口新市鎮第三期重劃影響，待逐筆清冊確認"
SOURCE = "ntpc_linkou_newtown_phase3_replot_page"
SECTIONS = ("南勢埔段", "菁埔段", "小南灣段")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def candidate_where() -> str:
    placeholders = ",".join("?" for _ in SECTIONS)
    return f"""
        (sys_status IS NULL OR TRIM(sys_status) = '' OR sys_status NOT LIKE 'archived_%')
        AND city = '新北市'
        AND district = '林口區'
        AND section_raw IN ({placeholders})
        AND (announced_value IS NULL OR announced_land_price IS NULL)
        AND (sys_judgment IS NULL OR TRIM(sys_judgment) = '')
    """


def fetch_candidates(conn: sqlite3.Connection) -> list[dict[str, object]]:
    rows = conn.execute(
        f"""
        SELECT
            id, city, district, section_raw, sub_section, land_no_raw,
            normalized_land_no, land_match_key, owner_name, owner_id_masked,
            announced_value, announced_land_price, sys_status,
            COALESCE(sys_judgment, '') AS old_sys_judgment,
            COALESCE(sys_source, '') AS old_sys_source
        FROM land_master
        WHERE {candidate_where()}
        ORDER BY section_raw, sub_section, normalized_land_no, id
        """,
        SECTIONS,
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
    path = OUTPUT_DIR / f"林口新市鎮第三期重劃疑似公告現值缺值_{batch_id}.csv"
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
    for row in conn.execute(
        f"""
        SELECT section_raw, COALESCE(sub_section, '') AS sub_section,
               COUNT(*) AS cnt, COUNT(DISTINCT normalized_land_no) AS land_nos
        FROM land_master
        WHERE {candidate_where()}
        GROUP BY section_raw, sub_section
        ORDER BY cnt DESC
        """,
        SECTIONS,
    ):
        sub = f" {row['sub_section']}" if row["sub_section"] else ""
        print(f"  {row['section_raw']}{sub}: {row['cnt']:,} 筆 / {row['land_nos']:,} 地號")


def backup_db(batch_id: str) -> Path:
    path = DB_PATH.with_name(f"land_master_backup_linkou_replot_flags_{batch_id}.db")
    shutil.copy2(DB_PATH, path)
    return path


def apply_flags(conn: sqlite3.Connection, batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
        WHERE {candidate_where()}
        """,
        (JUDGMENT, SOURCE, now, batch_id, *SECTIONS),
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
            print("DRY-RUN only; add --apply to write Linkou replot candidate flags.")
            return 0
        backup = backup_db(batch_id)
        updated = apply_flags(conn, batch_id)
        print(f"備份: {backup}")
        print(f"已標記: {updated:,}")
        print(f"批次: {batch_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
