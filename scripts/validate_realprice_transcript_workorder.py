#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate the human realprice transcript decision workbook."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook


DEFAULT_WORKBOOK = Path(
    "/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理/"
    f"實價登錄命中主清冊_電傳決策_日期修正版_{date.today():%Y%m%d}.xlsx"
)

EXPECTED_PREFIX = [
    "電傳決策",
    "人工備註",
    "主力大類",
    "細分類",
    "縣市",
    "地區",
    "地段",
    "小段",
    "登記次序",
    "地號",
    "登記日期",
    "持分",
    "持分坪數",
    "土地總坪數",
    "實價移轉坪數",
    "實價成交日期",
    "實價總價(萬)",
    "實價單價(萬/坪)",
    "所有權人",
    "身分證字號",
    "地主地址",
    "電話",
    "比對電話",
]
OFFICIAL_UI_RANK_HEADERS = [
    "電傳決策",
    "人工備註",
    "官方揭露期別",
    "行政區排行",
    "縣市",
    "地區",
    "地段",
    "地號",
    "實價成交日期",
    "實價總價(萬)",
    "實價單價(萬/坪)",
    "實價移轉坪數",
    "交易標的",
    "地段位置或門牌",
    "實價備註",
]
PENDING_DECISION = "待判斷是否調閱電傳"
MAX_REQUEST_REPRESENTATIVES_PER_LAND = 5
HEADER_ROW_HEIGHT = 30
DATA_ROW_HEIGHT = 25
EXPECTED_COLUMN_WIDTHS = {
    "電傳決策": 26,
    "人工備註": 22,
    "縣市": 12,
    "地區": 12,
    "地段": 18,
    "小段": 18,
    "登記次序": 12,
    "地號": 14,
    "實價成交日期": 13,
    "實價移轉坪數": 14,
    "實價總價(萬)": 14,
    "實價單價(萬/坪)": 14,
    "官方揭露期別": 14,
    "行政區排行": 12,
    "地段位置或門牌": 42,
    "所有權人": 16,
    "原清冊地址": 38,
    "地主地址": 38,
    "電傳地址": 38,
}


def fail(message: str) -> None:
    raise SystemExit(f"[FAIL] {message}")


def assert_dynamic_optional_column_visibility(ws, sheet_name: str, header_name: str) -> bool:
    headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
    if header_name not in headers:
        return False
    col_idx = headers.index(header_name) + 1
    has_value = any(
        str(ws.cell(row, col_idx).value or "").strip()
        for row in range(2, ws.max_row + 1)
    )
    letter = ws.cell(1, col_idx).column_letter
    hidden = bool(ws.column_dimensions[letter].hidden)
    if has_value and hidden:
        fail(f"{sheet_name} column {header_name} has values but is hidden")
    if not has_value and not hidden:
        fail(f"{sheet_name} column {header_name} is empty and should be hidden")
    return hidden


def assert_standard_dimensions(ws, sheet_name: str) -> None:
    if ws.row_dimensions[1].height != HEADER_ROW_HEIGHT:
        fail(f"{sheet_name} header row height mismatch: {ws.row_dimensions[1].height}")
    sample_last_row = min(ws.max_row, 50)
    for row in range(2, sample_last_row + 1):
        if ws.row_dimensions[row].height != DATA_ROW_HEIGHT:
            fail(f"{sheet_name} row {row} height mismatch: {ws.row_dimensions[row].height}")
    headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
    for header, expected_width in EXPECTED_COLUMN_WIDTHS.items():
        if header not in headers:
            continue
        col_idx = headers.index(header) + 1
        letter = ws.cell(1, col_idx).column_letter
        width = ws.column_dimensions[letter].width
        if width is None or abs(float(width) - expected_width) > 0.1:
            fail(f"{sheet_name} column {header} width mismatch: {width} != {expected_width}")


def validate(path: Path) -> dict[str, object]:
    if not path.exists():
        fail(f"workbook not found: {path}")

    with ZipFile(path) as archive:
        bad = archive.testzip()
        if bad:
            fail(f"corrupt zip member: {bad}")
        table_parts = [name for name in archive.namelist() if "xl/tables/" in name]
        if table_parts:
            fail(f"Excel table XML may trigger repair prompt: {table_parts}")

    wb = load_workbook(path, read_only=False, data_only=True)
    if "人工作業" not in wb.sheetnames:
        fail("missing sheet 人工作業")
    if "技術備查" not in wb.sheetnames:
        fail("missing sheet 技術備查")
    if "實價備查命中" not in wb.sheetnames:
        fail("missing sheet 實價備查命中")
    if "電腦推測已蓋地上物" not in wb.sheetnames:
        fail("missing sheet 電腦推測已蓋地上物")
    if "官方排行前20" not in wb.sheetnames:
        fail("missing sheet 官方排行前20")
    for sheet_name in ["隱匿地址", "信件退回"]:
        if sheet_name not in wb.sheetnames:
            fail(f"missing sheet {sheet_name}")

    ws = wb["人工作業"]
    tech = wb["技術備查"]
    ref = wb["實價備查命中"]
    built = wb["電腦推測已蓋地上物"]
    rank = wb["官方排行前20"]
    headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
    if headers[: len(EXPECTED_PREFIX)] != EXPECTED_PREFIX:
        fail(f"unexpected visible headers: {headers}")
    if "地籍" in headers:
        fail("visible sheet must not contain duplicate 地籍 column")
    if tech.sheet_state != "hidden":
        fail("技術備查 must be hidden")
    if ws.max_row <= 1:
        fail("visible sheet has no work rows")
    if ws["A2"].value != PENDING_DECISION:
        fail(f"A2 decision default mismatch: {ws['A2'].value!r}")
    if ws.column_dimensions["A"].width is None or ws.column_dimensions["A"].width < 20:
        fail("電傳決策 column width is too narrow")
    if ws["A2"].fill.fgColor.rgb not in {"00FFF2CC", "FFFFF2CC"}:
        fail(f"電傳決策 fill mismatch: {ws['A2'].fill.fgColor.rgb}")
    if not ws["A2"].font.bold:
        fail("電傳決策 values should be bold")
    if ws.auto_filter.ref is None:
        fail("visible sheet must have auto filter")
    if ws.tables:
        fail("visible sheet must not use Excel Table objects")
    assert_standard_dimensions(ws, "人工作業")
    visible_subsection_hidden = assert_dynamic_optional_column_visibility(ws, "人工作業", "小段")
    assert_dynamic_optional_column_visibility(ws, "人工作業", "電話")
    assert_dynamic_optional_column_visibility(ws, "人工作業", "主清冊備註")
    if not ws.column_dimensions["Z"].hidden:
        fail("人工作業 constant column 交易標的 should be hidden")

    validations = list(ws.data_validations.dataValidation)
    if len(validations) != 2:
        fail(f"expected decision/note data validations, got {len(validations)}")
    formula = validations[0].formula1 or ""
    for required in [PENDING_DECISION, "要調閱", "不調閱"]:
        if required not in formula:
            fail(f"decision dropdown missing {required}: {formula}")
    note_formula = validations[1].formula1 or ""
    if "已是最新資料" not in note_formula:
        fail(f"note dropdown missing 已是最新資料: {note_formula}")

    tech_headers = [tech.cell(1, col).value for col in range(1, tech.max_column + 1)]
    required_tech = {
        "人工作業列號",
        "主清冊ID",
        "實價ID",
        "比對鍵",
        "代表登記次序",
        "同地號命中登記次序",
        "實價原始日期",
        "交易土地筆數",
        "同地號命中地主數",
        "同地號命中主清冊ID",
        "代表人判斷",
        "調閱代表人數",
        "調閱人數上限",
        "調閱防呆",
    }
    missing_tech = sorted(required_tech - set(tech_headers))
    if missing_tech:
        fail(f"技術備查 missing columns: {missing_tech}")

    idx = {header: col + 1 for col, header in enumerate(tech_headers)}
    grouped: dict[int, dict[str, set[object]]] = {}
    request_count_by_land: dict[tuple[object, object, object, object, object], int] = {}
    for row in range(2, tech.max_row + 1):
        line_no = tech.cell(row, idx["人工作業列號"]).value
        if not line_no:
            continue
        try:
            line = int(line_no)
        except (TypeError, ValueError):
            fail(f"invalid 人工作業列號 at tech row {row}: {line_no!r}")
        land_key = (
            tech.cell(row, idx["縣市"]).value,
            tech.cell(row, idx["地區"]).value,
            tech.cell(row, idx["地段"]).value,
            tech.cell(row, idx["小段"]).value,
            tech.cell(row, idx["地號"]).value,
        )
        trade_date = tech.cell(row, idx["實價原始日期"]).value
        grouped.setdefault(line, {"land_keys": set(), "trade_dates": set()})
        grouped[line]["land_keys"].add(land_key)
        grouped[line]["trade_dates"].add(trade_date)

        representatives = tech.cell(row, idx["調閱代表人數"]).value
        limit = tech.cell(row, idx["調閱人數上限"]).value
        try:
            representatives_int = int(float(representatives or 0))
            limit_int = int(float(limit or MAX_REQUEST_REPRESENTATIVES_PER_LAND))
        except (TypeError, ValueError):
            fail(f"invalid request limit at tech row {row}: representatives={representatives!r} limit={limit!r}")
        if representatives_int > MAX_REQUEST_REPRESENTATIVES_PER_LAND or representatives_int > limit_int:
            fail(f"request representative count exceeds limit at tech row {row}")
        if line:
            request_count_by_land[land_key] = request_count_by_land.get(land_key, 0) + representatives_int

    violations = [
        line
        for line, values in grouped.items()
        if len(values["land_keys"]) != 1 or len(values["trade_dates"]) != 1
    ]
    if violations:
        fail(f"visible rows merged across different land/date keys: {violations[:10]}")

    request_violations = [
        (land_key, count)
        for land_key, count in request_count_by_land.items()
        if count > MAX_REQUEST_REPRESENTATIVES_PER_LAND
    ]
    if request_violations:
        fail(f"same land key has more than {MAX_REQUEST_REPRESENTATIVES_PER_LAND} transcript representatives: {request_violations[:10]}")

    ref_headers = [ref.cell(1, col).value for col in range(1, ref.max_column + 1)]
    assert_standard_dimensions(ref, "實價備查命中")
    expected_ref_prefix = ["電傳決策", "人工備註", "實價比對", "同批命中筆數"]
    if ref_headers[: len(expected_ref_prefix)] != expected_ref_prefix:
        fail(f"實價備查命中 headers should start with {expected_ref_prefix}: {ref_headers[:8]}")
    if ref.max_row > 1:
        if ref["A2"].value != PENDING_DECISION:
            fail(f"實價備查命中 A2 decision default mismatch: {ref['A2'].value!r}")
        if ref["C2"].value != "實價命中":
            fail(f"實價備查命中 C2 must show 實價命中: {ref['C2'].value!r}")
        if ref["A2"].fill.fgColor.rgb not in {"00FFF2CC", "FFFFF2CC"}:
            fail(f"實價備查命中 decision fill mismatch: {ref['A2'].fill.fgColor.rgb}")
        if ref.column_dimensions["A"].width is None or ref.column_dimensions["A"].width < 20:
            fail("實價備查命中 電傳決策 column width is too narrow")
        if ref.column_dimensions["B"].width is None or ref.column_dimensions["B"].width < 18:
            fail("實價備查命中 人工備註 column width is too narrow")
        for letter in ["W", "X", "Y"]:
            if not ref.column_dimensions[letter].hidden:
                fail(f"實價備查命中 technical column {letter} must be hidden")
        for letter in ["U", "Z"]:
            if not ref.column_dimensions[letter].hidden:
                fail(f"實價備查命中 constant/source column {letter} should be hidden")
        ref_validations = list(ref.data_validations.dataValidation)
        if len(ref_validations) < 2:
            fail("實價備查命中 must have decision/note dropdowns")
        ref_idx = {header: col + 1 for col, header in enumerate(ref_headers)}
        ref_keys = Counter()
        for row in range(2, ref.max_row + 1):
            if not ref.cell(row, ref_idx["電傳決策"]).value:
                continue
            key = (
                ref.cell(row, ref_idx["縣市"]).value,
                ref.cell(row, ref_idx["地區"]).value,
                ref.cell(row, ref_idx["地段"]).value,
                ref.cell(row, ref_idx["小段"]).value,
                ref.cell(row, ref_idx["地號"]).value,
                ref.cell(row, ref_idx["實價成交日期"]).value,
            )
            ref_keys[key] += 1
        duplicate_ref_keys = [key for key, count in ref_keys.items() if count > 1]
        if duplicate_ref_keys:
            fail(f"實價備查命中 has duplicate decision keys: {duplicate_ref_keys[:10]}")
    reference_subsection_hidden = assert_dynamic_optional_column_visibility(ref, "實價備查命中", "小段")

    built_expected_prefix = [
        "原人工作業列號", "推測原因", "主力大類", "細分類",
        "縣市", "地區", "地段", "小段", "地號",
    ]
    built_headers = [built.cell(1, col).value for col in range(1, built.max_column + 1)]
    assert_standard_dimensions(built, "電腦推測已蓋地上物")
    if built_headers[: len(built_expected_prefix)] != built_expected_prefix:
        fail(f"電腦推測已蓋地上物 headers should start with {built_expected_prefix}: {built_headers[:9]}")
    if built.max_row > 1:
        built_idx = {header: col + 1 for col, header in enumerate(built_headers)}
        for row in range(2, built.max_row + 1):
            reason = str(built.cell(row, built_idx["推測原因"]).value or "")
            if "建物" not in reason and "車位" not in reason and "非純土地" not in reason:
                fail(f"電腦推測已蓋地上物 row {row} missing clear built-surface reason: {reason!r}")
    built_subsection_hidden = assert_dynamic_optional_column_visibility(built, "電腦推測已蓋地上物", "小段")

    rank_headers = [rank.cell(1, col).value for col in range(1, rank.max_column + 1)]
    assert_standard_dimensions(rank, "官方排行前20")
    if rank_headers != OFFICIAL_UI_RANK_HEADERS:
        fail(f"官方排行前20 headers mismatch: {rank_headers}")
    forbidden_rank_headers = {"命中狀態", "分類", "主力大類", "細分類", "主清冊ID", "實價ID", "實價唯一鍵"}
    exposed_forbidden = sorted(forbidden_rank_headers & set(rank_headers))
    if exposed_forbidden:
        fail(f"官方排行前20 must not expose master-list labels: {exposed_forbidden}")
    if rank.max_row > 1:
        if rank["A2"].value != PENDING_DECISION:
            fail(f"官方排行前20 A2 decision default mismatch: {rank['A2'].value!r}")
        if rank["A2"].fill.fgColor.rgb not in {"00FFF2CC", "FFFFF2CC"}:
            fail(f"官方排行前20 decision fill mismatch: {rank['A2'].fill.fgColor.rgb}")
        if rank["B2"].fill.fgColor.rgb not in {"00FFF8E5", "FFFFF8E5"}:
            fail(f"官方排行前20 note fill mismatch: {rank['B2'].fill.fgColor.rgb}")
        if rank.column_dimensions["A"].width is None or rank.column_dimensions["A"].width < 20:
            fail("官方排行前20 電傳決策 column width is too narrow")
        if rank.column_dimensions["O"].width is None or rank.column_dimensions["O"].width < 30:
            fail("官方排行前20 實價備註 column width is too narrow")
        rank_validations = list(rank.data_validations.dataValidation)
        if len(rank_validations) < 2:
            fail("官方排行前20 must have decision/note dropdowns")
        rank_decision_formula = rank_validations[0].formula1 or ""
        for required in [PENDING_DECISION, "要調閱", "不調閱"]:
            if required not in rank_decision_formula:
                fail(f"官方排行前20 decision dropdown missing {required}: {rank_decision_formula}")
        rank_idx = {header: col + 1 for col, header in enumerate(rank_headers)}
        for row in range(2, rank.max_row + 1):
            if not rank.cell(row, rank_idx["官方揭露期別"]).value:
                fail(f"官方排行前20 row {row} missing 官方揭露期別")
            if not rank.cell(row, rank_idx["行政區排行"]).value:
                fail(f"官方排行前20 row {row} missing 行政區排行")
            if not rank.cell(row, rank_idx["實價成交日期"]).value:
                fail(f"官方排行前20 row {row} missing 實價成交日期")
            if not rank.cell(row, rank_idx["實價總價(萬)"]).value:
                fail(f"官方排行前20 row {row} missing 實價總價(萬)")
            target = str(rank.cell(row, rank_idx["交易標的"]).value or "").strip()
            if target != "土地":
                fail(f"官方排行前20 row {row} must be 土地 only, got {target!r}")

    address_expected_prefix = [
        "電傳決策", "人工備註", "實價成交日期", "實價移轉坪數",
        "實價總價(萬)", "實價單價(萬/坪)", "來源分頁", "來源列",
        "寄信狀態", "實價追蹤", "實價命中數", "電傳比對",
    ]
    for sheet_name in ["隱匿地址", "信件退回"]:
        addr = wb[sheet_name]
        addr_headers = [addr.cell(1, col).value for col in range(1, addr.max_column + 1)]
        assert_standard_dimensions(addr, sheet_name)
        if addr_headers[: len(address_expected_prefix)] != address_expected_prefix:
            fail(f"{sheet_name} headers should start with {address_expected_prefix}: {addr_headers[:12]}")
        if "Excel地址" in addr_headers:
            fail(f"{sheet_name} should use 原清冊地址, not Excel地址")
        if "原清冊地址" not in addr_headers:
            fail(f"{sheet_name} missing 原清冊地址 column")
        if "備註" in addr_headers:
            fail(f"{sheet_name} should use 來源備註, not generic 備註")
        if "來源備註" not in addr_headers:
            fail(f"{sheet_name} missing 來源備註 column")
        if addr.column_dimensions["A"].width is None or addr.column_dimensions["A"].width < 20:
            fail(f"{sheet_name} 電傳決策 column width is too narrow")
        if addr.column_dimensions["B"].width is None or addr.column_dimensions["B"].width < 18:
            fail(f"{sheet_name} 人工備註 column width is too narrow")
        for letter in ["C", "D", "E", "F", "I", "J", "L", "V", "Y"]:
            if addr.column_dimensions[letter].width is None or addr.column_dimensions[letter].width < 12:
                fail(f"{sheet_name} column {letter} is too narrow")
        for letter in ["G", "H", "M", "AB"]:
            if not addr.column_dimensions[letter].hidden:
                fail(f"{sheet_name} technical/source column {letter} should be hidden")
        if sheet_name == "信件退回":
            for header in ["寄信狀態", "來源備註"]:
                letter = addr.cell(1, addr_headers.index(header) + 1).column_letter
                if not addr.column_dimensions[letter].hidden:
                    fail(f"{sheet_name} constant column {header} should be hidden")
        addr_validations = list(addr.data_validations.dataValidation)
        if len(addr_validations) < 2:
            fail(f"{sheet_name} must have decision/note dropdowns")
        note_formula = addr_validations[1].formula1 or ""
        if sheet_name == "信件退回":
            if "地址待查證" in note_formula:
                fail("信件退回 人工備註 dropdown should not include 地址待查證; blank means 待查證")
            if "地址已確認" not in note_formula:
                fail("信件退回 人工備註 dropdown missing 地址已確認")
        assert_dynamic_optional_column_visibility(addr, sheet_name, "小段")
        idx_addr = {header: col + 1 for col, header in enumerate(addr_headers)}
        seen_non_match = False
        matched_rows = 0
        for row in range(2, addr.max_row + 1):
            tracking = addr.cell(row, idx_addr["實價追蹤"]).value
            if addr.cell(row, idx_addr["電傳決策"]).value != PENDING_DECISION:
                fail(f"{sheet_name} row {row} address followup must default to {PENDING_DECISION}")
            if addr.cell(row, idx_addr["電傳決策"]).fill.fgColor.rgb not in {"00FFF2CC", "FFFFF2CC"}:
                fail(f"{sheet_name} row {row} decision fill mismatch")
            if addr.cell(row, idx_addr["人工備註"]).fill.fgColor.rgb not in {"00FFF8E5", "FFFFF8E5"}:
                fail(f"{sheet_name} row {row} note fill mismatch")
            if tracking == "實價命中":
                matched_rows += 1
                if seen_non_match:
                    fail(f"{sheet_name} has 實價命中 row after non-matched rows at row {row}")
                for header in ["實價成交日期", "實價移轉坪數", "實價總價(萬)", "實價單價(萬/坪)"]:
                    if not addr.cell(row, idx_addr[header]).value:
                        fail(f"{sheet_name} row {row} missing {header} for 實價命中")
                if not addr.cell(row, idx_addr["分類"]).value:
                    fail(f"{sheet_name} row {row} missing 分類 for 實價命中")
                section_value = str(addr.cell(row, idx_addr["地段"]).value or "")
                if "(" in section_value or ")" in section_value:
                    fail(f"{sheet_name} row {row} 地段 should not include section code: {section_value}")
                data_fills = {
                    addr.cell(row, col).fill.fgColor.rgb
                    for col in range(3, addr.max_column + 1)
                    if not addr.column_dimensions[addr.cell(1, col).column_letter].hidden
                }
                if data_fills - {"00D9EAF7", "FFD9EAF7"}:
                    fail(f"{sheet_name} row {row} realprice decision data fill mismatch: {sorted(data_fills)}")
            else:
                if str(addr.cell(row, idx_addr["電傳比對"]).value or "").startswith("同地號舊電傳候選"):
                    visible_data_fills = {
                        addr.cell(row, col).fill.fgColor.rgb
                        for col in range(3, addr.max_column + 1)
                        if not addr.column_dimensions[addr.cell(1, col).column_letter].hidden
                    }
                    if visible_data_fills - {"00FCE4D6", "FFFCE4D6"}:
                        fail(f"{sheet_name} row {row} weak candidate fill mismatch: {sorted(visible_data_fills)}")
                seen_non_match = True
        if matched_rows == 0:
            fail(f"{sheet_name} should expose matched realprice rows at top")

    return {
        "path": str(path),
        "visible_rows": ws.max_row - 1,
        "visible_cols": ws.max_column,
        "tech_rows": tech.max_row - 1,
        "decision_default": ws["A2"].value,
        "grouped_visible_lines": len(grouped),
        "人工作業小段隱藏": visible_subsection_hidden,
        "實價備查命中小段隱藏": reference_subsection_hidden,
        "電腦推測已蓋地上物列數": max(0, built.max_row - 1),
        "電腦推測已蓋地上物小段隱藏": built_subsection_hidden,
        "官方排行前20列數": max(0, rank.max_row - 1),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate realprice transcript workorder workbook")
    parser.add_argument("workbook", nargs="?", type=Path, default=DEFAULT_WORKBOOK)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = validate(args.workbook)
    print("[PASS] realprice transcript workorder")
    for key, value in result.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
