#!/usr/bin/env python3
"""Safely fill blank registration sequences from parsed transcript evidence.

Scope:
- active main-force rows only
- blank land_master.reg_seq only
- same cadastral land
- transcript-backed row has reg_seq
- surname matches, plus address or owner ID matches

The script does not update owner, address, dates, source_file, or transcript
fields. Use --apply to write after reviewing the dry-run report.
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
    "市府二期",
    "捷運綠線",
    "台鐵紅線",
    "宜蘭高鐵",
    "青埔建地",
    "A20建地",
    "客運園區",
    "安置街廓",
    "經國特區",
    "體育園區",
    "菓林重劃區",
    "苗栗高鐵",
    "建地",
}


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


def has_seq(row: dict) -> bool:
    return bool(norm(row.get("reg_seq")))


def has_transcript(row: dict) -> bool:
    return bool(norm(row.get("source_file")) or norm(row.get("transcript_query_time")) or norm(row.get("warrant_no")))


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


def match_level(active: dict, transcript: dict) -> str:
    if not surname(active.get("owner_name")) or surname(active.get("owner_name")) != surname(transcript.get("owner_name")):
        return ""
    id_ok = same_id(active, transcript)
    addr_ok = same_addr(active, transcript)
    if id_ok and addr_ok:
        return "姓氏+身分證+地址一致"
    if id_ok:
        return "姓氏+身分證一致"
    if addr_ok:
        return "姓氏+地址一致"
    return ""


def load_rows(con: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    con.row_factory = sqlite3.Row
    columns = """
        id, location_tag, city, district, section_raw, sub_section, land_no_raw,
        normalized_section, normalized_land_no, reg_seq, reg_date, reg_reason,
        owner_name, owner_id_masked, owner_id_full, address,
        source_file, transcript_query_time, warrant_no, is_sold,
        share_numer, share_denom, actual_owned_area, sys_note
    """
    active = [
        dict(row)
        for row in con.execute(
            f"""
            SELECT {columns}
            FROM land_master_active
            WHERE reg_seq IS NULL OR TRIM(reg_seq) = ''
            """
        )
    ]
    all_rows = [dict(row) for row in con.execute(f"SELECT {columns} FROM land_master")]
    return active, all_rows


def build_candidates(active_rows: list[dict], all_rows: list[dict]) -> list[dict]:
    by_key: dict[tuple[str, str, str, str, str], list[dict]] = defaultdict(list)
    by_key_no_sub: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for row in all_rows:
        if has_seq(row) and has_transcript(row):
            by_key[land_key(row)].append(row)
            by_key_no_sub[land_key_no_sub(row)].append(row)
    for bucket in (by_key, by_key_no_sub):
        for rows in bucket.values():
            rows.sort(
                key=lambda row: (
                    seq_num(row.get("reg_seq")),
                    norm(row.get("transcript_query_time")),
                    norm(row.get("reg_date")),
                    int(row.get("id") or 0),
                ),
                reverse=True,
            )

    candidates: list[dict] = []
    for active in active_rows:
        if norm(active.get("location_tag")) not in MAIN_TAGS:
            continue
        transcript_rows = by_key.get(land_key(active), []) or by_key_no_sub.get(land_key_no_sub(active), [])
        scored: list[tuple[int, int, dict, str]] = []
        for transcript in transcript_rows:
            level = match_level(active, transcript)
            if not level:
                continue
            score = {"姓氏+身分證+地址一致": 3, "姓氏+身分證一致": 2, "姓氏+地址一致": 1}[level]
            scored.append((score, seq_num(transcript.get("reg_seq")), transcript, level))
        if not scored:
            continue
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        _score, _seq, transcript, level = scored[0]
        candidates.append(
            {
                "核對等級": level,
                "主清冊ID": active.get("id"),
                "分類": active.get("location_tag"),
                "縣市": active.get("city"),
                "地區": active.get("district"),
                "地段": active.get("section_raw"),
                "小段": active.get("sub_section") or "",
                "地號": active.get("land_no_raw"),
                "主清冊所有權人": active.get("owner_name") or "",
                "主清冊地址": active.get("address") or "",
                "主清冊身分證": active.get("owner_id_full") or active.get("owner_id_masked") or "",
                "補入登記次序": transcript.get("reg_seq") or "",
                "電傳資料列ID": transcript.get("id"),
                "電傳所有權人": transcript.get("owner_name") or "",
                "電傳地址": transcript.get("address") or "",
                "電傳身分證": transcript.get("owner_id_full") or transcript.get("owner_id_masked") or "",
                "電傳登記日期": transcript.get("reg_date") or "",
                "電傳登記原因": transcript.get("reg_reason") or "",
                "電傳來源": transcript.get("source_file") or transcript.get("transcript_query_time") or transcript.get("warrant_no") or "",
            }
        )
    return candidates


def write_report(candidates: list[dict], stamp: str, suffix: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"主力無次序_安全補登記次序_{suffix}_{stamp}.csv"
    fields = list(candidates[0].keys()) if candidates else ["核對等級"]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(candidates)
    return path


def backup_db(stamp: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"land_master_before_fill_blank_seq_from_transcripts_{stamp}.db"
    shutil.copy2(DB_PATH, backup)
    return backup


def apply_updates(con: sqlite3.Connection, candidates: list[dict], stamp: str) -> int:
    updated = 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    note_prefix = f"[{now}] 主力無次序安全補登記次序"
    for row in candidates:
        note = (
            f"{note_prefix}：補入 {row['補入登記次序']}；"
            f"核對={row['核對等級']}；電傳列ID={row['電傳資料列ID']}；來源={row['電傳來源']}"
        )
        cur = con.execute(
            """
            UPDATE land_master
            SET reg_seq = ?,
                sys_note = CASE
                    WHEN sys_note IS NULL OR TRIM(sys_note) = '' THEN ?
                    ELSE sys_note || CHAR(10) || ?
                END,
                sys_updated_at = ?
            WHERE id = ?
              AND (reg_seq IS NULL OR TRIM(reg_seq) = '')
            """,
            (row["補入登記次序"], note, note, now, row["主清冊ID"]),
        )
        updated += cur.rowcount
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely fill main-force blank reg_seq from parsed transcript evidence")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    with sqlite3.connect(DB_PATH) as con:
        active_rows, all_rows = load_rows(con)
        candidates = build_candidates(active_rows, all_rows)
        report = write_report(candidates, stamp, "apply" if args.apply else "dryrun")
        counts = Counter(row["核對等級"] for row in candidates)
        print(f"候選筆數={len(candidates):,}")
        for key, value in counts.items():
            print(f"{key}={value:,}")
        print(f"報表={report}")
        if not args.apply:
            print("dry-run only: no SQLite write")
            return 0

        backup = backup_db(stamp)
        updated = apply_updates(con, candidates, stamp)
        con.commit()
        remaining = con.execute(
            "SELECT COUNT(*) FROM land_master WHERE id IN (%s) AND (reg_seq IS NULL OR TRIM(reg_seq)='')"
            % ",".join("?" for _ in candidates),
            [row["主清冊ID"] for row in candidates],
        ).fetchone()[0] if candidates else 0
        print(f"備份={backup}")
        print(f"已更新={updated:,}")
        print(f"候選仍空白={remaining:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
