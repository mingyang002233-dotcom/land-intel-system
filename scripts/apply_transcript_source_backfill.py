#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backfill missing transcript evidence fields for exact active-row matches.

This is intentionally narrow:
- target active row has blank source_file
- another transcript-backed row has same land key + owner + reg_seq + reg_date
  + reg_reason + share
- only evidence-chain fields are filled when blank
- owner/ID/address/registration/share/manual notes are never changed
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from audit_transcript_master_backfill_gaps import date_key, norm_name, norm_seq, num_key
from export_realprice_transcript_workorder import LAND_DB, OUTPUT_DIR, load_city_alias, master_key


FIELDS = ["source_file", "transcript_query_time", "warrant_no"]


def blank(raw: object) -> bool:
    return str(raw or "").strip() == ""


def load_candidates() -> list[dict[str, object]]:
    city_alias = load_city_alias()
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        active_rows = [dict(r) for r in con.execute("""
            SELECT id, city, district, normalized_section, section_raw, sub_section,
                   normalized_land_no, land_no_raw, owner_name, owner_id_masked,
                   owner_id_full, address, reg_seq, reg_date, reg_reason,
                   share_numer, share_denom, actual_owned_area, source_file,
                   transcript_query_time, warrant_no, sys_source, event_key
            FROM land_master_active
            WHERE source_file IS NULL OR TRIM(source_file) = ''
        """)]
        transcript_rows = [dict(r) for r in con.execute("""
            SELECT id, city, district, normalized_section, section_raw, sub_section,
                   normalized_land_no, land_no_raw, owner_name, owner_id_masked,
                   owner_id_full, address, reg_seq, reg_date, reg_reason,
                   share_numer, share_denom, actual_owned_area, source_file,
                   transcript_query_time, warrant_no, sys_source, event_key
            FROM land_master
            WHERE source_file IS NOT NULL
              AND TRIM(source_file) <> ''
        """)]

    transcripts_by_event: dict[tuple, list[dict]] = defaultdict(list)
    for row in transcript_rows:
        key = event_match_key(row, city_alias)
        if all(key[0]):
            transcripts_by_event[key].append(row)

    candidates: list[dict[str, object]] = []
    for target in active_rows:
        source_rows = transcripts_by_event.get(event_match_key(target, city_alias), [])
        if not source_rows:
            continue
        source = choose_source(source_rows)
        updates = {
            field: source.get(field)
            for field in FIELDS
            if blank(target.get(field)) and not blank(source.get(field))
        }
        if blank(target.get("sys_source")):
            updates["sys_source"] = "電傳"
        if not updates:
            continue
        candidates.append({
            "target_id": target["id"],
            "source_id": source["id"],
            "city": target.get("city") or "",
            "district": target.get("district") or "",
            "section": target.get("section_raw") or target.get("normalized_section") or "",
            "sub_section": target.get("sub_section") or "",
            "land_no": target.get("land_no_raw") or target.get("normalized_land_no") or "",
            "owner_name": target.get("owner_name") or "",
            "reg_seq": target.get("reg_seq") or "",
            "reg_date": target.get("reg_date") or "",
            "reg_reason": target.get("reg_reason") or "",
            "share_numer": target.get("share_numer") or "",
            "share_denom": target.get("share_denom") or "",
            "source_file": source.get("source_file") or "",
            "transcript_query_time": source.get("transcript_query_time") or "",
            "warrant_no": source.get("warrant_no") or "",
            "fields_to_update": ",".join(updates.keys()),
            "_updates": updates,
        })
    return candidates


def event_match_key(row: dict, city_alias: dict[str, str]) -> tuple:
    land_key = master_key(row, city_alias)
    return (
        land_key,
        norm_name(row.get("owner_name")),
        norm_seq(row.get("reg_seq")),
        date_key(row.get("reg_date")),
        norm_name(row.get("reg_reason")),
        num_key(row.get("share_numer")),
        num_key(row.get("share_denom")),
    )


def choose_source(rows: list[dict]) -> dict:
    def source_rank(row: dict) -> tuple:
        return (
            str(row.get("transcript_query_time") or ""),
            str(row.get("source_file") or ""),
            int(row.get("id") or 0),
        )

    return sorted(rows, key=source_rank, reverse=True)[0]


def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    headers = [
        "target_id", "source_id", "city", "district", "section", "sub_section", "land_no",
        "owner_name", "reg_seq", "reg_date", "reg_reason", "share_numer", "share_denom",
        "source_file", "transcript_query_time", "warrant_no", "fields_to_update",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def backup_db(batch_id: str) -> Path:
    backup_path = LAND_DB.with_name(f"land_master_backup_{batch_id}.db")
    shutil.copy2(LAND_DB, backup_path)
    return backup_path


def apply_updates(candidates: list[dict[str, object]], batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0
    with sqlite3.connect(LAND_DB) as con:
        for row in candidates:
            updates = dict(row["_updates"])
            updates["sys_updated_at"] = now
            updates["sys_batch_id"] = batch_id
            set_expr = ", ".join(f"{field} = COALESCE(NULLIF(?, ''), {field})" for field in updates)
            params = [updates[field] for field in updates]
            params.append(row["target_id"])
            cur = con.execute(
                f"""
                UPDATE land_master
                SET {set_expr}
                WHERE id = ?
                  AND (source_file IS NULL OR TRIM(source_file) = '')
                """,
                params,
            )
            updated += cur.rowcount
        con.commit()
    return updated


def verify_count() -> int:
    return len(load_candidates())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="補回精準命中的電傳 source_file 證據鏈")
    parser.add_argument("--apply", action="store_true", help="正式寫入；預設只輸出 dry-run CSV")
    parser.add_argument("--output", default="", help="dry-run / apply change log CSV path")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = f"transcript_source_backfill_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    candidates = load_candidates()
    out_path = Path(args.output) if args.output else OUTPUT_DIR / f"電傳source_file精準補證據鏈_{batch_id}.csv"
    write_csv(out_path, candidates)

    field_counter = Counter()
    for row in candidates:
        for field in str(row["fields_to_update"]).split(","):
            if field:
                field_counter[field] += 1

    print("=== 電傳 source_file 精準補證據鏈 ===")
    print(f"DB: {LAND_DB}")
    print(f"mode: {'APPLY' if args.apply else 'DRY-RUN'}")
    print(f"candidate_rows: {len(candidates):,}")
    print("fields_to_update:")
    for field, count in field_counter.most_common():
        print(f"  {field}: {count:,}")
    print(f"change_log: {out_path}")

    if not args.apply:
        print("dry-run only: no SQLite write")
        return 0

    backup_path = backup_db(batch_id)
    updated = apply_updates(candidates, batch_id)
    remaining = verify_count()
    print(f"backup: {backup_path}")
    print(f"updated_rows: {updated:,}")
    print(f"remaining_candidates_after_apply: {remaining:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
