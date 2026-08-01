#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only query tool for the full Windows-derived HousePro USB snapshot.

This reads database/usb_imports/housepro_derived_intel_windows_full_20260601.db.
It is an investigation tool only: no land_master writes, no Telegram routing,
and no schema-flattening of the 57GB source snapshot.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = (
    PROJECT_ROOT
    / "database"
    / "usb_imports"
    / "housepro_derived_intel_windows_full_20260601.db"
)

SLOT_LABELS = {
    1: "slot1 / 配偶姓名或原始第1欄",
    2: "slot2 / 父系上層；反向可找子女",
    3: "slot3 / 母系上層或配偶/手足；反向可找子女/關聯人",
    4: "slot4 / 原始第4欄",
    5: "slot5 / 原始第5欄",
}

CONTACT_KIND_LABELS = {
    "phone_b": "電話B",
    "phone_f": "電話F",
    "company_phone": "公司/分機",
    "other_address": "其他地址",
    "old_address": "舊地址",
    "company_address": "公司地址",
    "company": "公司/任職",
    "alias": "別名/原始值",
}


def normalize_id(value: str) -> str:
    return re.sub(r"[\s\-]", "", value or "").upper()


def looks_like_full_or_partial_id(value: str) -> bool:
    return bool(re.match(r"^[A-Z][0-9*＿_]{5,9}$", normalize_id(value)))


def mask_id(value: str | None, *, full: bool) -> str:
    text = (value or "").strip()
    if not text:
        return "—"
    if full or len(text) <= 5:
        return text
    return f"{text[:2]}***{text[-3:]}"


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise SystemExit(f"[ERROR] USB-derived DB not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def explain(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> list[str]:
    return [
        " | ".join(str(value) for value in row)
        for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)
    ]


def fetch_people(conn: sqlite3.Connection, id_no: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT source_row_id, id_no, name, birth_date, marital_status,
               relative_title, snapshot_rank, exported_at
        FROM housepro_family_person
        WHERE id_no = ?
        ORDER BY snapshot_rank, source_row_id
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()


def fetch_direct_slots(conn: sqlite3.Connection, id_no: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT slot_pk, source_row_id, person_id_no, person_name, marital_status,
               relative_title, slot_no, related_id_no, related_name,
               slot_semantic_hint, exported_at
        FROM housepro_family_slots
        WHERE person_id_no = ?
        ORDER BY slot_no, slot_pk
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()


def fetch_reverse_slots(conn: sqlite3.Connection, id_no: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT slot_pk, source_row_id, person_id_no, person_name, marital_status,
               relative_title, slot_no, related_id_no, related_name,
               slot_semantic_hint, exported_at
        FROM housepro_family_slots
        WHERE related_id_no = ?
        ORDER BY slot_no, slot_pk
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()


def fetch_contacts(conn: sqlite3.Connection, id_no: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT ext_id, id_no, name, kind, value, source_field, source,
               remarks, birthday, exported_at
        FROM housepro_contact_methods_ext
        WHERE id_no = ?
        ORDER BY
            CASE kind
                WHEN 'phone_b' THEN 1
                WHEN 'phone_f' THEN 2
                WHEN 'company_phone' THEN 3
                WHEN 'other_address' THEN 4
                WHEN 'old_address' THEN 5
                WHEN 'company_address' THEN 6
                WHEN 'company' THEN 7
                ELSE 9
            END,
            ext_id
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()


def fetch_contact_name_counts(conn: sqlite3.Connection, id_no: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT TRIM(name) AS name, COUNT(*) AS count
        FROM housepro_contact_methods_ext
        WHERE id_no = ?
          AND TRIM(COALESCE(name, '')) != ''
        GROUP BY TRIM(name)
        ORDER BY count DESC, name
        """,
        (id_no,),
    ).fetchall()


def unique_contact_rows(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    seen: set[tuple[str, str, str, str]] = set()
    out: list[sqlite3.Row] = []
    for row in rows:
        key = (
            row["kind"] or "",
            row["value"] or "",
            row["source_field"] or "",
            row["remarks"] or "",
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def build_payload(
    conn: sqlite3.Connection,
    id_no: str,
    *,
    limit: int,
    contact_limit: int,
    include_explain: bool,
) -> dict[str, Any]:
    people = fetch_people(conn, id_no, limit)
    direct_slots = fetch_direct_slots(conn, id_no, limit)
    reverse_slots = fetch_reverse_slots(conn, id_no, limit)
    contacts = unique_contact_rows(fetch_contacts(conn, id_no, contact_limit))
    contact_name_counts = fetch_contact_name_counts(conn, id_no)

    payload: dict[str, Any] = {
        "query_id": id_no,
        "people": [row_to_dict(row) for row in people],
        "direct_slots": [row_to_dict(row) for row in direct_slots],
        "reverse_slots": [row_to_dict(row) for row in reverse_slots],
        "contacts": [row_to_dict(row) for row in contacts],
        "contact_name_counts": [row_to_dict(row) for row in contact_name_counts],
    }
    if include_explain:
        payload["query_plans"] = {
            "people": explain(
                conn,
                "SELECT source_row_id FROM housepro_family_person WHERE id_no = ? LIMIT ?",
                (id_no, limit),
            ),
            "direct_slots": explain(
                conn,
                "SELECT slot_pk FROM housepro_family_slots WHERE person_id_no = ? LIMIT ?",
                (id_no, limit),
            ),
            "reverse_slots": explain(
                conn,
                "SELECT slot_pk FROM housepro_family_slots WHERE related_id_no = ? LIMIT ?",
                (id_no, limit),
            ),
            "contacts": explain(
                conn,
                "SELECT ext_id FROM housepro_contact_methods_ext WHERE id_no = ? LIMIT ?",
                (id_no, contact_limit),
            ),
            "contact_name_counts": explain(
                conn,
                "SELECT name, COUNT(*) FROM housepro_contact_methods_ext WHERE id_no = ? GROUP BY TRIM(name)",
                (id_no,),
            ),
        }
    return payload


def print_people(rows: list[dict[str, Any]], *, full_id: bool) -> None:
    print("本人 / family person")
    if not rows:
        print("- 查無 exact id_no")
        return
    for row in rows:
        print(
            "- "
            f"{row['name'] or '—'} {mask_id(row['id_no'], full=full_id)}"
            f"｜生日 {row['birth_date'] or '—'}"
            f"｜婚姻 {row['marital_status'] or '—'}"
            f"｜稱謂 {row['relative_title'] or '—'}"
            f"｜source_row_id {row['source_row_id']}"
        )


def print_name_evidence(payload: dict[str, Any]) -> None:
    family_names = {
        (row.get("name") or "").strip()
        for row in payload["people"]
        if (row.get("name") or "").strip()
    }
    contact_names = [
        row for row in payload.get("contact_name_counts", [])
        if (row.get("name") or "").strip()
    ]
    contact_name_set = {(row.get("name") or "").strip() for row in contact_names}
    if not family_names and not contact_names:
        return
    print("姓名證據")
    if family_names:
        print("- family_person：" + "、".join(sorted(family_names)))
    if contact_names:
        parts = [f"{row['name']} x{row['count']}" for row in contact_names[:8]]
        print("- contact_methods_ext：" + "、".join(parts))
    if family_names and contact_name_set and len(family_names | contact_name_set) > 1:
        print("- 注意：同一身分證在 USB 衍生庫有姓名衝突，不能只採 family slot 名字。")


def slot_line(row: dict[str, Any], *, full_id: bool, direction: str) -> str:
    slot_no = row["slot_no"]
    label = SLOT_LABELS.get(slot_no, f"slot{slot_no}")
    if direction == "direct":
        left = f"{row['person_name'] or '—'} {mask_id(row['person_id_no'], full=full_id)}"
        right = f"{row['related_name'] or '—'} {mask_id(row['related_id_no'], full=full_id)}"
    else:
        left = f"{row['related_name'] or '—'} {mask_id(row['related_id_no'], full=full_id)}"
        right = f"{row['person_name'] or '—'} {mask_id(row['person_id_no'], full=full_id)}"
    return (
        f"- {label}｜{left} -> {right}"
        f"｜原稱謂 {row['relative_title'] or '—'}"
        f"｜hint {row['slot_semantic_hint'] or '—'}"
    )


def print_slots(title: str, rows: list[dict[str, Any]], *, full_id: bool, direction: str) -> None:
    print(title)
    if not rows:
        print("- 查無")
        return
    for row in rows:
        print(slot_line(row, full_id=full_id, direction=direction))


def sex_label(id_no: str | None) -> str:
    text = normalize_id(id_no or "")
    if len(text) >= 2:
        if text[1] == "1":
            return "男"
        if text[1] == "2":
            return "女"
    return "性別未知"


def print_relationship_summary(payload: dict[str, Any], *, full_id: bool) -> None:
    direct = payload.get("direct_slots", [])
    reverse = payload.get("reverse_slots", [])
    spouse_names: list[str] = []
    parents: list[str] = []
    children: list[str] = []
    other_reverse: list[str] = []

    for row in direct:
        slot_no = row.get("slot_no")
        related_name = (row.get("related_name") or "").strip()
        related_id = (row.get("related_id_no") or "").strip()
        marital_status = (row.get("marital_status") or "").strip()
        if slot_no == 1 and related_name and marital_status in {"有偶", "已婚"}:
            spouse_names.append(f"{related_name} {mask_id(related_id, full=full_id)}".strip())
        elif slot_no in {2, 3} and (related_name or related_id):
            parents.append(
                f"{related_name or '—'} {mask_id(related_id, full=full_id)}"
                f"（{sex_label(related_id)}，slot{slot_no}）"
            )

    for row in reverse:
        slot_no = row.get("slot_no")
        person_name = (row.get("person_name") or "").strip()
        person_id = (row.get("person_id_no") or "").strip()
        relation = (row.get("relative_title") or "").strip()
        item = f"{person_name or '—'} {mask_id(person_id, full=full_id)}"
        if relation:
            item += f"（原稱謂 {relation}）"
        if slot_no in {2, 3}:
            children.append(item)
        else:
            other_reverse.append(item)

    if not (spouse_names or parents or children or other_reverse):
        return
    print("戶政關係摘要（依 slot 方向推論，仍以原始欄位為證據）")
    if spouse_names:
        print("- 配偶姓名線索：" + "、".join(dict.fromkeys(spouse_names)))
    if parents:
        print("- 父母 / 上層線索：" + "、".join(dict.fromkeys(parents)))
    if children:
        print("- 下層 / 反向關聯：" + "、".join(dict.fromkeys(children[:12])))
    if other_reverse:
        print("- 其他反向關聯：" + "、".join(dict.fromkeys(other_reverse[:8])))


def print_contacts(rows: list[dict[str, Any]]) -> None:
    print("聯絡 / 地址 / 公司線索")
    if not rows:
        print("- 查無")
        return
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["kind"] or "unknown"].append(row)
    for kind, kind_rows in grouped.items():
        label = CONTACT_KIND_LABELS.get(kind, kind)
        print(f"- {label}")
        for row in kind_rows:
            suffix = ""
            if row.get("remarks"):
                suffix += f"｜備註 {row['remarks']}"
            if row.get("source_field"):
                suffix += f"｜欄位 {row['source_field']}"
            print(f"  - {row['value']}{suffix}")


def print_payload(payload: dict[str, Any], *, full_id: bool) -> None:
    print("HousePro USB Derived CLI")
    print("=" * 72)
    print(f"查詢ID：{mask_id(payload['query_id'], full=full_id)}")
    print()
    print_name_evidence(payload)
    if payload.get("people") or payload.get("contact_name_counts"):
        print()
    print_people(payload["people"], full_id=full_id)
    print()
    print_relationship_summary(payload, full_id=full_id)
    print()
    print_slots("直接親屬槽位 / person_id_no = 查詢ID", payload["direct_slots"], full_id=full_id, direction="direct")
    print()
    print_slots("反向親屬槽位 / related_id_no = 查詢ID", payload["reverse_slots"], full_id=full_id, direction="reverse")
    print()
    print_contacts(payload["contacts"])
    if "query_plans" in payload:
        print()
        print("Query Plan")
        for key, plans in payload["query_plans"].items():
            print(f"- {key}")
            for plan in plans:
                print(f"  - {plan}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only query for full Windows-derived HousePro USB snapshot."
    )
    parser.add_argument("id_no", help="ROC ID/full ID to query. Name-wide scans are intentionally disabled.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="USB-derived SQLite DB path")
    parser.add_argument("--limit", type=int, default=20, help="max person/slot rows per section")
    parser.add_argument("--contact-limit", type=int, default=40, help="max contact rows before de-dup")
    parser.add_argument("--full-id", action="store_true", help="show full IDs in terminal output")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--explain", action="store_true", help="show SQLite query plan")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    id_no = normalize_id(args.id_no)
    if not looks_like_full_or_partial_id(id_no):
        raise SystemExit("[ERROR] 目前只支援身分證精準查詢，避免姓名全庫掃描。")
    conn = connect(args.db)
    try:
        payload = build_payload(
            conn,
            id_no,
            limit=args.limit,
            contact_limit=args.contact_limit,
            include_explain=args.explain,
        )
    finally:
        conn.close()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_payload(payload, full_id=args.full_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
