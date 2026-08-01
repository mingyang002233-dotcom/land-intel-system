#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
update_excel_realprice.py — SQLite-first MASTER 檢視 Excel 輸出

目前架構：
  1. land_master.db 是主清冊正式資料來源
  2. land_intel.db 是實價登錄市場情報來源
  3. 老蕭LAND_MASTER.xlsx 只當標題/格式範本，不再當資料來源

執行：
  python3 scripts/update_excel_realprice.py --dry-run
  python3 scripts/update_excel_realprice.py --export-master-view
  python3 scripts/update_excel_realprice.py --export-master-view --master-profile contact
  python3 scripts/update_excel_realprice.py --export-master-view --master-columns 縣市,地區,地段,地號,所有權人,電話
  python3 scripts/update_excel_realprice.py --template /path/to/template.xlsx

輸出：
  加 --export-master-view 才輸出 MASTER 檢視檔。

注意：
  不修改 land_master.db。
  不覆蓋範本 老蕭LAND_MASTER.xlsx。
  是否調閱電傳請用 export_realprice_transcript_workorder.py。
"""

import argparse
import re
import shutil
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from excel_entry_guard import validate_template_workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LM_DB = PROJECT_ROOT / 'data' / 'database' / 'land_master.db'
LI_DB = PROJECT_ROOT / 'db' / 'land_intel.db'

BASE_DIR = Path('/Users/xiaomingyang/Desktop/excel土地資料維護')
OUTPUT_DIR = BASE_DIR / 'output'
LOGS_DIR = BASE_DIR / 'logs'
LATEST_DIR = BASE_DIR / '最新完成版'
DEFAULT_TEMPLATE = LATEST_DIR / '老蕭LAND_MASTER.xlsx'

NEW_COLS = ['實價命中', '實價日期', '實價總價(萬)', '建議動作']

HEADER_TO_DB = {
    '更新日期': 'updated_at',
    '分區': 'zone_type',
    '位置': 'location_tag',
    '縣市': 'city',
    '地區': 'district',
    '地段': 'section_raw',
    '小段': 'sub_section',
    '地號': 'land_no_raw',
    '公告現值': 'announced_value',
    '次序': 'reg_seq',
    '登記日期': 'reg_date',
    '登記原因': 'reg_reason',
    '發生日期': 'cause_date',
    '所有權人': 'owner_name',
    '統一編號（遮罩）': 'owner_id_masked',
    '統一編號（完整）': 'owner_id_full',
    '郵遞區號': 'postal_code',
    '住址': 'address',
    '已售出': 'is_sold',
    '分母': 'share_denom',
    '分子': 'share_numer',
    '持分坪數': 'actual_owned_area',
    '土地總坪數': 'total_area_ping',
    '權利範圍': 'ownership_range',
    '備註': 'note',
    '電話': 'phone',
    '來源檔案': 'source_file',
    '土地標示登記原因': 'land_mark_reg_reason',
    '土地標示登記日期': 'land_mark_reg_date',
    '公告地價': 'announced_land_price',
    '公告地價年月': 'announced_land_price_ym',
    '公告現值年月': 'announced_value_ym',
    '權利範圍': 'ownership_range',
    '查詢時間': 'transcript_query_time',
    '其他登記事項': 'land_other_notes',
    '地價備註事項': 'land_value_notes',
    '地上建物建號': 'building_numbers',
    '所有權部其他登記事項': 'owner_other_notes',
    '權狀字號': 'warrant_no',
    '前次移轉現值': 'previous_transfer_value_json',
    '當期申報地價': 'declared_land_value',
    '當期申報地價年月': 'declared_land_value_ym',
}

MASTER_VIEW_PROFILES = {
    'template': None,
    'basic': [
        '縣市', '地區', '地段', '小段', '地號',
        '所有權人', '登記日期', '登記原因', '持分', '持分坪數', '土地總坪數',
    ],
    'contact': [
        '縣市', '地區', '地段', '小段', '地號',
        '所有權人', '電話', '住址', '備註',
    ],
    'transcript': [
        '縣市', '地區', '地段', '小段', '地號',
        '所有權人', '登記日期', '登記原因', '發生日期',
        '權利範圍', '土地總坪數', '公告現值', '公告地價',
        '土地標示登記原因', '土地標示登記日期', '查詢時間',
        '權狀字號', '其他登記事項', '地價備註事項', '地上建物建號',
        '所有權部其他登記事項', '前次移轉現值',
        '當期申報地價', '當期申報地價年月', '來源檔案',
    ],
    'full': None,
}

COL_WIDTHS = {
    '更新日期': 11, '分區': 8, '位置': 14, '縣市': 8, '地區': 8,
    '地段': 16, '小段': 10, '地號': 12, '公告現值': 10, '次序': 6,
    '登記日期': 12, '登記原因': 10, '發生日期': 12,
    '所有權人': 12, '統一編號（遮罩）': 14, '統一編號（完整）': 16,
    '郵遞區號': 8, '住址': 34, '已售出': 8,
    '分母': 8, '分子': 8, '持分': 10, '持分坪數': 12, '土地總坪數': 12,
    '權利範圍': 12, '備註': 30, '電話': 18, '來源檔案': 38,
    '實價命中': 9, '實價日期': 12, '實價總價(萬)': 13, '建議動作': 28,
    '土地標示登記原因': 14, '土地標示登記日期': 14, '公告地價': 10,
    '公告地價年月': 14, '公告現值年月': 14, '查詢時間': 22,
    '其他登記事項': 48, '地價備註事項': 24, '地上建物建號': 24,
    '所有權部其他登記事項': 28, '權狀字號': 20, '前次移轉現值': 40,
    '當期申報地價': 12, '當期申報地價年月': 14,
}

DATE_COLS = {'更新日期', '登記日期', '發生日期', '實價日期'}
NUM_COLS = {'公告現值', '公告地價', '當期申報地價', '實價總價(萬)', '土地總坪數', '持分坪數'}
TEXT_COLS = {'電話', '統一編號（遮罩）', '統一編號（完整）', '郵遞區號', '地號'}


def full_to_half(s: str) -> str:
    result = []
    for c in s:
        code = ord(c)
        if 0xFF01 <= code <= 0xFF5E:
            result.append(chr(code - 0xFEE0))
        elif c == '　':
            result.append(' ')
        else:
            result.append(c)
    return ''.join(result)


def norm_city(raw) -> str:
    if not raw:
        return ''
    s = str(raw).strip().replace('臺', '台')
    city_roots = ['桃園', '台北', '新北', '台中', '台南', '高雄', '基隆']
    county_roots = [
        '新竹', '嘉義', '苗栗', '彰化', '南投', '雲林', '屏東',
        '宜蘭', '花蓮', '台東', '澎湖', '金門', '連江',
    ]
    if s in city_roots:
        return s + '市'
    if s in county_roots:
        return s + '縣'
    return s


def norm_district(raw) -> str:
    if not raw:
        return ''
    s = full_to_half(str(raw).strip())
    if s and not s.endswith(('區', '鄉', '鎮', '市')):
        return s + '區'
    return s


def norm_section(raw) -> str:
    if not raw:
        return ''
    s = full_to_half(str(raw).strip())
    s = re.sub(r'\(.*?\)', '', s)
    s = re.sub(r'（.*?）', '', s)
    s = re.sub(r'\s+', '', s)
    return s


def norm_land_no(raw) -> str:
    if not raw:
        return ''
    s = full_to_half(str(raw).strip())
    s = re.sub(r'地號', '', s)
    s = re.sub(r'之', '-', s)
    s = re.sub(r'\s+', '', s)
    s = re.sub(r'[^\d\-\.]', '', s)
    if not s:
        return ''
    try:
        if '.' in s and '-' not in s:
            main, sub = s.split('.', 1)
            return f'{int(main or 0):04d}-{int(sub or 0):04d}'
        if '-' in s:
            main, sub = s.split('-', 1)
            return f'{int(main or 0):04d}-{int(sub or 0):04d}'
        if len(s) == 8:
            return f'{int(s[:4]):04d}-{int(s[4:]):04d}'
        return f'{int(s):04d}-0000'
    except ValueError:
        return ''


def parse_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    patterns = [
        (r'^(\d{2,3})年(\d{1,2})月(\d{1,2})日$', True),
        (r'^(\d{2,3})[/-](\d{1,2})[/-](\d{1,2})$', True),
        (r'^(\d{2,3})\.(\d{1,2})\.(\d{1,2})$', True),
        (r'^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$', False),
    ]
    for pattern, roc in patterns:
        m = re.match(pattern, s)
        if not m:
            continue
        year = int(m.group(1)) + 1911 if roc else int(m.group(1))
        try:
            return date(year, int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


def roc_date(value) -> str:
    d = parse_date(value)
    if not d:
        return str(value or '')
    return f'{d.year - 1911}/{d.month:02d}/{d.day:02d}'


def fmt_int(value) -> str:
    if value in (None, ''):
        return ''
    try:
        f = float(value)
        return str(int(f)) if f.is_integer() else str(value)
    except (TypeError, ValueError):
        return str(value)


def read_template_headers(path: Path) -> list[str]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    wb.close()
    headers = [str(h).strip() for h in headers if h]
    if not headers:
        raise RuntimeError(f'範本沒有標題列：{path}')
    missing = [h for h in ['縣市', '地區', '地段', '地號'] if h not in headers]
    if missing:
        raise RuntimeError(f'範本缺必要欄位：{missing}')
    return headers


def resolve_master_headers(template_headers: list[str], profile: str, columns: str) -> list[str]:
    if columns:
        headers = [c.strip() for c in columns.split(',') if c.strip()]
    elif profile == 'template':
        headers = template_headers
    elif profile == 'full':
        headers = list(HEADER_TO_DB.keys())
    else:
        headers = MASTER_VIEW_PROFILES.get(profile)
        if headers is None:
            valid = ', '.join(MASTER_VIEW_PROFILES.keys())
            raise RuntimeError(f'未知 master profile：{profile}；可用：{valid}')

    allowed = set(HEADER_TO_DB) | {'持分'}
    invalid = [h for h in headers if h not in allowed]
    if invalid:
        raise RuntimeError(f'不支援的輸出欄位：{invalid}')
    return headers


def load_master_rows(include_archived: bool = False) -> list[dict]:
    source_table = 'land_master' if include_archived else 'land_master_active'
    con = sqlite3.connect(f'file:{LM_DB}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(f"""
        SELECT *
        FROM {source_table}
        ORDER BY city, district, section_raw, land_no_raw, reg_seq, id
    """).fetchall()]
    con.close()
    return rows


def load_transactions() -> dict:
    con = sqlite3.connect(f'file:{LI_DB}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("""
        SELECT city, district, section_name, land_number,
               trade_date, total_price_wan, unique_key
        FROM land_transactions
        WHERE trade_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
          AND substr(trade_date, 6, 2) BETWEEN '01' AND '12'
          AND substr(trade_date, 9, 2) BETWEEN '01' AND '31'
          AND trade_date BETWEEN '2025-01-01' AND date('now')
          AND (target_category LIKE '%土地%' OR target_category IS NULL)
          AND land_number IS NOT NULL
          AND TRIM(land_number) != ''
        ORDER BY trade_date DESC
    """).fetchall()]
    con.close()

    idx = defaultdict(list)
    for r in rows:
        key = (
            norm_city(r.get('city')),
            norm_district(r.get('district')),
            norm_land_no(r.get('land_number')),
        )
        sec = norm_section(r.get('section_name'))
        if key[2] and sec:
            idx[key].append((sec, r))
    return idx


def find_hits(master_row: dict, tx_idx: dict) -> list[dict]:
    key = (
        norm_city(master_row.get('city')),
        norm_district(master_row.get('district')),
        norm_land_no(master_row.get('land_no_raw')),
    )
    sec = norm_section(master_row.get('section_raw'))
    if not key[2] or not sec:
        return []

    hits = []
    for tx_sec, tx in tx_idx.get(key, []):
        if sec == tx_sec or sec in tx_sec or tx_sec in sec:
            hits.append(tx)
    return hits


def build_hit_summary(hits: list[dict], is_sold: bool) -> dict:
    if not hits:
        return {}

    grouped = defaultdict(list)
    for h in hits:
        grouped[h.get('unique_key') or f"{h.get('trade_date')}|{h.get('total_price_wan')}"].append(h)

    latest_key = max(grouped, key=lambda k: grouped[k][0].get('trade_date') or '')
    batch = grouped[latest_key]
    sample = batch[0]
    land_nos = sorted({norm_land_no(h.get('land_number')) for h in batch if norm_land_no(h.get('land_number'))})

    if is_sold:
        action = '已售地主再命中，確認是否需更新資料'
    elif len(land_nos) > 1:
        action = f'同批多地號（{len(land_nos)} 筆），請確認是否有地主異動'
    else:
        action = '請確認此地號是否已有地主異動'

    price = sample.get('total_price_wan')
    try:
        price = f'{float(price):,.0f}' if price not in (None, '') else ''
    except (TypeError, ValueError):
        price = str(price or '')

    return {
        '實價命中': '是',
        '實價日期': roc_date(sample.get('trade_date')),
        '實價總價(萬)': price,
        '建議動作': action,
    }


def master_value(row: dict, header: str):
    if header == '持分':
        numer = fmt_int(row.get('share_numer'))
        denom = fmt_int(row.get('share_denom'))
        return f'{numer}/{denom}' if numer and denom else ''
    col = HEADER_TO_DB.get(header)
    if not col:
        return ''
    value = row.get(col)
    if header == '已售出':
        return '是' if value == 1 else ''
    if header in {'分母', '分子'}:
        return fmt_int(value)
    return value if value is not None else ''


def row_for_headers(row: dict, headers: list[str]) -> list:
    return [master_value(row, h) for h in headers]


def read_col_dims(path: Path) -> dict[str, tuple]:
    if not path.exists():
        return {}
    try:
        import openpyxl
        from openpyxl.utils import get_column_letter

        wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
        ws = wb.active
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        dims = {}
        for idx, header in enumerate(headers, 1):
            if not header:
                continue
            cd = ws.column_dimensions.get(get_column_letter(idx))
            if cd:
                dims[str(header)] = (cd.width, cd.hidden)
        wb.close()
        return dims
    except Exception:
        return {}


def apply_format(wb, headers: list[str], report: bool, template_dims: dict[str, tuple]):
    from openpyxl.styles import Alignment, Font, PatternFill, numbers
    from openpyxl.utils import get_column_letter

    ws = wb.active
    header_fill = PatternFill('solid', fgColor='1F4E79')
    header_font = Font(name='微軟正黑體', bold=True, color='FFFFFF', size=10)
    body_font = Font(name='微軟正黑體', size=10)
    red_fill = PatternFill('solid', fgColor='C00000')
    red_font = Font(name='微軟正黑體', bold=True, color='FFFFFF', size=10)
    yellow_fill = PatternFill('solid', fgColor='FFEB9C')

    for idx, header in enumerate(headers, 1):
        cell = ws.cell(1, idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center')
        letter = get_column_letter(idx)
        width, hidden = template_dims.get(header, (COL_WIDTHS.get(header, 12), False))
        ws.column_dimensions[letter].width = width or COL_WIDTHS.get(header, 12)
        ws.column_dimensions[letter].hidden = bool(hidden)

    if report:
        hit_idx = headers.index('實價命中') + 1 if '實價命中' in headers else None
        action_idx = headers.index('建議動作') + 1 if '建議動作' in headers else None
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                header = headers[cell.column - 1]
                cell.font = body_font
                if header in DATE_COLS:
                    cell.alignment = Alignment(horizontal='center')
                if header in NUM_COLS and cell.value not in (None, ''):
                    try:
                        cell.value = float(str(cell.value).replace(',', ''))
                        cell.number_format = '#,##0'
                    except (TypeError, ValueError):
                        pass
                if header in TEXT_COLS:
                    cell.number_format = numbers.FORMAT_TEXT
            if hit_idx:
                c = ws.cell(row[0].row, hit_idx)
                c.fill = red_fill
                c.font = red_font
            if action_idx:
                ws.cell(row[0].row, action_idx).fill = yellow_fill

    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions


def write_workbook(path: Path, sheet_name: str, headers: list[str], rows: list[list], report: bool, template_dims: dict[str, tuple]):
    import openpyxl

    wb = openpyxl.Workbook(write_only=False)
    ws = wb.active
    ws.title = sheet_name
    ws.append(headers)
    for row in rows:
        ws.append(row)
    apply_format(wb, headers, report=report, template_dims=template_dims)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()


def run(template_path: Path, dry_run: bool, export_master_view: bool,
        master_profile: str, master_columns: str, include_archived: bool = False,
        strict_template: bool = False):
    if not LM_DB.exists():
        raise SystemExit(f'[錯誤] 找不到主清冊 DB：{LM_DB}')
    if not LI_DB.exists():
        raise SystemExit(f'[錯誤] 找不到實價 DB：{LI_DB}')
    if not template_path.exists():
        raise SystemExit(f'[錯誤] 找不到 Excel 範本：{template_path}')
    if strict_template:
        validate_template_workbook(
            template_path,
            required_headers=['縣市', '地區', '地段', '地號'],
            expected_sheet_names=['土地主清冊'],
        )

    for d in [OUTPUT_DIR, LOGS_DIR, LATEST_DIR]:
        d.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime('%Y%m%d_%H%M')
    mode = 'DRY-RUN' if dry_run else '正式執行'
    log_path = LOGS_DIR / f'excel_realprice_update_{ts}.log'
    log_lines = []

    def log(msg: str):
        print(msg)
        log_lines.append(msg)

    log(f'[ {mode} ] update_excel_realprice.py')
    log(f'時間：{datetime.now().strftime("%Y-%m-%d %H:%M")}')
    log(f'主清冊 DB：{LM_DB}')
    log(f'實價 DB：{LI_DB}')
    log(f'Excel 範本：{template_path}')

    template_headers = read_template_headers(template_path)
    headers = resolve_master_headers(template_headers, master_profile, master_columns)
    template_dims = read_col_dims(template_path)
    log(f'MASTER 檢視欄位設定：profile={master_profile}' + ('，自訂欄位' if master_columns else ''))
    log('\n[載入] SQLite 主清冊 ...')
    master_rows = load_master_rows(include_archived=include_archived)
    log(f'  {len(master_rows):,} 筆')
    if include_archived:
        log('  ⚠️ 已包含 archived_* 舊徵收/重劃地段')
    else:
        log('  已排除 archived_* 舊徵收/重劃地段')

    log('\n[欄位]')
    log(f'  MASTER 檢視欄位數：{len(headers)}')

    if dry_run:
        log('\n[dry-run] 不寫入檔案。')
        log('完整清冊檢視：python3 scripts/update_excel_realprice.py --export-master-view')
        log_path.write_text('\n'.join(log_lines), encoding='utf-8')
        return

    if export_master_view:
        master_view_rows = [row_for_headers(row, headers) for row in master_rows]
        master_view_path = OUTPUT_DIR / f'老蕭LAND_MASTER_檢視_{ts}.xlsx'
        latest_master_view = LATEST_DIR / '老蕭LAND_MASTER_檢視最新版.xlsx'

        log('[輸出] MASTER 檢視檔 ...')
        write_workbook(master_view_path, '土地主清冊', headers, master_view_rows, report=False, template_dims=template_dims)
        shutil.copy2(master_view_path, latest_master_view)
        log(f'  {master_view_path}')
        log(f'  {latest_master_view}')
    else:
        log('[略過] 未指定 --export-master-view；本腳本不再輸出舊實價報表。')

    log('\n完成：範本未修改，SQLite 未修改。')
    log_path.write_text('\n'.join(log_lines), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description='SQLite-first 實價登錄比對 Excel 輸出')
    parser.add_argument('--dry-run', action='store_true', help='只統計，不寫檔')
    parser.add_argument('--export-master-view', action='store_true', help='額外輸出完整 MASTER 檢視檔')
    parser.add_argument(
        '--master-profile',
        choices=sorted(MASTER_VIEW_PROFILES.keys()),
        default='template',
        help='MASTER 檢視檔欄位組：template/basic/contact/transcript/full',
    )
    parser.add_argument(
        '--master-columns',
        default='',
        help='自訂 MASTER 檢視欄位，逗號分隔；會覆蓋 --master-profile',
    )
    parser.add_argument('--template', type=Path, default=DEFAULT_TEMPLATE, help='Excel 標題/格式範本')
    parser.add_argument('--input', type=Path, help='相容舊參數；等同 --template')
    parser.add_argument('--include-archived', action='store_true', help='包含 archived_* 舊徵收/重劃地段')
    parser.add_argument('--strict-template', action='store_true', help='嚴格檢查範本工作表與欄位')
    args = parser.parse_args()

    template = args.input or args.template
    run(
        template,
        args.dry_run,
        args.export_master_view,
        args.master_profile,
        args.master_columns,
        args.include_archived,
        args.strict_template,
    )


if __name__ == '__main__':
    main()
