"""
query_land_master.py
主清冊 land_master.db 查詢模組（唯讀）

現行定位：
    Telegram /地主 routing 由 query_unified.build_query_pages() 處理。
    本模組保留為 Layer 1 解析 / 查詢 helper，供 query_unified 內部使用：
        parse_master_query()  → 地號/地段解析
        search_master()       → Layer 1 查詢
        format_master_card()  → 卡片格式化
        lookup_crm()          → Layer 2 CRM 補查
        format_crm_block()    → CRM 區塊格式化

已移轉的外部入口（2026-05-26）：
    - handle_master_query() → query_unified.build_query_pages()
    - _mask_id()            → query_unified._mask_id()（支援 admin 參數）

對外介面：
    parse_master_query(text)  → {'section': str, 'land_no': str, 'city': str, 'district': str}
    search_master(params)     → list[dict]
    format_master_card(row)   → str（Telegram 訊息卡片）
"""

import re
import sqlite3
from pathlib import Path

MASTER_DB    = Path(__file__).resolve().parent.parent / "data" / "database" / "land_master.db"  # Layer 1 主清冊主權層
HOUSEPRO_DB  = Path(__file__).resolve().parent.parent / "database" / "housepro_sync.db"         # Layer 2 地主 CRM 層（唯讀補強）
RESULT_LIMIT = 20
CRM_LIMIT    = 5  # 每位地主最多顯示幾筆 CRM 聯絡資料

# ── 地號正規化（同 match_realprice.py 邏輯）────────────────────
def _norm_land_no(s: str) -> str | None:
    s = s.strip()
    if not s or s.lower() in ('nan', 'none'):
        return None
    m = re.match(r'^(\d{4})-(\d{4})$', s)
    if m:
        return s
    m = re.match(r'^(\d+)-(\d+)$', s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):04d}"
    m = re.match(r'^(\d+)$', s)
    if m:
        return f"{int(m.group(1)):04d}-0000"
    return s

# ── 解析輸入文字 → 查詢參數 ──────────────────────────────────
# 地段：前綴不能以 市/縣/區/鄉/鎮 結尾（避免把行政層級吃進段名）
_SECTION_RE     = re.compile(r'([一-鿿0-9]{1,8}段)')
_SUB_SECTION_RE = re.compile(r'([一-鿿0-9]{1,8}小段)')
_CITY_RE        = re.compile(r'([一-鿿]{2,4}(?:市|縣))')
_DISTRICT_RE    = re.compile(r'([一-鿿]{2,5}(?:區|鄉|鎮))')
# 地號：「段/小段 + 數字」內嵌，或「數字 + 地號」，或裸數字在句尾
_LAND_INLINE_RE = re.compile(r'(?:段|小段)\s*(\d{1,4}(?:-\d{1,4})?)\s*(?:地號|$|\s|,|，)')
_LAND_SUFFIX_RE = re.compile(r'(\d[\d\-/]*)\s*地號')
_LAND_ANY_RE    = re.compile(r'(\d{1,4}(?:-\d{1,4})?)')

_ZH_DIGITS = {
    '零': '0', '〇': '0', '○': '0',
    '一': '1', '二': '2', '兩': '2', '三': '3', '四': '4',
    '五': '5', '六': '6', '七': '7', '八': '8', '九': '9',
}


def _normalize_query_text(text: str) -> str:
    text = text.strip()
    text = re.sub(r'(歷史查詢|查歷史|歷史|全部|全查|所有)', ' ', text)
    text = re.sub(r'[^\w一-鿿\-/\s]', '', text)
    text = text.replace('－', '-').replace('—', '-').replace('–', '-')
    text = re.sub(r'三塊\s*10', '三塊石', text)
    text = re.sub(r'[之至]', '-', text)
    text = re.sub(
        r'(?<=[\d\-])([零〇○一二兩三四五六七八九]+)(?=\D|$)',
        lambda m: ''.join(_ZH_DIGITS.get(ch, ch) for ch in m.group(1)),
        text,
    )
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

def parse_master_query(text: str) -> dict:
    text = _normalize_query_text(text)
    params: dict = {}

    # 解析順序：先抓城市/區域，然後把行政名稱從文字中去掉，再找地段
    remaining = text
    city_m = _CITY_RE.search(remaining)
    if city_m:
        params['city'] = city_m.group(1)
        remaining = remaining[city_m.end():]

    dist_m = _DISTRICT_RE.search(remaining)
    if dist_m:
        params['district'] = dist_m.group(1)
        remaining = remaining[dist_m.end():]

    # 在剩餘文字（已去掉縣市區）中找主段與小段。
    sub_all = _SUB_SECTION_RE.findall(remaining)
    if sub_all:
        sub = sub_all[-1]
        prev_section_end = sub[:-2].rfind('段') if sub.endswith('小段') else -1
        if prev_section_end >= 0:
            sub = sub[prev_section_end + 1:]
        params['sub_section'] = sub
        remaining_for_section = remaining.replace(params['sub_section'], ' ')
    else:
        remaining_for_section = remaining

    sec_all = _SECTION_RE.findall(remaining_for_section)
    if sec_all:
        params['section'] = sec_all[-1]
    elif not sub_all:
        # 支援老蕭常用簡寫：三塊石170-25 → 三塊石小段 + 0170-0025
        short_sub = re.search(r'([一-鿿]{2,8})(?=\s*\d)', remaining)
        if short_sub:
            params['sub_section'] = f"{short_sub.group(1)}小段"

    # 地號：優先帶「地號」後綴，其次內嵌數字
    land_m = _LAND_SUFFIX_RE.search(text)
    if land_m:
        params['land_no'] = _norm_land_no(land_m.group(1))
    else:
        land_m2 = _LAND_INLINE_RE.search(text)
        if land_m2:
            params['land_no'] = _norm_land_no(land_m2.group(1))
        else:
            nums = _LAND_ANY_RE.findall(text)
            if nums:
                params['land_no'] = _norm_land_no(nums[-1])

    return params

# ── 查詢 land_master.db ──────────────────────────────────────
def search_master(params: dict) -> list[dict]:
    if not MASTER_DB.exists():
        return []

    conditions = []
    values = []

    if params.get('city'):
        conditions.append("city LIKE ?")
        values.append(f"%{params['city']}%")
    if params.get('district'):
        conditions.append("district LIKE ?")
        values.append(f"%{params['district']}%")
    if params.get('section'):
        conditions.append("section_raw LIKE ?")
        values.append(f"%{params['section']}%")
    if params.get('sub_section'):
        conditions.append("sub_section LIKE ?")
        values.append(f"%{params['sub_section']}%")
    if params.get('land_no'):
        conditions.append("land_no_raw = ?")
        values.append(params['land_no'])

    if not conditions:
        return []

    sql = f"""
        SELECT city, district, section_raw, sub_section, land_no_raw,
               owner_name, owner_id_masked, owner_id_full, address, is_sold, note, phone,
               reg_date, cause_date, reg_reason, zone_type, location_tag,
               actual_owned_area, total_area_ping, sys_judgment
        FROM land_master_active
        WHERE {' AND '.join(conditions)}
        ORDER BY id
        LIMIT {RESULT_LIMIT}
    """
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as conn:  # 唯讀
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, values).fetchall()
    return [dict(r) for r in rows]

# ── 格式化單筆輸出 ────────────────────────────────────────────
def format_master_card(row: dict) -> str:
    city     = row.get('city') or ''
    district = row.get('district') or ''
    section  = row.get('section_raw') or ''
    sub      = row.get('sub_section') or ''
    land_no  = row.get('land_no_raw') or ''
    owner    = row.get('owner_name') or '—'
    owner_id = (row.get('owner_id_full') or row.get('owner_id_masked') or '').strip()
    address  = row.get('address') or '—'
    phone    = _phone_display_value(row.get('phone')) or '—'
    note     = row.get('note') or ''
    is_sold  = row.get('is_sold')
    reg_date = row.get('reg_date') or ''
    reason   = row.get('reg_reason') or ''
    zone     = row.get('zone_type') or ''
    area     = row.get('actual_owned_area')
    judgment = row.get('sys_judgment') or ''

    loc = f"{city}{district}"
    sec_full = f"{section}{sub}" if sub else section
    sold_tag = '【已售出】' if str(is_sold) in ('1', '1.0', 'True') else ''
    area_str = f"{area:.2f}坪" if area else '—'

    lines = [
        f"📍 地籍：{loc} {sec_full} {land_no}地號 {sold_tag}",
        f"👤 地主：{owner}",
        f"🪪 身分證/統編：{owner_id or '—'}",
        f"📞 電話：{phone}",
        f"🏠 地主地址：{address[:80]}",
        f"📅 登記：{reg_date}（{reason}）",
    ]
    if zone:
        lines.append(f"🏷 分區：{zone}")
    if area_str != '—':
        lines.append(f"📐 持分坪數：{area_str}")
    if note:
        lines.append(f"📝 備註：{note[:160]}")
    if judgment:
        lines.append(f"⚠️ 系統標記：{judgment}")
    lines.append("━━━━━━━━━━")
    return '\n'.join(lines)

# ── Layer 2 CRM 補查（唯讀，不寫回主清冊）───────────────────
def _mask_id(card_id: str) -> str:
    """私人地主工作台模式：身分證/統編直接顯示。"""
    return card_id.strip() if card_id else '—'

def lookup_crm(owner_name: str) -> list[dict]:
    """以姓名精確查 housepro_sync.db owner_contacts，回傳最多 CRM_LIMIT 筆。"""
    if not owner_name or not HOUSEPRO_DB.exists():
        return []
    sql = """
        SELECT name,
               id_no AS card_id,
               mobile AS tel_mobile,
               phone AS tel_c,
               NULL AS tel_m,
               address,
               source_table AS source
        FROM owner_contacts
        WHERE name = ?
        LIMIT ?
    """
    try:
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as conn:  # 唯讀
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, (owner_name.strip(), CRM_LIMIT)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []

def format_crm_block(owner_name: str, crm_rows: list[dict]) -> str:
    """格式化 CRM 補充資料區塊。"""
    if not crm_rows:
        return f"【CRM補充】{owner_name}：查無聯絡資料"
    lines = [f"【CRM補充】{owner_name}（{len(crm_rows)} 筆）"]
    for i, r in enumerate(crm_rows, 1):
        phones = " / ".join(
            p.strip() for p in [r.get('tel_mobile'), r.get('tel_c'), r.get('tel_m')]
            if p and p.strip()
        )
        lines.append(f"  [{i}] 統編/身分證：{_mask_id(r.get('card_id') or '')}")
        if phones:
            lines.append(f"      電話：{phones}")
        if r.get('address'):
            lines.append(f"      地址：{(r['address'] or '').strip()[:50]}")
        if r.get('source'):
            lines.append(f"      來源：{r['source']}")
    return '\n'.join(lines)

# ── 相容查詢入口 ────────────────────────────────────────────────
# Telegram 主路由已改呼叫 query_unified.build_query_pages()。
# 本函式只保留給舊 import / 手動 CLI 相容使用，不作 bot 主路由。
def handle_master_query(text: str) -> str:
    params = parse_master_query(text)
    if not params:
        return "請提供地段或地號，例如：/地主 中運段45"

    rows = search_master(params)
    if not rows:
        return "主清冊查無資料，請確認地段/地號格式。\n例如：中運段45、桃園市中壢區中運段0045-0000"

    total = len(rows)
    header = f"主清冊查詢：共 {total} 筆"
    if params.get('section'):
        header += f"（{params['section']}"
        if params.get('land_no'):
            header += f" {params['land_no']}"
        header += "）"
    if total == RESULT_LIMIT:
        header += f"\n⚠️ 已達上限 {RESULT_LIMIT} 筆，請加縣市/地號縮小範圍"

    # 收集不重複的 owner_name，去查 Layer 2 CRM
    seen_owners: set = set()
    crm_blocks: list[str] = []
    for r in rows:
        owner = (r.get('owner_name') or '').strip()
        if owner and owner not in seen_owners:
            seen_owners.add(owner)
            crm_rows = lookup_crm(owner)
            crm_blocks.append(format_crm_block(owner, crm_rows))

    cards = '\n'.join(format_master_card(r) for r in rows)
    crm_section = '\n'.join(crm_blocks)

    parts = [header, "", "【主清冊】", cards]
    if crm_section:
        parts += ["", crm_section]
    return '\n'.join(parts)
def _phone_display_value(value: str | None) -> str:
    text = (value or '').strip()
    if not text:
        return ''
    compact = re.sub(r'[\s\-]', '', text)
    m = re.match(r'^([1-9]\d{6,10})(#.*)?$', compact)
    if m:
        return f"0{m.group(1)}{m.group(2) or ''}（原始:{text}，疑似缺0）"
    return text
