#!/usr/bin/env python3
"""Mark clear old blank-sequence rows sold when same land has active sequence rows.

Confirmed simplified rule:
- same main-force land has active rows with registration sequence
- blank-sequence active rows have no owner-name overlap with sequence rows
- max active sequence is not 0001

Those blank-sequence rows are treated as old data and archived as sold.
Rows where max sequence is 0001 are left untouched because 0001 means no later
sale/transfer in 老蕭's workflow.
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


def names(rows: list[dict]) -> set[str]:
    return {norm(row.get("owner_name")) for row in rows if norm(row.get("owner_name"))}


def load_active_rows(con: sqlite3.Connection) -> list[dict]:
    con.row_factory = sqlite3.Row
    cols = """
        id, location_tag, city, district, section_raw, sub_section, land_no_raw,
        normalized_section, normalized_land_no, owner_name, reg_seq, reg_date,
        reg_reason, source_file, transcript_query_time, warrant_no
    """
    return [
        dict(row)
        for row in con.execute(
            f"""
            SELECT {cols}
            FROM land_master_active
            WHERE TRIM(location_tag) IN ({",".join("?" for _ in MAIN_TAGS)})
            """,
            sorted(MAIN_TAGS),
        )
    ]


def build_candidates(rows: list[dict]) -> list[dict]:
    grouped: dict[tuple[str, str, str, str, str], dict[str, list[dict]]] = defaultdict(lambda: {"blank": [], "seq": []})
    for row in rows:
        if norm(row.get("reg_seq")):
            grouped[land_key(row)]["seq"].append(row)
        else:
            grouped[land_key(row)]["blank"].append(row)

    candidates: list[dict] = []
    for _key, group in grouped.items():
        blanks = group["blank"]
        seqs = group["seq"]
        if not blanks or not seqs:
            continue
        max_seq = max(seq_num(row.get("reg_seq")) for row in seqs)
        if max_seq <= 1:
            continue
        if names(blanks) & names(seqs):
            continue
        seq_summary = "、".join(f"{row.get('reg_seq')}:{row.get('owner_name') or ''}" for row in seqs[:12])
        for row in blanks:
            candidates.append({
                "判斷": "同地號已有有次序現況，無次序姓名不同，明顯舊資料",
                "主清冊ID": row.get("id"),
                "分類": row.get("location_tag") or "",
                "縣市": row.get("city") or "",
                "地區": row.get("district") or "",
                "地段": row.get("section_raw") or "",
                "小段": row.get("sub_section") or "",
                "地號": row.get("land_no_raw") or "",
                "無次序所有權人": row.get("owner_name") or "",
                "同地號有次序人數": len(seqs),
                "最大登記次序": max_seq,
                "有次序摘要": seq_summary,
            })
    return candidates


def write_report(candidates: list[dict], stamp: str, suffix: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"主力無次序_同地號有次序姓名不同標已售出_{suffix}_{stamp}.csv"
    fields = list(candidates[0].keys()) if candidates else ["判斷"]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(candidates)
    return path


def backup_db(stamp: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"land_master_before_mark_blank_seq_active_seq_old_sold_{stamp}.db"
    shutil.copy2(DB_PATH, backup)
    return backup


def apply_updates(con: sqlite3.Connection, candidates: list[dict]) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0
    for row in candidates:
        note = (
            f"[{now}] 標記已售出：同地號已有有次序現況，無次序姓名不同，明顯舊資料；"
            f"最大登記次序={row['最大登記次序']}；有次序摘要={row['有次序摘要']}"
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
    parser = argparse.ArgumentParser(description="Mark clear old blank-sequence rows sold by same-land active sequence evidence")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    with sqlite3.connect(DB_PATH) as con:
        rows = load_active_rows(con)
        candidates = build_candidates(rows)
        report = write_report(candidates, stamp, "apply" if args.apply else "dryrun")
        counts = Counter(row["分類"] for row in candidates)
        print(f"候選已售出列數={len(candidates):,}")
        for key, value in counts.most_common(20):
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
