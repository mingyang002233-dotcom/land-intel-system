#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Workbook validation helpers for current SQLite-first exports."""

from __future__ import annotations

from pathlib import Path


def validate_template_workbook(
    path: Path,
    required_headers: list[str],
    *,
    expected_sheet_names: list[str] | None = None,
) -> None:
    """
    Strict template check:
    - xlsx extension
    - workbook exists and contains expected sheet
    - required headers exist on first row
    """
    if path.suffix.lower() != ".xlsx":
        raise SystemExit(f"[錯誤] 非 xlsx 範本：{path}")
    if not path.exists():
        raise SystemExit(f"[錯誤] 找不到範本：{path}")

    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet_names = wb.sheetnames
        if expected_sheet_names and not any(s in sheet_names for s in expected_sheet_names):
            raise SystemExit(
                f"[錯誤] 範本工作表不符，實際：{sheet_names}，預期包含：{expected_sheet_names}"
            )
        ws = wb[expected_sheet_names[0]] if expected_sheet_names and expected_sheet_names[0] in sheet_names else wb.active
        headers = [str(c.value).strip() if c.value is not None else "" for c in ws[1]]
        missing = [h for h in required_headers if h not in headers]
        if missing:
            raise SystemExit(f"[錯誤] 範本缺必要欄位：{missing}")
    finally:
        wb.close()


def validate_report_workbook(path: Path, required_headers: list[str]) -> None:
    """Strict report check for manual-action workbooks."""
    if path.suffix.lower() != ".xlsx":
        raise SystemExit(f"[錯誤] 非 xlsx 報表：{path}")
    if not path.exists():
        raise SystemExit(f"[錯誤] 找不到報表：{path}")

    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        headers = [str(c.value).strip() if c.value is not None else "" for c in ws[1]]
        missing = [h for h in required_headers if h not in headers]
        if missing:
            raise SystemExit(f"[錯誤] 報表缺必要欄位：{missing}")
    finally:
        wb.close()
