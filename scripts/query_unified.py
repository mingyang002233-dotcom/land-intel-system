"""
query_unified.py
統一地主查詢入口（Unified Identity Query）

對外介面：
    detect_query_type(text)  → str  ('land_no' | 'id_card' | 'phone' | 'name' | 'address')
    build_query_pages(text, admin) → list[str]（Telegram 分頁訊息）

Routing 規則（Unified Identity Query）：
    land_no  → Layer 1 land_master_enriched_active + HousePro 20260723 新土地/建物索引
    id_card  → Layer 2 housepro_sync.db → join land_master.db 持有土地
    phone    → Layer 2 housepro_sync.db → join land_master.db 持有土地
    name     → Layer 1 land_master_enriched_active
    address  → Layer 2 housepro_sync.db（fuzzy match）→ join land_master.db

所有查詢結果寫入 query_logs（Layer 1 land_master.db）。
"""

import re
import sqlite3
import sys
import time
import unicodedata
import importlib.util
from datetime import datetime
from pathlib import Path

# ── DB 路徑 ──────────────────────────────────────────────────────
SCRIPT_ROOT = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

MASTER_DB   = Path(__file__).resolve().parent.parent / "data" / "database" / "land_master.db"  # Layer 1 主清冊主權層
HOUSEPRO_DB = Path(__file__).resolve().parent.parent / "database" / "housepro_sync.db"         # Layer 2 地主 CRM 層（唯讀補強）
HOUSEPRO_ACTIVE_V2_DB = Path(__file__).resolve().parent.parent / "database" / "housepro_active_v2.db"
HOUSEPRO_DERIVED_REL_DB = Path(__file__).resolve().parent.parent / "database" / "housepro_derived_intel.db"
HOUSEPRO_ADDRESS_SEARCH_DB = Path(__file__).resolve().parent.parent / "database" / "housepro_address_search.db"
HOUSEPRO_USB_ADDRESS_SEARCH_DB = Path(__file__).resolve().parent.parent / "database" / "housepro_usb_address_search.db"
HOUSEPRO_NEW_FULL_DB = Path(__file__).resolve().parent.parent / "database" / "housepro_new_20260723_mac_v2.db"
HOUSEPRO_NEW_HOLDINGS_DB = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/飛機銜接待用檔案_資料確認後使用/23_小白機_HousePro新增資料_持有土地建物索引.db")
MINGYANG_SCRIPTS = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/一鍵工具/系統腳本_勿動")
SMALLWHITE_DOSSIER_SCRIPT = MINGYANG_SCRIPTS / "小白機完整人檔查詢.py"

RESULT_LIMIT        = 20
HISTORY_RESULT_LIMIT = 100
NAME_LIMIT          = 10    # 舊常數保留給相容邏輯；正式姓名路徑走 build_name_owner_pages
NAME_CANDIDATE_POOL = 100   # name route 先取大池再評分排序，避免正確候選被 LIMIT 截掉
NOTE_DISPLAY_MAX = 160
# Soft wrap only; do not hard-shrink every content line to 16 chars.
TELEGRAM_LINE_WIDTH = 28
CRM_SELECT = "name, id_no AS card_id, mobile AS tel_mobile, phone AS tel_c, NULL AS tel_m, address, NULL AS birthday"
MASTER_ACTIVE_VIEW = "land_master_enriched_active"


MASTER_DISPLAY_SELECT = """
    id, city, district, section_raw, sub_section, land_no_raw,
    display_owner_name AS owner_name,
    owner_id_masked,
    display_owner_id_full AS owner_id_full,
    display_phone AS phone,
    display_address AS address,
    is_sold, note, reg_date, reg_reason,
    share_numer, share_denom, total_area_ping, actual_owned_area,
    announced_value, announced_land_price, announced_value_ym, announced_land_price_ym,
    land_use_zone, land_use_category,
    sys_status, sys_judgment,
    raw_owner_name, raw_owner_id_full,
    enriched_name, enriched_id_full, enriched_phone, enriched_address,
    enriched_mobile, enriched_landline, enriched_company_phone,
    enriched_secondary_address, enriched_contact_note,
    enrichment_source, enrichment_confidence, enrichment_evidence_note
"""

_SMALLWHITE_DOSSIER_CLASS = None


def _smallwhite_dossier_class():
    global _SMALLWHITE_DOSSIER_CLASS
    if _SMALLWHITE_DOSSIER_CLASS is not None:
        return _SMALLWHITE_DOSSIER_CLASS
    if not SMALLWHITE_DOSSIER_SCRIPT.exists():
        return None
    spec = importlib.util.spec_from_file_location("smallwhite_dossier_query", SMALLWHITE_DOSSIER_SCRIPT)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _SMALLWHITE_DOSSIER_CLASS = getattr(module, "SmallwhiteDossierQuery", None)
    return _SMALLWHITE_DOSSIER_CLASS


def _lead_dossier_pages(text: str, *, admin: bool = False) -> tuple[list[str], str, int] | None:
    cls = _smallwhite_dossier_class()
    if cls is None:
        return None
    route_type = detect_query_type(text)
    looks_like_address = bool(re.search(r"[縣市].{0,8}[區鄉鎮市].*(路|街|大道|巷|弄).*(號|樓)", text))
    if route_type == "phone":
        return None
    if route_type == "land_no" and not looks_like_address:
        return None
    name = ""
    id_no = ""
    address = ""
    hints = _parse_lead_natural_hints(text)
    if hints.get("id_card"):
        id_no = hints.get("id_card") or ""
    elif hints.get("id_cards"):
        id_cards = hints.get("id_cards") or []
        id_no = str(id_cards[0] or "") if id_cards else ""
    if hints.get("name"):
        name = hints.get("name") or ""
    if hints.get("address"):
        address = hints.get("address") or ""
    elif hints.get("address_parts"):
        address_parts = hints.get("address_parts") or []
        address = str(address_parts[0] or "") if address_parts else ""
    elif hints.get("address_hint"):
        address = hints.get("address_hint") or ""
    if not any((name, id_no, address)):
        if route_type == "id_card":
            id_no = text.strip()
        elif route_type == "address" or looks_like_address:
            address = text.strip()
        elif route_type == "name":
            name = text.strip()
    if not any((name, id_no, address)):
        return None
    try:
        query = cls()
        query_limit = 80 if id_no and (name or address) else 10
        dossier = query.build_dossier(name=name, id_no=id_no, address=address, limit=query_limit)
        if not dossier.get("people"):
            return None
        lines = ["🔎【線索查詢｜小白機完整人檔】僅供人工確認，不代表現任地主"]
        lines.extend(query.format_text(dossier))
        pages = _build_pages("", ["\n".join(lines)])
        return pages, "lead_smallwhite_dossier", int(dossier.get("resolved_count") or 0)
    except Exception:
        return None


def _housepro_available() -> bool:
    """Layer 2 CRM 是否可查；0-byte DB 或缺 owner_contacts 時視為暫離線。"""
    if not HOUSEPRO_DB.exists() or HOUSEPRO_DB.stat().st_size == 0:
        return False
    try:
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_contacts'"
            ).fetchone()
        return bool(row)
    except sqlite3.Error:
        return False


def _housepro_new_holdings_available() -> bool:
    """HousePro 20260723 新土地/建物持有索引是否可查。"""
    if not HOUSEPRO_NEW_HOLDINGS_DB.exists() or HOUSEPRO_NEW_HOLDINGS_DB.stat().st_size == 0:
        return False
    try:
        with sqlite3.connect(f"file:{HOUSEPRO_NEW_HOLDINGS_DB}?mode=ro", uri=True) as con:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='housepro_new_holdings'"
            ).fetchone()
        return bool(row)
    except sqlite3.Error:
        return False


def _housepro_new_query_source_sql() -> str:
    """HousePro 新資料查詢來源：校正後土地 + 原始建物持有索引。"""
    return """
        SELECT holding_id, 資料類型, 縣市, 地區, 地段, 小段, 地號, 登記次序,
               所有權人, 統一編號, 住址, 電話, 備註, 資料來源, source_table, 分區,
               土地總坪數, 土地用途分類, 官方土地面積坪, 官方校正狀態, 官方段代碼,
               source_row_id
        FROM housepro_new_master27_official_indexed
        UNION ALL
        SELECT holding_id, kind AS 資料類型, 縣市, 地區, 地段, 小段, 地號, 登記次序,
               所有權人, 統一編號, 住址, 電話, 備註, 資料來源, source_table, 分區,
               area AS 土地總坪數, '' AS 土地用途分類, '' AS 官方土地面積坪,
               '' AS 官方校正狀態, '' AS 官方段代碼, source_row_id
        FROM housepro_new_holdings
        WHERE kind='建物'
    """


def _master_active_source(con: sqlite3.Connection) -> str:
    """Prefer the analyzed display view; fall back to raw active for old DB copies."""
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name=?",
        (MASTER_ACTIVE_VIEW,),
    ).fetchone()
    return MASTER_ACTIVE_VIEW if row else "land_master_active"


def _master_display_select(source: str) -> str:
    if source == MASTER_ACTIVE_VIEW:
        return MASTER_DISPLAY_SELECT
    return """
        id, city, district, section_raw, sub_section, land_no_raw,
        owner_name, owner_id_masked, owner_id_full, phone, address,
        is_sold, note, reg_date, reg_reason,
        share_numer, share_denom, total_area_ping, actual_owned_area,
        announced_value, announced_land_price, announced_value_ym, announced_land_price_ym,
        land_use_zone, land_use_category,
        sys_status, sys_judgment,
        owner_name AS raw_owner_name, owner_id_full AS raw_owner_id_full,
        NULL AS enriched_name, NULL AS enriched_id_full, NULL AS enriched_phone, NULL AS enriched_address,
        NULL AS enriched_mobile, NULL AS enriched_landline, NULL AS enriched_company_phone,
        NULL AS enriched_secondary_address, NULL AS enriched_contact_note,
        NULL AS enrichment_source, NULL AS enrichment_confidence, NULL AS enrichment_evidence_note
    """

# ── Admin 設定（私人地主工作台模式）────────────────────────────
# 只有 ADMIN_USER_ID 可看完整身分證；其他人一律遮罩
# 若日後開放多人使用，將此 set 移至 .env 或 DB 管理
import os as _os
_ADMIN_IDS: set[str] = {
    _os.environ.get('TELEGRAM_CHAT_ID', '8011793092'),
    '8011793092',   # 老蕭 Telegram user ID
}

def _is_admin(user_id) -> bool:
    return str(user_id) in _ADMIN_IDS

# ── 敏感資料遮罩 ─────────────────────────────────────────────────
def _mask_id(card_id: str | None, *, admin: bool = False) -> str:
    """
    身分證/統編顯示規則（私人地主工作台模式）：
    - 本系統目前為老蕭個人使用，一律顯示完整身分證/統編。
    - admin 參數保留給舊呼叫端相容，不再做遮罩。
    """
    if not card_id:
        return '—'
    return card_id.strip()

# ── 地號正規化 ────────────────────────────────────────────────────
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

# ── Query Type 偵測（Unified Identity Query）─────────────────────
_SECTION_RE  = re.compile(r'[一-鿿0-9]{1,8}(?:段|小段)')
_LAND_SHORT_RE = re.compile(r'^[一-鿿]{2,8}\s*\d{1,4}(?:[\-之至][零〇○一二兩三四五六七八九\d]{1,4})?(?:\s*地號)?$')
_LAND_NO_RE  = re.compile(r'\d{1,4}(?:-\d{1,4})?')
_ID_CARD_RE  = re.compile(r'^[A-Za-z]\d{5,9}$')            # 完整身分證
_ID_PART_RE  = re.compile(r'^[A-Za-z]\d{3,}$')             # 部分碼（至少 4 碼含字母）
_PHONE_RE    = re.compile(r'^(?:0\d{2,12}|[1-9]\d{6,11})$')   # 支援 Excel / 小白機漏前導 0 的電話
_DISTRICT_RE = re.compile(r'[一-鿿]{2,5}(?:區|鄉|鎮|縣|市)')
_ROAD_RE     = re.compile(r'[一-鿿0-9]{2,8}(?:路|街|段|巷|弄)')
_CITY_SHORT_HINTS = {
    '台北', '臺北', '新北', '桃園', '基隆', '新竹', '苗栗', '台中', '臺中',
    '彰化', '南投', '雲林', '嘉義', '台南', '臺南', '高雄', '屏東',
    '宜蘭', '花蓮', '台東', '臺東', '澎湖', '金門', '連江',
}
KNOWN_SWITCHBOARDS = {
    "0222482688": "疑似中和區公所總機/分機，工作線索待確認",
}
_HISTORY_QUERY_RE = re.compile(r'(歷史查詢|查歷史|歷史|全部|全查|所有)')
_COMMON_CHINESE_SURNAMES = set('陳林黃張李王吳劉蔡楊許鄭謝郭洪邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜侯曹薛傅丁溫紀范藍黎')
_LEAD_FILLER_RE = re.compile(r'(線索|查詢|找人|找|電話|手機|地址|公司|地主|自然語)')
_ADDRESS_SUFFIX_RE = re.compile(r'(縣|市|區|鄉|鎮|村|里|路|街|段|巷|弄|號)$')
_CITY_BY_DISTRICT_HINT = {
    '蘆洲區': '新北市',
    '林口區': '新北市',
    '泰山區': '新北市',
    '八里區': '新北市',
    '龜山區': '桃園市',
    '桃園區': '桃園市',
    '蘆竹區': '桃園市',
    '中壢區': '桃園市',
    '大園區': '桃園市',
}


def _normalize_ascii_width(text: str | None) -> str:
    return unicodedata.normalize('NFKC', text or '')


def _strip_history_terms(text: str) -> str:
    return _HISTORY_QUERY_RE.sub(' ', text or '').strip()


def _reg_date_sort_key(value: str | None) -> int:
    """Convert ROC-style registration dates to sortable YYYYMMDD. Unknown dates sort oldest."""
    if not value:
        return 0
    text = str(value).strip()
    m = re.search(r'(\d{2,4})\s*年\s*(\d{1,2})?\s*月?\s*(\d{1,2})?\s*日?', text)
    if not m:
        digits = re.sub(r'\D', '', text)
        if len(digits) >= 7:
            year = int(digits[:3]) + 1911
            month = int(digits[3:5])
            day = int(digits[5:7])
            return year * 10000 + month * 100 + day
        return 0
    raw_year = int(m.group(1))
    year = raw_year + 1911 if raw_year < 1911 else raw_year
    month = int(m.group(2) or 1)
    day = int(m.group(3) or 1)
    return year * 10000 + month * 100 + day


def _phone_digits(value: str | None) -> str:
    return re.sub(r'\D', '', value or '')


def _phone_lookup_variants(value: str | None) -> list[str]:
    digits = _phone_digits(value)
    if not digits:
        return []
    variants = [digits]
    if digits.startswith('0') and len(digits) >= 4:
        variants.append(digits[1:])
    elif 7 <= len(digits) <= 11:
        variants.insert(0, '0' + digits)
    return list(dict.fromkeys(variants))

def _lead_text_tokens(text: str) -> list[str]:
    cleaned = _LEAD_FILLER_RE.sub(' ', text or '')
    return [
        t.strip()
        for t in re.split(r'[\s,，、;；|｜]+', cleaned)
        if t.strip()
    ]

def _parse_lead_natural_hints(text: str) -> dict:
    raw = _normalize_ascii_width(text).strip()
    id_cards = [
        m.group(0).upper()
        for m in re.finditer(r'[A-Za-z]\d{3,9}', raw)
    ]
    phone_source = re.sub(r'[A-Za-z]\d{3,9}', ' ', raw)
    phones = []
    for m in re.finditer(r'(?:0\d[\d\-\s]{5,14}|[1-9]\d[\d\-\s]{5,12})', phone_source):
        digits = _phone_digits(m.group(0))
        if 7 <= len(digits) <= 12:
            phones.extend(_phone_lookup_variants(digits) or [digits])
    phones = list(dict.fromkeys(phones))

    address_parts: list[str] = []
    for pattern in (_DISTRICT_RE, _ROAD_RE):
        for m in pattern.finditer(raw):
            value = m.group(0)
            if value and value not in address_parts:
                address_parts.append(value)
    parsed_address = _address_query_parts(raw)
    for value in parsed_address.get('display_parts') or []:
        if value and value not in address_parts:
            address_parts.append(value)

    name = ''
    tokens = _lead_text_tokens(raw)
    for token in tokens:
        compact = re.sub(r'[^\u4e00-\u9fff]', '', token)
        if not compact or _ID_PART_RE.match(token):
            continue
        if (
            not name
            and len(compact) == 1
            and compact in _COMMON_CHINESE_SURNAMES
            and (id_cards or phones or address_parts)
        ):
            name = compact
            continue
        if (
            compact in address_parts
            or _DISTRICT_RE.search(compact)
            or _ROAD_RE.search(compact)
            or any(part and part in compact for part in address_parts)
            or (phones and len(compact) <= 2)
            or _ADDRESS_SUFFIX_RE.search(compact)
        ):
            if compact not in address_parts:
                address_parts.append(compact)
            continue
        if not name and 2 <= len(compact) <= 5 and compact[0] in _COMMON_CHINESE_SURNAMES:
            name = compact
            continue
        if compact not in address_parts and len(compact) >= 2:
            address_parts.append(compact)

    if not name:
        chinese_runs = re.findall(r'[\u4e00-\u9fff]{2,5}', raw)
        for run in chinese_runs:
            if (
                run[0] in _COMMON_CHINESE_SURNAMES
                and not _ADDRESS_SUFFIX_RE.search(run)
                and run not in address_parts
                and not any(part and part in run for part in address_parts)
                and not (phones and len(run) <= 2)
            ):
                name = run
                break

    address_hint = ' '.join(dict.fromkeys(address_parts))
    return {
        'raw': raw,
        'name': name,
        'phones': phones,
        'phone_hint': phones[0] if phones else '',
        'id_cards': list(dict.fromkeys(id_cards)),
        'address_parts': list(dict.fromkeys(address_parts)),
        'address_hint': address_hint,
    }

def _should_use_lead_natural(hints: dict) -> bool:
    signal_count = sum(bool(hints.get(k)) for k in ('name', 'phones', 'id_cards', 'address_parts'))
    return signal_count >= 2


def _prefix_upper_bound(prefix: str) -> str | None:
    if not prefix:
        return None
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _indexed_prefix_conditions(columns: list[str], prefixes: list[str]) -> tuple[str, list[str]]:
    clauses: list[str] = []
    params: list[str] = []
    for prefix in prefixes:
        upper = _prefix_upper_bound(prefix)
        if not upper:
            continue
        for column in columns:
            clauses.append(f"({column} >= ? AND {column} < ?)")
            params.extend([prefix, upper])
    if not clauses:
        return "0", []
    return " OR ".join(clauses), params


def _phone_display_value(value: str | None) -> str:
    text = (value or '').strip()
    if not text:
        return ''
    if re.fullmatch(r"\d{3,5}-\d{3,5}", text.replace("地號", "")):
        return ''
    digits = _phone_digits(text)
    if not digits:
        return ''
    for prefix, label in KNOWN_SWITCHBOARDS.items():
        if digits.startswith(prefix):
            return f"{text} [{label}]"
    m = re.match(r'^([1-9]\d{6,10})(#.*)?$', re.sub(r'[\s\-]', '', text))
    if m:
        corrected = '0' + m.group(1) + (m.group(2) or '')
        return f"{corrected}（原始:{text}，疑似缺0）"
    if digits.startswith("09") and len(digits) == 10:
        return text
    if digits.startswith("0") and 8 <= len(digits) <= 11:
        return text
    return ''


def _addr_compact(value: str | None) -> str:
    text = (value or "").replace("臺", "台")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return re.sub(r"[\s　,，。．.]", "", text)


def _addr_admin_tokens(address: str | None) -> tuple[str, str]:
    text = _addr_compact(address)
    city_m = re.search(r"(.{2,3}[市縣])", text)
    rest = text[city_m.end():] if city_m else text
    district_m = re.search(r"(.{1,4}[區鄉鎮市])", rest)
    return city_m.group(1) if city_m else "", district_m.group(1) if district_m else ""


def _strip_addr_admin(address: str | None) -> str:
    text = _addr_compact(address)
    city, district = _addr_admin_tokens(text)
    if city:
        text = text.replace(city, "", 1)
    if district:
        text = text.replace(district, "", 1)
    text = re.sub(r"^.*?[里村]\d*鄰?", "", text)
    text = re.sub(r"^.*?鄰", "", text)
    return text


def _strip_aux_locality_prefix(text: str) -> str:
    text = _addr_compact(text)
    return re.sub(r"^(?:[^0-9]*?工業區|工[一二三四五六七八九十0-9]+區)(?=[^0-9]*(?:大道|路|街))", "", text)


def _addr_road_tokens(address: str | None) -> list[str]:
    text = _strip_aux_locality_prefix(_strip_addr_admin(address))
    road_matches = re.findall(r"([^0-9巷弄號]{1,12}(?:大道|路|街)(?:[一二三四五六七八九十]+段)?)", text)
    road = _strip_aux_locality_prefix(road_matches[-1]) if road_matches else ""
    lane_m = re.search(r"([0-9]+巷)", text)
    alley_m = re.search(r"([0-9]+弄)", text)
    tokens: list[str] = []
    if road and lane_m and alley_m:
        tokens.append(road + lane_m.group(1) + alley_m.group(1))
    if road and lane_m:
        tokens.append(road + lane_m.group(1))
    if road:
        tokens.append(road)
        base = re.sub(r"[一二三四五六七八九十]+段$", "", road)
        if base and base != road:
            tokens.append(base)
    return list(dict.fromkeys([token for token in tokens if len(token) >= 2]))


def _addr_doorplate(address: str | None) -> str:
    m = re.search(r"([0-9]+(?:之[0-9]+)?號)", _addr_compact(address))
    return m.group(1) if m else ""


def _address_query_parts(text: str | None) -> dict:
    raw = _normalize_ascii_width(text).strip()
    cleaned = _LEAD_FILLER_RE.sub(' ', raw)
    compact = _addr_compact(cleaned)
    city, district = _addr_admin_tokens(compact)
    city = city.replace('臺', '台')
    if not city and district:
        city = _CITY_BY_DISTRICT_HINT.get(district, '')

    road_tokens = _addr_road_tokens(compact)
    road = road_tokens[-1] if road_tokens else ''
    lane_m = re.search(r'([0-9]+巷)', compact)
    alley_m = re.search(r'([0-9]+弄)', compact)
    doorplate = _addr_doorplate(compact)

    exact_tokens: list[str] = []
    if road and lane_m and alley_m:
        exact_tokens.append(road + lane_m.group(1) + alley_m.group(1))
    if road and lane_m:
        exact_tokens.append(road + lane_m.group(1))
    if road:
        exact_tokens.append(road)
    if lane_m:
        exact_tokens.append(lane_m.group(1))
    if alley_m:
        exact_tokens.append(alley_m.group(1))
    if doorplate:
        exact_tokens.append(doorplate)

    display = [p for p in [city, district, road, lane_m.group(1) if lane_m else '', alley_m.group(1) if alley_m else '', doorplate] if p]
    return {
        'raw': raw,
        'compact': compact,
        'city': city,
        'district': district,
        'road': road,
        'lane': lane_m.group(1) if lane_m else '',
        'alley': alley_m.group(1) if alley_m else '',
        'doorplate': doorplate,
        'exact_tokens': list(dict.fromkeys([p for p in exact_tokens if p])),
        'display_parts': list(dict.fromkeys(display)),
    }


def _fetch_active_v2_rows_by_id_prefix(id_card: str, limit: int = RESULT_LIMIT) -> list[dict]:
    clean = re.sub(r'[\s\-]', '', _normalize_ascii_width(id_card)).upper()
    if not clean:
        return []
    if len(clean) >= 10:
        return _fetch_active_v2_rows_by_ids([clean], limit)
    if not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    upper = _prefix_upper_bound(clean)
    if not upper:
        return []
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            f"{_active_v2_person_select_sql()} WHERE p.id_no >= ? AND p.id_no < ? LIMIT ?",
            (clean, upper, limit),
        ).fetchall()]


def _fetch_address_cache_candidate_rows(parts: dict, limit: int = RESULT_LIMIT, *, relaxed: bool = False) -> list[dict]:
    if not HOUSEPRO_ADDRESS_SEARCH_DB.exists() or HOUSEPRO_ADDRESS_SEARCH_DB.stat().st_size == 0:
        return []
    district = parts.get('district') or ''
    doorplate = parts.get('doorplate') or ''
    if not district or not doorplate:
        return []
    city = parts.get('city') or ''
    if relaxed:
        tokens = [parts.get('road') or '']
    else:
        tokens = [t for t in (parts.get('exact_tokens') or []) if t != doorplate]
    tokens = [t for t in tokens if t]

    if city:
        where = "city = ? AND district = ? AND doorplate = ?"
        params = [city, district, doorplate]
    else:
        where = "district = ? AND doorplate = ?"
        params = [district, doorplate]

    with sqlite3.connect(f"file:{HOUSEPRO_ADDRESS_SEARCH_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            f"""
            SELECT id_no, address, address_norm
            FROM address_search
            WHERE {where}
            LIMIT ?
            """,
            (*params, max(limit * 8, 80)),
        ).fetchall()]

    filtered = []
    for row in rows:
        address_norm = _addr_compact(row.get('address_norm') or row.get('address'))
        if tokens and not all(_addr_compact(token) in address_norm for token in tokens):
            continue
        filtered.append(row)
        if len(filtered) >= limit:
            break
    if not filtered:
        return []

    id_to_address = {row['id_no']: row.get('address') or '' for row in filtered if row.get('id_no')}
    active_rows = _fetch_active_v2_rows_by_ids(list(id_to_address), limit)
    for row in active_rows:
        matched_address = id_to_address.get(row.get('card_id'))
        if matched_address:
            row['address'] = matched_address
        row['source_type'] = 'active_v2_address_cache'
        row['source_tier'] = row.get('source_tier') or 'address-cache'
    return active_rows


def _fetch_usb_address_cache_candidate_rows(parts: dict, limit: int = RESULT_LIMIT, *, relaxed: bool = False) -> list[dict]:
    if not HOUSEPRO_USB_ADDRESS_SEARCH_DB.exists() or HOUSEPRO_USB_ADDRESS_SEARCH_DB.stat().st_size == 0:
        return []
    district = parts.get('district') or ''
    doorplate = parts.get('doorplate') or ''
    if not district or not doorplate:
        return []
    city = parts.get('city') or ''
    if relaxed:
        tokens = [parts.get('road') or '']
    else:
        tokens = [t for t in (parts.get('exact_tokens') or []) if t != doorplate]
    tokens = [t for t in tokens if t]

    if city:
        where = "city = ? AND district = ? AND doorplate = ?"
        params = [city, district, doorplate]
    else:
        where = "district = ? AND doorplate = ?"
        params = [district, doorplate]

    with sqlite3.connect(f"file:{HOUSEPRO_USB_ADDRESS_SEARCH_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            f"""
            SELECT id_no, name, kind, address, address_norm
            FROM usb_address_search
            WHERE {where}
            LIMIT ?
            """,
            (*params, max(limit * 12, 120)),
        ).fetchall()]

    out = []
    for row in rows:
        address_norm = _addr_compact(row.get('address_norm') or row.get('address'))
        if tokens and not all(_addr_compact(token) in address_norm for token in tokens):
            continue
        out.append({
            'name': row.get('name') or '',
            'card_id': row.get('id_no') or '',
            'tel_mobile': None,
            'tel_c': None,
            'tel_m': None,
            'address': row.get('address') or '',
            'birthday': None,
            'source_type': 'usb_address_cache',
            'source_tier': row.get('kind') or 'usb-address',
            'source_confidence': 'lead',
        })
        if len(out) >= limit:
            break
    return out


def _dedupe_candidate_rows(rows: list[dict], limit: int = RESULT_LIMIT) -> list[dict]:
    deduped: dict[str, dict] = {}
    for row in rows:
        key = "|".join([
            _clean_str(row.get('card_id')),
            _clean_str(row.get('name')),
            _addr_compact(row.get('address')),
        ])
        if key and key not in deduped:
            deduped[key] = row
        if len(deduped) >= limit:
            break
    return list(deduped.values())


def _core_address_match(master_addr: str | None, candidate_addr: str | None) -> tuple[bool, str]:
    master = _addr_compact(master_addr)
    candidate = _addr_compact(candidate_addr)
    if not master or not candidate:
        return False, "no_address"
    if len(candidate) < 10 or not _addr_doorplate(candidate):
        return False, "候選地址不足"
    if master == candidate or master in candidate:
        return True, "完整地址互含"
    m_city, m_dist = _addr_admin_tokens(master)
    c_city, c_dist = _addr_admin_tokens(candidate)
    if not (m_city and m_dist and m_city == c_city and m_dist == c_dist):
        return False, "縣市區不符"
    roads = _addr_road_tokens(master)
    door = _addr_doorplate(master)
    if roads and door and any(token in candidate for token in roads) and door in candidate:
        return True, "路名門牌核心命中"
    return False, "路名門牌未命中"


def _fmt_number(value, *, digits: int = 4) -> str:
    if value is None or value == '':
        return ''
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.{digits}f}".rstrip('0').rstrip('.')


def _fmt_area(value) -> str:
    if value is None or value == '':
        return ''
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def _wrap_display_line(prefix: str, text: str, *, width: int = TELEGRAM_LINE_WIDTH) -> list[str]:
    text = _clean_str(text)
    if not text:
        return [prefix.rstrip()]
    first_width = max(width - len(prefix), 1)
    lines = [prefix + text[:first_width]]
    text = text[first_width:]
    cont_prefix = ""
    while text:
        lines.append(cont_prefix + text[:width])
        text = text[width:]
    return lines


def _enrichment_label(source: str | None, confidence: str | None = None) -> str:
    source = (source or '').strip()
    confidence = (confidence or '').strip()
    source_labels = {
        'same_name_core_address_match': '地址身分補強',
        'strict_sql_identity_match': '嚴格身分補強',
        'master_scoped_relationship_resolution': '親屬候選補強',
        'official': '官方驗證',
        'manual': '人工確認',
    }
    confidence_labels = {
        'strict': '嚴格',
        'high': '高信心',
        'medium': '中信心',
        'low': '低信心',
    }
    label = source_labels.get(source, source)
    conf = confidence_labels.get(confidence, confidence)
    if label and conf:
        return f"{label}｜{conf}"
    return label or conf


def _fmt_money(value) -> str:
    return _fmt_number(value, digits=0)


def _land_detail_lines(row: dict) -> list[str]:
    lines: list[str] = []
    total_area = _fmt_area(row.get('total_area_ping'))
    owned_area = _fmt_area(row.get('actual_owned_area'))
    share_numer = _fmt_number(row.get('share_numer'), digits=2)
    share_denom = _fmt_number(row.get('share_denom'), digits=2)
    area_parts = []
    if total_area:
        area_parts.append(f"總{total_area}坪")
    if share_numer and share_denom:
        area_parts.append(f"持分{share_numer}/{share_denom}")
    if owned_area:
        area_parts.append(f"{owned_area}坪")
    if area_parts:
        if len(area_parts) >= 3:
            lines.append(f"📐{area_parts[0]}｜{area_parts[1]}")
            lines.append(f"  {area_parts[2]}")
        else:
            lines.append("📐" + "｜".join(area_parts))

    use_parts = [
        _clean_str(row.get('land_use_zone')),
        _clean_str(row.get('land_use_category')),
    ]
    use_parts = [part for part in use_parts if part]
    if use_parts:
        lines.append("🏷️ " + "｜".join(use_parts))
    return lines


def _registration_line(reg_date: str, reason: str) -> str:
    reg_date = _clean_str(reg_date)
    reason = _clean_str(reason)
    if reg_date and reason:
        return f"📅 登記：{reg_date}｜{reason}"
    if reg_date:
        return f"📅 登記日期：{reg_date}"
    if reason:
        return f"📅 登記原因：{reason}"
    return ""


def _missing_owner_data_line(owner_id: str, phone: str, extra_phones: list[str]) -> str:
    missing = []
    if not owner_id:
        missing.append("身分證")
    if not phone and not extra_phones:
        missing.append("電話")
    if not missing:
        return ""
    return "📌 待補：" + "、".join(missing)


def detect_query_type(text: str) -> str:
    """
    Unified Identity Query — 偵測查詢類型
    返回：'land_no' | 'id_card' | 'phone' | 'name' | 'address'
    """
    t = _strip_history_terms(_normalize_ascii_width(text).strip())

    # 明確地號優先；地址門牌的「號」不能壓過「地號」。
    if '地號' in t:
        return 'land_no'

    # 地址類優先：路名也常有「一段/二段」，不可先被地段規則吃掉。
    if any(token in t for token in ('路', '街', '大道', '巷', '弄')):
        return 'address'

    # 地號類：含「段」字
    if _SECTION_RE.search(t):
        return 'land_no'

    # 地號類：小段簡寫 + 地號，例如「三塊石170-25」「三塊石592」
    # 這是老蕭常用輸入法，主清冊會用 sub_section 去比對。
    compact = re.sub(r'\s+', '', t)
    compact = re.sub(r'三塊10', '三塊石', compact)
    if _LAND_SHORT_RE.match(compact):
        return 'land_no'

    # 身分證類：英數組合
    clean = re.sub(r'[-\s]', '', t)
    if _ID_CARD_RE.match(clean) or _ID_PART_RE.match(clean):
        return 'id_card'

    # 電話類：去除連字號/空白後；允許 Excel / 小白機漏前導 0
    clean_phone = re.sub(r'[\s\-]', '', t)
    if _PHONE_RE.match(clean_phone):
        return 'phone'

    # 地址類：含行政區名
    if _ROAD_RE.search(t) or _DISTRICT_RE.search(t):
        return 'address'

    # 姓名類：純中文 2–4 字（預設最後判斷）
    if re.match(r'^[一-鿿○]{2,6}(?:先生|小姐|女士)?$', t):
        return 'name'

    # 若含區/市但無路，也視為地址
    if _DISTRICT_RE.search(t):
        return 'address'

    return 'name'   # fallback

# ── query_logs 初始化 ────────────────────────────────────────────
def _ensure_query_logs():
    """確保 query_logs 資料表存在於 land_master.db"""
    with sqlite3.connect(str(MASTER_DB)) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS query_logs (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                ts            TEXT    NOT NULL,
                user_id       TEXT,
                query_text    TEXT,
                route_type    TEXT,
                hit_count     INTEGER DEFAULT 0,
                source_layer  TEXT
            )
        """)
        con.commit()

def _log_query(user_id, query_text: str, route_type: str,
               hit_count: int, source_layer: str):
    """寫入查詢 log（query_logs）"""
    try:
        _ensure_query_logs()
        ts = datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')
        with sqlite3.connect(str(MASTER_DB)) as con:
            con.execute(
                "INSERT INTO query_logs (ts, user_id, query_text, route_type, hit_count, source_layer) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ts, str(user_id) if user_id else None,
                 query_text, route_type, hit_count, source_layer)
            )
            con.commit()
    except Exception as e:
        print(f"[query_logs] write error: {e}")

def _ensure_crm_manual_overrides():
    with sqlite3.connect(str(MASTER_DB)) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS crm_manual_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                telegram_user_id TEXT,
                chat_id TEXT,
                source_query TEXT,
                target_name TEXT,
                target_id_no TEXT,
                field_type TEXT NOT NULL,
                action TEXT NOT NULL,
                value TEXT,
                note TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                source TEXT NOT NULL DEFAULT 'telegram',
                applied_to_land_master INTEGER NOT NULL DEFAULT 0
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_cmo_target_id ON crm_manual_overrides(target_id_no)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_cmo_target_name ON crm_manual_overrides(target_name)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_cmo_status ON crm_manual_overrides(status)")
        con.commit()

def _fetch_manual_overrides(target_id_no: str, target_name: str = '') -> list[dict]:
    if not MASTER_DB.exists():
        return []
    try:
        _ensure_crm_manual_overrides()
        with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            if target_id_no:
                rows = con.execute(
                    """
                    SELECT * FROM crm_manual_overrides
                    WHERE status = 'active'
                      AND target_id_no = ?
                    ORDER BY id DESC
                    LIMIT 10
                    """,
                    (target_id_no,)
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT * FROM crm_manual_overrides
                    WHERE status = 'active'
                      AND target_name = ?
                    ORDER BY id DESC
                    LIMIT 10
                    """,
                    (target_name,)
                ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []

def _fetch_manual_name_leads(name: str) -> list[dict]:
    if not MASTER_DB.exists() or not name:
        return []
    try:
        _ensure_crm_manual_overrides()
        with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                """
                SELECT * FROM crm_manual_overrides
                WHERE status = 'active'
                  AND target_name = ?
                  AND COALESCE(target_id_no, '') = ''
                ORDER BY id
                """,
                (name,)
            ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []

def _format_manual_overrides(rows: list[dict]) -> list[str]:
    lines: list[str] = []
    labels = {'mobile': '手機', 'phone': '電話', 'address': '地址', 'note': '備註',
              'company': '公司', 'email': 'Email', 'name': '姓名'}
    for row in rows[:5]:
        field = labels.get(row.get('field_type') or '', row.get('field_type') or '')
        action = row.get('action') or ''
        value = row.get('value') or ''
        note = row.get('note') or ''
        if action == 'add':
            lines.append(f"   📝 人工補充：{field} {value}")
        elif action == 'mark_wrong':
            lines.append(f"   📝 人工標記：{field}錯誤")
        elif action == 'note':
            lines.append(f"   📝 人工備註：{note or value}")
    return lines

def _manual_display_name(row: dict, overrides: list[dict]) -> str:
    name = _clean_str(row.get('name'))
    for r in overrides:
        if r.get('status') != 'active':
            continue
        if r.get('action') == 'add' and r.get('field_type') == 'name' and r.get('value'):
            return str(r.get('value')).strip()
    return name

def _apply_manual_overrides_to_display(row: dict, overrides: list[dict]) -> tuple[list[str], str]:
    wrong_fields = {
        r.get('field_type') for r in overrides
        if r.get('action') == 'mark_wrong'
    }
    phones: list[str] = []
    if 'mobile' not in wrong_fields:
        phones.extend(_phone_display_value(p) for p in [row.get('tel_mobile'), row.get('tel_m')] if p and str(p).strip())
    if 'phone' not in wrong_fields:
        phones.extend(_phone_display_value(p) for p in [row.get('tel_c')] if p and str(p).strip())
    for r in reversed(overrides):
        if r.get('action') == 'add' and r.get('field_type') in ('mobile', 'phone') and r.get('value'):
            value = str(r.get('value')).strip()
            if value and value not in phones:
                phones.insert(0, value)

    addr = _clean_str(row.get('address'))[:60]
    if 'address' in wrong_fields:
        addr = ''
    for r in reversed(overrides):
        if r.get('action') == 'add' and r.get('field_type') == 'address' and r.get('value'):
            addr = str(r.get('value')).strip()[:60]
    return phones, addr

def _manual_lead_to_candidate(name: str, rows: list[dict]) -> dict | None:
    if not rows:
        return None
    candidate = {
        'name': name,
        'card_id': '',
        'tel_mobile': '',
        'tel_c': '',
        'tel_m': '',
        'address': '',
        'score': 60,
        'reasons': ['人工註記'],
        'source_type': 'manual',
        'source_tier': '',
        'source_confidence': 'manual',
        '_manual_only': True,
    }
    for row in rows:
        if row.get('action') != 'add':
            continue
        field = row.get('field_type')
        value = (row.get('value') or '').strip()
        if not value:
            continue
        if field == 'mobile' and not candidate['tel_mobile']:
            candidate['tel_mobile'] = value
        elif field == 'phone' and not candidate['tel_c']:
            candidate['tel_c'] = value
        elif field == 'address' and not candidate['address']:
            candidate['address'] = value
    return candidate

def _fuzzy_source_label(row: dict) -> str:
    source_type = row.get('source_type') or ''
    tier = row.get('source_tier') or ''
    if source_type == 'manual' or row.get('_manual_only'):
        return '人工線索'
    if source_type == 'no_id_contacts':
        if row.get('lead_type') == 'broker_contact':
            return '仲介來源no-id線索'
        return '小白no-id線索'
    if tier:
        return f"小白{tier}級"
    if source_type == 'active_v2':
        return '小白active'
    return '小白A級'

# ── Display Layer 常數 ───────────────────────────────────────────
DISPLAY_PHONE_MAX   = 5   # 每人最多顯示電話筆數
DISPLAY_ADDR_MAX    = 5   # 每人最多顯示地址筆數
PAGE_SIZE           = 5   # Telegram 分頁每頁最多幾筆

# ── CRM Aggregation（Display Layer，不寫回主清冊）───────────────
def _clean_str(s) -> str:
    """去除空白、雜訊字元，空值回傳空字串"""
    if not s:
        return ''
    return str(s).strip()

def _aggregate_crm_rows(rows: list[dict]) -> list[dict]:
    """
    Display Layer aggregation：同 card_id 合併多筆 CRM 記錄。
    電話（tel_mobile/tel_c/tel_m）去重後合併。
    地址去重後合併。
    姓名取第一筆（同 card_id 姓名應相同）。
    不寫回任何 DB，純顯示用。
    """
    from collections import defaultdict, OrderedDict
    buckets: dict[str, dict] = OrderedDict()  # card_id → aggregated

    for r in rows:
        cid = _clean_str(r.get('card_id')) or '__no_id__'
        overrides = _fetch_manual_overrides(cid, _clean_str(r.get('name'))) if cid else []
        display_name = _manual_display_name(r, overrides)
        if cid not in buckets:
            buckets[cid] = {
                'name':     display_name,
                'card_id':  _clean_str(r.get('card_id')),
                'phones':   [],   # 手機優先，市話其次
                'addrs':    [],
                'source':   _clean_str(r.get('source')),
                'has_land': bool(r.get('_has_land')),  # 主清冊有土地（排序 signal，非 verified）
            }
        bucket = buckets[cid]
        if display_name and bucket.get('name') != display_name:
            bucket['name'] = display_name
        if r.get('_has_land'):
            bucket['has_land'] = True  # 同 card_id 任一 row 有土地即標記
        # 合併電話：手機（09xx）優先，市話其次，去重
        mobiles  = [_clean_str(r.get(f)) for f in ('tel_mobile', 'tel_m')]
        landline = [_clean_str(r.get('tel_c'))]
        for raw_phone in mobiles + landline:
            p = _phone_display_value(raw_phone)
            if p and p not in bucket['phones']:
                if p.startswith('09') and any(not b.startswith('09') for b in bucket['phones']):
                    # 手機插在市話前面
                    insert_at = next((i for i, b in enumerate(bucket['phones']) if not b.startswith('09')), len(bucket['phones']))
                    bucket['phones'].insert(insert_at, p)
                else:
                    bucket['phones'].append(p)
        # 合併地址（去重，截前 80 字元再比對）
        addr = _clean_str(r.get('address'))[:80]
        if addr and addr not in bucket['addrs']:
            bucket['addrs'].append(addr)

    return list(buckets.values())

# ── 格式化工具 ────────────────────────────────────────────────────
def _fmt_master_card(row: dict) -> str:
    """主清冊單筆卡片（分行顯示）"""
    city     = row.get('city') or ''
    district = row.get('district') or ''
    section  = row.get('section_raw') or ''
    sub      = row.get('sub_section') or ''
    land_no  = row.get('land_no_raw') or ''
    owner    = row.get('owner_name') or '—'
    owner_id = (row.get('owner_id_full') or row.get('owner_id_masked') or '').strip()
    phone    = _phone_display_value(_clean_str(row.get('phone')))
    mobile   = _phone_display_value(_clean_str(row.get('enriched_mobile')))
    landline = _phone_display_value(_clean_str(row.get('enriched_landline')))
    company_phone = _phone_display_value(_clean_str(row.get('enriched_company_phone')))
    address  = _clean_str(row.get('address'))[:80]
    secondary_address = _clean_str(row.get('enriched_secondary_address'))[:80]
    contact_note = _clean_str(row.get('enriched_contact_note'))[:NOTE_DISPLAY_MAX]
    is_sold  = row.get('is_sold')
    note     = row.get('note') or ''
    reg_date = row.get('reg_date') or ''
    reason   = row.get('reg_reason') or ''
    enrichment_source = row.get('enrichment_source') or ''
    enrichment_confidence = row.get('enrichment_confidence') or ''

    sec_full = f"{section}{sub}" if sub else section
    sold_tag = ' ❌已售出' if str(is_sold) in ('1', '1.0', 'True') else ''

    lines = [
        f"📍 地籍：{city}{district}｜{sec_full}｜{land_no}地號{sold_tag}",
        f"👤 地主：{owner}",
    ]
    if owner_id:
        lines.append(f"🪪 身分證/統編：{owner_id}")
    if phone:
        lines.append(f"📞 電話：{phone}")
    extra_phones = []
    if mobile and mobile != phone:
        extra_phones.append(f"手機：{mobile}")
    if landline and landline != phone:
        extra_phones.append(f"市話：{landline}")
    if company_phone:
        extra_phones.append(f"公司/分機：{company_phone}")
    if extra_phones:
        lines.append("☎️ 補強聯絡：" + "｜".join(extra_phones))
    missing_line = _missing_owner_data_line(owner_id, phone, extra_phones)
    if missing_line:
        lines.append(missing_line)
    if address:
        lines.append(f"🏠 地主地址：{address}")
    if secondary_address and secondary_address != address:
        lines.append(f"🏠 第二地址：{secondary_address}")
    lines.extend(_land_detail_lines(row))
    reg_line = _registration_line(reg_date, reason)
    if reg_line:
        lines.append(reg_line)
    if note:
        lines.append(f"📝 備註：{note[:NOTE_DISPLAY_MAX]}")
    if enrichment_source:
        lines.append(f"🧩 補強：{_enrichment_label(enrichment_source, enrichment_confidence)}")
    lines.append("─" * 16)
    return '\n'.join(lines)

def _fmt_crm_card(agg: dict, idx: int, *, admin: bool = False) -> str:
    """
    CRM 聚合卡片（分行顯示，電話/地址各自條列）。
    Display Layer only，不寫回 DB。
    """
    name    = agg.get('name') or '—'
    card_id = _mask_id(agg.get('card_id'), admin=admin)
    phones  = agg.get('phones', [])[:DISPLAY_PHONE_MAX]
    addrs   = agg.get('addrs',  [])[:DISPLAY_ADDR_MAX]

    lines = [f"👤 [{idx}] {name}　身分證：{card_id}"]

    if phones:
        lines.append("📞 電話：")
        lines += [f"  • {p}" for p in phones]
    else:
        lines.append("📞 電話：—")

    if addrs:
        lines.append("🏠 地址：")
        lines += [f"  • {a[:60]}" for a in addrs]
    else:
        lines.append("🏠 地址：—")

    lines.append("─" * 16)
    return '\n'.join(lines)

# 舊介面保留（供少數手動測試/文件範例使用）
def _fmt_crm_row(r: dict, idx: int, *, admin: bool = False) -> str:
    """單筆 CRM row 格式（id_card/phone/name/address route 的非聚合路徑，已改用 _fmt_crm_card）"""
    name    = r.get('name') or '—'
    card_id = _mask_id(r.get('card_id'), admin=admin)
    phones  = [_phone_display_value(p) for p in [r.get('tel_mobile'), r.get('tel_c'), r.get('tel_m')]
               if p and str(p).strip()]
    addr    = _clean_str(r.get('address'))[:60]
    lines   = [f"👤 [{idx}] {name}　身分證：{card_id}"]
    if phones:
        lines.append("📞 電話：")
        lines += [f"  • {p}" for p in phones]
    else:
        lines.append("📞 電話：—")
    lines.append(f"🏠 地址：{addr or '—'}")
    lines.append("─" * 16)
    return '\n'.join(lines)

def _second_layer_candidate_lines(land_master_id) -> list[str]:
    """Return medium-confidence candidate clues for a master row; display only."""
    if not land_master_id:
        return []
    try:
        with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            exists = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='land_master_identity_candidates'"
            ).fetchone()
            if not exists:
                return []
            columns = {row[1] for row in con.execute("PRAGMA table_info(land_master_identity_candidates)")}
            phone_expr = "candidate_phone" if "candidate_phone" in columns else "'' AS candidate_phone"
            phone_kind_expr = "candidate_phone_kind" if "candidate_phone_kind" in columns else "'' AS candidate_phone_kind"
            rows = con.execute(
                f"""
                SELECT candidate_name, candidate_id_full, {phone_expr}, {phone_kind_expr},
                       candidate_address, match_level, score, review_status, evidence_note
                FROM land_master_identity_candidates
                WHERE land_master_id = ?
                  AND status = 'active'
                  AND review_status IN ('pending', 'needs_official_check')
                ORDER BY score DESC, created_at DESC
                LIMIT 3
                """,
                (land_master_id,),
            ).fetchall()
    except sqlite3.Error:
        return []
    if not rows:
        return []
    lines = ["🧭 第二層候選（未確認本人）："]
    for row in rows:
        candidate_id = row["candidate_id_full"] or ""
        phone = _phone_display_value(row["candidate_phone"] or "")
        phone_kind = f" [{row['candidate_phone_kind']}]" if row["candidate_phone_kind"] else ""
        bits = [
            f"{row['candidate_name'] or '—'}",
            candidate_id,
            f"score={row['score']}" if row["score"] is not None else "",
            row["review_status"] or "",
        ]
        lines.append(f"  • {'｜'.join(bit for bit in bits if bit)}")
        if phone:
            lines.append(f"    電話：{phone}{phone_kind}")
        if row["candidate_address"]:
            lines.append(f"    地址：{str(row['candidate_address'])[:60]}")
        relation_lines = _candidate_relationship_hint_lines(candidate_id)
        lines.extend([f"    {line}" for line in relation_lines])
        if row["evidence_note"]:
            lines.append(f"    理由：{str(row['evidence_note'])[:80]}")
    return lines


def _relation_label(raw: str | None) -> str:
    text = (raw or "").strip()
    if "parent_or_upper_male" in text:
        return "父親/上層"
    if "parent_or_upper_female" in text:
        return "母親/上層"
    if "spouse" in text:
        return "配偶"
    if text.startswith("reverse_slot") and "_" in text:
        return text.rsplit("_", 1)[-1] or "家戶"
    return text or "家戶"


def _candidate_relationship_hint_lines(candidate_id: str, *, limit: int = 4) -> list[str]:
    """Small relationship summary for second-layer candidates; read-only evidence only."""
    candidate_id = _clean_str(candidate_id).upper()
    if not candidate_id or not HOUSEPRO_DERIVED_REL_DB.exists():
        return []
    try:
        with sqlite3.connect(f"file:{HOUSEPRO_DERIVED_REL_DB}?mode=ro", uri=True, timeout=5) as con:
            con.row_factory = sqlite3.Row
            spouse_rows = con.execute(
                """
                SELECT spouse_id_no AS id_no, spouse_name AS name, confidence AS label
                FROM spouse_edges
                WHERE person_id_no = ? AND COALESCE(spouse_name, spouse_id_no, '') <> ''
                UNION ALL
                SELECT person_id_no AS id_no, person_name AS name, confidence AS label
                FROM spouse_edges
                WHERE spouse_id_no = ? AND COALESCE(person_name, person_id_no, '') <> ''
                LIMIT ?
                """,
                (candidate_id, candidate_id, limit),
            ).fetchall()
            parent_rows = con.execute(
                """
                SELECT parent_id_no AS id_no, parent_name AS name, parent_role_hint AS label
                FROM parent_child_edges
                WHERE child_id_no = ? AND COALESCE(parent_name, parent_id_no, '') <> ''
                UNION ALL
                SELECT child_id_no AS id_no, child_name AS name, '子女' AS label
                FROM parent_child_edges
                WHERE parent_id_no = ? AND COALESCE(child_name, child_id_no, '') <> ''
                LIMIT ?
                """,
                (candidate_id, candidate_id, limit),
            ).fetchall()
            household_rows = con.execute(
                """
                SELECT related_id_no AS id_no, related_name AS name, household_role AS label
                FROM household_edges
                WHERE person_id_no = ? AND COALESCE(related_name, related_id_no, '') <> ''
                UNION ALL
                SELECT person_id_no AS id_no, person_name AS name, household_role AS label
                FROM household_edges
                WHERE related_id_no = ? AND COALESCE(person_name, person_id_no, '') <> ''
                LIMIT ?
                """,
                (candidate_id, candidate_id, limit),
            ).fetchall()
    except sqlite3.Error:
        return []

    def fmt(row: sqlite3.Row) -> str:
        name = _clean_str(row["name"])
        rel_id = _clean_str(row["id_no"]).upper()
        label = _relation_label(row["label"])
        bits = [name or rel_id or "未具名", rel_id if rel_id and rel_id != candidate_id else ""]
        return f"{label}:{' '.join(bit for bit in bits if bit)}"

    groups = []
    if spouse_rows:
        groups.append("配偶/婚姻 " + "；".join(dict.fromkeys(fmt(r) for r in spouse_rows[:2])))
    if parent_rows:
        groups.append("父母/子女 " + "；".join(dict.fromkeys(fmt(r) for r in parent_rows[:3])))
    if household_rows:
        groups.append("家戶 " + "；".join(dict.fromkeys(fmt(r) for r in household_rows[:3])))
    return [f"親屬線索：{text[:90]}" for text in groups[:2]]


def _same_name_core_address_candidate_lines(master_row: dict, *, limit: int = 3) -> list[str]:
    """Show exact-name + core-address HousePro candidates when master identity data is missing."""
    owner = _clean_str(master_row.get("owner_name"))
    master_addr = _clean_str(master_row.get("address"))
    if not owner or not master_addr or not _housepro_available():
        return []
    try:
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                f"""
                SELECT {CRM_SELECT}
                FROM owner_contacts
                WHERE name = ?
                ORDER BY id_no, contact_id
                LIMIT 80
                """,
                (owner,),
            ).fetchall()
    except sqlite3.Error:
        return []

    owner_id = _clean_str(master_row.get("owner_id_full") or master_row.get("owner_id_masked")).upper()
    seen: set[str] = set()
    matches: list[tuple[sqlite3.Row, str]] = []
    for row in rows:
        candidate_id = _clean_str(row["card_id"]).upper()
        if not candidate_id or candidate_id in seen or candidate_id == owner_id:
            continue
        ok, reason = _core_address_match(master_addr, row["address"])
        if not ok:
            continue
        seen.add(candidate_id)
        matches.append((row, reason))
        if len(matches) >= limit:
            break
    if not matches:
        return []

    lines = ["🧭 同名核心地址候選（高信心，未寫入）："]
    for row, reason in matches:
        phones = [
            _phone_display_value(row["tel_mobile"]),
            _phone_display_value(row["tel_c"]),
            _phone_display_value(row["tel_m"]),
        ]
        phones = [p for p in phones if p]
        bits = [
            row["name"] or "—",
            row["card_id"] or "",
            f"電話 {phones[0]}" if phones else "",
        ]
        lines.append(f"  • {'｜'.join(bit for bit in bits if bit)}")
        if row["address"]:
            lines.append(f"    地址：{str(row['address'])[:60]}")
        lines.append(f"    理由：{reason}；村里鄰/工業區/樓層差異不降級")
    return lines


def _fmt_owner_page(master_row: dict, page_num: int, total_pages: int) -> str:
    """
    格式化單一持分人頁面（Display Layer，不寫回 DB）。
    page_num 從 0 開始，顯示時 +1。
    """
    city     = master_row.get('city') or ''
    district = master_row.get('district') or ''
    section  = master_row.get('section_raw') or ''
    sub      = master_row.get('sub_section') or ''
    land_no  = master_row.get('land_no_raw') or ''
    owner    = master_row.get('owner_name') or '—'
    owner_id = (master_row.get('owner_id_full') or master_row.get('owner_id_masked') or '').strip()
    phone    = _phone_display_value(_clean_str(master_row.get('phone')))
    mobile   = _phone_display_value(_clean_str(master_row.get('enriched_mobile')))
    landline = _phone_display_value(_clean_str(master_row.get('enriched_landline')))
    company_phone = _phone_display_value(_clean_str(master_row.get('enriched_company_phone')))
    address  = _clean_str(master_row.get('address'))[:80]
    secondary_address = _clean_str(master_row.get('enriched_secondary_address'))[:80]
    contact_note = _clean_str(master_row.get('enriched_contact_note'))[:NOTE_DISPLAY_MAX]
    reg_date = master_row.get('reg_date') or ''
    reason   = master_row.get('reg_reason') or ''
    is_sold  = master_row.get('is_sold')
    note     = master_row.get('note') or ''
    sys_status = (master_row.get('sys_status') or '').strip()
    sys_judgment = master_row.get('sys_judgment') or ''
    enrichment_source = master_row.get('enrichment_source') or ''
    enrichment_confidence = master_row.get('enrichment_confidence') or ''

    sec_full  = f"{section}{sub}" if sub else section
    sold_tag  = ' ❌ 已售出' if str(is_sold) in ('1', '1.0', 'True') else ''
    archived_tag = '【封存舊地號】' if sys_status.startswith('archived_') else ''
    lines = [
        f"📍{city}{district}｜{sec_full}",
        f"{land_no}地號{sold_tag}{archived_tag}",
        f"👤{owner}" + (f"｜{owner_id}" if owner_id else ""),
    ]
    if phone:
        lines.append(f"☎️{phone}")
    extra_phones = []
    if mobile and mobile != phone:
        extra_phones.append(f"手機：{mobile}")
    if landline and landline != phone:
        extra_phones.append(f"市話：{landline}")
    if company_phone:
        extra_phones.append(f"公司/分機：{company_phone}")
    if extra_phones:
        lines.append("☎️ " + "｜".join(extra_phones))
    missing_line = _missing_owner_data_line(owner_id, phone, extra_phones)
    if missing_line:
        lines.append(missing_line)
    if address:
        lines.extend(_wrap_display_line("🏠", address))
    if secondary_address and secondary_address != address:
        lines.extend(_wrap_display_line("🏠第二：", secondary_address))
    lines.extend(_land_detail_lines(master_row))
    reg_line = _registration_line(reg_date, reason)
    if reg_line:
        lines.append(reg_line)
    if note:
        lines.append(f"📝 備註：{note[:NOTE_DISPLAY_MAX]}")
    if archived_tag and sys_judgment:
        lines.append(f"📦 封存原因：{sys_judgment[:NOTE_DISPLAY_MAX]}")
    if enrichment_source:
        lines.append(f"🧩 {_enrichment_label(enrichment_source, enrichment_confidence)}")
    if contact_note:
        lines.append(f"🧾 {contact_note}")
    lines.extend(_same_name_core_address_candidate_lines(master_row))
    lines.extend(_second_layer_candidate_lines(master_row.get('id')))

    return '\n'.join(lines)

def build_owner_pages(text: str, *, admin: bool = False) -> list[str]:
    """
    land_no 查詢 → 每位持分人一頁，供 Telegram 分頁顯示。
    Display Layer only，不寫回 DB。
    CRM 候選綁定單一 owner row（per-row binding）。
    """
    from query_land_master import parse_master_query
    include_history = bool(_HISTORY_QUERY_RE.search(text or ''))
    params = parse_master_query(text)
    if not params:
        return ["請提供地段，例如：中運段45\n查全部歷史地主可輸入：歷史 中運段45"]

    conditions, values = [], []
    if params.get('section'):
        conditions.append("normalized_section = ?")
        values.append(params['section'])
    if params.get('sub_section'):
        conditions.append("sub_section LIKE ?")
        values.append(f"%{params['sub_section']}%")
    if params.get('land_no'):
        conditions.append("land_no_raw = ?")
        values.append(params['land_no'])
    if params.get('city'):
        conditions.append("city LIKE ?")
        values.append(f"%{params['city']}%")
    if params.get('district'):
        conditions.append("district LIKE ?")
        values.append(f"%{params['district']}%")

    if not conditions:
        return ["請提供地段，例如：中運段45\n查全部歷史地主可輸入：歷史 中運段45"]

    source_table = "land_master" if include_history else MASTER_ACTIVE_VIEW
    limit = HISTORY_RESULT_LIMIT if include_history else RESULT_LIMIT
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:  # 唯讀
        con.row_factory = sqlite3.Row
        if not include_history:
            source_table = _master_active_source(con)
            select_cols = MASTER_DISPLAY_SELECT
        else:
            select_cols = """
                id, city, district, section_raw, sub_section, land_no_raw,
                owner_name, owner_id_masked, owner_id_full, phone, address, is_sold, note,
                reg_date, reg_reason, sys_status, sys_judgment,
                share_numer, share_denom, total_area_ping, actual_owned_area,
                announced_value, announced_land_price, announced_value_ym, announced_land_price_ym,
                land_use_zone, land_use_category,
                owner_name AS raw_owner_name, owner_id_full AS raw_owner_id_full,
                NULL AS enriched_name, NULL AS enriched_id_full, NULL AS enriched_phone, NULL AS enriched_address,
                NULL AS enriched_mobile, NULL AS enriched_landline, NULL AS enriched_company_phone,
                NULL AS enriched_secondary_address, NULL AS enriched_contact_note,
                NULL AS enrichment_source, NULL AS enrichment_confidence, NULL AS enrichment_evidence_note
            """
        sql = f"""
            SELECT {select_cols}
            FROM {source_table}
            WHERE {' AND '.join(conditions)}
            ORDER BY id
            LIMIT {limit}
        """
        rows = [dict(r) for r in con.execute(sql, values).fetchall()]

    hp_rows = []
    if not include_history:
        hp_rows = _dedupe_housepro_new_holdings(_fetch_housepro_new_holdings_by_land_params(params, RESULT_LIMIT))

    if not rows and not hp_rows:
        return ["主清冊與HousePro新增索引均查無資料，請確認地段/地號格式。"]

    pages = []
    if rows:
        rows.sort(key=lambda r: (_reg_date_sort_key(r.get('reg_date')), r.get('id') or 0), reverse=True)
        if not include_history:
            latest_key = max(_reg_date_sort_key(r.get('reg_date')) for r in rows)
            rows = [r for r in rows if _reg_date_sort_key(r.get('reg_date')) == latest_key]
        else:
            rows = rows[:HISTORY_RESULT_LIMIT]
        for i, row in enumerate(rows):
            pages.append(_fmt_owner_page(row, i, len(rows)))
    if hp_rows:
        hp_cards = _housepro_new_holding_cards(hp_rows)
        hp_header = f"🏡【HousePro新增土地/建物】地號查詢：{len(hp_cards)} 筆"
        pages.extend(_build_pages("", [], hp_header, hp_cards, land_first=True))

    return pages

def build_name_owner_pages(text: str, *, admin: bool = False) -> list[str]:
    """
    姓名查詢以 Layer 1 補強視圖為主，並併列 HousePro 20260723 新土地/建物持有索引。
    HousePro 新持有只做查人判斷線索，不覆蓋大總表現況。
    """
    raw_name = text.strip()
    stripped_name = re.sub(r'(?:先生|小姐|女士)$', '', raw_name)
    name_candidates = []
    for candidate in (raw_name, stripped_name):
        if candidate and candidate not in name_candidates:
            name_candidates.append(candidate)
    if not name_candidates:
        return ["請提供姓名，例如：陳明為"]

    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        source = _master_active_source(con)
        name_col = "display_owner_name" if source == MASTER_ACTIVE_VIEW else "owner_name"
        rows: list[dict] = []
        matched_name = name_candidates[0]
        for candidate in name_candidates:
            rows = [dict(r) for r in con.execute(
                f"SELECT {_master_display_select(source)} "
                f"FROM {source} WHERE {name_col} = ? "
                "ORDER BY id LIMIT ?",
                (candidate, RESULT_LIMIT)
            ).fetchall()]
            if rows:
                matched_name = candidate
                break

    hp_rows: list[dict] = []
    hp_matched_name = matched_name
    for candidate in name_candidates:
        hp_rows = _dedupe_housepro_new_holdings(_fetch_housepro_new_holdings_by_names([candidate], RESULT_LIMIT))
        if hp_rows:
            hp_matched_name = candidate
            break

    if not rows and not hp_rows:
        return [f"主清冊與HousePro新增索引均查無姓名「{raw_name}」。"]

    pages = []
    if rows:
        rows.sort(key=lambda r: (_reg_date_sort_key(r.get('reg_date')), r.get('id') or 0), reverse=True)
        for i, row in enumerate(rows):
            pages.append(_fmt_owner_page(row, i, len(rows)))
    if hp_rows:
        hp_cards = _housepro_new_holding_cards(hp_rows)
        hp_header = f"🏡【HousePro新增土地/建物】姓名「{hp_matched_name}」：{len(hp_cards)} 筆"
        pages.extend(_build_pages("", [], hp_header, hp_cards, land_first=True))
    return pages

# ── Paged Display Layer（build_query_pages / build_owner_pages / build_lead_query_pages）──
#
# 共用分頁基礎：
#   每頁最多 PAGE_SIZE 筆 CRM 卡片。
#   持有土地 ≤ PAGE_SIZE → 附在最後一頁 CRM；> PAGE_SIZE → 額外分頁。
#   所有卡片由各 route 的 _items_* 函式產生。

def _build_pages(crm_header: str, crm_cards: list[str],
                 land_header: str = '', land_cards: list[str] = None,
                 *, land_first: bool = False) -> list[str]:
    """
    把 CRM 卡片 + 持有土地卡片組裝成分頁 list[str]。
    每頁頁首顯示「第 X/Y 頁，共 Z 筆」。
    若 ≤ PAGE_SIZE 全部放一頁，不顯示頁碼。

    land_first=True（name route 專用）：土地頁優先排在第 1 頁，CRM 頁接在後面。
    """
    land_cards = land_cards or []

    def render_page(header: str, cards: list[str], idx: int, total: int, item_count: int) -> str:
        if total > 1:
            hdr = f"{header}\n第 {idx + 1}/{total} 頁，共 {item_count} 筆\n{'─' * 16}"
        else:
            hdr = header + "\n" + "─" * 16
        return hdr + "\n" + "\n".join(cards)

    if land_first and land_cards:
        # ── 土地先顯示（name route）──
        raw_pages: list[tuple[str, list[str], int]] = []
        l_chunks = [land_cards[i:i + PAGE_SIZE] for i in range(0, len(land_cards), PAGE_SIZE)]
        for chunk in l_chunks:
            raw_pages.append((land_header, chunk, len(land_cards)))
        # ── CRM 接在後面 ──
        if crm_cards:
            chunks = [crm_cards[i:i + PAGE_SIZE] for i in range(0, len(crm_cards), PAGE_SIZE)]
            for chunk in chunks:
                raw_pages.append((crm_header, chunk, len(crm_cards)))
        total_pages = len(raw_pages)
        return [
            render_page(header, cards, idx, total_pages, item_count)
            for idx, (header, cards, item_count) in enumerate(raw_pages)
        ]

    # ── 原始排版（CRM 先，土地附末頁）──
    raw_pages: list[tuple[str, list[str], int]] = []
    chunks = [crm_cards[i:i + PAGE_SIZE] for i in range(0, max(len(crm_cards), 1), PAGE_SIZE)]
    total  = len(chunks)
    for i, chunk in enumerate(chunks):
        is_last = (i == total - 1)
        page_cards = list(chunk)
        # 持有土地 ≤ PAGE_SIZE → 附在最後一頁
        if is_last and land_cards and len(land_cards) <= PAGE_SIZE:
            page_cards.append(f"\n{land_header}\n" + "\n".join(land_cards))
        raw_pages.append((crm_header, page_cards, len(crm_cards)))

    # ── 持有土地額外分頁（>PAGE_SIZE）──
    if land_cards and len(land_cards) > PAGE_SIZE:
        l_chunks = [land_cards[i:i + PAGE_SIZE] for i in range(0, len(land_cards), PAGE_SIZE)]
        for chunk in l_chunks:
            raw_pages.append((land_header, chunk, len(land_cards)))

    total_pages = len(raw_pages)
    return [
        render_page(header, cards, idx, total_pages, item_count)
        for idx, (header, cards, item_count) in enumerate(raw_pages)
    ]

def _crm_agg_cards(crm_rows: list[dict], *, admin: bool = False) -> list[str]:
    """CRM 原始 rows → aggregate → 格式化成卡片 list（Display Layer）"""
    return [_fmt_crm_card(a, i + 1, admin=admin)
            for i, a in enumerate(_aggregate_crm_rows(crm_rows))]

def _fmt_no_id_card(row: dict, idx: int) -> str:
    phones = [
        _phone_display_value(row.get('phone')),
        _phone_display_value(row.get('mobile')),
    ]
    phones = [p for p in phones if p]
    source_parts = [
        _clean_str(row.get('source_db_path')),
        _clean_str(row.get('source_table')),
        _clean_str(row.get('source_pk')),
    ]
    source = " / ".join([p for p in source_parts if p])
    lead_label = '仲介來源no-id線索' if row.get('lead_type') == 'broker_contact' else '無有效身分證聯絡線索'
    return (
        f"{idx}. {row.get('name') or '—'}｜{lead_label}\n"
        f"   📞 {' / '.join(phones) if phones else '—'}\n"
        f"   🏠 {_clean_str(row.get('address')) or '—'}\n"
        f"   來源：{source or '—'}｜{row.get('cardid_type') or '—'}｜{row.get('id_no_raw') or '—'}\n"
        f"   ⚠️ 只供線索查詢 / 人工追人，不可當本人身份"
    )

def _no_id_cards(rows: list[dict], *, start: int = 1) -> list[str]:
    return [_fmt_no_id_card(row, start + i) for i, row in enumerate(rows)]

def _fmt_lead_candidate_card(row: dict, idx: int, *, admin: bool = False) -> str:
    source_type = row.get('source_type') or 'unknown'
    source_label = {
        'owner_contacts': 'CRM',
        'active_v2': 'active v2',
        'no_id_contacts': 'no-id',
    }.get(source_type, source_type)
    card_raw = _clean_str(row.get('card_id'))
    overrides = _fetch_manual_overrides(card_raw, _clean_str(row.get('name'))) if card_raw else []
    name = _manual_display_name(row, overrides) or '—'
    card_id = _mask_id(card_raw, admin=admin) if card_raw else '—'
    phones = [
        _phone_display_value(row.get('tel_mobile')),
        _phone_display_value(row.get('tel_c')),
        _phone_display_value(row.get('tel_m')),
    ]
    phones = [p for p in dict.fromkeys(phones) if p]
    address = _clean_str(row.get('address'))
    score = row.get('_lead_score') or 0
    reasons = row.get('_lead_reasons') or []
    lines = [
        f"{idx}. {name}｜{source_label}｜{score}分",
        f"   身分證/統編：{card_id}",
        f"   📞 {' / '.join(phones) if phones else '—'}",
        f"   🏠 {address or '—'}",
    ]
    if reasons:
        lines.append("   命中：" + "、".join(reasons[:4]))
    if source_type == 'no_id_contacts':
        source_parts = [
            _clean_str(row.get('source_table')),
            _clean_str(row.get('source_pk')),
        ]
        lines.append("   ⚠️ no-id 線索，只供人工確認" + (f"｜{' / '.join([p for p in source_parts if p])}" if any(source_parts) else ""))
    lines.append("─" * 16)
    return "\n".join(lines)

def _lead_candidate_cards(rows: list[dict], *, admin: bool = False) -> list[str]:
    return [_fmt_lead_candidate_card(row, i + 1, admin=admin) for i, row in enumerate(rows)]

def _prefix_upper_bound(prefix: str) -> str:
    """Return an exclusive upper bound for an indexed SQLite prefix range."""
    if not prefix:
        return prefix
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)

def _address_doorplate_prefix(address: str) -> str:
    addr = _clean_str(address)
    if not addr:
        return ''
    m = re.match(r'(.+?號)', addr)
    return m.group(1) if m else ''

def _reverse_contact_label(row: dict, *, admin: bool) -> str:
    raw_id = _clean_str(row.get('card_id'))
    overrides = _fetch_manual_overrides(raw_id, _clean_str(row.get('name'))) if raw_id else []
    name = _manual_display_name(row, overrides) or '—'
    card = _mask_id(raw_id, admin=admin) if raw_id else '—'
    phone = _phone_display_value(row.get('tel_mobile')) or _phone_display_value(row.get('tel_c')) or ''
    suffix = f"｜{phone}" if phone else ''
    return f"{name} {card}{suffix}"

def _fetch_active_reverse_by_address(address: str, limit: int = 12) -> list[dict]:
    if not address or not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    prefix = _address_doorplate_prefix(address)
    if not prefix:
        return []
    upper = _prefix_upper_bound(prefix)
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            f"""
            SELECT p.name,
                   p.id_no AS card_id,
                   {_active_v2_contact_row_expr('mobile')} AS tel_mobile,
                   {_active_v2_contact_row_expr('phone')} AS tel_c,
                   NULL AS tel_m,
                   c.value AS address,
                   'active_v2_reverse' AS source_type,
                   p.best_source_tier AS source_tier,
                   p.confidence AS source_confidence,
                   p.birthday AS birthday
            FROM active_contact_methods c INDEXED BY idx_acm_kind_value
            JOIN active_people p ON p.id_no = c.id_no
            WHERE c.kind = 'address'
              AND c.value >= ?
              AND c.value < ?
            ORDER BY CASE WHEN c.value = ? THEN 0 ELSE 1 END, c.value, p.name
            LIMIT ?
            """,
            (prefix, upper, address, limit),
        ).fetchall()]

def _fetch_active_reverse_by_phone(phone: str, limit: int = 12) -> list[dict]:
    variants = _phone_lookup_variants(phone)
    if not variants or not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    placeholders = ",".join("?" for _ in variants)
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        id_rows = con.execute(
            f"""
            SELECT DISTINCT id_no
            FROM active_contact_methods INDEXED BY idx_acm_value
            WHERE value IN ({placeholders})
              AND kind IN ('phone', 'mobile')
            LIMIT ?
            """,
            (*variants, limit),
        ).fetchall()
    return _fetch_active_v2_rows_by_ids([r["id_no"] for r in id_rows], limit)

def _fetch_relation_reverse_values(kind: str, value: str, limit: int = 8) -> list[dict]:
    if not value or not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    if kind == 'address':
        prefix = _address_doorplate_prefix(value)
        if not prefix:
            return []
        where = "kind = 'address' AND value >= ? AND value < ?"
        params = [prefix, _prefix_upper_bound(prefix)]
    else:
        variants = _phone_lookup_variants(value)
        if not variants:
            return []
        placeholders = ",".join("?" for _ in variants)
        where = f"kind IN ('phone', 'mobile') AND value IN ({placeholders})"
        params = variants
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        if not _active_v2_table_exists(con, "active_relationship_contact_methods"):
            return []
        return [dict(r) for r in con.execute(
            f"""
            SELECT person_id_no AS card_id,
                   related_name AS name,
                   related_id_no,
                   relation_type,
                   relation_scope,
                   kind,
                   value
            FROM active_relationship_contact_methods
            WHERE {where}
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()]

def _lead_reverse_summary_cards(rows: list[dict], *, admin: bool = False) -> list[str]:
    cards: list[str] = []
    seen_targets: set[tuple[str, str]] = set()
    for row in rows[:3]:
        address = _clean_str(row.get('address'))
        phones = [
            _phone_display_value(row.get('tel_mobile')),
            _phone_display_value(row.get('tel_c')),
            _phone_display_value(row.get('tel_m')),
        ]
        phones = [p for p in dict.fromkeys(phones) if p]
        target_key = (_clean_str(row.get('card_id')), address or (phones[0] if phones else ''))
        if target_key in seen_targets:
            continue
        seen_targets.add(target_key)

        address_rows = _fetch_active_reverse_by_address(address) if address else []
        phone_rows: list[dict] = []
        for phone in phones[:2]:
            phone_rows.extend(_fetch_active_reverse_by_phone(phone))
        phone_dedup: dict[str, dict] = {}
        for phone_row in phone_rows:
            key = _clean_str(phone_row.get('card_id')) or f"{phone_row.get('name')}|{phone_row.get('address')}"
            if key and key not in phone_dedup:
                phone_dedup[key] = phone_row
        phone_rows = list(phone_dedup.values())[:12]

        relation_rows: list[dict] = []
        relation_rows.extend(_fetch_relation_reverse_values('address', address, 6) if address else [])
        for phone in phones[:1]:
            relation_rows.extend(_fetch_relation_reverse_values('phone', phone, 6))

        if not address_rows and not phone_rows and not relation_rows:
            continue

        lines = ["🔁【地址/電話反查統整】只讀小白/active，不混主清冊"]
        lines.append(f"對象：{_reverse_contact_label(row, admin=admin)}")
        if address:
            lines.append(f"門牌：{_address_doorplate_prefix(address)}")
        if phones:
            lines.append(f"電話：{' / '.join(phones[:3])}")

        if address_rows:
            labels = [_reverse_contact_label(r, admin=admin) for r in address_rows[:6]]
            extra = f" 等 {len(address_rows)} 筆" if len(address_rows) > 6 else ""
            lines.append("同址圈：" + "、".join(dict.fromkeys(labels)) + extra)
        if phone_rows:
            labels = [_reverse_contact_label(r, admin=admin) for r in phone_rows[:6]]
            extra = f" 等 {len(phone_rows)} 筆" if len(phone_rows) > 6 else ""
            lines.append("同電話圈：" + "、".join(dict.fromkeys(labels)) + extra)
        if relation_rows:
            rel_labels = []
            for rel in relation_rows[:5]:
                rel_name = _clean_str(rel.get('name')) or '—'
                rel_id = _mask_id(_clean_str(rel.get('related_id_no') or rel.get('card_id')), admin=admin)
                rel_type = _clean_str(rel.get('relation_type')) or _clean_str(rel.get('relation_scope')) or '關係'
                rel_labels.append(f"{rel_type}:{rel_name} {rel_id}")
            lines.append("關係層線索：" + "、".join(dict.fromkeys(rel_labels)))

        lines.append("判讀：若同址/同電話出現多人或姓名不同，先當家戶/來源污染線索，需人工交叉確認。")
        cards.append("\n".join(lines))
    return cards

def _lead_reverse_rows_for_route(route_type: str, text: str) -> list[dict]:
    if route_type == 'id_card':
        clean = re.sub(r'[\s\-]', '', text).upper()
        return _owner_contact_rows_by_id(clean, RESULT_LIMIT) + _fetch_active_v2_rows_by_ids([clean], RESULT_LIMIT)
    if route_type == 'phone':
        return _owner_contact_rows_by_phone(text, RESULT_LIMIT) + _fetch_active_v2_rows_by_phone(text, RESULT_LIMIT)
    return []

def _land_item_cards(rows: list[dict]) -> list[str]:
    """land_master rows → 格式化成卡片 list"""
    return [_fmt_master_card(r) for r in rows]


def _fmt_housepro_new_holding_card(row: dict) -> str:
    """HousePro 20260723 新持有索引卡片；只讀顯示，不代表大總表現況覆蓋。"""
    kind = _clean_str(row.get("kind")) or "土地/建物"
    city_section = _clean_str(row.get("city_section")) or "—"
    parsed = _parse_housepro_city_section(city_section)
    city = _clean_str(row.get("std_city")) or parsed.get("city") or ""
    district = _clean_str(row.get("std_district")) or parsed.get("district") or ""
    section = _clean_str(row.get("std_section")) or parsed.get("section") or city_section
    sub_section = _clean_str(row.get("std_sub_section"))
    section_full = f"{section}{sub_section}" if sub_section else section
    no = _clean_str(row.get("no")) or "—"
    owner = _clean_str(row.get("owner_name")) or "—"
    id_no = _clean_str(row.get("id_no")) or "—"
    register_seq = _clean_str(row.get("register_seq")) or "—"
    zone = _clean_str(row.get("zone"))
    area = _clean_str(row.get("area"))
    land_use = _clean_str(row.get("land_use_classification"))
    official_area_ping = _clean_str(row.get("official_area_ping"))
    official_status = _clean_str(row.get("official_status"))
    source_table = _clean_str(row.get("source_table")) or "housepro_new"

    lines = [
        f"🏠 HousePro新增{kind}：{city or '—'}｜{district or '—'}｜{section_full or '—'}｜{no}",
        f"👤 登記：{register_seq} {owner}",
        f"🪪 身分證/統編：{id_no}",
    ]
    address = _clean_str(row.get("person_address"))
    phones = [
        _phone_display_value(row.get("person_mobile")),
        _phone_display_value(row.get("person_phone")),
        _phone_display_value(row.get("person_landline")),
        _phone_display_value(row.get("person_cellphone")),
    ]
    phones = [p for p in dict.fromkeys(phones) if p]
    if address:
        lines.append(f"🏠 地址：{address[:80]}")
    if phones:
        lines.append(f"📞 電話線索：{' / '.join(phones[:3])}")
    detail_parts = []
    if zone:
        detail_parts.append(f"分區/用途：{zone}")
    if land_use and land_use != zone:
        detail_parts.append(f"用途分類：{land_use}")
    if area:
        detail_parts.append(f"面積：{area}")
    if official_area_ping and official_area_ping != area:
        detail_parts.append(f"官方面積坪：{official_area_ping}")
    if detail_parts:
        lines.append("📐 " + "｜".join(detail_parts))
    if official_status:
        lines.append(f"🧭 官方校正：{official_status}")
    lines.append(f"🧾 來源：{source_table}（HousePro地政owner原始欄位）")
    lines.append("─" * 16)
    return "\n".join(lines)


def _parse_housepro_city_section(value: str) -> dict[str, str]:
    """把 HousePro 合併地籍字串拆成縣市、區域、地段。"""
    text = _clean_str(value)
    if not text:
        return {"city": "", "district": "", "section": ""}
    m = re.match(r"^(?P<city>.+?[縣市])(?P<district>.+?[區鄉鎮市])(?P<section>.+)$", text)
    if m:
        return {
            "city": m.group("city"),
            "district": m.group("district"),
            "section": m.group("section"),
        }
    m = re.match(r"^(?P<city>.+?[縣市])(?P<section>.+)$", text)
    if m:
        return {"city": m.group("city"), "district": "", "section": m.group("section")}
    return {"city": "", "district": "", "section": text}


def _housepro_new_holding_cards(rows: list[dict]) -> list[str]:
    return [_fmt_housepro_new_holding_card(r) for r in rows]


def _dedupe_housepro_new_holdings(rows: list[dict], limit: int = RESULT_LIMIT) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str, str, str, str, str]] = set()
    for row in rows:
        key = (
            _clean_str(row.get("id_no")),
            _clean_str(row.get("owner_name")),
            _clean_str(row.get("register_seq")),
            _clean_str(row.get("kind")),
            _clean_str(row.get("city_section")),
            _clean_str(row.get("no")),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _fetch_housepro_new_people_by_ids(id_nos: list[str]) -> dict[str, dict]:
    if not HOUSEPRO_NEW_FULL_DB.exists() or not id_nos:
        return {}
    cleaned = []
    for id_no in id_nos:
        clean = re.sub(r"[\s\-]", "", _normalize_ascii_width(id_no or "")).upper()
        if clean and clean not in cleaned:
            cleaned.append(clean)
    if not cleaned:
        return {}
    placeholders = ",".join("?" * len(cleaned))
    people: dict[str, dict] = {}
    try:
        with sqlite3.connect(f"file:{HOUSEPRO_NEW_FULL_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                f"""
                SELECT CardID AS id_no, PName AS owner_name, ADDRESS AS person_address,
                       TelM AS person_mobile, Telc AS person_phone,
                       TelF AS person_landline, CellPhone AS person_cellphone,
                       Company AS person_company, ID AS source_people_id
                FROM new_people
                WHERE CardID IN ({placeholders})
                ORDER BY ID
                """,
                cleaned,
            ).fetchall()
    except sqlite3.Error:
        return {}
    for row in rows:
        item = dict(row)
        id_no = _clean_str(item.get("id_no")).upper()
        if id_no and id_no not in people:
            people[id_no] = item
    return people


def _enrich_housepro_new_holdings(rows: list[dict]) -> list[dict]:
    if not rows:
        return rows
    people = _fetch_housepro_new_people_by_ids([_clean_str(r.get("id_no")) for r in rows])
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        person = people.get(_clean_str(item.get("id_no")).upper())
        if person:
            item.update({k: v for k, v in person.items() if k not in ("id_no", "owner_name")})
        out.append(item)
    return out


def _fetch_housepro_new_holdings_by_ids(id_nos: list[str], limit: int = RESULT_LIMIT) -> list[dict]:
    if not _housepro_new_holdings_available():
        return []
    cleaned = []
    for id_no in id_nos:
        clean = re.sub(r"[\s\-]", "", _normalize_ascii_width(id_no or "")).upper()
        if clean and clean not in cleaned:
            cleaned.append(clean)
    if not cleaned:
        return []
    placeholders = ",".join("?" * len(cleaned))
    with sqlite3.connect(f"file:{HOUSEPRO_NEW_HOLDINGS_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        source_sql = _housepro_new_query_source_sql()
        rows = [dict(r) for r in con.execute(
            f"""
            SELECT 統一編號 AS id_no, 所有權人 AS owner_name, 登記次序 AS register_seq,
                   資料類型 AS kind, source_table,
                   縣市 || 地區 || 地段 || 小段 AS city_section,
                   地號 AS no, 分區 AS zone, 土地總坪數 AS area,
                   土地用途分類 AS land_use_classification,
                   官方土地面積坪 AS official_area_ping,
                   官方校正狀態 AS official_status,
                   NULL AS transcript, 備註 AS memo, source_row_id,
                   縣市 AS std_city, 地區 AS std_district, 地段 AS std_section, 小段 AS std_sub_section,
                   住址 AS person_address, 電話 AS person_phone
            FROM ({source_sql}) h
            WHERE 統一編號 IN ({placeholders})
            ORDER BY 資料類型, 縣市, 地區, 地段, 地號, 登記次序, source_row_id
            LIMIT ?
            """,
            cleaned + [limit],
        ).fetchall()]
    return _enrich_housepro_new_holdings(rows)


def _fetch_housepro_new_holdings_by_names(names: list[str], limit: int = RESULT_LIMIT) -> list[dict]:
    if not _housepro_new_holdings_available():
        return []
    cleaned = []
    for name in names:
        clean = _clean_str(name)
        if clean and clean not in cleaned:
            cleaned.append(clean)
    if not cleaned:
        return []
    placeholders = ",".join("?" * len(cleaned))
    with sqlite3.connect(f"file:{HOUSEPRO_NEW_HOLDINGS_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        source_sql = _housepro_new_query_source_sql()
        rows = [dict(r) for r in con.execute(
            f"""
            SELECT 統一編號 AS id_no, 所有權人 AS owner_name, 登記次序 AS register_seq,
                   資料類型 AS kind, source_table,
                   縣市 || 地區 || 地段 || 小段 AS city_section,
                   地號 AS no, 分區 AS zone, 土地總坪數 AS area,
                   土地用途分類 AS land_use_classification,
                   官方土地面積坪 AS official_area_ping,
                   官方校正狀態 AS official_status,
                   NULL AS transcript, 備註 AS memo, source_row_id,
                   縣市 AS std_city, 地區 AS std_district, 地段 AS std_section, 小段 AS std_sub_section,
                   住址 AS person_address, 電話 AS person_phone
            FROM ({source_sql}) h
            WHERE 所有權人 IN ({placeholders})
            ORDER BY 所有權人, 資料類型, 縣市, 地區, 地段, 地號, 登記次序, source_row_id
            LIMIT ?
            """,
            cleaned + [limit],
        ).fetchall()]
    return _enrich_housepro_new_holdings(rows)


def _fetch_housepro_new_holdings_by_land_params(params: dict, limit: int = RESULT_LIMIT) -> list[dict]:
    if not _housepro_new_holdings_available() or limit <= 0:
        return []
    clauses: list[str] = []
    values: list[str] = []
    section = _clean_str(params.get("section"))
    sub_section = _clean_str(params.get("sub_section"))
    land_no = _clean_str(params.get("land_no"))
    city = _clean_str(params.get("city"))
    district = _clean_str(params.get("district"))
    if section:
        section_value = section.replace('臺', '台')
        if sub_section:
            sub_value = sub_section.replace('臺', '台')
            clauses.append('replace(coalesce(h."地段", ""), "臺", "台") like ? AND replace(coalesce(h."小段", ""), "臺", "台") like ?')
            values.extend([f"%{section_value}%", f"%{sub_value}%"])
        else:
            clauses.append('replace(coalesce(h."地段", ""), "臺", "台") like ?')
            values.append(f"%{section_value}%")
    if land_no:
        clauses.append('"地號" = ?')
        values.append(land_no)
    if city:
        clauses.append('replace(coalesce(h."縣市", ""), "臺", "台") like ?')
        values.append(f"%{city.replace('臺', '台')}%")
    if district:
        clauses.append('replace(coalesce(h."地區", ""), "臺", "台") like ?')
        values.append(f"%{district.replace('臺', '台')}%")
    if not clauses:
        return []
    with sqlite3.connect(f"file:{HOUSEPRO_NEW_HOLDINGS_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        source_sql = _housepro_new_query_source_sql()
        rows = [dict(r) for r in con.execute(
            f"""
            SELECT h.統一編號 AS id_no, h.所有權人 AS owner_name, h.登記次序 AS register_seq,
                   h.資料類型 AS kind, h.source_table,
                   h.縣市 || h.地區 || h.地段 || h.小段 AS city_section,
                   h.地號 AS no, h.分區 AS zone, h.土地總坪數 AS area,
                   h.土地用途分類 AS land_use_classification,
                   h.官方土地面積坪 AS official_area_ping,
                   h.官方校正狀態 AS official_status,
                   NULL AS transcript, h.備註 AS memo, h.source_row_id,
                   h.縣市 AS std_city, h.地區 AS std_district,
                   h.地段 AS std_section, h.小段 AS std_sub_section,
                   h.住址 AS person_address,
                   h.電話 AS person_phone
            FROM ({source_sql}) h
            WHERE {' AND '.join(clauses)}
            ORDER BY h.資料類型, h.縣市, h.地區, h.地段, h.小段, h.地號, h.登記次序, h.source_row_id
            LIMIT ?
            """,
            values + [limit],
        ).fetchall()]
    return _enrich_housepro_new_holdings(rows)


def _fetch_land_by_names(names: list[str]) -> list[dict]:
    """Layer 1 唯讀查詢：以 owner_name 查持有土地"""
    if not MASTER_DB.exists() or not names:
        return []
    placeholders = ','.join('?' * len(names))
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:  # 唯讀
        con.row_factory = sqlite3.Row
        # Use raw active owner_name here so the query can use idx_lm_active_owner_name.
        # display_owner_name is a computed view column and can be slow for broad lead searches.
        source = "land_master_active"
        name_col = "owner_name"
        return [dict(r) for r in con.execute(
            f"SELECT {_master_display_select(source)} "
            f"FROM {source} WHERE {name_col} IN ({placeholders}) ORDER BY id LIMIT ?",
            names + [RESULT_LIMIT]
        ).fetchall()]

def _fetch_land_by_phone_variants(variants: list[str]) -> list[dict]:
    """Layer 1 fallback：主清冊電話也可能因 Excel 格式漏前導 0。"""
    variants = [v for v in variants if v]
    if not MASTER_DB.exists() or not variants:
        return []
    conditions = ['phone LIKE ?' for _ in variants]
    values = [f'%{v}%' for v in variants] + [RESULT_LIMIT]
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        source = _master_active_source(con)
        phone_col = "display_phone" if source == MASTER_ACTIVE_VIEW else "phone"
        conditions = [f'{phone_col} LIKE ?' for _ in variants]
        return [dict(r) for r in con.execute(
            f"SELECT {_master_display_select(source)} "
            f"FROM {source} WHERE {' OR '.join(conditions)} ORDER BY id LIMIT ?",
            values
        ).fetchall()]

def _fetch_land_by_id_card(text: str) -> list[dict]:
    """Layer 1 fallback：以主清冊補強視圖查身分證/統編。"""
    clean = re.sub(r'[\s\-]', '', text).upper()
    if not MASTER_DB.exists() or not clean:
        return []
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        source = _master_active_source(con)
        id_col = "display_owner_id_full" if source == MASTER_ACTIVE_VIEW else "owner_id_full"
        mask_col = "owner_id_masked"
        if len(clean) >= 10:
            condition = f"UPPER(COALESCE({id_col}, '')) = ? OR UPPER(COALESCE({mask_col}, '')) = ?"
            values = [clean, clean, RESULT_LIMIT]
        else:
            condition = f"UPPER(COALESCE({id_col}, '')) LIKE ? OR UPPER(COALESCE({mask_col}, '')) LIKE ?"
            values = [clean + '%', clean + '%', RESULT_LIMIT]
        return [dict(r) for r in con.execute(
            f"SELECT {_master_display_select(source)} "
            f"FROM {source} WHERE {condition} ORDER BY id LIMIT ?",
            values
        ).fetchall()]

def _active_v2_table_exists(con: sqlite3.Connection, table: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return bool(row)

def _no_id_phone_condition(column: str, variants: list[str]) -> tuple[str, list[str]]:
    clauses = []
    params: list[str] = []
    for variant in variants:
        if not variant:
            continue
        clauses.append(f"(',' || COALESCE({column}, '') || ',') LIKE ?")
        params.append(f"%,{variant},%")
    if not clauses:
        return "0", []
    return " OR ".join(clauses), params

def _fetch_no_id_contacts_by_phone(text: str, limit: int = RESULT_LIMIT) -> list[dict]:
    if not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    variants = _phone_lookup_variants(text)
    phone_cond, phone_params = _no_id_phone_condition("phone_norm", variants)
    mobile_cond, mobile_params = _no_id_phone_condition("mobile_norm", variants)
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        if not _active_v2_table_exists(con, "no_id_contacts"):
            return []
        return [dict(r) for r in con.execute(
            f"""
            SELECT *
            FROM no_id_contacts
            WHERE ({phone_cond}) OR ({mobile_cond})
            ORDER BY source_count DESC, no_id_contact_id
            LIMIT ?
            """,
            (*phone_params, *mobile_params, limit),
        ).fetchall()]

def _active_v2_contact_row_expr(kind: str) -> str:
    return (
        "(SELECT value FROM active_contact_methods c "
        f"WHERE c.id_no = p.id_no AND c.kind = '{kind}' LIMIT 1)"
    )

def _active_v2_person_select_sql() -> str:
    return f"""
        SELECT p.name,
               p.id_no AS card_id,
               {_active_v2_contact_row_expr('mobile')} AS tel_mobile,
               {_active_v2_contact_row_expr('phone')} AS tel_c,
               NULL AS tel_m,
               {_active_v2_contact_row_expr('address')} AS address,
               'active_v2' AS source_type,
               p.best_source_tier AS source_tier,
               p.confidence AS source_confidence,
               p.birthday AS birthday
        FROM active_people p
    """

def _fetch_active_v2_rows_by_ids(id_nos: list[str], limit: int = RESULT_LIMIT) -> list[dict]:
    ids = [i for i in dict.fromkeys(id_nos) if i]
    if not ids or not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    placeholders = ",".join("?" for _ in ids[:limit])
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            f"{_active_v2_person_select_sql()} WHERE p.id_no IN ({placeholders}) LIMIT ?",
            (*ids[:limit], limit),
        ).fetchall()]

def _fetch_active_v2_rows_by_phone(text: str, limit: int = RESULT_LIMIT) -> list[dict]:
    if not HOUSEPRO_ACTIVE_V2_DB.exists() or HOUSEPRO_ACTIVE_V2_DB.stat().st_size == 0:
        return []
    variants = _phone_lookup_variants(text)
    if not variants:
        return []
    placeholders = ",".join("?" for _ in variants)
    with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        id_rows = con.execute(
            f"""
            SELECT DISTINCT id_no
            FROM active_contact_methods INDEXED BY idx_acm_value
            WHERE value IN ({placeholders})
            LIMIT ?
            """,
            (*variants, limit),
        ).fetchall()
    return _fetch_active_v2_rows_by_ids([r["id_no"] for r in id_rows], limit)

def _fetch_land_by_address_parts(parts: list[str]) -> list[dict]:
    """Layer 1 唯讀查詢：以主清冊地主地址查持有土地（CRM 離線時的地址 fallback）。"""
    parts = [p for p in parts if p]
    if not MASTER_DB.exists() or not parts:
        return []
    conditions = ['address LIKE ?' for _ in parts]
    values = [f'%{p}%' for p in parts] + [RESULT_LIMIT]
    with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:  # 唯讀
        con.row_factory = sqlite3.Row
        source = _master_active_source(con)
        addr_col = "display_address" if source == MASTER_ACTIVE_VIEW else "address"
        conditions = [f'{addr_col} LIKE ?' for _ in parts]
        return [dict(r) for r in con.execute(
            f"SELECT {_master_display_select(source)} "
            f"FROM {source} WHERE {' AND '.join(conditions)} ORDER BY id LIMIT ?",
            values
        ).fetchall()]

# ── route items 函式（供 build_query_pages 使用）────────────────

def _items_id_card(text: str, *, admin: bool) -> tuple:
    """→ (crm_cards, land_cards, crm_header, land_header, empty_msg)"""
    clean = re.sub(r'[\s\-]', '', _normalize_ascii_width(text)).upper()
    crm_rows = []
    if _housepro_available():
        sql = (f"SELECT {CRM_SELECT} FROM owner_contacts "
               "WHERE id_no = ? LIMIT ?" if len(clean) >= 10 else
               f"SELECT {CRM_SELECT} FROM owner_contacts "
               "WHERE id_no LIKE ? LIMIT ?")
        vals = (clean, RESULT_LIMIT) if len(clean) >= 10 else (clean + '%', RESULT_LIMIT)
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:  # 唯讀
            con.row_factory = sqlite3.Row
            crm_rows = [dict(r) for r in con.execute(sql, vals).fetchall()]
    crm_cards = _crm_agg_cards(crm_rows, admin=admin)
    crm_hdr   = f"📇【CRM】身分證 {_mask_id(clean, admin=admin)}：{len(crm_cards)} 人"
    if not _housepro_available():
        crm_hdr += "\nLayer 2 小白機資料暫離線"
    elif not crm_rows:
        crm_hdr += "\nCRM 查無；已改查主清冊身分證"
    names     = list({r['name'].strip() for r in crm_rows if r.get('name')})
    id_land_cards = _land_item_cards(_fetch_land_by_id_card(clean))
    hp_cards = _housepro_new_holding_cards(_fetch_housepro_new_holdings_by_ids([clean]))
    l_cards   = id_land_cards + hp_cards + [
        card for card in _land_item_cards(_fetch_land_by_names(names))
        if card not in set(id_land_cards + hp_cards)
    ]
    land_hdr  = f"🏡【持有土地/建物】{len(l_cards)} 筆（含 HousePro新增 {len(hp_cards)} 筆）" if l_cards else "🏡【持有土地/建物】主清冊與HousePro新增索引均查無"
    if not crm_cards and not l_cards:
        return [], [], '', '', f"CRM、主清冊與HousePro新增索引均查無身分證 {_mask_id(clean, admin=admin)} 的記錄。"
    return crm_cards, l_cards, crm_hdr, land_hdr, ''

def _items_phone(text: str, *, admin: bool) -> tuple:
    phones = _phone_lookup_variants(text)
    phone = phones[0] if phones else re.sub(r'[\s\-]', '', text)
    active_rows = _fetch_active_v2_rows_by_phone(text, RESULT_LIMIT)
    if not _housepro_available():
        crm_rows = []
    else:
        prefixes = phones or [phone]
        where, params = _indexed_prefix_conditions(["mobile", "phone"], prefixes)
        params.append(RESULT_LIMIT)
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:  # 唯讀
            con.row_factory = sqlite3.Row
            crm_rows = [dict(r) for r in con.execute(
                f"SELECT {CRM_SELECT} FROM owner_contacts "
                f"WHERE {where} LIMIT ?",
                params
            ).fetchall()]
    crm_rows.extend(active_rows)
    no_id_rows = _fetch_no_id_contacts_by_phone(text, RESULT_LIMIT)
    phone_land_cards = _land_item_cards(_fetch_land_by_phone_variants(phones))
    if not crm_rows and not no_id_rows and not phone_land_cards:
        return [], [], '', '', f"CRM / no-id 線索 / 主清冊均查無電話 {phone} 的記錄。"
    crm_cards = _crm_agg_cards(crm_rows, admin=admin)
    no_id_cards = _no_id_cards(no_id_rows, start=len(crm_cards) + 1)
    crm_cards.extend(no_id_cards)
    crm_hdr   = f"📇【CRM / no-id】電話 {phone}：{len(crm_cards)} 筆"
    if not crm_rows and no_id_rows:
        crm_hdr += "\nCRM 正式身份索引查無；命中無有效身分證聯絡線索"
    elif not crm_rows:
        crm_hdr += "\nCRM 查無；已改查主清冊電話"
    if len(crm_rows) >= RESULT_LIMIT:
        crm_hdr += f"\n⚠️ 已達上限 {RESULT_LIMIT} 筆，請提供更完整號碼縮小範圍"
    names    = list({r['name'].strip() for r in crm_rows if r.get('name')})
    id_nos = list({r['card_id'].strip() for r in crm_rows if r.get('card_id')})
    hp_cards = _housepro_new_holding_cards(_dedupe_housepro_new_holdings(
        _fetch_housepro_new_holdings_by_ids(id_nos)
        + _fetch_housepro_new_holdings_by_names(names)
    ))
    l_cards  = phone_land_cards + hp_cards + [
        card for card in _land_item_cards(_fetch_land_by_names(names))
        if card not in set(phone_land_cards + hp_cards)
    ]
    land_hdr = f"🏡【持有土地/建物】{len(l_cards)} 筆（含 HousePro新增 {len(hp_cards)} 筆）" if l_cards else "🏡【持有土地/建物】主清冊與HousePro新增索引均查無"
    return crm_cards, l_cards, crm_hdr, land_hdr, ''

def _score_crm_completeness(row: dict) -> int:
    """
    CRM 候選排序評分（name route 用）。
    手機優先；主清冊有土地（_has_land）為最強排序 signal。
    純顯示排序，不做身份確認，不寫回 DB。

    評分規則：
    - 主清冊有土地：+40（ranking signal，不代表 verified）
    - 有手機（09xx）：+25
    - 有手機（0 開頭非 09）：+15
    - 只有市話（tel_c）：+8
    - 有地址：+15；地址 ≥ 15 字元再 +5
    - 身分證格式正確（英+9碼）：+10
    """
    score = 0
    mobile_09  = [p for p in [row.get('tel_mobile'), row.get('tel_m')]
                  if p and str(p).strip().startswith('09')]
    mobile_0   = [p for p in [row.get('tel_mobile'), row.get('tel_m')]
                  if p and str(p).strip().startswith('0') and not str(p).strip().startswith('09')]
    landline   = [p for p in [row.get('tel_c')] if p and str(p).strip()]
    addr       = (row.get('address') or '').strip()
    card       = (row.get('card_id') or '').strip()

    # 主清冊有土地 → 最強排序 signal
    if row.get('_has_land'):
        score += 40

    # 手機優先，不依賴市話
    if mobile_09:
        score += 25
    elif mobile_0:
        score += 15
    elif landline:
        score += 8   # 只有市話，低優先

    # 地址
    if addr:
        score += 15
        if len(addr) >= 15:
            score += 5

    # 身分證格式
    if card and re.match(r'^[A-Za-z]\d{9}$', card):
        score += 10

    return score

def _crm_has_basic_id(row: dict) -> bool:
    """姓名查詢的 CRM 顯示門檻：四欄齊備才列入候選（不刪資料，只過濾顯示）。"""
    has_phone = any((row.get(k) or '').strip() for k in ('tel_mobile', 'tel_c', 'tel_m'))
    return all([
        (row.get('name')    or '').strip(),
        (row.get('card_id') or '').strip(),
        (row.get('address') or '').strip(),
        has_phone,
    ])

def _items_name(text: str, *, admin: bool) -> tuple:
    """
    name route：CRM 為補充來源，land_master 為核心來源，雙來源獨立查詢。
    CRM 無資料時不提早 return，仍繼續查 land_master 並顯示結果。
    """
    name = re.sub(r'(?:先生|小姐|女士)$', '', text.strip())

    # ── Layer 2：CRM 查詢（best-effort，不作為地主存在與否的判斷依據）──
    crm_rows: list[dict] = []
    if _housepro_available():
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:  # 唯讀
            con.row_factory = sqlite3.Row
            crm_rows = [dict(r) for r in con.execute(
                f"SELECT {CRM_SELECT} FROM owner_contacts "
                "WHERE name = ? OR name LIKE ? LIMIT ?",
                (name, name + '%', NAME_CANDIDATE_POOL)   # 先取大池再排序
            ).fetchall()]

    # 主清冊有土地 → _has_land = True（排序 signal +40）
    unique_names = list({(r.get('name') or '').strip() for r in crm_rows if r.get('name')})
    names_with_land: set[str] = set()
    if MASTER_DB.exists() and unique_names:
        placeholders = ','.join('?' * len(unique_names))
        with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:
            source = _master_active_source(con)
            name_col = "display_owner_name" if source == MASTER_ACTIVE_VIEW else "owner_name"
            for (nm,) in con.execute(
                f"SELECT DISTINCT {name_col} FROM {source} WHERE {name_col} IN ({placeholders})",
                unique_names
            ).fetchall():
                names_with_land.add(nm)
    for r in crm_rows:
        r['_has_land'] = (r.get('name') or '').strip() in names_with_land

    # 依分數排序：有土地 > 手機 > 資料完整度
    crm_rows.sort(key=_score_crm_completeness, reverse=True)

    total_raw = len(crm_rows)
    # 姓名查詢只顯示四欄齊備（姓名/身分證/地址/電話）的 CRM 資料；不完整者不顯示，但不刪除
    displayable_rows = [r for r in crm_rows if _crm_has_basic_id(r)]
    crm_cards = _crm_agg_cards(displayable_rows, admin=admin) if displayable_rows else []
    if crm_cards:
        crm_hdr = f"📇【CRM】姓名「{name}」：{len(crm_cards)} 人（同名多人，請人工確認）"
        if total_raw >= NAME_CANDIDATE_POOL:
            crm_hdr += f"\n⚠️ 同名人數超過 {NAME_CANDIDATE_POOL} 筆，請配合地號或電話縮小範圍"
    else:
        crm_hdr = f"📇【CRM】查無「{name}」的聯絡資料"

    # ── Layer 1：land_master 查詢（核心來源，不依賴 CRM 結果）──
    land_rows: list[dict] = []
    if MASTER_DB.exists():
        with sqlite3.connect(f"file:{MASTER_DB}?mode=ro", uri=True) as con:  # 唯讀
            con.row_factory = sqlite3.Row
            source = _master_active_source(con)
            name_col = "display_owner_name" if source == MASTER_ACTIVE_VIEW else "owner_name"
            land_rows = [dict(r) for r in con.execute(
                f"SELECT {_master_display_select(source)} "
                f"FROM {source} WHERE {name_col} = ? ORDER BY id LIMIT ?",
                (name, RESULT_LIMIT)
            ).fetchall()]
    hp_cards = _housepro_new_holding_cards(_fetch_housepro_new_holdings_by_names([name]))
    l_cards  = _land_item_cards(land_rows) + hp_cards
    land_hdr = f"🏡【持有土地/建物】{len(l_cards)} 筆（含 HousePro新增 {len(hp_cards)} 筆）" if l_cards else "🏡【持有土地/建物】主清冊與HousePro新增索引均查無"

    if not crm_cards and not l_cards:
        return [], [], '', '', f"查無姓名「{name}」（CRM、主清冊及HousePro新增索引均查無）。"

    return crm_cards, l_cards, crm_hdr, land_hdr, ''

def _items_address(text: str, *, admin: bool) -> tuple:
    parts = _address_query_parts(text)
    key_parts = parts.get('display_parts') or []
    if not key_parts:
        return [], [], '', '', "請提供更具體的地址（含行政區或路名），例如：林口區中正路"

    cache_rows = _dedupe_candidate_rows(
        _fetch_address_cache_candidate_rows(parts, RESULT_LIMIT)
        + _fetch_usb_address_cache_candidate_rows(parts, RESULT_LIMIT),
        RESULT_LIMIT,
    )
    if cache_rows:
        crm_cards = _crm_agg_cards(cache_rows, admin=admin)
        crm_hdr = f"📇【地址快取+USB】地址「{'＋'.join(key_parts)}」：{len(crm_cards)} 人"
        if len(cache_rows) >= RESULT_LIMIT:
            crm_hdr += "\n⚠️ 已達上限，請縮小範圍"
        names = list({r['name'].strip() for r in cache_rows if r.get('name')})
        id_nos = list({r['card_id'].strip() for r in cache_rows if r.get('card_id')})
        hp_cards = _housepro_new_holding_cards(_dedupe_housepro_new_holdings(
            _fetch_housepro_new_holdings_by_ids(id_nos)
            + _fetch_housepro_new_holdings_by_names(names)
        ))
        l_cards = _land_item_cards(_fetch_land_by_names(names)) + hp_cards
        land_hdr = f"🏡【持有土地/建物】{len(l_cards)} 筆（含 HousePro新增 {len(hp_cards)} 筆）" if l_cards else "🏡【持有土地/建物】主清冊與HousePro新增索引均查無"
        return crm_cards, l_cards, crm_hdr, land_hdr, ''

    nearby_cache_rows = _dedupe_candidate_rows(
        _fetch_address_cache_candidate_rows(parts, RESULT_LIMIT, relaxed=True)
        + _fetch_usb_address_cache_candidate_rows(parts, RESULT_LIMIT, relaxed=True),
        RESULT_LIMIT,
    )
    if nearby_cache_rows:
        crm_cards = _crm_agg_cards(nearby_cache_rows, admin=admin)
        missing = [p for p in [parts.get('lane'), parts.get('alley')] if p]
        missing_note = f"\n⚠️ 精確巷弄查無；以下是 active+USB 同區同街同門牌近似候選（未命中：{'、'.join(missing)}）" if missing else "\n⚠️ 以下是 active+USB 同區同街同門牌近似候選"
        crm_hdr = f"📇【地址快取+USB】地址「{'＋'.join(key_parts)}」：精確查無，近似 {len(crm_cards)} 人" + missing_note
        return crm_cards, [], crm_hdr, '', ''

    if not _housepro_available():
        l_cards = _land_item_cards(_fetch_land_by_address_parts(key_parts))
        if not l_cards:
            return [], [], '', '', f"小白機 CRM 暫離線；主清冊也查無地主地址「{'＋'.join(key_parts)}」。"
        land_hdr = f"🏡【持有土地】主清冊地主地址「{'＋'.join(key_parts)}」：{len(l_cards)} 筆"
        return [], l_cards, '📇【CRM】Layer 2 小白機資料暫離線', land_hdr, ''

    conditions, vals = [], []
    crm_parts = [p for p in [parts.get('district'), parts.get('road'), parts.get('lane'), parts.get('alley'), parts.get('doorplate')] if p]
    for part in crm_parts:
        conditions.append("address LIKE ?")
        vals.append(f"%{part}%")
    if not conditions:
        return [], [], '', '', "請提供更具體的地址（含行政區或路名），例如：林口區中正路"
    vals.append(RESULT_LIMIT)
    with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:  # 唯讀
        con.row_factory = sqlite3.Row
        crm_rows = [dict(r) for r in con.execute(
            f"SELECT {CRM_SELECT} FROM owner_contacts "
            f"WHERE {' AND '.join(conditions)} LIMIT ?", vals
        ).fetchall()]
    if not crm_rows:
        l_cards = _land_item_cards(_fetch_land_by_address_parts(key_parts))
        if not l_cards:
            cache_note = ''
            if parts.get('district') and parts.get('doorplate'):
                cache_note = "\n已用地址快取核心查詢，不要求里鄰；核心條件：" + "＋".join(key_parts)
            return [], [], '', '', f"CRM / 地址快取 / 主清冊均查無地址「{'＋'.join(key_parts)}」附近的記錄。{cache_note}"
        land_hdr = f"🏡【持有土地】主清冊地主地址「{'＋'.join(key_parts)}」：{len(l_cards)} 筆"
        return [], l_cards, f"📇【CRM】查無地址「{'＋'.join(key_parts)}」附近的記錄", land_hdr, ''
    crm_cards = _crm_agg_cards(crm_rows, admin=admin)
    crm_hdr   = f"📇【CRM】地址「{'＋'.join(key_parts)}」：{len(crm_cards)} 人"
    if len(crm_rows) >= RESULT_LIMIT:
        crm_hdr += "\n⚠️ 已達上限，請縮小範圍"
    names    = list({r['name'].strip() for r in crm_rows if r.get('name')})
    id_nos = list({r['card_id'].strip() for r in crm_rows if r.get('card_id')})
    hp_cards = _housepro_new_holding_cards(_dedupe_housepro_new_holdings(
        _fetch_housepro_new_holdings_by_ids(id_nos)
        + _fetch_housepro_new_holdings_by_names(names)
    ))
    l_cards  = _land_item_cards(_fetch_land_by_names(names)) + hp_cards
    land_hdr = f"🏡【持有土地/建物】{len(l_cards)} 筆（含 HousePro新增 {len(hp_cards)} 筆）" if l_cards else "🏡【持有土地/建物】主清冊與HousePro新增索引均查無"
    return crm_cards, l_cards, crm_hdr, land_hdr, ''

def _owner_contact_rows_by_phone(phone: str, limit: int = RESULT_LIMIT) -> list[dict]:
    if not _housepro_available():
        return []
    variants = _phone_lookup_variants(phone)
    if not variants:
        return []
    where, params = _indexed_prefix_conditions(["mobile", "phone"], variants)
    params.append(limit)
    with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            f"SELECT {CRM_SELECT}, 'owner_contacts' AS source_type FROM owner_contacts WHERE {where} LIMIT ?",
            params,
        ).fetchall()]

def _owner_contact_rows_by_id(id_card: str, limit: int = RESULT_LIMIT) -> list[dict]:
    if not _housepro_available():
        return []
    clean = re.sub(r'[\s\-]', '', _normalize_ascii_width(id_card)).upper()
    if not clean:
        return []
    if len(clean) >= 10:
        where, values = "id_no = ?", [clean]
    else:
        where, values = _indexed_prefix_conditions(["id_no"], [clean])
    values.append(limit)
    with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            f"SELECT {CRM_SELECT}, 'owner_contacts' AS source_type FROM owner_contacts WHERE {where} LIMIT ?",
            values,
        ).fetchall()]

def _no_id_rows_as_candidate_rows(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        item = dict(row)
        item.update({
            'card_id': '',
            'tel_mobile': row.get('mobile') or row.get('mobile_norm'),
            'tel_c': row.get('phone') or row.get('phone_norm'),
            'tel_m': None,
            'source_type': 'no_id_contacts',
            'source_tier': 'no-id',
            'source_confidence': row.get('confidence'),
            'birthday': None,
        })
        out.append(item)
    return out

def _fetch_lead_natural_candidate_rows(hints: dict) -> list[dict]:
    rows: list[dict] = []
    name = hints.get('name') or ''
    if name:
        rows.extend(_fetch_name_candidate_rows(name))
    for phone in hints.get('phones') or []:
        rows.extend(_owner_contact_rows_by_phone(phone, RESULT_LIMIT))
        rows.extend(_fetch_active_v2_rows_by_phone(phone, RESULT_LIMIT))
        rows.extend(_no_id_rows_as_candidate_rows(_fetch_no_id_contacts_by_phone(phone, RESULT_LIMIT)))
    for id_card in hints.get('id_cards') or []:
        rows.extend(_owner_contact_rows_by_id(id_card, RESULT_LIMIT))
        rows.extend(_fetch_active_v2_rows_by_id_prefix(id_card, RESULT_LIMIT))
    deduped: dict[str, dict] = {}
    for row in rows:
        if row.get('source_type') == 'no_id_contacts':
            key = f"noid:{row.get('no_id_contact_id') or row.get('source_pk') or row.get('name')}"
        else:
            key = f"{row.get('card_id') or ''}|{row.get('name') or ''}|{row.get('source_type') or ''}"
        if key not in deduped:
            deduped[key] = row
    return list(deduped.values())

def _score_lead_natural_candidate(row: dict, hints: dict) -> tuple[int, list[str]]:
    score = 0
    reasons: list[str] = []
    name_hint = hints.get('name') or ''
    address_parts = hints.get('address_parts') or []
    phone_variants = hints.get('phones') or []
    id_cards = {re.sub(r'[\s\-]', '', _normalize_ascii_width(i)).upper() for i in (hints.get('id_cards') or [])}
    row_id = _clean_str(row.get('card_id')).upper()
    overrides = _fetch_manual_overrides(row_id, _clean_str(row.get('name'))) if row_id else []
    row_name = _manual_display_name(row, overrides)
    row_addr = _clean_str(row.get('address'))
    row_phones = [
        _phone_digits(row.get('tel_mobile')),
        _phone_digits(row.get('tel_c')),
        _phone_digits(row.get('tel_m')),
    ]
    row_phones = [p for p in row_phones if p]

    if row_id and id_cards:
        if row_id in id_cards:
            score += 65
            reasons.append("身分證相符")
        else:
            prefix = next((hint for hint in id_cards if row_id.startswith(hint)), '')
            if prefix:
                score += 55
                reasons.append(f"身分證前綴相符 {prefix}")

    if name_hint and row_name:
        if row_name == name_hint:
            score += 35
            reasons.append("姓名相符")
        elif len(name_hint) == 1 and row_name.startswith(name_hint):
            score += 25
            reasons.append("姓氏相符")
        elif row_name.startswith(name_hint) or name_hint.startswith(row_name):
            score += 22
            reasons.append("姓名相近")
        elif row_name[:1] == name_hint[:1]:
            score += 8
            reasons.append("同姓")

    if phone_variants and row_phones:
        for row_phone in row_phones:
            if any(row_phone == v or row_phone.startswith(v) or v in row_phone for v in phone_variants):
                score += 45
                reasons.append(f"電話相符 {row_phone}")
                break

    if address_parts and row_addr:
        matched_parts = [part for part in address_parts if part and part in row_addr]
        if matched_parts:
            score += 18 * min(len(matched_parts), 2)
            reasons.append("地址/地區 " + "、".join(matched_parts[:2]))

    if row.get('card_id'):
        score += 8
        reasons.append("有身分證索引")
    if row.get('source_type') == 'no_id_contacts':
        score -= 5
        reasons.append("no-id")
    if row.get('source_type') == 'active_v2' and row.get('source_tier') == 'A':
        score += 6
        reasons.append("A級")
    return score, reasons

def _items_lead_natural(text: str, hints: dict, *, admin: bool) -> tuple:
    rows = _fetch_lead_natural_candidate_rows(hints)
    scored = []
    for row in rows:
        score, reasons = _score_lead_natural_candidate(row, hints)
        if score <= 0:
            continue
        row = dict(row)
        row['_lead_score'] = score
        row['_lead_reasons'] = reasons
        scored.append(row)
    scored.sort(key=lambda r: (-(r.get('_lead_score') or 0), r.get('source_type') == 'no_id_contacts', r.get('name') or ''))
    scored = scored[:RESULT_LIMIT]
    if not scored:
        return [], [], '', '', f"線索查無「{text}」。可改用姓名、電話、地址分開查。"
    lead_cards = _lead_candidate_cards(scored, admin=admin)
    hint_ids = {i.upper() for i in (hints.get('id_cards') or [])}
    reverse_source = [r for r in scored if _clean_str(r.get('card_id')).upper() in hint_ids] if hint_ids else scored
    reverse_cards = _lead_reverse_summary_cards(reverse_source, admin=admin)
    cards = lead_cards[:2] + reverse_cards + lead_cards[2:]
    l_cards: list[str] = []
    parts = []
    if hints.get('name'):
        parts.append(f"姓名:{hints['name']}")
    if hints.get('phone_hint'):
        parts.append(f"電話:{hints['phone_hint']}")
    if hints.get('address_parts'):
        parts.append("地區:" + " ".join(hints['address_parts']))
    crm_hdr = f"📇【自然語線索】{'｜'.join(parts) or text}：{len(cards)} 筆"
    land_hdr = ''
    return cards, l_cards, crm_hdr, land_hdr, ''

_ROUTE_ITEMS = {
    'id_card': _items_id_card,
    'phone':   _items_phone,
    'name':    _items_name,
    'address': _items_address,
}

def build_query_pages(text: str, *, admin: bool = False) -> tuple[list[str], str, int]:
    """
    統一地主查詢 → 分頁 list[str]，供 Telegram 分頁顯示。
    返回 (pages, route_type, hit_count)，供 bot 寫 query_logs。
    land_no 使用 build_owner_pages；其他類型用通用 _build_pages。
    """
    text = text.strip()
    if not text:
        return ([
            "請提供查詢條件，例如：\n"
            "  中運段45\n  歷史 中運段45\n  A123456789\n  0912345678\n  陳明為\n  林口區中正路"
        ], 'empty', 0)

    route_type = detect_query_type(text)

    if route_type == 'land_no':
        pages = build_owner_pages(text, admin=admin)
        hit_count = 0 if pages and pages[0].startswith('主清冊查無') else len(pages)
        return (pages, 'land_no', hit_count)

    if route_type == 'name':
        pages = build_name_owner_pages(text, admin=admin)
        hit_count = 0 if pages and pages[0].startswith('主清冊查無') else len(pages)
        return (pages, 'name', hit_count)

    fetcher = _ROUTE_ITEMS.get(route_type, _items_name)
    crm_cards, l_cards, crm_hdr, land_hdr, empty_msg = fetcher(text, admin=admin)

    if not crm_cards and not l_cards:
        return ([empty_msg], route_type, 0)

    # 若只有 land（應不發生，但保險）
    if not crm_cards:
        pages = _build_pages(land_hdr, l_cards)
        return (pages, route_type, len(l_cards))

    pages = _build_pages(crm_hdr, crm_cards, land_hdr, l_cards,
                         land_first=(route_type == 'name'))
    return (pages, route_type, len(crm_cards))

def build_lead_query_pages(text: str, *, admin: bool = False) -> tuple[list[str], str, int]:
    """
    線索查詢入口：查 CRM / active v2 / no-id 線索，不混主清冊土地。
    正式地主地號查詢仍走 /地主，避免低信心候選混入主查詢。
    """
    text = text.strip()
    if not text:
        return ([
            "請提供姓名、身分證、電話或地址，例如：\n"
            "  陳明為\n  A123456789\n  0912345678\n  林口區中正路\n  蕭志育 0981002233 林口"
        ], 'empty', 0)

    dossier_result = _lead_dossier_pages(text, admin=admin)
    if dossier_result is not None:
        return dossier_result

    natural_hints = _parse_lead_natural_hints(text)
    if _should_use_lead_natural(natural_hints):
        crm_cards, l_cards, crm_hdr, land_hdr, empty_msg = _items_lead_natural(text, natural_hints, admin=admin)
        l_cards = []
        land_hdr = ''
        if not crm_cards:
            return ([empty_msg], 'lead_natural', 0)
        header_note = "🔎【線索查詢】僅供人工確認，不代表同一人或現任地主"
        crm_hdr = header_note + "\n" + (crm_hdr or "📇【自然語線索】")
        pages = _build_pages(crm_hdr, crm_cards, land_hdr, l_cards)
        return (pages, 'lead_natural', len(crm_cards))

    route_type = detect_query_type(text)
    if route_type == 'land_no':
        return ([
            "線索查詢用來查姓名、身分證、電話或地址。\n"
            "地段地號請改用 🏠 地主查詢，例如：中運段45"
        ], 'land_no_redirect', 0)

    fetcher = _ROUTE_ITEMS.get(route_type, _items_name)
    crm_cards, l_cards, crm_hdr, land_hdr, empty_msg = fetcher(text, admin=admin)
    l_cards = []
    land_hdr = ''
    if not crm_cards:
        if route_type == 'address' and not empty_msg:
            parts = _address_query_parts(text)
            key_parts = parts.get('display_parts') or [text]
            empty_msg = (
                f"地址快取查無「{'＋'.join(key_parts)}」。\n"
                "已用核心地址查詢，不要求里鄰；線索查詢不混主清冊。"
            )
        msg = empty_msg or f"線索查無「{text}」。線索查詢不混主清冊；若要查土地請用 🏠 地主查詢。"
        if "主清冊" not in msg:
            msg += "\n線索查詢不混主清冊；若要查土地請用 🏠 地主查詢。"
        return ([msg], f'lead_{route_type}', 0)

    reverse_cards = _lead_reverse_summary_cards(
        _lead_reverse_rows_for_route(route_type, text),
        admin=admin,
    )
    if reverse_cards:
        crm_cards = list(crm_cards) + reverse_cards

    header_note = "🔎【線索查詢】僅供人工確認，不代表同一人或現任地主"
    if crm_hdr:
        crm_hdr = header_note + "\n" + crm_hdr
    else:
        crm_hdr = header_note
    pages = _build_pages(crm_hdr, crm_cards, land_hdr, l_cards,
                         land_first=(route_type == 'name'))
    return (pages, f'lead_{route_type}', len(crm_cards))

def _name_prefix_condition(column: str, name: str) -> tuple[str, tuple]:
    if len(name) >= 2:
        upper = _prefix_upper_bound(name)
        if upper:
            return f"({column} = ? OR ({column} >= ? AND {column} < ?))", (name, name, upper)
        return f"{column} = ?", (name,)
    upper = _prefix_upper_bound(name)
    if upper:
        return f"{column} >= ? AND {column} < ?", (name, upper)
    return f"{column} = ?", (name,)


def _fetch_name_candidate_rows(name: str) -> list[dict]:
    """Fetch Layer 2 name candidates for the current lead-query scorer."""
    rows: list[dict] = []
    condition, params = _name_prefix_condition("name", name)

    if _housepro_available():
        with sqlite3.connect(f"file:{HOUSEPRO_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            rows.extend(dict(r) for r in con.execute(
                f"""
                SELECT {CRM_SELECT},
                       'owner_contacts' AS source_type,
                       'A' AS source_tier,
                       'high' AS source_confidence
                FROM owner_contacts
                WHERE {condition}
                LIMIT ?
                """,
                (*params, NAME_CANDIDATE_POOL),
            ).fetchall())

    if HOUSEPRO_ACTIVE_V2_DB.exists() and HOUSEPRO_ACTIVE_V2_DB.stat().st_size > 0:
        with sqlite3.connect(f"file:{HOUSEPRO_ACTIVE_V2_DB}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            indexed_condition, indexed_params = _name_prefix_condition("name_norm", name)
            rows.extend(dict(r) for r in con.execute(
                f"""
                SELECT p.name,
                       p.id_no AS card_id,
                       (SELECT value FROM active_contact_methods c
                        WHERE c.id_no = p.id_no AND c.kind = 'mobile' LIMIT 1) AS tel_mobile,
                       (SELECT value FROM active_contact_methods c
                        WHERE c.id_no = p.id_no AND c.kind = 'phone' LIMIT 1) AS tel_c,
                       NULL AS tel_m,
                       (SELECT value FROM active_contact_methods c
                        WHERE c.id_no = p.id_no AND c.kind = 'address' LIMIT 1) AS address,
                       'active_v2' AS source_type,
                       p.best_source_tier AS source_tier,
                       p.confidence AS source_confidence,
                       p.birthday AS birthday
                FROM active_people p
                WHERE {indexed_condition}
                LIMIT ?
                """,
                (*indexed_params, NAME_CANDIDATE_POOL),
            ).fetchall())

            if _active_v2_table_exists(con, "no_id_contacts"):
                no_id_condition, no_id_params = _name_prefix_condition("name_norm", name)
                rows.extend(dict(r) for r in con.execute(
                    f"""
                    SELECT name,
                           '' AS card_id,
                           mobile AS tel_mobile,
                           phone AS tel_c,
                           NULL AS tel_m,
                           address,
                           'no_id_contacts' AS source_type,
                           'no-id' AS source_tier,
                           confidence AS source_confidence,
                           NULL AS birthday,
                           no_id_contact_id AS no_id_contact_id,
                           id_no_raw AS no_id_raw,
                           cardid_type AS cardid_type,
                           lead_type AS lead_type,
                           source_db_path AS source_db_path,
                           source_table AS source_table,
                           source_pk AS source_pk,
                           source_count AS source_count,
                           note AS note
                    FROM no_id_contacts
                    WHERE {no_id_condition}
                    LIMIT ?
                    """,
                    (*no_id_params, NAME_CANDIDATE_POOL),
                ).fetchall())

    deduped: dict[str, dict] = {}
    for row in rows:
        if row.get('source_type') == 'no_id_contacts':
            key = f"noid:{row.get('no_id_contact_id')}"
        else:
            key = (row.get('card_id') or '') + '|' + (row.get('name') or '')
        if key not in deduped:
            deduped[key] = row
    return list(deduped.values())
