#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a human-friendly XLSX workbook from HousePro/name-conflict CSVs."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
HEADER_FONT = Font(color="FFFFFF", bold=True)
SUMMARY_FILL = PatternFill("solid", fgColor="D9EAF7")
DETAIL_FILL = PatternFill("solid", fgColor="FFF2CC")
HIGH_RISK_FILL = PatternFill("solid", fgColor="FCE4D6")
MEDIUM_RISK_FILL = PatternFill("solid", fgColor="FFF2CC")
KEEP_FILL = PatternFill("solid", fgColor="E2F0D9")


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def append_sheet(wb: Workbook, title: str, rows: list[dict[str, str]], fields: list[str], freeze: str = "A2") -> None:
    ws = wb.create_sheet(title)
    ws.append(fields)
    for cell in ws[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        ws.append([row.get(field, "") for field in fields])
    ws.freeze_panes = freeze
    ws.auto_filter.ref = ws.dimensions
    ws.sheet_view.showGridLines = False

    for row in ws.iter_rows(min_row=2):
        status = row[0].value or ""
        fill = None
        row_values = {fields[idx]: row[idx].value for idx in range(min(len(fields), len(row)))}
        decision = row_values.get("row_decision") or ""
        if decision == "KEEP_ID_CANONICAL_NAME_MATCH":
            fill = KEEP_FILL
        elif status == "MASTER_ID_MULTI_NAME":
            fill = HIGH_RISK_FILL
        elif status:
            fill = MEDIUM_RISK_FILL
        if fill:
            for cell in row:
                cell.fill = fill
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    for idx, field in enumerate(fields, start=1):
        values = [str(field)]
        for row in rows[:300]:
            values.append(str(row.get(field, "")))
        width = min(max(max(len(v) for v in values) + 2, 10), 42)
        if field in {"reason", "address", "source_file", "note", "master_names", "usb_contact_name_counts"}:
            width = min(max(width, 24), 55)
        ws.column_dimensions[get_column_letter(idx)].width = width


def main() -> int:
    parser = argparse.ArgumentParser(description="Export name-conflict CSVs to formatted XLSX workbook.")
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--detail", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    summary_rows = read_csv(args.summary)
    detail_rows = read_csv(args.detail)

    wb = Workbook()
    default = wb.active
    wb.remove(default)

    summary_fields = [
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
    detail_fields = [
        "status",
        "recommended_name",
        "row_decision",
        "reason",
        "id_no",
        "row_id",
        "owner_name",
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
        "active_names",
        "usb_family_names",
        "usb_contact_name_counts",
    ]

    append_sheet(wb, "摘要", summary_rows, summary_fields)
    append_sheet(wb, "同身分證多姓名明細", detail_rows, detail_fields)

    readme_rows = [
        {
            "項目": "工作目的",
            "說明": "檢查主清冊完整身分證、HousePro active v2、USB full derived 的姓名衝突。",
        },
        {
            "項目": "最高優先",
            "說明": "MASTER_ID_MULTI_NAME 代表主清冊同一完整身分證掛多個地主姓名，先人工確認，不可自動補親屬或電話。",
        },
        {
            "項目": "處理原則",
            "說明": "recommended_name 只是系統建議，不是自動修正結果；正式修正需另跑 dry-run / 備份 / apply。",
        },
    ]
    append_sheet(wb, "說明", readme_rows, ["項目", "說明"])
    wb["摘要"].sheet_properties.tabColor = "5B9BD5"
    wb["同身分證多姓名明細"].sheet_properties.tabColor = "ED7D31"
    wb["說明"].sheet_properties.tabColor = "70AD47"

    args.output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(args.output)
    print(f"output={args.output}")
    print(f"summary_rows={len(summary_rows)}")
    print(f"detail_rows={len(detail_rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
