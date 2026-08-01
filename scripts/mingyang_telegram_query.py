#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Telegram display adapter for the current 名揚 master workbook.

This module is intentionally read-only.  It gives the Telegram bot a compact
mobile surface over the same current-use master DB and smallwhite indexes used
by 老蕭LAND.app, without importing the Tkinter GUI.
"""

from __future__ import annotations

import json
import importlib.util
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path


ROOT = Path("/Users/xiaomingyang/Desktop/名揚EXCEL")
CURRENT_DB = ROOT / "EXCEL處理區" / "大總表0609正式版_目前使用" / "大總表0609正式版.db"
SMALLWHITE_DIR = ROOT / "飛機銜接待用檔案_資料確認後使用"
SMALLWHITE_ACTIVE_DB = SMALLWHITE_DIR / "11_小白機_Mac目前查詢用_active_v2.db"
SMALLWHITE_SYNC_DB = SMALLWHITE_DIR / "10_小白機_Mac本機同步資料_housepro_sync.db"
SMALLWHITE_REL_DB = SMALLWHITE_DIR / "12_小白機_Mac親屬關係索引_derived_intel.db"
SMALLWHITE_ADDRESS_DB = SMALLWHITE_DIR / "14_小白機_Mac地址索引_address_search.db"
SMALLWHITE_ID_DB = SMALLWHITE_DIR / "13_小白機_Mac身分候選索引_identity_search.db"
SMALLWHITE_USB_FULL_DB = SMALLWHITE_DIR / "16_小白機_USB完整派生來源_Mac保存.db"
SMALLWHITE_DAILY_EVIDENCE_DB = SMALLWHITE_DIR / "17_小白機_Mac日常精簡證據_daily_evidence.db"
SMALLWHITE_HOUSEPRO_PREFIX_DB = SMALLWHITE_DIR / "18_小白機_HousePro前綴工作線索_index.db"
HOUSEPRO_NEW_HOLDINGS_DB = SMALLWHITE_DIR / "23_小白機_HousePro新增資料_持有土地建物索引.db"
SMALLWHITE_DOSSIER_SCRIPT = ROOT / "一鍵工具" / "系統腳本_勿動" / "小白機完整人檔查詢.py"

MASTER_LOOKUP_SHEETS = (
    "主清冊",
    "建地",
    "中壢火車站合建",
    "土地雜",
    "隱匿地址",
    "退件區",
    "系統判斷地址再給我寄看看",
    "備查",
    "已售出",
    "已徵收",
)

MOBILE_PAGE_SIZE = 5

LOCATION_ALIASES = {
    "林口": "新北市林口區",
    "大園": "桃園市大園區",
    "中壢": "桃園市中壢區",
    "蘆竹": "桃園市蘆竹區",
    "龜山": "桃園市龜山區",
    "八德": "桃園市八德區",
}


@lru_cache(maxsize=1)
def _smallwhite_dossier_class():
    if not SMALLWHITE_DOSSIER_SCRIPT.exists():
        return None
    spec = importlib.util.spec_from_file_location("smallwhite_dossier_query", SMALLWHITE_DOSSIER_SCRIPT)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "SmallwhiteDossierQuery", None)


def _connect(path: Path, timeout: int = 8) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
    con.row_factory = sqlite3.Row
    deadline_seconds = float(os.environ.get("MINGYANG_TELEGRAM_SQL_DEADLINE_SECONDS", "4"))
    if deadline_seconds > 0:
        deadline = time.monotonic() + deadline_seconds
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20000)
    return con


def _table_exists(con: sqlite3.Connection, table: str) -> bool:
    return bool(
        con.execute(
            "select 1 from sqlite_master where type in ('table', 'view') and name = ?",
            (table,),
        ).fetchone()
    )


def _norm_text(value: str) -> str:
    return (
        str(value or "")
        .replace("臺", "台")
        .replace("禀", "稟")
        .replace("０", "0")
        .replace("１", "1")
        .replace("２", "2")
        .replace("３", "3")
        .replace("４", "4")
        .replace("５", "5")
        .replace("６", "6")
        .replace("７", "7")
        .replace("８", "8")
        .replace("９", "9")
        .strip()
    )


def _normalize_section_alias_text(value: str) -> str:
    text = _norm_text(value)
    return (
        text.replace("％", "%")
        .replace("果林段", "菓林段")
    )


def _norm_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()


def _norm_phone(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _strip_lead_prefix(value: str) -> str:
    text = _norm_text(value)
    text = re.sub(r"^/lead\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^/線索\s*", "", text)
    text = re.sub(r"^🔎\s*", "", text)
    text = re.sub(r"^(?:名揚)?(?:我要)?(?:搜尋|查詢|查)?線索(?:查詢)?[\s:：]*", "", text)
    return text.strip()


def _strip_owner_prefix(value: str) -> str:
    text = _strip_lead_prefix(value)
    text = re.sub(r"^/(?:地主|owner|land)\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^🏠\s*", "", text)
    text = re.sub(r"^(?:名揚)?(?:我要)?(?:搜尋|查詢|查)?(?:地主|所有權人|地主查詢)[\s:：]*", "", text)
    return text.strip()


def _display_phone(value: str) -> str:
    raw = str(value or "").strip()
    if re.fullmatch(r"\d{3,5}-\d{3,5}", raw.replace("地號", "")):
        return ""
    phone = _norm_phone(value)
    if not phone:
        return ""
    if re.match(r"^00[2-9]\d{6,}$", phone):
        phone = phone[1:]
    if phone.startswith("09") and len(phone) == 10:
        return phone
    if phone.startswith("0") and 8 <= len(phone) <= 11:
        return phone
    return ""


def _id_front4_back1(value: str) -> tuple[str, str] | None:
    value = _norm_id(value)
    if len(value) >= 5 and "*" in value:
        clean = value.replace("*", "")
        if len(clean) >= 5:
            return clean[:4], clean[-1]
    if len(value) == 5:
        return value[:4], value[-1]
    return None


def _id_matches(full_id: str, query_id: str) -> bool:
    full_id = _norm_id(full_id)
    query_id = _norm_id(query_id)
    if not full_id or not query_id:
        return False
    if full_id == query_id:
        return True
    partial = _id_front4_back1(query_id)
    if partial:
        prefix, suffix = partial
        return full_id.startswith(prefix) and full_id.endswith(suffix)
    return full_id.startswith(query_id)


def _next_prefix(text: str) -> str:
    return text[:-1] + chr(ord(text[-1]) + 1) if text else "\U0010ffff"


def _looks_like_address(text: str) -> bool:
    return bool(
        re.search(
            r"[\u4e00-\u9fff]{1,6}(?:縣|市|區|鎮|鄉|里|村|路|街|大道|巷|弄|段)|\d+(?:之\d+)?號",
            str(text or ""),
        )
    )


def _split_leading_name_from_address(text: str) -> tuple[str, str]:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text or not _looks_like_address(text):
        return "", text
    city_match = re.search(
        r"(台北市|新北市|桃園市|台中市|台南市|高雄市|基隆市|新竹市|新竹縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|屏東縣|宜蘭縣|花蓮縣|台東縣|澎湖縣|金門縣|連江縣)",
        text,
    )
    if city_match and city_match.start() > 0:
        return text[: city_match.start()].strip(), text[city_match.start() :].strip()
    spaced = re.match(r"^([\u4e00-\u9fff]{1,4})\s+(.+)$", text)
    if spaced and _looks_like_address(spaced.group(2)):
        return spaced.group(1).strip(), spaced.group(2).strip()
    # 無空白的「林口路120號」這類路名，不能拆成「林」+「口路120號」。
    # 人名+地址若沒有市區或空白，寧可先當完整地址查，避免單姓掃大表。
    return "", text


def _address_tokens(address: str) -> list[str]:
    address = _norm_text(address)
    tokens: list[str] = []
    city = re.search(
        r"(台北市|新北市|桃園市|台中市|台南市|高雄市|基隆市|新竹市|新竹縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|屏東縣|宜蘭縣|花蓮縣|台東縣|澎湖縣|金門縣|連江縣)",
        address,
    )
    tail = address
    if city:
        tokens.append(city.group(1))
        tail = address[city.end() :]
    district = re.search(r"([\u4e00-\u9fff]{1,5}(?:區|鎮|鄉|市))", tail)
    if district:
        tokens.append(district.group(1))
        tail = tail[district.end() :]
    road = re.search(r"([%\u4e00-\u9fff\d]+(?:路|街|大道|巷|弄|段)[%\u4e00-\u9fff\d之\-]*?)", tail)
    if road:
        tokens.append(road.group(1))
    door = re.search(r"(\d+(?:[-之]\d+)?號)", address)
    if door:
        tokens.append(door.group(1).replace("-", "之"))
    return [t for t in tokens if t]


def _wildcard_token_match(token: str, text: str) -> bool:
    token = _norm_text(token).replace("％", "%")
    text = _norm_text(text)
    if "%" not in token:
        return token in text
    pattern = ".*".join(re.escape(part) for part in token.split("%"))
    return bool(re.search(pattern, text))


def _split_query(text: str) -> dict[str, str]:
    raw = _normalize_section_alias_text(_strip_owner_prefix(text))
    id_match = re.search(r"[A-Za-z][0-9*]{2,9}", raw)
    land_match = re.search(r"([%\u4e00-\u9fff\d]{1,8}段)\s*([0-9０-９]{1,4}(?:[-－之][0-9０-９]{1,4})?)?", raw)
    if land_match and any(token in land_match.group(1) for token in ("路", "街", "大道", "巷", "弄")):
        land_match = None
    phone_source = raw
    for match in (id_match, land_match):
        if match:
            phone_source = phone_source.replace(match.group(0), " ")
    phone_match = re.search(r"0?[0-9][0-9\-\s#]{5,}", phone_source)
    list_tag = ""
    if any(token in raw for token in ("付費名單", "戶政", "社區", "名單")) and not _looks_like_address(raw):
        list_tag = raw.strip()
        land_match = None
    inferred_land = None
    if not land_match and not list_tag and not _looks_like_address(raw):
        inferred_land = _infer_section_land(raw)
    id_no = _norm_id(id_match.group(0)) if id_match else ""
    phone = _norm_phone(phone_match.group(0)) if phone_match else ""
    section = land_match.group(1) if land_match else (inferred_land[0] if inferred_land else "")
    land_no = _norm_text(land_match.group(2) or "") if land_match else (inferred_land[1] if inferred_land else "")
    if land_no and phone == _norm_phone(land_no):
        phone = ""
        phone_match = None
    residue = raw
    for match in (id_match, land_match, phone_match):
        if match:
            residue = residue.replace(match.group(0), " ")
    if inferred_land:
        residue = residue.replace(inferred_land[2], " ")
        section_stem = re.sub(r"[0-9０-９].*$", "", inferred_land[2])
        if section_stem:
            residue = re.sub(rf"{re.escape(section_stem)}\s*{re.escape(inferred_land[1])}", " ", residue)
    address = ""
    city_match = re.search(
        r"(台北市|新北市|桃園市|台中市|台南市|高雄市|基隆市|新竹市|新竹縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|屏東縣|宜蘭縣|花蓮縣|台東縣|澎湖縣|金門縣|連江縣)",
        residue,
    )
    if city_match:
        before = residue[: city_match.start()].strip()
        address = residue[city_match.start() :].strip()
        residue = before
    elif _looks_like_address(residue) and not section:
        leading_name, parsed_address = _split_leading_name_from_address(residue)
        address = parsed_address.strip()
        residue = leading_name.strip()
    elif not section:
        for alias, full_address in LOCATION_ALIASES.items():
            alias_pattern = rf"(?<![一-龥]){re.escape(alias)}(?:區|鄉|鎮)?(?![一-龥])"
            suffix_pattern = rf"{re.escape(alias)}(?:區|鄉|鎮)?$"
            if re.search(alias_pattern, residue):
                address = full_address
                residue = re.sub(alias_pattern, " ", residue).strip()
                break
            if re.search(suffix_pattern, residue) and len(residue) > len(alias):
                address = full_address
                residue = re.sub(suffix_pattern, " ", residue).strip()
                break
    name = re.sub(r"[^一-龥A-Za-z0-9（）()·．]", "", residue).strip()
    if name in {"林口", "大園", "中壢", "宜蘭", "頭份", "竹南", "新北", "桃園", "苗栗"}:
        name = ""
    if name.endswith(("先生", "小姐", "女士")) and len(name) <= 4:
        name = name[:1]
    return {
        "name": name,
        "id_no": id_no,
        "phone": phone,
        "address": address,
        "section": section,
        "land_no": land_no,
        "list_tag": list_tag,
    }


def _infer_section_land(raw: str) -> tuple[str, str, str] | None:
    text = re.sub(r"\s+", "", _normalize_section_alias_text(raw))
    m = re.search(r"([\u4e00-\u9fff]{2,12})([0-9]{3,4}(?:[-－之][0-9]{1,4})?)$", text)
    if not m:
        return None
    prefix, land_no = m.group(1), _norm_text(m.group(2))
    if len(prefix) < 2:
        return None
    for alias in ("三塊石", "三塊厝"):
        if prefix.endswith(alias):
            return f"{alias}段", land_no, f"{alias}{land_no}"
    for size in range(min(8, len(prefix)), 1, -1):
        stem = prefix[-size:]
        section = stem if stem.endswith("段") else f"{stem}段"
        if _section_exists(section):
            return section, land_no, f"{stem}{land_no}"
    section_stem = prefix[-4:]
    section = section_stem if section_stem.endswith("段") else f"{section_stem}段"
    return section, land_no, f"{section_stem}{land_no}"


def _section_variants(section: str) -> list[str]:
    clean_section = _normalize_section_alias_text(section)
    variants: list[str] = []
    base_values = [clean_section]
    if clean_section.endswith("段"):
        base_values.append(clean_section[:-1])
    if clean_section.endswith("小段"):
        base_values.append(clean_section[:-2])
    small_match = re.search(r"(.+?段)(.+?小段)$", clean_section)
    if small_match:
        base_values.extend([small_match.group(1), small_match.group(2), small_match.group(2)[:-2]])
    for value in base_values:
        value = value.strip()
        if value and value not in variants:
            variants.append(value)
    extra: list[str] = []
    for value in variants:
        if "菓林" in value:
            extra.extend([
                value.replace("菓林", "果林"),
                value.replace("菓林", "%林"),
            ])
        if "果林" in value:
            extra.append(value.replace("果林", "菓林"))
        if "三塊石" in value:
            extra.extend([
                value.replace("三塊石", "三塊厝"),
                value.replace("三塊石", "三塊厝").rstrip("段") + "小段",
                "埔心段三塊厝小段",
            ])
        if "三塊厝" in value:
            extra.extend([value.replace("三塊厝", "三塊石")])
    for value in extra:
        value = value.strip()
        if value and value not in variants:
            variants.append(value)
    return variants


def _strict_section_variants(section: str) -> list[str]:
    return [variant for variant in _section_variants(section) if "%" not in variant and "％" not in variant]


@lru_cache(maxsize=512)
def _section_exists(section: str) -> bool:
    if not CURRENT_DB.exists():
        return False
    try:
        with _connect(CURRENT_DB) as con:
            for sheet in MASTER_LOOKUP_SHEETS:
                table = f"sheet_{sheet}"
                if not _table_exists(con, table):
                    continue
                for variant in _section_variants(section):
                    row = con.execute(
                        f'select 1 from "{table}" where "地段" like ? limit 1',
                        (f"%{variant}%",),
                    ).fetchone()
                    if row:
                        return True
    except sqlite3.Error:
        return False
    return False


def _master_rows(query: dict[str, str], limit: int = 60) -> list[dict[str, str]]:
    if not CURRENT_DB.exists():
        return []
    rows: list[dict[str, str]] = []
    name = query.get("name", "")
    id_no = query.get("id_no", "")
    phone = query.get("phone", "")
    address = query.get("address", "")
    section = query.get("section", "")
    land_no = query.get("land_no", "")
    address_tokens = _address_tokens(address) if address else []
    with _connect(CURRENT_DB) as con:
        for sheet in MASTER_LOOKUP_SHEETS:
            table = f"sheet_{sheet}"
            if not _table_exists(con, table):
                continue
            clauses: list[str] = []
            values: list[str] = []
            if section:
                section_variants = _strict_section_variants(section) if land_no else _section_variants(section)
                clauses.append("(" + " or ".join('"地段" like ?' for _ in section_variants) + ")")
                values.extend(f"%{variant}%" for variant in section_variants)
            if land_no:
                clauses.append('replace(replace("地號", \'地號\', \'\'), \'－\', \'-\') = ?')
                values.append(_canonical_land_no(land_no))
            if id_no:
                partial = _id_front4_back1(id_no)
                if partial:
                    prefix, suffix = partial
                    clauses.append('("統一編號" = ? or ("統一編號" >= ? and "統一編號" < ? and "統一編號" like ?))')
                    values.extend([id_no, prefix, _next_prefix(prefix), f"{prefix}%{suffix}"])
                else:
                    clauses.append('("統一編號" = ? or ("統一編號" >= ? and "統一編號" < ?))')
                    values.extend([id_no, id_no, _next_prefix(id_no)])
            if name:
                name_sql, name_values = _owner_name_clause(name)
                clauses.append(name_sql)
                values.extend(name_values)
            if phone:
                clauses.append('replace(replace(replace("電話", "-", ""), " ", ""), "#", "") like ?')
                values.append(f"%{phone}%")
            if address and not any((id_no, name, phone, section, land_no)):
                for token in address_tokens:
                    clauses.append('replace("住址", "臺", "台") like ?')
                    values.append(f"%{token}%")
            if not clauses:
                continue
            sql = f'select * from "{table}" where {" and ".join(clauses)} limit ?'
            values.append(max(1, limit - len(rows)))
            for row in con.execute(sql, values).fetchall():
                data = {key: str(row[key] or "") for key in row.keys()}
                data["_sheet"] = data.get("source_sheet") or sheet
                data["_row"] = data.get("source_row") or data.get("row_number") or ""
                if id_no and not _id_matches(data.get("統一編號", ""), id_no):
                    continue
                if address_tokens:
                    haystack = _norm_text(
                        "".join(
                            [
                                data.get("縣市", ""),
                                data.get("地區", ""),
                                data.get("地段", ""),
                                data.get("地號", ""),
                                data.get("住址", ""),
                            ]
                        )
                    )
                    if not all(_wildcard_token_match(token, haystack) for token in address_tokens):
                        continue
                data["_score"] = str(_score_master(data, query, address_tokens))
                rows.append(data)
            if len(rows) >= limit:
                break
    rows.extend(_housepro_new_master_rows(query, limit=max(0, limit - len(rows))))
    rows.sort(key=lambda row: (-int(row.get("_score") or 0), row.get("_sheet", ""), int(row.get("_row") or 0)))
    return rows[:limit]


def _housepro_new_master_rows(query: dict[str, str], limit: int = 40) -> list[dict[str, str]]:
    if limit <= 0 or not HOUSEPRO_NEW_HOLDINGS_DB.exists():
        return []
    name = query.get("name", "")
    id_no = query.get("id_no", "")
    address = query.get("address", "")
    section = query.get("section", "")
    land_no = query.get("land_no", "")
    if not any((name, id_no, section, land_no)):
        return []
    address_tokens = _address_tokens(address) if address else []
    clauses: list[str] = []
    values: list[str] = []
    if section:
        section_variants = _strict_section_variants(section) if land_no else _section_variants(section)
        per_variant = '(replace(coalesce(h."地段", ""), "(" || coalesce(h."官方段代碼", "") || ")", "") like ? or h."地段" like ? or h."小段" like ?)'
        clauses.append("(" + " or ".join(per_variant for _ in section_variants) + ")")
        for variant in section_variants:
            values.extend([f"%{variant}%", f"%{variant}%", f"%{variant}%"])
    if land_no:
        clauses.append('h."地號" = ?')
        values.append(_canonical_housepro_land_no(land_no))
    if id_no:
        partial = _id_front4_back1(id_no)
        if partial:
            prefix, suffix = partial
            clauses.append('(h."統一編號" = ? or (h."統一編號" >= ? and h."統一編號" < ? and h."統一編號" like ?))')
            values.extend([id_no, prefix, _next_prefix(prefix), f"{prefix}%{suffix}"])
        else:
            clauses.append('(h."統一編號" = ? or (h."統一編號" >= ? and h."統一編號" < ?))')
            values.extend([id_no, id_no, _next_prefix(id_no)])
    if name:
        if len(name) >= 2:
            clauses.append('(h."所有權人" = ? or (h."所有權人" >= ? and h."所有權人" < ?))')
            values.extend([name, name, _next_prefix(name)])
        else:
            clauses.append('h."所有權人" like ?')
            values.append(f"{name}%")
    try:
        with _connect(HOUSEPRO_NEW_HOLDINGS_DB) as con:
            hp_view = (
                "housepro_new_master27_official_indexed"
                if _table_exists(con, "housepro_new_master27_official_indexed")
                else "housepro_new_master27_official"
                if _table_exists(con, "housepro_new_master27_official")
                else "housepro_new_master27"
            )
            if not _table_exists(con, hp_view):
                return []
            hp_source_sql = f"""
                select h.holding_id,
                       h.資料類型,
                       h.縣市,
                       h.地區,
                       h.地段,
                       h.小段,
                       h.地號,
                       h.登記次序,
                       h.所有權人,
                       h.統一編號,
                       h.住址,
                       h.電話,
                       h.備註,
                       h.資料來源,
                       h.source_table,
                       h.分區,
                       h.土地總坪數,
                       h.土地用途分類,
                       h.官方土地面積坪,
                       h.官方校正狀態,
                       h.官方段代碼
                from {hp_view} h
                union all
                select h.holding_id,
                       h.kind as 資料類型,
                       h.縣市,
                       h.地區,
                       h.地段,
                       h.小段,
                       h.地號,
                       h.登記次序,
                       h.所有權人,
                       h.統一編號,
                       h.住址,
                       h.電話,
                       h.備註,
                       h.資料來源,
                       h.source_table,
                       h.分區,
                       h.area as 土地總坪數,
                       '' as 土地用途分類,
                       '' as 官方土地面積坪,
                       '' as 官方校正狀態,
                       '' as 官方段代碼
                from housepro_new_holdings h
                where h.kind='建物'
            """
            rows = con.execute(
                f"""
                select h.holding_id,
                       h.資料類型,
                       h.縣市,
                       h.地區,
                       h.地段,
                       h.小段,
                       h.地號,
                       h.登記次序,
                       h.所有權人,
                       h.統一編號,
                       h.住址,
                       h.電話,
                       h.備註,
                       h.資料來源,
                       h.source_table,
                       h.分區,
                       h.土地總坪數,
                       h.土地用途分類,
                       h.官方土地面積坪,
                       h.官方校正狀態
                from ({hp_source_sql}) h
                where {' and '.join(clauses)}
                order by h.資料類型, h.縣市, h.地區, h.地段, h.小段, h.地號, h.登記次序
                limit ?
                """,
                (*values, limit),
            ).fetchall()
    except sqlite3.Error:
        return []
    out: list[dict[str, str]] = []
    for row in rows:
        data = {key: str(row[key] or "") for key in row.keys()}
        if address_tokens:
            haystack = _norm_text(
                "".join(
                    [
                        data.get("縣市", ""),
                        data.get("地區", ""),
                        data.get("地段", ""),
                        data.get("地號", ""),
                        data.get("住址", ""),
                    ]
                )
            )
            if not all(_wildcard_token_match(token, haystack) for token in address_tokens):
                continue
        data["_sheet"] = "HousePro新增"
        data["_row"] = data.get("holding_id", "")
        data["_score"] = "70"
        data["已售出"] = ""
        data["登記日期"] = ""
        data["登記原因"] = data.get("資料類型", "")
        data["分子"] = ""
        data["分母"] = ""
        data["電傳註記"] = "HousePro新增土地/建物查詢層；不代表覆蓋大總表"
        out.append(data)
    return out


def _owner_name_clause(name: str) -> tuple[str, list[str]]:
    name = str(name or "").strip()
    if "銀行" in name and "商業銀行" not in name:
        prefix = name.split("銀行", 1)[0]
        if prefix:
            return '("所有權人" like ? and "所有權人" like ?)', [f"%{prefix}%", "%銀行%"]
    for keyword in ("農會", "學校", "區公所", "市公所", "股份有限公司", "有限公司"):
        if keyword in name and len(name.replace(keyword, "")) >= 2:
            prefix = name.replace(keyword, "")
            return '("所有權人" like ? and "所有權人" like ?)', [f"%{prefix}%", f"%{keyword}%"]
    return '"所有權人" like ?', [f"%{name}%"]


def _canonical_land_no(land_no: str) -> str:
    text = _norm_text(land_no).replace("－", "-").replace("之", "-")
    m = re.match(r"^(\d{1,4})(?:-(\d{1,4}))?$", text)
    if not m:
        return text
    main = m.group(1).zfill(4)
    sub = (m.group(2) or "0").zfill(4)
    return f"{main}-{sub}"


def _canonical_housepro_land_no(land_no: str) -> str:
    text = _norm_text(land_no).replace("－", "-").replace("之", "-")
    m = re.match(r"^(\d{1,4})(?:-(\d{1,4}))?$", text)
    if not m:
        return text
    main = m.group(1).zfill(4)
    sub = (m.group(2) or "0").zfill(4)
    return f"{main}-{sub}"


def _score_master(row: dict[str, str], query: dict[str, str], address_tokens: list[str]) -> int:
    score = 0
    if query.get("section") and query["section"] in row.get("地段", ""):
        score += 45
    if query.get("land_no") and query["land_no"].replace("之", "-") in row.get("地號", ""):
        score += 35
    if query.get("id_no") and _id_matches(row.get("統一編號", ""), query["id_no"]):
        score += 80
    owner = row.get("所有權人", "")
    name = query.get("name", "")
    if name:
        score += 40 if owner == name else 25 if owner.startswith(name) else 12 if name in owner else 0
    if query.get("phone") and query["phone"] in _norm_phone(row.get("電話", "")):
        score += 50
    addr = _norm_text(row.get("住址", ""))
    score += sum(8 for token in address_tokens if _wildcard_token_match(token, addr))
    return score


def _format_master_row(row: dict[str, str], idx: int) -> str:
    is_building = _is_building_row(row)
    kind = "建物" if is_building else "土地"
    number_label = "建號" if is_building else "地號"
    land = f"{row.get('縣市','')}{row.get('地區','')} {row.get('地段','')}{row.get('小段','')} {number_label}:{row.get('地號','')}".strip()
    owner = row.get("所有權人", "")
    id_no = row.get("統一編號", "")
    phone = _display_phone(row.get("電話", ""))
    address = row.get("住址", "")
    share = ""
    if row.get("分子") or row.get("分母"):
        share = f"；持分 {row.get('分子') or '?'} / {row.get('分母') or '?'}"
    note_parts = []
    if row.get("分區"):
        note_parts.append(f"分區:{_short_note(row.get('分區', ''), 28)}")
    if row.get("土地用途分類"):
        note_parts.append(f"用途:{row.get('土地用途分類')}")
    official_area = str(row.get("官方土地面積坪", "") or "").strip()
    fallback_area = str(row.get("土地總坪數", "") or "").strip()
    if official_area:
        note_parts.append(f"官方面積坪:{official_area}")
    elif fallback_area:
        note_parts.append(f"面積坪:{fallback_area}")
    if row.get("官方校正狀態"):
        note_parts.append(f"官方校正:{_short_note(row.get('官方校正狀態', ''), 30)}")
    if row.get("_overlap_note"):
        note_parts.append(_short_note(row.get("_overlap_note", ""), 68))
    for key in ("備註", "電傳註記", "已售出"):
        value = str(row.get(key, "") or "").strip()
        if len(value) == 1 and value.isascii() and value.isalpha():
            continue
        if value:
            note_parts.append(f"{key}:{_short_note(value, 42)}")
    lines = [
        f"{idx}. [{kind}] {row.get('_sheet','')}#{row.get('_row','')} {land}",
        f"👤 {owner}  🪪 {id_no or '無'}{share}",
    ]
    if phone:
        lines.append(f"📞 {phone}")
    if address:
        lines.append(f"🏠 {address}")
    if row.get("登記原因") or row.get("登記日期"):
        lines.append(f"📅 {row.get('登記日期','')} {row.get('登記原因','')}".strip())
    if note_parts:
        lines.append("📝 " + "；".join(note_parts))
    return "\n".join(lines)


def _short_note(value: str, max_len: int = 42) -> str:
    value = re.sub(r"\s+", "", str(value or "").strip())
    return value if len(value) <= max_len else value[: max_len - 1] + "…"


def _is_sold_row(row: dict[str, str]) -> bool:
    return row.get("_sheet") == "已售出" or bool(str(row.get("已售出", "")).strip())


def _is_formal_inactive_row(row: dict[str, str]) -> bool:
    text = " ".join(str(row.get(key, "") or "") for key in ("_sheet", "已售出", "分區", "土地用途分類", "備註", "電傳註記"))
    return _is_sold_row(row) or any(token in text for token in ("已徵收", "區段徵收", "已售出"))


def _is_building_row(row: dict[str, str]) -> bool:
    text = " ".join(
        str(row.get(key, "") or "")
        for key in ("資料類型", "登記原因", "資料來源", "source_table", "備註")
    )
    return "建物" in text or "building" in text.lower()


def _row_is_housepro_new(row: dict[str, str]) -> bool:
    return row.get("_sheet") == "HousePro新增" or "HousePro新增" in row.get("電傳註記", "")


def _date_rank(value: str) -> int:
    text = _norm_text(value)
    if not text:
        return 0
    m = re.search(r"(?:民國)?(\d{2,3})[年/-](\d{1,2})[月/-](\d{1,2})", text)
    if m:
        year = int(m.group(1))
        if year < 1911:
            year += 1911
        return year * 10000 + int(m.group(2)) * 100 + int(m.group(3))
    m = re.search(r"((?:19|20)\d{2})[年/-](\d{1,2})[月/-](\d{1,2})", text)
    if m:
        return int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3))
    return 0


def _section_key(value: str) -> str:
    text = _norm_text(value)
    text = re.sub(r"\(\d+\)", "", text)
    text = text.replace("三塊石", "三塊厝")
    return text


def _overlap_key(row: dict[str, str], query: dict[str, str]) -> tuple[str, str, str]:
    land_no = _canonical_housepro_land_no(row.get("地號", ""))
    if query.get("section") and query.get("land_no"):
        return ("query_land", _section_key(query.get("section", "")), _canonical_housepro_land_no(query.get("land_no", "")))
    return (_section_key(row.get("地段", "") + row.get("小段", "")), row.get("地區", ""), land_no)


def _same_identity(left: dict[str, str], right: dict[str, str]) -> bool:
    left_id = _norm_id(left.get("統一編號", ""))
    right_id = _norm_id(right.get("統一編號", ""))
    if left_id and right_id and "*" not in left_id and "*" not in right_id and left_id == right_id:
        return True
    return bool(left.get("所有權人") and left.get("所有權人") == right.get("所有權人"))


def _apply_overlap_judgement(rows: list[dict[str, str]], query: dict[str, str]) -> None:
    groups: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        if row.get("地號"):
            groups[_overlap_key(row, query)].append(row)
    for group_rows in groups.values():
        hp_rows = [row for row in group_rows if _row_is_housepro_new(row)]
        master_rows = [row for row in group_rows if not _row_is_housepro_new(row)]
        if not hp_rows or not master_rows:
            continue
        hp_newest = max((_date_rank(row.get("登記日期", "")) for row in hp_rows), default=0)
        master_newest = max((_date_rank(row.get("登記日期", "")) for row in master_rows), default=0)
        any_inactive_master = any(_is_formal_inactive_row(row) for row in master_rows)
        for row in group_rows:
            other_layer = master_rows if _row_is_housepro_new(row) else hp_rows
            same_person = any(_same_identity(row, other) for other in other_layer)
            if same_person:
                note = "重疊判斷:主清冊/HousePro同地同人，可互補身分地址電話；權屬不自動覆蓋"
            elif hp_newest and master_newest:
                if hp_newest > master_newest:
                    note = "重疊判斷:HousePro登記日較新，列為可能較新權屬，需電傳/APP確認"
                elif master_newest > hp_newest:
                    note = "重疊判斷:主清冊登記日較新，正式層優先；HousePro作身份地址線索"
                else:
                    note = "重疊判斷:同地號不同人且登記日相同，需人工核對"
            elif any_inactive_master:
                note = "重疊判斷:主清冊含已售出/已徵收/區段徵收狀態，正式層優先；HousePro可能是舊權屬或補強線索"
            else:
                note = "重疊判斷:同地號不同來源但日期不足；HousePro不覆蓋主清冊，需人工核對"
            row["_overlap_note"] = note


def _owner_summary(rows: list[dict[str, str]], query: dict[str, str]) -> str:
    if not rows:
        return ""
    if query.get("name") and not query.get("section"):
        groups: dict[tuple[str, str, str], dict[str, object]] = {}
        for row in rows:
            key = (
                row.get("所有權人", ""),
                row.get("統一編號", "") or "無身分證",
                _norm_text(row.get("住址", ""))[:24],
            )
            group = groups.setdefault(
                key,
                {"count": 0, "land": 0, "building": 0, "locations": [], "address": row.get("住址", "")},
            )
            group["count"] = int(group["count"]) + 1
            reason = row.get("登記原因", "") or row.get("資料類型", "")
            if "建物" in reason:
                group["building"] = int(group["building"]) + 1
            else:
                group["land"] = int(group["land"]) + 1
            location = "".join(
                part for part in (row.get("縣市", ""), row.get("地區", ""), row.get("地段", ""), row.get("小段", "")) if part
            )
            if location and location not in group["locations"]:
                group["locations"].append(location)
        lines = [f"同名身分群 {len(groups)} 組；明細 {len(rows)} 筆"]
        for idx, ((owner, id_no, _addr_key), group) in enumerate(
            sorted(groups.items(), key=lambda item: (-int(item[1]["count"]), item[0][1]))[:6],
            1,
        ):
            kind_counts = []
            if int(group["land"]):
                kind_counts.append(f"土地{group['land']}")
            if int(group["building"]):
                kind_counts.append(f"建物{group['building']}")
            locations = "、".join(group["locations"][:3])
            address = _short_note(str(group.get("address") or ""), 32)
            lines.append(f"{idx}. {owner} {id_no}：{group['count']}筆（{'、'.join(kind_counts)}）；{locations}；{address}")
        if len(groups) > 6:
            lines.append(f"另 {len(groups) - 6} 組，請翻頁看明細")
        return "\n".join(lines)
    if not query.get("section"):
        return ""
    active = [row for row in rows if not _is_sold_row(row)]
    sold = [row for row in rows if _is_sold_row(row)]
    lines = []
    land_label = f"{query.get('section','')}{query.get('land_no','')}".strip()
    if active:
        owners = []
        seen_owners: set[str] = set()
        for row in active:
            owner_key = "|".join([row.get("所有權人", ""), row.get("統一編號", ""), row.get("登記次序", "")])
            if owner_key in seen_owners:
                continue
            seen_owners.add(owner_key)
            share = ""
            if row.get("分子") or row.get("分母"):
                share = f" {row.get('分子') or '?'}/{row.get('分母') or '?'}"
            owners.append(f"{row.get('所有權人','')}{share}")
            if len(owners) >= 12:
                break
        lines.append(f"結論：{land_label} 目前有效地主：{'、'.join(owners)}")
        if len(seen_owners) > len(owners):
            lines[-1] += f"（另 {len(seen_owners) - len(owners)} 位請翻頁）"
    if sold:
        sold_names = "、".join(dict.fromkeys(row.get("所有權人", "") for row in sold[:4] if row.get("所有權人")))
        if sold_names:
            lines.append(f"已售出/歷史列：{sold_names}")
    sheet_counts = Counter(row.get("_sheet", "") for row in rows)
    lines.append("分頁：" + "、".join(f"{k}{v}" for k, v in sheet_counts.items() if k))
    return "\n".join(lines)


def _smallwhite_people(query: dict[str, str], limit: int = 8) -> list[dict[str, str]]:
    use_deep_dossier = os.environ.get("MINGYANG_TELEGRAM_DEEP_DOSSIER", "0") == "1"
    if use_deep_dossier and (query.get("name") or query.get("id_no") or query.get("address") or query.get("list_tag")):
        dossier_people = _smallwhite_dossier_people(query, limit=limit)
        if dossier_people:
            return dossier_people
    if not SMALLWHITE_ACTIVE_DB.exists():
        return []
    name = query.get("name", "")
    id_no = query.get("id_no", "")
    phone = query.get("phone", "")
    found: dict[str, dict[str, str]] = {}
    with _connect(SMALLWHITE_ACTIVE_DB) as con:
        ids: list[str] = []
        if id_no:
            partial = _id_front4_back1(id_no)
            if partial:
                prefix, suffix = partial
                rows = con.execute(
                    """
                    select id_no from active_people
                    where id_no >= ? and id_no < ? and id_no like ?
                    limit 80
                    """,
                    (prefix, _next_prefix(prefix), f"{prefix}%{suffix}"),
                ).fetchall()
            else:
                rows = con.execute(
                    "select id_no from active_people where id_no >= ? and id_no < ? limit 80",
                    (id_no, _next_prefix(id_no)),
                ).fetchall()
            ids.extend(row["id_no"] for row in rows)
        if phone and len(phone) >= 5:
            variants = [phone, phone[1:] if phone.startswith("0") else "0" + phone]
            for variant in dict.fromkeys(variants):
                rows = con.execute(
                    """
                    select distinct id_no from active_contact_methods
                    where kind in ('phone','mobile') and normalized_value = ?
                    limit 40
                    """,
                    (variant,),
                ).fetchall()
                ids.extend(row["id_no"] for row in rows)
        if name and len(name) >= 2:
            rows = con.execute(
                """
                select id_no from active_people
                where name_norm = ? or name_norm >= ? and name_norm < ?
                limit 40
                """,
                (name, name, _next_prefix(name)),
            ).fetchall()
            ids.extend(row["id_no"] for row in rows)
        for person_id in dict.fromkeys(ids):
            person = con.execute(
                """
                select id_no, id_masked, name, birthday, best_source_tier, confidence
                from active_people where id_no = ? limit 1
                """,
                (person_id,),
            ).fetchone()
            if not person:
                continue
            if id_no and not _id_matches(person["id_no"], id_no):
                continue
            if name and len(name) == 1 and not str(person["name"] or "").startswith(name):
                continue
            contacts = con.execute(
                """
                select kind, value, source_tier, confidence
                from active_contact_methods
                where id_no = ?
                order by source_tier, contact_method_id
                limit 12
                """,
                (person_id,),
            ).fetchall()
            phones: list[str] = []
            addresses: list[str] = []
            for contact in contacts:
                value = str(contact["value"] or "").replace("\ue2f3", "菓").strip()
                if not value:
                    continue
                if contact["kind"] in {"phone", "mobile"}:
                    display = _display_phone(value)
                    if display not in phones:
                        phones.append(display)
                elif contact["kind"] == "address":
                    value = _norm_text(value)
                    if value not in addresses:
                        addresses.append(value)
            found[person_id] = {
                "id_no": person["id_no"],
                "id_masked": person["id_masked"] or "",
                "name": person["name"] or "",
                "birthday": person["birthday"] or "",
                "tier": person["best_source_tier"] or "",
                "confidence": person["confidence"] or "",
                "phones": "、".join(phones[:3]),
                "addresses": "、".join(addresses[:3]),
            }
            if len(found) >= limit:
                break
    return list(found.values())


def _smallwhite_dossier_people(query: dict[str, str], limit: int = 8) -> list[dict[str, str]]:
    cls = _smallwhite_dossier_class()
    if cls is None:
        return []
    try:
        dossier_query = cls()
        if query.get("list_tag"):
            ids = _housepro_new_list_tag_ids(query["list_tag"], limit=limit)
            dossier = {
                "people": [dossier_query._person_card(id_no) for id_no in ids],
                "resolved_count": len(ids),
            }
        else:
            dossier = dossier_query.build_dossier(
                name=query.get("name", ""),
                id_no=query.get("id_no", ""),
                address=query.get("address", ""),
                limit=limit,
            )
    except Exception:
        return []
    people: list[dict[str, str]] = []
    for person in dossier.get("people", [])[:limit]:
        phones = [
            _display_phone(str(item.get("value") or ""))
            for item in person.get("direct_phones", [])[:3]
            if str(item.get("value") or "").strip()
        ]
        addresses = [
            _norm_text(str(item.get("value") or ""))
            for item in person.get("direct_addresses", [])[:3]
            if str(item.get("value") or "").strip()
        ]
        companies = [str(item.get("value") or "").strip() for item in person.get("companies", [])[:3]]
        company_phones = [_display_phone(str(item.get("value") or "")) for item in person.get("company_phones", [])[:2]]
        company_addresses = [_norm_text(str(item.get("value") or "")) for item in person.get("company_addresses", [])[:2]]
        source_labels = [str(item.get("value") or "").strip() for item in person.get("source_labels", [])[:3]]
        bridge_values = [
            str(item.get("value") or item.get("linked_id_no") or "").strip()
            for item in person.get("bridges", [])[:4]
        ]
        relation_values = []
        for item in person.get("relationships", [])[:8]:
            value = str(item.get("value") or "").strip()
            note = str(item.get("note") or item.get("relation_type") or "").strip()
            if not value:
                continue
            if note:
                value = f"{note}:{value}"
            relation_values.append(value)
        new_addresses = []
        for row in person.get("housepro_new_person_addresses", [])[:4]:
            value = str(row.get("value") or "").strip()
            kind = str(row.get("address_kind") or "").strip()
            phone_text = str(row.get("phone_text") or "").strip()
            if value:
                item = f"{kind}:{value}" if kind else value
                if phone_text:
                    item += f"；同列電話:{phone_text}"
                new_addresses.append(item)
        new_tags = []
        for row in person.get("housepro_new_list_tags", [])[:3]:
            community = str(row.get("community_name") or "").strip()
            list_type = str(row.get("list_type") or "").strip()
            if community:
                new_tags.append(f"{list_type or '名單'}:{community}")
        holdings = []
        for row in person.get("housepro_new_holdings", [])[:5]:
            land = f"{row.get('kind') or ''}:{row.get('city_section') or ''} {row.get('no') or ''}".strip()
            owner = " ".join(part for part in (str(row.get("register_seq") or ""), str(row.get("owner_name") or ""), str(row.get("id_no") or "")) if part)
            holdings.append(f"{land}；登記:{owner}")
        company_parts: list[str] = []
        if companies:
            company_parts.append("公司:" + "、".join(_dedupe(companies)[:3]))
        if company_phones:
            company_parts.append("公司電話:" + "、".join(_dedupe(company_phones)[:2]))
        if company_addresses:
            company_parts.append("公司址:" + "、".join(_dedupe(company_addresses)[:2]))
        if source_labels or new_tags:
            company_parts.append("來源/名單:" + "、".join(_dedupe(source_labels + new_tags)[:4]))
        people.append(
            {
                "id_no": str(person.get("id_no") or ""),
                "id_masked": "",
                "name": str(person.get("name") or ""),
                "birthday": str(person.get("birthday") or ""),
                "tier": str(person.get("source_tier") or ""),
                "confidence": str(person.get("confidence") or ""),
                "phones": "、".join(_dedupe(phones)[:3]),
                "addresses": "、".join(_dedupe(addresses)[:3]),
                "company_summary": "；".join(company_parts),
                "bridge_summary": "社區/同資料橋接：" + "、".join(_dedupe(bridge_values)[:4]) if bridge_values else "",
                "relationship_summary": "親屬:" + "、".join(_dedupe(relation_values)[:6]) if relation_values else "",
                "housepro_address_summary": "HousePro多地址:" + "、".join(_dedupe(new_addresses)[:4]) if new_addresses else "",
                "housepro_holding_summary": f"HousePro持有:{person.get('housepro_new_holdings_count') or len(holdings)}筆；" + "、".join(_dedupe(holdings)[:5]) if holdings or person.get("housepro_new_holdings_count") else "",
            }
        )
    return people


def _housepro_new_list_tag_ids(text: str, limit: int = 8) -> list[str]:
    if not text or not SMALLWHITE_DOSSIER_SCRIPT.exists():
        return []
    cls = _smallwhite_dossier_class()
    if cls is None:
        return []
    db = getattr(cls(), "housepro_new_full_db", None)
    if not db or not Path(db).exists():
        return []
    needle = str(text or "").strip()
    like = f"%{needle}%"
    try:
        with _connect(Path(db), timeout=8) as con:
            if _table_exists(con, "new_people"):
                rows = con.execute(
                    """
                    select distinct CardID
                    from new_people
                    where (NickName = ? or Source = ?)
                      and CardID is not null and CardID != ''
                    order by ID
                    limit ?
                    """,
                    (needle, needle, limit),
                ).fetchall()
                if not rows:
                    rows = con.execute(
                        """
                        select distinct CardID
                        from new_people
                        where (NickName like ? or Source like ?)
                          and CardID is not null and CardID != ''
                        order by ID
                        limit ?
                        """,
                        (like, like, limit),
                    ).fetchall()
            elif _table_exists(con, "new_people_full_fields"):
                rows = con.execute(
                    """
                    select distinct CardID
                    from new_people_full_fields
                    where (CommunityName = ? or ListType = ? or SourceName = ?)
                      and CardID is not null and CardID != ''
                    order by WindowsSortOrder, source_row_id
                    limit ?
                    """,
                    (needle, needle, needle, limit),
                ).fetchall()
                if not rows:
                    rows = con.execute(
                        """
                        select distinct CardID
                        from new_people_full_fields
                        where (CommunityName like ? or ListType like ? or SourceName like ?)
                          and CardID is not null and CardID != ''
                        order by WindowsSortOrder, source_row_id
                        limit ?
                        """,
                        (like, like, like, limit),
                    ).fetchall()
            else:
                rows = []
    except sqlite3.Error:
        return []
    return [_norm_id(row["CardID"]) for row in rows if _norm_id(row["CardID"])]


def _address_hits(query: dict[str, str], limit: int = 10) -> list[dict[str, str]]:
    address = query.get("address", "")
    if not address or not SMALLWHITE_ADDRESS_DB.exists():
        return []
    tokens = _address_tokens(address)
    if not tokens:
        return []
    clauses: list[str] = []
    values: list[str] = []
    for token in tokens:
        if token.endswith(("縣", "市")):
            clauses.append("replace(city, '臺', '台') = ?")
        elif token.endswith(("區", "鎮", "鄉")):
            clauses.append("replace(district, '臺', '台') = ?")
        elif token.endswith("號"):
            clauses.append("doorplate like ?")
            token = f"{token}%"
        else:
            clauses.append("replace(address_norm, '臺', '台') like ?")
            token = f"%{token}%"
        values.append(token)
    with _connect(SMALLWHITE_ADDRESS_DB) as con:
        rows = con.execute(
            f"""
            select id_no, city, district, doorplate, address
            from address_search
            where {' and '.join(clauses)}
            limit ?
            """,
            (*values, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def _identity_candidates(query: dict[str, str], limit: int = 8) -> list[dict[str, str]]:
    name = query.get("name", "")
    if not name or len(name) < 2 or not SMALLWHITE_ID_DB.exists():
        return []
    with _connect(SMALLWHITE_ID_DB) as con:
        rows = con.execute(
            """
            select id_no, name, best_source_tier, source_count
            from identity_search
            where name_norm = ?
            order by best_source_tier, source_count desc
            limit ?
            """,
            (name, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = _norm_text(raw)
        if not value or value in seen:
            continue
        result.append(value)
        seen.add(value)
    return result


@lru_cache(maxsize=20000)
def _active_name_for_id(id_no: str) -> str:
    id_no = _norm_id(id_no)
    if not id_no or not SMALLWHITE_ACTIVE_DB.exists():
        return ""
    try:
        with _connect(SMALLWHITE_ACTIVE_DB) as con:
            row = con.execute("select name from active_people where id_no = ? limit 1", (id_no,)).fetchone()
    except sqlite3.Error:
        return ""
    return str(row["name"] or "").strip() if row else ""


@lru_cache(maxsize=12000)
def _social_contact_summary_for_id(id_no: str) -> str:
    id_no = _norm_id(id_no)
    if not id_no:
        return ""
    wanted = {"company", "company_phone", "company_address", "old_address", "other_address"}
    buckets: dict[str, list[str]] = {key: [] for key in wanted}
    rows = []
    if SMALLWHITE_DAILY_EVIDENCE_DB.exists():
        try:
            with _connect(SMALLWHITE_DAILY_EVIDENCE_DB, timeout=4) as con:
                rows = con.execute(
                    """
                    select kind, value
                    from daily_contact_evidence
                    where id_no = ?
                      and kind in ('company','company_phone','company_address','old_address','other_address')
                    order by evidence_id
                    limit 80
                    """,
                    (id_no,),
                ).fetchall()
        except sqlite3.Error:
            rows = []
    if SMALLWHITE_HOUSEPRO_PREFIX_DB.exists():
        try:
            with _connect(SMALLWHITE_HOUSEPRO_PREFIX_DB, timeout=4) as con:
                prefix_rows = con.execute(
                    """
                    select kind, value
                    from housepro_work_company_index
                    where full_id = ?
                      and kind in ('company','company_phone','company_address','old_address','other_address')
                    order by confidence desc, evidence_id
                    limit 40
                    """,
                    (id_no,),
                ).fetchall()
            rows = list(rows) + list(prefix_rows)
        except sqlite3.Error:
            pass
    if not rows and not SMALLWHITE_USB_FULL_DB.exists():
        return ""
    try:
        if not rows:
            with _connect(SMALLWHITE_USB_FULL_DB, timeout=8) as con:
                rows = con.execute(
                    """
                    select kind, value
                    from housepro_contact_methods_ext indexed by idx_cme_id
                    where id_no = ?
                      and kind in ('company','company_phone','company_address','old_address','other_address')
                    order by ext_id
                    limit 80
                    """,
                    (id_no,),
                ).fetchall()
    except sqlite3.Error:
        return ""
    for row in rows:
        kind = str(row["kind"] or "")
        value = str(row["value"] or "").strip()
        if kind not in wanted or not value:
            continue
        if kind == "company_phone":
            value = _display_phone(value)
        buckets[kind].append(value)
    parts: list[str] = []
    labels = {
        "company": "公司",
        "company_phone": "公司電話",
        "company_address": "公司址",
        "old_address": "舊址",
        "other_address": "其他址",
    }
    for kind in ("company", "company_phone", "company_address", "old_address", "other_address"):
        values = _dedupe(buckets[kind])[:3 if kind == "company" else 2]
        if values:
            parts.append(f"{labels[kind]}:{'、'.join(values)}")
    return "；".join(parts)


@lru_cache(maxsize=12000)
def _social_bridge_ids_for_id(id_no: str) -> tuple[str, ...]:
    id_no = _norm_id(id_no)
    if not id_no:
        return ()
    ids: list[str] = []
    if SMALLWHITE_DAILY_EVIDENCE_DB.exists():
        try:
            with _connect(SMALLWHITE_DAILY_EVIDENCE_DB, timeout=4) as con:
                bridge_rows = con.execute(
                    """
                    select linked_id_no
                    from daily_bridge_ids
                    where id_no = ?
                    order by bridge_row_id
                    limit 50
                    """,
                    (id_no,),
                ).fetchall()
            ids.extend(_norm_id(row["linked_id_no"]) for row in bridge_rows)
        except sqlite3.Error:
            ids = []
    if ids:
        return tuple([value for value in dict.fromkeys(ids) if re.fullmatch(r"[A-Z][12]\d{8}", value) and value != id_no][:8])
    if not SMALLWHITE_USB_FULL_DB.exists():
        return ()
    try:
        with _connect(SMALLWHITE_USB_FULL_DB, timeout=8) as con:
            alias_rows = con.execute(
                """
                select value
                from housepro_contact_methods_ext indexed by idx_cme_id
                where id_no = ? and kind = 'alias'
                order by ext_id
                limit 20
                """,
                (id_no,),
            ).fetchall()
            slot_rows = con.execute(
                """
                select related_id_no
                from housepro_family_slots indexed by idx_fs_pid
                where person_id_no = ?
                order by slot_no
                limit 30
                """,
                (id_no,),
            ).fetchall()
    except sqlite3.Error:
        return ()
    for row in alias_rows:
        candidate = _norm_id(row["value"])
        if re.fullmatch(r"[A-Z][12]\d{8}", candidate) and candidate != id_no:
            ids.append(candidate)
    for row in slot_rows:
        candidate = _norm_id(row["related_id_no"])
        if re.fullmatch(r"[A-Z][12]\d{8}", candidate) and candidate != id_no:
            ids.append(candidate)
    return tuple(list(dict.fromkeys(ids))[:8])


def _social_bridge_summary_for_id(id_no: str) -> str:
    linked = _social_bridge_ids_for_id(id_no)
    if not linked:
        return ""
    labels: list[str] = []
    for linked_id in linked[:5]:
        name = _active_name_for_id(linked_id)
        labels.append(f"{name or '姓名待核'} {linked_id}")
    return "社區/同資料橋接：" + "、".join(labels)


@lru_cache(maxsize=12000)
def _relationship_summary_for_id(id_no: str) -> str:
    id_no = _norm_id(id_no)
    if not id_no:
        return ""
    parts: list[str] = []
    try:
        if SMALLWHITE_REL_DB.exists():
            with _connect(SMALLWHITE_REL_DB, timeout=8) as con:
                spouses = con.execute(
                    """
                    select spouse_name as name, spouse_id_no as id_no
                    from spouse_edges
                    where person_id_no = ?
                    order by edge_id
                    limit 3
                    """,
                    (id_no,),
                ).fetchall()
                parents = con.execute(
                    """
                    select parent_role_hint as role, parent_name as name, parent_id_no as id_no
                    from parent_child_edges
                    where child_id_no = ?
                    order by edge_id
                    limit 3
                    """,
                    (id_no,),
                ).fetchall()
                children = con.execute(
                    """
                    select child_name as name, child_id_no as id_no
                    from parent_child_edges
                    where parent_id_no = ?
                    order by edge_id
                    limit 3
                    """,
                    (id_no,),
                ).fetchall()
                household = con.execute(
                    """
                    select household_role as role, related_name as name, related_id_no as id_no
                    from household_edges
                    where person_id_no = ?
                    order by edge_id
                    limit 4
                    """,
                    (id_no,),
                ).fetchall()
                if spouses:
                    parts.append("配偶:" + "、".join(f"{row['name'] or '姓名待核'} {row['id_no'] or ''}".strip() for row in spouses))
                if parents:
                    parts.append("父母:" + "、".join(f"{row['role'] or ''}{row['name'] or '姓名待核'} {row['id_no'] or ''}".strip() for row in parents))
                if children:
                    parts.append("子女:" + "、".join(f"{row['name'] or '姓名待核'} {row['id_no'] or ''}".strip() for row in children))
                if household:
                    parts.append("同戶:" + "、".join(f"{row['role'] or ''}{row['name'] or '姓名待核'} {row['id_no'] or ''}".strip() for row in household))
    except sqlite3.Error:
        parts = []
    if not parts and SMALLWHITE_ACTIVE_DB.exists():
        try:
            with _connect(SMALLWHITE_ACTIVE_DB, timeout=8) as con:
                rows = con.execute(
                    """
                    select relation_type, related_name, related_id_no
                    from active_relationship_edges
                    where person_id_no = ?
                    order by relation_type, relation_id
                    limit 8
                    """,
                    (id_no,),
                ).fetchall()
        except sqlite3.Error:
            rows = []
        if rows:
            parts.append(
                "親屬:"
                + "、".join(
                    f"{row['relation_type'] or ''}{row['related_name'] or '姓名待核'} {row['related_id_no'] or ''}".strip()
                    for row in rows[:6]
                )
            )
    return "；".join(part for part in parts if part)[:260]


def _chunk(items: list[str], header: str) -> list[str]:
    pages: list[str] = []
    for start in range(0, len(items), MOBILE_PAGE_SIZE):
        body = "\n\n".join(items[start : start + MOBILE_PAGE_SIZE])
        page_no = start // MOBILE_PAGE_SIZE + 1
        page_count = (len(items) + MOBILE_PAGE_SIZE - 1) // MOBILE_PAGE_SIZE
        pages.append(f"{header}\n第 {page_no}/{page_count} 頁\n\n{body}")
    return pages or [header + "\n\n查無。"]


def build_mingyang_owner_pages(text: str, admin: bool = False) -> tuple[list[str], str, int]:
    query = _split_query(text)
    if not any(query.values()):
        return ([OWNER_HELP], "help", 0)
    rows = _master_rows(query, limit=80)
    route = "land_no" if query.get("section") else "master"
    if not rows:
        people = _smallwhite_people(query, limit=5)
        lines = ["🏠【名揚地主查詢】大總表查無正式地主。"]
        if people:
            lines.append("以下只是小白機線索，供人工確認：")
            for idx, person in enumerate(people, 1):
                lines.append(_format_person(person, idx))
        else:
            lines.append("小白機也查無明確人員線索。")
        return (["\n\n".join(lines)], route, len(people))
    _apply_overlap_judgement(rows, query)
    items = [_format_master_row(row, idx) for idx, row in enumerate(rows, 1)]
    summary = _owner_summary(rows, query)
    header = f"🏠【名揚地主查詢】大總表命中 {len(rows)} 筆"
    if summary:
        header += f"\n{summary}"
    pages = _chunk(items, header)
    if summary and len(items) > MOBILE_PAGE_SIZE:
        pages = [
            header + "\n\n明細已分頁；用下方上一頁/下一頁查看每筆土地與建物。",
            *pages,
        ]
    return (pages, route, len(rows))


def _compact_land_label(row: dict[str, str]) -> str:
    district = "".join(part for part in (row.get("縣市", ""), row.get("地區", "")) if part)
    section = "".join(part for part in (row.get("地段", ""), row.get("小段", "")) if part)
    land_no = _canonical_housepro_land_no(str(row.get("地號", "") or "").replace("地號", "").replace("建號", ""))
    kind = "建物" if _is_building_row(row) else "土地"
    number_label = "建號" if kind == "建物" else "地號"
    return f"{kind}{number_label} {district} {section} {land_no}".strip()


def _format_master_compact(rows: list[dict[str, str]], *, max_items: int = 18) -> str:
    if not rows:
        return "【土地/建物】查無。"
    labels: list[str] = []
    for row in rows:
        label = _compact_land_label(row)
        if label and label not in labels:
            labels.append(label)
    kind_counts = Counter(label.split(" ", 1)[0] for label in labels if label)
    header_parts = []
    if kind_counts.get("土地"):
        header_parts.append(f"土地{kind_counts['土地']}")
    if kind_counts.get("建物"):
        header_parts.append(f"建物{kind_counts['建物']}")
    lines = [f"【土地/建物】去重 {len(labels)} 筆" + (f"（{'、'.join(header_parts)}）" if header_parts else "")]
    for idx, label in enumerate(labels[:max_items], 1):
        lines.append(f"{idx}. {label}")
    if len(labels) > max_items:
        lines.append(f"...另 {len(labels) - max_items} 筆，用 /地主 查完整分頁")
    return "\n".join(lines)


def _short_field(value: str, max_len: int = 110) -> str:
    value = re.sub(r"\s+", "", str(value or "").strip())
    return value if len(value) <= max_len else value[: max_len - 1] + "…"


def _strip_summary_label(value: str) -> str:
    value = str(value or "")
    for label in ("公司:", "社區/同資料橋接：", "親屬:", "登記地址:"):
        value = value.replace(label, "")
    return value


def build_mingyang_lead_pages(text: str, admin: bool = False) -> tuple[list[str], str, int]:
    query = _split_query(text)
    if not any(query.values()):
        return ([LEAD_HELP], "help", 0)
    people = _smallwhite_people(query, limit=12)
    master = _master_rows(query, limit=80 if people else 10)
    _apply_overlap_judgement(master, query)
    address_rows = [] if people else _address_hits(query, limit=8)
    identities = [] if people else _identity_candidates(query, limit=8)
    blocks: list[str] = ["🔎【名揚線索查詢】只供人工核對，不代表同一人或現任地主。"]
    if people:
        blocks.append("【人檔】\n" + "\n\n".join(_format_person(person, idx) for idx, person in enumerate(people[:5], 1)))
    else:
        blocks.append("【人檔】查無。")
    blocks.append(_format_master_compact(master) if master else "【土地/建物】查無。")
    if address_rows:
        addr_lines = []
        for row in address_rows:
            addr_lines.append(f"- {row.get('id_no','')}：{_norm_text(row.get('address',''))}")
        blocks.append("【地址索引】\n" + "\n".join(addr_lines))
    if identities:
        id_lines = [f"- {row.get('name','')} {row.get('id_no','')} 來源 {row.get('best_source_tier','')} 筆數 {row.get('source_count','')}" for row in identities]
        blocks.append("【身分候選】\n" + "\n".join(id_lines))
    text_blocks: list[str] = []
    current = ""
    for block in blocks:
        if len(current) + len(block) + 2 > 3300:
            text_blocks.append(current)
            current = block
        else:
            current = block if not current else current + "\n\n" + block
    if current:
        text_blocks.append(current)
    if master and len(master) > 12:
        detail_header = f"【土地/建物明細】{query.get('name') or query.get('id_no') or text} 共 {len(master)} 筆"
        detail_items = [_format_master_row(row, idx) for idx, row in enumerate(master, 1)]
        text_blocks.extend(_chunk(detail_items, detail_header))
    hit_count = len(master) + len(people) + len(address_rows) + len(identities)
    return (text_blocks, "lead", hit_count)


def _format_person(person: dict[str, str], idx: int) -> str:
    id_no = person.get("id_no", "") or person.get("id_masked", "")
    lines = [
        f"{idx}. {person.get('name','') or '姓名待核'}｜{id_no or '無身分證'}｜可信度 {person.get('confidence','')}",
    ]
    if person.get("phones"):
        lines.append(f"電話：{_short_field(person['phones'], 70)}")
    if person.get("addresses"):
        lines.append(f"地址：{_short_field(person['addresses'], 90)}")
    if id_no:
        social_contact = person.get("company_summary") or _social_contact_summary_for_id(id_no)
        bridge = person.get("bridge_summary") or _social_bridge_summary_for_id(id_no)
        relation = person.get("relationship_summary") or _relationship_summary_for_id(id_no)
        if social_contact:
            lines.append(f"公司/工作：{_short_field(_strip_summary_label(social_contact), 105)}")
        if bridge:
            lines.append(f"社區/同址：{_short_field(_strip_summary_label(bridge), 90)}")
        if relation:
            lines.append(f"親屬：{_short_field(_strip_summary_label(relation), 105)}")
    if person.get("housepro_address_summary"):
        lines.append(f"HousePro地址：{_short_field(_strip_summary_label(person['housepro_address_summary'].replace('HousePro多地址:', '')), 100)}")
    if person.get("housepro_holding_summary"):
        holding_summary = person["housepro_holding_summary"].replace("HousePro持有:", "").split("；", 1)[0]
        lines.append(f"HousePro持有：{_short_field(holding_summary, 60)}")
    return "\n".join(lines)


OWNER_HELP = (
    "🏠 名揚地主查詢\n\n"
    "可輸入：地段地號、姓名、身分證、電話、地址。\n"
    "例：力行段1039、林口區中正路、A1234、0912、王小明。"
)

LEAD_HELP = (
    "🔎 名揚線索查詢\n\n"
    "用來查小白機/地址/身分候選，結果只供人工核對。\n"
    "例：王小明 A1234 林口區中正路、0912345678。"
)
