#!/usr/bin/env python3
"""Audit active land_master cadastral keys against official section codes.

Read-only. This report derives 台/臺 aliases from data/reference/land_section_codes.csv
and does not write land_master.db.
"""

from __future__ import annotations

import csv
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "database" / "land_master.db"
SECTION_CODES = ROOT / "data" / "reference" / "land_section_codes.csv"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")


def strip_suffix(value: str, suffix: str) -> str:
    value = (value or "").strip()
    if "(" in value:
        value = value.split("(", 1)[0].strip()
    if suffix and value.endswith(suffix):
        return value[: -len(suffix)]
    return value


def normalize_section(value: str) -> str:
    return strip_suffix(value, "段")


def normalize_sub(value: str, section: str) -> str:
    value = (value or "").strip()
    if "(" in value:
        value = value.split("(", 1)[0].strip()
    section_with_suffix = normalize_section(section) + "段"
    if section_with_suffix and value.startswith(section_with_suffix):
        value = value[len(section_with_suffix) :]
    return strip_suffix(value, "小段")


def load_official() -> tuple[set[str], set[tuple[str, str, str]], set[tuple[str, str, str, str]], dict[str, str]]:
    cities: set[str] = set()
    section_keys: set[tuple[str, str, str]] = set()
    subsection_keys: set[tuple[str, str, str, str]] = set()
    with SECTION_CODES.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            city = row["縣市名稱"].strip()
            district = row["鄉鎮市區名稱"].strip()
            section = row["段名"].strip()
            sub = row["小段名"].strip()
            cities.add(city)
            section_keys.add((city, district, section))
            subsection_keys.add((city, district, section, sub))

    alias: dict[str, str] = {}
    for city in cities:
        alias[city] = city
        alt = city.replace("臺", "台") if "臺" in city else city.replace("台", "臺")
        if alt not in cities:
            alias[alt] = city
    return cities, section_keys, subsection_keys, alias


def audit() -> list[dict[str, object]]:
    _cities, section_keys, subsection_keys, city_alias = load_official()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    rows = conn.execute(
        """
        SELECT city, district, section_raw, sub_section,
               COUNT(*) AS row_count,
               COUNT(DISTINCT normalized_land_no) AS land_no_count
        FROM land_master_active
        GROUP BY city, district, section_raw, sub_section
        ORDER BY row_count DESC
        """
    ).fetchall()
    out: list[dict[str, object]] = []
    for row in rows:
        city = row["city"] or ""
        official_city = city_alias.get(city, "")
        district = row["district"] or ""
        section = normalize_section(row["section_raw"] or "")
        sub = normalize_sub(row["sub_section"] or "", row["section_raw"] or "")
        status = ""
        message = ""
        if not official_city:
            status = "city_not_official"
            message = "縣市名稱不在官方 CSV，也無台臺 alias"
        elif (official_city, district, section) not in section_keys:
            status = "section_not_official"
            message = "縣市+區域+地段查無官方鍵"
        elif sub and (official_city, district, section, sub) not in subsection_keys:
            status = "subsection_not_official"
            message = "官方有此地段，但小段未命中"
        else:
            status = "ok"
            message = "官方鍵可解析"
        out.append(
            {
                "status": status,
                "message": message,
                "city": city,
                "official_city": official_city,
                "district": district,
                "section_raw": row["section_raw"] or "",
                "normalized_section": section,
                "sub_section": row["sub_section"] or "",
                "normalized_sub_section": sub,
                "row_count": row["row_count"],
                "land_no_count": row["land_no_count"],
            }
        )
    conn.close()
    return out


def write_csv(rows: list[dict[str, object]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "status",
        "message",
        "city",
        "official_city",
        "district",
        "section_raw",
        "normalized_section",
        "sub_section",
        "normalized_sub_section",
        "row_count",
        "land_no_count",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    rows = audit()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = OUTPUT_DIR / f"active主清冊官方段代碼驗證_{ts}.csv"
    write_csv(rows, path)
    status_counts = Counter(str(row["status"]) for row in rows)
    row_counts = Counter()
    for row in rows:
        row_counts[str(row["status"])] += int(row["row_count"])
    print(f"群組數: {len(rows):,}")
    print(f"輸出: {path}")
    for status in sorted(status_counts):
        print(f"  {status}: {status_counts[status]:,} groups / {row_counts[status]:,} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
