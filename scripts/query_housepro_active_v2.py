#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Query HousePro active v2 DB.

CLI-only validation tool. Reads database/housepro_active_v2.db and never writes
land_master.db or Telegram routing.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from collections import defaultdict
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ACTIVE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"

DEFAULT_LIMIT = 10
CONTACT_LIMIT = 12
REL_LIMIT = 8
NO_ID_LIMIT = 8

INVALID_NAMES = {"", "(空白)", "空白", "無", "未知", "NULL", "None"}


def connect() -> sqlite3.Connection:
    if not ACTIVE_DB.exists():
        raise SystemExit(f"[ERROR] active v2 DB not found: {ACTIVE_DB}")
    conn = sqlite3.connect(f"file:{ACTIVE_DB}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def normalize_phone(value: str) -> str:
    return digits(value)


def phone_lookup_variants(value: str) -> list[str]:
    phone = normalize_phone(value)
    if not phone:
        return []
    variants = [phone]
    if phone.startswith("0") and len(phone) >= 4:
        variants.append(phone[1:])
    elif 7 <= len(phone) <= 11:
        variants.insert(0, "0" + phone)
    return list(dict.fromkeys(variants))


def normalize_id(value: str) -> str:
    return re.sub(r"[\s\-]", "", value or "").upper()


def normalize_name(value: str) -> str:
    return re.sub(r"\s+", "", value or "").strip()


def detect_query_type(query: str) -> str:
    q = query.strip()
    compact = re.sub(r"[\s\-]", "", q)
    if re.match(r"^[A-Za-z]\d{5,9}$", compact):
        return "id"
    phone = normalize_phone(q)
    if re.match(r"^(?:0\d{2,12}|[1-9]\d{6,11})$", phone):
        return "phone"
    if (
        any(token in q for token in ("路", "街", "巷", "弄", "號"))
        or re.search(r"[縣市].{1,6}[區鄉鎮市]", q)
    ) and len(q) >= 3:
        return "address"
    return "name"


def mask_id(value: str | None, *, full: bool = False) -> str:
    if not value:
        return "—"
    value = value.strip()
    if full or len(value) <= 4:
        return value
    return f"{value[:2]}***{value[-3:]}"


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return bool(row)


def quality_note(value: str | None, kind: str = "") -> str:
    if not value:
        return ""
    text = value.strip()
    if text in {"0", "00", "000", "0000", "0000000000", "#", "##"}:
        return " [疑似無效]"
    if "_" in text:
        return " [疑似遮罩/缺碼]"
    if "#" in text:
        return " [含分機/總機]"
    if kind == "mobile" and not re.match(r"^09\d{8}$", text):
        return " [手機格式待確認]"
    return ""


def search_people(conn: sqlite3.Connection, query: str, limit: int) -> list[sqlite3.Row]:
    qtype = detect_query_type(query)
    if qtype == "id":
        q = normalize_id(query)
        return conn.execute(
            """
            SELECT *
            FROM active_people
            WHERE id_no = ? OR id_masked = ?
            ORDER BY best_source_tier, source_count DESC, person_key
            LIMIT ?
            """,
            (q, q, limit),
        ).fetchall()

    if qtype == "phone":
        variants = phone_lookup_variants(query)
        placeholders = ",".join(["?"] * len(variants))
        return conn.execute(
            f"""
            SELECT DISTINCT p.*
            FROM active_contact_methods c
            JOIN active_people p ON p.id_no = c.id_no
            WHERE c.kind IN ('phone', 'mobile')
              AND c.value IN ({placeholders})
            ORDER BY p.best_source_tier, p.source_count DESC, p.person_key
            LIMIT ?
            """,
            (*variants, limit),
        ).fetchall()

    if qtype == "address":
        q = query.strip()
        return conn.execute(
            """
            SELECT DISTINCT p.*
            FROM active_contact_methods c
            JOIN active_people p ON p.id_no = c.id_no
            WHERE c.kind = 'address'
              AND c.value LIKE ?
              AND p.name_norm NOT IN ('', '(空白)', '空白', '無', '未知')
            ORDER BY p.best_source_tier, p.source_count DESC, p.person_key
            LIMIT ?
            """,
            (f"%{q}%", limit),
        ).fetchall()

    q = normalize_name(query)
    if q in INVALID_NAMES:
        return []
    return conn.execute(
        """
        SELECT *
        FROM active_people
        WHERE name_norm = ?
          AND name_norm NOT IN ('', '(空白)', '空白', '無', '未知')
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT ?
        """,
        (q, limit),
    ).fetchall()


def search_no_id_contacts(conn: sqlite3.Connection, query: str, limit: int) -> list[sqlite3.Row]:
    if not table_exists(conn, "no_id_contacts"):
        return []
    qtype = detect_query_type(query)
    if qtype == "phone":
        variants = phone_lookup_variants(query)
        clauses = []
        params: list[str | int] = []
        for variant in variants:
            clauses.append(
                "(',' || COALESCE(phone_norm, '') || ',' LIKE ? "
                "OR ',' || COALESCE(mobile_norm, '') || ',' LIKE ?)"
            )
            params.extend([f"%,{variant},%", f"%,{variant},%"])
        return conn.execute(
            f"""
            SELECT *
            FROM no_id_contacts
            WHERE {" OR ".join(clauses)}
            ORDER BY source_count DESC, no_id_contact_id
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
    if qtype == "address":
        return conn.execute(
            """
            SELECT *
            FROM no_id_contacts
            WHERE address LIKE ?
            ORDER BY source_count DESC, no_id_contact_id
            LIMIT ?
            """,
            (f"%{query.strip()}%", limit),
        ).fetchall()
    if qtype == "name":
        q = normalize_name(query)
        if q in INVALID_NAMES:
            return []
        return conn.execute(
            """
            SELECT *
            FROM no_id_contacts
            WHERE name_norm = ?
            ORDER BY source_count DESC, no_id_contact_id
            LIMIT ?
            """,
            (q, limit),
        ).fetchall()
    return []


def contacts_for_people(
    conn: sqlite3.Connection,
    id_nos: list[str],
    per_person_limit: int,
) -> dict[str, list[sqlite3.Row]]:
    if not id_nos:
        return {}
    placeholders = ",".join(["?"] * len(id_nos))
    rows = conn.execute(
        f"""
        SELECT *
        FROM active_contact_methods
        WHERE id_no IN ({placeholders})
        ORDER BY
            id_no,
            CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
            source_tier,
            contact_method_id
        """,
        tuple(id_nos),
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = (row["id_no"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        if len(grouped[row["id_no"]]) < per_person_limit:
            grouped[row["id_no"]].append(row)
    return grouped


def relationship_edges(conn: sqlite3.Connection, id_no: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            MIN(relation_id) AS relation_id,
            person_id_no,
            related_id_no,
            related_name,
            relation_type,
            relation_scope,
            marital_status,
            confidence,
            source_table
        FROM active_relationship_edges
        WHERE person_id_no = ?
        GROUP BY person_id_no, relation_type, COALESCE(related_id_no, ''), COALESCE(related_name, '')
        ORDER BY
            CASE relation_type
                WHEN '父' THEN 1
                WHEN '母' THEN 2
                WHEN '夫' THEN 3
                WHEN '妻' THEN 4
                WHEN '長子' THEN 5
                WHEN '長女' THEN 6
                WHEN '子' THEN 7
                WHEN '女' THEN 8
                ELSE 20
            END,
            relation_id
        LIMIT ?
        """,
        (id_no, limit),
    ).fetchall()


def relationship_contact_methods(
    conn: sqlite3.Connection,
    id_no: str,
    limit: int,
) -> dict[int, list[sqlite3.Row]]:
    rows = conn.execute(
        """
        SELECT *
        FROM active_relationship_contact_methods
        WHERE person_id_no = ?
        ORDER BY
            CASE relation_type
                WHEN '父' THEN 1
                WHEN '母' THEN 2
                WHEN '夫' THEN 3
                WHEN '妻' THEN 4
                WHEN '長子' THEN 5
                WHEN '長女' THEN 6
                WHEN '子' THEN 7
                WHEN '女' THEN 8
                ELSE 20
            END,
            edge_id,
            CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
            row_id
        LIMIT ?
        """,
        (id_no, max(limit * 6, limit)),
    ).fetchall()
    grouped: dict[int, list[sqlite3.Row]] = defaultdict(list)
    seen: set[tuple[int, str, str]] = set()
    for row in rows:
        key = (row["edge_id"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        if len(grouped[row["edge_id"]]) < 4:
            grouped[row["edge_id"]].append(row)
    return grouped


def format_contacts(rows: list[sqlite3.Row]) -> list[str]:
    if not rows:
        return ["   聯絡方式：—"]
    labels = {"phone": "電話", "mobile": "手機", "address": "地址"}
    lines = ["   聯絡方式："]
    for row in rows:
        kind = row["kind"]
        note = row["quality_note"] or quality_note(row["value"], kind)
        tier = row["source_tier"]
        lines.append(f"   - {labels.get(kind, kind)}: {row['value']}{(' [' + note + ']') if note else ''} ({tier})")
    return lines


def format_people(
    rows: list[sqlite3.Row],
    contacts: dict[str, list[sqlite3.Row]],
    *,
    show_full_id: bool,
) -> list[str]:
    lines: list[str] = []
    for i, row in enumerate(rows, 1):
        lines.append(
            f"{i}. {row['name'] or row['name_norm']}  "
            f"身分:{mask_id(row['id_no'], full=show_full_id)}  "
            f"tier:{row['best_source_tier']} confidence:{row['confidence']}"
        )
        lines.extend(format_contacts(contacts.get(row["id_no"], [])))
        lines.append(f"   rule:{row['included_rule']} person_key:{row['person_key']}")
    return lines


def format_no_id_contacts(rows: list[sqlite3.Row]) -> list[str]:
    lines = [
        "",
        f"無有效身分證聯絡線索：{len(rows)} 筆（no-id；只供線索查詢/人工追人）",
    ]
    if not rows:
        lines.append("— 無 no-id 線索")
        return lines
    for i, row in enumerate(rows, 1):
        bits = []
        if row["phone"]:
            bits.append(f"電話:{row['phone']}")
        if row["mobile"]:
            bits.append(f"手機:{row['mobile']}")
        if row["address"]:
            bits.append(f"地址:{row['address']}")
        source = " / ".join(x for x in [row["source_db_path"], row["source_table"], row["source_pk"]] if x)
        lines.append(
            f"{i}. {row['name']}｜{'｜'.join(bits) or '—'}"
            f"｜id_raw:{row['id_no_raw'] or '—'} cardid_type:{row['cardid_type'] or '—'}"
        )
        lines.append(f"   source:{source or '—'} source_count:{row['source_count']} confidence:{row['confidence']}")
        if row["note"]:
            lines.append(f"   note:{row['note']}")
    return lines


def format_relationships(
    edges: list[sqlite3.Row],
    contact_methods: dict[int, list[sqlite3.Row]],
    *,
    show_full_id: bool,
) -> list[str]:
    lines = ["親屬/關係圖追人線索（非本人資料，不可自動回填）"]
    if not edges:
        lines.append("  — 無核心關係邊")
        return lines
    relation_counts: dict[str, int] = {}
    for edge in edges:
        relation_counts[edge["relation_type"]] = relation_counts.get(edge["relation_type"], 0) + 1
    noisy = [
        f"{rel}x{count}"
        for rel, count in relation_counts.items()
        if rel in {"父", "母", "夫", "妻"} and count > 1
    ]
    if noisy:
        lines.append(f"  [注意] 多筆核心關係：{', '.join(noisy)}，可能是戶籍歷史或多來源資料。")
    labels = {"phone": "電話", "mobile": "手機", "address": "地址"}
    for i, edge in enumerate(edges, 1):
        lines.append(
            f"  {i}. {edge['relation_type']} {edge['related_name'] or '—'} "
            f"身分:{mask_id(edge['related_id_no'], full=show_full_id)}"
        )
        contacts = contact_methods.get(edge["relation_id"], [])
        if not contacts:
            lines.append("     無 active v2 聯絡方式")
            continue
        for contact in contacts:
            kind = contact["kind"]
            note = contact["quality_note"] or quality_note(contact["value"], kind)
            lines.append(
                f"     {labels.get(kind, kind)}:{contact['value']}"
                f"{(' [' + note + ']') if note else ''}"
            )
    return lines


def handle_query(
    query: str,
    limit: int,
    contact_limit: int,
    rel_limit: int,
    expand_first: bool,
    show_full_id: bool,
) -> str:
    with connect() as conn:
        rows = search_people(conn, query, limit)
        no_id_rows = search_no_id_contacts(conn, query, NO_ID_LIMIT)
        contact_map = contacts_for_people(conn, [row["id_no"] for row in rows], contact_limit)
        lines = [
            "HousePro Active v2 CLI",
            "=" * 32,
            f"query: {query}",
            f"route: {detect_query_type(query)}",
            "",
            f"本人 CRM 候選：{len(rows)} 筆（Layer 2；尚非主清冊身份確認）",
        ]
        if rows:
            lines.extend(format_people(rows, contact_map, show_full_id=show_full_id))
        else:
            lines.append("— 無 active v2 候選")
        lines.extend(format_no_id_contacts(no_id_rows))

        if expand_first and rows:
            person = rows[0]
            lines.extend([
                "",
                f"展開第 1 筆候選關係圖：{person['name'] or person['name_norm']} "
                f"{mask_id(person['id_no'], full=show_full_id)}",
            ])
            edges = relationship_edges(conn, person["id_no"], rel_limit)
            rel_contacts = relationship_contact_methods(conn, person["id_no"], rel_limit)
            lines.extend(format_relationships(edges, rel_contacts, show_full_id=show_full_id))

        lines.extend([
            "",
            "安全規則：",
            "- 這只是 Layer 2 CRM / 關係圖查詢",
            "- 未查 Layer 1，不代表是否為地主",
            "- 關係人本身也可能是地主，需另查主清冊",
            "- no-id 線索沒有有效身分證，只能供人工追人，不得當本人身份",
            "- 不自動寫回 land_master.db，不接 Telegram",
        ])
        return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Query HousePro active v2 DB")
    parser.add_argument("query", help="姓名 / 身分證 / 電話 / 地址片段")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="本人候選上限")
    parser.add_argument("--contact-limit", type=int, default=CONTACT_LIMIT, help="每位候選聯絡方式顯示上限")
    parser.add_argument("--rel-limit", type=int, default=REL_LIMIT, help="關係圖顯示上限")
    parser.add_argument("--expand-first", action="store_true", help="展開第 1 筆本人候選的核心關係圖")
    parser.add_argument("--full-id", action="store_true", help="顯示完整身分證；僅限本機私人驗證")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print(
        handle_query(
            args.query,
            args.limit,
            args.contact_limit,
            args.rel_limit,
            args.expand_first,
            args.full_id,
        )
    )


if __name__ == "__main__":
    main()
