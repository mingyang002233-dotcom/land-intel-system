#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Export selected land_master.db columns to an Excel view file.

This script only reads SQLite and writes a separate view workbook. It never
modifies land_master.db or 老蕭LAND_MASTER.xlsx.
"""

import argparse
import subprocess
from datetime import datetime
from pathlib import Path
from excel_entry_guard import validate_template_workbook

import update_excel_realprice as ux

BASE_DIR = Path('/Users/xiaomingyang/Desktop/excel土地資料維護')
OUTPUT_DIR = BASE_DIR / 'output'
LATEST_DIR = BASE_DIR / '最新完成版'
DEFAULT_TEMPLATE = LATEST_DIR / '老蕭LAND_MASTER.xlsx'


MENU_OPTIONS = {
    '1': ('basic', '', '基本清冊'),
    '2': ('contact', '', '聯絡資料'),
    '3': ('transcript', '', '電傳資訊'),
    '4': ('full', '', '全欄位'),
    '5': ('template', 'custom', '自選欄位'),
}


def choose_from_menu() -> tuple[str, str, str]:
    print()
    print('輸出主清冊檢視')
    print('1. 基本清冊：地籍、地主、登記、持分')
    print('2. 聯絡資料：地主、電話、地址、備註')
    print('3. 電傳資訊：完整電傳欄位視圖（權狀、公告地價、備註、來源檔案）')
    print('4. 全欄位：SQL 可輸出欄位全列出')
    print('5. 自選欄位：只輸出你指定的欄位')
    print()
    choice = input('請輸入 1-5：').strip()
    profile, columns, label = MENU_OPTIONS.get(choice, MENU_OPTIONS['1'])
    if columns == 'custom':
        print()
        print('範例：縣市,地區,地段,地號,所有權人,電話,住址,備註')
        columns = input('請輸入欄位，用逗號分隔：').strip()
        if not columns:
            profile, columns, label = MENU_OPTIONS['1']
    return profile, columns, label


def export_master_view(profile: str, columns: str, template: Path, dry_run: bool = False,
                       include_archived: bool = False, strict_template: bool = False) -> Path | None:
    if not ux.LM_DB.exists():
        raise SystemExit(f'[錯誤] 找不到主清冊 DB：{ux.LM_DB}')
    if not template.exists():
        raise SystemExit(f'[錯誤] 找不到 Excel 範本：{template}')
    if strict_template:
        validate_template_workbook(
            template,
            required_headers=['縣市', '地區', '地段', '地號'],
            expected_sheet_names=['土地主清冊'],
        )

    template_headers = ux.read_template_headers(template)
    headers = ux.resolve_master_headers(template_headers, profile, columns)
    template_dims = ux.read_col_dims(template)
    rows = ux.load_master_rows(include_archived=include_archived)

    ts = datetime.now().strftime('%Y%m%d_%H%M')
    print()
    print(f'資料來源：{ux.LM_DB}')
    if include_archived:
        print('範圍：包含 archived_* 舊徵收/重劃地段')
    else:
        print('範圍：排除 archived_* 舊徵收/重劃地段')
    print(f'輸出欄位：{len(headers)} 欄')
    print(f'資料筆數：{len(rows):,} 筆')
    print('欄位：' + '、'.join(headers))

    if dry_run:
        print('[dry-run] 不寫入檔案')
        return None

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LATEST_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f'老蕭LAND_MASTER_檢視_{ts}.xlsx'
    latest_path = LATEST_DIR / '老蕭LAND_MASTER_檢視最新版.xlsx'
    out_rows = [ux.row_for_headers(row, headers) for row in rows]
    ux.write_workbook(
        out_path,
        '土地主清冊',
        headers,
        out_rows,
        report=False,
        template_dims=template_dims,
    )
    import shutil
    shutil.copy2(out_path, latest_path)
    print()
    print(f'已輸出：{out_path}')
    print(f'最新版：{latest_path}')
    return latest_path


def main() -> int:
    parser = argparse.ArgumentParser(description='從 SQLite 輸出主清冊檢視 Excel')
    parser.add_argument('--menu', action='store_true', help='顯示互動選單')
    parser.add_argument('--profile', choices=sorted(ux.MASTER_VIEW_PROFILES.keys()), default='basic')
    parser.add_argument('--columns', default='', help='自選欄位，逗號分隔')
    parser.add_argument('--template', type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument('--open', action='store_true', help='輸出後用系統預設程式開啟')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--include-archived', action='store_true', help='包含 archived_* 舊徵收/重劃地段')
    parser.add_argument('--strict-template', action='store_true', help='嚴格檢查範本工作表與欄位')
    args = parser.parse_args()

    profile = args.profile
    columns = args.columns
    if args.menu:
        profile, columns, _ = choose_from_menu()

    out = export_master_view(profile, columns, args.template, dry_run=args.dry_run,
                             include_archived=args.include_archived, strict_template=args.strict_template)
    if out and args.open:
        subprocess.run(['open', str(out)], check=False)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
