#!/usr/bin/env python3
"""Mark old active blank-sequence main-force rows as sold using transcript evidence.

Rule confirmed by 老蕭:
- If a main-force active row has no registration sequence, but the same land
  already has parsed transcript rows with current registration sequences, and
  the transcript owner count indicates the no-sequence rows are old data, mark
  those no-sequence rows as sold so they no longer enter analysis.

Applied buckets:
- 電傳人數少於無次序人數_疑似舊多人資料
- 持分人數符合_姓名不同_疑似舊資料

This script sets is_sold=1 and sys_status='archived_sold' so the rows leave
land_master_active and no longer enter analysis. It also appends
sys_note/sys_updated_at. It does not delete rows or overwrite
owner/contact/manual fields.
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

MAIN_TAGS = {
    "市府二期", "捷運綠線", "台鐵紅線", "宜蘭高鐵",
    "青埔建地", "A20建地", "客運園區", "安置街廓", "經國特區",
    "體育園區", "菓林重劃區", "苗栗高鐵", "建地",
}

SOLD_BUCKETS = {
    "電傳人數少於無次序_疑似舊多人資料",
    "持分人數符合_姓名不同_疑似舊資料",
}


def norm(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def seq_num(raw: object) -> int:
    digits = re.sub(r"\D", "", str(raw or ""))
    return int(digits) if digits else 0


def land_key(row: dict) -> tuple[str, str, str, str, str]:
    return (
        norm(row.get("city")),
        norm(row.get("district")),
        norm(row.get("normalized_section")) or norm(row.get("section_raw")),
        norm(row.get("sub_section")),
        norm(row.get("normalized_land_no")) or norm(row.get("land_no_raw")),
    )


def has_seq(row: dict) -> bool:
    return bool(norm(row.get("reg_seq")))


def has_transcript(row: dict) -> bool:
    return bool(norm(row.get("source_file")) or norm(row.get("transcript_query_time")) or norm(row.get("warrant_no")))


def names(rows: list[dict]) -> set[str]:
    return {norm(row.get("owner_name")) for row in rows if norm(row.get("owner_name"))}


def load_rows(con: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    con.row_factory = sqlite3.Row
    cols = """
        id, location_tag, city, district, section_raw, sub_section, land_no_raw,
        normalized_section, normalized_land_no, owner_name, reg_seq, reg_date,
        reg_reason, source_file, transcript_query_time, warrant_no, is_sold
    """
    active_blank = [
        dict(row) for row in con.execute(
            f"""
            SELECT {cols}
            FROM land_master_active
            WHERE (reg_seq IS NULL OR TRIM(reg_seq) = '')
              AND TRIM(location_tag) IN ({','.join('?' for _ in MAIN_TAGS)})
            """,
            sorted(MAIN_TAGS),
        )
    ]
    all_rows = [dict(row) for row in con.execute(f"SELECT {cols} FROM land_master")]
    return active_blank, all_rows


def classify(blank_rows: list[dict], transcript_rows: list[dict]) -> str:
    blank_count = len(blank_rows)
    trans_count = len(transcript_rows)
    same_name_count = len(names(blank_rows) & names(transcript_rows))
    if trans_count == blank_count:
        if same_name_count == 0:
            return "持分人數符合_姓名不同_疑似舊資料"
        if same_name_count < min(blank_count, trans_count):
            return "持分人數符合_部分姓名相同"
        return "持分人數符合_姓名相同可能缺次序"
    if trans_count < blank_count:
        return "電傳人數少於無次序_疑似舊多人資料"
    return "電傳人數多於無次序_需看是否只追部分人"


def build_candidates(active_blank: list[dict], all_rows: list[dict]) -> list[dict]:
    blank_groups: dict[tuple[str, str, str, str, str], list[dict]] = defaultdict(list)
    for row in active_blank:
        blank_groups[land_key(row)].append(row)

    transcript_groups: dict[tuple[str, str, str, str, str], dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for row in all_rows:
        if has_seq(row) and has_transcript(row):
            source = norm(row.get("source_file")) or f"query:{norm(row.get('transcript_query_time'))}|w:{norm(row.get('warrant_no'))}"
            transcript_groups[land_key(row)][source].append(row)

    candidates: list[dict] = []
    for key, blanks in blank_groups.items():
        source_groups = transcript_groups.get(key)
        if not source_groups:
            continue
        groups = list(source_groups.items())
        groups.sort(
            key=lambda item: (
                max(seq_num(row.get("reg_seq")) for row in item[1]),
                max(norm(row.get("transcript_query_time")) for row in item[1]),
                item[0],
            ),
            reverse=True,
        )
        source, transcript_rows = groups[0]
        bucket = classify(blanks, transcript_rows)
        if bucket not in SOLD_BUCKETS:
            continue
        max_seq = max(seq_num(row.get("reg_seq")) for row in transcript_rows)
        for row in blanks:
            candidates.append({
                "判斷": bucket,
                "主清冊ID": row.get("id"),
                "分類": row.get("location_tag") or "",
                "縣市": row.get("city") or "",
                "地區": row.get("district") or "",
                "地段": row.get("section_raw") or "",
                "小段": row.get("sub_section") or "",
                "地號": row.get("land_no_raw") or "",
                "所有權人": row.get("owner_name") or "",
                "無次序人數": len(blanks),
                "最新電傳人數": len(transcript_rows),
                "最新電傳最大次序": max_seq,
                "電傳來源": source,
            })
    return candidates


def write_report(candidates: list[dict], stamp: str, suffix: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"主力無次序_同地號最新電傳判定舊資料已售出_{suffix}_{stamp}.csv"
    fields = list(candidates[0].keys()) if candidates else ["判斷"]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(candidates)
    return path


def backup_db(stamp: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"land_master_before_mark_old_blank_seq_sold_{stamp}.db"
    shutil.copy2(DB_PATH, backup)
    return backup


def apply_updates(con: sqlite3.Connection, candidates: list[dict]) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0
    for row in candidates:
        note = (
            f"[{now}] 標記已售出：主力無次序舊資料；{row['判斷']}；"
            f"同地號最新電傳人數={row['最新電傳人數']}，最大次序={row['最新電傳最大次序']}；來源={row['電傳來源']}"
        )
        cur = con.execute(
            """
            UPDATE land_master
            SET is_sold = 1,
                sys_status = 'archived_sold',
                sys_note = CASE
                    WHEN sys_note IS NULL OR TRIM(sys_note) = '' THEN ?
                    ELSE sys_note || CHAR(10) || ?
                END,
                sys_updated_at = ?
            WHERE id = ?
              AND (reg_seq IS NULL OR TRIM(reg_seq) = '')
              AND (COALESCE(is_sold, 0) != 1 OR COALESCE(sys_status, '') NOT LIKE 'archived_%')
            """,
            (note, note, now, row["主清冊ID"]),
        )
        updated += cur.rowcount
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Mark old main-force blank-sequence rows sold by latest transcript evidence")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    with sqlite3.connect(DB_PATH) as con:
        active_blank, all_rows = load_rows(con)
        candidates = build_candidates(active_blank, all_rows)
        report = write_report(candidates, stamp, "apply" if args.apply else "dryrun")
        counts = Counter(row["判斷"] for row in candidates)
        print(f"候選已售出列數={len(candidates):,}")
        for key, value in counts.items():
            print(f"{key}={value:,}")
        print(f"報表={report}")
        if not args.apply:
            print("dry-run only: no SQLite write")
            return 0
        backup = backup_db(stamp)
        updated = apply_updates(con, candidates)
        con.commit()
        print(f"備份={backup}")
        print(f"已標記已售出={updated:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
