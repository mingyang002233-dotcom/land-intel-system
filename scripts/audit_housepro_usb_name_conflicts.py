#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit name conflicts between land_master / HousePro active v2 / full USB-derived HousePro.

Read-only. This does not change land_master or HousePro databases. It checks
only master-list IDs that already have full ROC IDs, then uses indexed USB
lookups per ID to avoid full scans over the 57GB source.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
ACTIVE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
USB_DB = (
    PROJECT_ROOT
    / "database"
    / "usb_imports"
    / "housepro_derived_intel_windows_full_20260601.db"
)
DEFAULT_OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理")

FULL_ROC_ID = re.compile(r"^[A-Z][12]\d{8}$")
INVALID_NAMES = {"", "NULL", "None", "none", "(空白)", "空白", "無", "未知"}


def clean_name(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "").strip()


def normalize_id(value: str | None) -> str:
    return re.sub(r"[\s\-]", "", value or "").upper()


def connect_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"[ERROR] DB not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def table_or_view_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(conn.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE name = ?
          AND type IN ('table', 'view')
        LIMIT 1
        """,
        (name,),
    ).fetchone())


def csv_join(values: list[str] | set[str]) -> str:
    if isinstance(values, set):
        values = sorted(values)
    return "、".join([value for value in values if value])


def counter_text(counter: Counter[str]) -> str:
    return "、".join(f"{name} x{count}" for name, count in counter.most_common())


def fetch_master_ids(conn: sqlite3.Connection, include_archived: bool, limit: int | None) -> list[dict[str, Any]]:
    source = "land_master" if include_archived or not table_or_view_exists(conn, "land_master_active") else "land_master_active"
    sql = f"""
        SELECT owner_id_full AS id_no,
               GROUP_CONCAT(DISTINCT owner_name) AS owner_names,
               COUNT(*) AS row_count,
               GROUP_CONCAT(DISTINCT city || district) AS areas
        FROM {source}
        WHERE owner_id_full IS NOT NULL
          AND TRIM(owner_id_full) != ''
        GROUP BY owner_id_full
        ORDER BY row_count DESC, owner_id_full
    """
    params: tuple[Any, ...] = ()
    if limit:
        sql += " LIMIT ?"
        params = (limit,)
    rows = []
    for row in conn.execute(sql, params):
        id_no = normalize_id(row["id_no"])
        if not FULL_ROC_ID.match(id_no):
            continue
        rows.append({
            "id_no": id_no,
            "master_names": {
                clean_name(name)
                for name in (row["owner_names"] or "").split(",")
                if clean_name(name) not in INVALID_NAMES
            },
            "master_rows": row["row_count"],
            "master_areas": (row["areas"] or "").replace(",", "、"),
            "master_source": source,
        })
    return rows


def fetch_active_names(conn: sqlite3.Connection, id_no: str) -> set[str]:
    rows = conn.execute(
        """
        SELECT name
        FROM active_people
        WHERE id_no = ?
        """,
        (id_no,),
    ).fetchall()
    return {
        clean_name(row["name"])
        for row in rows
        if clean_name(row["name"]) not in INVALID_NAMES
    }


def fetch_usb_family_names(conn: sqlite3.Connection, id_no: str) -> set[str]:
    names = {
        clean_name(row["name"])
        for row in conn.execute(
            """
            SELECT name
            FROM housepro_family_person
            WHERE id_no = ?
            """,
            (id_no,),
        )
        if clean_name(row["name"]) not in INVALID_NAMES
    }
    names.update(
        clean_name(row["person_name"])
        for row in conn.execute(
            """
            SELECT DISTINCT person_name
            FROM housepro_family_slots
            WHERE person_id_no = ?
            """,
            (id_no,),
        )
        if clean_name(row["person_name"]) not in INVALID_NAMES
    )
    return names


def fetch_usb_contact_name_counts(conn: sqlite3.Connection, id_no: str) -> Counter[str]:
    counter: Counter[str] = Counter()
    for row in conn.execute(
        """
        SELECT TRIM(name) AS name, COUNT(*) AS count
        FROM housepro_contact_methods_ext
        WHERE id_no = ?
          AND TRIM(COALESCE(name, '')) != ''
        GROUP BY TRIM(name)
        """,
        (id_no,),
    ):
        name = clean_name(row["name"])
        if name not in INVALID_NAMES:
            counter[name] += int(row["count"])
    return counter


def classify(
    *,
    master_names: set[str],
    active_names: set[str],
    usb_family_names: set[str],
    usb_contact_counts: Counter[str],
) -> tuple[str, str, str]:
    trusted_names = master_names | active_names
    usb_contact_names = set(usb_contact_counts)
    usb_names = usb_family_names | usb_contact_names
    contact_majority = usb_contact_counts.most_common(1)[0][0] if usb_contact_counts else ""

    if len(master_names) > 1:
        recommended = csv_join(active_names or ({contact_majority} if contact_majority else set()))
        return (
            "MASTER_ID_MULTI_NAME",
            recommended,
            "主清冊 active 同一完整身分證對到多個地主姓名，需優先清查 owner_id_full 污染",
        )
    if master_names and active_names and master_names.isdisjoint(active_names):
        return "MASTER_ACTIVE_CONFLICT", csv_join(trusted_names), "主清冊姓名與 active v2 姓名不同，需人工確認"
    if not usb_names:
        return "USB_NO_NAME", csv_join(trusted_names), "USB 完整副本查無姓名證據"
    if trusted_names and usb_family_names and not usb_family_names <= trusted_names:
        if contact_majority and contact_majority in trusted_names:
            return (
                "USB_FAMILY_NAME_CONFLICT",
                csv_join(trusted_names),
                "USB family/slot 名字與主清冊或 active v2 不同，但 contact 多數支持可信姓名",
            )
        return (
            "USB_NAME_CONFLICT",
            csv_join(trusted_names),
            "USB family/contact 與主清冊或 active v2 姓名不一致",
        )
    if len(usb_names) > 1:
        return "USB_INTERNAL_MULTI_NAME", csv_join(trusted_names or {contact_majority}), "USB 同一 ID 內部有多個姓名"
    return "OK", csv_join(trusted_names or usb_names), "姓名一致或無明顯衝突"


def audit(limit: int | None, include_archived: bool, only_conflicts: bool) -> list[dict[str, Any]]:
    master_conn = connect_ro(MASTER_DB)
    active_conn = connect_ro(ACTIVE_DB)
    usb_conn = connect_ro(USB_DB)
    try:
        master_items = fetch_master_ids(master_conn, include_archived=include_archived, limit=limit)
        results = []
        for item in master_items:
            id_no = item["id_no"]
            active_names = fetch_active_names(active_conn, id_no)
            usb_family_names = fetch_usb_family_names(usb_conn, id_no)
            usb_contact_counts = fetch_usb_contact_name_counts(usb_conn, id_no)
            status, recommended_name, reason = classify(
                master_names=item["master_names"],
                active_names=active_names,
                usb_family_names=usb_family_names,
                usb_contact_counts=usb_contact_counts,
            )
            row = {
                "status": status,
                "recommended_name": recommended_name,
                "reason": reason,
                "id_no": id_no,
                "master_names": csv_join(item["master_names"]),
                "active_names": csv_join(active_names),
                "usb_family_names": csv_join(usb_family_names),
                "usb_contact_name_counts": counter_text(usb_contact_counts),
                "master_rows": item["master_rows"],
                "master_areas": item["master_areas"],
                "master_source": item["master_source"],
            }
            if not only_conflicts or status != "OK":
                results.append(row)
        return results
    finally:
        master_conn.close()
        active_conn.close()
        usb_conn.close()


def fetch_master_detail_rows(
    conn: sqlite3.Connection,
    ids: list[str],
    include_archived: bool,
    status_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not ids:
        return []
    source = "land_master" if include_archived or not table_or_view_exists(conn, "land_master_active") else "land_master_active"
    placeholders = ",".join("?" for _ in ids)
    sql = f"""
        SELECT id, owner_id_full, owner_name, owner_id_masked,
               city, district, section_raw, sub_section, land_no_raw,
               reg_seq, reg_date, reg_reason,
               address, phone, source_file, sys_status, sys_judgment, note
        FROM {source}
        WHERE owner_id_full IN ({placeholders})
        ORDER BY owner_id_full, owner_name, city, district, section_raw,
                 sub_section, land_no_raw, reg_seq, id
    """
    rows = []
    for row in conn.execute(sql, ids):
        id_no = normalize_id(row["owner_id_full"])
        summary = status_by_id.get(id_no, {})
        owner_name = clean_name(row["owner_name"])
        recommended_name = clean_name(summary.get("recommended_name", ""))
        if not recommended_name:
            row_decision = "REVIEW_NO_CANONICAL_NAME"
        elif "、" in recommended_name:
            row_decision = "REVIEW_AMBIGUOUS_CANONICAL_NAME"
        elif owner_name == recommended_name:
            row_decision = "KEEP_ID_CANONICAL_NAME_MATCH"
        else:
            row_decision = "CONFIRMED_WRONG_ID_CLEAR_CANDIDATE"
        rows.append({
            "status": summary.get("status", ""),
            "recommended_name": summary.get("recommended_name", ""),
            "row_decision": row_decision,
            "reason": summary.get("reason", ""),
            "id_no": id_no,
            "row_id": row["id"],
            "owner_name": row["owner_name"] or "",
            "owner_id_masked": row["owner_id_masked"] or "",
            "city": row["city"] or "",
            "district": row["district"] or "",
            "section_raw": row["section_raw"] or "",
            "sub_section": row["sub_section"] or "",
            "land_no_raw": row["land_no_raw"] or "",
            "reg_seq": row["reg_seq"] or "",
            "reg_date": row["reg_date"] or "",
            "reg_reason": row["reg_reason"] or "",
            "address": row["address"] or "",
            "phone": row["phone"] or "",
            "source_file": row["source_file"] or "",
            "sys_status": row["sys_status"] or "",
            "sys_judgment": row["sys_judgment"] or "",
            "note": row["note"] or "",
            "master_names": summary.get("master_names", ""),
            "active_names": summary.get("active_names", ""),
            "usb_family_names": summary.get("usb_family_names", ""),
            "usb_contact_name_counts": summary.get("usb_contact_name_counts", ""),
        })
    return rows


def write_csv(rows: list[dict[str, Any]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "status",
        "recommended_name",
        "row_decision",
        "reason",
        "id_no",
        "master_names",
        "active_names",
        "usb_family_names",
        "usb_contact_name_counts",
        "master_rows",
        "master_areas",
        "master_source",
    ]
    with output.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_detail_csv(rows: list[dict[str, Any]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "status",
        "recommended_name",
        "row_decision",
        "reason",
        "id_no",
        "row_id",
        "owner_name",
        "owner_id_masked",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "reg_seq",
        "reg_date",
        "reg_reason",
        "address",
        "phone",
        "source_file",
        "sys_status",
        "sys_judgment",
        "note",
        "master_names",
        "active_names",
        "usb_family_names",
        "usb_contact_name_counts",
    ]
    with output.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit USB-derived HousePro name conflicts for land_master full IDs.")
    parser.add_argument("--limit", type=int, default=None, help="limit master IDs for quick testing")
    parser.add_argument("--include-archived", action="store_true", help="read raw land_master instead of active view")
    parser.add_argument("--all", action="store_true", help="include OK rows; default outputs only conflicts/non-OK")
    parser.add_argument("--output", type=Path, default=None, help="output CSV path")
    parser.add_argument("--detail-output", type=Path, default=None, help="optional detailed land_master row CSV path")
    parser.add_argument(
        "--detail-status",
        default="MASTER_ID_MULTI_NAME",
        help="comma-separated statuses to include in detail CSV; default MASTER_ID_MULTI_NAME",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output = args.output
    if output is None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = DEFAULT_OUTPUT_DIR / f"USB小白姓名衝突稽核_{stamp}.csv"
    rows = audit(limit=args.limit, include_archived=args.include_archived, only_conflicts=not args.all)
    write_csv(rows, output)
    detail_output = args.detail_output
    detail_rows: list[dict[str, Any]] = []
    if detail_output:
        statuses = {status.strip() for status in args.detail_status.split(",") if status.strip()}
        status_by_id = {
            row["id_no"]: row
            for row in rows
            if row["status"] in statuses
        }
        master_conn = connect_ro(MASTER_DB)
        try:
            detail_rows = fetch_master_detail_rows(
                master_conn,
                sorted(status_by_id),
                include_archived=args.include_archived,
                status_by_id=status_by_id,
            )
        finally:
            master_conn.close()
        write_detail_csv(detail_rows, detail_output)

    counts = Counter(row["status"] for row in rows)
    print("USB HousePro name conflict audit")
    print("=" * 72)
    print(f"output={output}")
    print(f"rows={len(rows)}")
    if detail_output:
        print(f"detail_output={detail_output}")
        print(f"detail_rows={len(detail_rows)}")
    for status, count in counts.most_common():
        print(f"- {status}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
