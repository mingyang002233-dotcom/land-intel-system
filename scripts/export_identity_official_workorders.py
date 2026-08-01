#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Export official/manual verification workorders from identity candidate reviews.

Reads land_master_identity_candidates rows, usually review_status =
needs_official_check, and writes human-friendly XLSX plus CSV workorders for
the official land/tax identity check flow. This script is read-only.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.worksheet.datavalidation import DataValidation


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
OUTPUT_DIR = PROJECT_ROOT / "reports" / "identity_official_workorders"
HUMAN_OUTPUT_DIR = Path.home() / "Desktop" / "excel土地資料維護" / "output"
OFFICIAL_ENTRY_URL = "https://www.land.moi.gov.tw/chhtml/landvalue/42"
OFFICIAL_STATUS_OPTIONS = ["未查", "確認本人", "官方排除", "查無資料", "多人不確定", "暫不處理"]
NEXT_ACTION_OPTIONS = ["待查", "可匯入確認結果", "標記排除", "再查親屬/地址", "暫不處理"]


def compact_text(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def mask_id(value: str | None, show_full: bool) -> str:
    text = compact_text(value).upper()
    if show_full:
        return text
    if re.match(r"^[A-Z]\d{9}$", text):
        return f"{text[:4]}***{text[-2:]}"
    return text


def connect_ro() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{LAND_MASTER_DB}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def fetch_rows(args: argparse.Namespace) -> list[sqlite3.Row]:
    where = ["c.status = 'active'"]
    params: list[object] = []
    if args.review_status != "all":
        where.append("c.review_status = ?")
        params.append(args.review_status)
    if args.candidate_row_id:
        where.append("c.candidate_row_id = ?")
        params.append(args.candidate_row_id)
    if args.land_master_id:
        where.append("c.land_master_id = ?")
        params.append(args.land_master_id)
    params.append(args.limit)
    with connect_ro() as conn:
        return conn.execute(
            f"""
            SELECT
                c.candidate_row_id,
                c.land_master_id,
                c.review_status,
                c.candidate_name,
                c.candidate_id_full,
                c.candidate_address,
                c.match_level,
                c.score,
                c.evidence_note,
                c.reviewed_by,
                c.reviewed_at,
                c.review_note,
                m.city,
                m.district,
                m.section_raw,
                m.sub_section,
                m.land_no_raw,
                m.owner_name,
                m.owner_id_masked,
                m.owner_id_full,
                m.address AS master_address
            FROM land_master_identity_candidates c
            JOIN land_master m ON m.id = c.land_master_id
            WHERE {' AND '.join(where)}
            ORDER BY c.reviewed_at DESC, c.candidate_row_id
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()


def export_csv(rows: list[sqlite3.Row], show_full_id: bool, path: Path | None = None) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if path is None:
        suffix = "full_id" if show_full_id else "masked"
        path = OUTPUT_DIR / f"identity_official_workorders_{suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.csv"
    headers = [
        "candidate_row_id",
        "land_master_id",
        "review_status",
        "official_status",
        "official_result_note",
        "official_entry_url",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "candidate_name",
        "candidate_id_full",
        "owner_name",
        "owner_id_masked",
        "master_address",
        "candidate_address",
        "match_level",
        "score",
        "evidence_note",
        "review_note",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "candidate_row_id": row["candidate_row_id"],
                    "land_master_id": row["land_master_id"],
                    "review_status": row["review_status"],
                    "official_status": "未查",
                    "official_result_note": "",
                    "official_entry_url": OFFICIAL_ENTRY_URL,
                    "city": row["city"] or "",
                    "district": row["district"] or "",
                    "section_raw": row["section_raw"] or "",
                    "sub_section": row["sub_section"] or "",
                    "land_no_raw": row["land_no_raw"] or "",
                    "candidate_name": row["candidate_name"] or "",
                    "candidate_id_full": mask_id(row["candidate_id_full"], show_full_id),
                    "owner_name": row["owner_name"] or "",
                    "owner_id_masked": row["owner_id_masked"] or row["owner_id_full"] or "",
                    "master_address": row["master_address"] or "",
                    "candidate_address": row["candidate_address"] or "",
                    "match_level": row["match_level"] or "",
                    "score": row["score"] or "",
                    "evidence_note": row["evidence_note"] or "",
                    "review_note": row["review_note"] or "",
                }
            )
    return path


def output_path(ext: str, show_full_id: bool) -> Path:
    suffix = "full_id" if show_full_id else "masked"
    return OUTPUT_DIR / f"identity_official_workorders_{suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.{ext}"


def style_header(ws, row: int, fill: str = "1F4E78") -> None:
    header_fill = PatternFill("solid", fgColor=fill)
    thin = Side(style="thin", color="D9E2F3")
    for cell in ws[row]:
        cell.fill = header_fill
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin)


def apply_widths(ws, widths: dict[str, int]) -> None:
    for col, width in widths.items():
        ws.column_dimensions[col].width = width


def copy_to_human_output(path: Path, label: str) -> Path:
    HUMAN_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    dest = HUMAN_OUTPUT_DIR / f"{label}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    if path.resolve() != dest.resolve():
        shutil.copy2(path, dest)
    return dest


def export_xlsx(rows: list[sqlite3.Row], show_full_id: bool, path: Path | None = None) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if path is None:
        path = output_path("xlsx", show_full_id)

    wb = Workbook()
    ws = wb.active
    ws.title = "人工作業"

    ws["A1"] = "身份官方驗證工作單"
    ws["A1"].font = Font(size=16, bold=True, color="1F4E78")
    ws["A2"] = "操作順序：打開官方入口 -> 輸入土地條件與候選身分證 -> 在下拉選單填結果 -> 補備註。"
    ws["A2"].font = Font(color="666666")
    ws["A3"] = OFFICIAL_ENTRY_URL
    ws["A3"].hyperlink = OFFICIAL_ENTRY_URL
    ws["A3"].style = "Hyperlink"

    headers = [
        "作業狀態",
        "下一步",
        "官方結果備註",
        "縣市",
        "區域",
        "地段",
        "小段",
        "地號",
        "候選姓名",
        "候選身分證",
        "主清冊姓名",
        "主清冊遮罩",
        "主清冊地址",
        "候選地址",
        "證據摘要",
        "candidate_row_id",
        "land_master_id",
    ]
    start_row = 5
    for col_idx, header in enumerate(headers, 1):
        ws.cell(row=start_row, column=col_idx, value=header)
    style_header(ws, start_row)
    ws.freeze_panes = "A6"
    ws.auto_filter.ref = f"A{start_row}:Q{max(start_row, start_row + len(rows))}"

    row_idx = start_row + 1
    for row in rows:
        values = [
            "未查",
            "待查",
            "",
            row["city"] or "",
            row["district"] or "",
            row["section_raw"] or "",
            row["sub_section"] or "",
            row["land_no_raw"] or "",
            row["candidate_name"] or "",
            mask_id(row["candidate_id_full"], show_full_id),
            row["owner_name"] or "",
            row["owner_id_masked"] or row["owner_id_full"] or "",
            row["master_address"] or "",
            row["candidate_address"] or "",
            row["evidence_note"] or "",
            row["candidate_row_id"],
            row["land_master_id"],
        ]
        for col_idx, value in enumerate(values, 1):
            ws.cell(row=row_idx, column=col_idx, value=value)
        row_idx += 1

    last_row = start_row + max(len(rows), 1)
    status_dv = DataValidation(type="list", formula1=f'"{",".join(OFFICIAL_STATUS_OPTIONS)}"', allow_blank=False)
    next_dv = DataValidation(type="list", formula1=f'"{",".join(NEXT_ACTION_OPTIONS)}"', allow_blank=False)
    ws.add_data_validation(status_dv)
    ws.add_data_validation(next_dv)
    status_dv.add(f"A6:A{last_row}")
    next_dv.add(f"B6:B{last_row}")

    fills = {
        "確認本人": "C6EFCE",
        "官方排除": "FFC7CE",
        "查無資料": "FFE699",
        "多人不確定": "FCE4D6",
        "暫不處理": "D9EAD3",
    }
    for data_row in ws.iter_rows(min_row=6, max_row=last_row):
        for cell in data_row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        status = data_row[0].value
        if status in fills:
            for cell in data_row:
                cell.fill = PatternFill("solid", fgColor=fills[status])

    apply_widths(
        ws,
        {
            "A": 14,
            "B": 16,
            "C": 28,
            "D": 10,
            "E": 10,
            "F": 16,
            "G": 14,
            "H": 14,
            "I": 12,
            "J": 14,
            "K": 12,
            "L": 12,
            "M": 36,
            "N": 36,
            "O": 52,
            "P": 14,
            "Q": 14,
        },
    )
    for r in range(6, last_row + 1):
        ws.row_dimensions[r].height = 54

    guide = wb.create_sheet("填寫說明")
    guide["A1"] = "填寫說明"
    guide["A1"].font = Font(size=16, bold=True, color="1F4E78")
    guide_rows = [
        ["1", "從「人工作業」A3 點官方入口。"],
        ["2", "依工作單輸入縣市、區域、地段、小段、地號與候選身分證。"],
        ["3", "如果官方頁出現土地/權利人資料，作業狀態選「確認本人」。"],
        ["4", "如果不符、查無或多人不確定，照下拉選單選狀態，並在「官方結果備註」寫原因。"],
        ["5", "本工作單只記錄人工驗證結果；不會自動修改主清冊或補強層。"],
        ["6", "完成後再由匯入結果流程處理，不能直接手改 DB。"],
    ]
    guide.append(["步驟", "說明"])
    style_header(guide, 2, "548235")
    for row in guide_rows:
        guide.append(row)
    apply_widths(guide, {"A": 8, "B": 100})
    for row in guide.iter_rows(min_row=3, max_row=8):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    raw = wb.create_sheet("原始資料")
    raw_headers = [
        "candidate_row_id",
        "land_master_id",
        "review_status",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "candidate_name",
        "candidate_id_full",
        "owner_name",
        "owner_id_masked",
        "master_address",
        "candidate_address",
        "match_level",
        "score",
        "evidence_note",
        "review_note",
        "official_entry_url",
    ]
    raw.append(raw_headers)
    style_header(raw, 1, "666666")
    for row in rows:
        raw.append(
            [
                row["candidate_row_id"],
                row["land_master_id"],
                row["review_status"],
                row["city"] or "",
                row["district"] or "",
                row["section_raw"] or "",
                row["sub_section"] or "",
                row["land_no_raw"] or "",
                row["candidate_name"] or "",
                mask_id(row["candidate_id_full"], show_full_id),
                row["owner_name"] or "",
                row["owner_id_masked"] or row["owner_id_full"] or "",
                row["master_address"] or "",
                row["candidate_address"] or "",
                row["match_level"] or "",
                row["score"] or "",
                row["evidence_note"] or "",
                row["review_note"] or "",
                OFFICIAL_ENTRY_URL,
            ]
        )
    raw.freeze_panes = "A2"
    raw.auto_filter.ref = f"A1:S{max(1, len(rows) + 1)}"
    apply_widths(
        raw,
        {
            "A": 16,
            "B": 14,
            "C": 18,
            "D": 10,
            "E": 10,
            "F": 16,
            "G": 14,
            "H": 14,
            "I": 12,
            "J": 14,
            "K": 12,
            "L": 12,
            "M": 36,
            "N": 36,
            "O": 28,
            "P": 10,
            "Q": 60,
            "R": 50,
            "S": 48,
        },
    )
    for row in raw.iter_rows(min_row=2, max_row=max(2, len(rows) + 1)):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    wb.save(path)
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export identity official verification workorders")
    parser.add_argument("--review-status", default="needs_official_check")
    parser.add_argument("--candidate-row-id", type=int, default=0)
    parser.add_argument("--land-master-id", type=int, default=0)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--show-full-id", action="store_true", help="include full candidate ROC ID for official/manual verification")
    parser.add_argument("--output", default="")
    parser.add_argument("--csv-only", action="store_true")
    parser.add_argument("--xlsx-only", action="store_true")
    parser.add_argument("--no-human-copy", action="store_true", help="do not copy XLSX to Desktop/excel土地資料維護/output")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    rows = fetch_rows(args)
    output_arg = Path(args.output) if args.output else None
    csv_out = None
    xlsx_out = None
    human_out = None
    if not args.xlsx_only:
        csv_path = output_arg if output_arg and output_arg.suffix.lower() == ".csv" else None
        csv_out = export_csv(rows, args.show_full_id, csv_path)
    if not args.csv_only:
        xlsx_path = output_arg if output_arg and output_arg.suffix.lower() == ".xlsx" else None
        xlsx_out = export_xlsx(rows, args.show_full_id, xlsx_path)
        if not args.no_human_copy:
            human_out = copy_to_human_output(xlsx_out, "身份官方驗證工作單")
    print("官方身份驗證工作單")
    print("=" * 28)
    print(f"rows={len(rows)}")
    if csv_out:
        print(f"csv={csv_out}")
    if xlsx_out:
        print(f"xlsx={xlsx_out}")
    if human_out:
        print(f"human_xlsx={human_out}")
    print("read-only：未改 DB；工作單結果需另行人工匯入或 review。")
    if not args.show_full_id:
        print("注意：candidate_id_full 已遮罩；正式人工輸入官方頁時請加 --show-full-id 重新輸出。")


if __name__ == "__main__":
    main()
