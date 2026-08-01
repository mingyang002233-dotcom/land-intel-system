#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""On-demand HousePro USB clue lookup.

Use this only when a specific owner/person needs deeper clues. It reads local
Mac copies of the USB full source and scoped relationship layer. It never
writes land_master or enrichment tables.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
DERIVED_DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"
USB_DB = PROJECT_ROOT / "database" / "usb_imports" / "housepro_derived_intel_windows_full_20260601.db"
OUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
FULL_ID = re.compile(r"^[A-Z][12]\d{8}$")


def mask_id(value: object, *, full: bool = False) -> str:
    s = str(value or "").strip().upper()
    if not s:
        return "—"
    if full or len(s) <= 5:
        return s
    return f"{s[:2]}***{s[-3:]}"


def norm_id(value: object) -> str:
    return re.sub(r"[\s\-]", "", str(value or "").strip().upper())


def connect_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"[ERROR] missing DB: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def fetch_land_owner(land_master_id: int) -> dict[str, object]:
    with connect_ro(LAND_DB) as con:
        row = con.execute(
            """
            SELECT
                id, city, district, section_raw, sub_section,
                land_no_raw, owner_name, owner_id_full, owner_id_masked,
                phone, address, reg_seq, reg_date,
                enriched_id_full, enriched_mobile, enriched_landline,
                enriched_company_phone, enriched_secondary_address,
                enrichment_source, enrichment_confidence
            FROM land_master_enriched_active
            WHERE id = ?
            """,
            (land_master_id,),
        ).fetchone()
    return dict(row) if row else {}


def fetch_derived(id_no: str, limit: int) -> dict[str, list[dict[str, object]]]:
    with connect_ro(DERIVED_DB) as con:
        spouse = [dict(r) for r in con.execute(
            """
            SELECT spouse_id_no, spouse_name, confidence, evidence, source_row_id
            FROM spouse_edges
            WHERE person_id_no = ?
            ORDER BY edge_id
            LIMIT ?
            """,
            (id_no, limit),
        )]
        parents = [dict(r) for r in con.execute(
            """
            SELECT parent_id_no, parent_name, parent_role_hint, confidence, evidence, source_row_id
            FROM parent_child_edges
            WHERE child_id_no = ?
            ORDER BY slot_no, edge_id
            LIMIT ?
            """,
            (id_no, limit),
        )]
        household = [dict(r) for r in con.execute(
            """
            SELECT related_id_no, related_name, household_role, confidence, evidence, source_row_id
            FROM household_edges
            WHERE person_id_no = ?
            ORDER BY slot_no, edge_id
            LIMIT ?
            """,
            (id_no, limit),
        )]
    return {"spouse": spouse, "parents": parents, "household": household}


def fetch_usb_contacts(id_no: str, limit: int) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    with connect_ro(USB_DB) as con:
        names = [dict(r) for r in con.execute(
            """
            SELECT TRIM(name) AS name, COUNT(*) AS count
            FROM housepro_contact_methods_ext
            WHERE id_no = ?
              AND TRIM(COALESCE(name, '')) != ''
            GROUP BY TRIM(name)
            ORDER BY count DESC, name
            LIMIT 10
            """,
            (id_no,),
        )]
        contacts = [dict(r) for r in con.execute(
            """
            SELECT kind, value, source_field, remarks, name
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
        )]
    seen: set[tuple[str, str]] = set()
    unique_contacts: list[dict[str, object]] = []
    for row in contacts:
        key = (str(row.get("kind") or ""), str(row.get("value") or ""))
        if key in seen:
            continue
        seen.add(key)
        unique_contacts.append(row)
    return names, unique_contacts


def resolve_id(args: argparse.Namespace) -> tuple[str, dict[str, object]]:
    if args.id_no:
        id_no = norm_id(args.id_no)
        if not FULL_ID.match(id_no):
            raise SystemExit("[ERROR] --id-no must be a complete ROC ID")
        return id_no, {}
    if args.land_master_id:
        owner = fetch_land_owner(args.land_master_id)
        if not owner:
            raise SystemExit(f"[ERROR] land_master_id not found: {args.land_master_id}")
        id_no = norm_id(owner.get("enriched_id_full") or owner.get("owner_id_full"))
        if not FULL_ID.match(id_no):
            raise SystemExit("[ERROR] this land_master row has no complete display/raw ID for USB lookup")
        return id_no, owner
    raise SystemExit("[ERROR] provide --id-no or --land-master-id")


def render(id_no: str, owner: dict[str, object], derived: dict[str, list[dict[str, object]]], names: list[dict[str, object]], contacts: list[dict[str, object]], *, full_id: bool) -> str:
    lines = ["# 按需 USB 線索", ""]
    if owner:
        land = f"{owner.get('city') or ''}{owner.get('district') or ''}{owner.get('section_raw') or ''}{owner.get('sub_section') or ''}{owner.get('land_no_raw') or ''}"
        lines.extend([
            f"- 主清冊ID: {owner.get('id')}",
            f"- 地籍: {land}",
            f"- 主清冊地主: {owner.get('owner_name') or ''}",
            f"- 主清冊地址: {owner.get('address') or ''}",
            f"- 補強來源: {owner.get('enrichment_source') or '—'} / {owner.get('enrichment_confidence') or '—'}",
            "",
        ])
    lines.append(f"- 查詢身分證: {mask_id(id_no, full=full_id)}")
    if names:
        lines.append(f"- USB 姓名證據: " + "、".join(f"{r['name']} x{r['count']}" for r in names[:6]))
    lines.append("")

    lines.append("## 親屬 / 關係")
    if derived["spouse"]:
        lines.append("### 配偶")
        for r in derived["spouse"]:
            lines.append(f"- {r.get('spouse_name') or '—'} {mask_id(r.get('spouse_id_no'), full=full_id)}｜{r.get('confidence')}")
    if derived["parents"]:
        lines.append("### 父母 / 上層")
        for r in derived["parents"]:
            lines.append(f"- {r.get('parent_name') or '—'} {mask_id(r.get('parent_id_no'), full=full_id)}｜{r.get('parent_role_hint')}")
    if derived["household"]:
        lines.append("### 家戶 / 反向")
        for r in derived["household"]:
            lines.append(f"- {r.get('related_name') or '—'} {mask_id(r.get('related_id_no'), full=full_id)}｜{r.get('household_role')}")
    if not any(derived.values()):
        lines.append("- 查無 scoped 親屬派生線索")
    lines.append("")

    lines.append("## 聯絡 / 地址線索")
    if contacts:
        for r in contacts:
            value = str(r.get("value") or "").strip()
            if value:
                lines.append(f"- {r.get('kind') or ''}: {value}｜{r.get('source_field') or ''}｜{r.get('name') or ''}")
    else:
        lines.append("- 查無 USB contact_methods_ext 線索")
    lines.extend([
        "",
        "## 使用規則",
        "- 只讀線索，不寫主清冊。",
        "- 電話/地址/親屬是追人線索，不代表本人現況。",
        "- 需要寫入顯示層時，另走 strict / candidate / official verification 流程。",
    ])
    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="On-demand USB clue lookup")
    parser.add_argument("--id-no")
    parser.add_argument("--land-master-id", type=int)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--contact-limit", type=int, default=20)
    parser.add_argument("--full-id", action="store_true")
    parser.add_argument("--write-report", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    id_no, owner = resolve_id(args)
    derived = fetch_derived(id_no, args.limit)
    names, contacts = fetch_usb_contacts(id_no, args.contact_limit)
    text = render(id_no, owner, derived, names, contacts, full_id=args.full_id)
    if args.write_report:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = OUT_DIR / f"按需USB線索_{mask_id(id_no).replace('*', '')}_{stamp}.md"
        path.write_text(text, encoding="utf-8")
        print(path)
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
