#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reconcile address follow-up rows with parsed transcript rows already in land_master."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "database" / "land_master.db"


def norm_text(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def same_person_hint(a: object, b: object) -> bool:
    left = norm_text(a)
    right = norm_text(b)
    if not left or not right:
        return False
    if left == right:
        return True
    if "＊" in left or "*" in left or "先生" in left or "小姐" in left:
        return left[0] == right[0]
    if "＊" in right or "*" in right or "先生" in right or "小姐" in right:
        return left[0] == right[0]
    return False


def same_date_hint(a: object, b: object) -> bool:
    left = re.sub(r"\D", "", norm_text(a))
    right = re.sub(r"\D", "", norm_text(b))
    return bool(left and right and left == right)


def norm_land_no(raw: object) -> str:
    s = str(raw or "").strip()
    s = re.sub(r"之", "-", s)
    s = re.sub(r"[^\d\-]", "", s)
    if not s:
        return ""
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:]}"
    m = re.match(r"^(\d+)-(\d+)$", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):04d}"
    if re.fullmatch(r"\d+", s):
        return f"{int(s):04d}-0000"
    return s


def key4(row: dict) -> tuple[str, str, str, str]:
    return (
        norm_text(row.get("city")),
        norm_text(row.get("district")),
        norm_text(row.get("normalized_section") or row.get("section_raw")),
        norm_land_no(row.get("normalized_land_no") or row.get("land_no_raw")),
    )


def seq(raw: object) -> str:
    s = norm_text(raw)
    digits = re.sub(r"\D", "", s)
    return str(int(digits)) if digits else s


def seq_int(raw: object) -> int | None:
    digits = re.sub(r"\D", "", norm_text(raw))
    if not digits:
        return None
    return int(digits)


def key5(row: dict) -> tuple[str, str, str, str, str]:
    k = key4(row)
    return (*k, seq(row.get("reg_seq")))


def key3(row: dict) -> tuple[str, str, str]:
    return (
        norm_text(row.get("district")),
        norm_text(row.get("normalized_section") or row.get("section_raw")),
        norm_land_no(row.get("normalized_land_no") or row.get("land_no_raw")),
    )


def key4_no_city(row: dict) -> tuple[str, str, str, str]:
    k = key3(row)
    return (*k, seq(row.get("reg_seq")))


def ensure_columns(con: sqlite3.Connection) -> None:
    cols = {r[1] for r in con.execute("PRAGMA table_info(land_master_address_followups)").fetchall()}
    additions = {
        "transcript_match_status": "TEXT",
        "transcript_match_count": "INTEGER DEFAULT 0",
        "transcript_source_file": "TEXT",
        "transcript_owner_name": "TEXT",
        "transcript_address": "TEXT",
        "transcript_reg_seq": "TEXT",
        "transcript_reg_date": "TEXT",
        "transcript_match_note": "TEXT",
        "transcript_checked_at": "TEXT",
    }
    for name, ddl_type in additions.items():
        if name not in cols:
            con.execute(f"ALTER TABLE land_master_address_followups ADD COLUMN {name} {ddl_type}")


def load_followups(con: sqlite3.Connection) -> list[dict]:
    con.row_factory = sqlite3.Row
    return [dict(r) for r in con.execute("""
        SELECT *
        FROM land_master_address_followups
        ORDER BY source_sheet, source_row
    """)]


def load_transcripts(con: sqlite3.Connection) -> list[dict]:
    con.row_factory = sqlite3.Row
    return [dict(r) for r in con.execute("""
        SELECT id, city, district, normalized_section, section_raw,
               sub_section, normalized_land_no, land_no_raw,
               owner_name, address, reg_seq, reg_date, reg_reason,
               source_file, transcript_query_time
        FROM land_master
        WHERE source_file IS NOT NULL
          AND TRIM(source_file) <> ''
    """)]


def best_transcript(followup: dict, matches: list[dict]) -> dict | None:
    if not matches:
        return None
    owner = norm_text(followup.get("owner_name"))
    same_owner = [m for m in matches if owner and norm_text(m.get("owner_name")) == owner]
    pool = same_owner or matches
    return sorted(
        pool,
        key=lambda r: (
            str(r.get("transcript_query_time") or ""),
            str(r.get("reg_date") or ""),
            str(r.get("source_file") or ""),
        ),
        reverse=True,
    )[0]


def newest_transcript(matches: list[dict]) -> dict | None:
    if not matches:
        return None
    return sorted(
        matches,
        key=lambda r: (
            seq_int(r.get("reg_seq")) or -1,
            str(r.get("transcript_query_time") or ""),
            str(r.get("reg_date") or ""),
            str(r.get("source_file") or ""),
        ),
        reverse=True,
    )[0]


def build_updates(followups: list[dict], transcripts: list[dict]) -> list[tuple]:
    by4: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    by5: dict[tuple[str, str, str, str, str], list[dict]] = defaultdict(list)
    by3: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    by4_no_city: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for tr in transcripts:
        k4 = key4(tr)
        k5 = key5(tr)
        k3 = key3(tr)
        k4nc = key4_no_city(tr)
        if all(k5):
            by5[k5].append(tr)
        if all(k4):
            by4[k4].append(tr)
        if all(k4nc):
            by4_no_city[k4nc].append(tr)
        if all(k3):
            by3[k3].append(tr)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updates = []
    for fu in followups:
        k5 = key5(fu)
        k4 = key4(fu)
        k4nc = key4_no_city(fu)
        k3 = key3(fu)
        matches = by5.get(k5, []) if all(k5) else []
        match_mode = "5key_city_district_section_landno_seq"
        if not matches and (not fu.get("city")) and all(k4nc):
            matches = by4_no_city.get(k4nc, [])
            match_mode = "4key_no_city_section_landno_seq"
        if not matches and all(k4):
            matches = by4.get(k4, [])
            match_mode = "fallback_4key_no_seq"
        if not matches and (not fu.get("city")) and all(k3):
            matches = by3.get(k3, [])
            match_mode = "fallback_3key_no_city_no_seq"
        best = best_transcript(fu, matches)
        if best:
            same_addr = norm_text(fu.get("address")) == norm_text(best.get("address"))
            if match_mode.startswith("fallback_"):
                fu_seq = seq_int(fu.get("reg_seq"))
                best_seq = seq_int(best.get("reg_seq"))
                latest = newest_transcript(matches) or best
                latest_seq = seq_int(latest.get("reg_seq"))
                if fu_seq is not None and latest_seq is not None and latest_seq > fu_seq:
                    best = latest
                    status = "newer_transcript_seq"
                    same_addr = norm_text(fu.get("address")) == norm_text(best.get("address"))
                elif fu_seq is None:
                    same_owner = same_person_hint(fu.get("owner_name"), best.get("owner_name"))
                    same_reg_date = same_date_hint(fu.get("reg_date"), best.get("reg_date"))
                    if same_addr and same_owner and same_reg_date:
                        status = "matched_missing_followup_seq"
                    elif latest_seq is not None:
                        best = latest
                        same_addr = norm_text(fu.get("address")) == norm_text(best.get("address"))
                        status = "newer_transcript_seq_missing_followup_seq"
                    else:
                        status = "missing_followup_seq_manual_review"
                else:
                    status = "same_land_seq_not_found_manual_review"
            else:
                status = "matched_same_address" if same_addr else "matched_address_diff"
            note = {
                "match_mode": match_mode,
                "same_address": same_addr,
                "followup_reg_seq": fu.get("reg_seq") or "",
                "transcript_reg_seq": best.get("reg_seq") or "",
                "sample_sources": list(dict.fromkeys(str(m.get("source_file") or "") for m in matches[:8])),
            }
            updates.append((
                status,
                len(matches),
                best.get("source_file") or "",
                best.get("owner_name") or "",
                best.get("address") or "",
                best.get("reg_seq") or "",
                best.get("reg_date") or "",
                json.dumps(note, ensure_ascii=False, sort_keys=True),
                now,
                fu["id"],
            ))
        else:
            updates.append((
                "no_transcript_match",
                0,
                "",
                "",
                "",
                "",
                "",
                json.dumps({"match_mode": "none"}, ensure_ascii=False),
                now,
                fu["id"],
            ))
    return updates


def backup_db(batch_id: str) -> Path:
    backup = DB_PATH.with_name(f"land_master_backup_address_followup_transcript_reconcile_{batch_id}.db")
    shutil.copy2(DB_PATH, backup)
    return backup


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    with sqlite3.connect(DB_PATH) as con:
        ensure_columns(con)
        followups = load_followups(con)
        transcripts = load_transcripts(con)
        updates = build_updates(followups, transcripts)
    counts: dict[str, int] = defaultdict(int)
    for update in updates:
        counts[update[0]] += 1
    print(f"followup_rows={len(followups):,}")
    print(f"parsed_transcript_rows={len(transcripts):,}")
    for status, count in sorted(counts.items()):
        print(f"{status}={count:,}")
    print(f"apply={1 if args.apply else 0}")
    if not args.apply:
        return 0
    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    print(f"backup={backup_db(batch_id)}")
    with sqlite3.connect(DB_PATH) as con:
        ensure_columns(con)
        con.executemany(
            """
            UPDATE land_master_address_followups
            SET transcript_match_status=?,
                transcript_match_count=?,
                transcript_source_file=?,
                transcript_owner_name=?,
                transcript_address=?,
                transcript_reg_seq=?,
                transcript_reg_date=?,
                transcript_match_note=?,
                transcript_checked_at=?
            WHERE id=?
            """,
            updates,
        )
        con.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
