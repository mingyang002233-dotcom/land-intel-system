#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dry-run HousePro candidates for electric-transfer / cadastral transcript identity checks.

This tool reads database/housepro_active_v2.db only. It does not touch Telegram and
does not write land_master.db.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ACTIVE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"

OFFICIAL_URLS = [
    "https://www.land.moi.gov.tw/chhtml/landvalue/42",
    "https://www.land.tycg.gov.tw/chaspx/SQry1.aspx/517",
]

INVALID_NAMES = {"", "(空白)", "空白", "無", "未知", "NULL", "None"}


def connect() -> sqlite3.Connection:
    if not ACTIVE_DB.exists():
        raise SystemExit(f"[ERROR] active DB not found: {ACTIVE_DB}")
    conn = sqlite3.connect(f"file:{ACTIVE_DB}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_name(value: str) -> str:
    value = re.sub(r"\s+", "", value or "")
    value = value.replace("＊", "*").replace("○", "*")
    return value.strip()


def surname_from(value: str) -> str:
    value = normalize_name(value)
    value = value.replace("*", "")
    return value[:1]


def normalize_id_mask(value: str) -> str:
    value = (value or "").strip().upper()
    value = value.replace("＊", "*").replace("X", "*")
    value = re.sub(r"\s+", "", value)
    return value


def id_like_pattern(mask: str, mask_style: str = "auto") -> str:
    """Convert common transcript/building masks to a SQLite LIKE pattern.

    Supported examples:
    - H220*****6: letter + first 3 digits + last 1 digit
    - H*****1234: letter + last 4 digits
    - H1234 with --mask-style last4: shorthand for H*****1234
    - H2206 with --mask-style prefix3_last1 / land_master: shorthand for H220*****6
    """
    mask = normalize_id_mask(mask)
    if re.match(r"^[A-Z][0-9*]{9}$", mask):
        return mask.replace("*", "_")
    if re.match(r"^[A-Z]\d{4}$", mask):
        if mask_style == "last4":
            return f"{mask[0]}_____{mask[1:]}"
        if mask_style in {"prefix3_last1", "land_master"}:
            return f"{mask[:4]}_____{mask[-1]}"
        raise SystemExit(
            "[ERROR] compact id mask like H1234 is ambiguous. Use explicit "
            "H*****1234 / H220*****6, or pass --mask-style last4 / prefix3_last1."
        )
    raise SystemExit(
        "[ERROR] id mask must look like H220*****6 or H*****1234 "
        "(or compact H1234 with --mask-style)."
    )


def compact_phone(value: str | None) -> str:
    if not value:
        return ""
    return str(value).strip()


def phone_note(value: str | None) -> str:
    value = compact_phone(value)
    if not value:
        return ""
    if value in {"0", "00", "000", "0000", "0000000000", "#", "##"}:
        return " [疑似無效]"
    if "_" in value:
        return " [疑似遮罩/缺碼]"
    if "#" in value:
        return " [含分機/總機]"
    return ""


def candidate_score(
    row: sqlite3.Row,
    contacts: list[sqlite3.Row],
    surname: str,
    address_fragment: str | None,
) -> int:
    score = 0
    if surname and (row["name_norm"] or "").startswith(surname):
        score += 20
    score += 35
    addresses = [contact["value"] for contact in contacts if contact["kind"] == "address"]
    phones = [contact["value"] for contact in contacts if contact["kind"] == "phone"]
    mobiles = [contact["value"] for contact in contacts if contact["kind"] == "mobile"]
    if address_fragment:
        if any(address_fragment in addr for addr in addresses):
            score += 25
        else:
            score -= 10
    if mobiles:
        score += 8
    if phones:
        score += 5
    if addresses:
        score += 5
    return min(score, 100)


def grouped_contacts(
    conn: sqlite3.Connection,
    id_nos: list[str],
) -> dict[str, list[sqlite3.Row]]:
    if not id_nos:
        return {}
    ph = ",".join(["?"] * len(id_nos))
    rows = conn.execute(
        f"""
        SELECT id_no, kind, value, quality_note
        FROM active_contact_methods
        WHERE id_no IN ({ph})
        ORDER BY id_no,
            CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
            value
        """,
        tuple(id_nos),
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = {}
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = (row["id_no"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        grouped.setdefault(row["id_no"], []).append(row)
    return grouped


def search_candidates(
    conn: sqlite3.Connection,
    *,
    owner_name: str,
    id_mask: str,
    mask_style: str,
    address_fragment: str | None,
    limit: int,
) -> list[sqlite3.Row]:
    surname = surname_from(owner_name)
    if not surname:
        raise SystemExit("[ERROR] owner name or surname is required")
    if surname in INVALID_NAMES:
        return []

    pattern = id_like_pattern(id_mask, mask_style)
    params: list[object] = [surname + "%", pattern]
    address_sql = ""
    if address_fragment:
        address_sql = """
          AND EXISTS (
              SELECT 1 FROM active_contact_methods c
              WHERE c.id_no = p.id_no
                AND c.kind = 'address'
                AND c.value LIKE ?
          )
        """
        params.append(f"%{address_fragment.strip()}%")
    params.append(limit)

    sql = f"""
        SELECT p.*
        FROM active_people p
        WHERE p.name_norm LIKE ?
          AND p.id_no LIKE ?
          AND p.name_norm NOT IN ('', '(空白)', '空白', '無', '未知')
          {address_sql}
        ORDER BY p.best_source_tier, p.source_count DESC, p.person_key
        LIMIT ?
    """
    return conn.execute(sql, params).fetchall()


def contact_value(rows: list[sqlite3.Row], kind: str) -> str:
    values = [row["value"] for row in rows if row["kind"] == kind]
    return "、".join(values[:3]) if values else "—"


def format_rows(
    rows: list[sqlite3.Row],
    *,
    owner_name: str,
    id_mask: str,
    mask_style: str,
    address_fragment: str | None,
    city: str | None,
    district: str | None,
    section: str | None,
    land_no: str | None,
) -> str:
    surname = surname_from(owner_name)
    lines = [
        "HousePro 電傳身份候選 dry-run",
        "=" * 34,
        f"電傳姓名/姓氏：{owner_name}",
        f"電傳 ID 遮罩：{normalize_id_mask(id_mask)}",
        f"遮罩 LIKE：{id_like_pattern(id_mask, mask_style)}",
        f"地址片段：{address_fragment or '—'}",
        f"土地條件：{city or ''}{district or ''} {section or ''} {land_no or ''}".strip() or "土地條件：—",
        "",
        f"候選：{len(rows)} 筆（只讀 Layer 2，尚未官方確認）",
    ]

    contact_map: dict[str, list[sqlite3.Row]] = {}
    if rows:
        with connect() as conn:
            contact_map = grouped_contacts(conn, [row["id_no"] for row in rows])

    rows_for_display = sorted(
        rows,
        key=lambda row: (
            -candidate_score(row, contact_map.get(row["id_no"], []), surname, address_fragment),
            row["best_source_tier"],
            row["person_key"],
        ),
    )

    for idx, row in enumerate(rows_for_display, 1):
        row_contacts = contact_map.get(row["id_no"], [])
        score = candidate_score(row, row_contacts, surname, address_fragment)
        phone = contact_value(row_contacts, "phone")
        mobile = contact_value(row_contacts, "mobile")
        address = contact_value(row_contacts, "address")
        lines.extend(
            [
                f"{idx}. {row['name']}  身分證:{row['id_no']}  分數:{score}",
                f"   電話:{phone}{phone_note(phone)}  手機:{mobile}{phone_note(mobile)}",
                f"   地址:{address}",
                f"   tier:{row['best_source_tier']} confidence:{row['confidence']} person_key:{row['person_key']}",
            ]
        )

    if not rows:
        lines.append("— 無候選；可放寬地址片段後再試，但不可只用姓名判定。")

    lines.extend(
        [
            "",
            "下一步人工驗證：",
            "- 到官方查詢入口，輸入候選完整身分證 + 縣市 / 地段 / 地號。",
            "- 官方查得到該土地資料，才算本人確認；查不到就排除。",
            "- 本人確認後，才用身分證查小白機電話 / 地址；仍缺資料再展開親屬關係圖。",
            "",
            "官方入口：",
        ]
    )
    lines.extend([f"- {url}" for url in OFFICIAL_URLS])
    lines.extend(
        [
            "",
            "安全規則：不寫 land_master.db，不接 Telegram，不把關係人電話自動當本人電話。",
        ]
    )
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dry-run HousePro candidates from transcript owner mask"
    )
    parser.add_argument("--owner-name", "--name", required=True, help="電傳姓名或姓氏，例如 張＊＊ / 張")
    parser.add_argument("--id-mask", required=True, help="電傳/謄本遮罩，例如 H220*****6、H*****1234")
    parser.add_argument(
        "--mask-style",
        choices=["auto", "last4", "prefix3_last1", "land_master"],
        default="auto",
        help="緊縮格式 H1234 的解讀方式；主清冊 owner_id_masked 用 land_master/prefix3_last1，建物/後四碼用 last4",
    )
    parser.add_argument("--address-fragment", "--addr", help="可見地址片段，例如 新北市林口區中正路")
    parser.add_argument("--city", help="土地縣市，供輸出官方驗證工作單")
    parser.add_argument("--district", help="土地行政區，供輸出官方驗證工作單")
    parser.add_argument("--section", help="地段，供輸出官方驗證工作單")
    parser.add_argument("--land-no", help="地號，供輸出官方驗證工作單")
    parser.add_argument("--limit", type=int, default=20, help="候選上限")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    with connect() as conn:
        rows = search_candidates(
            conn,
            owner_name=args.owner_name,
            id_mask=args.id_mask,
            mask_style=args.mask_style,
            address_fragment=args.address_fragment,
            limit=args.limit,
        )
    print(
        format_rows(
            rows,
            owner_name=args.owner_name,
            id_mask=args.id_mask,
            mask_style=args.mask_style,
            address_fragment=args.address_fragment,
            city=args.city,
            district=args.district,
            section=args.section,
            land_no=args.land_no,
        )
    )


if __name__ == "__main__":
    main()
