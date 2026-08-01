#!/usr/bin/env python3
"""Read-only audit of land_master rows against an official old/new land-number table."""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook


DEFAULT_DB = Path("data/database/land_master.db")


def normalize_land_no(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    match = re.match(r"^(\d{1,4})(?:-(\d{1,4}))?$", text)
    if match:
        main = int(match.group(1))
        sub = int(match.group(2) or 0)
        return f"{main:04d}{sub:04d}"
    digits = re.sub(r"\D", "", text)
    return digits.zfill(8) if digits else text


def format_land_no(value: str) -> str:
    text = str(value).strip()
    if re.match(r"^\d{8}$", text):
        return f"{text[:4]}-{text[4:]}"
    return text


def load_xlsx_mapping(path: Path, district: str, official_old_section: str, old_section_code: str | None) -> dict[str, tuple[str, str, str]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    mapping: dict[str, tuple[str, str, str]] = {}

    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    if not header:
        return mapping

    for row in rows:
        if len(row) < 8:
            continue
        _district_code, row_district, new_code, new_section, new_land_no, row_old_code, row_old_section, old_land_no = row[:8]
        if row_district != district or row_old_section != official_old_section:
            continue
        if old_section_code and str(row_old_code).zfill(4) != str(old_section_code).zfill(4):
            continue
        mapping[normalize_land_no(old_land_no)] = (
            str(new_code).zfill(4),
            str(new_section),
            normalize_land_no(new_land_no),
        )
    return mapping


def load_csv_mapping(path: Path, district: str, official_old_section: str, old_section_code: str | None) -> dict[str, tuple[str, str, str]]:
    mapping: dict[str, tuple[str, str, str]] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            row_district = row.get("district_old") or row.get("舊轄區")
            row_old_code = row.get("sectionnumber_old_stationid") or row.get("舊段代碼")
            row_old_section = row.get("section_old") or row.get("舊段名")
            old_land_no = row.get("num_old") or row.get("舊地號")
            new_code = row.get("sectionnumber_new_stationid") or row.get("新段代碼")
            new_section = row.get("section_new") or row.get("新段名")
            new_land_no = row.get("num_new") or row.get("新地號")
            if row_district != district or row_old_section != official_old_section:
                continue
            if old_section_code and str(row_old_code).zfill(4) != str(old_section_code).zfill(4):
                continue
            mapping[normalize_land_no(old_land_no)] = (
                str(new_code).zfill(4),
                str(new_section),
                normalize_land_no(new_land_no),
            )
    return mapping


def load_mapping(path: Path, district: str, official_old_section: str, old_section_code: str | None) -> dict[str, tuple[str, str, str]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return load_csv_mapping(path, district, official_old_section, old_section_code)
    if suffix in {".xlsx", ".xlsm"}:
        return load_xlsx_mapping(path, district, official_old_section, old_section_code)
    raise ValueError(f"Unsupported old/new land-number file type: {path}")


def fetch_master_rows(db_path: Path, city: str, district: str, old_section: str, old_sub_section: str | None) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    sql = """
        SELECT id, city, district, section_raw, COALESCE(sub_section, '') AS sub_section,
               land_no_raw, normalized_land_no, owner_name, owner_id_masked, owner_id_full,
               sys_judgment
        FROM land_master_active
        WHERE city = ? AND district = ? AND section_raw = ?
    """
    params: list[object] = [city, district, old_section]
    if old_sub_section is not None:
        sql += " AND COALESCE(sub_section, '') = ?"
        params.append(old_sub_section)
    sql += " ORDER BY normalized_land_no, land_no_raw, id"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


def write_audit_csv(output: Path, rows: list[sqlite3.Row], mapping: dict[str, tuple[str, str, str]]) -> Counter[str]:
    output.parent.mkdir(parents=True, exist_ok=True)
    counts: Counter[str] = Counter()
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "id",
            "縣市",
            "區域",
            "舊地段",
            "小段",
            "舊地號_主清冊",
            "舊地號_官方格式",
            "新地段代碼",
            "新地段",
            "新地號",
            "比對結果",
            "地主",
            "遮罩ID",
            "完整ID",
            "sys_judgment",
        ])
        for row in rows:
            old8 = normalize_land_no(row["normalized_land_no"] or row["land_no_raw"])
            hit = mapping.get(old8)
            if hit:
                new_code, new_section, new_land = hit
                result = "matched_official_old_new_landno"
                counts[new_section] += 1
            else:
                new_code = new_section = new_land = ""
                result = "not_found_in_official_old_new_table"
                counts["未命中"] += 1
            writer.writerow([
                row["id"],
                row["city"],
                row["district"],
                row["section_raw"],
                row["sub_section"],
                row["land_no_raw"],
                format_land_no(old8),
                new_code,
                new_section,
                format_land_no(new_land),
                result,
                row["owner_name"],
                row["owner_id_masked"],
                row["owner_id_full"],
                row["sys_judgment"],
            ])
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--old-new-file", type=Path, required=True)
    parser.add_argument("--city", required=True)
    parser.add_argument("--district", required=True)
    parser.add_argument("--old-section", required=True)
    parser.add_argument("--old-sub-section")
    parser.add_argument("--official-old-section", help="Official table old-section name if it combines section and sub-section.")
    parser.add_argument("--old-section-code")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    official_old_section = args.official_old_section
    if not official_old_section:
        official_old_section = args.old_section + (args.old_sub_section or "")
    mapping = load_mapping(args.old_new_file, args.district, official_old_section, args.old_section_code)
    rows = fetch_master_rows(args.db, args.city, args.district, args.old_section, args.old_sub_section)
    counts = write_audit_csv(args.output, rows, mapping)

    matched = sum(count for name, count in counts.items() if name != "未命中")
    unmatched = counts.get("未命中", 0)
    print(f"official_mapping_rows={len(mapping)}")
    print(f"master_rows={len(rows)}")
    print(f"matched={matched}")
    print(f"unmatched={unmatched}")
    for name, count in counts.most_common():
        print(f"{name}={count}")
    print(f"output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
