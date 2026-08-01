#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Export a human-friendly realprice-hit transcript decision workbook.

This is an action queue, not a full match audit:
- read active master-list rows only
- match by city + district + section + land number
- exclude realprice transactions when parsed transcript evidence, active SQL
  latest-registration evidence, representative registration-sequence evidence,
  or government-owner evidence shows the event is already reflected
- do not write SQLite
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
PRICE_DB = PROJECT_ROOT / "db" / "land_intel.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
HUMAN_QUEUE_DIR = Path("/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理")
FOUNDI_ESTIMATE_NOTES = PROJECT_ROOT / "data" / "manual" / "foundi_estimate_sequence_notes.csv"
BACKEND_REALPRICE_REVIEW_FROM = date(date.today().year, 1, 1)
PENDING_DECISION = "待判斷是否調閱電傳"
NOTE_DROPDOWN_OPTIONS = [
    "已是最新資料",
    "人工另調電傳",
    "需再查證",
    "地址需確認",
]
ADDRESS_NOTE_OPTIONS_BY_SHEET = {
    "隱匿地址": ["地址已確認"],
    "信件退回": ["地址已確認"],
}
MAX_REQUEST_REPRESENTATIVES_PER_LAND = 5
HEADER_ROW_HEIGHT = 30
DATA_ROW_HEIGHT = 25
STANDARD_COLUMN_WIDTHS = {
    "電傳決策": 26,
    "人工備註": 22,
    "主力大類": 14,
    "細分類": 16,
    "實價比對": 12,
    "同批命中筆數": 14,
    "備查大類": 18,
    "分類": 16,
    "縣市": 12,
    "地區": 12,
    "地段": 18,
    "小段": 18,
    "登記次序": 12,
    "地號": 14,
    "登記日期": 13,
    "登記原因": 14,
    "持分": 12,
    "持分坪數": 14,
    "土地總坪數": 14,
    "實價移轉坪數": 14,
    "實價成交日期": 13,
    "實價總價(萬)": 14,
    "實價單價(萬/坪)": 14,
    "所有權人": 16,
    "身分證字號": 14,
    "地主地址": 38,
    "原清冊地址": 38,
    "電話": 14,
    "比對電話": 14,
    "主清冊備註": 26,
    "交易標的": 12,
    "實價備註": 36,
    "官方揭露期別": 14,
    "行政區排行": 12,
    "地段位置或門牌": 42,
    "同批命中地號": 32,
    "電傳證據狀態": 26,
    "主清冊電傳來源": 32,
    "日期判斷": 42,
    "最後比對日": 18,
    "來源分頁": 12,
    "來源列": 10,
    "寄信狀態": 18,
    "實價追蹤": 14,
    "實價命中數": 12,
    "電傳比對": 22,
    "電傳比對數": 12,
    "地址來源": 16,
    "電傳姓名": 16,
    "電傳地址": 38,
    "電傳登記日期": 14,
    "來源備註": 36,
    "電傳來源": 36,
    "主清冊ID": 14,
    "實價ID": 14,
    "實價唯一鍵": 24,
    "人工作業列號": 14,
    "原人工作業列號": 14,
    "推測原因": 36,
    "決策唯一鍵": 28,
}
DECISION_KEY_HEADER = "決策唯一鍵"
BACKEND_INVENTORY_TAGS = {
    "航空城一期",
    "中壢體育園區已徵收",
    "中路二段已徵收",
    "泰山已徵收",
}
REALPRICE_REFERENCE_TAGS = {
    "實價備查",
    "龍科三期",
    "嘉義太保",
    "南科",
    "彰化水五金",
    "台中航空城",
    "屏東高鐵",
    "苗栗大矽谷",
}
DEFAULT_REFERENCE_ONLY_TAGS = BACKEND_INVENTORY_TAGS | REALPRICE_REFERENCE_TAGS
REFERENCE_HEADER_CATEGORY_BY_TAG = {
    "航空城一期": "已徵收命中備查",
    "中壢體育園區已徵收": "已徵收命中備查",
    "中路二段已徵收": "已徵收命中備查",
    "泰山已徵收": "已徵收命中備查",
    "實價備查": "一般實價備查",
    "龍科三期": "徵收區備查",
    "嘉義太保": "徵收區備查",
    "南科": "徵收區備查",
    "彰化水五金": "徵收區備查",
    "台中航空城": "徵收區備查",
    "屏東高鐵": "徵收區備查",
    "苗栗大矽谷": "徵收區備查",
}
MAIN_HEADER_CATEGORY_BY_TAG = {
    "市府二期": "區段徵收",
    "捷運綠線": "區段徵收",
    "台鐵紅線": "區段徵收",
    "宜蘭高鐵": "區段徵收",
    "青埔建地": "重劃區建地",
    "A20建地": "重劃區建地",
    "客運園區": "重劃區建地",
    "安置街廓": "重劃區建地",
    "經國特區": "重劃區建地",
    "體育園區": "重劃區建地",
    "菓林重劃區": "重劃區建地",
    "苗栗高鐵": "重劃區建地",
    "建地": "集中建地",
}

BRACKET_RE = re.compile(r"^(.+?)\s*\(\d{4}\)$")
FULL_ROC_ID_RE = re.compile(r"^[A-Z][12]\d{8}$")

FRONT_HEADERS = [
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
    "主清冊備註",
    "登記原因",
    "交易標的",
    "實價備註",
    "同批命中地號",
    "電傳證據狀態",
    "主清冊電傳來源",
    "日期判斷",
    "最後比對日",
    DECISION_KEY_HEADER,
]

TECH_HEADERS = [
    "人工作業列號",
    DECISION_KEY_HEADER,
    "主清冊ID",
    "實價ID",
    "實價唯一鍵",
    "比對鍵",
    "主力大類",
    "細分類",
    "縣市",
    "地區",
    "地段",
    "小段",
    "地號",
    "代表登記次序",
    "同地號命中登記次序",
    "實價原始日期",
    "主清冊登記原始日期",
    "交易土地筆數",
    "同地號命中地主數",
    "同地號命中主清冊ID",
    "代表人判斷",
    "調閱代表人數",
    "調閱人數上限",
    "調閱防呆",
    "主清冊電傳來源",
    "已排除原因",
]

REFERENCE_HIT_HEADERS = [
    "電傳決策",
    "人工備註",
    "實價比對",
    "同批命中筆數",
    "備查大類",
    "分類",
    "縣市",
    "地區",
    "地段",
    "小段",
    "地號",
    "所有權人",
    "登記日期",
    "登記原因",
    "持分坪數",
    "土地總坪數",
    "實價成交日期",
    "實價移轉坪數",
    "實價總價(萬)",
    "實價單價(萬/坪)",
    "交易標的",
    "實價備註",
    "主清冊ID",
    "實價ID",
    "實價唯一鍵",
    "電傳來源",
    DECISION_KEY_HEADER,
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

ADDRESS_FOLLOWUP_HEADERS = [
    "電傳決策",
    "人工備註",
    "實價成交日期",
    "實價移轉坪數",
    "實價總價(萬)",
    "實價單價(萬/坪)",
    "來源分頁",
    "來源列",
    "寄信狀態",
    "實價追蹤",
    "實價命中數",
    "電傳比對",
    "電傳比對數",
    "分類",
    "縣市",
    "地區",
    "地段",
    "小段",
    "地號",
    "登記次序",
    "所有權人",
    "原清冊地址",
    "地址來源",
    "電傳姓名",
    "電傳地址",
    "電傳登記日期",
    "來源備註",
    "電傳來源",
    DECISION_KEY_HEADER,
]

BUILT_SURFACE_HEADERS = [
    "原人工作業列號",
    "推測原因",
    "主力大類",
    "細分類",
    "縣市",
    "地區",
    "地段",
    "小段",
    "地號",
    "實價成交日期",
    "實價移轉坪數",
    "實價總價(萬)",
    "實價單價(萬/坪)",
    "交易標的",
    "實價備註",
    "所有權人",
    "地主地址",
    "電傳證據狀態",
]


def strip_bracket(raw: object) -> str:
    s = str(raw or "").strip()
    m = BRACKET_RE.match(s)
    return m.group(1).strip() if m else s


def norm_land_no(raw: object) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"之", "-", s)
    s = re.sub(r"[^\d\-]", "", s)
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{4}$", s):
        return s
    if re.match(r"^\d{8}$", s):
        return f"{s[:4]}-{s[4:]}"
    m = re.match(r"^(\d+)-(\d+)$", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):04d}"
    m = re.match(r"^(\d+)$", s)
    if m:
        return f"{int(m.group(1)):04d}-0000"
    return s


def norm_text(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def decision_key(*parts: object) -> str:
    return "|".join(norm_text(part) for part in parts)


def norm_section(raw: object) -> str:
    return norm_text(strip_bracket(raw))


def cadastral_section_with_sub(section: object, sub_section: object) -> str:
    section_norm = norm_section(section)
    sub_norm = norm_text(sub_section)
    if not sub_norm:
        return section_norm
    if sub_norm == section_norm or sub_norm in section_norm:
        return section_norm
    return f"{section_norm}{sub_norm}"


def build_city_alias(master_cities: set[str], realprice_cities: set[str]) -> dict[str, str]:
    alias: dict[str, str] = {}
    for city in master_cities:
        alias[city] = city
        alt = city.replace("臺", "台") if "臺" in city else city.replace("台", "臺")
        if alt in realprice_cities:
            alias[alt] = city
    return alias


def parse_to_date(raw: object) -> date | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s or s in {"—", "-", "民國---年--月--日"}:
        return None
    s = s.replace("民國", "")
    s = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?$", "", s)

    patterns = [
        (r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", 1911),
        (r"^(\d{2,3})年(\d{1,2})月(\d{1,2})日$", 1911),
        (r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", 0),
    ]
    for pattern, offset in patterns:
        m = re.match(pattern, s)
        if not m:
            continue
        try:
            return date(int(m.group(1)) + offset, int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    m = re.match(r"^(\d{7})$", s)
    if m:
        try:
            return date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:7]))
        except ValueError:
            return None

    m = re.match(r"^(\d{8})$", s)
    if m:
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        except ValueError:
            return None
    return None


def roc_date(raw: object) -> str:
    dt = parse_to_date(raw)
    if not dt:
        return str(raw or "")
    return f"{dt.year - 1911:03d}/{dt.month:02d}/{dt.day:02d}"


def fmt_number(raw: object, digits: int = 0) -> str:
    if raw in (None, ""):
        return ""
    try:
        return f"{float(raw):,.{digits}f}"
    except (TypeError, ValueError):
        return str(raw)


def fmt_area(raw: object) -> str:
    return fmt_number(raw, 2)


def fmt_share(row: dict) -> str:
    numer = row.get("share_numer")
    denom = row.get("share_denom")
    if numer in (None, "") or denom in (None, ""):
        return row.get("ownership_range") or ""
    return f"{fmt_number(numer)}/{fmt_number(denom)}"


def sum_number(rows: list[dict], key: str) -> float | None:
    values = [numeric_value(row.get(key)) for row in rows if row.get(key) not in (None, "")]
    if not values:
        return None
    return sum(values)


def common_value(rows: list[dict], key: str) -> str:
    values = []
    seen = set()
    for row in rows:
        value = str(row.get(key) or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        values.append(value)
    if not values:
        return ""
    if len(values) == 1:
        return values[0]
    return "；".join(values[:3]) + (f"；另{len(values)-3}筆" if len(values) > 3 else "")


def numeric_value(raw: object) -> float:
    if raw in (None, ""):
        return 0.0
    try:
        return float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def share_ratio(row: dict) -> float:
    numer = numeric_value(row.get("share_numer"))
    denom = numeric_value(row.get("share_denom"))
    if numer > 0 and denom > 0:
        return numer / denom
    return 0.0


def reg_seq_number(row: dict) -> int:
    raw = str(row.get("reg_seq") or "").strip()
    digits = re.sub(r"\D", "", raw)
    return int(digits) if digits else 0


def representative_owner(masters: list[dict]) -> dict:
    return max(
        masters,
        key=lambda row: (
            1 if int(row.get("is_sold") or 0) != 1 else 0,
            numeric_value(row.get("actual_owned_area")),
            share_ratio(row),
            parse_to_date(row.get("reg_date")) or date.min,
            1 if reg_seq_number(row) else 0,
            reg_seq_number(row),
            int(row.get("id") or 0),
        ),
    )


def reference_only_reason(masters: list[dict], excluded_tags: set[str]) -> str:
    tags = {
        str(row.get("location_tag") or "").strip()
        for row in masters
        if str(row.get("location_tag") or "").strip()
    }
    matched = sorted(tags & excluded_tags)
    if matched and all(str(row.get("location_tag") or "").strip() in excluded_tags for row in masters):
        matched_set = set(matched)
        if matched_set <= BACKEND_INVENTORY_TAGS:
            layer = "已徵收命中備查"
            note = f"已徵收/後台庫存分類仍有 {BACKEND_REALPRICE_REVIEW_FROM.isoformat()} 以後實價命中時，移至實價備查命中供人工確認分類；舊實價只留技術備查"
        elif matched_set <= REALPRICE_REFERENCE_TAGS:
            layer = "實價備查型"
            note = "不人工調閱；有實價命中只進備查檢視"
        else:
            layer = "後台/備查混合"
            note = "不進一般實價電傳工作單"
        return f"主清冊 location_tag={','.join(matched)}；{layer}：{note}"
    return ""


def tag_summary(masters: list[dict], master: dict | None = None) -> str:
    if master and str(master.get("location_tag") or "").strip():
        return str(master.get("location_tag") or "").strip()
    tags = sorted({
        str(row.get("location_tag") or "").strip()
        for row in masters
        if str(row.get("location_tag") or "").strip()
    })
    return "、".join(tags)


def main_header_category(location_tag: str) -> str:
    return MAIN_HEADER_CATEGORY_BY_TAG.get(str(location_tag or "").strip(), "")


def reference_header_category(location_tag: str) -> str:
    return REFERENCE_HEADER_CATEGORY_BY_TAG.get(str(location_tag or "").strip(), "")


def land_tags(masters: list[dict]) -> set[str]:
    return {
        str(row.get("location_tag") or "").strip()
        for row in masters
        if str(row.get("location_tag") or "").strip()
    }


def backend_inventory_only(masters: list[dict]) -> bool:
    tags = land_tags(masters)
    return bool(tags) and tags <= BACKEND_INVENTORY_TAGS


def latest_master_reg_date(masters: list[dict]) -> date | None:
    dates = [parse_to_date(row.get("reg_date")) for row in masters]
    dates = [dt for dt in dates if dt]
    return max(dates) if dates else None


def built_surface_reason(row: dict) -> str:
    tag = str(row.get("細分類") or "").strip()
    main_category = str(row.get("主力大類") or "").strip()
    if "建地" not in tag and "建地" not in main_category and tag not in {
        "青埔建地",
        "A20建地",
        "客運園區",
        "安置街廓",
        "經國特區",
        "體育園區",
        "苗栗高鐵",
    }:
        return ""
    target = str(row.get("交易標的") or "").strip()
    note = str(row.get("實價備註") or "").strip()
    reasons: list[str] = []
    if any(token in target for token in ["房地", "建物", "租賃房屋"]):
        reasons.append(f"交易標的含建物/房屋：{target}")
    if "車位" in target:
        reasons.append(f"交易標的含車位：{target}")
    if target and target != "土地" and not reasons:
        reasons.append(f"交易標的非純土地：{target}")
    if any(token in note for token in ["建物", "車位", "裝潢", "增建", "房屋", "預售屋"]):
        reasons.append("實價備註含建物/車位/裝潢/增建線索")
    return "；".join(dict.fromkeys(reasons))


def display_realprice_tracking_status(raw: object) -> str:
    return {
        "pending": "待追蹤",
        "matched": "實價命中",
        "no_match": "未命中實價",
        "untrackable_missing_key": "缺地籍資料，無法追蹤實價",
    }.get(str(raw or "").strip(), str(raw or "").strip())


def display_transcript_match_status(raw: object) -> str:
    return {
        "matched_same_address": "已對到舊電傳，地址相同",
        "matched_address_diff": "已對到舊電傳，地址不同",
        "newer_transcript_seq": "已對到較新電傳次序",
        "matched_missing_followup_seq": "追蹤資料缺次序，已對到同人同日同地址電傳",
        "newer_transcript_seq_missing_followup_seq": "追蹤資料缺次序，已對到較新電傳",
        "missing_followup_seq_manual_review": "追蹤資料缺次序，需人工確認",
        "same_land_seq_not_found_manual_review": "同地號無對應登記次序，需人工確認",
        "weak_cadastral_candidate_missing_followup_seq": "追蹤資料缺次序，需人工確認",
        "weak_cadastral_candidate_no_matching_seq": "同地號無對應登記次序，需人工確認",
        "weak_cadastral_candidate_no_seq": "同地號無對應登記次序，需人工確認",
        "no_transcript_match": "未對到舊電傳，待新電傳確認",
    }.get(str(raw or "").strip(), str(raw or "").strip())


def estimate_note_key(
    city: object,
    district: object,
    section: object,
    sub_section: object,
    land_no: object,
) -> tuple[str, str, str, str, str]:
    return (
        norm_text(city),
        norm_text(district),
        norm_text(strip_bracket(section)),
        norm_text(sub_section),
        norm_land_no(land_no),
    )


def load_foundi_estimate_notes() -> dict[tuple[str, str, str, str, str], str]:
    if not FOUNDI_ESTIMATE_NOTES.exists():
        return {}
    notes: dict[tuple[str, str, str, str, str], str] = {}
    with FOUNDI_ESTIMATE_NOTES.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            key = estimate_note_key(
                row.get("city"),
                row.get("district"),
                row.get("section"),
                row.get("sub_section"),
                row.get("land_no"),
            )
            note = str(row.get("note") or "").strip()
            if key[1] and key[2] and key[4] and note:
                notes[key] = note
    return notes


def foundi_estimate_note_for(row: dict, notes: dict[tuple[str, str, str, str, str], str]) -> str:
    if not notes:
        return ""
    key = estimate_note_key(
        row.get("city"),
        row.get("district"),
        row.get("section_raw") or row.get("地段"),
        row.get("sub_section") or row.get("小段"),
        row.get("land_no_raw") or row.get("normalized_land_no") or row.get("地號"),
    )
    if key in notes:
        return notes[key]
    no_city_key = ("", *key[1:])
    if no_city_key in notes:
        return notes[no_city_key]
    for note_key, note in notes.items():
        if note_key[1:] == key[1:]:
            return note
    return ""


def display_mail_status(raw: object) -> str:
    return {
        "do_not_mail_broker": "仲介，不寄信",
        "address_hidden_needs_verification": "地址隱匿，待查證",
        "returned_needs_address_verification": "信件退回，待查證",
    }.get(str(raw or "").strip(), str(raw or "").strip())


def display_address_source_type(raw: object) -> str:
    return {
        "manual_query_unverified": "人工查詢，未驗證",
        "transcript_displayed": "電傳顯示地址",
        "unknown": "未標示",
    }.get(str(raw or "").strip(), str(raw or "").strip())


def manual_candidate_masters(masters: list[dict], excluded_tags: set[str]) -> list[dict]:
    eligible = [
        row for row in masters
        if str(row.get("location_tag") or "").strip() not in excluded_tags
    ]
    return eligible or masters


def reference_hit_rows(masters: list[dict], txs: list[dict]) -> list[dict]:
    rows: list[dict] = []
    reference_tags = REALPRICE_REFERENCE_TAGS | BACKEND_INVENTORY_TAGS
    reference_masters = [
        master for master in masters
        if str(master.get("location_tag") or "").strip() in reference_tags
    ]
    if not reference_masters:
        return rows
    tags = sorted({
        str(master.get("location_tag") or "").strip()
        for master in reference_masters
        if str(master.get("location_tag") or "").strip()
    })
    if set(tags) <= BACKEND_INVENTORY_TAGS:
        trade_dt = txs[0].get("_trade_dt") if txs else None
        if trade_dt and trade_dt < BACKEND_REALPRICE_REVIEW_FROM:
            return rows
    primary_tag = next((tag for tag in tags if tag != "實價備查"), tags[0])
    primary_masters = [
        master for master in reference_masters
        if str(master.get("location_tag") or "").strip() == primary_tag
    ] or reference_masters
    master = representative_owner(primary_masters)
    sample_tx = txs[0]
    batch_land_numbers = transaction_batch_land_numbers(txs)
    land_count = transaction_land_count(txs)
    total_price = sum_number(txs, "total_price_wan")
    total_area_ping = sum_number(txs, "area_ping")
    unit_per_ping = (total_price / total_area_ping) if total_price and total_area_ping else None
    unit_display = fmt_number(unit_per_ping, 2) if unit_per_ping is not None else common_value(txs, "unit_price_per_ping_wan")
    duplicate_note = duplicate_official_signal_note(txs)
    tx_ids = "、".join(str(tx.get("id") or "") for tx in txs if tx.get("id"))
    tx_keys = "、".join(str(tx.get("unique_key") or "") for tx in txs if tx.get("unique_key"))
    row_decision_key = decision_key(
        "REFERENCE",
        master.get("city") or sample_tx.get("city") or "",
        master.get("district") or sample_tx.get("district") or "",
        master.get("section_raw") or sample_tx.get("section_name") or "",
        master.get("sub_section") or "",
        master.get("land_no_raw") or sample_tx.get("land_number") or "",
        sample_tx.get("trade_date") or "",
        tx_ids,
    )
    rows.append({
        "電傳決策": PENDING_DECISION,
        "人工備註": "",
        "實價比對": "實價命中",
        "同批命中筆數": len(txs),
        "備查大類": reference_header_category(primary_tag),
        "分類": "、".join(tags),
        "縣市": master.get("city") or sample_tx.get("city") or "",
        "地區": master.get("district") or sample_tx.get("district") or "",
        "地段": master.get("section_raw") or sample_tx.get("section_name") or "",
        "小段": master.get("sub_section") or "",
        "地號": master.get("land_no_raw") or sample_tx.get("land_number") or "",
        "所有權人": master.get("owner_name") or "",
        "登記日期": roc_date(master.get("reg_date")),
        "登記原因": master.get("reg_reason") or "",
        "持分坪數": fmt_area(master.get("actual_owned_area")),
        "土地總坪數": fmt_area(master.get("total_area_ping")),
        "實價成交日期": roc_date(sample_tx.get("trade_date")),
        "實價移轉坪數": fmt_area(total_area_ping),
        "實價總價(萬)": fmt_number(total_price),
        "實價單價(萬/坪)": unit_display,
        "交易標的": common_value(txs, "transaction_target") or common_value(txs, "target_category"),
        "實價備註": "；".join(part for part in [common_value(txs, "note"), duplicate_note] if part),
        "主清冊ID": "、".join(str(m.get("id") or "") for m in reference_masters if m.get("id")),
        "實價ID": tx_ids,
        "實價唯一鍵": tx_keys,
        "電傳來源": "有" if any(master.get("source_file") for master in reference_masters) else "",
        DECISION_KEY_HEADER: row_decision_key,
        "_batch_land_numbers": batch_land_numbers,
        "_land_count": land_count,
        "_trade_dt": sample_tx.get("_trade_dt") or date.min,
    })
    return rows


def representative_reason(master: dict) -> str:
    if master.get("reg_seq"):
        return "人工作業頁代表顯示：取持分坪數最大者；無持分坪數時取持分比例最大者；同持分時取較小登記次序避免任意挑到較新但未售次序"
    return "人工作業頁代表顯示：取持分坪數最大者；本列缺登記次序時，實際調閱階段另依同地號最新登記次序只抓一人"


def transcript_source_label(row: dict) -> str:
    source_file = str(row.get("source_file") or "").strip()
    query_time = str(row.get("transcript_query_time") or "").strip()
    warrant_no = str(row.get("warrant_no") or "").strip()
    sys_source = str(row.get("sys_source") or "").strip()
    if source_file:
        bits = ["已解析電傳"]
        if query_time:
            bits.append(f"查詢時間:{query_time}")
        if warrant_no:
            bits.append(f"權狀:{warrant_no}")
        bits.append(f"來源:{source_file}")
        return "｜".join(bits)
    if query_time or warrant_no:
        bits = ["有電傳欄位但缺來源檔"]
        if query_time:
            bits.append(f"查詢時間:{query_time}")
        if warrant_no:
            bits.append(f"權狀:{warrant_no}")
        return "｜".join(bits)
    if sys_source == "電傳":
        return "標示為電傳來源，但缺 source_file；需補證據鏈"
    return "未連到已解析電傳；可能是人工輸入/舊清冊，需人工判斷是否已調最新謄本"


def ambiguous_common_share(masters: list[dict], representative: dict) -> bool:
    rep_area = numeric_value(representative.get("actual_owned_area"))
    rep_ratio = share_ratio(representative)
    tied = [
        row for row in masters
        if abs(numeric_value(row.get("actual_owned_area")) - rep_area) < 0.0001
        and abs(share_ratio(row) - rep_ratio) < 0.0000001
    ]
    if len(tied) <= 1:
        return False
    return any("公同共有" in str(row.get("note") or row.get("ownership_range") or "") for row in tied)


def visible_owner_value(master: dict, ambiguous: bool, key: str) -> str:
    if not ambiguous:
        if key == "id_full":
            return full_owner_id(master)
        if key == "compare_phone":
            return compare_phone(master)
        return str(master.get(key) or "")
    values = {
        "reg_seq": "多持分待判斷",
        "owner_name": "多持分待判斷",
        "id_full": "",
        "address": "",
        "phone": "",
        "compare_phone": "",
        "note": "公同共有/多持分，實價無法由地號直接判定售出登記次序",
    }
    return values.get(key, "")


def compare_phone(row: dict) -> str:
    values = []
    seen = set()
    for key in ["enriched_mobile", "enriched_landline", "enriched_phone", "enriched_company_phone", "display_phone"]:
        value = str(row.get(key) or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        values.append(value)
    return "、".join(values)


def full_owner_id(row: dict) -> str:
    value = str(row.get("display_owner_id_full") or "").strip().upper()
    return value if FULL_ROC_ID_RE.match(value) else ""


@dataclass
class LoadStats:
    active_rows: int = 0
    transaction_rows: int = 0
    invalid_trade_date: int = 0
    future_trade_date: int = 0
    before_from_date: int = 0


def load_city_alias() -> dict[str, str]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as lm_con:
        master_cities = {
            str(r[0])
            for r in lm_con.execute(
                "SELECT DISTINCT city FROM land_master_active WHERE city IS NOT NULL"
            )
        }
    with sqlite3.connect(f"file:{PRICE_DB}?mode=ro", uri=True) as rp_con:
        realprice_cities = {
            str(r[0])
            for r in rp_con.execute(
                "SELECT DISTINCT city FROM land_transactions WHERE city IS NOT NULL"
            )
        }
    return build_city_alias(master_cities, realprice_cities)


def build_district_city_lookup() -> dict[str, str]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        rows = con.execute("""
            SELECT district, city, COUNT(*) AS c
            FROM land_master_active
            WHERE TRIM(COALESCE(district, '')) <> ''
              AND TRIM(COALESCE(city, '')) <> ''
            GROUP BY district, city
            ORDER BY district, c DESC
        """).fetchall()
    lookup: dict[str, str] = {}
    for district, city, _ in rows:
        district_norm = norm_text(district)
        city_norm = norm_text(city)
        if district_norm and city_norm and district_norm not in lookup:
            lookup[district_norm] = city_norm
    return lookup


def norm_city(raw: object, alias: dict[str, str]) -> str:
    s = str(raw or "").strip()
    return alias.get(s, s)


def master_key(row: dict, city_alias: dict[str, str], district_city_lookup: dict[str, str] | None = None) -> tuple[str, str, str, str]:
    section = row.get("normalized_section") or row.get("section_raw")
    land_no = row.get("normalized_land_no") or row.get("land_no_raw")
    district = norm_text(row.get("district"))
    city = norm_city(row.get("city"), city_alias)
    if not city and district_city_lookup:
        city = district_city_lookup.get(district, "")
    return (
        city,
        district,
        cadastral_section_with_sub(section, row.get("sub_section")),
        norm_land_no(land_no),
    )


def transaction_key(row: dict, city_alias: dict[str, str]) -> tuple[str, str, str, str]:
    return (
        norm_city(row.get("city"), city_alias),
        norm_text(row.get("district")),
        norm_section(row.get("section_name")),
        norm_land_no(row.get("land_number")),
    )


def detail_land_no_display(raw: object) -> str:
    normalized = norm_land_no(raw)
    if not normalized:
        return str(raw or "").strip()
    main, sub = normalized.split("-", 1)
    return main if sub == "0000" else f"{main}-{int(sub)}"


def sqm_to_ping(raw: object) -> float | None:
    value = numeric_value(raw)
    if value <= 0:
        return None
    return value / 3.305785


def transaction_land_count(txs: list[dict]) -> int:
    counts = [numeric_value(tx.get("detail_land_count")) for tx in txs if tx.get("detail_land_count") not in (None, "")]
    return int(max(counts)) if counts else len(txs)


def transaction_batch_land_numbers(txs: list[dict]) -> str:
    values: list[str] = []
    seen: set[str] = set()
    for tx in txs:
        raw = str(tx.get("batch_land_numbers") or "").strip()
        parts = raw.split("、") if raw else [tx.get("land_number")]
        for part in parts:
            value = detail_land_no_display(part)
            if not value or value in seen:
                continue
            seen.add(value)
            values.append(value)
    return "、".join(values)


def transaction_group_signature(txs: list[dict]) -> tuple[str, str, str, str, str, str]:
    return (
        norm_text(common_value(txs, "transaction_target") or common_value(txs, "target_category")),
        norm_text(common_value(txs, "note")),
        norm_text(transaction_batch_land_numbers(txs)),
        str(transaction_land_count(txs) or ""),
        f"{sum_number(txs, 'area_ping') or 0:.6f}",
        f"{sum_number(txs, 'total_price_wan') or 0:.6f}",
    )


def duplicate_official_signal_note(txs: list[dict]) -> str:
    dates = sorted(
        {str(tx.get("trade_date") or "").strip() for tx in txs if str(tx.get("trade_date") or "").strip()},
        reverse=True,
    )
    ids = [str(tx.get("id") or "").strip() for tx in txs if str(tx.get("id") or "").strip()]
    transfer_nos = sorted({
        str(tx.get("transfer_no") or "").strip()
        for tx in txs
        if str(tx.get("transfer_no") or "").strip()
    })
    if len(dates) <= 1 and len(ids) <= 1:
        return ""
    transfer_part = f"同移轉編號 {','.join(transfer_nos)}，" if len(transfer_nos) == 1 else ""
    return (
        f"官方疑似同案多筆實價訊號：{transfer_part}"
        f"日期 {','.join(dates)}；實價ID {'、'.join(ids)}。"
        "人工工作簿合併為同一判斷訊號，SQL 原始資料保留。"
    )


def load_master(city_alias: dict[str, str]) -> tuple[list[dict], dict[tuple[str, str, str, str], list[dict]]]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        enriched_exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='view' AND name='land_master_enriched_active'"
        ).fetchone()
        if enriched_exists:
            sql = """
            SELECT id, city, district, normalized_section, section_raw,
                   sub_section, normalized_land_no, land_no_raw,
                   location_tag,
                   owner_name, address, phone, note, reg_seq,
                   reg_date, reg_reason, share_numer, share_denom,
                   actual_owned_area, total_area_ping, ownership_range,
                   is_sold, event_key,
                   source_file, transcript_query_time, warrant_no, sys_source,
                   display_owner_id_full, display_phone,
                   enriched_phone, enriched_mobile, enriched_landline, enriched_company_phone
            FROM land_master_enriched_active
            """
        else:
            sql = """
            SELECT id, city, district, normalized_section, section_raw,
                   sub_section, normalized_land_no, land_no_raw,
                   location_tag,
                   owner_name, address, phone, note, reg_seq,
                   reg_date, reg_reason, share_numer, share_denom,
                   actual_owned_area, total_area_ping, ownership_range,
                   is_sold, event_key,
                   source_file, transcript_query_time, warrant_no, sys_source,
                   owner_id_full AS display_owner_id_full,
                   phone AS display_phone,
                   NULL AS enriched_phone,
                   NULL AS enriched_mobile,
                   NULL AS enriched_landline,
                   NULL AS enriched_company_phone
            FROM land_master_active
            """
        rows = [dict(r) for r in con.execute(sql)]

    idx: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        key = master_key(row, city_alias)
        if all(key):
            idx[key].append(row)
    return rows, idx


def load_parsed_transcript_index(city_alias: dict[str, str]) -> dict[tuple[str, str, str, str], list[dict]]:
    """All parsed transcript-backed rows, including historical/non-active rows."""
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("""
            SELECT id, city, district, normalized_section, section_raw,
                   sub_section, normalized_land_no, land_no_raw,
                   owner_name, reg_seq, reg_date, reg_reason,
                   source_file, transcript_query_time, warrant_no
            FROM land_master
            WHERE source_file IS NOT NULL
              AND TRIM(source_file) <> ''
        """)]
    idx: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        key = master_key(row, city_alias)
        if all(key):
            idx[key].append(row)
    return idx


def load_transactions(
    city_alias: dict[str, str],
    from_date: date | None,
    through_date: date,
) -> tuple[list[dict], LoadStats]:
    stats = LoadStats()
    with sqlite3.connect(f"file:{PRICE_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        main_rows = [dict(r) for r in con.execute("""
            SELECT id, city, district, section_name, land_number,
                   trade_date, area_sqm, area_ping, total_price_wan, unit_price_per_sqm,
                   unit_price_per_ping_wan,
                   transaction_target, target_category, note, unique_key, record_id,
                   json_extract(raw_json, '$.移轉編號') AS transfer_no,
                   NULL AS detail_id,
                   NULL AS detail_area_sqm,
                   NULL AS detail_transfer_status,
                   'main' AS match_source,
                   1 AS detail_land_count,
                   land_number AS batch_land_numbers
            FROM land_transactions
            WHERE section_name IS NOT NULL
              AND TRIM(section_name) != ''
              AND land_number IS NOT NULL
              AND TRIM(land_number) != ''
            ORDER BY trade_date DESC
        """)]
        detail_rows = [dict(r) for r in con.execute("""
            WITH detail_summary AS (
                SELECT record_id,
                       COUNT(*) AS detail_land_count,
                       GROUP_CONCAT(land_number, '、') AS batch_land_numbers
                FROM land_details
                WHERE TRIM(COALESCE(land_number, '')) <> ''
                GROUP BY record_id
            )
            SELECT t.id, t.city, t.district,
                   COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name) AS section_name,
                   d.land_number AS land_number,
                   t.trade_date,
                   COALESCE(d.area_sqm, t.area_sqm) AS area_sqm,
                   COALESCE(d.area_sqm / 3.305785, t.area_ping) AS area_ping,
                   t.total_price_wan, t.unit_price_per_sqm, t.unit_price_per_ping_wan,
                   t.transaction_target, t.target_category, t.note, t.unique_key, t.record_id,
                   json_extract(t.raw_json, '$.移轉編號') AS transfer_no,
                   d.id AS detail_id,
                   d.area_sqm AS detail_area_sqm,
                   d.transfer_status AS detail_transfer_status,
                   'detail' AS match_source,
                   ds.detail_land_count,
                   ds.batch_land_numbers
            FROM land_transactions t
            JOIN land_details d
              ON d.record_id = t.record_id
            LEFT JOIN detail_summary ds
              ON ds.record_id = d.record_id
            WHERE COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name) IS NOT NULL
              AND TRIM(COALESCE(NULLIF(TRIM(d.location_raw), ''), t.section_name)) != ''
              AND d.land_number IS NOT NULL
              AND TRIM(d.land_number) != ''
            ORDER BY t.trade_date DESC
        """)]

    detail_record_ids = {
        str(row.get("record_id") or "").strip()
        for row in detail_rows
        if str(row.get("record_id") or "").strip()
    }
    raw_rows = [
        row for row in main_rows
        if str(row.get("record_id") or "").strip() not in detail_record_ids
    ] + detail_rows

    rows = []
    for row in raw_rows:
        trade_dt = parse_to_date(row.get("trade_date"))
        if not trade_dt:
            stats.invalid_trade_date += 1
            continue
        if trade_dt > through_date:
            stats.future_trade_date += 1
            continue
        if from_date and trade_dt < from_date:
            stats.before_from_date += 1
            continue
        key = transaction_key(row, city_alias)
        if not all(key):
            continue
        row["_key"] = key
        row["_trade_dt"] = trade_dt
        rows.append(row)

    stats.transaction_rows = len(rows)
    return rows, stats


def load_official_ui_rank_rows() -> list[dict]:
    with sqlite3.connect(f"file:{PRICE_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        exists = con.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='official_realprice_ui_district_ranks'
        """).fetchone()
        if not exists:
            return []
        period_row = con.execute("""
            SELECT MAX(disclosure_period)
            FROM official_realprice_ui_district_ranks
            WHERE query_scope='main_force_district_top20'
        """).fetchone()
        latest_period = period_row[0] if period_row else None
        if not latest_period:
            return []
        rows = [dict(r) for r in con.execute("""
            SELECT disclosure_period, rank_no,
                   city, district, section_name, land_number, location_raw,
                   trade_date, total_price_wan, unit_price_per_ping_wan, area_ping,
                   transaction_target, note
            FROM official_realprice_ui_district_ranks
            WHERE query_scope='main_force_district_top20'
              AND disclosure_period=?
            ORDER BY disclosure_period DESC, city, district, rank_no
        """, (latest_period,))]
    out = []
    for row in rows:
        out.append({
            "電傳決策": PENDING_DECISION,
            "人工備註": "",
            "官方揭露期別": row.get("disclosure_period") or "",
            "行政區排行": row.get("rank_no") or "",
            "縣市": row.get("city") or "",
            "地區": row.get("district") or "",
            "地段": row.get("section_name") or "",
            "地號": row.get("land_number") or "",
            "實價成交日期": roc_date(row.get("trade_date")),
            "實價總價(萬)": fmt_number(row.get("total_price_wan")),
            "實價單價(萬/坪)": fmt_number(row.get("unit_price_per_ping_wan"), 2),
            "實價移轉坪數": fmt_area(row.get("area_ping")),
            "交易標的": row.get("transaction_target") or "",
            "地段位置或門牌": row.get("location_raw") or "",
            "實價備註": row.get("note") or "",
        })
    return out


def reflected_by_parsed_transcript(transcripts: list[dict], trade_dt: date) -> tuple[bool, str]:
    for row in transcripts:
        reg_dt = parse_to_date(row.get("reg_date"))
        if not reg_dt:
            continue
        delta = (reg_dt - trade_dt).days
        if delta >= 0:
            return True, (
                f"已解析電傳 {row.get('source_file') or ''}："
                f"{row.get('owner_name') or ''} 登記次序 {row.get('reg_seq') or ''} "
                f"{row.get('reg_reason') or ''} {roc_date(row.get('reg_date'))} "
                f"已是實價 {trade_dt.isoformat()} 之後資料，差 {delta} 天"
            )
    return False, ""


def reflected_by_same_seq_transcript(
    representative: dict,
    transcripts: list[dict],
    trade_dt: date,
) -> tuple[bool, str]:
    """Treat a parsed transcript containing the representative reg_seq as checked.

    For multi-share lots, 老蕭 often already requested a transcript to inspect a
    representative registration sequence. If that parsed transcript contains the
    same representative sequence, do not ask for another paid transcript only
    because the ownership reg_date is older than the realprice trade date.
    """
    rep_seq = reg_seq_number(representative)
    if not rep_seq:
        return False, ""
    best: tuple[date, dict] | None = None
    for row in transcripts:
        if reg_seq_number(row) != rep_seq:
            continue
        query_dt = parse_to_date(row.get("transcript_query_time"))
        candidate = (query_dt or date.min, row)
        if best is None or candidate[0] > best[0]:
            best = candidate
    if not best:
        return False, ""
    query_dt, row = best
    if query_dt == date.min or query_dt < trade_dt:
        return False, ""
    query_text = query_dt.isoformat() if query_dt != date.min else str(row.get("transcript_query_time") or "")
    return True, (
        f"代表登記次序 {representative.get('reg_seq') or ''} 已在解析電傳內命中："
        f"{row.get('source_file') or ''}"
        + (f"，查詢日 {query_text}" if query_text else "")
        + f"；以登記次序判定該代表人已完成電傳檢查，不以實價/登記日期差距判斷持分人"
    )


def parsed_transcript_summary(transcripts: list[dict]) -> str:
    if not transcripts:
        return "未連到已解析電傳；可能是人工輸入/舊清冊，需人工判斷是否已調最新謄本"
    latest = sorted(
        transcripts,
        key=lambda row: (
            parse_to_date(row.get("transcript_query_time")) or date.min,
            parse_to_date(row.get("reg_date")) or date.min,
            str(row.get("source_file") or ""),
        ),
        reverse=True,
    )[0]
    files = len({str(row.get("source_file") or "").strip() for row in transcripts if row.get("source_file")})
    return (
        f"同地號已解析電傳 {files} 份｜最新來源:{latest.get('source_file') or ''}"
        + (f"｜查詢時間:{latest.get('transcript_query_time')}" if latest.get("transcript_query_time") else "")
        + (f"｜最新登記:{roc_date(latest.get('reg_date'))}" if latest.get("reg_date") else "")
    )


def transcript_evidence_status(transcripts: list[dict], representative: dict) -> str:
    if not transcripts:
        return "無解析電傳來源"
    rep_seq = reg_seq_number(representative)
    if rep_seq and any(reg_seq_number(row) == rep_seq for row in transcripts):
        return "代表登記次序已在解析電傳命中"
    return "同地號有解析電傳，未證明本次實價/代表次序"


def not_sold_rows(rows: list[dict]) -> list[dict]:
    return [row for row in rows if int(row.get("is_sold") or 0) != 1]


def latest_sale_registration_after_trade(
    masters: list[dict],
    trade_dt: date,
) -> tuple[dict | None, int | None, date | None]:
    candidates: list[tuple[date, int, dict]] = []
    for row in not_sold_rows(masters):
        reason = str(row.get("reg_reason") or "").strip()
        if reason != "買賣":
            continue
        reg_dt = parse_to_date(row.get("reg_date"))
        if not reg_dt or reg_dt < trade_dt:
            continue
        candidates.append((reg_dt, reg_seq_number(row) or -1, row))
    if not candidates:
        return None, None, None
    reg_dt, seq, row = sorted(candidates, key=lambda item: (item[0], item[1]), reverse=True)[0]
    return row, (seq if seq >= 0 else None), reg_dt


def sql_latest_sale_reflection_reason(
    masters: list[dict],
    trade_dt: date,
) -> tuple[bool, str]:
    row, seq, reg_dt = latest_sale_registration_after_trade(masters, trade_dt)
    if not row or not reg_dt:
        return False, ""
    owner = str(row.get("owner_name") or "").strip()
    seq_label = row.get("reg_seq") or seq or ""
    return True, (
        f"主清冊 SQL 已有同地號買賣登記"
        + (f"次序 {seq_label} " if seq_label else "")
        + "且可對應本次實價，判定已是最新資料"
        + (f"：{owner}" if owner else "")
        + f" {roc_date(reg_dt)}"
        + ("（無解析電傳來源，依 SQL 最新買賣資料排除）" if not row.get("source_file") else "")
    )


def latest_registration_row(rows: list[dict]) -> tuple[int, dict] | None:
    seq_rows = [(reg_seq_number(row), row) for row in rows if reg_seq_number(row)]
    if not seq_rows:
        return None
    return sorted(
        seq_rows,
        key=lambda item: (
            parse_to_date(item[1].get("reg_date")) or date.min,
            item[0],
            int(item[1].get("id") or 0),
        ),
        reverse=True,
    )[0]


def reflected_by_active_latest_registration(
    masters: list[dict],
    transcripts: list[dict],
    trade_dt: date,
) -> tuple[bool, str]:
    current_rows = not_sold_rows(masters)
    active_seq_rows = [(reg_seq_number(row), row) for row in current_rows if reg_seq_number(row)]
    transcript_seq_values = [reg_seq_number(row) for row in transcripts if reg_seq_number(row)]
    if active_seq_rows and transcript_seq_values:
        active_latest = latest_registration_row(current_rows)
        if not active_latest:
            return False, ""
        active_seq, active_row = active_latest
        transcript_max_seq = max(transcript_seq_values)
        if active_seq > transcript_max_seq:
            owner = str(active_row.get("owner_name") or "").strip()
            reason = str(active_row.get("reg_reason") or "").strip()
            return True, (
                f"主清冊最新登記次序 {active_row.get('reg_seq') or active_seq} "
                f"高於已解析電傳最高次序 {transcript_max_seq}，判定已有人工/外部更新資料"
                + (f"：{owner}" if owner else "")
                + (f" {reason}" if reason else "")
                + (f" {roc_date(active_row.get('reg_date'))}" if active_row.get("reg_date") else "")
            )
        reflected, reason = sql_latest_sale_reflection_reason(current_rows, trade_dt)
        if reflected:
            return reflected, reason
        return False, ""

    if active_seq_rows:
        reflected, reason = sql_latest_sale_reflection_reason(current_rows, trade_dt)
        if reflected:
            return reflected, reason
        return False, ""

    for row in current_rows:
        reg_dt = parse_to_date(row.get("reg_date"))
        if not reg_dt:
            continue
        delta = (reg_dt - trade_dt).days
        if delta >= 0:
            owner = str(row.get("owner_name") or "").strip()
            reason = str(row.get("reg_reason") or "").strip()
            return True, (
                "同地號無可用登記次序，退回用登記日期判斷："
                + (f"{owner} " if owner else "")
                + (f"{reason} " if reason else "")
                + f"{roc_date(row.get('reg_date'))} 已晚於/等於實價 {trade_dt.isoformat()}"
            )
    return False, ""


def active_sale_registration_note(masters: list[dict], transcripts: list[dict], trade_dt: date) -> str:
    reflected, reason = reflected_by_active_latest_registration(masters, transcripts, trade_dt)
    if reflected:
        return reason
    row, _seq, reg_dt = latest_sale_registration_after_trade(masters, trade_dt)
    if not row or not reg_dt:
        return "主清冊未見同地號買賣登記已反映此實價"
    owner = str(row.get("owner_name") or "").strip()
    reg_seq = str(row.get("reg_seq") or "").strip()
    source_file = str(row.get("source_file") or "").strip()
    if source_file:
        return "主清冊有買賣登記且有電傳來源；仍以已解析電傳證據欄位判定"
    return (
        "主清冊有較新買賣 owner"
        + (f"（{owner}" if owner else "（")
        + (f" 登記次序 {reg_seq}" if reg_seq else "")
        + f" {roc_date(reg_dt)}）"
        + "，但該列無已解析電傳來源；以實際電傳為主，仍列入調閱確認"
    )


def load_address_followup_rows() -> list[dict]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='land_master_address_followups'"
        ).fetchone()
        if not exists:
            return []
        return [dict(r) for r in con.execute("""
            SELECT source_sheet, source_row, mail_status, do_not_mail,
                   realprice_tracking_status, realprice_match_count,
                   id, transcript_match_status, transcript_match_count,
                   location_tag, city, district, section_raw, normalized_section,
                   sub_section, land_no_raw, normalized_land_no,
                   reg_seq, reg_date, reg_reason,
                   owner_name, owner_id_masked, owner_id_full, address, phone,
                   share_numer, share_denom, total_area_ping, ownership_range,
                   address_source_type, transcript_owner_name, transcript_address,
                   transcript_reg_date, note, sys_status, sys_judgment,
                   transcript_source_file
            FROM land_master_address_followups
            ORDER BY
              CASE source_sheet WHEN '隱匿地址' THEN 0 WHEN '退件區' THEN 1 ELSE 2 END,
              source_row
        """)]


def build_address_followup_realprice_work_pairs(
    address_followup_rows: list[dict],
    transactions: list[dict],
    city_alias: dict[str, str],
    district_city_lookup: dict[str, str],
    master_idx: dict[tuple[str, str, str, str], list[dict]],
    transcript_idx: dict[tuple[str, str, str, str], list[dict]],
    foundi_estimate_notes: dict[tuple[str, str, str, str, str], str] | None = None,
) -> tuple[list[tuple[dict, dict]], set[int], dict[int, dict]]:
    tx_by_key_date: dict[tuple[tuple[str, str, str, str], date], list[dict]] = defaultdict(list)
    for tx in transactions:
        tx_by_key_date[(tx["_key"], tx["_trade_dt"])].append(tx)

    pairs: list[tuple[dict, dict]] = []
    promoted_ids: set[int] = set()
    realprice_display_by_id: dict[int, dict] = {}
    seen: set[tuple[int, tuple[str, str, str, str], date]] = set()
    promoted_by_land: dict[tuple[str, str, str, str], int] = defaultdict(int)
    for followup in address_followup_rows:
        if str(followup.get("realprice_tracking_status") or "") != "matched":
            continue
        key = master_key(followup, city_alias, district_city_lookup)
        if not all(key):
            continue
        tx_groups = [
            (trade_dt, txs)
            for (tx_key, trade_dt), txs in tx_by_key_date.items()
            if tx_key == key
        ]
        if not tx_groups:
            continue
        source_label = "隱匿地址" if followup.get("source_sheet") == "隱匿地址" else "信件退回"
        estimate_note = foundi_estimate_note_for(followup, foundi_estimate_notes or {})
        latest_groups = sorted(tx_groups, key=lambda item: item[0], reverse=True)[:1]
        for trade_dt, txs in latest_groups:
            followup_id = int(followup.get("id") or 0)
            sample_tx = txs[0]
            total_price = sum_number(txs, "total_price_wan")
            total_area_ping = sum_number(txs, "area_ping")
            batch_land_numbers = transaction_batch_land_numbers(txs)
            land_count = transaction_land_count(txs)
            unit_per_ping = (total_price / total_area_ping) if total_price and total_area_ping else None
            masters = master_idx.get(key, [])
            realprice_display_by_id[followup_id] = {
                "實價成交日期": roc_date(sample_tx.get("trade_date")),
                "實價移轉坪數": fmt_area(total_area_ping),
                "實價總價(萬)": fmt_number(total_price),
                "實價單價(萬/坪)": fmt_number(unit_per_ping, 2) if unit_per_ping else fmt_number(sample_tx.get("unit_price_per_ping_wan"), 2),
                "縣市": key[0] or sample_tx.get("city") or "",
                "分類": next((str(m.get("location_tag") or "").strip() for m in masters if str(m.get("location_tag") or "").strip()), ""),
                "_trade_dt": trade_dt,
            }
            parsed_transcripts = transcript_idx.get(key, [])
            transcript_reflected, _ = reflected_by_parsed_transcript(parsed_transcripts, trade_dt)
            active_latest_reflected, _ = reflected_by_active_latest_registration(masters, parsed_transcripts, trade_dt)
            if transcript_reflected or active_latest_reflected:
                promoted_ids.add(followup_id)
                continue
            if promoted_by_land[key] >= MAX_REQUEST_REPRESENTATIVES_PER_LAND:
                continue
            dedupe_key = (followup_id, key, trade_dt)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            promoted_by_land[key] += 1
            front = {
                "電傳決策": PENDING_DECISION,
                "人工備註": "",
                "主力大類": main_header_category(followup.get("location_tag") or ""),
                "細分類": followup.get("location_tag") or "",
                "縣市": followup.get("city") or key[0] or sample_tx.get("city") or "",
                "地區": followup.get("district") or sample_tx.get("district") or "",
                "地段": followup.get("section_raw") or sample_tx.get("section_name") or "",
                "小段": followup.get("sub_section") or "",
                "地號": followup.get("land_no_raw") or sample_tx.get("land_number") or "",
                "登記次序": followup.get("reg_seq") or "",
                "登記日期": roc_date(followup.get("reg_date")),
                "持分": fmt_share(followup),
                "持分坪數": "",
                "土地總坪數": fmt_area(followup.get("total_area_ping")),
                "實價移轉坪數": fmt_area(total_area_ping),
                "實價成交日期": roc_date(sample_tx.get("trade_date")),
                "實價總價(萬)": fmt_number(total_price),
                "實價單價(萬/坪)": fmt_number(unit_per_ping, 2) if unit_per_ping else fmt_number(sample_tx.get("unit_price_per_ping_wan"), 2),
                "所有權人": followup.get("owner_name") or "",
                "身分證字號": followup.get("owner_id_full") or followup.get("owner_id_masked") or "",
                "地主地址": followup.get("address") or "",
                "電話": followup.get("phone") or "",
                "比對電話": "",
                "主清冊備註": followup.get("note") or "",
                "登記原因": followup.get("reg_reason") or "",
                "交易標的": common_value(txs, "transaction_target") or common_value(txs, "target_category"),
                "實價備註": common_value(txs, "note"),
                "同批命中地號": batch_land_numbers or followup.get("land_no_raw") or sample_tx.get("land_number") or "",
                "電傳證據狀態": f"{source_label}｜{estimate_note or display_transcript_match_status(followup.get('transcript_match_status')) or '未對到原始電傳'}",
                "主清冊電傳來源": followup.get("transcript_source_file") or "",
                "日期判斷": "隱匿/退件地址命中實價；調閱新電傳確認是否已換所有權人與新地址",
                "最後比對日": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
            tech = {
                "人工作業列號": "",
                "主清冊ID": f"ADDRFOLLOW#{followup.get('id')}",
                "實價ID": "、".join(str(tx.get("id") or "") for tx in txs if tx.get("id")),
                "實價唯一鍵": "、".join(str(tx.get("unique_key") or "") for tx in txs if tx.get("unique_key")),
                "比對鍵": "|".join(key),
                "主力大類": front["主力大類"],
                "細分類": front["細分類"],
                "縣市": front["縣市"],
                "地區": front["地區"],
                "地段": front["地段"],
                "小段": front["小段"],
                "地號": front["地號"],
                "代表登記次序": front["登記次序"],
                "同地號命中登記次序": front["登記次序"],
                "實價移轉坪數": front["實價移轉坪數"],
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": followup.get("reg_date") or "",
                "交易土地筆數": land_count,
                "同地號命中地主數": 1,
                "同地號命中主清冊ID": f"ADDRFOLLOW#{followup.get('id')}",
                "代表人判斷": estimate_note or f"{source_label}命中實價，調閱新電傳確認最新地址/所有權人",
                "調閱代表人數": 1,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "地址追蹤來源，不代表主清冊 active；回寫正式地址前需人工確認電傳",
                "主清冊電傳來源": followup.get("transcript_source_file") or "",
                "已排除原因": "",
            }
            pairs.append((front, tech))
    return pairs, promoted_ids, realprice_display_by_id


def address_followup_matched_keys(
    address_followup_rows: list[dict],
    city_alias: dict[str, str],
    district_city_lookup: dict[str, str],
) -> set[tuple[str, str, str, str]]:
    keys: set[tuple[str, str, str, str]] = set()
    for followup in address_followup_rows:
        if str(followup.get("realprice_tracking_status") or "") != "matched":
            continue
        key = master_key(followup, city_alias, district_city_lookup)
        if all(key):
            keys.add(key)
    return keys


GOVERNMENT_OWNER_RE = re.compile(
    r"(中華民國|國有財產|財政部|交通部|內政部|農業部|水利署|公路局|鐵道局|"
    r"[^\s]{2,4}[縣市]政府|[^\s]{2,4}[縣市]$|[^\s]{1,6}[鄉鎮市區]公所)"
)


def government_acquisition_reason(masters: list[dict], txs: list[dict]) -> str:
    owner_hit = next(
        (
            str(row.get("owner_name") or "").strip()
            for row in masters
            if GOVERNMENT_OWNER_RE.search(str(row.get("owner_name") or "").strip())
        ),
        "",
    )
    if owner_hit:
        return f"主清冊現有政府機關/公法人所有權人「{owner_hit}」，不列入電傳調閱"
    return ""


def build_rows(
    master_idx: dict[tuple[str, str, str, str], list[dict]],
    transactions: list[dict],
    window_days: int,
    transcript_idx: dict[tuple[str, str, str, str], list[dict]] | None = None,
    excluded_reference_tags: set[str] | None = None,
    address_followup_keys: set[tuple[str, str, str, str]] | None = None,
) -> tuple[list[dict], list[dict], list[dict], dict[str, int]]:
    out_rows: list[dict] = []
    tech_rows: list[dict] = []
    reference_rows: list[dict] = []
    stats = {
        "matched_transactions": 0,
        "matched_master_rows": 0,
        "reflected_transactions": 0,
        "reference_tag_excluded": 0,
        "address_followup_excluded": 0,
        "request_limit_excluded": 0,
        "output_rows": 0,
    }
    excluded_reference_tags = excluded_reference_tags or set()
    address_followup_keys = address_followup_keys or set()

    tx_by_key_date: dict[tuple[tuple[str, str, str, str], date], list[dict]] = defaultdict(list)
    for tx in transactions:
        tx_by_key_date[(tx["_key"], tx["_trade_dt"])].append(tx)
    tx_by_group: dict[tuple[tuple[str, str, str, str], tuple[str, str, str, str, str, str]], list[dict]] = defaultdict(list)
    for (key, _trade_dt), group_txs in tx_by_key_date.items():
        tx_by_group[(key, transaction_group_signature(group_txs))].extend(group_txs)

    request_rows_by_land: dict[tuple[str, str, str, str], int] = defaultdict(int)
    for (key, _group_signature), txs in tx_by_group.items():
        txs = sorted(txs, key=lambda tx: tx.get("_trade_dt") or date.min, reverse=True)
        trade_dt = txs[0]["_trade_dt"]
        masters = master_idx.get(key, [])
        parsed_transcripts = (transcript_idx or {}).get(key, [])
        if not masters:
            continue

        sample_tx = txs[0]
        stats["matched_transactions"] += len(txs)
        reference_rows.extend(reference_hit_rows(masters, txs))
        reference_reason = reference_only_reason(masters, excluded_reference_tags)
        if reference_reason:
            stats["reference_tag_excluded"] += len(txs)
            tx_ids = "、".join(str(tx.get("id") or "") for tx in txs if tx.get("id"))
            tx_keys = "、".join(str(tx.get("unique_key") or "") for tx in txs if tx.get("unique_key"))
            owner_ids = "、".join(str(m.get("id") or "") for m in masters if m.get("id"))
            owner_reg_seqs = "、".join(str(m.get("reg_seq") or "") for m in masters if m.get("reg_seq"))
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": key[0],
                "地區": key[1],
                "地段": key[2],
                "小段": "",
                "地號": key[3],
                "代表登記次序": "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": "",
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": "",
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "已徵收/後台庫存分類有實價命中時移至實價備查命中，不進第一頁電傳工作單",
                "主清冊電傳來源": "",
                "已排除原因": reference_reason,
            })
            continue
        government_reason = government_acquisition_reason(masters, txs)
        if government_reason:
            stats["reflected_transactions"] += len(txs)
            tx_ids = "、".join(str(tx.get("id") or "") for tx in txs if tx.get("id"))
            tx_keys = "、".join(str(tx.get("unique_key") or "") for tx in txs if tx.get("unique_key"))
            owner_ids = "、".join(str(m.get("id") or "") for m in masters if m.get("id"))
            owner_reg_seqs = "、".join(str(m.get("reg_seq") or "") for m in masters if m.get("reg_seq"))
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": key[0],
                "地區": key[1],
                "地段": key[2],
                "小段": "",
                "地號": key[3],
                "代表登記次序": "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": "",
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": "",
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "主清冊已是政府機關/公法人所有權人，不進電傳調閱清單",
                "主清冊電傳來源": "",
                "已排除原因": government_reason,
            })
            continue
        tx_ids = "、".join(str(tx.get("id") or "") for tx in txs if tx.get("id"))
        tx_keys = "、".join(str(tx.get("unique_key") or "") for tx in txs if tx.get("unique_key"))
        owner_ids = "、".join(str(m.get("id") or "") for m in masters if m.get("id"))
        owner_reg_seqs = "、".join(str(m.get("reg_seq") or "") for m in masters if m.get("reg_seq"))
        if key in address_followup_keys:
            stats["address_followup_excluded"] += len(txs)
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": key[0],
                "地區": key[1],
                "地段": key[2],
                "小段": "",
                "地號": key[3],
                "代表登記次序": "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": "",
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": "",
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "同地籍已列入隱匿地址/信件退回分頁，避免第一頁重複判斷",
                "主清冊電傳來源": parsed_transcript_summary(parsed_transcripts),
                "已排除原因": "同地籍已有地址追蹤來源命中實價，改由隱匿地址/信件退回分頁處理",
            })
            continue
        transcript_reflected, transcript_reason = reflected_by_parsed_transcript(parsed_transcripts, trade_dt)
        if transcript_reflected:
            stats["reflected_transactions"] += len(txs)
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": key[0],
                "地區": key[1],
                "地段": key[2],
                "小段": "",
                "地號": key[3],
                "代表登記次序": "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": "",
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": "",
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "已解析電傳證明同地號已有更新登記，不進電傳調閱清單",
                "主清冊電傳來源": parsed_transcript_summary(parsed_transcripts),
                "已排除原因": transcript_reason,
            })
            continue
        active_latest_reflected, active_latest_reason = reflected_by_active_latest_registration(masters, parsed_transcripts, trade_dt)
        if active_latest_reflected:
            stats["reflected_transactions"] += len(txs)
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": key[0],
                "地區": key[1],
                "地段": key[2],
                "小段": "",
                "地號": key[3],
                "代表登記次序": "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": "",
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": "",
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "主清冊最新登記次序已高於已解析電傳舊次序，視為已有人工/外部更新資料",
                "主清冊電傳來源": parsed_transcript_summary(parsed_transcripts) if parsed_transcripts else "",
                "已排除原因": active_latest_reason,
            })
            continue
        if request_rows_by_land[key] >= MAX_REQUEST_REPRESENTATIVES_PER_LAND:
            stats["request_limit_excluded"] += len(txs)
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": key[0],
                "地區": key[1],
                "地段": key[2],
                "小段": "",
                "地號": key[3],
                "代表登記次序": "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": "",
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": "",
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": f"同地號已達{MAX_REQUEST_REPRESENTATIVES_PER_LAND}筆待調閱上限；舊筆數只留技術備查，不進人工作業頁",
                "主清冊電傳來源": "",
                "已排除原因": f"同地號待調閱列已達{MAX_REQUEST_REPRESENTATIVES_PER_LAND}筆上限，避免一次拉出過多持分/交易代表人",
            })
            continue

        land_nos = sorted({m.get("land_no_raw") or "" for m in masters if m.get("land_no_raw")})
        work_masters = manual_candidate_masters(masters, excluded_reference_tags)
        master = representative_owner(work_masters)
        same_seq_reflected, same_seq_reason = reflected_by_same_seq_transcript(master, parsed_transcripts, trade_dt)
        if same_seq_reflected:
            stats["reflected_transactions"] += len(txs)
            tech_rows.append({
                "人工作業列號": "",
                "主清冊ID": master.get("id") or "",
                "實價ID": tx_ids,
                "實價唯一鍵": tx_keys,
                "比對鍵": "|".join(key),
                "縣市": master.get("city") or sample_tx.get("city") or "",
                "地區": master.get("district") or sample_tx.get("district") or "",
                "地段": master.get("section_raw") or sample_tx.get("section_name") or "",
                "小段": master.get("sub_section") or "",
                "地號": master.get("land_no_raw") or sample_tx.get("land_number") or "",
                "代表登記次序": master.get("reg_seq") or "",
                "同地號命中登記次序": owner_reg_seqs,
                "實價移轉坪數": fmt_area(sum_number(txs, "area_ping")),
                "實價原始日期": sample_tx.get("trade_date"),
                "主清冊登記原始日期": master.get("reg_date"),
                "交易土地筆數": transaction_land_count(txs),
                "同地號命中地主數": len(masters),
                "同地號命中主清冊ID": owner_ids,
                "代表人判斷": representative_reason(master),
                "調閱代表人數": 0,
                "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
                "調閱防呆": "代表登記次序已由解析電傳檢查，不以日期差重複調閱",
                "主清冊電傳來源": parsed_transcript_summary(parsed_transcripts),
                "已排除原因": same_seq_reason,
            })
            continue
        stats["matched_master_rows"] += len(work_masters)
        worksheet_row = len(out_rows) + 2
        ambiguous_rep = ambiguous_common_share(work_masters, master)
        detail_tag = tag_summary(work_masters, master)
        header_category = main_header_category(detail_tag)
        rep_reason = (
            "公同共有/多持分同持分候選，不在可見頁指定單一登記次序或地主；需由電傳/房地畫面確認售出次序"
            if ambiguous_rep else representative_reason(master)
        )
        total_price = sum_number(txs, "total_price_wan")
        total_area_ping = sum_number(txs, "area_ping")
        batch_land_numbers = transaction_batch_land_numbers(txs)
        duplicate_note = duplicate_official_signal_note(txs)
        unit_per_ping = (total_price / total_area_ping) if total_price and total_area_ping else None
        if unit_per_ping is not None:
            unit_display = fmt_number(unit_per_ping, 2)
        else:
            unit_values = {
                str(tx.get("unit_price_per_ping_wan") or "").strip()
                for tx in txs
                if tx.get("unit_price_per_ping_wan") not in (None, "")
            }
            unit_display = fmt_number(next(iter(unit_values)), 2) if len(unit_values) == 1 else (f"多筆{len(unit_values)}種" if unit_values else "")
        row_decision_key = decision_key(
            "MAIN",
            master.get("city") or sample_tx.get("city") or "",
            master.get("district") or sample_tx.get("district") or "",
            master.get("section_raw") or sample_tx.get("section_name") or "",
            master.get("sub_section") or "",
            master.get("land_no_raw") or sample_tx.get("land_number") or "",
            sample_tx.get("trade_date") or "",
            tx_ids,
            master.get("id") or "",
        )
        out_rows.append({
            "電傳決策": PENDING_DECISION,
            "人工備註": "",
            "主力大類": header_category,
            "細分類": detail_tag,
            "縣市": master.get("city") or sample_tx.get("city") or "",
            "地區": master.get("district") or sample_tx.get("district") or "",
            "地段": master.get("section_raw") or sample_tx.get("section_name") or "",
            "小段": master.get("sub_section") or "",
            "地號": master.get("land_no_raw") or sample_tx.get("land_number") or "",
            "登記次序": visible_owner_value(master, ambiguous_rep, "reg_seq"),
            "登記日期": roc_date(master.get("reg_date")),
            "持分": fmt_share(master),
            "持分坪數": fmt_area(master.get("actual_owned_area")),
            "土地總坪數": fmt_area(master.get("total_area_ping")),
            "實價移轉坪數": fmt_area(total_area_ping),
            "實價成交日期": roc_date(sample_tx.get("trade_date")),
            "實價總價(萬)": fmt_number(total_price),
            "實價單價(萬/坪)": unit_display,
            "所有權人": visible_owner_value(master, ambiguous_rep, "owner_name"),
            "身分證字號": visible_owner_value(master, ambiguous_rep, "id_full"),
            "地主地址": visible_owner_value(master, ambiguous_rep, "address"),
            "電話": visible_owner_value(master, ambiguous_rep, "phone"),
            "比對電話": visible_owner_value(master, ambiguous_rep, "compare_phone"),
            "主清冊備註": visible_owner_value(master, ambiguous_rep, "note"),
            "登記原因": master.get("reg_reason") or "",
            "交易標的": common_value(txs, "transaction_target") or common_value(txs, "target_category"),
            "實價備註": common_value(txs, "note"),
            "同批命中地號": batch_land_numbers or "、".join(land_nos),
            "電傳證據狀態": transcript_evidence_status(parsed_transcripts, master),
            "主清冊電傳來源": parsed_transcript_summary(parsed_transcripts) if parsed_transcripts else transcript_source_label(master),
            "日期判斷": "；".join(
                part for part in [
                    active_sale_registration_note(masters, parsed_transcripts, trade_dt),
                    duplicate_note,
                ]
                if part
            ),
            "最後比對日": datetime.now().strftime("%Y-%m-%d %H:%M"),
            DECISION_KEY_HEADER: row_decision_key,
        })
        tech_rows.append({
            "人工作業列號": worksheet_row,
            DECISION_KEY_HEADER: row_decision_key,
            "主清冊ID": master.get("id"),
            "實價ID": tx_ids,
            "實價唯一鍵": tx_keys,
            "比對鍵": "|".join(key),
            "主力大類": header_category,
            "細分類": detail_tag,
            "縣市": master.get("city") or sample_tx.get("city") or "",
            "地區": master.get("district") or sample_tx.get("district") or "",
            "地段": master.get("section_raw") or sample_tx.get("section_name") or "",
            "小段": master.get("sub_section") or "",
            "地號": master.get("land_no_raw") or sample_tx.get("land_number") or "",
            "代表登記次序": master.get("reg_seq") or "",
            "同地號命中登記次序": owner_reg_seqs,
            "實價移轉坪數": fmt_area(total_area_ping),
            "實價原始日期": sample_tx.get("trade_date"),
            "主清冊登記原始日期": master.get("reg_date"),
            "交易土地筆數": transaction_land_count(txs),
            "同地號命中地主數": len(masters),
            "同地號命中主清冊ID": owner_ids,
            "代表人判斷": rep_reason,
            "調閱代表人數": 1,
            "調閱人數上限": MAX_REQUEST_REPRESENTATIVES_PER_LAND,
            "調閱防呆": (
                f"同地號多持分只調閱代表人；禁止展開全部持分人，超過{MAX_REQUEST_REPRESENTATIVES_PER_LAND}人需人工拆案確認"
                + (f"；{duplicate_note}" if duplicate_note else "")
            ),
            "主清冊電傳來源": parsed_transcript_summary(parsed_transcripts) if parsed_transcripts else transcript_source_label(master),
            "已排除原因": "",
        })
        request_rows_by_land[key] += 1

    stats["output_rows"] = len(out_rows)
    reference_rows.sort(key=lambda r: (
        -r.get("_trade_dt", date.min).toordinal(),
        r["備查大類"], r["分類"], r["縣市"], r["地區"], r["地段"], r["地號"]
    ))
    return out_rows, tech_rows, reference_rows, stats


def autosize(ws) -> None:
    for column_cells in ws.columns:
        letter = column_cells[0].column_letter
        max_len = 0
        for cell in column_cells[:2000]:
            value = str(cell.value or "")
            max_len = max(max_len, len(value))
        ws.column_dimensions[letter].width = max(10, min(max_len + 2, 36))


def apply_dynamic_optional_column_visibility(ws, header_name: str) -> None:
    headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
    if header_name not in headers:
        return
    col_idx = headers.index(header_name) + 1
    has_value = any(
        str(ws.cell(row, col_idx).value or "").strip()
        for row in range(2, ws.max_row + 1)
    )
    letter = ws.cell(1, col_idx).column_letter
    ws.column_dimensions[letter].hidden = not has_value


def hide_columns_by_header(ws, header_names: list[str]) -> None:
    headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
    for header_name in header_names:
        if header_name not in headers:
            continue
        col_idx = headers.index(header_name) + 1
        letter = ws.cell(1, col_idx).column_letter
        ws.column_dimensions[letter].hidden = True


def apply_standard_human_dimensions(ws) -> None:
    ws.row_dimensions[1].height = HEADER_ROW_HEIGHT
    for row_num in range(2, ws.max_row + 1):
        ws.row_dimensions[row_num].height = DATA_ROW_HEIGHT
    for col_idx in range(1, ws.max_column + 1):
        header = str(ws.cell(1, col_idx).value or "").strip()
        width = STANDARD_COLUMN_WIDTHS.get(header)
        if width:
            ws.column_dimensions[ws.cell(1, col_idx).column_letter].width = width


def write_workbook(rows: list[dict], tech_rows: list[dict], reference_rows: list[dict],
                   address_followup_rows: list[dict],
                   address_followup_pairs: list[tuple[dict, dict]],
                   promoted_address_followup_ids: set[int],
                   address_realprice_display_by_id: dict[int, dict],
                   foundi_estimate_notes: dict[tuple[str, str, str, str, str], str],
                   official_ui_rank_rows: list[dict],
                   out_path: Path) -> int:
    built_rows: list[dict] = []
    main_rows: list[dict] = []
    line_map: dict[int, int] = {}
    built_original_lines: set[int] = set()
    for original_line, row in enumerate(rows, start=2):
        reason = built_surface_reason(row)
        if reason:
            built_row = dict(row)
            built_row["原人工作業列號"] = original_line
            built_row["推測原因"] = reason
            built_rows.append(built_row)
            built_original_lines.add(original_line)
            continue
        new_line = len(main_rows) + 2
        line_map[original_line] = new_line
        main_rows.append(row)
    built_rows.sort(
        key=lambda row: (
            parse_to_date(row.get("實價成交日期")) or date.min,
            str(row.get("縣市") or ""),
            str(row.get("地區") or ""),
            str(row.get("地段") or ""),
            str(row.get("地號") or ""),
        ),
        reverse=True,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "人工作業"
    ws.append(FRONT_HEADERS)

    for row in main_rows:
        ws.append([row.get(h, "") for h in FRONT_HEADERS])

    header_fill = PatternFill("solid", fgColor="1F4E78")
    decision_fill = PatternFill("solid", fgColor="FFF2CC")
    note_fill = PatternFill("solid", fgColor="FFF8E5")
    stripe_fill = PatternFill("solid", fgColor="F3F8FF")
    thin_blue = Side(style="thin", color="C7D8F2")
    border = Border(left=thin_blue, right=thin_blue, top=thin_blue, bottom=thin_blue)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF", size=12)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.sheet_view.showGridLines = False
    ws.row_dimensions[1].height = HEADER_ROW_HEIGHT
    for row in ws.iter_rows(min_row=2):
        ws.row_dimensions[row[0].row].height = DATA_ROW_HEIGHT
        for cell in row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = border
            cell.font = Font(size=12)
            if cell.column == 1:
                cell.fill = decision_fill
                cell.font = Font(bold=True, size=12)
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            elif cell.column == 2:
                cell.fill = note_fill
            elif cell.row % 2 == 0:
                cell.fill = stripe_fill

    if len(main_rows) >= 1:
        dv = DataValidation(type="list", formula1=f'"{PENDING_DECISION},要調閱,不調閱"', allow_blank=False)
        dv.showDropDown = False
        dv.error = "請從下拉選單選擇：待判斷是否調閱電傳、要調閱、不調閱"
        dv.errorTitle = "電傳決策"
        dv.prompt = "請選擇是否調閱電傳"
        dv.promptTitle = "電傳決策"
        ws.add_data_validation(dv)
        dv.add(f"A2:A{len(main_rows) + 1}")
        note_formula = '"' + ",".join(NOTE_DROPDOWN_OPTIONS) + '"'
        note_dv = DataValidation(type="list", formula1=note_formula, allow_blank=True)
        note_dv.showDropDown = False
        note_dv.showErrorMessage = False
        note_dv.prompt = "可選常用備註，也可直接手動輸入"
        note_dv.promptTitle = "人工備註"
        ws.add_data_validation(note_dv)
        note_dv.add(f"B2:B{len(main_rows) + 1}")

    tech = wb.create_sheet("技術備查")
    tech.append(TECH_HEADERS)
    for row in tech_rows:
        row_to_write = dict(row)
        try:
            original_line = int(row_to_write.get("人工作業列號") or 0)
        except (TypeError, ValueError):
            original_line = 0
        if original_line in line_map:
            row_to_write["人工作業列號"] = line_map[original_line]
        elif original_line in built_original_lines:
            row_to_write["人工作業列號"] = ""
            existing_reason = str(row_to_write.get("已排除原因") or "").strip()
            moved_reason = "建地類交易標的/備註顯示疑似已蓋地上物，移至電腦推測已蓋地上物分頁"
            row_to_write["已排除原因"] = f"{existing_reason}；{moved_reason}" if existing_reason else moved_reason
        tech.append([row_to_write.get(h, "") for h in TECH_HEADERS])
    tech.sheet_state = "hidden"

    ref = wb.create_sheet("實價備查命中")
    ref.append(REFERENCE_HIT_HEADERS)
    for row in reference_rows:
        ref.append([row.get(h, "") for h in REFERENCE_HIT_HEADERS])
    ref_header_fill = PatternFill("solid", fgColor="6B7280")
    for cell in ref[1]:
        cell.font = Font(bold=True, color="FFFFFF", size=12)
        cell.fill = ref_header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ref.freeze_panes = "A2"
    ref.auto_filter.ref = ref.dimensions
    ref.sheet_view.showGridLines = False
    for row in ref.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = border
            cell.font = Font(size=12)
            if cell.column == 1:
                cell.fill = decision_fill
                cell.font = Font(bold=True, size=12)
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            elif cell.column == 2:
                cell.fill = note_fill
            elif cell.row % 2 == 0:
                cell.fill = stripe_fill
    if len(reference_rows) >= 1:
        ref_dv = DataValidation(type="list", formula1=f'"{PENDING_DECISION},要調閱,不調閱"', allow_blank=False)
        ref_dv.showDropDown = False
        ref.add_data_validation(ref_dv)
        ref_dv.add(f"A2:A{len(reference_rows) + 1}")
        ref_note_formula = '"' + ",".join(NOTE_DROPDOWN_OPTIONS) + '"'
        ref_note_dv = DataValidation(type="list", formula1=ref_note_formula, allow_blank=True)
        ref_note_dv.showDropDown = False
        ref_note_dv.showErrorMessage = False
        ref.add_data_validation(ref_note_dv)
        ref_note_dv.add(f"B2:B{len(reference_rows) + 1}")

    built = wb.create_sheet("電腦推測已蓋地上物")
    built.append(BUILT_SURFACE_HEADERS)
    for built_row in built_rows:
        built.append([built_row.get(h, "") for h in BUILT_SURFACE_HEADERS])
    built_header_fill = PatternFill("solid", fgColor="7C2D12")
    built_row_fill = PatternFill("solid", fgColor="FCE4D6")
    for cell in built[1]:
        cell.font = Font(bold=True, color="FFFFFF", size=12)
        cell.fill = built_header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    built.freeze_panes = "A2"
    built.auto_filter.ref = built.dimensions
    built.sheet_view.showGridLines = False
    for built_row in built.iter_rows(min_row=2):
        for cell in built_row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = border
            cell.font = Font(size=12)
            cell.fill = built_row_fill if cell.row % 2 == 0 else stripe_fill

    rank = wb.create_sheet("官方排行前20")
    rank.append(OFFICIAL_UI_RANK_HEADERS)
    for row in official_ui_rank_rows:
        rank.append([row.get(h, "") for h in OFFICIAL_UI_RANK_HEADERS])
    rank_header_fill = PatternFill("solid", fgColor="365F91")
    for cell in rank[1]:
        cell.font = Font(bold=True, color="FFFFFF", size=12)
        cell.fill = rank_header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    rank.freeze_panes = "A2"
    rank.auto_filter.ref = rank.dimensions
    rank.sheet_view.showGridLines = False
    rank_match_fill = PatternFill("solid", fgColor="D9EAF7")
    for rank_row in rank.iter_rows(min_row=2):
        for cell in rank_row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = border
            cell.font = Font(size=12)
            if cell.column == 1:
                cell.fill = decision_fill
                cell.font = Font(bold=True, size=12)
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            elif cell.column == 2:
                cell.fill = note_fill
            elif cell.row % 2 == 0:
                cell.fill = rank_match_fill
    if official_ui_rank_rows:
        rank_dv = DataValidation(type="list", formula1=f'"{PENDING_DECISION},要調閱,不調閱"', allow_blank=True)
        rank_dv.showDropDown = False
        rank.add_data_validation(rank_dv)
        rank_dv.add(f"A2:A{len(official_ui_rank_rows) + 1}")
        rank_note_formula = '"' + ",".join(NOTE_DROPDOWN_OPTIONS) + '"'
        rank_note_dv = DataValidation(type="list", formula1=rank_note_formula, allow_blank=True)
        rank_note_dv.showDropDown = False
        rank_note_dv.showErrorMessage = False
        rank.add_data_validation(rank_note_dv)
        rank_note_dv.add(f"B2:B{len(official_ui_rank_rows) + 1}")

    matched_fill = PatternFill("solid", fgColor="E2F0D9")
    weak_fill = PatternFill("solid", fgColor="FCE4D6")
    realprice_decision_row_fill = PatternFill("solid", fgColor="D9EAF7")

    address_work_by_id: dict[int, dict] = {}
    for front, tech_row in address_followup_pairs:
        raw_id = str(tech_row.get("主清冊ID") or "")
        if raw_id.startswith("ADDRFOLLOW#"):
            try:
                address_work_by_id[int(raw_id.split("#", 1)[1])] = front
            except ValueError:
                pass

    def append_address_sheet(sheet_name: str, source_sheet: str, header_color: str) -> None:
        addr = wb.create_sheet(sheet_name)
        addr.append(ADDRESS_FOLLOWUP_HEADERS)
        sheet_items = [
            item for item in address_followup_rows
            if item.get("source_sheet") == source_sheet
        ]
        sheet_items.sort(key=lambda item: (
            0 if int(item.get("id") or 0) in address_work_by_id else (
                1 if int(item.get("id") or 0) in address_realprice_display_by_id else (
                    2 if str(item.get("realprice_tracking_status") or "") == "matched" else 3
                )
            ),
            -address_realprice_display_by_id.get(int(item.get("id") or 0), {}).get("_trade_dt", date.min).toordinal(),
            item.get("source_row") or 0,
        ))
        for item in sheet_items:
            if item.get("source_sheet") != source_sheet:
                continue
            item_id = int(item.get("id") or 0)
            work = address_work_by_id.get(item_id, {})
            realprice_display = address_realprice_display_by_id.get(item_id, {})
            estimate_note = foundi_estimate_note_for(item, foundi_estimate_notes)
            addr.append([
                work.get("電傳決策") or PENDING_DECISION,
                "",
                work.get("實價成交日期") or realprice_display.get("實價成交日期") or "",
                work.get("實價移轉坪數") or realprice_display.get("實價移轉坪數") or "",
                work.get("實價總價(萬)") or realprice_display.get("實價總價(萬)") or "",
                work.get("實價單價(萬/坪)") or realprice_display.get("實價單價(萬/坪)") or "",
                item.get("source_sheet") or "",
                item.get("source_row") or "",
                display_mail_status(item.get("mail_status")),
                display_realprice_tracking_status(item.get("realprice_tracking_status")),
                item.get("realprice_match_count") or 0,
                estimate_note or display_transcript_match_status(item.get("transcript_match_status")),
                item.get("transcript_match_count") or 0,
                item.get("location_tag") or realprice_display.get("分類") or "",
                item.get("city") or realprice_display.get("縣市") or "",
                item.get("district") or "",
                strip_bracket(item.get("section_raw")) or "",
                item.get("sub_section") or "",
                item.get("land_no_raw") or "",
                item.get("reg_seq") or "",
                item.get("owner_name") or "",
                item.get("address") or "",
                display_address_source_type(item.get("address_source_type")),
                item.get("transcript_owner_name") or "",
                item.get("transcript_address") or "",
                roc_date(item.get("transcript_reg_date")),
                item.get("note") or item.get("sys_judgment") or "",
                item.get("transcript_source_file") or "",
                decision_key(
                    "ADDR",
                    sheet_name,
                    item.get("id") or "",
                    work.get("實價成交日期") or realprice_display.get("實價成交日期") or "",
                    item.get("city") or realprice_display.get("縣市") or "",
                    item.get("district") or "",
                    strip_bracket(item.get("section_raw")) or "",
                    item.get("sub_section") or "",
                    item.get("land_no_raw") or "",
                    item.get("reg_seq") or "",
                ),
            ])
        addr_header_fill = PatternFill("solid", fgColor=header_color)
        for cell in addr[1]:
            cell.font = Font(bold=True, color="FFFFFF", size=12)
            cell.fill = addr_header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border
        addr.freeze_panes = "A2"
        addr.auto_filter.ref = addr.dimensions
        addr.sheet_view.showGridLines = False
        for addr_row in addr.iter_rows(min_row=2):
            realprice_status = str(addr_row[9].value or "")
            status = str(addr_row[11].value or "")
            for cell in addr_row:
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.border = border
                cell.font = Font(size=12)
            if realprice_status == "實價命中":
                fill = realprice_decision_row_fill if addr_row[0].value else (
                    weak_fill
                    if (
                        status.startswith("同地號無對應")
                        or status.startswith("追蹤資料缺次序，需人工")
                        or status.startswith("未對到")
                    )
                    else matched_fill
                )
                for cell in addr_row:
                    if cell.column >= 3:
                        cell.fill = fill
            elif status.startswith("已對到") or status.startswith("追蹤資料缺次序，已對到"):
                for cell in addr_row:
                    if cell.column >= 3:
                        cell.fill = matched_fill
            elif (
                status.startswith("同地號無對應")
                or status.startswith("追蹤資料缺次序，需人工")
                or status.startswith("未對到")
            ):
                for cell in addr_row:
                    if cell.column >= 3:
                        cell.fill = weak_fill
            if addr_row[0].value:
                addr_row[0].fill = decision_fill
                addr_row[0].font = Font(bold=True, size=12)
                addr_row[1].fill = note_fill
        if addr.max_row >= 2:
            dv_addr = DataValidation(type="list", formula1=f'"{PENDING_DECISION},要調閱,不調閱"', allow_blank=True)
            dv_addr.showDropDown = False
            addr.add_data_validation(dv_addr)
            dv_addr.add(f"A2:A{addr.max_row}")
            note_options = ADDRESS_NOTE_OPTIONS_BY_SHEET.get(sheet_name, [])
            note_formula = '"' + ",".join(note_options) + '"'
            note_dv_addr = DataValidation(type="list", formula1=note_formula, allow_blank=True)
            note_dv_addr.showDropDown = False
            note_dv_addr.showErrorMessage = False
            addr.add_data_validation(note_dv_addr)
            note_dv_addr.add(f"B2:B{addr.max_row}")
        autosize(addr)
        addr.column_dimensions["A"].width = 26
        addr.column_dimensions["B"].width = 22
        addr.column_dimensions["C"].width = 13
        addr.column_dimensions["D"].width = 14
        addr.column_dimensions["E"].width = 14
        addr.column_dimensions["F"].width = 14
        addr.column_dimensions["I"].width = 18
        addr.column_dimensions["J"].width = 14
        addr.column_dimensions["K"].width = 12
        addr.column_dimensions["L"].width = 22
        addr.column_dimensions["N"].width = 16
        addr.column_dimensions["Q"].width = 18
        addr.column_dimensions["S"].width = 12
        addr.column_dimensions["U"].width = 14
        addr.column_dimensions["V"].width = 38
        addr.column_dimensions["W"].width = 16
        addr.column_dimensions["Y"].width = 38
        addr.column_dimensions["AB"].width = 42
        apply_standard_human_dimensions(addr)
        for letter in ["G", "H", "M", "AB"]:
            addr.column_dimensions[letter].hidden = True
        if sheet_name == "信件退回":
            hide_columns_by_header(addr, ["寄信狀態", "來源備註"])
        hide_columns_by_header(addr, [DECISION_KEY_HEADER])
        apply_dynamic_optional_column_visibility(addr, "小段")

    append_address_sheet("隱匿地址", "隱匿地址", "7F1D1D")
    append_address_sheet("信件退回", "退件區", "92400E")

    autosize(ws)
    autosize(tech)
    autosize(ref)
    autosize(built)
    autosize(rank)
    apply_standard_human_dimensions(ws)
    apply_standard_human_dimensions(ref)
    apply_standard_human_dimensions(built)
    apply_standard_human_dimensions(rank)
    hide_columns_by_header(ref, ["主清冊ID", "實價ID", "實價唯一鍵", DECISION_KEY_HEADER])
    apply_dynamic_optional_column_visibility(ws, "小段")
    apply_dynamic_optional_column_visibility(ws, "電話")
    apply_dynamic_optional_column_visibility(ws, "主清冊備註")
    apply_dynamic_optional_column_visibility(ref, "小段")
    apply_dynamic_optional_column_visibility(built, "小段")
    hide_columns_by_header(ws, ["交易標的", DECISION_KEY_HEADER])
    hide_columns_by_header(ref, ["交易標的", "電傳來源"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return len(built_rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="輸出實價命中主清冊的電傳決策人工作業 Excel")
    parser.add_argument("--from-date", default="2024-01-01", help="只輸出此日期以後的實價交易，空字串代表不限制")
    parser.add_argument("--through-date", default=date.today().isoformat(), help="只輸出此日期以前的實價交易")
    parser.add_argument("--window-days", type=int, default=90, help="保留相容用；已反映判定現改為同地號任一登記日 >= 實價成交日即排除")
    parser.add_argument("--output", default="", help="自訂輸出 xlsx 路徑")
    parser.add_argument("--copy-human-queue", action="store_true", help="同步複製到桌面人工資料處理區")
    parser.add_argument("--include-reference-tags", action="store_true", help="包含預設備查/已徵收分類；一般人工工作單不要使用")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    from_date = parse_to_date(args.from_date) if args.from_date.strip() else None
    through_date = parse_to_date(args.through_date)
    if not through_date:
        raise SystemExit(f"through-date 無法解析：{args.through_date}")

    city_alias = load_city_alias()
    district_city_lookup = build_district_city_lookup()
    master_rows, master_idx = load_master(city_alias)
    transcript_idx = load_parsed_transcript_index(city_alias)
    transactions, load_stats = load_transactions(city_alias, from_date, through_date)
    load_stats.active_rows = len(master_rows)
    address_followup_rows = load_address_followup_rows()
    foundi_estimate_notes = load_foundi_estimate_notes()
    official_ui_rank_rows = load_official_ui_rank_rows()
    followup_matched_keys = address_followup_matched_keys(address_followup_rows, city_alias, district_city_lookup)

    excluded_reference_tags = set() if args.include_reference_tags else DEFAULT_REFERENCE_ONLY_TAGS
    rows, tech_rows, reference_rows, match_stats = build_rows(
        master_idx,
        transactions,
        args.window_days,
        transcript_idx,
        excluded_reference_tags,
        followup_matched_keys,
    )
    address_followup_pairs, promoted_address_followup_ids, address_realprice_display_by_id = build_address_followup_realprice_work_pairs(
        address_followup_rows,
        transactions,
        city_alias,
        district_city_lookup,
        master_idx,
        transcript_idx,
        foundi_estimate_notes,
    )
    ts = datetime.now().strftime("%Y%m%d")
    out_path = Path(args.output) if args.output else OUTPUT_DIR / f"實價登錄命中主清冊_電傳決策_日期修正版_{ts}.xlsx"
    built_surface_rows = write_workbook(
        rows,
        tech_rows,
        reference_rows,
        address_followup_rows,
        address_followup_pairs,
        promoted_address_followup_ids,
        address_realprice_display_by_id,
        foundi_estimate_notes,
        official_ui_rank_rows,
        out_path,
    )

    copied_path = None
    if args.copy_human_queue:
        HUMAN_QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        copied_path = HUMAN_QUEUE_DIR / out_path.name
        shutil.copy2(out_path, copied_path)

    print("=== 實價命中主清冊：電傳決策輸出 ===")
    print(f"active 主清冊列數: {load_stats.active_rows:,}")
    print(f"有效實價列數: {load_stats.transaction_rows:,}")
    print(f"跳過舊於起始日: {load_stats.before_from_date:,}")
    print(f"跳過異常日期: {load_stats.invalid_trade_date:,}")
    print(f"跳過未來日期: {load_stats.future_trade_date:,}")
    print(f"命中實價交易數: {match_stats['matched_transactions']:,}")
    print(f"已徵收/配地舊資料備查排除: {match_stats['reference_tag_excluded']:,}")
    print(f"已由主清冊/電傳證據反映而排除: {match_stats['reflected_transactions']:,}")
    print(f"同地號調閱上限排除交易數: {match_stats['request_limit_excluded']:,}")
    print(f"輸出人工作業列數: {match_stats['output_rows'] - built_surface_rows:,}")
    print(f"電腦推測已蓋地上物分流列數: {built_surface_rows:,}")
    print(f"隱匿/退件分頁置頂待判斷列數: {len(address_followup_pairs):,}")
    print(f"實價備查命中列數: {len(reference_rows):,}")
    print(f"官方排行前20列數: {len(official_ui_rank_rows):,}")
    print(f"隱匿地址/信件退回追蹤列數: {len(address_followup_rows):,}")
    print(f"輸出: {out_path}")
    if copied_path:
        print(f"人工處理區: {copied_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
