#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archive active land_master rows proven by official Linkou Gongyi allocation PDFs.

The official PDFs list old parcels before the Linkou Gongyi urban land
readjustment. Matching rows are archived, not deleted, so they remain available
for old/new parcel comparison.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sqlite3
import ssl
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

from pypdf import PdfReader


BASE_DIR = Path(__file__).resolve().parents[1]
LAND_MASTER_DB = BASE_DIR / "data/database/land_master.db"
DEFAULT_PDF_DIR = BASE_DIR / "evidence/official/linkou_gongyi"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")

SOURCE_URL = "https://www.land.ntpc.gov.tw/News.aspx?n=9765&sms=9439"
ARCHIVE_STATUS = "archived_expropriated_replot"
JUDGMENT = "林口工一市地重劃官方分配清冊列示重劃前舊地號，封存供新舊地號比對"

OFFICIAL_PDFS = {
    "linkou_gongyi_allocation_1.pdf": "https://www-ws.land.ntpc.gov.tw/Download.ashx?u=LzAwMS9VcGxvYWQvMS9yZWxmaWxlLzk0MzkvNjM4Njk3L2ZmYmMyM2U2LTAxOTYtNDYzNi1iNzY5LTliMzE3MmU2MDc1OS5wZGY%3d&n=5p6X5Y%2bj5bel5LiA5biC5Zyw6YeN5YqD5Y2A6YeN5YqD5YmN5b6M5Zyf5Zyw5YiG6YWN5riF5YaKKOesrOS4gOWGiikucGRm&icon=..pdf",
    "linkou_gongyi_allocation_2.pdf": "https://www-ws.land.ntpc.gov.tw/Download.ashx?u=LzAwMS9VcGxvYWQvMS9yZWxmaWxlLzk0MzkvNjM4Njk3LzE5MDdmY2EwLWE2OGEtNDk0MC1iZWQzLTE4YzcwYTJmODJjYS5wZGY%3d&n=5p6X5Y%2bj5bel5LiA5biC5Zyw6YeN5YqD5Y2A6YeN5YqD5YmN5b6M5Zyf5Zyw5YiG6YWN5riF5YaKKOesrOS6jOWGiikucGRm&icon=..pdf",
    "linkou_gongyi_allocation_3.pdf": "https://www-ws.land.ntpc.gov.tw/Download.ashx?u=LzAwMS9VcGxvYWQvMS9yZWxmaWxlLzk0MzkvNjM4Njk3L2JmOGZlM2MzLTU2MjUtNGM3OS04MTZhLTI3MjEyNTZlMWJkOS5wZGY%3d&n=5p6X5Y%2bj5bel5LiA5biC5Zyw6YeN5YqD5Y2A6YeN5YqD5YmN5b6M5Zyf5Zyw5YiG6YWN5riF5YaKKOesrOS4ieWGiikucGRm&icon=..pdf",
    "linkou_gongyi_allocation_4.pdf": "https://www-ws.land.ntpc.gov.tw/Download.ashx?u=LzAwMS9VcGxvYWQvMS9yZWxmaWxlLzk0MzkvNjM4Njk3LzY2MmM4YjczLTdmMGQtNDI0Mi04NjhlLTI0ODVkNzhkMmU5Ni5wZGY%3d&n=5p6X5Y%2bj5bel5LiA5biC5Zyw6YeN5YqD5Y2A6YeN5YqD5YmN5b6M5Zyf5Zyw5YiG6YWN5riF5YaKKOesrOWbm%2bWGiikucGRm&icon=..pdf",
}


def ensure_official_pdfs(pdf_dir: Path) -> None:
    pdf_dir.mkdir(parents=True, exist_ok=True)
    context = ssl._create_unverified_context()
    for name, url in OFFICIAL_PDFS.items():
        path = pdf_dir / name
        if path.exists() and path.stat().st_size > 1000:
            continue
        req = urllib.request.Request(url, headers={"User-Agent": "land-intel-system/1.0"})
        with urllib.request.urlopen(req, timeout=120, context=context) as resp:
            path.write_bytes(resp.read())


def extract_old_parcels(pdf_dir: Path) -> set[tuple[str, str, str]]:
    parcels: set[tuple[str, str, str]] = set()
    ensure_official_pdfs(pdf_dir)
    pdfs = sorted(pdf_dir.glob("linkou_gongyi_allocation_*.pdf"))
    if not pdfs:
        raise FileNotFoundError(f"找不到林口工一分配清冊 PDF：{pdf_dir}")

    pattern = re.compile(r"林口\s+(南勢埔|小南灣)\s+(頭湖|頂福)\s+(\d{4}-\d{4})")
    section_map = {"南勢埔": "南勢埔段", "小南灣": "小南灣段"}
    sub_map = {"頭湖": "頭湖小段", "頂福": "頂福小段"}
    for pdf in pdfs:
        reader = PdfReader(str(pdf))
        for page in reader.pages:
            text = page.extract_text() or ""
            for match in pattern.finditer(text):
                parcels.add((section_map[match.group(1)], sub_map[match.group(2)], match.group(3)))
    return parcels


def fetch_matches(conn: sqlite3.Connection, parcels: set[tuple[str, str, str]]) -> list[dict]:
    conn.row_factory = sqlite3.Row
    rows: list[dict] = []
    for section, sub_section, land_no in sorted(parcels):
        for row in conn.execute(
            """
            SELECT id, city, district, section_raw, sub_section, land_no_raw,
                   normalized_land_no, owner_name, announced_value,
                   announced_land_price, sys_status, sys_source, sys_judgment
            FROM land_master_active
            WHERE city = '新北市'
              AND district = '林口區'
              AND section_raw = ?
              AND COALESCE(sub_section, '') = ?
              AND COALESCE(normalized_land_no, land_no_raw) = ?
            ORDER BY id
            """,
            (section, sub_section, land_no),
        ):
            rows.append(dict(row))
    return rows


def write_change_log(path: Path, rows: list[dict], batch_id: str, dry_run: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "batch_id",
        "dry_run",
        "action",
        "id",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "normalized_land_no",
        "owner_name",
        "old_sys_status",
        "new_sys_status",
        "old_sys_judgment",
        "new_sys_judgment",
        "source_url",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "batch_id": batch_id,
                    "dry_run": "yes" if dry_run else "no",
                    "action": "archive_linkou_gongyi_official_old_parcel",
                    "id": row["id"],
                    "city": row["city"],
                    "district": row["district"],
                    "section_raw": row["section_raw"],
                    "sub_section": row["sub_section"],
                    "land_no_raw": row["land_no_raw"],
                    "normalized_land_no": row["normalized_land_no"],
                    "owner_name": row["owner_name"],
                    "old_sys_status": row["sys_status"] or "",
                    "new_sys_status": ARCHIVE_STATUS,
                    "old_sys_judgment": row["sys_judgment"] or "",
                    "new_sys_judgment": JUDGMENT,
                    "source_url": SOURCE_URL,
                }
            )


def backup_db() -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_linkou_gongyi_archive_{ts}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def apply_archive(conn: sqlite3.Connection, rows: list[dict], batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    count = 0
    for row in rows:
        cur = conn.execute(
            """
            UPDATE land_master
            SET sys_status = ?,
                sys_judgment = ?,
                sys_source = CASE
                    WHEN sys_source IS NULL OR sys_source = '' THEN 'ntpc_linkou_gongyi_official_allocation'
                    ELSE sys_source
                END,
                sys_updated_at = ?,
                sys_batch_id = ?
            WHERE id = ?
            """,
            (ARCHIVE_STATUS, JUDGMENT, now, batch_id, row["id"]),
        )
        count += cur.rowcount
    conn.commit()
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="Archive Linkou Gongyi official old parcels")
    parser.add_argument("--pdf-dir", type=Path, default=DEFAULT_PDF_DIR)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--no-log",
        action="store_true",
        help="do not write a dry-run change log; intended for smoke tests",
    )
    args = parser.parse_args()

    batch_id = datetime.now().strftime("archive_linkou_gongyi_%Y%m%d_%H%M%S")
    parcels = extract_old_parcels(args.pdf_dir)
    with sqlite3.connect(LAND_MASTER_DB) as conn:
        rows = fetch_matches(conn, parcels)

    log_path = OUTPUT_DIR / f"林口工一官方清冊舊地號封存_change_log_{batch_id}.csv"
    write_log = args.apply or not args.no_log
    if write_log:
        write_change_log(log_path, rows, batch_id, dry_run=not args.apply)

    print("林口工一官方清冊舊地號封存 dry-run" if not args.apply else "林口工一官方清冊舊地號封存")
    print(f"  官方清冊舊地號：{len(parcels):,} 筆")
    for (section, sub_section), count in Counter((p[0], p[1]) for p in parcels).most_common():
        print(f"  - {section}{sub_section}：{count:,} 筆舊地號")
    print(f"  命中 active rows：{len(rows):,} 筆")
    for (section, sub_section), count in Counter((r['section_raw'], r['sub_section']) for r in rows).most_common():
        print(f"  - {section}{sub_section}：{count:,} 筆")
    print(f"  change log：{log_path if write_log else '未輸出'}")

    if not args.apply:
        print("  land_master.db：未寫入")
        return 0

    if not rows:
        print("  land_master.db：未寫入（0 筆）")
        return 0
    backup = backup_db()
    with sqlite3.connect(LAND_MASTER_DB) as conn:
        updated = apply_archive(conn, rows, batch_id)
        verified = conn.execute(
            "SELECT COUNT(*) FROM land_master WHERE sys_batch_id = ?",
            (batch_id,),
        ).fetchone()[0]
    print(f"  備份：{backup}")
    print(f"  實際封存：{updated:,} 筆")
    print(f"  驗證 batch 筆數：{verified:,} 筆")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
