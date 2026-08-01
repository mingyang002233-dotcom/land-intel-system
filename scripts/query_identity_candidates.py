#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Query identity candidate review rows.

This is the new SQL-first replacement surface for old fuzzy-style review:
- reads land_master_identity_candidates
- joins land_master for owner / cadastral context
- never writes data
- masks full ID by default
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")


def compact_text(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def mask_id(value: str | None, show_full: bool = False) -> str:
    text = compact_text(value).upper()
    if not text:
        return ""
    if show_full:
        return text
    if re.match(r"^[A-Z]\d{9}$", text):
        return f"{text[:4]}***{text[-2:]}"
    return text


def connect_ro() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{LAND_MASTER_DB}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
    )


def build_where(args: argparse.Namespace) -> tuple[str, list[object]]:
    clauses = ["c.status = ?"]
    params: list[object] = [args.status]
    if args.review_status != "all":
        clauses.append("c.review_status = ?")
        params.append(args.review_status)
    if args.land_master_id:
        clauses.append("c.land_master_id = ?")
        params.append(args.land_master_id)
    if args.candidate_row_id:
        clauses.append("c.candidate_row_id = ?")
        params.append(args.candidate_row_id)
    if args.query:
        q = compact_text(args.query)
        like = f"%{q}%"
        clauses.append(
            """
            (
                replace(replace(COALESCE(m.owner_name,''), '臺', '台'), ' ', '') LIKE ?
                OR replace(replace(COALESCE(c.candidate_name,''), '臺', '台'), ' ', '') LIKE ?
                OR replace(replace(COALESCE(m.address,''), '臺', '台'), ' ', '') LIKE ?
                OR replace(replace(COALESCE(c.candidate_address,''), '臺', '台'), ' ', '') LIKE ?
                OR replace(replace(COALESCE(m.section_raw,''), '臺', '台'), ' ', '') LIKE ?
                OR replace(replace(COALESCE(m.sub_section,''), '臺', '台'), ' ', '') LIKE ?
                OR replace(replace(COALESCE(m.land_no_raw,''), '臺', '台'), ' ', '') LIKE ?
                OR COALESCE(c.candidate_id_full,'') LIKE ?
                OR COALESCE(m.owner_id_masked,'') LIKE ?
                OR COALESCE(m.owner_id_full,'') LIKE ?
            )
            """
        )
        params.extend([like] * 10)
    return " AND ".join(clauses), params


def fetch_rows(args: argparse.Namespace) -> list[sqlite3.Row]:
    with connect_ro() as conn:
        if not table_exists(conn, "land_master_identity_candidates"):
            raise RuntimeError("缺少 land_master_identity_candidates；請先建立候選待確認層")
        where_sql, params = build_where(args)
        rows = conn.execute(
            f"""
            SELECT
                c.candidate_row_id,
                c.land_master_id,
                c.source,
                c.confidence,
                c.status,
                c.review_status,
                c.candidate_name,
                c.candidate_id_full,
                c.candidate_phone,
                c.candidate_phone_kind,
                c.candidate_address,
                c.match_level,
                c.score,
                c.evidence_note,
                c.batch_id,
                c.created_at,
                c.reviewed_by,
                c.reviewed_at,
                c.review_note,
                f.guard_action AS identity_guard_action,
                f.status AS identity_guard_status,
                f.reason AS identity_guard_reason,
                m.owner_name,
                m.owner_id_masked,
                m.owner_id_full,
                m.city,
                m.district,
                m.section_raw,
                m.sub_section,
                m.land_no_raw,
                m.address AS master_address,
                m.sys_status,
                COALESCE(m.is_sold, 0) AS is_sold
            FROM land_master_identity_candidates c
            JOIN land_master m ON m.id = c.land_master_id
            LEFT JOIN land_master_identity_conflict_flags f
              ON f.id_no = c.candidate_id_full
             AND f.active = 1
            WHERE {where_sql}
            ORDER BY
                CASE c.review_status
                    WHEN 'pending' THEN 0
                    WHEN 'verified' THEN 1
                    WHEN 'rejected' THEN 2
                    ELSE 9
                END,
                c.score DESC,
                c.created_at DESC,
                c.candidate_row_id DESC
            LIMIT ?
            """,
            (*params, args.limit),
        ).fetchall()
        return rows


def export_csv(rows: list[sqlite3.Row], show_full_id: bool, path: Path | None = None) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if path is None:
        path = OUTPUT_DIR / f"身份候選查詢_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    headers = [
        "candidate_row_id",
        "land_master_id",
        "review_status",
        "score",
        "match_level",
        "owner_name",
        "owner_id_masked",
        "owner_id_full",
        "candidate_name",
        "candidate_id_full",
        "candidate_phone",
        "candidate_phone_kind",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "master_address",
        "candidate_address",
        "evidence_note",
        "batch_id",
        "created_at",
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "identity_guard_action",
        "identity_guard_status",
        "identity_guard_reason",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            item = {key: row[key] for key in row.keys() if key in headers}
            item["owner_id_full"] = mask_id(item.get("owner_id_full"), show_full_id)
            item["candidate_id_full"] = mask_id(item.get("candidate_id_full"), show_full_id)
            writer.writerow(item)
    return path


def format_rows(rows: list[sqlite3.Row], show_full_id: bool) -> str:
    lines = [
        "身份候選待確認查詢",
        "=" * 32,
        f"筆數：{len(rows)}",
        "定位：候選只供 review，不代表本人身份，不影響 /地主 顯示。",
        "",
    ]
    if not rows:
        lines.append("查無候選。")
        return "\n".join(lines)
    for idx, row in enumerate(rows, 1):
        land = "".join(
            str(row[key] or "")
            for key in ("city", "district", "section_raw", "sub_section", "land_no_raw")
        )
        raw_id = row["owner_id_masked"] or row["owner_id_full"] or ""
        item_lines = [
            f"{idx}. #{row['candidate_row_id']} LM#{row['land_master_id']} {row['review_status']} score={row['score']} {row['match_level']}",
            f"   主清冊：{row['owner_name'] or ''} {mask_id(raw_id, show_full_id)}｜{land}",
            f"   主地址：{row['master_address'] or ''}",
            f"   候選：{row['candidate_name'] or ''} {mask_id(row['candidate_id_full'], show_full_id)}",
            f"   候選電話：{row['candidate_phone'] or ''}{(' [' + row['candidate_phone_kind'] + ']') if row['candidate_phone_kind'] else ''}",
            f"   候選地址：{row['candidate_address'] or ''}",
            f"   證據：{row['evidence_note'] or ''}",
        ]
        if row["identity_guard_action"]:
            item_lines.append(
                f"   姓名註記：{row['identity_guard_action']}｜{row['identity_guard_status'] or ''}｜{row['identity_guard_reason'] or ''}"
            )
        if row["reviewed_at"] or row["reviewed_by"] or row["review_note"]:
            item_lines.append(
                f"   Review：{row['reviewed_at'] or ''} {row['reviewed_by'] or ''} {row['review_note'] or ''}".rstrip()
            )
        item_lines.append("")
        lines.extend(item_lines)
    return "\n".join(lines).strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Query pending identity candidate rows")
    parser.add_argument("query", nargs="?", default="", help="search owner/candidate/address/section/id")
    parser.add_argument("--review-status", default="pending", help="pending/verified/rejected/needs_official_check/all")
    parser.add_argument("--status", default="active")
    parser.add_argument("--land-master-id", type=int, default=0)
    parser.add_argument("--candidate-row-id", type=int, default=0)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--show-full-id", action="store_true")
    parser.add_argument("--csv", action="store_true", help="also export CSV")
    parser.add_argument("--csv-path", default="")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    rows = fetch_rows(args)
    print(format_rows(rows, args.show_full_id))
    if args.csv:
        path = export_csv(rows, args.show_full_id, Path(args.csv_path) if args.csv_path else None)
        print(f"\nCSV：{path}")


if __name__ == "__main__":
    main()
