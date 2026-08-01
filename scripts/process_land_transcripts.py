#!/usr/bin/env python3
"""
process_land_transcripts.py  v5.2
電傳 YAML → 解析 → 更新 SQLite land_master.db

用法：
  python3 scripts/process_land_transcripts.py             # 正式執行
  python3 scripts/process_land_transcripts.py --dry-run   # 只解析，不寫入，不移動檔案

資料夾：
  電傳解析/     ← download_watcher 自動搬入（inbox），也可手動放入 .yaml / .yaml.txt
  電傳已完成/   ← 成功後移入
  電傳錯誤/     ← 解析失敗移入
  電傳待解析/   ← 已廢棄（deprecated），請改用電傳解析/

YAML 格式（最小範例）：
  縣市: 新北市
  地區: 林口區
  地段: 力行段
  地號: "595"
  所有人:
    - 姓名: 王大明
      統一編號遮罩: H122*****1
      統一編號完整: H122345671
      登記次序: "0001"
      登記日期: "114/05/28"
      登記原因: 買賣
      原因發生日期: "114/05/20"
      分子: "1"
      分母: "1"
      地址: 新北市林口區文化一路100號
  公告現值: 12000
  土地面積坪: 638.384
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH      = PROJECT_ROOT / 'data' / 'database' / 'land_master.db'

INBOX_DIR    = PROJECT_ROOT / '電傳解析'
DONE_DIR     = Path('/Users/xiaomingyang/Desktop/excel土地資料維護/電傳已完成')
ERROR_DIR    = Path('/Users/xiaomingyang/Desktop/excel土地資料維護/電傳錯誤')

# ── 共有人名單差異比對 ──────────────────────────────────────────────────────────

def _id_value(rec: dict) -> str:
    """取 ID 純值（不含欄位前綴），用於跨欄比對。優先：完整 > 遮罩。"""
    full = str(rec.get('owner_id_full') or '').strip().upper()
    if full and full not in ('', 'NONE'):
        return full
    masked = str(rec.get('owner_id_masked') or '').strip().upper()
    if masked and masked not in ('', 'NONE'):
        return masked
    return ''


def _owner_id(rec: dict) -> str:
    """
    產生比對 key。
    規則：兩邊只要 ID 純值相同即配對（不分完整/遮罩欄），ID 都空才退回姓名。
    """
    val = _id_value(rec)
    if val:
        return f'ID:{val}'
    name = str(rec.get('owner_name') or '').strip()
    return f'NAME:{name}'


def _share_str(rec: dict) -> str:
    def clean(v) -> str:
        s = str(v or '').strip()
        return s[:-2] if s.endswith('.0') else s

    n = clean(rec.get('share_numer'))
    d = clean(rec.get('share_denom'))
    if n and d:
        return f'{n}/{d}'
    return ''


def _share_fraction(rec: dict) -> Fraction | None:
    n = str(rec.get('share_numer') or '').strip()
    d = str(rec.get('share_denom') or '').strip()
    if not n or not d:
        return None
    try:
        numerator = Fraction(n)
        denominator = Fraction(d)
        if denominator == 0:
            return None
        return numerator / denominator
    except Exception:
        return None


def _owner_id_quality(rec: dict) -> str:
    full = str(rec.get('owner_id_full') or '').strip()
    masked = str(rec.get('owner_id_masked') or '').strip()
    if full:
        return '完整身分證'
    if masked:
        return '遮罩身分證'
    return '姓名'


def _is_blank(v) -> bool:
    return v is None or str(v).strip() == ''


def _masked_id_quality(v) -> int:
    """
    身分證遮罩品質分數。
    foundi/電傳常見格式如 H220*****6；舊 Excel 可能只有 H2206。
    分數只作比對輔助，不作身份驗證；補空白流程不得升級/覆蓋既有遮罩。
    """
    s = str(v or '').strip().upper()
    if not s:
        return 0
    if re.match(r'^[A-Z][12]\d{2}\*+\d$', s):
        return 3
    if '*' in s:
        return 2
    return 1


def _masked_id_compatible(a, b) -> bool:
    """遮罩 ID 相容：只比對雙方都有露出的字元。"""
    sa = str(a or '').strip().upper()
    sb = str(b or '').strip().upper()
    if not sa or not sb:
        return False
    max_len = max(len(sa), len(sb))
    sa = sa.ljust(max_len, '*')
    sb = sb.ljust(max_len, '*')
    compared = 0
    for ca, cb in zip(sa, sb):
        if ca == '*' or cb == '*':
            continue
        compared += 1
        if ca != cb:
            return False
    return compared >= 3


def _owner_list_guard(new_recs: list[dict], old_recs: list[dict]) -> tuple[bool, str]:
    """
    寫入主清冊狀態前的共有人完整性檢查。
    回傳 (allow_mutation, reason)。False 時只補 SQLite 事件，不標售、不更新 Excel。
    """
    if not new_recs:
        return False, '電傳沒有共有人名單'

    ids = [_owner_id(r) for r in new_recs]
    if any(i in ('NAME:', 'ID:') for i in ids):
        return False, '電傳共有人缺少姓名/身分識別'
    if len(ids) != len(set(ids)):
        return False, '電傳共有人身分識別重複，可能非完整名單'

    missing_share = [r for r in new_recs if _share_fraction(r) is None]
    if missing_share:
        names = '、'.join((r.get('owner_name') or '未命名') for r in missing_share[:3])
        return False, f'電傳持分不完整：{names}'

    share_sum = sum((_share_fraction(r) or Fraction(0)) for r in new_recs)
    if share_sum != 1:
        return False, f'電傳持分合計={share_sum}，非完整所有權 1/1'

    if not old_recs:
        return True, '新地號，電傳共有人與持分完整'

    weak_ids = [r for r in new_recs if _owner_id_quality(r) == '姓名']
    diff = diff_owners(new_recs, old_recs)
    if diff['disappeared'] and weak_ids and len(old_recs) > 1:
        return False, '多共有人案且電傳缺少身分證/遮罩，避免誤標消失地主已售'

    return True, (
        f'共有人檢查通過：舊{len(old_recs)}人 / 新{len(new_recs)}人，'
        f'新增{len(diff["added"])}、消失{len(diff["disappeared"])}、持分異動{len(diff["share_changed"])}'
    )


def diff_owners(new_recs: list[dict], old_recs: list[dict]) -> dict:
    """
    共有人名單差異比對（名單 diff，不是整筆地號 sold）。
    new_recs : 電傳中的所有人列表
    old_recs : 同地號現有地主列表

    回傳：
      disappeared  : list[old_rec]    舊有新無 → 標已售出
      added        : list[new_rec]    新有舊無 → 插入新列
      unchanged    : list[(old, new)] 兩邊皆有，持分相同
      share_changed: list[(old, new)] 兩邊皆有，持分不同 → 備註持分異動
    """
    new_by_id = {_owner_id(r): r for r in new_recs}
    old_by_id = {_owner_id(r): r for r in old_recs}

    new_ids = set(new_by_id)
    old_ids = set(old_by_id)

    disappeared   = [old_by_id[i] for i in old_ids - new_ids]
    added         = [new_by_id[i] for i in new_ids - old_ids]
    unchanged     = []
    share_changed = []

    for i in old_ids & new_ids:
        old_r = old_by_id[i]
        new_r = new_by_id[i]
        if _share_str(old_r) and _share_str(new_r) and _share_str(old_r) != _share_str(new_r):
            share_changed.append((old_r, new_r))
        else:
            unchanged.append((old_r, new_r))

    return {
        'disappeared':   disappeared,
        'added':         added,
        'unchanged':     unchanged,
        'share_changed': share_changed,
    }


# ── 與 import_land_master.py 保持完全一致的 key 函數 ─────────────────────────

def _compute_sold_mark_permission(records: list[dict], cur) -> dict:
    """
    判斷每個地號是否允許「標記消失地主已售出」及「寫入 Excel 最新狀態」。

    規則：
      - DB 無此地號（全新）        → allow_sold_mark=True  （新地號，直接通過）
      - yaml_latest > db_latest   → allow_sold_mark=True  （新電傳，允許更新）
      - yaml_latest == db_latest  → allow_sold_mark=False （同日不同事件，只補 SQLite）
      - yaml_latest < db_latest   → allow_sold_mark=False （舊電傳，只補 SQLite 歷史）
      - yaml_latest 無法解析      → allow_sold_mark=True  （無日期，寧放不擋）

    回傳 dict[land_match_key] = {
        'allow_sold_mark': bool,
        'reason': str,        -- 供 log / 顯示用
        'yaml_date': str,
        'db_date':   str,
        'section_raw': str,
        'land_no_raw': str,
    }
    """
    from collections import defaultdict
    by_land: dict[str, list[dict]] = defaultdict(list)
    for rec in records:
        by_land[rec['land_match_key']].append(rec)

    result = {}
    for lmk, recs in by_land.items():
        sample = recs[0]

        # 電傳中此地號最新登記日期
        yaml_dates = [_parse_roc_date(r.get('reg_date') or '') for r in recs]
        yaml_dates = [d for d in yaml_dates if d]
        yaml_best  = max(yaml_dates) if yaml_dates else None

        # DB 現有 is_sold=0 記錄的最新登記日期
        rows = cur.execute(
            """SELECT reg_date, owner_name, owner_id_masked, owner_id_full,
                      share_numer, share_denom
               FROM land_master
               WHERE land_match_key=? AND is_sold=0
               LIMIT 200""",
            (lmk,)
        ).fetchall()
        db_count  = len(rows)
        old_recs = [
            {
                'reg_date': r[0],
                'owner_name': r[1],
                'owner_id_masked': r[2],
                'owner_id_full': r[3],
                'share_numer': str(r[4] or ''),
                'share_denom': str(r[5] or ''),
            }
            for r in rows
        ]
        db_dates  = [_parse_roc_date(r['reg_date']) for r in old_recs if r.get('reg_date')]
        db_dates  = [d for d in db_dates if d]
        db_best   = max(db_dates) if db_dates else None

        if db_count == 0:
            guard_ok, guard_reason = _owner_list_guard(recs, [])
            allow      = guard_ok
            reason     = f'新地號（DB無資料）；{guard_reason}'
            sys_status = '正常' if guard_ok else '待人工確認'
            sys_note   = '新地號首次匯入' if guard_ok else f'共有人檢查未通過：{guard_reason}'
        elif yaml_best is None:
            allow      = True
            reason     = '電傳無登記日期，寧放不擋'
            sys_status = '待人工確認'
            sys_note   = '電傳缺少登記日期，系統無法比對新舊，請人工確認'
        elif db_best is None:
            guard_ok, guard_reason = _owner_list_guard(recs, old_recs)
            allow      = guard_ok
            reason     = f'DB既有資料缺登記日期，電傳有日期 {yaml_best}；{guard_reason}'
            sys_status = '正常' if guard_ok else '待人工確認'
            sys_note   = 'DB原缺登記日期，依本次完整電傳更新主清冊狀態' if guard_ok else f'DB原缺登記日期，但共有人檢查未通過：{guard_reason}'
        elif yaml_best > db_best:
            guard_ok, guard_reason = _owner_list_guard(recs, old_recs)
            allow      = guard_ok
            reason     = f'新電傳 {yaml_best} > DB最新 {db_best}；{guard_reason}'
            sys_status = '正常' if guard_ok else '待人工確認'
            sys_note   = '' if guard_ok else f'共有人檢查未通過：{guard_reason}'
        elif yaml_best == db_best:
            allow      = False
            reason     = f'同日事件 {yaml_best}，不標已售'
            sys_status = '待人工確認'
            sys_note   = f'同日事件（{yaml_best}），未標已售，請人工確認是否完整名單'
        else:
            allow      = False
            reason     = f'舊電傳 {yaml_best} < DB最新 {db_best}，只補SQLite歷史'
            sys_status = '舊電傳補歷史'
            sys_note   = f'系統已有較新登記事件(DB最新:{db_best})，本次僅補歷史，未標已售'

        result[lmk] = {
            'allow_sold_mark': allow,
            'reason':          reason,
            'sys_status':      sys_status,
            'sys_note':        sys_note,
            'yaml_date':       yaml_best or '（無日期）',
            'db_date':         db_best   or '（無資料）',
            'section_raw':     sample.get('section_raw', ''),
            'land_no_raw':     sample.get('land_no_raw', ''),
        }
    return result


def normalize_section(raw):
    if not raw: return ''
    s = str(raw).strip()
    s = re.sub(r'[\(（][^)\）]*[\)）]', '', s)
    return re.sub(r'\s+', '', s)


def normalize_land_no(raw):
    if not raw: return ''
    s = str(raw).strip()
    s = re.sub(r'之', '-', s)
    s = re.sub(r'[^\d\-]', '', s)
    if not s: return ''
    parts = s.split('-')
    try:
        main = int(parts[0]) if parts[0] else 0
        sub  = int(parts[1]) if len(parts) > 1 and parts[1] else 0
        return f'{main:04d}-{sub:04d}'
    except ValueError:
        return s


def make_land_match_key(city, district, norm_sec, norm_no):
    return '_'.join(s.strip() for s in [city, district, norm_sec, norm_no] if s.strip())


def make_owner_key(owner_id_full, owner_name, owner_id_masked):
    if owner_id_full and str(owner_id_full).strip():
        src = str(owner_id_full).strip().upper()
    else:
        name   = (owner_name   or '').strip()
        masked = (owner_id_masked or '').strip()
        src    = f'{name}|{masked}'
    if not src or src == '|': return ''
    return hashlib.sha256(src.encode()).hexdigest()[:16]


def make_event_key(rec):
    parts = [
        rec.get('land_match_key') or '',
        rec.get('owner_key')      or '',
        str(rec.get('reg_seq')    or ''),
        str(rec.get('reg_date')   or ''),
        str(rec.get('reg_reason') or ''),
        str(rec.get('share_numer') or ''),
        str(rec.get('share_denom') or ''),
    ]
    if not any(parts[:2]): return ''
    raw = '|'.join(parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def calc_actual_area(total, numer, denom):
    try:
        t, n, d = float(total), float(numer), float(denom)
        return round(t * n / d, 4) if d else None
    except (TypeError, ValueError):
        return None


# ── YAML 解析 ────────────────────────────────────────────────────────────────

class ParseError(Exception):
    pass


# ── 地政謄本原始格式解析用工具 ────────────────────────────────────────────────

_CITY_PAT_RAW = re.compile(
    r'(台北市|臺北市|新北市|桃園市|台中市|臺中市|台南市|臺南市|高雄市|'
    r'基隆市|新竹市|嘉義市|苗栗縣|彰化縣|南投縣|雲林縣|屏東縣|宜蘭縣|'
    r'花蓮縣|台東縣|臺東縣|澎湖縣|金門縣|連江縣|新竹縣|嘉義縣)'
)
_DIST_PAT_RAW = re.compile(r'([^\s]+?(?:區|鄉|鎮|市))')
_LAND_NO_PAT  = re.compile(r'(\d{4}-\d{4})')


def _parse_land_id_str(s: str) -> tuple:
    """'桃園市桃園區國際段0174-0006地號' → (city, district, section, sub_section, land_no)"""
    s = str(s).strip().replace('臺', '台')
    s = re.sub(r'地號.*$', '', s).strip()

    city_m = _CITY_PAT_RAW.search(s)
    if not city_m:
        return '', '', '', '', ''
    city = city_m.group(1)
    rest = s[city_m.end():].strip()

    dist_m = _DIST_PAT_RAW.match(rest)
    if not dist_m:
        return city, '', '', '', ''
    district = dist_m.group(1)
    rest = rest[dist_m.end():].strip()

    lno_m = _LAND_NO_PAT.search(rest)
    if not lno_m:
        return city, district, rest.strip(), '', ''
    land_no = lno_m.group(1)
    sec_part = rest[:lno_m.start()].strip()

    # 若地段名含小段，例如「國際段一小段」→ section=國際段, sub=一小段
    sub_m = re.search(r'^(.+?段)(.+小段)$', sec_part)
    if sub_m:
        section, sub_section = sub_m.group(1), sub_m.group(2)
    else:
        section, sub_section = sec_part, ''
    return city, district, section, sub_section, land_no


def _parse_roc_date(s) -> str:
    """民國115年03月27日 → 115/03/27"""
    if not s:
        return ''
    s = str(s).strip()
    m = re.match(r'(?:民國)?(\d+)年(\d+)月(\d+)日', s)
    if m:
        return f'{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}'
    return s


def _parse_fraction(s) -> tuple:
    """'100分之28' → ('28', '100')  (numer, denom)"""
    if not s:
        return '', ''
    text = str(s).strip()
    text = text.translate(str.maketrans('０１２３４５６７８９', '0123456789'))
    if text in ('全', '全部'):
        return '1', '1'
    text = text.replace('全部', '')
    m = re.search(r'(\d+)\s*分之\s*(\d+)', text)
    if m:
        return m.group(2), m.group(1)
    return '', ''


def _parse_numeric_value(s) -> 'float | None':
    """'13,100 元/平方公尺' → 13100.0"""
    if not s:
        return None
    try:
        return float(re.search(r'\d+(?:\.\d+)?', str(s).replace(',', '')).group())
    except (AttributeError, ValueError):
        return None


def _blank_to_none(v):
    if v is None:
        return None
    if isinstance(v, list):
        cleaned = [str(x).strip() for x in v if str(x).strip() not in ('', '(空白)', '（空白）')]
        return json.dumps(cleaned, ensure_ascii=False) if cleaned else None
    s = str(v).strip()
    if s in ('', '(空白)', '（空白）'):
        return None
    return s


def _sqm_to_ping(s) -> 'float | None':
    """'420.01平方公尺' → 127.0605 坪"""
    val = _parse_numeric_value(s)
    return round(val / 3.30579, 4) if val else None


def parse_raw_registry(data: dict) -> list[dict]:
    """
    解析地政謄本原始 YAML 格式。
    結構：土地標示部（dict）+ 土地所有權部（list）
    """
    biao     = data.get('土地標示部')
    own_list = data.get('土地所有權部')

    if not isinstance(biao, dict):
        raise ParseError('地政謄本格式：缺少 土地標示部（dict）')
    if not isinstance(own_list, list) or len(own_list) == 0:
        raise ParseError('地政謄本格式：缺少 土地所有權部（list），或為空')

    land_id_str = str(biao.get('地號') or '').strip()
    city, district, section, sub_section, land_no = _parse_land_id_str(land_id_str)

    if not city or not district or not section or not land_no:
        raise ParseError(
            f'地政謄本格式：無法從地號字串解析地籍資訊：「{land_id_str}」'
            f'（縣市={city!r}, 地區={district!r}, 地段={section!r}, 地號={land_no!r}）'
        )

    ann_val        = _parse_numeric_value(biao.get('公告土地現值'))
    total_area_ping = _sqm_to_ping(biao.get('面積'))
    land_reg_reason = str(biao.get('登記原因') or '').strip()
    land_reg_date = _parse_roc_date(biao.get('登記日期'))
    query_time_parts = str(biao.get('查詢時間') or '').split()
    query_time = _parse_roc_date(query_time_parts[0]) if query_time_parts else ''

    norm_sec = normalize_section(section)
    norm_no  = normalize_land_no(land_no)
    lmk      = make_land_match_key(city, district, norm_sec, norm_no)

    records = []
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    for idx, owner_data in enumerate(own_list):
        if not isinstance(owner_data, dict):
            raise ParseError(f'土地所有權部[{idx}] 不是 dict：{owner_data!r}')

        name       = str(owner_data.get('所有權人') or '').strip()
        masked     = str(owner_data.get('統一編號') or '').strip()
        reg_seq    = str(owner_data.get('登記次序') or '').strip()
        reg_date   = _parse_roc_date(owner_data.get('登記日期'))
        reg_reason = str(owner_data.get('登記原因') or '').strip()
        cause_date = _parse_roc_date(owner_data.get('原因發生日期'))
        warrant_no = str(owner_data.get('權狀字號') or '').strip()
        declared_land_value = _parse_numeric_value(owner_data.get('當期申報地價'))

        addr_raw   = str(owner_data.get('地址') or '').strip()
        address    = '' if addr_raw in ('(圖)', '（圖）') else addr_raw

        share_str  = str(owner_data.get('權利範圍') or '').strip()
        numer, denom = _parse_fraction(share_str)

        if not name:
            raise ParseError(f'土地所有權部[{idx}] 缺少所有權人姓名')

        # 唯一 key：登記次序優先，退而權狀字號
        owner_key = make_owner_key(None, name, masked or None)
        actual    = calc_actual_area(total_area_ping, numer, denom)

        rec = {
            'city':               city,
            'district':           district,
            'section_raw':        section,
            'sub_section':        sub_section,
            'land_no_raw':        land_no,
            'announced_value':    ann_val,
            'total_area_ping':    total_area_ping,
            'reg_seq':            reg_seq or None,
            'reg_date':           reg_date or None,
            'cause_date':         cause_date or None,
            'reg_reason':         reg_reason or None,
            'owner_name':         name,
            'owner_id_masked':    masked or None,
            'owner_id_full':      None,
            'postal_code':        None,
            'address':            address or None,
            'phone':              None,
            'share_numer':        numer or None,
            'share_denom':        denom or None,
            'ownership_range':     share_str or None,
            'note':               None,
            'warrant_no':         warrant_no or None,
            'land_use_zone':       _blank_to_none(biao.get('使用分區')),
            'land_use_category':   _blank_to_none(biao.get('使用地類別')),
            'announced_land_price': _parse_numeric_value(biao.get('公告地價')),
            'announced_land_price_ym': _blank_to_none(biao.get('公告地價年月')),
            'announced_value_ym':  _blank_to_none(biao.get('公告現值年月')),
            'land_mark_reg_reason': land_reg_reason or None,
            'land_mark_reg_date':  land_reg_date or None,
            'transcript_query_time': _blank_to_none(biao.get('查詢時間')),
            'land_other_notes':    _blank_to_none(biao.get('其他登記事項')),
            'land_value_notes':    _blank_to_none(biao.get('地價備註事項')),
            'building_numbers':    _blank_to_none(biao.get('地上建物建號')),
            'owner_other_notes':   _blank_to_none(owner_data.get('其他登記事項')),
            'previous_transfer_value_json': json.dumps(owner_data.get('前次移轉現值或原規定地價'), ensure_ascii=False) if owner_data.get('前次移轉現值或原規定地價') else None,
            'declared_land_value': declared_land_value,
            'declared_land_value_ym': _blank_to_none(owner_data.get('當期申報地價年月')),
            'source_file':         None,
            'normalized_section': norm_sec,
            'normalized_land_no': norm_no,
            'land_match_key':     lmk,
            'owner_key':          owner_key,
            'actual_owned_area':  actual,
            'updated_at':         now_str,
            'imported_at':        now_str,
        }
        rec['event_key'] = make_event_key(rec)
        records.append(rec)

    return records


def parse_transcript(path: Path) -> list[dict]:
    """
    解析一份電傳 YAML，回傳 list of record dict（每位所有人一筆）。
    若格式錯誤 raise ParseError。
    """
    try:
        text = path.read_text(encoding='utf-8')
        data = yaml.safe_load(text)
    except Exception as e:
        raise ParseError(f'YAML 讀取失敗：{e}')

    if not isinstance(data, dict):
        raise ParseError('YAML 根層級必須是 dict')

    # 偵測格式：地政謄本原始格式（土地標示部 / 土地所有權部）
    if '土地標示部' in data or '土地所有權部' in data:
        return parse_raw_registry(data)

    # 標準整理格式（縣市、地區、地段、地號、所有人）
    city      = str(data.get('縣市') or '').strip()
    district  = str(data.get('地區') or '').strip()
    sec_raw   = str(data.get('地段') or '').strip()
    no_raw    = str(data.get('地號') or '').strip()
    ann_val   = data.get('公告現值')
    total_area= data.get('土地面積坪')

    if not city or not district or not sec_raw or not no_raw:
        raise ParseError(f'缺少必要欄位（縣市/地區/地段/地號）：{dict(縣市=city,地區=district,地段=sec_raw,地號=no_raw)}')

    owners = data.get('所有人') or []
    if not isinstance(owners, list) or len(owners) == 0:
        raise ParseError('所有人 欄位必須為非空 list')

    norm_sec = normalize_section(sec_raw)
    norm_no  = normalize_land_no(no_raw)
    lmk      = make_land_match_key(city, district, norm_sec, norm_no)

    records = []
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    for owner_data in owners:
        if not isinstance(owner_data, dict):
            raise ParseError(f'所有人 項目格式錯誤：{owner_data!r}')

        name        = str(owner_data.get('姓名') or '').strip()
        masked      = str(owner_data.get('統一編號遮罩') or '').strip()
        full_id     = str(owner_data.get('統一編號完整') or '').strip()
        reg_seq     = str(owner_data.get('登記次序') or '').strip()
        reg_date    = str(owner_data.get('登記日期') or '').strip()
        reg_reason  = str(owner_data.get('登記原因') or '').strip()
        cause_date  = str(owner_data.get('原因發生日期') or '').strip()
        share_numer = str(owner_data.get('分子') or '').strip()
        share_denom = str(owner_data.get('分母') or '').strip()
        address     = str(owner_data.get('地址') or '').strip()
        postal      = str(owner_data.get('郵遞區號') or '').strip()
        phone       = str(owner_data.get('電話') or '').strip()
        note        = str(owner_data.get('備註') or '').strip()

        if not name:
            raise ParseError(f'所有人缺少姓名：{owner_data!r}')

        owner_key = make_owner_key(full_id or None, name, masked or None)
        actual    = calc_actual_area(total_area, share_numer, share_denom)

        rec = {
            # 地籍
            'city':              city,
            'district':          district,
            'section_raw':       sec_raw,
            'land_no_raw':       no_raw,
            'announced_value':   ann_val,
            'total_area_ping':   total_area,
            # 登記事件
            'reg_seq':           reg_seq or None,
            'reg_date':          reg_date or None,
            'cause_date':        cause_date or None,
            'reg_reason':        reg_reason or None,
            # 所有人
            'owner_name':        name,
            'owner_id_masked':   masked or None,
            'owner_id_full':     full_id or None,
            'postal_code':       postal or None,
            'address':           address or None,
            'phone':             phone or None,
            'share_numer':       share_numer or None,
            'share_denom':       share_denom or None,
            'ownership_range':    f'{share_numer}/{share_denom}' if share_numer and share_denom else None,
            'note':              note or None,
            'warrant_no':         str(owner_data.get('權狀字號') or '').strip() or None,
            'land_use_zone':      None,
            'land_use_category':  None,
            'announced_land_price': None,
            'announced_land_price_ym': None,
            'announced_value_ym': None,
            'land_mark_reg_reason': None,
            'land_mark_reg_date': None,
            'transcript_query_time': None,
            'land_other_notes':   None,
            'land_value_notes':   None,
            'building_numbers':   None,
            'owner_other_notes':  None,
            'previous_transfer_value_json': None,
            'declared_land_value': None,
            'declared_land_value_ym': None,
            'source_file':        None,
            # Python 生成
            'normalized_section': norm_sec,
            'normalized_land_no': norm_no,
            'land_match_key':    lmk,
            'owner_key':         owner_key,
            'actual_owned_area': actual,
            # 系統
            'updated_at':        now_str,
            'imported_at':       now_str,
        }
        rec['event_key'] = make_event_key(rec)
        records.append(rec)

    return records


# ── SQLite DDL（log 表）────────────────────────────────────────────────────

DDL_LOG = """
CREATE TABLE IF NOT EXISTS transcript_import_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT,
    event_key   TEXT,
    owner_name  TEXT,
    land_key    TEXT,
    reg_reason  TEXT,
    status      TEXT,       -- inserted / skipped / sold_marked / error
    error_msg   TEXT,
    created_at  TEXT DEFAULT (datetime('now'))
);
"""

TRANSCRIPT_EXTRA_COLUMNS = {
    'source_file': 'TEXT',
    'land_use_zone': 'TEXT',
    'land_use_category': 'TEXT',
    'announced_land_price': 'REAL',
    'announced_land_price_ym': 'TEXT',
    'announced_value_ym': 'TEXT',
    'land_mark_reg_reason': 'TEXT',
    'land_mark_reg_date': 'TEXT',
    'transcript_query_time': 'TEXT',
    'land_other_notes': 'TEXT',
    'land_value_notes': 'TEXT',
    'building_numbers': 'TEXT',
    'owner_other_notes': 'TEXT',
    'warrant_no': 'TEXT',
    'previous_transfer_value_json': 'TEXT',
    'declared_land_value': 'REAL',
    'declared_land_value_ym': 'TEXT',
}


def ensure_transcript_columns(con: sqlite3.Connection) -> list[str]:
    existing = {row[1] for row in con.execute('PRAGMA table_info(land_master)').fetchall()}
    added = []
    for name, typ in TRANSCRIPT_EXTRA_COLUMNS.items():
        if name not in existing:
            con.execute(f'ALTER TABLE land_master ADD COLUMN {name} {typ}')
            added.append(name)
    if added:
        con.commit()
    return added

INSERT_SQL = """
INSERT INTO land_master (
    updated_at, city, district, section_raw, land_no_raw,
    announced_value, total_area_ping,
    reg_seq, reg_date, cause_date, reg_reason,
    owner_name, owner_id_masked, owner_id_full,
    postal_code, address, phone,
    share_numer, share_denom, ownership_range, note,
    land_use_zone, land_use_category,
    announced_land_price, announced_land_price_ym, announced_value_ym,
    land_mark_reg_reason, land_mark_reg_date, transcript_query_time,
    land_other_notes, land_value_notes, building_numbers,
    owner_other_notes, warrant_no, previous_transfer_value_json,
    declared_land_value, declared_land_value_ym,
    source_file,
    normalized_section, normalized_land_no,
    land_match_key, owner_key, event_key,
    actual_owned_area, imported_at,
    is_sold, realprice_match_status,
    sys_status, sys_note, sys_source, sys_updated_at, sys_batch_id
) VALUES (
    :updated_at, :city, :district, :section_raw, :land_no_raw,
    :announced_value, :total_area_ping,
    :reg_seq, :reg_date, :cause_date, :reg_reason,
    :owner_name, :owner_id_masked, :owner_id_full,
    :postal_code, :address, :phone,
    :share_numer, :share_denom, :ownership_range, :note,
    :land_use_zone, :land_use_category,
    :announced_land_price, :announced_land_price_ym, :announced_value_ym,
    :land_mark_reg_reason, :land_mark_reg_date, :transcript_query_time,
    :land_other_notes, :land_value_notes, :building_numbers,
    :owner_other_notes, :warrant_no, :previous_transfer_value_json,
    :declared_land_value, :declared_land_value_ym,
    :source_file,
    :normalized_section, :normalized_land_no,
    :land_match_key, :owner_key, :event_key,
    :actual_owned_area, :imported_at,
    0, 'pending',
    :sys_status, :sys_note, :sys_source, :sys_updated_at, :sys_batch_id
)
"""


BACKFILL_COLUMNS = [
    'announced_value',
    'total_area_ping',
    'reg_seq',
    'reg_date',
    'cause_date',
    'reg_reason',
    'owner_id_masked',
    'owner_id_full',
    'postal_code',
    'address',
    'share_numer',
    'share_denom',
    'ownership_range',
    'land_use_zone',
    'land_use_category',
    'announced_land_price',
    'announced_land_price_ym',
    'announced_value_ym',
    'land_mark_reg_reason',
    'land_mark_reg_date',
    'transcript_query_time',
    'land_other_notes',
    'land_value_notes',
    'building_numbers',
    'owner_other_notes',
    'warrant_no',
    'previous_transfer_value_json',
    'declared_land_value',
    'declared_land_value_ym',
    'source_file',
    'actual_owned_area',
]


def _backfill_match_score(row: sqlite3.Row, rec: dict) -> int:
    score = 0

    db_seq = str(row['reg_seq'] or '').strip()
    rec_seq = str(rec.get('reg_seq') or '').strip()
    if db_seq and rec_seq and db_seq == rec_seq:
        score += 50

    db_full = str(row['owner_id_full'] or '').strip().upper()
    rec_full = str(rec.get('owner_id_full') or '').strip().upper()
    if db_full and rec_full and db_full == rec_full:
        score += 50

    if _masked_id_compatible(row['owner_id_masked'], rec.get('owner_id_masked')):
        score += 35

    db_name = str(row['owner_name'] or '').strip()
    rec_name = str(rec.get('owner_name') or '').strip()
    if db_name and rec_name:
        if db_name == rec_name:
            score += 20
        elif '*' in rec_name or '＊' in rec_name:
            # 電傳常為姚＊＊，不可只靠姓名成立，但可當輔助分數。
            if db_name[:1] == rec_name[:1]:
                score += 5

    return score


def _find_backfill_target(cur, rec: dict) -> sqlite3.Row | None:
    cur.row_factory = sqlite3.Row
    rows = cur.execute(
        """SELECT id, owner_name, owner_id_masked, owner_id_full, reg_seq, reg_date,
                  event_key, is_sold
           FROM land_master
           WHERE land_match_key=? AND is_sold=0
           LIMIT 200""",
        (rec['land_match_key'],)
    ).fetchall()
    ranked = [(r, _backfill_match_score(r, rec)) for r in rows]
    ranked = [(r, s) for r, s in ranked if s >= 50]
    if len(ranked) != 1:
        return None
    return ranked[0][0]


def _collect_backfill_updates(cur, target: sqlite3.Row, rec: dict) -> dict:
    row = cur.execute(
        "SELECT * FROM land_master WHERE id=?",
        (target['id'],)
    ).fetchone()
    updates = {}
    row_keys = set(row.keys())
    for col in BACKFILL_COLUMNS:
        if col not in row_keys:
            continue
        new_val = rec.get(col)
        if _is_blank(new_val):
            continue
        old_val = row[col]
        if _is_blank(old_val):
            updates[col] = new_val
            continue

    if updates:
        updates['updated_at'] = rec['updated_at']
        updates['sys_status'] = rec['sys_status']
        updates['sys_source'] = rec['sys_source']
        updates['sys_updated_at'] = rec['sys_updated_at']
        updates['sys_batch_id'] = rec['sys_batch_id']
        note = '電傳補齊主清冊缺漏欄位'
        if _is_blank(row['sys_note']):
            updates['sys_note'] = note
    return updates


def backfill_existing_row(cur, rec: dict, dry_run: bool, filename: str = '') -> tuple[bool, list[str]]:
    target = _find_backfill_target(cur, rec)
    if target is None:
        return False, []

    updates = _collect_backfill_updates(cur, target, rec)
    if not updates:
        return False, []

    if not dry_run:
        set_sql = ', '.join(f'{col}=?' for col in updates)
        params = list(updates.values()) + [target['id']]
        cur.execute(f'UPDATE land_master SET {set_sql} WHERE id=?', params)
        cur.execute(
            "INSERT INTO transcript_import_log (filename,event_key,owner_name,land_key,reg_reason,status,error_msg) VALUES (?,?,?,?,?,?,?)",
            (filename, rec.get('event_key'), rec['owner_name'], rec['land_match_key'], rec.get('reg_reason'), 'backfilled', ','.join(updates))
        )
    return True, sorted(updates)


# ── Telegram 推播 ─────────────────────────────────────────────────────────────

def _send_telegram(text: str):
    import urllib.request, urllib.parse, json
    from pathlib import Path as _P
    env_path = _P(__file__).resolve().parent.parent / '.env'
    token = chat_id = ''
    for line in env_path.read_text().splitlines():
        if line.startswith('TELEGRAM_BOT_TOKEN='):
            token = line.split('=', 1)[1].strip()
        if line.startswith('TELEGRAM_CHAT_ID='):
            chat_id = line.split('=', 1)[1].strip()
    if not token or not chat_id:
        print('  [TG] .env 缺少 token/chat_id，略過推播')
        return
    url = f'https://api.telegram.org/bot{token}/sendMessage'
    payload = json.dumps({'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML'}).encode()
    req = urllib.request.Request(url, data=payload,
                                  headers={'Content-Type': 'application/json'})
    try:
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print(f'  [TG] 推播失敗：{e}')


def build_tg_message(filename: str, records: list[dict],
                     inserted: list[dict], sold_marked: int) -> str:
    lines = [f'✅ 電傳解析完成\n📁 {filename}']
    for rec in inserted:
        lines.append(
            f'\n📍 {rec["section_raw"]} {rec["land_no_raw"]}'
            f'\n👤 新地主：{rec["owner_name"]}'
            f'\n📄 登記原因：{rec.get("reg_reason") or "—"}'
            f'\n📅 登記日期：{rec.get("reg_date") or "—"}'
        )
    if sold_marked:
        lines.append(f'\n🏷 已標記 {sold_marked} 筆舊地主為已售出')
    return '\n'.join(lines)


# ── Excel 格式規則（顯示用，不改資料）────────────────────────────────────────
#
# 優先順序（高→低）：
#   1. 已售出 → 整列灰字 + 淡灰底（最高優先）
#   2. 近半年買賣 → 整列淡黃底
#   3. 其他 → 無特殊格式
#
# 已售出判斷：'已售出' 欄值為 '已售'/'是'/'y'/'1'/1/True 之一
# 近半年買賣：登記原因='買賣' AND 登記日期距今 ≤ 180 天 AND 未售出
#

def _batch_land_master_ids(db_path: str, batch_id: str) -> list[int]:
    if not batch_id:
        return []
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id
            FROM land_master
            WHERE sys_batch_id = ?
              AND is_sold = 0
            ORDER BY id
            """,
            (batch_id,),
        ).fetchall()
        return [int(row[0]) for row in rows]
    finally:
        conn.close()


def run_strict_identity_for_batch(db_path: str, batch_id: str, apply: bool) -> tuple[int, str]:
    ids = _batch_land_master_ids(db_path, batch_id)
    if not ids:
        return 0, '本批次沒有可回查的 active 主清冊列'
    script = PROJECT_ROOT / 'scripts' / 'strict_master_housepro_identity_match.py'
    cmd = [
        sys.executable,
        str(script),
        '--ids',
        ','.join(str(i) for i in ids),
        '--report-only',
    ]
    if apply:
        cmd.append('--apply')
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), text=True, capture_output=True)
    output = (proc.stdout or '') + (proc.stderr or '')
    if proc.returncode != 0:
        raise RuntimeError(f'嚴格SQL身份命中流程失敗：{output}')
    return len(ids), output.strip()


# ── 主流程 ──────────────────────────────────────────────────────────────────

def process_file(path: Path, con: sqlite3.Connection,
                 dry_run: bool, force: bool = False,
                 batch_id: str = '') -> dict:
    """
    處理單一電傳檔案。
    回傳 {status, records, inserted, sold_marked, stale_lands, error}
      stale_lands: list of {section_raw, land_no_raw, yaml_date, db_date}
                   — 因電傳日期舊於 DB 而跳過的地號
    force=True 時略過舊電傳保護，強制處理。
    """
    result = {'status': 'ok', 'records': [], 'inserted': [],
              'backfilled': [], 'sold_marked': 0, 'stale_lands': [], 'error': ''}

    try:
        records = parse_transcript(path)
    except ParseError as e:
        result['status'] = 'error'
        result['error']  = str(e)
        return result

    result['records'] = records
    for rec in records:
        rec['source_file'] = path.name
    cur = con.cursor()

    # ── 舊電傳防覆蓋：計算每個地號的 allow_sold_mark ──
    perm = _compute_sold_mark_permission(records, cur)
    for lmk, info in perm.items():
        if not info['allow_sold_mark']:
            result['stale_lands'].append(info)
    # 將 allow_sold_mark 及系統判定欄位附加到每筆 record
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    for rec in records:
        p = perm[rec['land_match_key']]
        rec['allow_sold_mark'] = p['allow_sold_mark']
        # force 模式覆蓋 sys_status
        if force and not p['allow_sold_mark']:
            rec['sys_status']     = 'force匯入'
            rec['sys_note']       = f'--force 旗標強制匯入（原狀態：{p["sys_status"]}）'
        else:
            rec['sys_status']     = p['sys_status']
            rec['sys_note']       = p['sys_note']
        rec['sys_source']     = '電傳'
        rec['sys_updated_at'] = now_str
        rec['sys_batch_id']   = batch_id

    for rec in records:
        ek = rec['event_key']
        if not ek:
            result['error'] += f'owner={rec["owner_name"]} event_key 為空（跳過）; '
            continue

        # 先補齊既有 active 列缺漏欄位；同地號同登記次序/身分線索時，不另造重複地主列。
        did_backfill, backfill_cols = backfill_existing_row(cur, rec, dry_run, path.name)
        if did_backfill:
            rec['_backfilled_columns'] = backfill_cols
            result['backfilled'].append(rec)
            continue

        # 是否已存在
        exists = cur.execute('SELECT id FROM land_master WHERE event_key=?', (ek,)).fetchone()
        if exists:
            if not dry_run:
                cur.execute(
                    "INSERT INTO transcript_import_log (filename,event_key,owner_name,land_key,reg_reason,status) VALUES (?,?,?,?,?,?)",
                    (path.name, ek, rec['owner_name'], rec['land_match_key'], rec.get('reg_reason'), 'skipped')
                )
            continue

        # 新增
        if not dry_run:
            cur.execute(INSERT_SQL, rec)
            cur.execute(
                "INSERT INTO transcript_import_log (filename,event_key,owner_name,land_key,reg_reason,status) VALUES (?,?,?,?,?,?)",
                (path.name, ek, rec['owner_name'], rec['land_match_key'], rec.get('reg_reason'), 'inserted')
            )
        result['inserted'].append(rec)

    # ── SQLite 共有人 diff：依新電傳名單，標記消失的地主 is_sold=1 ──
    # 只有 allow_sold_mark=True 的地號才執行
    if not dry_run:
        from collections import defaultdict
        by_land_new: dict[str, list[dict]] = defaultdict(list)
        for rec in result['inserted']:
            if rec.get('allow_sold_mark') is True:   # 保守模式：缺失/False/None 一律不標已售
                by_land_new[rec['land_match_key']].append(rec)

        for lmk, new_recs in by_land_new.items():
            # 取 DB 現有地主（is_sold=0）
            old_db = cur.execute(
                """SELECT owner_key, owner_name, owner_id_masked, owner_id_full,
                          share_numer, share_denom
                   FROM land_master
                   WHERE land_match_key=? AND is_sold=0""",
                (lmk,)
            ).fetchall()
            old_recs_db = [
                {'owner_key': r[0], 'owner_name': r[1],
                 'owner_id_masked': r[2], 'owner_id_full': r[3],
                 'share_numer': str(r[4] or ''), 'share_denom': str(r[5] or '')}
                for r in old_db
            ]
            diff = diff_owners(new_recs, old_recs_db)

            # 消失的地主 → is_sold=1
            for old_r in diff['disappeared']:
                now_str = result['inserted'][0]['updated_at']
                sold_note = '依電傳確認移轉，系統標記為歷史地主'
                updated = cur.execute(
                    """UPDATE land_master
                       SET is_sold=1,
                           updated_at=?,
                           sys_note = COALESCE(NULLIF(sys_note, '') || ' | ', '') || ?
                       WHERE land_match_key=? AND owner_key=? AND is_sold=0""",
                    (now_str, sold_note, lmk, old_r['owner_key'])
                ).rowcount
                result['sold_marked'] += updated
                if updated:
                    cur.execute(
                        "INSERT INTO transcript_import_log "
                        "(filename,event_key,owner_name,land_key,reg_reason,status) VALUES (?,?,?,?,?,?)",
                        (path.name, '', old_r['owner_name'], lmk, '共有人消失→標已售出', 'sold_marked')
                    )

    if not dry_run:
        con.commit()

    return result


def main():
    ap = argparse.ArgumentParser(description='電傳 YAML → SQLite')
    ap.add_argument('--dry-run', action='store_true', help='只解析，不寫入，不移動檔案')
    ap.add_argument('--force',   action='store_true', help='略過舊電傳保護，強制處理（危險）')
    ap.add_argument('--telegram', action='store_true', help='正式執行後推播 Telegram 摘要（預設不推播）')
    ap.add_argument('--strict-identity', action='store_true', help='解析後對本批次列產生嚴格SQL身份命中報告（不寫 raw land_master）')
    ap.add_argument('--apply-strict-identity', action='store_true', help='解析後以嚴格SQL身份命中寫入 land_master_enrichment；不覆蓋原始主清冊')
    ap.add_argument('--db', default=str(DB_PATH))
    args = ap.parse_args()

    dry_run = args.dry_run
    force   = args.force
    mode_label = '【DRY-RUN】' if dry_run else '【正式執行】'
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f'{mode_label} process_land_transcripts.py')
    print(f'時間：{ts}')
    print(f'DB  ：{args.db}')
    print(f'收件：{INBOX_DIR}')

    # 建立 log 表
    con = sqlite3.connect(args.db)
    con.execute(DDL_LOG)
    if not dry_run:
        DONE_DIR.mkdir(parents=True, exist_ok=True)
        ERROR_DIR.mkdir(parents=True, exist_ok=True)
        added_cols = ensure_transcript_columns(con)
        if added_cols:
            print(f'已補齊電傳欄位：{", ".join(added_cols)}')
    con.commit()

    # 掃描待解析資料夾
    files = sorted(
        p for p in INBOX_DIR.iterdir()
        if p.is_file() and (p.suffix in ('.yaml', '.txt') or p.name.endswith('.yaml.txt'))
    )
    print(f'\n掃描到 {len(files)} 個電傳檔案')
    if not files:
        print('  無待解析檔案，結束。')
        con.close()
        return

    # 產生本次執行的批次 ID
    batch_seq   = 1
    batch_id    = f'TXN_{ts[:10].replace("-","")}_{ts[11:16].replace(":",""):s}_{batch_seq:03d}'

    total_inserted   = 0
    total_backfilled = 0
    total_sold       = 0
    total_skipped    = 0
    total_error      = 0
    total_stale      = 0
    all_stale_info   = []
    dry_run_samples  = []
    all_inserted_recs = []   # 收集所有成功插入的 rec，供批次後續統計 / 嚴格身份回查

    for f in files:
        print(f'\n── {f.name} ──')
        result = process_file(f, con, dry_run=dry_run, force=force, batch_id=batch_id)

        n_rec     = len(result['records'])
        n_insert  = len(result['inserted'])
        n_backfill = len(result.get('backfilled', []))
        n_sold    = result['sold_marked']
        # 跳過 = 解析成功但 event_key 已存在
        n_skipped = n_rec - n_insert - n_backfill if result['status'] == 'ok' else 0

        if result['status'] == 'error':
            total_error += 1
            print(f'  ❌ 解析失敗：{result["error"]}')
            if not dry_run:
                # 原始檔移到電傳錯誤/，內容與檔名完整保留
                dest = ERROR_DIR / f.name
                shutil.move(str(f), str(dest))
                # 錯誤說明另寫 .error.log，不覆蓋原始 YAML
                error_log = ERROR_DIR / (f.name + '.error.log')
                error_log.write_text(
                    f'時間：{ts}\n'
                    f'檔案：{f.name}\n'
                    f'錯誤原因：{result["error"]}\n',
                    encoding='utf-8'
                )
                con.execute(
                    "INSERT INTO transcript_import_log (filename,status,error_msg) VALUES (?,?,?)",
                    (f.name, 'error', result['error'])
                )
                con.commit()
                print(f'  → 移至 電傳錯誤/  （原始檔保留，錯誤說明寫入 {f.name}.error.log）')
        else:
            total_inserted += n_insert
            total_backfilled += n_backfill
            total_sold     += n_sold
            total_skipped  += n_skipped
            stale_lands = result.get('stale_lands', [])
            n_stale = len(stale_lands)
            total_stale    += n_stale
            if not force:
                all_stale_info.extend(stale_lands)
            print(f'  解析筆數：{n_rec}　新增：{n_insert}　補缺：{n_backfill}　SKIP：{n_skipped}　標記已售出：{n_sold}'
                  + (f'　⚠️ 保守處理：{n_stale}地號' if n_stale and not force else '')
                  + (f'　[--force略過警告]' if n_stale and force else ''))
            if not force:
                for info in stale_lands:
                    print(f'    ⚠️  {info["section_raw"]} {info["land_no_raw"]}'
                          f'  {info["reason"]}')
            for rec in result['inserted'][:3]:
                participated = '（已售判定）' if rec.get('allow_sold_mark') is True else '（補歷史/不標已售）'
                print(f'    ✅ [{rec["reg_reason"] or "—"}] {rec["section_raw"]} {rec["land_no_raw"]} → {rec["owner_name"]}'
                      f'  {participated}  [{rec.get("sys_status","—")}]')
            for rec in result.get('backfilled', [])[:3]:
                cols = ','.join(rec.get('_backfilled_columns') or [])
                print(f'    🧩 補缺 {rec["section_raw"]} {rec["land_no_raw"]} → {rec["owner_name"]}'
                      f'  欄位：{cols}')

            if dry_run:
                dry_run_samples.extend(result['records'][:5])
            else:
                all_inserted_recs.extend(result['inserted'])
                # 移到已完成
                dest = DONE_DIR / f.name
                if dest.exists():
                    dest = DONE_DIR / f'{f.stem}_{ts.replace(":","").replace(" ","_")}{f.suffix}'
                shutil.move(str(f), str(dest))
                print(f'  → 移至 電傳已完成/')

                # Telegram: 預設不推播，避免批次入庫時洗版；需要時明確加 --telegram。
                if args.telegram and result['inserted']:
                    msg = build_tg_message(f.name, result['records'],
                                           result['inserted'], n_sold)
                    _send_telegram(msg)
                    print(f'  [TG] 摘要已推播')

    con.close()

    strict_identity_summary = ''
    strict_identity_ids = 0
    if args.strict_identity or args.apply_strict_identity:
        if dry_run:
            strict_identity_summary = 'dry-run 未寫入本批次列；正式解析後才會以本批次 SQL row 回查嚴格身份命中。'
        else:
            print('\n[嚴格SQL身份命中] 本批次主清冊列回查中...')
            strict_identity_ids, strict_identity_summary = run_strict_identity_for_batch(
                args.db,
                batch_id,
                apply=args.apply_strict_identity,
            )
            print(strict_identity_summary)

    print(f'\n{"─"*50}')
    if dry_run:
        print(f'{mode_label} 摘要')
        print(f'  可解析檔數          ：{len(files) - total_error}')
        print(f'  可新增 SQLite 事件  ：{total_inserted}')
        print(f'  可補齊既有主清冊列  ：{total_backfilled}')
        print(f'  SKIP（已存在）      ：{total_skipped}')
        print(f'  會標記已售出（SQLite）：（dry-run 不執行比對）')
        print(f'  解析失敗            ：{total_error}')
        print(f'\n主清冊 Excel：不使用內容列；需要檢視時另由 SQL 匯出')
        if args.strict_identity or args.apply_strict_identity:
            print(f'\n嚴格SQL身份命中：{strict_identity_summary}')
        print(f'\n檔案移動規則（dry-run 不執行）：')
        print(f'  成功 → {DONE_DIR}')
        print(f'  失敗 → {ERROR_DIR}  + .error 說明檔')
        if dry_run_samples:
            print(f'\n前 {min(5,len(dry_run_samples))} 筆解析案例：')
            for i, rec in enumerate(dry_run_samples[:5], 1):
                print(f'  [{i}] {rec["city"]}{rec["district"]} {rec["section_raw"]} {rec["land_no_raw"]}'
                      f' / {rec["owner_name"]} / {rec.get("reg_reason","—")} / {rec.get("reg_date","—")}'
                      f' / event_key={rec["event_key"][:8]}...')
    else:
        print(f'完成  批次ID={batch_id}')
        if all_stale_info:
            print(f'\n⚠️  舊電傳防覆蓋 — 以下地號已補入 SQLite 歷史，但不更新 Excel（共 {total_stale} 個）：')
            for info in all_stale_info:
                print(f'  ⚠️  {info["section_raw"]} {info["land_no_raw"]}'
                      f'  {info["reason"]}')
            print()
        print(f'SQLite：')
        print(f'  實際新增事件        ：{total_inserted}')
        print(f'  補齊既有列          ：{total_backfilled}')
        print(f'  SKIP（已存在）      ：{total_skipped}')
        print(f'  標記已售出          ：{total_sold}')
        print(f'  舊電傳跳過地號      ：{total_stale}')
        print(f'  解析失敗            ：{total_error}')
        print(f'主清冊 Excel：')
        print(f'  內容列              ：不使用；需要檢視時另由 SQL 匯出')
        print(f'系統：')
        print(f'  批次ID              ：{batch_id}')
        if args.strict_identity or args.apply_strict_identity:
            print(f'嚴格SQL身份命中：')
            print(f'  回查本批次列        ：{strict_identity_ids}')
            print(f'  模式                ：{"寫入分析補強層" if args.apply_strict_identity else "只產生報告"}')


if __name__ == '__main__':
    main()
