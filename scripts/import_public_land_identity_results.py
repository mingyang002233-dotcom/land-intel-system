#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Import official land identity verification results from a workorder CSV/XLSX.

Primary manual source: land value increment tax trial calculation identity check.
If the official page shows land data after entering full ID + land conditions,
mark the row as 確認本人.

Writes only to public_land_identity_verifications. It does not update land_master
owner fields, phone, address, or any CRM source table.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
VALID_OFFICIAL_STATUSES = {"未查", "確認本人", "官方排除", "多人不確定", "查無資料", "暫不處理"}


def backup_db() -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = MASTER_DB.with_name(f"land_master_backup_import_public_land_identity_results_{stamp}.db")
    shutil.copy2(MASTER_DB, target)
    return target


def read_csv(path: Path) -> list[dict[str, object]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def read_xlsx(path: Path) -> list[dict[str, object]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(value or "").strip() for value in rows[0]]
    out = []
    for values in rows[1:]:
        row = {headers[i]: values[i] if i < len(values) else "" for i in range(len(headers))}
        out.append(row)
    return out


def read_rows(path: Path) -> list[dict[str, object]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return read_csv(path)
    if suffix in {".xlsx", ".xlsm"}:
        return read_xlsx(path)
    raise SystemExit(f"[ERROR] unsupported file type: {path}")


def clean(value: object) -> str:
    return str(value or "").strip()


def as_int(value: object) -> int | None:
    text = clean(value)
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def normalize_rows(rows: list[dict[str, object]], source_workorder: Path) -> list[dict[str, object]]:
    normalized = []
    for row in rows:
        status = clean(row.get("土增稅試算驗證")) or clean(row.get("官方身分證驗證")) or "未查"
        if status not in VALID_OFFICIAL_STATUSES:
            status = "未查"
        land_master_id = as_int(row.get("主清冊ID"))
        candidate_id = clean(row.get("候選身分證")).upper()
        if not land_master_id or not candidate_id:
            continue
        normalized.append({
            "land_master_id": land_master_id,
            "owner_name": clean(row.get("地主名稱")),
            "owner_id_masked": clean(row.get("遮罩統編")),
            "candidate_name": clean(row.get("候選姓名")),
            "candidate_id_no": candidate_id,
            "candidate_score": as_int(row.get("候選分數")),
            "candidate_reason": clean(row.get("判斷原因")),
            "city": clean(row.get("土地縣市")),
            "district": clean(row.get("土地區域")),
            "section_raw": clean(row.get("地段")),
            "sub_section": "",
            "land_no_raw": clean(row.get("地號")),
            "master_address": clean(row.get("主清冊地址")),
            "candidate_address": clean(row.get("相似地址")) or clean(row.get("候選地址")),
            "official_query_text": clean(row.get("土增稅試算查詢內容")) or clean(row.get("官方查詢內容")),
            "official_status": status,
            "verified_at": datetime.now().isoformat(timespec="seconds") if status != "未查" else "",
            "verified_by": clean(row.get("驗證人")) or "manual",
            "evidence_note": clean(row.get("官方證據摘要")) or clean(row.get("人工備註")),
            "next_action": clean(row.get("下一步處理")),
            "manual_note": clean(row.get("人工備註")),
            "source_workorder": str(source_workorder),
        })
    return normalized


def ensure_table(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_land_identity_verifications'"
    ).fetchone()
    if not row:
        raise SystemExit(
            "[ERROR] table public_land_identity_verifications missing. "
            "Run scripts/migration_public_land_identity_verifications.py --apply first."
        )


def import_rows(conn: sqlite3.Connection, rows: list[dict[str, object]]) -> int:
    before = conn.total_changes
    conn.executemany(
        """
        INSERT INTO public_land_identity_verifications (
            land_master_id, owner_name, owner_id_masked, candidate_name,
            candidate_id_no, candidate_score, candidate_reason, city, district,
            section_raw, sub_section, land_no_raw, master_address, candidate_address,
            official_query_text, official_status, verified_at, verified_by,
            evidence_note, next_action, manual_note, source_workorder, updated_at
        ) VALUES (
            :land_master_id, :owner_name, :owner_id_masked, :candidate_name,
            :candidate_id_no, :candidate_score, :candidate_reason, :city, :district,
            :section_raw, :sub_section, :land_no_raw, :master_address, :candidate_address,
            :official_query_text, :official_status, :verified_at, :verified_by,
            :evidence_note, :next_action, :manual_note, :source_workorder, datetime('now')
        )
        ON CONFLICT(land_master_id, candidate_id_no, verification_source) DO UPDATE SET
            owner_name=excluded.owner_name,
            owner_id_masked=excluded.owner_id_masked,
            candidate_name=excluded.candidate_name,
            candidate_score=excluded.candidate_score,
            candidate_reason=excluded.candidate_reason,
            city=excluded.city,
            district=excluded.district,
            section_raw=excluded.section_raw,
            sub_section=excluded.sub_section,
            land_no_raw=excluded.land_no_raw,
            master_address=excluded.master_address,
            candidate_address=excluded.candidate_address,
            official_query_text=excluded.official_query_text,
            official_status=excluded.official_status,
            verified_at=excluded.verified_at,
            verified_by=excluded.verified_by,
            evidence_note=excluded.evidence_note,
            next_action=excluded.next_action,
            manual_note=excluded.manual_note,
            source_workorder=excluded.source_workorder,
            updated_at=datetime('now')
        """,
        rows,
    )
    conn.commit()
    return conn.total_changes - before


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import official land identity verification results")
    parser.add_argument("workorder", type=Path, help="CSV/XLSX workorder generated from masked identity candidates")
    parser.add_argument("--apply", action="store_true", help="write results to land_master.db staging table")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    raw_rows = read_rows(args.workorder)
    rows = normalize_rows(raw_rows, args.workorder.resolve())
    status_counts: dict[str, int] = {}
    for row in rows:
        status_counts[row["official_status"]] = status_counts.get(row["official_status"], 0) + 1
    print("Official land identity result import")
    print(f"workorder: {args.workorder}")
    print(f"parsed_rows: {len(raw_rows)}")
    print(f"valid_rows: {len(rows)}")
    print(f"status_counts: {status_counts}")
    if not args.apply:
        print("dry_run: true")
        print("land_master owner fields written: false")
        return

    backup = backup_db()
    with sqlite3.connect(str(MASTER_DB)) as conn:
        ensure_table(conn)
        changed = import_rows(conn, rows)
    print(f"backup: {backup}")
    print(f"upsert_changes: {changed}")
    print("land_master owner fields written: false")


if __name__ == "__main__":
    main()
