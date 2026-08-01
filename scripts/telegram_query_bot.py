#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Telegram 查詢機器人
使用 getUpdates polling，支援分頁查詢與本機 session 暫存。
"""

import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import atexit
import fcntl
import resource
from datetime import datetime
from pathlib import Path

SCRIPT_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_ROOT.parent
sys.path.insert(0, str(SCRIPT_ROOT))
from query_land import (load_config, parse_natural_query, build_query, format_row,
                        build_display_metrics, build_ranking, format_ranking,
                        build_heat_ranking, format_heat_ranking,
                        summarize_results, format_summary, suggest_similar,
                        log_query_debug, summarize_query, normalize_pua)
from query_unified import (detect_query_type,
                           build_query_pages,
                           build_lead_query_pages,
                           build_owner_pages)
try:
    from mingyang_telegram_query import build_mingyang_owner_pages, build_mingyang_lead_pages
except Exception:
    build_mingyang_owner_pages = None
    build_mingyang_lead_pages = None

MASTER_COMMANDS = ('/地主', '/owner', '/land')  # /di_zhu 單獨處理，等同點「🏠 地主查詢」按鈕
LEAD_COMMANDS = ('/線索', '/lead')
PLAIN_LEAD_QUERY_RE = re.compile(r'^(?:我要)?(?:搜尋|查詢|查)?線索\s+(.+)$', re.IGNORECASE)

DB_PATH = PROJECT_ROOT / 'db' / 'land_intel.db'  # Layer 3 市場情報層（實價 / 591）
LAND_MASTER_DB = PROJECT_ROOT / 'data' / 'database' / 'land_master.db'
MAX_MESSAGE_LENGTH = 3500
# Soft wrap only; do not hard-shrink every content line to 16 chars.
TELEGRAM_LINE_WIDTH = 28
PAGE_SIZE = 5
NEWS_TITLE_MAX = 72
NEWS_URL_MAX = 130
LOCK_FILE = PROJECT_ROOT / 'logs' / 'telegram-query-bot.lock'
OUTGOING_PREVIEW_LOG_PATH = PROJECT_ROOT / 'logs' / 'telegram-outgoing-preview.log'
_LOCK_HANDLE = None
SLOW_LOG_SECONDS = 0.7
POLLING_CONFLICT_SLEEP_SECONDS = int(os.environ.get('TELEGRAM_POLLING_CONFLICT_SLEEP_SECONDS', '60'))

RANK_KEYWORDS = ('排行', '排名', '最貴', '最高價', '價格高到低')
RANK_FILLER_WORDS = ('成交價格排行', '成交價格', '成交價', '價格高到低', '價格', '成交')
HEAT_KEYWORDS = ('熱區', '熱度', '成交最多', '掃貨', '集中成交')
HEAT_FILLER_WORDS = ('熱區排行', '地段熱度', '熱度排行', '成交最多地段', '成交最多', '疑似掃貨', '掃貨', '集中成交')
WORKBENCH_OWNER = '🏠 地主查詢'
WORKBENCH_LANDNO = '🧭 地段地號查地主'
WORKBENCH_LEAD = '🔎 線索查詢'
WORKBENCH_REALPRICE = '📈 實價 / 排行'
WORKBENCH_FUZZY = '🐷 佩佩豬'          # legacy disabled; keep constant for old keyboard/callback handling
WORKBENCH_RELATIVES = '🐷 佩佩豬家園'  # legacy disabled; keep constant for old keyboard/callback handling
WORKBENCH_CASE = '🕵️ 案件偵查'        # legacy disabled; keep constant for old keyboard/callback handling
KNOWN_SWITCHBOARD_LABELS = {
    '0222482688': '疑似中和區公所總機/分機，工作線索待確認',
}
WORKBENCH_NEWS = '📰 新聞查詢'


def _raise_open_file_limit():
    """Telegram 查詢會短時間打開多個 SQLite/WAL 檔，避免長跑時撞到 macOS 預設低上限。"""
    target = int(os.environ.get('TELEGRAM_NOFILE_TARGET', '4096'))
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        new_soft = min(max(soft, target), hard if hard > 0 else target)
        if new_soft > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
            _log(f'Raised open-file limit from {soft} to {new_soft}')
    except Exception as exc:
        _log(f'Unable to raise open-file limit: {type(exc).__name__}: {exc}')


def _plain_lead_query_text(text: str) -> str:
    m = PLAIN_LEAD_QUERY_RE.match((text or '').strip())
    return m.group(1).strip() if m else ''


def _command_payload(text: str, commands: tuple[str, ...]) -> str:
    text = (text or '').strip()
    for cmd in commands:
        if text.startswith(cmd):
            return text[len(cmd):].strip()
    return ''


def _log(message: str):
    print(f"{datetime.now().isoformat(timespec='seconds')} {message}", flush=True)


def _log_outgoing(method: str, chat_id, text: str):
    """Store exact outgoing text locally so layout changes can be audited."""
    OUTGOING_PREVIEW_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTGOING_PREVIEW_LOG_PATH.open('a', encoding='utf-8') as fh:
        fh.write(
            f"{'=' * 24}\n"
            f"{datetime.now().isoformat(timespec='seconds')} method={method} chat={chat_id}\n"
            f"{text}\n"
        )


def _wrap_display_line(prefix: str, text: str, *, width: int = TELEGRAM_LINE_WIDTH) -> list[str]:
    text = (text or '').strip()
    if not text:
        return [prefix.rstrip()]
    first_width = max(width - len(prefix), 1)
    lines = [prefix + text[:first_width]]
    rest = text[first_width:]
    while rest:
        lines.append(rest[:width])
        rest = rest[width:]
    return lines


def _wrap_name_items(items: list[str], *, width: int = TELEGRAM_LINE_WIDTH) -> list[str]:
    clean = [(item or '').strip() for item in items if (item or '').strip()]
    lines: list[str] = []
    current = ""
    for item in clean:
        piece = item if not current else "、" + item
        if len(current) + len(piece) <= width:
            current += piece
        else:
            if current:
                lines.append(current)
            current = item
    if current:
        lines.append(current)
    return lines


def _acquire_single_instance_lock() -> bool:
    """Prevent duplicate Telegram polling processes for the same bot token."""
    global _LOCK_HANDLE
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    _LOCK_HANDLE = LOCK_FILE.open('w')
    try:
        fcntl.flock(_LOCK_HANDLE.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    _LOCK_HANDLE.write(str(os.getpid()))
    _LOCK_HANDLE.truncate()
    _LOCK_HANDLE.flush()

    def _release_lock():
        try:
            fcntl.flock(_LOCK_HANDLE.fileno(), fcntl.LOCK_UN)
            _LOCK_HANDLE.close()
        except Exception:
            pass

    atexit.register(_release_lock)
    return True


def _fmt_total(total_wan):
    if total_wan is None:
        return 'N/A'
    if total_wan >= 10000:
        return f'{total_wan / 10000:.2f}億'
    return f'{total_wan:.0f}萬'


def _is_rank_query(text: str) -> bool:
    return any(k in text for k in RANK_KEYWORDS)


def _clean_rank_query(text: str) -> str:
    clean = text
    for keyword in RANK_KEYWORDS + RANK_FILLER_WORDS:
        clean = clean.replace(keyword, '')
    return clean.strip()


def _is_heat_query(text: str) -> bool:
    return any(k in text for k in HEAT_KEYWORDS)


def _clean_heat_query(text: str) -> str:
    clean = text
    for keyword in HEAT_FILLER_WORDS:
        clean = clean.replace(keyword, '')
    return clean.strip()


def _short_text(text: str, max_len: int) -> str:
    text = (text or '').strip()
    return text if len(text) <= max_len else text[:max_len - 1] + '…'



def format_card(row):
    place = f'{row["city"]}{row["district"] or ""}' if row.get("district") else (row.get("city") or '')
    section = normalize_pua(row.get('section_name') or '')
    land_num = row.get('land_number') or ''
    loc_raw = normalize_pua((row.get('location_raw') or '').strip())
    trade_date = row.get('trade_date') or ''
    land_use_zone = row.get('land_use_zone') or ''
    note = row.get('note') or ''
    txn = row.get('transaction_target') or ''
    total = row.get('total_price_wan')

    # 從 location_raw 補抓地號
    if not land_num and '地號' in loc_raw:
        m = re.search(r'(\d[\d\-\/]*)\s*地號', loc_raw)
        if m:
            land_num = m.group(1)

    section_part = section if section else ''
    land_part = f'{land_num}地號' if land_num else ''

    lines = [f'📍 行政區：{place or "—"}']
    if section_part or land_part:
        sec_land = '｜'.join(p for p in (section_part, land_part) if p)
        lines.append(f'🧭 地段地號：{sec_land}')
    if loc_raw:
        is_address = any(k in loc_raw for k in ('路', '街', '大道', '巷', '弄', '號'))
        label = '🏠 街道/位置' if is_address else '📌 原始位置'
        lines.append(f'{label}：{loc_raw[:90]}')

    metrics = build_display_metrics(row)
    area_val = f'{metrics["area_ping"]:.2f}坪' if metrics.get('area_ping') else 'N/A'
    unit_val = f'{metrics["unit_price"]:.1f}萬/坪' if metrics.get('unit_price') else 'N/A'
    total_val = _fmt_total(total)
    zone_str = f'（{land_use_zone}）' if land_use_zone else ''
    txn_str = f'{txn}' if txn else ''

    price_label = metrics.get('price_label') or '單價'
    area_label = metrics.get('area_label') or '坪數'
    lines.extend([
        f'📅 成交：{trade_date}　{txn_str}{zone_str}',
        f'📐 {area_label}：{area_val}',
        f'💰 總價：{total_val}｜💵 {price_label}：{unit_val}',
    ])
    if note:
        lines.append(f'📝 備註：{note}')
    if metrics.get('warning'):
        lines.append(metrics['warning'])
    return '\n'.join(lines)


def load_dotenv(paths=None):
    if paths is None:
        paths = [PROJECT_ROOT / '.env', PROJECT_ROOT.parent / '.env']
    for path in paths:
        path = Path(path)
        if not path.exists():
            continue
        with path.open('r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value


# Reply Keyboard 定義（LAND 工作台，顯示在輸入區）
WORKBENCH_KEYBOARD = {
    'keyboard': [
        [{'text': WORKBENCH_LANDNO}, {'text': WORKBENCH_OWNER}],
        [{'text': WORKBENCH_LEAD}],
        [{'text': WORKBENCH_REALPRICE}],
        [{'text': WORKBENCH_NEWS}],
    ],
    'resize_keyboard': True,
    'one_time_keyboard': False,
    'is_persistent': True,
    'input_field_placeholder': '請選擇工作台功能，或直接輸入查詢內容',
}

# 舊 Inline Keyboard 定義：保留給已送出的舊訊息 callback 相容。
INLINE_KEYBOARD_START = {
    'inline_keyboard': [
        [
            {'text': WORKBENCH_OWNER, 'callback_data': 'mode:land_owner'},
            {'text': WORKBENCH_LANDNO, 'callback_data': 'mode:land_no_owner'},
            {'text': WORKBENCH_LEAD, 'callback_data': 'mode:lead'},
        ],
        [
            {'text': WORKBENCH_REALPRICE, 'callback_data': 'mode:realprice'},
        ],
        [
            {'text': WORKBENCH_NEWS, 'callback_data': 'mode:news'},
        ],
    ]
}

# 查詢模式 session（記憶體 dict）: chat_id → 'land_owner_mode' | 'realprice_mode' | None
_QUERY_MODE: dict[int, str] = {}

# 持分人分頁快取: cache_key → list[str]（每位持分人一頁）
_PAGE_CACHE: dict[str, list[str]] = {}

# 即時查詢結果快取：避免同一人/同一地址短時間重複打到大表。
QUERY_RESULT_CACHE_SECONDS = int(os.environ.get('TELEGRAM_QUERY_RESULT_CACHE_SECONDS', '300'))
QUERY_RESULT_CACHE_MAX = int(os.environ.get('TELEGRAM_QUERY_RESULT_CACHE_MAX', '200'))
_QUERY_RESULT_CACHE: dict[tuple[str, bool, str], tuple[float, list[str], str, int, str]] = {}


def _normalized_cache_text(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').strip())


def _query_result_cache_get(kind: str, admin: bool, text: str):
    if QUERY_RESULT_CACHE_SECONDS <= 0:
        return None
    key = (kind, bool(admin), _normalized_cache_text(text))
    item = _QUERY_RESULT_CACHE.get(key)
    if not item:
        return None
    created, pages, route_type, hit_count, source_label = item
    if time.time() - created > QUERY_RESULT_CACHE_SECONDS:
        _QUERY_RESULT_CACHE.pop(key, None)
        return None
    return list(pages), route_type, hit_count, source_label


def _query_result_cache_set(kind: str, admin: bool, text: str, pages: list[str], route_type: str, hit_count: int, source_label: str):
    if QUERY_RESULT_CACHE_SECONDS <= 0:
        return
    if len(_QUERY_RESULT_CACHE) >= QUERY_RESULT_CACHE_MAX:
        oldest = min(_QUERY_RESULT_CACHE, key=lambda key: _QUERY_RESULT_CACHE[key][0])
        _QUERY_RESULT_CACHE.pop(oldest, None)
    key = (kind, bool(admin), _normalized_cache_text(text))
    _QUERY_RESULT_CACHE[key] = (time.time(), list(pages), route_type, hit_count, source_label)


def _make_pager_keyboard(cache_key: str, idx: int, total: int,
                         prev_label: str = '⬅️ 上一頁',
                         next_label: str = '下一頁 ➡️') -> dict | None:
    """
    通用分頁 InlineKeyboard（CRM候選 / 持有土地 / 持分人皆用此）。
    total ≤ 1 時回傳 None（不顯示分頁按鈕）。
    callback_data 格式：pager:{cache_key}:{idx}
    """
    if total <= 1:
        return None
    buttons = []
    if idx > 0:
        buttons.append({'text': prev_label, 'callback_data': f'pager:{cache_key}:{idx - 1}'})
    buttons.append({'text': f'第 {idx + 1}/{total} 頁', 'callback_data': f'pager_status:{cache_key}:{idx}'})
    if idx < total - 1:
        buttons.append({'text': next_label, 'callback_data': f'pager:{cache_key}:{idx + 1}'})
    return {'inline_keyboard': [buttons]}


def _owner_action_keyboard(page_text: str, base_markup: dict | None = None) -> dict | None:
    ids = []
    for value in re.findall(r'\b[A-Z][12]\d{8}\b', page_text or ''):
        if value not in ids:
            ids.append(value)
    rows = list((base_markup or {}).get('inline_keyboard') or [])
    action_rows = []
    for value in ids[:4]:
        action_rows.append([
            {'text': f'名揚線索 {value[:4]}…{value[-2:]}', 'callback_data': f'my_lead:{value}'},
        ])
    rows.extend(action_rows)
    return {'inline_keyboard': rows} if rows else None


DERIVED_REL_DB = PROJECT_ROOT / 'database' / 'housepro_derived_intel.db'


def _clean_derived_relation_hint(value: str | None) -> str:
    text = (value or '').strip()
    if 'parent_or_upper_male' in text:
        return '父親/上層'
    if 'parent_or_upper_female' in text:
        return '母親/上層'
    if 'parent_or_upper' in text:
        return '父母/上層'
    if text.startswith('reverse_slot') and '_' in text:
        return text.rsplit('_', 1)[-1] or '家戶關聯'
    if 'spouse' in text:
        return '配偶線索'
    return text or '關係線索'


def _confidence_label(value: str | None) -> str:
    return {
        'high': '高信心',
        'medium': '中信心',
        'low': '低信心',
        'strict': '嚴格',
    }.get((value or '').strip(), (value or '').strip())


def _display_relation_label(value: str | None, *, default: str = '親屬') -> str:
    text = (value or '').strip()
    if not text:
        return default
    if text.startswith('reverse_slot') and '_' in text:
        return text.rsplit('_', 1)[-1] or default
    if text in {'配偶', '夫妻', '妻', '夫'} or 'spouse' in text:
        return '配偶'
    if any(token in text for token in ('父', '母', 'parent_or_upper')):
        return '父母'
    if any(token in text for token in ('子', '女', '孫')):
        return text
    if any(token in text for token in ('兄', '弟', '姊', '妹')):
        return text
    if any(token in text for token in ('戶長', '同戶', '寄居')):
        return text
    if text.startswith('slot'):
        return default
    return text


def _housepro_canonical_names(id_nos: set[str]) -> dict[str, str]:
    """Prefer Mac active/person_index canonical names over USB family slot names."""
    ids = sorted({value.strip().upper() for value in id_nos if value and value.strip()})
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    names: dict[str, str] = {}

    active_db = PROJECT_ROOT / 'database' / 'housepro_active_v2.db'
    if active_db.exists():
        with sqlite3.connect(f'file:{active_db}?mode=ro', uri=True, timeout=5) as conn:
            for row in conn.execute(
                f"SELECT id_no, name FROM active_people WHERE id_no IN ({placeholders})",
                ids,
            ):
                if row[0] and row[1]:
                    names[row[0].strip().upper()] = row[1].strip()

    missing = [value for value in ids if value not in names]
    if missing:
        sync_db = PROJECT_ROOT / 'database' / 'housepro_sync.db'
        if sync_db.exists():
            placeholders = ",".join("?" for _ in missing)
            with sqlite3.connect(f'file:{sync_db}?mode=ro', uri=True, timeout=5) as conn:
                for row in conn.execute(
                    f"SELECT id_no, canonical_name FROM person_index WHERE id_no IN ({placeholders})",
                    missing,
                ):
                    if row[0] and row[1]:
                        names[row[0].strip().upper()] = row[1].strip()

    return names


def _resolve_spouse_id_by_reverse_family(anchor_id: str, spouse_name: str | None) -> str:
    """Try reverse family/child-parent indexes when spouse slot has name only."""
    anchor_id = (anchor_id or '').strip().upper()
    spouse_name = (spouse_name or '').strip()
    if not anchor_id or not spouse_name:
        return ''

    sync_db = PROJECT_ROOT / 'database' / 'housepro_sync.db'
    if sync_db.exists():
        try:
            with sqlite3.connect(f'file:{sync_db}?mode=ro', uri=True, timeout=5) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    """
                    SELECT related_id_no
                    FROM relationships
                    WHERE person_id_no = ?
                      AND related_name = ?
                      AND related_id_no IS NOT NULL
                      AND related_id_no <> ''
                    LIMIT 1
                    """,
                    (anchor_id, spouse_name),
                ).fetchone()
                if row and row['related_id_no']:
                    return row['related_id_no'].strip().upper()

                child_rows = conn.execute(
                    """
                    SELECT DISTINCT person_id_no
                    FROM relationships
                    WHERE related_id_no = ?
                    """,
                    (anchor_id,),
                ).fetchall()
                child_ids = [row['person_id_no'] for row in child_rows if row['person_id_no']]
                if child_ids:
                    placeholders = ",".join("?" for _ in child_ids)
                    row = conn.execute(
                        f"""
                        SELECT related_id_no
                        FROM relationships
                        WHERE person_id_no IN ({placeholders})
                          AND related_name = ?
                          AND related_id_no IS NOT NULL
                          AND related_id_no <> ''
                          AND related_id_no <> ?
                        LIMIT 1
                        """,
                        [*child_ids, spouse_name, anchor_id],
                    ).fetchone()
                    if row and row['related_id_no']:
                        return row['related_id_no'].strip().upper()
        except sqlite3.Error:
            pass

    identity_db = PROJECT_ROOT / 'database' / 'housepro_identity_search.db'
    if identity_db.exists():
        try:
            with sqlite3.connect(f'file:{identity_db}?mode=ro', uri=True, timeout=5) as conn:
                row = conn.execute(
                    """
                    SELECT id_no
                    FROM identity_search
                    WHERE name = ?
                    ORDER BY CASE best_source_tier WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END,
                             source_count DESC
                    LIMIT 1
                    """,
                    (spouse_name,),
                ).fetchone()
                if row and row[0]:
                    return str(row[0]).strip().upper()
        except sqlite3.Error:
            pass

    return ''


def _derived_relationship_clues(id_no: str, limit: int = 8) -> list[str]:
    """Read the scoped HousePro relationship index for Telegram clue buttons."""
    if not DERIVED_REL_DB.exists():
        return []

    with sqlite3.connect(f'file:{DERIVED_REL_DB}?mode=ro', uri=True, timeout=5) as conn:
        conn.row_factory = sqlite3.Row
        spouse_rows = conn.execute(
            """
            SELECT spouse_id_no, spouse_name, confidence
            FROM spouse_edges
            WHERE person_id_no = ?
            ORDER BY edge_id
            LIMIT ?
            """,
            (id_no, limit),
        ).fetchall()
        parent_rows = conn.execute(
            """
            SELECT parent_id_no, parent_name, parent_role_hint, confidence
            FROM parent_child_edges
            WHERE child_id_no = ?
            ORDER BY slot_no, edge_id
            LIMIT ?
            """,
            (id_no, limit),
        ).fetchall()
        household_rows = conn.execute(
            """
            SELECT related_id_no, related_name, household_role, confidence
            FROM household_edges
            WHERE person_id_no = ?
            ORDER BY slot_no, edge_id
            LIMIT ?
            """,
            (id_no, limit),
        ).fetchall()
        relationship_candidate_rows = conn.execute(
            """
            SELECT relation_type, related_name, candidate_related_id_no,
                   candidate_related_name, confidence, score, evidence_note
            FROM relationship_id_candidates
            WHERE anchor_id_no = ?
              AND status = 'active'
              AND confidence IN ('high', 'medium')
            ORDER BY CASE confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                     score DESC,
                     candidate_row_id
            LIMIT ?
            """,
            (id_no, limit),
        ).fetchall()

    if not spouse_rows and not parent_rows and not household_rows and not relationship_candidate_rows:
        return []

    related_ids: set[str] = set()
    for row in spouse_rows:
        if row['spouse_id_no']:
            related_ids.add(row['spouse_id_no'])
    for row in parent_rows:
        if row['parent_id_no']:
            related_ids.add(row['parent_id_no'])
    for row in household_rows:
        if row['related_id_no']:
            related_ids.add(row['related_id_no'])
    for row in relationship_candidate_rows:
        if row['candidate_related_id_no']:
            related_ids.add(row['candidate_related_id_no'])
    canonical_names = _housepro_canonical_names(related_ids)

    def fmt_person(name: str | None, rel_id: str | None) -> str:
        parts = []
        clean_name = (name or '').strip()
        clean_id = (rel_id or '').strip().upper()
        canonical = canonical_names.get(clean_id)
        if canonical:
            clean_name = canonical
        if clean_name:
            parts.append(clean_name)
        if clean_id:
            parts.append(clean_id)
        elif not clean_name:
            parts.append('未具名')
        return ' '.join(parts)

    def fmt_person_with_missing_id(name: str | None, rel_id: str | None) -> str:
        text = fmt_person(name, rel_id)
        if not (rel_id or '').strip():
            return f"{text}（待反查）"
        return text

    def unique(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out = []
        for item in items:
            if item in seen:
                continue
            seen.add(item)
            out.append(item)
        return out

    def parent_label(role_hint: str | None) -> str:
        hint = (role_hint or '').strip()
        if 'female' in hint or '母' in hint:
            return '母親'
        if 'male' in hint or '父' in hint:
            return '父親'
        return '父母'

    lines = ["親屬"]

    spouse = unique([
        f"配偶：{fmt_person_with_missing_id(row['spouse_name'], row['spouse_id_no'] or _resolve_spouse_id_by_reverse_family(id_no, row['spouse_name']))}"
        for row in spouse_rows
        if (row['spouse_name'] or row['spouse_id_no'])
    ])
    if spouse:
        lines.extend(spouse[:3])

    parents = unique([
        f"{parent_label(row['parent_role_hint'])}：{fmt_person(row['parent_name'], row['parent_id_no'])}"
        for row in parent_rows
        if (row['parent_name'] or row['parent_id_no'])
    ])
    if parents:
        lines.extend(parents[:4])

    household = unique(
        [
            f"{_display_relation_label(row['household_role'])}：{fmt_person(row['related_name'], row['related_id_no'])}"
            for row in household_rows
            if (row['related_name'] or row['related_id_no'])
        ]
    )
    if household:
        lines.append("其他")
        lines.extend(household[:5])

    relationship_candidates = unique([
        f"{_display_relation_label(row['relation_type'])}候選："
        f"{fmt_person(row['candidate_related_name'] or row['related_name'], row['candidate_related_id_no'])}"
        for row in relationship_candidate_rows
        if (row['candidate_related_name'] or row['related_name'] or row['candidate_related_id_no'])
    ])
    if relationship_candidates:
        lines.append("待確認")
        lines.extend(relationship_candidates[:5])

    return lines


def _format_housepro_trace_for_telegram(id_no: str, depth: int = 1) -> str:
    from trace_housepro_household import (
        call_priority,
        child_edges_of_parent,
        connect,
        contacts,
        people_by_ids,
        person_candidates,
        phone_display_value,
        ranked_contact_values,
        run_multihop_trace,
        upstream_edges_of_child,
    )
    derived_lines = _derived_relationship_clues(id_no)

    with connect() as conn:
        candidates = person_candidates(conn, id_no, 1)
        if not candidates:
            if derived_lines:
                return "\n".join([
                    "線索",
                    f"查詢ID：{id_no}",
                    "",
                    *derived_lines,
                ])
            return f"HousePro 查無候選：{id_no}"
        person = candidates[0]
        nodes, _events, people, contact_map = run_multihop_trace(
            conn,
            person,
            depth=depth,
            max_nodes=24 if depth <= 1 else 36,
            per_node_limit=24,
            per_clue_limit=8,
        )
        people.update(people_by_ids(conn, sorted(nodes)))
        root_id = person["id_no"]
        root_contacts = contacts(conn, [root_id])

        def simple_person(row, contact_map=None) -> str:
            text = f"{row['name']} {row['id_no']}"
            rows = (contact_map or {}).get(row["id_no"], [])
            phone = next(
                (
                    phone_display_value(item["value"])
                    for item in rows
                    if item["kind"] in {"mobile", "phone"} and "#" not in (item["value"] or "")
                ),
                "",
            )
            address = next((item["value"] for item in rows if item["kind"] == "address"), "")
            lines = [text]
            if phone:
                lines.append(f"☎️{phone}")
            if address:
                lines.extend(_wrap_display_line("🏠", address))
            return "\n".join(lines)

        upstream_edges = upstream_edges_of_child(conn, root_id)
        parent_ids = sorted({row["related_id_no"] for row in upstream_edges if row["related_id_no"]})
        parent_people = people_by_ids(conn, parent_ids)
        people.update(parent_people)
        spouse_lines = []
        for row in upstream_edges:
            if (row["marital_status"] or "") not in {"有偶", "婚姻關係消滅", "離婚", "喪偶"}:
                continue
            if (row["related_id_no"] or "").strip():
                continue
            spouse_name = (row["related_name"] or "").strip()
            if not spouse_name:
                continue
            spouse_lines.append(f"配偶：{spouse_name}")

        def names_text(ids, max_items: int = 3) -> str:
            names = [people.get(pid)["name"] if people.get(pid) else pid for pid in ids[:max_items]]
            if len(ids) > max_items:
                names.append(f"等{len(ids)}人")
            return "、".join(names)

        lines = [
            "線索",
            "本人",
            simple_person(person, root_contacts),
        ]

        if derived_lines:
            lines.extend(["", *derived_lines])

        if spouse_lines:
            existing_spouse_text = "\n".join(derived_lines)
            spouse_lines = [line for line in spouse_lines if line.split("：", 1)[-1].strip() not in existing_spouse_text]
        if spouse_lines:
            lines.append("")
            lines.extend(list(dict.fromkeys(spouse_lines))[:3])

        people_seen: set[str] = set()
        rel_lines = []
        same_lines = []
        for node_id, info in sorted(nodes.items(), key=lambda item: (item[1]["depth"], item[0])):
            if node_id == root_id:
                continue
            if node_id in parent_ids:
                continue
            p = people.get(node_id)
            name = p["name"] if p else node_id
            reasons = "；".join(info["reasons"][:2])
            short_reasons = []
            if "同地址" in reasons:
                short_reasons.append("同地址")
            if "同電話" in reasons or "同手機" in reasons:
                short_reasons.append("同電話")
            if "上層" in reasons:
                short_reasons.append("親屬")
            label = "、".join(dict.fromkeys(short_reasons)).replace("同地址", "同址").replace("同電話", "同電") or "親屬"
            line = f"{name} {node_id}"
            if "同地址" in reasons or "同電話" in reasons or "同手機" in reasons:
                same_lines.append(line)
                same_lines.append(f"  {label}")
            else:
                rel_lines.append(line)
                rel_lines.append(f"  {label}")
            people_seen.add(node_id)

        if rel_lines:
            lines.extend(["", "其他關係"])
            lines.extend(rel_lines[:6])
        lines.extend(["", "同址/同電"])
        lines.extend(same_lines[:6] or ["- 無"])

        ranked_addresses = ranked_contact_values(nodes, contact_map, "address")
        if ranked_addresses:
            lines.extend(["", "地址"])
            for value, score, ids in ranked_addresses[:3]:
                lines.extend(_wrap_display_line("", value))
                name_items = [
                    people.get(pid)["name"] if people.get(pid) else pid
                    for pid in ids[:4]
                ]
                if len(ids) > 4:
                    name_items.append(f"等{len(ids)}人")
                lines.extend(_wrap_name_items(name_items))

        ranked_mobiles = ranked_contact_values(nodes, contact_map, "mobile")
        ranked_phones = ranked_contact_values(nodes, contact_map, "phone")
        phone_rank = ranked_mobiles[:4] + ranked_phones[:4]
        if phone_rank:
            lines.extend(["", "電話"])
            phone_seen: set[str] = set()
            for value, score, ids in phone_rank[:6]:
                if "#" in value:
                    continue
                display = phone_display_value(value)
                if display in phone_seen:
                    continue
                phone_seen.add(display)
                lines.append(display)
                name_items = [
                    people.get(pid)["name"] if people.get(pid) else pid
                    for pid in ids[:4]
                ]
                if len(ids) > 4:
                    name_items.append(f"等{len(ids)}人")
                lines.extend(_wrap_name_items(name_items))
                if len(phone_seen) >= 3:
                    break

        call_lines = call_priority(people, contact_map, root_id, limit=5)
        if call_lines:
            lines.extend(["", "建議撥打"])
            cleaned = []
            seen_call_values: set[str] = set()
            for line in call_lines:
                value = line.rsplit(":", 1)[-1].strip()
                if "#" in value or value in seen_call_values:
                    continue
                seen_call_values.add(value)
                display_line = line.replace('｜phone:', '｜').replace('｜mobile:', '｜')
                if '｜' in display_line:
                    person_text, phone_text = display_line.split('｜', 1)
                    cleaned.append(person_text)
                    cleaned.append(f"  {phone_text}")
                else:
                    cleaned.append(display_line)
                if len(cleaned) >= 3:
                    break
            lines.extend(cleaned or ["- 無"])

        return "\n".join(lines)

# 明確指令前綴：這些指令不受 session mode 影響，直接走各自 routing
_EXPLICIT_CMDS = ('/start', '/地主', '/owner', '/land', '/realprice', '/rank', '/help')


class TelegramQueryBot:
    def __init__(self, token=None, db_path=None, poll_timeout=30):
        load_dotenv()
        self.token = token or os.environ.get('TELEGRAM_BOT_TOKEN')
        if not self.token:
            raise RuntimeError('TELEGRAM_BOT_TOKEN is required')
        self.db_path = db_path or str(DB_PATH)
        self.config = load_config()
        self.poll_timeout = poll_timeout
        self.api_url = f'https://api.telegram.org/bot{self.token}'
        self.offset = None
        self.sessions = {}

    def get_updates(self):
        params = {'timeout': self.poll_timeout,
                  'allowed_updates': json.dumps(['message', 'callback_query'])}
        if self.offset is not None:
            params['offset'] = self.offset
        url = f"{self.api_url}/getUpdates?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=self.poll_timeout + 10) as resp:
            data = resp.read().decode('utf-8')
            return json.loads(data)

    def get_webhook_info(self):
        req = urllib.request.Request(f'{self.api_url}/getWebhookInfo')
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode('utf-8'))

    def answer_callback(self, callback_query_id, text=''):
        """ack callback query，避免 Telegram 顯示 loading 轉圈"""
        payload = {'callback_query_id': callback_query_id}
        if text:
            payload['text'] = text
        data = urllib.parse.urlencode(payload).encode('utf-8')
        req = urllib.request.Request(f'{self.api_url}/answerCallbackQuery', data=data)
        req.add_header('Content-Type', 'application/x-www-form-urlencoded')
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                json.loads(resp.read().decode('utf-8'))
        except Exception as e:
            print('answerCallbackQuery error:', e)

    def send_message(self, chat_id, text, reply_markup=None):
        started = time.perf_counter()
        chunks = self.split_message(text)
        for i, chunk in enumerate(chunks):
            _log_outgoing('sendMessage', chat_id, chunk)
            payload = {
                'chat_id': chat_id,
                'text': chunk,
                'disable_web_page_preview': True
            }
            # reply_markup 只附在第一個 chunk，避免重複觸發
            if i == 0 and reply_markup is not None:
                payload['reply_markup'] = json.dumps(reply_markup)
            data = urllib.parse.urlencode(payload).encode('utf-8')
            req = urllib.request.Request(f'{self.api_url}/sendMessage', data=data)
            req.add_header('Content-Type', 'application/x-www-form-urlencoded')
            with urllib.request.urlopen(req, timeout=15) as resp:
                json.loads(resp.read().decode('utf-8'))
        elapsed = time.perf_counter() - started
        if elapsed >= SLOW_LOG_SECONDS:
            _log(f'slow send_message chat={chat_id} chunks={len(chunks)} seconds={elapsed:.3f}')

    def delete_bot_commands(self):
        """清除 Telegram 左側 slash command 清單，正式入口改用工作台鍵盤。"""
        req = urllib.request.Request(f'{self.api_url}/deleteMyCommands', data=b'')
        req.add_header('Content-Type', 'application/x-www-form-urlencoded')
        with urllib.request.urlopen(req, timeout=15) as resp:
            json.loads(resp.read().decode('utf-8'))

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        started = time.perf_counter()
        chunks = self.split_message(text)
        first = chunks[0]
        _log_outgoing('editMessageText', chat_id, first)
        payload = {
            'chat_id': chat_id,
            'message_id': message_id,
            'text': first,
            'disable_web_page_preview': True,
        }
        if reply_markup is not None:
            payload['reply_markup'] = json.dumps(reply_markup)
        data = urllib.parse.urlencode(payload).encode('utf-8')
        req = urllib.request.Request(f'{self.api_url}/editMessageText', data=data)
        req.add_header('Content-Type', 'application/x-www-form-urlencoded')
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8', errors='replace')
            # Telegram returns this when the user taps the current page/status button.
            if 'message is not modified' not in body:
                raise
        # editMessageText can only edit one message. If an unusually long page was split,
        # send the remaining chunks as follow-up text without repeated pagination buttons.
        for chunk in chunks[1:]:
            self.send_message(chat_id, chunk)
        elapsed = time.perf_counter() - started
        if elapsed >= SLOW_LOG_SECONDS:
            _log(f'slow edit_message chat={chat_id} message_id={message_id} chunks={len(chunks)} seconds={elapsed:.3f}')

    def split_message(self, text):
        if len(text) <= MAX_MESSAGE_LENGTH:
            return [text]
        lines = text.split('\n')
        chunks = []
        current = ''
        for line in lines:
            candidate = f'{current}\n{line}' if current else line
            if len(candidate) > MAX_MESSAGE_LENGTH:
                if current:
                    chunks.append(current)
                current = line
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks


    def legacy_identity_disabled_message(self):
        return (
            '這個舊入口已先停用。\n\n'
            '佩佩豬、佩佩豬家園、案件偵查、/模糊、/親屬、/案件 都先從飛機工作台移除，'
            '避免和新的 SQL 身份比對流程混在一起。\n\n'
            '目前請用：\n'
            '🏠 地主查詢：正式主清冊 / 補強視圖\n'
            '🔎 線索查詢：自然人、電話、地址、身分證人工線索\n'
            '📈 實價 / 排行：成交與排行\n'
            '📰 新聞查詢：土地新聞候選'
        )

    def process_update(self, update):
        # ── Inline Keyboard callback（按鈕點擊）──────────────────
        if 'callback_query' in update:
            self._handle_callback(update['callback_query'])
            return

        if 'message' not in update:
            return
        message = update['message']
        if 'text' not in message:
            return

        chat_id = message['chat']['id']
        text = message['text'].strip()
        tg_user_id = message.get('from', {}).get('id')
        if not text:
            return

        # ── /start：顯示 LAND 工作台 Reply Keyboard
        if text.startswith('/start') or text.startswith('/help'):
            _QUERY_MODE.pop(chat_id, None)  # 清除 session
            self.send_message(chat_id, self.start_message(),
                              reply_markup=WORKBENCH_KEYBOARD)
            return

        # ── LAND 工作台鍵盤按鈕
        if text == WORKBENCH_OWNER:
            _QUERY_MODE[chat_id] = 'land_owner_mode'
            self.send_message(chat_id, self.owner_mode_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        if text == WORKBENCH_LANDNO:
            _QUERY_MODE[chat_id] = 'land_owner_mode'
            self.send_message(chat_id, self.landno_mode_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        if text == WORKBENCH_LEAD:
            _QUERY_MODE[chat_id] = 'lead_mode'
            self.send_message(chat_id, self.lead_mode_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        if text == WORKBENCH_REALPRICE:
            _QUERY_MODE[chat_id] = 'realprice_mode'
            self.send_message(chat_id, self.realprice_mode_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        if text == WORKBENCH_NEWS:
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.news_latest_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        if text in (WORKBENCH_FUZZY, WORKBENCH_RELATIVES, WORKBENCH_CASE):
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.legacy_identity_disabled_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        # ── /di_zhu：等同點「🏠 地主查詢」按鈕，進入 land_owner_mode
        if text.startswith('/di_zhu'):
            _QUERY_MODE[chat_id] = 'land_owner_mode'
            self.send_message(chat_id, self.owner_mode_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        # ── 明確地主指令：/地主 /owner /land（優先於 session mode）
        if any(text.startswith(cmd) for cmd in MASTER_COMMANDS):
            # Unified Identity Query — 自動偵測類型，統一分頁顯示
            query_text = _command_payload(text, MASTER_COMMANDS)
            self._handle_paged_query(chat_id, query_text, tg_user_id)
            return

        if any(text.startswith(cmd) for cmd in LEAD_COMMANDS):
            query_text = _command_payload(text, LEAD_COMMANDS)
            self._handle_paged_lead_query(chat_id, query_text, tg_user_id)
            return

        plain_lead_text = _plain_lead_query_text(text)
        if plain_lead_text:
            self._handle_paged_lead_query(chat_id, plain_lead_text, tg_user_id)
            return

        # ── 舊身份候選入口已停用；現行自然人線索走 /線索
        if (
            text.startswith('/模糊') or text.startswith('/fuzzy')
            or text.startswith('/親屬') or text.startswith('/relatives')
            or text.startswith('/案件') or text.startswith('/case')
        ):
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.legacy_identity_disabled_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        # ── /realprice <query>（優先於 session mode）
        if text.startswith('/realprice'):
            query_text = text.split(' ', 1)[1].strip() if ' ' in text else ''
            self._handle_paged_realprice(
                chat_id,
                query_text,
                is_rank=_is_rank_query(query_text) and not _is_heat_query(query_text),
                is_heat=_is_heat_query(query_text)
            )
            return

        # ── /rank <query>（優先於 session mode）
        if text.startswith('/rank'):
            query_text = text.split(' ', 1)[1].strip() if ' ' in text else ''
            self._handle_paged_realprice(chat_id, query_text, is_rank=True)
            return

        # ── 分頁指令
        if text == '下一頁':
            self._send_safe(chat_id, self.next_page(chat_id))
            return
        if text == '上一頁':
            self._send_safe(chat_id, self.previous_page(chat_id))
            return

        # ── Session mode：依目前模式決定 routing
        mode = _QUERY_MODE.get(chat_id)

        if mode == 'land_owner_mode':
            # Unified Identity Query — 直接送進，等同使用者輸入 /地主 <text>
            self._handle_paged_query(chat_id, text, tg_user_id)
            return

        if mode == 'lead_mode':
            self._handle_paged_lead_query(chat_id, text, tg_user_id)
            return

        if mode in {'fuzzy_mode', 'relatives_mode', 'case_mode'}:
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.legacy_identity_disabled_message(), reply_markup=WORKBENCH_KEYBOARD)
            return

        # realprice_mode 或無 mode → 走 Layer 3 實價查詢（InlineKeyboard 分頁）
        is_heat = _is_heat_query(text)
        is_rank = _is_rank_query(text) and not is_heat
        self._handle_paged_realprice(chat_id, text, is_rank=is_rank, is_heat=is_heat)

    def _handle_callback(self, cb):
        """處理 Inline Keyboard 按鈕回調"""
        cb_id   = cb['id']
        chat_id = cb['message']['chat']['id']
        data    = cb.get('data', '')

        if data.startswith('pager_status:'):
            rest = data[len('pager_status:'):]
            cache_key, _, idx_str = rest.rpartition(':')
            try:
                idx = int(idx_str)
            except ValueError:
                idx = 0
            pages = _PAGE_CACHE.get(cache_key)
            if pages:
                self.answer_callback(cb_id, f'目前第 {idx + 1}/{len(pages)} 頁')
            else:
                self.answer_callback(cb_id, '查詢結果已過期，請重新查詢')
            return

        self.answer_callback(cb_id)  # 先 ack，清除 loading

        if data == 'mode:land_owner':
            _QUERY_MODE[chat_id] = 'land_owner_mode'
            self.send_message(chat_id, self.owner_mode_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:land_no_owner':
            _QUERY_MODE[chat_id] = 'land_owner_mode'
            self.send_message(chat_id, self.landno_mode_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:lead':
            _QUERY_MODE[chat_id] = 'lead_mode'
            self.send_message(chat_id, self.lead_mode_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:realprice':
            _QUERY_MODE[chat_id] = 'realprice_mode'
            self.send_message(chat_id, self.realprice_mode_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:rank':
            _QUERY_MODE[chat_id] = 'realprice_mode'
            self.send_message(chat_id,
                '📈 實價 / 排行模式\n\n'
                '排行已合併到實價查詢。\n'
                '請直接輸入：大園農地成交價格排行、或大園建地近半年排行。\n\n'
                '輸入 /start 返回主選單。')

        elif data == 'mode:help':
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.help_message())

        elif data == 'mode:fuzzy':
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.legacy_identity_disabled_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:relatives':
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.legacy_identity_disabled_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:case':
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.legacy_identity_disabled_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data == 'mode:news':
            _QUERY_MODE.pop(chat_id, None)
            self.send_message(chat_id, self.news_latest_message(), reply_markup=WORKBENCH_KEYBOARD)

        elif data.startswith('pager:') or data.startswith('owner_page:'):
            # callback_data 格式：pager:{cache_key}:{idx}（owner_page: 為舊格式，保留向下相容）
            prefix = 'pager:' if data.startswith('pager:') else 'owner_page:'
            rest   = data[len(prefix):]
            cache_key, _, idx_str = rest.rpartition(':')
            try:
                idx = int(idx_str)
            except ValueError:
                return
            pages = _PAGE_CACHE.get(cache_key)
            if not pages:
                self.send_message(chat_id, '查詢結果已過期，請重新查詢。')
                return
            idx    = max(0, min(idx, len(pages) - 1))
            markup = _make_pager_keyboard(cache_key, idx, len(pages))
            markup = _owner_action_keyboard(pages[idx], markup)
            message_id = cb.get('message', {}).get('message_id')
            if message_id:
                self.edit_message(chat_id, message_id, pages[idx], reply_markup=markup)
            else:
                self.send_message(chat_id, pages[idx], reply_markup=markup)

        elif data.startswith('hp_rel:') or data.startswith('hp_trace:'):
            started = time.perf_counter()
            detailed = data.startswith('hp_trace:')
            id_no = data.split(':', 1)[1].strip().upper()
            if not re.match(r'^[A-Z][12]\d{8}$', id_no):
                self.send_message(chat_id, '候選身分證格式不正確。')
                return
            try:
                report = _format_housepro_trace_for_telegram(id_no, depth=2 if detailed else 1)
            except Exception as exc:
                self.send_message(chat_id, f'HousePro 親屬查詢失敗：{exc}')
                return
            self.send_message(chat_id, report)
            elapsed = time.perf_counter() - started
            if elapsed >= SLOW_LOG_SECONDS:
                _log(f'slow housepro_trace id={id_no} detailed={detailed} seconds={elapsed:.3f}')

        elif data.startswith('my_lead:'):
            id_no = data.split(':', 1)[1].strip().upper()
            if not re.match(r'^[A-Z][12]\d{8}$', id_no):
                self.send_message(chat_id, '候選身分證格式不正確。')
                return
            tg_user_id = cb.get('from', {}).get('id')
            self._handle_paged_lead_query(chat_id, id_no, tg_user_id)

    def _handle_paged_query(self, chat_id: int, query_text: str, tg_user_id):
        """
        統一分頁查詢入口（地主查詢各類型）。
        land_no → 持分人分頁；其他 → CRM + 持有土地分頁。
        Display Layer only，不寫回 DB。
        """
        from query_unified import _is_admin as _qua_is_admin, _log_query
        started = time.perf_counter()
        admin = _qua_is_admin(tg_user_id)
        cached = _query_result_cache_get('owner', admin, query_text)
        if cached:
            pages, route_type, hit_count, source_label = cached
        else:
            try:
                if build_mingyang_owner_pages is not None:
                    pages, route_type, hit_count = build_mingyang_owner_pages(query_text, admin=admin)
                    source_label = 'MingyangMaster+Smallwhite'
                else:
                    pages, route_type, hit_count = build_query_pages(query_text, admin=admin)
                    source_label = 'Layer1+Layer2' if route_type == 'land_no' else 'Layer2+Layer1'
            except Exception as e:
                if build_mingyang_owner_pages is not None:
                    _log(f'Mingyang owner query failed; fallback legacy query: {e}')
                    try:
                        pages, route_type, hit_count = build_query_pages(query_text, admin=admin)
                        source_label = 'LegacyLayer'
                    except Exception as legacy_e:
                        self._send_safe(chat_id, f'查詢失敗：{legacy_e}')
                        return
                else:
                    self._send_safe(chat_id, f'查詢失敗：{e}')
                    return
            _query_result_cache_set('owner', admin, query_text, pages, route_type, hit_count, source_label)
        query_elapsed = time.perf_counter() - started
        if query_elapsed >= SLOW_LOG_SECONDS:
            _log(f'slow owner_query route={route_type} hit={hit_count} seconds={query_elapsed:.3f} text={query_text[:60]}')

        _log_query(tg_user_id, query_text, route_type, hit_count, source_label)

        if len(pages) == 1:
            msg = pages[0]
            self.send_message(chat_id, msg, reply_markup=_owner_action_keyboard(msg))
            total_elapsed = time.perf_counter() - started
            if total_elapsed >= SLOW_LOG_SECONDS:
                _log(f'slow owner_total route={route_type} hit={hit_count} seconds={total_elapsed:.3f} text={query_text[:60]}')
            return

        cache_key = f"{chat_id}_{int(time.time())}"
        _PAGE_CACHE[cache_key] = pages
        # 持分人分頁用「位」，其他用「頁」
        if route_type == 'land_no':
            markup = _make_pager_keyboard(cache_key, 0, len(pages), '⬅️ 上一位', '下一位 ➡️')
        else:
            markup = _make_pager_keyboard(cache_key, 0, len(pages))
        markup = _owner_action_keyboard(pages[0], markup)
        self.send_message(chat_id, pages[0], reply_markup=markup)
        total_elapsed = time.perf_counter() - started
        if total_elapsed >= SLOW_LOG_SECONDS:
            _log(f'slow owner_total route={route_type} hit={hit_count} pages={len(pages)} seconds={total_elapsed:.3f} text={query_text[:60]}')

    def _handle_paged_lead_query(self, chat_id: int, query_text: str, tg_user_id):
        """
        線索查詢入口：姓名 / 身分證 / 電話 / 地址的 CRM 與主清冊線索。
        Display Layer only，不寫回 DB，不作為正式地主身份確認。
        """
        from query_unified import _is_admin as _qua_is_admin, _log_query
        started = time.perf_counter()
        admin = _qua_is_admin(tg_user_id)
        cached = _query_result_cache_get('lead', admin, query_text)
        if cached:
            pages, route_type, hit_count, source_label = cached
        else:
            try:
                if build_mingyang_lead_pages is not None:
                    pages, route_type, hit_count = build_mingyang_lead_pages(query_text, admin=admin)
                    source_label = 'MingyangMaster+Smallwhite'
                else:
                    pages, route_type, hit_count = build_lead_query_pages(query_text, admin=admin)
                    source_label = 'Layer2+Layer1'
            except Exception as e:
                if build_mingyang_lead_pages is not None:
                    _log(f'Mingyang lead query failed; fallback legacy query: {e}')
                    try:
                        pages, route_type, hit_count = build_lead_query_pages(query_text, admin=admin)
                        source_label = 'LegacyLayer'
                    except Exception as legacy_e:
                        self._send_safe(chat_id, f'線索查詢失敗：{legacy_e}')
                        return
                else:
                    self._send_safe(chat_id, f'線索查詢失敗：{e}')
                    return
            _query_result_cache_set('lead', admin, query_text, pages, route_type, hit_count, source_label)
        query_elapsed = time.perf_counter() - started
        if query_elapsed >= SLOW_LOG_SECONDS:
            _log(f'slow lead_query route={route_type} hit={hit_count} seconds={query_elapsed:.3f} text={query_text[:60]}')

        _log_query(tg_user_id, query_text, route_type, hit_count, source_label)

        if len(pages) == 1:
            self.send_message(chat_id, pages[0], reply_markup=WORKBENCH_KEYBOARD)
            return

        cache_key = f"{chat_id}_{int(time.time())}"
        _PAGE_CACHE[cache_key] = pages
        markup = _make_pager_keyboard(cache_key, 0, len(pages))
        self.send_message(chat_id, pages[0], reply_markup=markup)

    def _send_safe(self, chat_id, reply):
        try:
            self.send_message(chat_id, reply)
        except Exception as e:
            print('Failed to send message:', e)

    # ── Layer 3 實價／排行 InlineKeyboard 分頁 ──────────────────────────────

    def _build_realprice_pages(self, rows: list, summary: dict, label: str) -> list[str]:
        """將實價查詢結果切成每頁 PAGE_SIZE 筆的字串列表。"""
        total = len(rows)
        max_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        pages = []
        for page in range(1, max_page + 1):
            start = (page - 1) * PAGE_SIZE
            chunk = rows[start:start + PAGE_SIZE]
            hdr = f'實價查詢結果：第 {page}/{max_page} 頁，共 {total} 筆'
            if label:
                hdr += f'\n{label}'
            lines = [hdr, '']
            for row in chunk:
                lines.append(format_card(row))
            pages.append('\n'.join(lines))
        return pages

    def _build_rank_pages(self, rows: list, params: dict) -> list[str]:
        """將排行結果切成每頁 PAGE_SIZE 筆的字串列表。"""
        total = len(rows)
        max_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        pages = []
        for page in range(1, max_page + 1):
            start = (page - 1) * PAGE_SIZE
            chunk = rows[start:start + PAGE_SIZE]
            hdr = f'🔥 熱區排行：第 {page}/{max_page} 頁，共 {total} 筆'
            lines = [hdr, '']
            for r in chunk:
                lines.append(format_card(r) if hasattr(r, 'get') and r.get('trade_date') else str(r))
            pages.append('\n'.join(lines))
        return pages

    def _build_heat_pages(self, rows: list, params: dict) -> list[str]:
        """將熱度排行切成每頁 PAGE_SIZE 筆。"""
        total = len(rows)
        max_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        pages = []
        for page in range(1, max_page + 1):
            start = (page - 1) * PAGE_SIZE
            chunk = rows[start:start + PAGE_SIZE]
            body = format_heat_ranking(chunk, params)
            pages.append(f'{body}\n\n第 {page}/{max_page} 頁，共 {total} 個地段')
        return pages

    def _query_realprice_rows(self, params: dict) -> tuple[list[dict], dict]:
        """
        一般實價查詢。

        結構化欄位先走精準條件，讓 SQLite 使用既有索引。
        查不到再回到原本的廣泛搜尋，兼顧舊資料相容。
        """
        query_params = self._optimized_realprice_params(params)
        tried_fast_path = False
        if query_params != params:
            tried_fast_path = True

        def run(p: dict) -> list[dict]:
            sql, values = build_query(p)
            with sqlite3.connect(self.db_path) as conn:
                raw_rows = conn.execute(sql, values).fetchall()
            return [format_row(r) for r in raw_rows]

        rows = run(query_params)
        if tried_fast_path and not rows:
            query_params = dict(params)
            rows = run(query_params)

        summary = summarize_query(query_params, db_path=self.db_path)
        return rows, summary

    @staticmethod
    def _district_variants(district: str) -> list[str]:
        district = (district or '').strip()
        if not district:
            return []
        variants = [district]
        if not district.endswith(('區', '鄉', '鎮', '市', '里')):
            variants.extend([district + '區', district + '鄉', district + '鎮'])
        return list(dict.fromkeys(variants))

    def _optimized_realprice_params(self, params: dict) -> dict:
        """
        Build a fast-path params dict for structured realprice queries.

        Free-text road/keyword searches intentionally stay broad because exact matching
        would miss too many legacy rows.
        """
        if params.get('road') or params.get('keyword'):
            return dict(params)
        optimized = dict(params)
        changed = False
        if params.get('section_name'):
            optimized['_exact_section_only'] = True
            changed = True
        if params.get('district'):
            variants = self._district_variants(params['district'])
            if variants:
                optimized['_exact_district_variants'] = variants
                changed = True
        if params.get('land_number') and (params.get('section_name') or params.get('district')):
            optimized['_exact_land_number_only'] = True
            changed = True
        return optimized if changed else dict(params)

    def _handle_paged_realprice(self, chat_id: int, query_text: str, is_rank: bool = False, is_heat: bool = False):
        """
        Layer 3 實價／排行查詢 + InlineKeyboard 分頁。
        callback_data 格式與地主查詢共用：pager:{cache_key}:{idx}
        """
        if not query_text:
            hint = ('用法：桃園市大園區建地近半年熱區\n或 大園工業成交最多地段'
                    if is_heat else
                    ('用法：/rank 桃園區\n或在實價模式輸入地區加「排行」。'
                     if is_rank else
                     '用法：/realprice 桃園市建地 近半年\n或 📈 實價查詢 模式後輸入條件。'))
            self._send_safe(chat_id, hint)
            return

        if is_heat:
            clean = _clean_heat_query(query_text)
            params, _ = parse_natural_query(clean or query_text, self.config)
            if not any(k in params for k in ('city', 'district', 'section_name', 'road', 'keyword')):
                self._send_safe(chat_id, '請提供縣市或行政區，例如：桃園市、大園區。')
                return
            query_params = self._optimized_realprice_params(params)
            rows = build_heat_ranking(query_params, db_path=self.db_path)
            if query_params != params and not rows:
                query_params = params
                rows = build_heat_ranking(query_params, db_path=self.db_path)
            if not rows:
                self._send_safe(chat_id, '查無熱度資料，請放寬地區或時間。')
                return
            pages = self._build_heat_pages(rows, query_params)
        elif is_rank:
            clean = _clean_rank_query(query_text)
            params, _ = parse_natural_query(clean or query_text, self.config)
            if not any(k in params for k in ('city', 'district', 'section_name', 'road', 'keyword')):
                self._send_safe(chat_id, '請提供縣市或行政區，例如：桃園市、大園區。')
                return
            query_params = self._optimized_realprice_params(params)
            rows = build_ranking(query_params, db_path=self.db_path)
            if query_params != params and not rows:
                query_params = params
                rows = build_ranking(query_params, db_path=self.db_path)
            if not rows:
                self._send_safe(chat_id, '查無排行資料，請放寬條件。')
                return
            pages = self._build_rank_pages(rows, query_params)
        else:
            params, query_label = parse_natural_query(query_text, self.config)
            if not any(k in params for k in ('city', 'district', 'section_name', 'road', 'keyword')):
                self._send_safe(chat_id, '請提供縣市、行政區、地段或關鍵地名，例如：桃園市、新林段。')
                return
            rows, summary = self._query_realprice_rows(params)
            if not rows:
                suggestions = suggest_similar(params, db_path=self.db_path)
                self._send_safe(chat_id, self.no_result_response(params, suggestions))
                return
            label = format_summary(summary)
            pages = self._build_realprice_pages(rows, summary, label)

        if len(pages) == 1:
            self._send_safe(chat_id, pages[0])
            return

        cache_key = f"{chat_id}_{int(time.time())}"
        _PAGE_CACHE[cache_key] = pages
        markup = _make_pager_keyboard(cache_key, 0, len(pages))
        self.send_message(chat_id, pages[0], reply_markup=markup)

    # ────────────────────────────────────────────────────────────────────────

    def handle_query(self, chat_id, text):
        # 排行模式：訊息包含「排行」關鍵字
        is_heat = _is_heat_query(text)
        is_rank = '排行' in text and not is_heat
        clean_text = (_clean_heat_query(text) if is_heat else text.replace('排行', '').strip())

        params, query_text = parse_natural_query(clean_text or text, self.config)
        if 'city' not in params and 'district' not in params and 'section_name' not in params and 'road' not in params and 'keyword' not in params:
            return '請提供縣市、行政區、地段或關鍵地名，例如：桃園市、新林段、三塊石。'

        if is_heat:
            rows = build_heat_ranking(params, db_path=self.db_path)
            return format_heat_ranking(rows, params)

        if is_rank:
            rows = build_ranking(params, db_path=self.db_path)
            return format_ranking(rows, params)

        sql, values = build_query(params)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(sql, values)
            rows = [format_row(row) for row in cursor.fetchall()]
        summary = summarize_query(params, db_path=self.db_path)
        log_query_debug(text, params, sql, values, summary['count'], db_path=self.db_path)

        if not rows:
            suggestions = suggest_similar(params, db_path=self.db_path)
            return self.no_result_response(params, suggestions)

        session = {
            'query_text': query_text,
            'params': params,
            'rows': rows,
            'summary': summary,
            'page': 1
        }
        self.sessions[chat_id] = session
        return self.build_page_response(chat_id)

    def no_result_response(self, params, suggestions):
        parts = []
        if params.get('section_name'):
            parts.append(f'地段：{params["section_name"]}')
        if params.get('road'):
            parts.append(f'路名：{params["road"]}')
        if params.get('district'):
            parts.append(f'行政區：{params["district"]}')
        if params.get('start_date'):
            parts.append(f'時間：{params["start_date"]} 之後')
        label = '、'.join(parts) if parts else '目前條件'
        lines = [f'查無資料：{label}']
        if suggestions:
            lines += ['', '你是不是想查：']
            lines += [f'・{s}' for s in suggestions[:5]]
        else:
            lines += ['', '可嘗試放寬時間，例如「近一年」，或改用行政區／路名／地段查詢。']
        return '\n'.join(lines)

    def next_page(self, chat_id):
        session = self.sessions.get(chat_id)
        if not session:
            return '尚無查詢紀錄，請先輸入查詢條件。'
        max_page = max(1, (len(session['rows']) + PAGE_SIZE - 1) // PAGE_SIZE)
        if session['page'] >= max_page:
            return f'已顯示最後一頁 ({max_page})。'
        session['page'] += 1
        return self.build_page_response(chat_id)

    def previous_page(self, chat_id):
        session = self.sessions.get(chat_id)
        if not session:
            return '尚無查詢紀錄，請先輸入查詢條件。'
        if session['page'] <= 1:
            return '已顯示第一頁。'
        session['page'] -= 1
        return self.build_page_response(chat_id)

    def build_page_response(self, chat_id):
        session = self.sessions.get(chat_id)
        if not session:
            return '尚無查詢紀錄。'

        rows = session['rows']
        page = session['page']
        total = len(rows)
        max_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        start = (page - 1) * PAGE_SIZE
        end = start + PAGE_SIZE
        page_rows = rows[start:end]

        if not page_rows:
            return '此頁無資料。'

        lines = [f'第 {page}/{max_page} 頁', format_summary(session.get('summary') or summarize_results(rows)), '']
        for row in page_rows:
            lines.append(format_card(row))

        if page < max_page:
            lines.append(f'輸入「下一頁」查看第 {page + 1} 頁')
        if page > 1:
            lines.append('輸入「上一頁」返回上一頁')

        return '\n'.join(lines)

    def start_message(self):
        return (
            'LAND 工作台\n\n'
            '🧭 地段地號查地主：查主清冊 + HousePro 新買土地所有權人\n'
            '🏠 地主查詢：查地主、電話、地址、備註；地號前加「歷史」可看歷史地主\n'
            '🔎 線索查詢：隨便查姓名、身分證、地址、電話，找 CRM / no-id / 主清冊線索\n'
            '📈 實價 / 排行：查成交清單，也可輸入「排行」看價格排行\n'
            '📰 新聞查詢：看最新土地新聞候選與來源\n\n'
            '請用下方工作台按鈕選一個模式。'
        )

    def owner_mode_message(self):
        return (
            '🏠 地主查詢模式\n\n'
            '直接輸入查詢內容，例如：\n'
            '  中運段45\n'
            '  歷史 中運段45\n'
            '  A123456789\n'
            '  0912\n'
            '  陳明為\n'
            '  林口區中正路\n\n'
            '地號查詢預設顯示最新地主；輸入「歷史 / 全部 / 所有」會列出該地號全部歷史地主。\n'
            '系統會自動判斷地號、姓名、身分證、電話或地址。'
        )

    def landno_mode_message(self):
        return (
            '🧭 地段地號查地主\n\n'
            '直接輸入地段地號即可查主清冊 + 新買 HousePro 土地資料，例如：\n'
            '  迪化段0077\n'
            '  迪化段0077 D2014\n'
            '  內興段0108\n\n'
            '如果同一地號主清冊和新買資料都有，會一起列出並標示來源。'
        )

    def lead_mode_message(self):
        return (
            '🔎 線索查詢模式\n\n'
            '用途：隨便查一個人或線索，可能沒有土地也可以查。\n'
            '會查 CRM / active v2 / no-id 線索，結果只供人工確認，不混主清冊。\n'
            '姓名、電話、地址、縣市區可以混在一句自然語裡查，並統整同址/同電話反查。\n\n'
            '直接輸入：\n'
            '  陳明為\n'
            '  A123456789\n'
            '  0912345678\n'
            '  林口區中正路\n\n'
            '混搭輸入：\n'
            '  蕭志育 0981002233 林口\n'
            '  0981002233 新北市林口區\n\n'
            '查地段地號請用 🏠 地主查詢。'
        )

    def realprice_mode_message(self):
        return (
            '📈 實價 / 排行模式\n\n'
            '直接輸入你要查的位置或條件：\n'
            '  三塊石小段 成交\n'
            '  工六路 近半年成交\n'
            '  大園農地 成交\n'
            '  大園建地 成交\n\n'
            '想看價格排行就在文字加「排行」：\n'
            '  大園農地成交價格排行\n'
            '  大園建地近半年排行\n\n'
            '想看地段熱度或疑似集中成交：\n'
            '  大園建地近半年熱區\n'
            '  大園工業成交最多地段\n'
            '  中壢土地疑似掃貨\n\n'
            '沒有「排行 / 熱區」＝成交清單；「熱區 / 掃貨」會把持分另列，不算進市場熱度。'
        )


    def news_latest_message(self):
        """讀取最新一輪新聞候選摘要。Layer 3 only，不重新抓新聞。"""
        if not DB_PATH.exists():
            return '📰 新聞查詢\n\n新聞資料庫尚未建立。每日新聞流程會寫入 land_intel.db。'
        try:
            with sqlite3.connect(DB_PATH) as conn:
                conn.row_factory = sqlite3.Row
                run = conn.execute(
                    """
                    SELECT run_date, fetched_at, total_raw, total_candidates,
                           selected_title, selected_url, review_folder, status, error_message
                    FROM news_runs
                    ORDER BY id DESC
                    LIMIT 1
                    """
                ).fetchone()
                if not run:
                    return '📰 新聞查詢\n\n目前沒有新聞候選紀錄。每日 08:30 會自動產生，也可手動執行新聞流程。'
                rows = conn.execute(
                    """
                    SELECT candidate_rank, bucket, laoxiao_score, title, source_name, url, raw_json
                    FROM news_articles
                    WHERE run_date = ?
                      AND last_seen_at = ?
                    ORDER BY candidate_rank IS NULL, candidate_rank, laoxiao_score DESC
                    LIMIT 5
                    """,
                    (run['run_date'], run['fetched_at'])
                ).fetchall()
        except sqlite3.Error as e:
            return f'📰 新聞查詢\n\n讀取新聞資料失敗：{e}'

        status = run['status'] or 'ok'
        lines = [
            f"📰 土地新聞候選｜{run['run_date']}",
            f"狀態：{status}",
            f"新聞池：{run['total_raw']} 則｜候選：{run['total_candidates']} 則",
        ]
        if run['error_message']:
            lines.append(f"錯誤：{run['error_message']}")
        if run['selected_title']:
            lines += ['', f"⭐ 今日主文：{_short_text(run['selected_title'], NEWS_TITLE_MAX)}"]
            if run['selected_url']:
                lines.append(f"🔗 {_short_text(run['selected_url'], NEWS_URL_MAX)}")
        if rows:
            lines += ['', '📌 候選題材']
            for i, row in enumerate(rows, 1):
                bucket = row['bucket'] or '新聞池'
                score = row['laoxiao_score']
                source = row['source_name'] or '未標示來源'
                duplicate_count = 0
                try:
                    raw = json.loads(row['raw_json'] or '{}')
                    duplicate_count = int(raw.get('_duplicate_count') or 0)
                except Exception:
                    duplicate_count = 0
                dup = f"｜同題+{duplicate_count}" if duplicate_count else ''
                lines.append(f"{i}. [{bucket}] {_short_text(row['title'], NEWS_TITLE_MAX)}")
                lines.append(f"   來源：{source}｜分數：{score if score is not None else '—'}{dup}")
                if row['url']:
                    lines.append(f"   🔗 {_short_text(row['url'], NEWS_URL_MAX)}")
        if run['review_folder']:
            lines += ['', f"資料夾：{run['review_folder']}"]
        lines += ['', '每日 08:30 自動更新；此按鈕只查最新已整理結果，不會自動發布。']
        return '\n'.join(lines)

    def help_message(self):
        return (
            '📜 使用說明\n\n'
            '🏠 地主查詢（Unified Identity Query）：\n'
            '  點選按鈕後直接輸入，或用 /地主 指令：\n'
            '  /地主 中運段45         → 地號（主清冊+CRM）\n'
            '  /地主 歷史 中運段45    → 全部歷史地主\n'
            '  /地主 A123456789       → 身分證\n'
            '  /地主 0912             → 電話前綴\n'
            '  /地主 陳明為           → 姓名\n'
            '  /地主 林口區中正路     → 地址\n\n'
            '📈 實價查詢（自然語）：\n'
            '  泰山建地 近四個月成交\n'
            '  大園農地500坪以上\n'
            '  超過 5 筆時可點按鈕翻頁。\n\n'
            '輸入 /start 返回主選單。'
        )

    def run(self):
        _log('Telegram bot started. Polling for updates...')
        try:
            info = self.get_webhook_info()
            webhook = (info.get('result') or {}).get('url') if info.get('ok') else ''
            if webhook:
                _log('Telegram webhook is active; polling may conflict until webhook is removed.')
        except Exception as e:
            _log(f'Failed to inspect webhook info: {e}')
        try:
            self.delete_bot_commands()
        except Exception as e:
            _log(f'Failed to delete bot commands: {e}')
        while True:
            try:
                result = self.get_updates()
                if not result.get('ok'):
                    _log(f'getUpdates response not ok: {result}')
                    time.sleep(5)
                    continue
                updates = result.get('result', [])
                for update in updates:
                    self.offset = update['update_id'] + 1
                    try:
                        self.process_update(update)
                    except Exception as e:
                        _log(f'Error processing update: {e}')
                time.sleep(1)
            except KeyboardInterrupt:
                _log('Bot stopped by user.')
                break
            except urllib.error.HTTPError as e:
                body = ''
                try:
                    body = e.read().decode('utf-8', errors='replace')
                except Exception:
                    pass
                if e.code == 409:
                    _log(f'HTTPError 409 polling conflict: {body or e}; another getUpdates client or webhook is using this bot token')
                    time.sleep(POLLING_CONFLICT_SLEEP_SECONDS)
                else:
                    _log(f'HTTPError: {e} {body}'.strip())
                    time.sleep(5)
            except urllib.error.URLError as e:
                _log(f'URLError: {e}')
                time.sleep(5)
            except Exception as e:
                _log(f'Unexpected error: {e}')
                time.sleep(5)


if __name__ == '__main__':
    if not _acquire_single_instance_lock():
        _log(f'Another telegram_query_bot.py instance is already running; lock={LOCK_FILE}')
        raise SystemExit(0)
    _raise_open_file_limit()
    bot = TelegramQueryBot()
    bot.run()
