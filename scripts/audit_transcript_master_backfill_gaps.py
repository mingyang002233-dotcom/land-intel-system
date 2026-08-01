#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Audit parsed-transcript evidence that is not linked to active master rows.

Read-only report. This answers two different questions separately:

1. Same land key has parsed transcript evidence, but this active owner row has
   no source_file. That evidence can help realprice workorders, but should not
   be blindly copied to every co-owner row.
2. Same land key + owner + registration sequence + registration date matches a
   transcript-backed row. Those rows are possible safe source_file backfill
   candidates, still requiring a separate dry-run/apply script before writing.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from export_realprice_transcript_workorder import (
    LAND_DB,
    OUTPUT_DIR,
    load_city_alias,
    master_key,
    norm_land_no,
    norm_text,
    parse_to_date,
    roc_date,
)


def norm_seq(raw: object) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return str(int(digits)) if digits else ""


def norm_name(raw: object) -> str:
    return norm_text(raw)


def date_key(raw: object) -> str:
    dt = parse_to_date(raw)
    return dt.isoformat() if dt else norm_text(raw)


def num_key(raw: object) -> str:
    if raw in (None, ""):
        return ""
    try:
        return f"{float(str(raw).replace(',', '')):.8f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return norm_text(raw)


def row_land_label(row: dict) -> str:
    return "|".join(
        [
            str(row.get("city") or ""),
            str(row.get("district") or ""),
            str(row.get("section_raw") or row.get("normalized_section") or ""),
            str(row.get("sub_section") or ""),
            str(row.get("land_no_raw") or row.get("normalized_land_no") or ""),
        ]
    )


def transcript_summary(rows: list[dict]) -> dict[str, str]:
    files = sorted({str(r.get("source_file") or "").strip() for r in rows if r.get("source_file")})
    latest = sorted(
        rows,
        key=lambda r: (
            parse_to_date(r.get("transcript_query_time")) or parse_to_date(r.get("reg_date")) or datetime.min.date(),
            int(r.get("id") or 0),
        ),
        reverse=True,
    )[0]
    return {
        "transcript_rows": str(len(rows)),
        "transcript_files": str(len(files)),
        "latest_source_file": latest.get("source_file") or "",
        "latest_transcript_query_time": latest.get("transcript_query_time") or "",
        "latest_transcript_reg_date": roc_date(latest.get("reg_date")),
        "source_file_samples": "；".join(files[:5]) + (f"；另{len(files)-5}份" if len(files) > 5 else ""),
    }


def load_rows(city_alias: dict[str, str]) -> tuple[list[dict], list[dict]]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        active_rows = [
            dict(r)
            for r in con.execute(
                """
                SELECT id, city, district, normalized_section, section_raw, sub_section,
                       normalized_land_no, land_no_raw, owner_name, owner_id_masked,
                       owner_id_full, address, reg_seq, reg_date, reg_reason,
                       share_numer, share_denom, actual_owned_area, source_file,
                       transcript_query_time, warrant_no, sys_source, event_key
                FROM land_master_active
                """
            )
        ]
        transcript_rows = [
            dict(r)
            for r in con.execute(
                """
                SELECT id, city, district, normalized_section, section_raw, sub_section,
                       normalized_land_no, land_no_raw, owner_name, owner_id_masked,
                       owner_id_full, address, reg_seq, reg_date, reg_reason,
                       share_numer, share_denom, actual_owned_area, source_file,
                       transcript_query_time, warrant_no, sys_source, event_key
                FROM land_master
                WHERE source_file IS NOT NULL
                  AND TRIM(source_file) <> ''
                """
            )
        ]
    for row in active_rows + transcript_rows:
        row["_land_key"] = master_key(row, city_alias)
        row["_event_match_key"] = (
            row["_land_key"],
            norm_name(row.get("owner_name")),
            norm_seq(row.get("reg_seq")),
            date_key(row.get("reg_date")),
            norm_text(row.get("reg_reason")),
            num_key(row.get("share_numer")),
            num_key(row.get("share_denom")),
        )
    return active_rows, transcript_rows


def audit(limit: int = 0) -> tuple[list[dict[str, str]], list[dict[str, str]], Counter]:
    city_alias = load_city_alias()
    active_rows, transcript_rows = load_rows(city_alias)

    transcripts_by_land: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    transcripts_by_event: dict[tuple, list[dict]] = defaultdict(list)
    for row in transcript_rows:
        if all(row["_land_key"]):
            transcripts_by_land[row["_land_key"]].append(row)
            transcripts_by_event[row["_event_match_key"]].append(row)

    detail_rows: list[dict[str, str]] = []
    grouped: dict[tuple[str, str, str, str], dict] = {}
    stats: Counter = Counter()

    for row in active_rows:
        stats["active_rows"] += 1
        if str(row.get("source_file") or "").strip():
            stats["active_with_source_file"] += 1
            continue

        stats["active_without_source_file"] += 1
        land_key = row["_land_key"]
        land_transcripts = transcripts_by_land.get(land_key, [])
        if not land_transcripts:
            stats["active_without_source_no_same_land_transcript"] += 1
            continue

        stats["active_without_source_same_land_transcript"] += 1
        exact_transcripts = transcripts_by_event.get(row["_event_match_key"], [])
        if exact_transcripts:
            classification = "same_owner_seq_date_missing_source_candidate"
            stats["exact_backfill_candidate_rows"] += 1
            source_rows = exact_transcripts
        else:
            classification = "same_land_evidence_only_do_not_backfill"
            stats["same_land_evidence_only_rows"] += 1
            source_rows = land_transcripts

        summary = transcript_summary(source_rows)
        detail = {
            "classification": classification,
            "active_id": str(row.get("id") or ""),
            "city": str(row.get("city") or ""),
            "district": str(row.get("district") or ""),
            "section": str(row.get("section_raw") or row.get("normalized_section") or ""),
            "sub_section": str(row.get("sub_section") or ""),
            "land_no": str(row.get("land_no_raw") or row.get("normalized_land_no") or ""),
            "normalized_land_no": norm_land_no(row.get("normalized_land_no") or row.get("land_no_raw")),
            "owner_name": str(row.get("owner_name") or ""),
            "owner_id_masked": str(row.get("owner_id_masked") or ""),
            "owner_id_full": str(row.get("owner_id_full") or ""),
            "reg_seq": str(row.get("reg_seq") or ""),
            "reg_date": roc_date(row.get("reg_date")),
            "reg_reason": str(row.get("reg_reason") or ""),
            "address": str(row.get("address") or ""),
            "same_land_transcript_rows": str(len(land_transcripts)),
            "same_land_transcript_files": str(len({str(r.get("source_file") or "").strip() for r in land_transcripts if r.get("source_file")})),
            "exact_match_transcript_rows": str(len(exact_transcripts)),
            **summary,
            "land_label": row_land_label(row),
        }
        detail_rows.append(detail)

        group = grouped.setdefault(
            land_key,
            {
                "city": detail["city"],
                "district": detail["district"],
                "section": detail["section"],
                "sub_section": detail["sub_section"],
                "land_no": detail["land_no"],
                "normalized_land_no": detail["normalized_land_no"],
                "active_without_source_rows": 0,
                "exact_candidate_rows": 0,
                "same_land_only_rows": 0,
                "sample_active_ids": [],
                "sample_active_owners": [],
                **transcript_summary(land_transcripts),
            },
        )
        group["active_without_source_rows"] += 1
        if classification == "same_owner_seq_date_missing_source_candidate":
            group["exact_candidate_rows"] += 1
        else:
            group["same_land_only_rows"] += 1
        if len(group["sample_active_ids"]) < 8:
            group["sample_active_ids"].append(str(row.get("id") or ""))
        if len(group["sample_active_owners"]) < 8:
            owner = str(row.get("owner_name") or "")
            if owner and owner not in group["sample_active_owners"]:
                group["sample_active_owners"].append(owner)

    summary_rows: list[dict[str, str]] = []
    for key, group in grouped.items():
        exact = int(group["exact_candidate_rows"])
        same_land_only = int(group["same_land_only_rows"])
        group["classification"] = (
            "has_exact_backfill_candidates" if exact else "same_land_evidence_only_do_not_backfill"
        )
        group["sample_active_ids"] = "、".join(group["sample_active_ids"])
        group["sample_active_owners"] = "、".join(group["sample_active_owners"])
        group["land_key"] = "|".join(key)
        group["backfill_policy"] = (
            "可另走 dry-run/apply 只補空白 source_file 類證據欄"
            if exact
            else "不可自動回填到每個共有人；僅作實價排除/同地號證據"
        )
        summary_rows.append({k: str(v) for k, v in group.items()})

    summary_rows.sort(key=lambda r: (-int(r["active_without_source_rows"]), r["city"], r["district"], r["section"], r["land_no"]))
    detail_rows.sort(key=lambda r: (r["classification"], r["city"], r["district"], r["section"], r["land_no"], r["active_id"]))
    if limit:
        detail_rows = detail_rows[:limit]
    return summary_rows, detail_rows, stats


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    headers = list(rows[0].keys())
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="只讀稽核：已解析電傳與 active 主清冊 source_file 漏補/證據層缺口")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR))
    parser.add_argument("--detail-limit", type=int, default=0, help="0=輸出全部明細；測試可限制筆數")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.output_dir)
    summary_rows, detail_rows, stats = audit(limit=args.detail_limit)
    summary_path = out_dir / f"電傳補主清冊漏補稽核_摘要_{ts}.csv"
    detail_path = out_dir / f"電傳補主清冊漏補稽核_明細_{ts}.csv"
    write_csv(summary_path, summary_rows)
    write_csv(detail_path, detail_rows)

    print("=== 電傳補主清冊漏補稽核（只讀）===")
    for key in [
        "active_rows",
        "active_with_source_file",
        "active_without_source_file",
        "active_without_source_same_land_transcript",
        "active_without_source_no_same_land_transcript",
        "exact_backfill_candidate_rows",
        "same_land_evidence_only_rows",
    ]:
        print(f"{key}: {stats[key]:,}")
    print(f"same_land_groups: {len(summary_rows):,}")
    print(f"summary_csv: {summary_path}")
    print(f"detail_csv: {detail_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
