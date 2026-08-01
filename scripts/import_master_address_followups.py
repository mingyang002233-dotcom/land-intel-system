#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Import legacy workbook address follow-up sheets into land_master.db.

The source sheets are not clean master-list rows:
- 隱匿地址: transcript address hidden / manually searched address clues.
- 退件區: mail returned / moved / address problem records.

They are stored in a separate SQL table so they can be searched and tracked
without polluting land_master active owner addresses.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

import openpyxl

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "database" / "land_master.db"
DEFAULT_EXCEL_CANDIDATES = [
    Path("/Users/xiaomingyang/Desktop/Excel檔案/大總表可更新.xlsm"),
    Path("/Users/xiaomingyang/Desktop/人工分類資料/桌面待人工整理_20260602_132200/Excel檔案/大總表可更新.xlsm"),
]

DDL = """
CREATE TABLE IF NOT EXISTS land_master_address_followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    followup_key TEXT NOT NULL UNIQUE,
    source_workbook TEXT,
    source_sheet TEXT NOT NULL,
    source_row INTEGER NOT NULL,
    followup_type TEXT NOT NULL,
    mail_status TEXT NOT NULL,
    do_not_mail INTEGER DEFAULT 0,
    style_marker TEXT,
    address_source_type TEXT,
    address_font_marker TEXT,
    zone_type TEXT,
    location_tag TEXT,
    city TEXT,
    district TEXT,
    section_raw TEXT,
    normalized_section TEXT,
    sub_section TEXT,
    land_no_raw TEXT,
    normalized_land_no TEXT,
    announced_value REAL,
    reg_seq TEXT,
    reg_date TEXT,
    reg_reason TEXT,
    cause_date TEXT,
    owner_name TEXT,
    owner_id_masked TEXT,
    owner_id_full TEXT,
    postal_code TEXT,
    address TEXT,
    share_denom REAL,
    share_numer REAL,
    total_area_ping REAL,
    ownership_range TEXT,
    note TEXT,
    phone TEXT,
    return_reason TEXT,
    raw_json TEXT,
    land_match_key TEXT,
    owner_key TEXT,
    row_hash TEXT NOT NULL,
    realprice_tracking_status TEXT DEFAULT 'pending',
    last_realprice_check_at TEXT,
    realprice_match_count INTEGER DEFAULT 0,
    sys_status TEXT DEFAULT 'needs_address_verification',
    sys_judgment TEXT,
    batch_id TEXT NOT NULL,
    imported_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_lmaf_sheet ON land_master_address_followups(source_sheet);
CREATE INDEX IF NOT EXISTS idx_lmaf_type ON land_master_address_followups(followup_type);
CREATE INDEX IF NOT EXISTS idx_lmaf_mail_status ON land_master_address_followups(mail_status);
CREATE INDEX IF NOT EXISTS idx_lmaf_cadastral ON land_master_address_followups(city, district, normalized_section, sub_section, normalized_land_no);
CREATE INDEX IF NOT EXISTS idx_lmaf_owner ON land_master_address_followups(owner_name);
"""

UPSERT_SQL = """
INSERT INTO land_master_address_followups (
    followup_key, source_workbook, source_sheet, source_row,
    followup_type, mail_status, do_not_mail, style_marker,
    address_source_type, address_font_marker,
    zone_type, location_tag, city, district, section_raw, normalized_section,
    sub_section, land_no_raw, normalized_land_no, announced_value,
    reg_seq, reg_date, reg_reason, cause_date, owner_name,
    owner_id_masked, owner_id_full, postal_code, address,
    share_denom, share_numer, total_area_ping, ownership_range,
    note, phone, return_reason, raw_json, land_match_key, owner_key,
    row_hash, realprice_tracking_status, last_realprice_check_at,
    realprice_match_count, sys_status, sys_judgment, batch_id
) VALUES (
    :followup_key, :source_workbook, :source_sheet, :source_row,
    :followup_type, :mail_status, :do_not_mail, :style_marker,
    :address_source_type, :address_font_marker,
    :zone_type, :location_tag, :city, :district, :section_raw, :normalized_section,
    :sub_section, :land_no_raw, :normalized_land_no, :announced_value,
    :reg_seq, :reg_date, :reg_reason, :cause_date, :owner_name,
    :owner_id_masked, :owner_id_full, :postal_code, :address,
    :share_denom, :share_numer, :total_area_ping, :ownership_range,
    :note, :phone, :return_reason, :raw_json, :land_match_key, :owner_key,
    :row_hash, :realprice_tracking_status, :last_realprice_check_at,
    :realprice_match_count, :sys_status, :sys_judgment, :batch_id
)
ON CONFLICT(followup_key) DO UPDATE SET
    source_workbook=excluded.source_workbook,
    followup_type=excluded.followup_type,
    mail_status=excluded.mail_status,
    do_not_mail=excluded.do_not_mail,
    style_marker=excluded.style_marker,
    address_source_type=excluded.address_source_type,
    address_font_marker=excluded.address_font_marker,
    zone_type=excluded.zone_type,
    location_tag=excluded.location_tag,
    city=excluded.city,
    district=excluded.district,
    section_raw=excluded.section_raw,
    normalized_section=excluded.normalized_section,
    sub_section=excluded.sub_section,
    land_no_raw=excluded.land_no_raw,
    normalized_land_no=excluded.normalized_land_no,
    announced_value=excluded.announced_value,
    reg_seq=excluded.reg_seq,
    reg_date=excluded.reg_date,
    reg_reason=excluded.reg_reason,
    cause_date=excluded.cause_date,
    owner_name=excluded.owner_name,
    owner_id_masked=excluded.owner_id_masked,
    owner_id_full=excluded.owner_id_full,
    postal_code=excluded.postal_code,
    address=excluded.address,
    share_denom=excluded.share_denom,
    share_numer=excluded.share_numer,
    total_area_ping=excluded.total_area_ping,
    ownership_range=excluded.ownership_range,
    note=excluded.note,
    phone=excluded.phone,
    return_reason=excluded.return_reason,
    raw_json=excluded.raw_json,
    land_match_key=excluded.land_match_key,
    owner_key=excluded.owner_key,
    row_hash=excluded.row_hash,
    realprice_tracking_status=excluded.realprice_tracking_status,
    last_realprice_check_at=excluded.last_realprice_check_at,
    realprice_match_count=excluded.realprice_match_count,
    sys_status=excluded.sys_status,
    sys_judgment=excluded.sys_judgment,
    batch_id=excluded.batch_id,
    updated_at=datetime('now')
WHERE land_master_address_followups.row_hash != excluded.row_hash
   OR land_master_address_followups.mail_status != excluded.mail_status
   OR land_master_address_followups.do_not_mail != excluded.do_not_mail
"""


def clean(value) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def normalize_section(raw: str) -> str:
    s = clean(raw)
    s = re.sub(r"[\(（][^)\）]*[\)）]", "", s)
    return re.sub(r"\s+", "", s)


def normalize_land_no(raw: str) -> str:
    s = clean(raw)
    s = re.sub(r"之", "-", s)
    s = re.sub(r"[^\d\-]", "", s)
    if not s:
        return ""
    if "-" not in s and re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:]}"
    parts = s.split("-")
    try:
        main = int(parts[0]) if parts[0] else 0
        sub = int(parts[1]) if len(parts) > 1 and parts[1] else 0
        return f"{main:04d}-{sub:04d}"
    except ValueError:
        return s


def owner_key(owner_id_full: str, owner_name: str, owner_id_masked: str) -> str:
    src = clean(owner_id_full).upper() or f"{clean(owner_name)}|{clean(owner_id_masked)}"
    if not src or src == "|":
        return ""
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]


def stable_hash(parts: list[str]) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def fill_marker(cell) -> str:
    fill = cell.fill
    if not fill or fill.fill_type != "solid":
        return ""
    fg = fill.fgColor
    if fg.type == "rgb":
        return f"rgb:{fg.rgb}"
    if fg.type == "theme":
        return f"theme:{fg.theme}:tint:{fg.tint}"
    return f"{fg.type}:{fg.value}"


def is_broker_pink(cell) -> bool:
    fill = fill_marker(cell)
    return fill.startswith("theme:5:tint:0.3999")


def font_marker(cell) -> str:
    color = cell.font.color
    if not color:
        return ""
    if color.type == "rgb":
        return f"rgb:{color.rgb}"
    if color.type == "theme":
        return f"theme:{color.theme}:tint:{color.tint}"
    return f"{color.type}:{color.value}"


def address_source_from_font(cell) -> str:
    marker = font_marker(cell)
    # Excel red text is commonly FFFF0000 or indexed/theme red.
    if "FF0000" in marker or marker.startswith("indexed:10"):
        return "manual_query_unverified"
    if marker:
        return "transcript_displayed"
    return "unknown"


def header_index(ws) -> dict[str, int]:
    first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
    seen: dict[str, int] = {}
    out: dict[str, int] = {}
    for idx, value in enumerate(first, start=1):
        name = clean(value)
        if not name:
            continue
        n = seen.get(name, 0)
        seen[name] = n + 1
        out[name if n == 0 else f"{name}.{n}"] = idx
    return out


def value(row, idx: dict[str, int], *names: str) -> str:
    for name in names:
        col = idx.get(name)
        if col:
            return clean(row[col - 1].value)
    return ""


def numeric(value_text: str):
    s = clean(value_text).replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_hidden_row(path: Path, ws, row, idx: dict[str, int], batch_id: str) -> dict | None:
    source_row = row[0].row
    district = value(row, idx, "地區")
    section = value(row, idx, "資料清理後的地段", "地段")
    owner = value(row, idx, "所有權人")
    if not district or not section or not owner:
        return None

    city = value(row, idx, "縣市")
    address_cell = row[(idx.get("住址") or 22) - 1]
    broker = any(is_broker_pink(c) for c in row[:28])
    note = value(row, idx, "備註")
    if broker and "仲介" not in note:
        note = (note + "；" if note else "") + "仲介"
    land_no = normalize_land_no(value(row, idx, "統一格式的地號", "地號"))
    norm_section = normalize_section(section)
    land_match_key = "_".join(p for p in [city, district, norm_section, land_no] if p)
    owner_id_1 = value(row, idx, "統一編號")
    owner_id_2 = value(row, idx, "統一編號.1")
    rec = {
        "source_workbook": str(path),
        "source_sheet": ws.title,
        "source_row": source_row,
        "followup_type": "hidden_address",
        "mail_status": "do_not_mail_broker" if broker else "address_hidden_needs_verification",
        "do_not_mail": 1 if broker else 0,
        "style_marker": "broker_pink" if broker else fill_marker(row[0]),
        "address_source_type": address_source_from_font(address_cell),
        "address_font_marker": font_marker(address_cell),
        "zone_type": value(row, idx, "分區"),
        "location_tag": value(row, idx, "位置"),
        "city": city,
        "district": district,
        "section_raw": section,
        "normalized_section": norm_section,
        "sub_section": value(row, idx, "小段"),
        "land_no_raw": land_no,
        "normalized_land_no": land_no,
        "announced_value": numeric(value(row, idx, "公告現值")),
        "reg_seq": value(row, idx, "次序"),
        "reg_date": value(row, idx, "登記日期"),
        "reg_reason": value(row, idx, "登記原因"),
        "cause_date": value(row, idx, "發生日期"),
        "owner_name": owner,
        "owner_id_masked": owner_id_1,
        "owner_id_full": owner_id_2 if re.fullmatch(r"[A-Z]\d{9}|\d{8}", owner_id_2.upper()) else "",
        "postal_code": value(row, idx, "郵遞區號", "公式代入郵遞區號"),
        "address": value(row, idx, "住址"),
        "share_denom": numeric(value(row, idx, "分母")),
        "share_numer": numeric(value(row, idx, "分子")),
        "total_area_ping": numeric(value(row, idx, "土地總坪", "土地總坪數")),
        "ownership_range": value(row, idx, "權力範圍", "權利範圍"),
        "note": note,
        "phone": value(row, idx, "電話"),
        "return_reason": "",
        "land_match_key": land_match_key,
        "owner_key": owner_key(owner_id_2, owner, owner_id_1),
        "sys_status": "needs_address_verification",
        "sys_judgment": "粉紅底仲介，不寄信" if broker else "地址電傳隱匿/人工查址待確認",
        "realprice_tracking_status": "pending",
        "last_realprice_check_at": "",
        "realprice_match_count": 0,
        "batch_id": batch_id,
    }
    return finish_record(rec, row, idx)


def parse_returned_row(path: Path, ws, row, idx: dict[str, int], batch_id: str) -> dict | None:
    source_row = row[0].row
    district = value(row, idx, "區域", "地區")
    section = value(row, idx, "段別", "地段")
    owner = value(row, idx, "所有權人")
    if not district or not section or not owner:
        return None
    city = value(row, idx, "縣市")
    land_no = normalize_land_no(value(row, idx, "地號", "統一格式的地號"))
    norm_section = normalize_section(section)
    land_match_key = "_".join(p for p in [city, district, norm_section, land_no] if p)
    address_cell = row[(idx.get("住址") or 14) - 1]
    rec = {
        "source_workbook": str(path),
        "source_sheet": ws.title,
        "source_row": source_row,
        "followup_type": "returned_mail",
        "mail_status": "returned_needs_address_verification",
        "do_not_mail": 1,
        "style_marker": fill_marker(row[0]),
        "address_source_type": address_source_from_font(address_cell),
        "address_font_marker": font_marker(address_cell),
        "zone_type": value(row, idx, "類別"),
        "location_tag": value(row, idx, "位置"),
        "city": city,
        "district": district,
        "section_raw": section,
        "normalized_section": norm_section,
        "sub_section": "",
        "land_no_raw": land_no,
        "normalized_land_no": land_no,
        "announced_value": numeric(value(row, idx, "公告現值")),
        "reg_seq": value(row, idx, "序號", "次序"),
        "reg_date": value(row, idx, "登記日期"),
        "reg_reason": value(row, idx, "登記原因"),
        "cause_date": value(row, idx, "發生日期"),
        "owner_name": owner,
        "owner_id_masked": value(row, idx, "統一編號"),
        "owner_id_full": "",
        "postal_code": value(row, idx, "郵遞區號"),
        "address": value(row, idx, "住址"),
        "share_denom": numeric(value(row, idx, "分母")),
        "share_numer": numeric(value(row, idx, "分子")),
        "total_area_ping": numeric(value(row, idx, "土地坪數", "土地總坪數")),
        "ownership_range": value(row, idx, "權力範圍", "權利範圍"),
        "note": "退件區：寄件地址不對/搬遷/查不到人，待重新查證地址",
        "phone": "",
        "return_reason": value(row, idx, "類別"),
        "land_match_key": land_match_key,
        "owner_key": owner_key("", owner, value(row, idx, "統一編號")),
        "sys_status": "needs_address_verification",
        "sys_judgment": "退件地址待重新查證；未查證前不寄信",
        "realprice_tracking_status": "pending",
        "last_realprice_check_at": "",
        "realprice_match_count": 0,
        "batch_id": batch_id,
    }
    return finish_record(rec, row, idx)


def finish_record(rec: dict, row, idx: dict[str, int]) -> dict:
    raw = {}
    for name, col in idx.items():
        raw[name] = clean(row[col - 1].value)
    rec["raw_json"] = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    rec["followup_key"] = stable_hash([
        rec["source_sheet"],
        str(rec["source_row"]),
        rec["land_match_key"],
        rec["owner_name"],
        rec["reg_seq"],
        rec["reg_date"],
    ])
    rec["row_hash"] = stable_hash([
        rec.get("raw_json", ""),
        rec.get("mail_status", ""),
        str(rec.get("do_not_mail", "")),
        rec.get("note", ""),
        rec.get("sys_judgment", ""),
    ])
    return rec


def resolve_excel(path_arg: str) -> Path:
    if path_arg:
        path = Path(path_arg).expanduser()
        if not path.exists():
            raise SystemExit(f"找不到 Excel：{path}")
        return path
    for path in DEFAULT_EXCEL_CANDIDATES:
        if path.exists():
            return path
    raise SystemExit("找不到大總表可更新.xlsm，請用 --excel 指定路徑")


def read_records(path: Path, batch_id: str) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=False, data_only=True, keep_vba=True)
    records: list[dict] = []
    try:
        for sheet, parser in [("隱匿地址", parse_hidden_row), ("退件區", parse_returned_row)]:
            if sheet not in wb.sheetnames:
                raise SystemExit(f"Excel 缺少工作表：{sheet}")
            ws = wb[sheet]
            idx = header_index(ws)
            for row in ws.iter_rows(min_row=2):
                rec = parser(path, ws, row, idx, batch_id)
                if rec:
                    records.append(rec)
    finally:
        wb.close()
    return records


def backup_db(db_path: Path, batch_id: str) -> Path:
    backup = db_path.with_name(f"land_master_backup_address_followups_{batch_id}.db")
    shutil.copy2(db_path, backup)
    return backup


def apply_records(db_path: Path, records: list[dict]) -> None:
    with sqlite3.connect(db_path) as con:
        con.executescript(DDL)
        cols = {r[1] for r in con.execute("PRAGMA table_info(land_master_address_followups)").fetchall()}
        for name, ddl_type in {
            "realprice_tracking_status": "TEXT DEFAULT 'pending'",
            "last_realprice_check_at": "TEXT",
            "realprice_match_count": "INTEGER DEFAULT 0",
        }.items():
            if name not in cols:
                con.execute(f"ALTER TABLE land_master_address_followups ADD COLUMN {name} {ddl_type}")
        con.executemany(UPSERT_SQL, records)
        con.commit()


def summarize(records: list[dict]) -> None:
    print(f"records={len(records):,}")
    for key, counter in [
        ("source_sheet", Counter(r["source_sheet"] for r in records)),
        ("mail_status", Counter(r["mail_status"] for r in records)),
        ("address_source_type", Counter(r["address_source_type"] for r in records)),
        ("location_tag", Counter(r["location_tag"] for r in records if r.get("location_tag"))),
    ]:
        print(key)
        for value, count in counter.most_common(20):
            print(f"  {value or '—'}: {count:,}")
    print("samples")
    for r in records[:12]:
        print(
            f"  {r['source_sheet']}#{r['source_row']} {r['location_tag']} "
            f"{r['district']} {r['section_raw']} {r['land_no_raw']} "
            f"{r['owner_name']}｜{r['mail_status']}｜{r['address']}"
        )


def verify(db_path: Path, batch_id: str) -> None:
    with sqlite3.connect(db_path) as con:
        rows = con.execute(
            """
            SELECT source_sheet, mail_status, COUNT(*)
            FROM land_master_address_followups
            WHERE batch_id = ?
            GROUP BY source_sheet, mail_status
            ORDER BY source_sheet, mail_status
            """,
            (batch_id,),
        ).fetchall()
    print("verify")
    for row in rows:
        print(f"  {row[0]} | {row[1]} | {row[2]:,}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--excel", default="", help="大總表可更新.xlsm 路徑")
    ap.add_argument("--db", default=str(DB_PATH), help="land_master.db 路徑")
    ap.add_argument("--apply", action="store_true", help="正式寫入；預設只 dry-run")
    args = ap.parse_args()

    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    excel_path = resolve_excel(args.excel)
    db_path = Path(args.db).expanduser()
    records = read_records(excel_path, batch_id)
    summarize(records)
    if not args.apply:
        print("dry_run=1，未寫入 DB。正式寫入請加 --apply")
        return
    backup = backup_db(db_path, batch_id)
    print(f"backup={backup}")
    apply_records(db_path, records)
    verify(db_path, batch_id)


if __name__ == "__main__":
    main()
