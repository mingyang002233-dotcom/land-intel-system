#!/usr/bin/env python3
"""Backfill blank land_master fields from existing parsed transcript rows.

This is a conservative backend cleanup:
- Uses existing parsed transcript evidence already in land_master.
- Matches same cadastral land + same surname + address or owner-ID evidence.
- Fills blank fields only; never overwrites existing values.
- Does not change owner name, location_tag, notes, sold status, phone, or manual data.
- Full ID is filled only when the source value looks like a complete ROC ID.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "database" / "land_master.db"
BACKUP_DIR = PROJECT_ROOT / "data" / "database" / "backups"
OUT_DIR = PROJECT_ROOT / "output"

ROC_ID_RE = re.compile(r"^[A-Z][12]\d{8}$")

FILL_FIELDS = [
    "reg_seq",
    "reg_date",
    "reg_reason",
    "owner_id_masked",
    "owner_id_full",
    "address",
    "source_file",
    "transcript_query_time",
    "warrant_no",
    "ownership_range",
    "land_use_zone",
    "land_use_category",
    "announced_land_price",
    "announced_land_price_ym",
    "announced_value",
    "announced_value_ym",
    "owner_other_notes",
    "land_other_notes",
]


def norm(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def norm_addr(raw: object) -> str:
    return norm(raw).replace("臺", "台")


def surname(raw: object) -> str:
    text = norm(raw)
    return text[0] if text else ""


def seq_num(raw: object) -> int:
    digits = re.sub(r"\D", "", str(raw or ""))
    return int(digits) if digits else 0


def has_value(raw: object) -> bool:
    return norm(raw) != ""


def safe_source_value(field: str, value: object) -> bool:
    if not has_value(value):
        return False
    if field == "owner_id_full":
        return bool(ROC_ID_RE.match(norm(value)))
    if field == "owner_id_masked":
        return not bool(ROC_ID_RE.match(norm(value)))
    return True


def land_key(row: dict) -> tuple[str, str, str, str, str]:
    return (
        norm(row.get("city")),
        norm(row.get("district")),
        norm(row.get("normalized_section")) or norm(row.get("section_raw")),
        norm(row.get("sub_section")),
        norm(row.get("normalized_land_no")) or norm(row.get("land_no_raw")),
    )


def land_key_no_sub(row: dict) -> tuple[str, str, str, str]:
    return (
        norm(row.get("city")),
        norm(row.get("district")),
        norm(row.get("normalized_section")) or norm(row.get("section_raw")),
        norm(row.get("normalized_land_no")) or norm(row.get("land_no_raw")),
    )


def has_transcript(row: dict) -> bool:
    return has_value(row.get("source_file")) or has_value(row.get("transcript_query_time")) or has_value(row.get("warrant_no"))


def same_id(a: dict, b: dict) -> bool:
    pairs = [
        ("owner_id_full", "owner_id_full"),
        ("owner_id_masked", "owner_id_masked"),
        ("owner_id_full", "owner_id_masked"),
        ("owner_id_masked", "owner_id_full"),
    ]
    return any(norm(a.get(x)) and norm(b.get(y)) and norm(a.get(x)) == norm(b.get(y)) for x, y in pairs)


def same_addr(a: dict, b: dict) -> bool:
    return bool(norm_addr(a.get("address")) and norm_addr(a.get("address")) == norm_addr(b.get("address")))


def match_level(target: dict, source: dict) -> str:
    if not surname(target.get("owner_name")) or surname(target.get("owner_name")) != surname(source.get("owner_name")):
        return ""
    id_ok = same_id(target, source)
    addr_ok = same_addr(target, source)
    if id_ok and addr_ok:
        return "姓氏+身分證+地址一致"
    if id_ok:
        return "姓氏+身分證一致"
    if addr_ok:
        return "姓氏+地址一致"
    return ""


def load_rows(con: sqlite3.Connection) -> list[dict]:
    con.row_factory = sqlite3.Row
    columns = """
        id, location_tag, city, district, section_raw, sub_section, land_no_raw,
        normalized_section, normalized_land_no, owner_name, owner_id_masked,
        owner_id_full, address, reg_seq, reg_date, reg_reason, source_file,
        transcript_query_time, warrant_no, ownership_range, land_use_zone,
        land_use_category, announced_land_price, announced_land_price_ym,
        announced_value, announced_value_ym, owner_other_notes, land_other_notes,
        sys_note
    """
    return [dict(row) for row in con.execute(f"SELECT {columns} FROM land_master")]


def build_candidates(rows: list[dict]) -> list[dict]:
    sources_by_key: dict[tuple[str, str, str, str, str], list[dict]] = defaultdict(list)
    sources_by_key_no_sub: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        if has_transcript(row):
            sources_by_key[land_key(row)].append(row)
            sources_by_key_no_sub[land_key_no_sub(row)].append(row)
    for bucket in (sources_by_key, sources_by_key_no_sub):
        for source_rows in bucket.values():
            source_rows.sort(
                key=lambda row: (
                    seq_num(row.get("reg_seq")),
                    norm(row.get("transcript_query_time")),
                    norm(row.get("reg_date")),
                    int(row.get("id") or 0),
                ),
                reverse=True,
            )

    candidates: list[dict] = []
    for target in rows:
        missing = [field for field in FILL_FIELDS if not has_value(target.get(field))]
        if not missing:
            continue
        source_rows = sources_by_key.get(land_key(target), []) or sources_by_key_no_sub.get(land_key_no_sub(target), [])
        scored: list[tuple[int, int, dict, str, list[str]]] = []
        for source in source_rows:
            if source.get("id") == target.get("id"):
                continue
            level = match_level(target, source)
            if not level:
                continue
            fill_fields = [
                field for field in missing
                if safe_source_value(field, source.get(field))
            ]
            if not fill_fields:
                continue
            score = {"姓氏+身分證+地址一致": 3, "姓氏+身分證一致": 2, "姓氏+地址一致": 1}[level]
            scored.append((score, len(fill_fields), source, level, fill_fields))
        if not scored:
            continue
        scored.sort(key=lambda item: (item[0], item[1], seq_num(item[2].get("reg_seq"))), reverse=True)
        _score, _fill_count, source, level, fill_fields = scored[0]
        candidates.append(
            {
                "核對等級": level,
                "主清冊ID": target.get("id"),
                "分類": target.get("location_tag") or "",
                "縣市": target.get("city") or "",
                "地區": target.get("district") or "",
                "地段": target.get("section_raw") or "",
                "小段": target.get("sub_section") or "",
                "地號": target.get("land_no_raw") or "",
                "所有權人": target.get("owner_name") or "",
                "來源電傳列ID": source.get("id"),
                "來源電傳檔案": source.get("source_file") or source.get("transcript_query_time") or source.get("warrant_no") or "",
                "補強欄位": "、".join(fill_fields),
                **{f"補_{field}": source.get(field) for field in fill_fields},
            }
        )
    return candidates


def write_report(candidates: list[dict], stamp: str, suffix: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"後台資料不足_已解析電傳安全補強_{suffix}_{stamp}.csv"
    fields: list[str] = []
    for row in candidates:
        for key in row:
            if key not in fields:
                fields.append(key)
    if not fields:
        fields = ["核對等級"]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(candidates)
    return path


def backup_db(stamp: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"land_master_before_backend_transcript_blank_backfill_{stamp}.db"
    shutil.copy2(DB_PATH, backup)
    return backup


def apply_updates(con: sqlite3.Connection, candidates: list[dict]) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0
    for candidate in candidates:
        fill_fields = [field for field in FILL_FIELDS if f"補_{field}" in candidate]
        if not fill_fields:
            continue
        assignments = []
        params = []
        for field in fill_fields:
            assignments.append(f"{field} = CASE WHEN {field} IS NULL OR TRIM(CAST({field} AS TEXT)) = '' THEN ? ELSE {field} END")
            params.append(candidate[f"補_{field}"])
        note = (
            f"[{now}] 已解析電傳安全補強空白欄位：{candidate['補強欄位']}；"
            f"核對={candidate['核對等級']}；來源列ID={candidate['來源電傳列ID']}；來源={candidate['來源電傳檔案']}"
        )
        assignments.extend([
            "sys_note = CASE WHEN sys_note IS NULL OR TRIM(sys_note) = '' THEN ? ELSE sys_note || CHAR(10) || ? END",
            "sys_updated_at = ?",
        ])
        params.extend([note, note, now, candidate["主清冊ID"]])
        sql = f"UPDATE land_master SET {', '.join(assignments)} WHERE id = ?"
        cur = con.execute(sql, params)
        updated += cur.rowcount
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill blank backend land_master fields from parsed transcript evidence")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    with sqlite3.connect(DB_PATH) as con:
        rows = load_rows(con)
        candidates = build_candidates(rows)
        report = write_report(candidates, stamp, "apply" if args.apply else "dryrun")
        by_level = Counter(row["核對等級"] for row in candidates)
        by_field = Counter()
        for row in candidates:
            by_field.update(str(row.get("補強欄位") or "").split("、"))
        by_field.pop("", None)
        print(f"候選列數={len(candidates):,}")
        for key, value in by_level.items():
            print(f"{key}={value:,}")
        print("補強欄位統計")
        for key, value in by_field.most_common():
            print(f"{key}={value:,}")
        print(f"報表={report}")
        if not args.apply:
            print("dry-run only: no SQLite write")
            return 0
        backup = backup_db(stamp)
        updated = apply_updates(con, candidates)
        con.commit()
        print(f"備份={backup}")
        print(f"已更新列數={updated:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
