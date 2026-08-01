#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a clean SQLite DB from 原始大總表「總表」A:AB only.

This intentionally ignores prior rebuild candidate DBs and old cleanup context.
It applies only the currently confirmed rules through clean-master hooks:
- 分區空白 -> 未分類
- 縣市 / 地區 / 地段 / 小段 / 地號 normalize for official/realprice comparison
- remove helper columns G/J, 地目, 公式代入郵遞區號, 地址錯誤提醒
- 統一編號 uses the cleaned/kept identity column
- 郵遞區號 uses 公式代入郵遞區號 first, falling back to 郵遞區號
- 空白欄28 becomes 備註
- 隱匿地址 / 退件區 are part of the master list and are appended with 系統備註
- 未分類 rows are pulled into a separate human sheet/view for manual zoning
- Artificial Excel import/export maps by header name, not column position
- Transcript mode stores transcript evidence separately from the frozen master columns
- Original Excel gray rows are marked as 已售出
- 航空城一期已確認舊段改為 航空城一期已徵收，三塊石/崁下保留待清冊確認
- 蘆竹南崁下段只依官方新舊地號表逐地號更新；未命中者保留原地籍
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXCEL = Path(
    "/Users/xiaomingyang/Desktop/人工分類資料/桌面待人工整理_20260602_132200/"
    "Excel檔案/大總表可更新.xlsm"
)
DEFAULT_DB = PROJECT_ROOT / "data/database/rebuild_candidates/clean_original_master_20260603.db"
SECTION_CODES_CSV = PROJECT_ROOT / "data/reference/land_section_codes.csv"
LAND_INTEL_DB = PROJECT_ROOT / "db/land_intel.db"
LUZHU_OLD_NEW_XLSX = PROJECT_ROOT / "evidence/official/taoyuan_luzhu/05_蘆竹區新舊地號對照表.xlsx"
LUZHU_OLD_NEW_SOURCE_URL = "https://land.tycg.gov.tw/News_Content.aspx?n=4116&s=1007356"

HEADERS = [
    "更新日期",
    "分區",
    "位置",
    "縣市",
    "地區",
    "地段",
    "小段",
    "地號",
    "公告現值",
    "登記次序",
    "登記日期",
    "登記原因",
    "發生日期",
    "所有權人",
    "統一編號",
    "郵遞區號",
    "住址",
    "分母",
    "分子",
    "土地總坪數",
    "權利範圍",
    "備註",
    "系統備註",
    "已售出",
]

CLEAN_MASTER_HOOK_VERSION = "20260604"

SANKUAISHI_GOVERNMENT_OWNER_EXPROPRIATED_LANDNOS = [
    "0113-0020地號",
    "0134-0029地號",
    "0134-0035地號",
    "0134-0041地號",
    "0135-0001地號",
    "0136-0007地號",
    "0140-0005地號",
    "0166-0003地號",
    "0166-0008地號",
    "0166-0011地號",
    "0166-0030地號",
    "0166-0037地號",
    "0170-0006地號",
    "0170-0029地號",
    "0170-0030地號",
    "0178-0007地號",
    "0217-0001地號",
    "0217-0002地號",
    "0217-0012地號",
    "0218-0004地號",
    "0218-0008地號",
    "0218-0009地號",
    "1246-0000地號",
    "1401-0000地號",
    "0353-0001地號",
    "0354-0001地號",
    "0547-0000地號",
    "0609-0001地號",
]

SANKUAISHI_RETURNED_SOLD_CITY2_LANDNOS = [
    "0081-0005地號",
    "0115-0000地號",
    "0115-0025地號",
    "0118-0035地號",
    "0132-0000地號",
    "0536-0000地號",
    "1394-0000地號",
    "1395-0000地號",
    "1396-0000地號",
    "1398-0000地號",
    "1424-0000地號",
    "1543-0000地號",
    "1552-0000地號",
]

SANKUAISHI_RETURNED_EXPROPRIATED_AIRPORT1_LANDNOS = [
    "0278-0000地號",
    "0278-0001地號",
]

SANKUAISHI_RETURNED_CITY2_NOT_SOLD_LANDNOS = [
    "0118-0013地號",
    "0476-0000地號",
]

CONFIRMED_SANKUAISHI_STATUS_DUPLICATE_DELETE_IDS = [
    49365, 49370, 49435, 49522, 49691, 49796, 49938, 49949, 50176, 50177, 50190, 50347, 50348, 50374,
    50376, 50378, 50645, 50683, 50740, 50741, 50742, 50746, 50762, 50768, 50769, 50898, 50905, 50916,
    50949, 50952, 51003, 51131, 51206, 51218, 51223, 51226, 51253, 51254, 51255, 51260, 51275, 51276,
    51292, 51293, 51412, 51497, 51597, 51604, 51609, 51616, 51669, 51671, 51692, 51734, 51735, 51768,
    51835, 51863, 51864, 146288, 146289, 146291, 146292, 146293, 146294, 146295, 146297, 146298, 146299,
    146304, 146314, 146315, 146316, 146317, 146319, 146323, 146326, 146329, 146331, 146333, 146339,
    146344, 146352, 146354, 146356, 146359, 146361, 146363, 146364, 146365, 146366, 146367, 146368,
    146369, 146370, 146371, 146372, 146373, 146380, 146381, 146383, 146385, 146387, 146389, 146390,
    146391, 146393, 146394, 146395, 146403, 146404, 146405, 146406, 146407, 146408, 146409, 146410,
    146411, 146412, 146413, 146414, 146423, 146424, 146428, 146431, 146432, 146435, 146438, 146439,
    146444, 146448, 146450, 146453, 146455, 146457, 146459, 146461,
]

CONFIRMED_SANKUAISHI_SOLD_EXCEPTION_IDS = [
    49405, 49407, 49411, 49412, 49703, 49900, 50059, 50749, 50785, 50802, 50853, 50859, 50876,
    50967, 50968, 50969, 50970, 50971, 51016, 51126, 51198, 51230, 51446, 51459, 51522, 51528,
    51562, 51581, 51653, 51656, 51755, 51756, 51758, 51759, 51760, 51762, 51763, 51766, 51793,
    51798, 51807, 51813, 51815, 52011, 146284, 146303, 146320, 146322, 146328, 146330, 146334,
    146342, 146343, 146375, 146376, 146382, 146384, 146386, 146388,
]

CONFIRMED_GEO_STATUS_MAP = [
    ("區段徵收", "市府二期", "桃園市", "大園區", "竹圍段(0074)", "三塊石小段"),
    ("區段徵收", "市府二期", "桃園市", "大園區", "竹圍段(0076)", "拔子林小段"),
    ("區段徵收", "市府二期", "桃園市", "蘆竹區", "內興段(0831)", ""),
    ("區段徵收", "市府二期", "桃園市", "蘆竹區", "八股段(0830)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "蘆竹區", "南庄段(0881)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "桃園區", "和平段(0015)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "蘆竹區", "蘆興段(0834)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "蘆竹區", "富興段(0828)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "蘆竹區", "南竹段(0835)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "蘆竹區", "河底段(0827)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "桃園區", "西埔段(1421)", ""),
    ("區段徵收", "捷運綠線", "桃園市", "蘆竹區", "茄苳段(0884)", ""),
    ("區段徵收", "台鐵紅線", "桃園市", "桃園區", "國際段(1417)", ""),
    ("區段徵收", "台鐵紅線", "桃園市", "桃園區", "皮寮段(1418)", ""),
    ("中壢體育園區已徵收", "", "桃園市", "中壢區", "後興段(0319)", ""),
    ("中壢體育園區已徵收", "", "桃園市", "中壢區", "華興段(0320)", ""),
    ("實價備查", "", "桃園市", "龜山區", "警大段(1411)", ""),
    ("實價備查", "", "桃園市", "龜山區", "頂湖段(1415)", ""),
    ("實價備查", "", "桃園市", "桃園區", "汴洲段(0027)", ""),
    ("實價備查", "", "桃園市", "蘆竹區", "文中段(0843)", ""),
]


@dataclass(frozen=True)
class SectionCode:
    city: str
    district: str
    section: str
    sub_section: str
    section_code: str


def clean(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def cell_value(value: Any) -> Any:
    return getattr(value, "value", value)


def color_key(cell: Any) -> tuple[str, str, str, str, str, float] | None:
    color = getattr(getattr(cell, "font", None), "color", None)
    if color is None:
        return None
    return (
        str(color.type),
        str(color.rgb),
        str(color.indexed),
        str(color.theme),
        float(color.tint or 0),
    )


def fill_key(cell: Any) -> tuple[str, str, str, str, str, float] | None:
    fill = getattr(cell, "fill", None)
    if fill is None or not fill.fill_type:
        return None
    fg = fill.fgColor
    return (
        str(fill.fill_type),
        str(fg.type),
        str(fg.rgb),
        str(fg.indexed),
        str(fg.theme),
        float(fg.tint or 0),
    )


def is_excel_sold_row(row: tuple[Any, ...]) -> bool:
    """原始 Excel 灰色列代表已售出；用字體灰色為主，少數灰底列也納入。"""
    from collections import Counter

    cells = list(row[:28])
    font_keys = [color_key(cell) for cell in cells]
    font_keys = [key for key in font_keys if key]
    if font_keys:
        common, count = Counter(font_keys).most_common(1)[0]
        # Excel theme 0 with negative tint is the gray/dark-gray text used for sold rows.
        if count >= 10 and common[0] == "theme" and common[3] == "0" and common[4] < 0:
            return True

    fill_keys = [fill_key(cell) for cell in cells]
    fill_keys = [key for key in fill_keys if key]
    if fill_keys:
        common, count = Counter(fill_keys).most_common(1)[0]
        # Light gray fill found in the source workbook.
        if count >= 10 and common[1] == "theme" and common[4] == "7" and common[5] > 0:
            return True
    return False


def norm_city(value: str) -> str:
    return clean(value).replace("台", "臺")


def strip_code(value: str) -> str:
    return re.sub(r"[\(（][^)）]*[\)）]", "", clean(value)).strip()


def norm_section(value: str) -> str:
    value = strip_code(value)
    return value[:-1] if value.endswith("段") else value


def norm_sub(value: str, section: str = "") -> str:
    value = strip_code(value)
    section_name = norm_section(section)
    if section_name and value.startswith(section_name + "段"):
        value = value[len(section_name) + 1 :]
    return value[:-2] if value.endswith("小段") else value


def display_section(section: str, code: str) -> str:
    name = section if section.endswith("段") else section + "段"
    return f"{name}({code})" if code else name


def display_sub(sub_section: str) -> str:
    if not sub_section:
        return ""
    return sub_section if sub_section.endswith("小段") else sub_section + "小段"


def normalize_land_no(value: str) -> str:
    text = clean(value).replace("－", "-").replace("之", "-")
    text = re.sub(r"[^\d-]", "", text)
    if not text:
        return ""
    if "-" not in text and re.fullmatch(r"\d{8}", text):
        main, sub = text[:4], text[4:]
    elif "-" in text:
        main, sub = text.split("-", 1)
        sub = sub or "0"
    else:
        main, sub = text, "0"
    if not main.isdigit() or not sub.isdigit():
        return text
    return f"{int(main):04d}-{int(sub):04d}"


def normalize_id(masked_value: str, full_value: str) -> str:
    candidate = clean(full_value).upper() or clean(masked_value).upper()
    if not candidate:
        return ""
    if re.fullmatch(r"[A-Z][12]\d{8}", candidate):
        return candidate
    if re.fullmatch(r"\d{8}", candidate):
        return candidate
    if re.fullmatch(r"[A-Z]\d{4}", candidate):
        return candidate
    return candidate


def load_section_indexes() -> tuple[dict[tuple[str, str, str, str], SectionCode], dict[tuple[str, str, str], list[SectionCode]]]:
    full: dict[tuple[str, str, str, str], SectionCode] = {}
    by_sub: dict[tuple[str, str, str], list[SectionCode]] = {}
    with SECTION_CODES_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            rec = SectionCode(
                city=clean(row["縣市名稱"]),
                district=clean(row["鄉鎮市區名稱"]),
                section=clean(row["段名"]),
                sub_section=clean(row["小段名"]),
                section_code=clean(row["段代碼"]),
            )
            key = (norm_city(rec.city), rec.district, norm_section(rec.section), norm_sub(rec.sub_section))
            full[key] = rec
            sub = norm_sub(rec.sub_section)
            if sub:
                by_sub.setdefault((norm_city(rec.city), rec.district, sub), []).append(rec)
    return full, by_sub


def transform_row(
    row: tuple[Any, ...],
    carry_city: str,
    full_index: dict[tuple[str, str, str, str], SectionCode],
    sub_index: dict[tuple[str, str, str], list[SectionCode]],
) -> tuple[list[str], str]:
    values = [clean(cell_value(value)) for value in row[:28]]
    while len(values) < 28:
        values.append("")

    if values[3]:
        carry_city = values[3]
    elif carry_city:
        values[3] = carry_city

    if not values[1]:
        values[1] = "未分類"

    city, district = values[3], values[4]
    section_raw, cleaned_section, sub_raw = values[5], values[6], values[7]
    land_raw, normalized_land_raw = values[8], values[9]

    section_norm = norm_section(section_raw or cleaned_section)
    sub_norm = norm_sub(sub_raw, section_raw or cleaned_section)
    if not sub_norm and section_raw.endswith("小段"):
        sub_norm = norm_sub(section_raw)

    match = full_index.get((norm_city(city), district, section_norm, sub_norm))
    if not match and sub_norm:
        candidates = sub_index.get((norm_city(city), district, sub_norm), [])
        if len(candidates) == 1:
            match = candidates[0]
    if match:
        city = match.city
        district = match.district
        section_raw = display_section(match.section, match.section_code)
        sub_raw = display_sub(match.sub_section)

    land_no = normalize_land_no(normalized_land_raw or land_raw)
    postal_code = values[20] or values[19]

    return [
        values[0],
        values[1],
        values[2],
        city,
        district,
        section_raw,
        sub_raw,
        f"{land_no}地號" if land_no else "",
        values[10],
        values[12],
        values[13],
        values[14],
        values[15],
        values[16],
        normalize_id(values[17], values[18]),
        postal_code,
        values[21],
        values[23],
        values[24],
        values[25],
        values[26],
        values[27],
        "",
        "是" if is_excel_sold_row(row) else "",
    ], carry_city


def transform_hidden_address_row(
    row: tuple[Any, ...],
    full_index: dict[tuple[str, str, str, str], SectionCode],
    sub_index: dict[tuple[str, str, str], list[SectionCode]],
) -> list[str]:
    values = [clean(value) for value in row]
    while len(values) < 31:
        values.append("")

    city, district, section, sub_section, land_no = normalize_cadastral(
        values[3],
        values[4],
        values[5] or values[6],
        values[7],
        values[9] or values[8],
        full_index,
        sub_index,
    )
    return [
        values[0],
        values[1] or "未分類",
        values[2],
        city,
        district,
        section,
        sub_section,
        f"{land_no}地號" if land_no else "",
        values[10],
        values[12],
        values[13],
        values[14],
        values[15],
        values[16],
        normalize_id(values[17], values[18]),
        values[20] or values[19],
        values[21],
        values[24],
        values[25],
        values[26],
        values[27],
        values[28] or values[23],
        "地址隱匿待查",
        "",
    ]


def transform_returned_mail_row(
    row: tuple[Any, ...],
    full_index: dict[tuple[str, str, str, str], SectionCode],
    sub_index: dict[tuple[str, str, str], list[SectionCode]],
) -> list[str]:
    values = [clean(value) for value in row]
    while len(values) < 18:
        values.append("")

    city, district, section, sub_section, land_no = normalize_cadastral(
        "桃園市",
        values[2],
        values[3],
        "",
        values[4],
        full_index,
        sub_index,
    )
    return [
        "",
        values[0] or "未分類",
        values[1],
        city,
        district,
        section,
        sub_section,
        f"{land_no}地號" if land_no else "",
        values[5],
        values[6],
        values[7],
        values[8],
        values[9],
        values[10],
        normalize_id(values[11], ""),
        values[12],
        values[13],
        values[14],
        values[15],
        values[16],
        values[17],
        "",
        "退件待查",
        "",
    ]


def normalize_cadastral(
    city: str,
    district: str,
    section_raw: str,
    sub_raw: str,
    land_raw: str,
    full_index: dict[tuple[str, str, str, str], SectionCode],
    sub_index: dict[tuple[str, str, str], list[SectionCode]],
) -> tuple[str, str, str, str, str]:
    section_norm = norm_section(section_raw)
    sub_norm = norm_sub(sub_raw, section_raw)
    if not sub_norm and clean(section_raw).endswith("小段"):
        sub_norm = norm_sub(section_raw)

    match = full_index.get((norm_city(city), clean(district), section_norm, sub_norm))
    if not match and sub_norm:
        candidates = sub_index.get((norm_city(city), clean(district), sub_norm), [])
        if len(candidates) == 1:
            match = candidates[0]

    if match:
        return (
            match.city,
            match.district,
            display_section(match.section, match.section_code),
            display_sub(match.sub_section),
            normalize_land_no(land_raw),
        )
    return clean(city), clean(district), clean(section_raw), clean(sub_raw), normalize_land_no(land_raw)


def create_schema(conn: sqlite3.Connection) -> None:
    quoted_cols = ",\n    ".join(f'"{name}" TEXT' for name in HEADERS)
    conn.executescript(
        f"""
        DROP TABLE IF EXISTS land_master;
    CREATE TABLE land_master (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            {quoted_cols}
        );
        CREATE INDEX idx_clean_master_zone ON land_master("分區");
        CREATE INDEX idx_clean_master_location ON land_master("位置");
        CREATE INDEX idx_clean_master_updated_at ON land_master("更新日期");
        CREATE INDEX idx_clean_master_city ON land_master("縣市");
        CREATE INDEX idx_clean_master_district ON land_master("地區");
        CREATE INDEX idx_clean_master_section ON land_master("地段");
        CREATE INDEX idx_clean_master_sub_section ON land_master("小段");
        CREATE INDEX idx_clean_master_land_no ON land_master("地號");
        CREATE INDEX idx_clean_master_cadastral ON land_master("縣市", "地區", "地段", "小段", "地號");
        CREATE INDEX idx_clean_master_cadastral_seq ON land_master("縣市", "地區", "地段", "小段", "地號", "登記次序");
        CREATE INDEX idx_clean_master_announced_value ON land_master("公告現值");
        CREATE INDEX idx_clean_master_reg_seq ON land_master("登記次序");
        CREATE INDEX idx_clean_master_reg_date ON land_master("登記日期");
        CREATE INDEX idx_clean_master_reg_reason ON land_master("登記原因");
        CREATE INDEX idx_clean_master_cause_date ON land_master("發生日期");
        CREATE INDEX idx_clean_master_owner ON land_master("所有權人");
        CREATE INDEX idx_clean_master_owner_id ON land_master("統一編號");
        CREATE INDEX idx_clean_master_postal_code ON land_master("郵遞區號");
        CREATE INDEX idx_clean_master_address ON land_master("住址");
        CREATE INDEX idx_clean_master_share_denom ON land_master("分母");
        CREATE INDEX idx_clean_master_share_numer ON land_master("分子");
        CREATE INDEX idx_clean_master_total_area ON land_master("土地總坪數");
        CREATE INDEX idx_clean_master_ownership_range ON land_master("權利範圍");
        CREATE INDEX idx_clean_master_note ON land_master("備註");
        CREATE INDEX idx_clean_master_system_note ON land_master("系統備註");
        CREATE INDEX idx_clean_master_sold ON land_master("已售出");
        CREATE INDEX idx_clean_master_zone_sold ON land_master("分區", "已售出");
        CREATE INDEX idx_clean_master_status_zone_sold ON land_master("系統備註", "分區", "已售出");
        CREATE INDEX idx_clean_master_section_lookup_name ON land_master(
            CASE
                WHEN instr("地段", '(') > 0 THEN trim(substr("地段", 1, instr("地段", '(') - 1))
                WHEN instr("地段", '（') > 0 THEN trim(substr("地段", 1, instr("地段", '（') - 1))
                ELSE trim("地段")
            END
        );
        """
    )


def create_system_rules(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS system_rules (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
        """
    )
    rules = {
        "frozen_human_headers": ",".join(HEADERS),
        "manual_excel_column_mapping": (
            "人工輸出/匯回一律以表頭名稱對應，不以欄位位置(A/B/C)對應。"
            "DB 固定 24 欄不可改名；人工可新增額外欄位並可放最前面或任意位置。"
            "不認得的人工欄位不得寫入 DB，除非另有明確回寫規則。"
            "若 24 個固定表頭缺少或被改名，停止匯入並回報格式錯誤。"
        ),
        "manual_extra_columns": (
            "人工備註、人工分類、處理狀態等欄位屬人工輸出欄位，不屬 land_master 固定 24 欄。"
        ),
        "transcript_header_sync": (
            "2026-06-03 已將 DB 表頭 次序 改為 登記次序，權力範圍 改為 權利範圍，與電傳名稱同步。"
        ),
        "human_diff_csv_format": (
            "給老蕭看欄位/規則差異時，優先輸出人看版上下對照 CSV：第一列欄位位置，第二列原本表頭，第三列現在表頭，第四列差異。"
            "不要只給工程欄位對照；若有樣本資料，先保留目前人看的 CSV 格式，再在下方新增差異說明。"
        ),
        "transcript_mode": (
            "電傳模式：電傳資料先進 transcript_evidence / transcript_import_runs，不直接塞進 land_master 固定 24 欄。"
            "每次正式寫入前先 dry-run，輸出老蕭看得懂的上下對照/分類 CSV。"
            "可補空白或新增電傳證據，但不得覆蓋人工資料、備註、地址、統一編號完整值或固定表頭。"
        ),
        "sold_column": (
            "2026-06-03 已在人工表頭最後新增 已售出。原始 Excel 灰色列可直接填 是；電傳推論需由電傳模式 dry-run 確認後才可填 是，不能直接用舊電傳或推測亂標。"
        ),
        "excel_gray_sold_rule": (
            "原始 Excel 灰色列代表已售出。2026-06-03 判讀為：總表 A:AB 主要字體為灰色/theme0 negative tint，或主要灰底列；匯入時 `已售出` 填 `是`。"
        ),
        "sold_authority_source_rule": (
            "已售出 權威來源規則：原始 Excel 灰色字/灰色列代表老蕭人工已確認已售出，即使沒有電傳也不需要再追證，DB 中由灰色來源標記的 已售出=是 不可被電傳推論自動推翻。"
            "電傳推論已售出是另一個輔助證據來源，只能用來新增疑似/可確認已售出或提出差異；若電傳證據與灰色已售出狀態衝突，必須列入人工確認，不得自動改掉灰色已售出結果。"
        ),
        "sankuaishi_main_zone_sold_rule_20260604": (
            "桃園市大園區竹圍段(0074)/三塊石小段未分類主表，若同地號同所有權人姓名可命中主力區段徵收列，"
            "且主力區命中列 已售出=是，則依老蕭 2026-06-04 確認以主力區為主，將未分類列 已售出 標為 是。"
            "同登記次序命中為最穩；未同登記次序但同地號同姓名且主力區已售出者，也納入已售出，更新前資料寫入 marked_sankuaishi_unclassified_sold_20260604。"
        ),
        "sold_sheet_output_rule_20260604": (
            "已售出資料不從 DB 移出，也不刪除；仍保留在 land_master。"
            "人工 Excel 輸出時可額外建立 已售出 分頁，條件為 已售出=是 且 分區不含已徵收，表頭與其他人工作業分頁完全一致。"
            "已徵收代表政府徵收/配地前舊資料，不等於地主賣掉，不放入 已售出 分頁。"
            "此分頁只作集中檢視/盤點；正式資料仍以 land_master 的 已售出 欄位為準。"
        ),
        "sold_recent_tracking_rule_20260604": (
            "已售出分頁需額外在最前面顯示 售出日期、售出日期來源、半年內售出。"
            "售出日期優先使用 land_intel.db 的 realprice_land_key_index 最新 sale 實價成交日；沒有實價命中時，才退回 發生日期，再退回 登記日期。"
            "半年內售出以目前日期往前 6 個月判斷；人工 Excel 輸出時半年內售出列需標色並排序在最上面，方便優先找剛賣掉土地的人。"
            "此為已售出分頁的人工追蹤欄位，不改 land_master 固定 24 欄。"
        ),
        "sold_realprice_cache_refresh_tool_20260604": (
            "新實價 CSV 匯入並重建 realprice_land_key_index 後，不需重建主 DB；"
            "執行 scripts/refresh_sold_realprice_cache.py 即可刷新 sold_realprice_latest_cache 與 已售出 分頁。"
        ),
        "index_strategy": (
            "乾淨 DB 已建立固定人工表頭單欄索引與常用複合索引：24 個人工欄位皆可快速篩選；另有地籍、地籍+登記次序、分區+已售出、系統備註+分區+已售出；電傳證據表有地籍/source/match 索引。"
            "實價層 land_intel.db 另有 realprice_land_key_index，以 normalized 縣市+地區+地段+地號 快速比對。"
        ),
        "excel_validation_rules": (
            "人工 Excel 輸出時要做防呆：縣市、地區使用固定清單/下拉；地區需依縣市限制。"
            "郵遞區號不用人工填，依住址或縣市+地區從 ref_postal_codes 自動帶入；推不到或衝突時輸出人工確認。"
            "正式下拉只使用現行行政區；舊行政區名稱另存 ref_postal_aliases 供地址辨識，不出現在人工下拉。"
        ),
        "excel_protected_column_warning_rule": (
            "人工 Excel 輸出時，固定 24 欄中不可人工回寫的欄位必須設定防呆：可用工作表保護鎖定、資料驗證提示、條件格式紅色警示或保護欄位說明。"
            "人工可改欄位主要為 分區、位置、住址、備註、已售出；郵遞區號由系統自動帶入。"
            "若人工改動地籍、登記、地主、統一編號、持分、面積、公告現值、更新日期等保護欄位，匯回 dry-run 必須標紅並停止該列自動回寫。"
        ),
        "manual_vs_transcript_authority_rule": (
            "人工 Excel 匯回權限規則：人工只維護人工判斷欄位，例如 分區、位置、住址、備註、已售出；郵遞區號由系統自動帶入。"
            "凡是正式登記資料或電傳可提供/已提供證據的欄位，不可由人工直接覆蓋。"
            "若該筆有電傳證據，對應欄位鎖定並以電傳/DB 證據為準；若該筆尚無電傳證據但屬正式資料欄位，也不可開放人工覆蓋，只能填備註、進人工確認或待補電傳。"
            "匯回 dry-run 若偵測人工改動保護欄位，必須標紅並停止該列自動回寫。"
        ),
        "manual_excel_display_order_rule": (
            "人工 Excel 輸出可新增人工欄位在最前面，建議順序為 人工備註、人工處理狀態，後接固定 24 欄但將 更新日期 移到最後顯示。"
            "DB 內固定 24 欄順序不因此改變；匯回一律照表頭名稱，不照欄位位置。"
        ),
        "manual_status_dropdown_rule": (
            "人工處理狀態 為人工 Excel 可選欄位。通用下拉值：未處理、處理中、已確認、需AI協助、需補電傳、暫停處理、不寄送、分區待確認、已回寫、作廢/不處理。"
            "通用下拉允許自由輸入；若匯回時發現清單外新值，dry-run 必須列出新狀態值，待老蕭確認後才加入下一版下拉清單。"
            "地址待查 不作通用選項，只在 隱匿地址 分頁預設為 地址待查，查明後人工可改為 已確認。"
            "退件待查 不作通用選項，只在 退件區 分頁預設為 退件待查，查明後人工可改為 地址已查明。"
            "此欄為人工流程狀態，不覆蓋正式 DB 欄位；匯回時可用於 AI 分類與 dry-run 報告。"
        ),
        "manual_status_new_value_review_rule": (
            "人工處理狀態 下拉允許自由輸入。匯回 dry-run 若看到通用清單外的新狀態，例如 888，必須列入 新狀態值確認 區塊；"
            "未經老蕭確認，不得直接寫入正式下拉清單。確認後才更新 manual_status_dropdown_rule 並套用到下一版人工 Excel。"
        ),
        "manual_zone_dropdown_rule": (
            "分區 為人工可維護欄位。人工 Excel 輸出時可提供既有分區下拉，但必須允許自由輸入新分區。"
            "匯回 dry-run 若發現清單外新分區，例如 已徵收、已售出、暫不處理、無效資料、待確認、非目標、保留備查，必須列入 新分區值確認 區塊；"
            "未經老蕭確認，不得加入正式下拉清單。確認後可回寫 DB，該筆若不再是 未分類，會自動離開 未分類 分頁。"
        ),
        "manual_unclassified_cleanup_rule": (
            "未分類 分頁中的無用或低優先資料不直接刪除。人工可將 分區 改為 已徵收、已售出、暫不處理、無效資料、待確認、非目標、保留備查等新分區，並在 人工備註 說明原因；"
            "匯回 dry-run 先列新分區給老蕭確認。確認回寫後，該筆自動離開 未分類 分頁，但仍保留在 DB 可查。"
        ),
        "stale_output_cleanup_rule": (
            "輸出清理規則：只要要用新規則重新跑盤點或輸出，在新結果尚未確認沒問題前，舊結果不得留在現行輸出資料夾與新結果混用。"
            "舊資訊必須刪除，或移入明確標示為冰封/舊輸出/勿用的資料夾；README 必須寫明舊結果已移除或不可作現行依據。"
            "任何 AI 後續不得用舊輸出當現行判斷來源。"
        ),
        "official_cadastral_fix_20260604": (
            "2026-06-04 依 data/reference/land_section_codes.csv 官方地段代碼套用地籍修正："
            "嘉義太保改嘉義縣太保市並拆正確地段/小段；屏東高鐵正安段改屏東縣屏東市正安段(0163)；"
            "菓林里富華段拆為桃園市蘆竹區富華段(0906)；"
            "安置街廓的大園區里名混入地段修為青埔段(0901)、大海段(0896)、五結段(0899)；"
            "青升段修為青昇段(0345)，青蜂段修為青峰段(0815)，隱匿地址可唯一確認者補桃園市與官方段碼。"
            "第 3 批依已下載電傳確認：六合段修為六和段(0379)、中壢普頂段修為中壢埔頂段(0211)、"
            "草湳坡段 0052-0007 修為埔心小段、竹圍段 0372-0000 修為拔子林小段。"
            "未分類第 1 批可確認修正：有桓->有恒、台北港->臺北港、高雄市桃園區中路一->桃園市桃園區中路一、"
            "大牛欗->大牛欄、壟鈎坑->壟砼坑、三角崛->三角堀、溪州子->溪洲子、埔頂->中壢埔頂等。"
            "未分類主表空地號（空白或 0000-0000地號）依老蕭確認刪除。"
            "未分類主表 3 筆桃園市但地區/地段空白的 0172-0000地號依老蕭確認刪除。"
            "修正明細保存在 cadastral_fix_log_20260604。"
        ),
        "airport_city_phase1_zone_rule_20260604": (
            "老蕭確認：未分類中航空城一期舊段，除三塊石小段與崁下小段保留待清冊確認外，"
            "其餘大園舊段與蘆竹新庄子段/坑子口段頭前小段/大竹圍段歸納為 分區=航空城一期已徵收。"
            "此為分區分類規則；不建立舊地號到新地號的一對一關係。"
        ),
        "tycg_urban_planning_gis_source_rule_20260604": (
            "桃園市都市計畫地理資訊服務網可作地籍定位、使用分區、都市計畫案名、開發方式、計畫書圖佐證；"
            "實測大園區沙崙段坡堵小段 0001-0001 可查得航空城特定區、機場專用區、區段徵收方式開發。"
            "此來源只作都計/GIS 輔助佐證，不取代土地徵收清冊、地價補償清冊、抵價地/安置地分配清冊、電傳或謄本。"
        ),
        "luzhu_nankankan_old_new_landno_rule_20260604": (
            "桃園市蘆竹區南崁下段(0030)只可依桃園市地政局官方新舊地號對照表逐地號更新新地段/新地號；"
            "不可整段推論為南庄段或其他單一新段。未命中官方新舊表但公告現值仍查得到者，保留南崁下段。"
            "電傳可作佐證，但必須是同一個舊地段與同一個舊地號；附近地號只能作線索，不可直接寫入。"
        ),
        "section_lookup_guard_rule_20260604": (
            "地段查詢防呆：正式 DB 地段值保留官方完整格式，例如 南庄段(0881)。"
            "人工輸入或查詢可用去除括號段代碼後的地段查詢名，例如 南庄段；"
            "系統核對同地段時須優先使用縣市+地區+地段查詢名+小段+地號，若可取得官方段代碼則以官方段代碼為準。"
            "模糊/自然語言地段命中只可作查詢與候選提醒，不可單獨作為批次寫入依據。"
        ),
    }
    for key, value in rules.items():
        conn.execute(
            """
            INSERT INTO system_rules (key, value, updated_at)
            VALUES (?, ?, datetime('now', 'localtime'))
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value),
        )


def create_clean_master_hook_log(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS clean_master_hook_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hook_key TEXT NOT NULL,
            hook_order INTEGER NOT NULL,
            hook_version TEXT NOT NULL,
            hook_type TEXT NOT NULL,
            description TEXT NOT NULL,
            affected_rows INTEGER,
            details TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
        """
    )


def record_clean_master_hook(
    conn: sqlite3.Connection,
    hook_order: int,
    hook_key: str,
    hook_type: str,
    description: str,
    affected_rows: int | None = None,
    details: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO clean_master_hook_log
            (hook_key, hook_order, hook_version, hook_type, description, affected_rows, details)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            hook_key,
            hook_order,
            CLEAN_MASTER_HOOK_VERSION,
            hook_type,
            description,
            affected_rows,
            details,
        ),
    )


def run_pre_import_clean_master_hooks(conn: sqlite3.Connection, wb: Any) -> None:
    create_clean_master_hook_log(conn)
    record_clean_master_hook(
        conn,
        10,
        "hook_log_initialized",
        "system",
        "建立乾淨版 DB 掛勾執行紀錄表，讓每次重建可追蹤哪些新規則有跑過。",
    )

    create_system_rules(conn)
    record_clean_master_hook(
        conn,
        20,
        "system_rules_current_clean_rules",
        "rule",
        "寫入目前乾淨版規則：固定 24 欄、表頭名稱對應、人工/電傳權限、已售出實價追蹤、下拉、防呆、舊輸出冰封、航空城一期與 GIS 來源規則。",
        conn.execute("SELECT COUNT(*) FROM system_rules").fetchone()[0],
    )

    create_transcript_mode_schema(conn)
    record_clean_master_hook(
        conn,
        30,
        "transcript_evidence_layer",
        "schema",
        "建立電傳證據層；電傳資料進 transcript_evidence，不直接覆蓋 land_master 固定 24 欄。",
    )

    create_validation_reference_tables(conn, wb)
    reference_rows = conn.execute("SELECT COUNT(*) FROM ref_postal_codes").fetchone()[0]
    alias_rows = conn.execute("SELECT COUNT(*) FROM ref_postal_aliases").fetchone()[0]
    record_clean_master_hook(
        conn,
        40,
        "postal_city_district_validation_reference",
        "reference",
        "建立人工 Excel 防呆用縣市/地區/郵遞區號參考表；舊行政區別名只供地址辨識，不放進正式下拉。",
        reference_rows,
        f"ref_postal_codes={reference_rows}; ref_postal_aliases={alias_rows}",
    )


def record_source_import_hook(conn: sqlite3.Connection, inserted_rows: int) -> None:
    record_clean_master_hook(
        conn,
        50,
        "source_excel_clean_import",
        "import",
        "從原始大總表 A:AB、隱匿地址、退件區匯入；移除 helper/formula 欄，空白分區改未分類，空白欄28改備註，灰色列標已售出，隱匿/退件以系統備註分流。",
        inserted_rows,
    )


def run_post_import_clean_master_hooks(conn: sqlite3.Connection) -> None:
    apply_official_cadastral_fixes(conn)
    cadastral_fixes = conn.execute("SELECT COUNT(*) FROM cadastral_fix_log_20260604").fetchone()[0]
    deleted_empty = conn.execute("SELECT COUNT(*) FROM deleted_empty_land_no_20260604").fetchone()[0]
    deleted_blank = conn.execute("SELECT COUNT(*) FROM deleted_unclassified_blank_cadastral_20260604").fetchone()[0]
    record_clean_master_hook(
        conn,
        60,
        "official_cadastral_and_confirmed_cleanup",
        "data_fix",
        "套用已確認官方/電傳地籍修正與已確認刪除規則：官方段碼、隱匿地址可唯一補縣市、未分類可確認修正、空地號與 3 筆空白地籍刪除留存刪除紀錄。",
        cadastral_fixes + deleted_empty + deleted_blank,
        f"cadastral_fix_log={cadastral_fixes}; deleted_empty_land_no={deleted_empty}; deleted_blank_cadastral={deleted_blank}",
    )

    apply_luzhu_nankankan_old_new_landno(conn)
    nankankan_rows = conn.execute("SELECT COUNT(*) FROM nankankan_old_new_landno_log_20260604").fetchone()[0]
    apply_luzhu_nankankan_confirmed_duplicate_deletes(conn)
    nankankan_deleted = conn.execute("SELECT COUNT(*) FROM deleted_nankankan_duplicate_20260604").fetchone()[0]
    nankankan_unclassified_deleted = conn.execute("SELECT COUNT(*) FROM deleted_nankankan_unclassified_landnos_20260604").fetchone()[0]
    record_clean_master_hook(
        conn,
        65,
        "luzhu_nankankan_official_old_new_landno",
        "data_fix",
        "依桃園市地政局蘆竹區官方新舊地號對照表，逐地號更新未分類主表南崁下段(0030)命中列的新地段/新地號；另刪除老蕭確認的南崁下未分類三個地號剩餘列。",
        nankankan_rows + nankankan_deleted + nankankan_unclassified_deleted,
        f"old_new_matched={nankankan_rows}; duplicate_deleted={nankankan_deleted}; unclassified_landnos_deleted={nankankan_unclassified_deleted}; source=evidence/official/taoyuan_luzhu/05_蘆竹區新舊地號對照表.xlsx; no whole-section inference",
    )

    apply_airport_city_phase1_zone_rule(conn)
    airport_rows = conn.execute("SELECT COUNT(*) FROM airport_city_phase1_zone_log_20260604").fetchone()[0]
    record_clean_master_hook(
        conn,
        70,
        "airport_city_phase1_confirmed_zone",
        "classification",
        "套用老蕭確認的航空城一期已徵收分區：除三塊石小段與崁下小段保留待清冊確認，其餘確認舊段改為航空城一期已徵收；不建立舊新地號一對一關係。",
        airport_rows,
        "坡堵小段包含於本分區規則；GIS 只作輔助佐證。",
    )

    apply_nanzhuang_unclassified_sold_rule(conn)
    nanzhuang_sold_rows = conn.execute("SELECT COUNT(*) FROM marked_nanzhuang_unclassified_sold_20260604").fetchone()[0]
    record_clean_master_hook(
        conn,
        72,
        "nanzhuang_unclassified_sold",
        "sold_mark",
        "南庄段未分類列若同完整地籍已有主清冊資料但該地主不在主力列，補標已售出；後續地籍桶補正會補為捷運綠線。",
        nanzhuang_sold_rows,
        "桃園市蘆竹區南庄段(0881); same_land_exists_in_classified_main_without_same_owner",
    )

    apply_sankuaishi_main_zone_sold_rule(conn)
    sankuaishi_sold_rows = conn.execute("SELECT COUNT(*) FROM marked_sankuaishi_unclassified_sold_20260604").fetchone()[0]
    sankuaishi_same_seq_rows = conn.execute(
        "SELECT COUNT(*) FROM marked_sankuaishi_unclassified_sold_20260604 WHERE matched_same_seq_sold_rows > 0"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        75,
        "sankuaishi_main_zone_sold",
        "sold_mark",
        "依老蕭確認，三塊石未分類同地號同姓名命中主力區段徵收且主力區已售出者，標為已售出；同次序與非同次序均保留更新前紀錄。",
        sankuaishi_sold_rows,
        f"marked={sankuaishi_sold_rows}; same_sequence={sankuaishi_same_seq_rows}; non_same_sequence={sankuaishi_sold_rows - sankuaishi_same_seq_rows}",
    )

    apply_sankuaishi_unclassified_duplicate_merges(conn)
    sankuaishi_seq_dup_deleted = conn.execute(
        "SELECT COUNT(*) FROM deleted_sankuaishi_unclassified_same_owner_seq_duplicate_20260604"
    ).fetchone()[0]
    sankuaishi_owner_dup_deleted = conn.execute(
        "SELECT COUNT(*) FROM deleted_sankuaishi_unclassified_same_owner_duplicate_20260604"
    ).fetchone()[0]
    sankuaishi_status_dup_deleted = conn.execute(
        "SELECT COUNT(*) FROM deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        76,
        "sankuaishi_unclassified_duplicate_merges",
        "cleanup",
        "依老蕭確認，三塊石同完整地籍同姓名命中主力區時，只留主力區資料；地址隱匿/退件待查視同主力區狀態頁。",
        sankuaishi_seq_dup_deleted + sankuaishi_owner_dup_deleted + sankuaishi_status_dup_deleted,
        f"same_owner_seq_deleted={sankuaishi_seq_dup_deleted}; same_owner_deleted={sankuaishi_owner_dup_deleted}; including_status_pages_deleted={sankuaishi_status_dup_deleted}",
    )

    apply_sankuaishi_diff_owner_sold_marks(conn)
    sankuaishi_diff_owner_sold = conn.execute(
        "SELECT COUNT(*) FROM marked_sankuaishi_unclassified_diff_owner_sold_20260604"
    ).fetchone()[0]
    sankuaishi_status_diff_owner_sold = conn.execute(
        "SELECT COUNT(*) FROM moved_sankuaishi_unclassified_diff_owner_including_status_pages_sold_20260604"
    ).fetchone()[0]
    sankuaishi_second_pass_sold = conn.execute(
        "SELECT COUNT(*) FROM moved_sankuaishi_unclassified_second_pass_diff_owner_sold_20260604"
    ).fetchone()[0]
    sankuaishi_status_dup_after_diff_deleted = conn.execute(
        "SELECT COUNT(*) FROM deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        77,
        "sankuaishi_diff_owner_sold_marks",
        "sold_mark",
        "依老蕭確認，三塊石同完整地籍已有主力區資料但剩餘未分類為不同姓名時，視為舊人工資料多餘並標已售出；狀態頁同等處理。",
        sankuaishi_diff_owner_sold
        + sankuaishi_status_diff_owner_sold
        + sankuaishi_second_pass_sold
        + sankuaishi_status_dup_after_diff_deleted,
        f"plain_diff_owner_sold={sankuaishi_diff_owner_sold}; status_page_diff_owner_sold={sankuaishi_status_diff_owner_sold}; second_pass={sankuaishi_second_pass_sold}; status_duplicates_deleted_after_diff={sankuaishi_status_dup_after_diff_deleted}",
    )

    apply_sankuaishi_returned_mainzone_fill(conn)
    sankuaishi_returned_fill_rows = conn.execute(
        "SELECT COUNT(*) FROM updated_sankuaishi_returned_mainzone_fill_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        78,
        "sankuaishi_returned_mainzone_fill",
        "classification",
        "三塊石退件待查以全主力區比對，明確者補分區/位置/已售出或已徵收；保留系統備註=退件待查。",
        sankuaishi_returned_fill_rows,
        "sold_city2=13; airport1_expropriated=2; city2_not_sold=2",
    )

    apply_sankuaishi_returned_zone_position_fill(conn)
    sankuaishi_returned_zone_rows = conn.execute(
        "SELECT COUNT(*) FROM updated_sankuaishi_returned_zone_position_fill_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        79,
        "sankuaishi_returned_zone_position_fill",
        "classification",
        "三塊石本身即屬區段徵收/市府二期；退件待查剩餘列補分區/位置，保留退件待查與已售出原狀態。",
        sankuaishi_returned_zone_rows,
        "remaining_returned_sankuaishi_zone_position_only",
    )

    apply_confirmed_sankuaishi_exception_replay(conn)
    replay_sold_rows = conn.execute(
        "SELECT COUNT(*) FROM replayed_sankuaishi_confirmed_sold_exceptions_20260604"
    ).fetchone()[0]
    replay_deleted_rows = conn.execute(
        "SELECT COUNT(*) FROM replayed_sankuaishi_confirmed_delete_exceptions_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        80,
        "sankuaishi_confirmed_exception_replay",
        "data_fix",
        "重播正式 DB 已確認三塊石例外 id：補已售出與刪除狀態頁多餘列，避免用寬條件誤傷。",
        replay_sold_rows + replay_deleted_rows,
        f"sold_exceptions={replay_sold_rows}; delete_exceptions={replay_deleted_rows}",
    )

    apply_sankuaishi_government_owner_expropriated_rule(conn)
    sankuaishi_expropriated_rows = conn.execute(
        "SELECT COUNT(*) FROM updated_sankuaishi_government_owner_expropriated_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        81,
        "sankuaishi_government_owner_expropriated",
        "classification",
        "依 Foundi 免費估價所有權人清單，三塊石現所有權人已為中華民國或桃園市者，保留分區/位置為區段徵收/市府二期，並以系統備註標已徵收。",
        sankuaishi_expropriated_rows,
        "current_owner_government=中華民國_or_桃園市; view land_master_expropriated_human includes 系統備註 LIKE 已徵收",
    )

    apply_confirmed_geo_status_fill(conn)
    confirmed_geo_rows = conn.execute("SELECT COUNT(*) FROM updated_confirmed_geo_status_fill_20260604").fetchone()[0]
    record_clean_master_hook(
        conn,
        82,
        "confirmed_geo_status_fill",
        "classification",
        "依老蕭已確認地籍桶補正未分類資料分區/位置；保留原系統備註與已售出狀態。",
        confirmed_geo_rows,
        "市府二期、捷運綠線、台鐵紅線、中壢體育園區已徵收、實價備查；不靠舊輸出或聊天記憶。",
    )

    apply_global_unclassified_exact_duplicate_delete(conn)
    global_duplicate_deleted = conn.execute(
        "SELECT COUNT(*) FROM deleted_global_unclassified_exact_duplicate_20260604"
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        83,
        "global_unclassified_exact_duplicate_delete",
        "cleanup",
        "刪除完整地籍+同姓名+同登記次序已存在已分類列的未分類多餘列；刪除前資料完整保留。",
        global_duplicate_deleted,
        "same_full_cadastral_owner_sequence_exists_in_classified_main",
    )

    create_human_views(conn)
    view_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM sqlite_master
        WHERE type='view' AND name LIKE 'land_master%human'
        """
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        85,
        "human_work_views",
        "view",
        "建立人工作業視圖：主清冊、未分類、隱匿地址、退件區、已售出，全部隱藏內部 id；另建立地段查詢防呆視圖與已售出實價日期快取。",
        view_count,
    )

    create_update_triggers(conn)
    trigger_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM sqlite_master
        WHERE type='trigger' AND name LIKE 'trg_clean_master_%'
        """
    ).fetchone()[0]
    record_clean_master_hook(
        conn,
        90,
        "updated_date_auto_touch_triggers",
        "trigger",
        "建立更新日期自動掛勾：新增空白更新日期或未改更新日期的資料被更新時，自動寫入當日民國年月日。",
        trigger_count,
    )


def create_validation_reference_tables(conn: sqlite3.Connection, wb: Any) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS ref_postal_codes;
        DROP TABLE IF EXISTS ref_postal_aliases;
        CREATE TABLE ref_postal_codes (
            postal_code TEXT NOT NULL,
            city TEXT NOT NULL,
            city_norm TEXT NOT NULL,
            district TEXT NOT NULL,
            full_key TEXT NOT NULL,
            source TEXT NOT NULL,
            UNIQUE(city_norm, district)
        );
        CREATE TABLE ref_postal_aliases (
            old_postal_code TEXT NOT NULL,
            old_city TEXT NOT NULL,
            old_city_norm TEXT NOT NULL,
            old_district TEXT NOT NULL,
            old_full_key TEXT NOT NULL,
            postal_code TEXT NOT NULL,
            city TEXT NOT NULL,
            city_norm TEXT NOT NULL,
            district TEXT NOT NULL,
            full_key TEXT NOT NULL,
            source TEXT NOT NULL,
            UNIQUE(old_city_norm, old_district)
        );
        CREATE INDEX idx_ref_postal_city_district ON ref_postal_codes(city_norm, district);
        CREATE INDEX idx_ref_postal_full_key ON ref_postal_codes(full_key);
        CREATE INDEX idx_ref_postal_code ON ref_postal_codes(postal_code);
        CREATE INDEX idx_ref_postal_alias_old_full_key ON ref_postal_aliases(old_full_key);
        CREATE INDEX idx_ref_postal_alias_current ON ref_postal_aliases(city_norm, district);
        """
    )
    obsolete_aliases = {
        ("桃園縣", "中壢市"): ("桃園市", "中壢區"),
        ("桃園縣", "平鎮市"): ("桃園市", "平鎮區"),
        ("桃園縣", "龍潭鄉"): ("桃園市", "龍潭區"),
        ("桃園縣", "楊梅市"): ("桃園市", "楊梅區"),
        ("桃園縣", "新屋鄉"): ("桃園市", "新屋區"),
        ("桃園縣", "觀音鄉"): ("桃園市", "觀音區"),
        ("桃園縣", "桃園市"): ("桃園市", "桃園區"),
        ("桃園縣", "龜山鄉"): ("桃園市", "龜山區"),
        ("桃園縣", "八德市"): ("桃園市", "八德區"),
        ("桃園縣", "大溪鎮"): ("桃園市", "大溪區"),
        ("桃園縣", "復興鄉"): ("桃園市", "復興區"),
        ("桃園縣", "大園鄉"): ("桃園市", "大園區"),
        ("桃園縣", "蘆竹鄉"): ("桃園市", "蘆竹區"),
        ("苗栗縣", "頭份鎮"): ("苗栗縣", "頭份市"),
        ("彰化縣", "員林鎮"): ("彰化縣", "員林市"),
        ("南海島", "東沙群島"): ("高雄市", "東沙群島"),
        ("南海島", "南沙群島"): ("高雄市", "南沙群島"),
    }
    canonical_rows: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    alias_rows: list[tuple[str, str, str, str, str, str, str, str, str]] = []
    ws = wb["郵遞區號表2"]
    for row in ws.iter_rows(values_only=True):
        postal, city, district, full_key = (list(row) + ["", "", "", ""])[:4]
        postal_code = clean(postal)
        city_text = clean(city)
        district_text = clean(district)
        if not postal_code or not city_text or not district_text:
            continue
        current_city, current_district = obsolete_aliases.get(
            (city_text, district_text),
            (city_text, district_text),
        )
        if (city_text, district_text) in obsolete_aliases:
            alias_rows.append(
                (
                    postal_code,
                    city_text,
                    district_text,
                    clean(full_key) or city_text + district_text,
                    postal_code,
                    current_city,
                    current_district,
                    current_city + current_district,
                    "大總表可更新.xlsm/郵遞區號表2/舊行政區別名",
                )
            )
            continue
        canonical_rows[(norm_city(current_city), current_district)] = (
            postal_code,
            current_city,
            norm_city(current_city),
            current_district,
            clean(full_key) or current_city + current_district,
        )
    for postal_code, city_text, city_norm, district_text, full_key_text in canonical_rows.values():
        conn.execute(
            """
            INSERT OR REPLACE INTO ref_postal_codes
                (postal_code, city, city_norm, district, full_key, source)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                postal_code,
                city_text,
                city_norm,
                district_text,
                full_key_text,
                "大總表可更新.xlsm/郵遞區號表2",
            ),
        )
    for (
        old_postal,
        old_city,
        old_district,
        old_full_key,
        postal_code,
        city_text,
        district_text,
        full_key_text,
        source,
    ) in alias_rows:
        conn.execute(
            """
            INSERT OR REPLACE INTO ref_postal_aliases
                (old_postal_code, old_city, old_city_norm, old_district, old_full_key,
                 postal_code, city, city_norm, district, full_key, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                old_postal,
                old_city,
                norm_city(old_city),
                old_district,
                old_full_key,
                postal_code,
                city_text,
                norm_city(city_text),
                district_text,
                full_key_text,
                source,
            ),
        )


def apply_official_cadastral_fixes(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS cadastral_fix_log_20260604 (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          land_master_id INTEGER NOT NULL,
          fix_group TEXT NOT NULL,
          before_city TEXT,
          before_district TEXT,
          before_section TEXT,
          before_sub_section TEXT,
          after_city TEXT,
          after_district TEXT,
          after_section TEXT,
          after_sub_section TEXT,
          official_source TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '嘉義太保_東勢寮東勢', "縣市", "地區", "地段", "小段", '嘉義縣', '太保市', '東勢寮段(0742)', '東勢小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='東勢寮段東勢小段';
        UPDATE land_master SET "縣市"='嘉義縣', "地區"='太保市', "地段"='東勢寮段(0742)', "小段"='東勢小段'
        WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='東勢寮段東勢小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '嘉義太保_東勢寮', "縣市", "地區", "地段", "小段", '嘉義縣', '太保市', '東勢寮段(0740)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='東勢寮段';
        UPDATE land_master SET "縣市"='嘉義縣', "地區"='太保市', "地段"='東勢寮段(0740)', "小段"=''
        WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='東勢寮段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '嘉義太保_崙子頂崙頂', "縣市", "地區", "地段", "小段", '嘉義縣', '太保市', '崙子頂段(0756)', '崙頂小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='崙子頂段崙頂小段';
        UPDATE land_master SET "縣市"='嘉義縣', "地區"='太保市', "地段"='崙子頂段(0756)', "小段"='崙頂小段'
        WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='崙子頂段崙頂小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '嘉義太保_崙子頂', "縣市", "地區", "地段", "小段", '嘉義縣', '太保市', '崙子頂段(0754)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='崙子頂段';
        UPDATE land_master SET "縣市"='嘉義縣', "地區"='太保市', "地段"='崙子頂段(0754)', "小段"=''
        WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='崙子頂段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '嘉義太保_頂港子墘頂港', "縣市", "地區", "地段", "小段", '嘉義縣', '太保市', '頂港子墘段(0758)', '頂港小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='頂港子墘段頂港小段';
        UPDATE land_master SET "縣市"='嘉義縣', "地區"='太保市', "地段"='頂港子墘段(0758)', "小段"='頂港小段'
        WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='頂港子墘段頂港小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '嘉義太保_頂港子墘安仁', "縣市", "地區", "地段", "小段", '嘉義縣', '太保市', '頂港子墘段(0759)', '安仁小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='頂港子墘段安仁小段';
        UPDATE land_master SET "縣市"='嘉義縣', "地區"='太保市', "地段"='頂港子墘段(0759)', "小段"='安仁小段'
        WHERE "位置"='嘉義太保' AND "縣市"='桃園市' AND "地段"='頂港子墘段安仁小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '屏東高鐵_正安', "縣市", "地區", "地段", "小段", '屏東縣', '屏東市', '正安段(0163)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "位置"='屏東高鐵' AND "地段"='正安段';
        UPDATE land_master SET "縣市"='屏東縣', "地區"='屏東市', "地段"='正安段(0163)', "小段"=''
        WHERE "位置"='屏東高鐵' AND "地段"='正安段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '安置街廓_富華', "縣市", "地區", "地段", "小段", '桃園市', '蘆竹區', '富華段(0906)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "地段"='菓林里富華段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='蘆竹區', "地段"='富華段(0906)', "小段"=''
        WHERE "地段"='菓林里富華段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '安置街廓_青埔', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '青埔段(0901)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "地區"='大園區' AND "地段"='橫峰里青埔段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='青埔段(0901)', "小段"=''
        WHERE "地區"='大園區' AND "地段"='橫峰里青埔段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '安置街廓_大海', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '大海段(0896)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "地區"='大園區' AND "地段"='大海里大海段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='大海段(0896)', "小段"=''
        WHERE "地區"='大園區' AND "地段"='大海里大海段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '安置街廓_五結', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '五結段(0899)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "地區"='大園區' AND "地段"='五權里五結段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='五結段(0899)', "小段"=''
        WHERE "地區"='大園區' AND "地段"='五權里五結段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '建地_青昇', "縣市", "地區", "地段", "小段", '桃園市', '中壢區', '青昇段(0345)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='青升段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='中壢區', "地段"='青昇段(0345)', "小段"=''
        WHERE "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='青升段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '建地_青峰', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '青峰段(0815)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "縣市"='桃園市' AND "地區"='大園區' AND "地段"='青蜂段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='青峰段(0815)', "小段"=''
        WHERE "縣市"='桃園市' AND "地區"='大園區' AND "地段"='青蜂段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_八股', "縣市", "地區", "地段", "小段", '桃園市', '蘆竹區', '八股段(0830)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='八股段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='蘆竹區', "地段"='八股段(0830)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='八股段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_蘆興', "縣市", "地區", "地段", "小段", '桃園市', '蘆竹區', '蘆興段(0834)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='蘆興段(0834)';
        UPDATE land_master SET "縣市"='桃園市', "地區"='蘆竹區', "地段"='蘆興段(0834)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='蘆興段(0834)';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_南庄', "縣市", "地區", "地段", "小段", '桃園市', '蘆竹區', '南庄段(0881)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='南庄段(0881)';
        UPDATE land_master SET "縣市"='桃園市', "地區"='蘆竹區', "地段"='南庄段(0881)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='南庄段(0881)';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_富興', "縣市", "地區", "地段", "小段", '桃園市', '蘆竹區', '富興段(0828)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='富興段(0828)';
        UPDATE land_master SET "縣市"='桃園市', "地區"='蘆竹區', "地段"='富興段(0828)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='蘆竹區' AND "地段"='富興段(0828)';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_豐田', "縣市", "地區", "地段", "小段", '桃園市', '八德區', '豐田段(1022)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='八德區' AND "地段"='豐田段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='八德區', "地段"='豐田段(1022)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='八德區' AND "地段"='豐田段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_國際', "縣市", "地區", "地段", "小段", '桃園市', '桃園區', '國際段(1417)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='桃園區' AND "地段"='國際段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='桃園區', "地段"='國際段(1417)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='桃園區' AND "地段"='國際段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_補縣市_竹圍三塊石', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '竹圍段(0074)', '三塊石小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='大園區' AND "地段"='竹圍段' AND "小段"='三塊石小段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='竹圍段(0074)', "小段"='三塊石小段'
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='' AND "地區"='大園區' AND "地段"='竹圍段' AND "小段"='三塊石小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '隱匿地址_內興清小段', "縣市", "地區", "地段", "小段", '桃園市', '蘆竹區', '內興段(0831)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "系統備註"='地址隱匿待查' AND "縣市"='桃園市' AND "地區"='蘆竹區' AND "地段"='內興段' AND "小段"='四股小段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='蘆竹區', "地段"='內興段(0831)', "小段"=''
        WHERE "系統備註"='地址隱匿待查' AND "縣市"='桃園市' AND "地區"='蘆竹區' AND "地段"='內興段' AND "小段"='四股小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '電傳確認_六和', "縣市", "地區", "地段", "小段", '桃園市', '中壢區', '六和段(0379)', '', 'downloaded transcript 20240628 / land_section_codes.csv'
        FROM land_master WHERE "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='六合段' AND "地號" IN ('0002-0000地號', '0003-0000地號');
        UPDATE land_master SET "縣市"='桃園市', "地區"='中壢區', "地段"='六和段(0379)', "小段"=''
        WHERE "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='六合段' AND "地號" IN ('0002-0000地號', '0003-0000地號');

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '電傳確認_中壢埔頂', "縣市", "地區", "地段", "小段", '桃園市', '中壢區', '中壢埔頂段(0211)', '', 'downloaded transcript 20220119 / land_section_codes.csv'
        FROM land_master WHERE "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='中壢普頂段' AND "地號" IN ('1387-0000地號', '1384-0000地號');
        UPDATE land_master SET "縣市"='桃園市', "地區"='中壢區', "地段"='中壢埔頂段(0211)', "小段"=''
        WHERE "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='中壢普頂段' AND "地號" IN ('1387-0000地號', '1384-0000地號');

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '電傳確認_草湳坡埔心', "縣市", "地區", "地段", "小段", '桃園市', '楊梅區', '草湳坡段(0601)', '埔心小段', 'downloaded transcript 20240625 / land_section_codes.csv'
        FROM land_master WHERE "縣市"='桃園市' AND "地區"='楊梅區' AND "地段"='草湳坡段' AND "地號"='0052-0007地號';
        UPDATE land_master SET "縣市"='桃園市', "地區"='楊梅區', "地段"='草湳坡段(0601)', "小段"='埔心小段'
        WHERE "縣市"='桃園市' AND "地區"='楊梅區' AND "地段"='草湳坡段' AND "地號"='0052-0007地號';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '電傳確認_竹圍拔子林', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '竹圍段(0076)', '拔子林小段', 'downloaded transcript 20250120 / land_section_codes.csv'
        FROM land_master WHERE "縣市"='桃園市' AND "地區"='大園區' AND "地段"='竹圍段' AND "地號"='0372-0000地號';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='竹圍段(0076)', "小段"='拔子林小段'
        WHERE "縣市"='桃園市' AND "地區"='大園區' AND "地段"='竹圍段' AND "地號"='0372-0000地號';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_有恒', "縣市", "地區", "地段", "小段", '桃園市', '桃園區', '有恒段(0189)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='桃園區' AND "地段"='有桓段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='桃園區', "地段"='有恒段(0189)', "小段"=''
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='桃園區' AND "地段"='有桓段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_臺北港', "縣市", "地區", "地段", "小段", '新北市', '八里區', '臺北港段(1321)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='新北市' AND "地區"='八里區' AND "地段"='台北港段';
        UPDATE land_master SET "縣市"='新北市', "地區"='八里區', "地段"='臺北港段(1321)', "小段"=''
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='新北市' AND "地區"='八里區' AND "地段"='台北港段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_中路一', "縣市", "地區", "地段", "小段", '桃園市', '桃園區', '中路一段(1436)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='高雄市' AND "地區"='桃園區' AND "地段"='中路一段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='桃園區', "地段"='中路一段(1436)', "小段"=''
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='高雄市' AND "地區"='桃園區' AND "地段"='中路一段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_大牛欄後湖', "縣市", "地區", "地段", "小段", '桃園市', '新屋區', '大牛欄段(0654)', '後湖小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='新屋區' AND "地段"='大牛欗段' AND "小段"='後湖小段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='新屋區', "地段"='大牛欄段(0654)', "小段"='後湖小段'
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='新屋區' AND "地段"='大牛欗段' AND "小段"='後湖小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_大牛欄大牛欄', "縣市", "地區", "地段", "小段", '桃園市', '新屋區', '大牛欄段(0652)', '大牛欄小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='新屋區' AND "地段"='大牛欗段' AND ("小段"='大牛欗小段' OR ("小段"='' AND "地號" IN ('0612-0000地號','0613-0000地號')));
        UPDATE land_master SET "縣市"='桃園市', "地區"='新屋區', "地段"='大牛欄段(0652)', "小段"='大牛欄小段'
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='新屋區' AND "地段"='大牛欗段' AND ("小段"='大牛欗小段' OR ("小段"='' AND "地號" IN ('0612-0000地號','0613-0000地號')));

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_五股坑壟砼坑', "縣市", "地區", "地段", "小段", '新北市', '五股區', '五股坑段(0353)', '壟砼坑小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='新北市' AND "地區"='五股區' AND "地段"='五股坑段' AND "小段"='壟鈎坑小段';
        UPDATE land_master SET "縣市"='新北市', "地區"='五股區', "地段"='五股坑段(0353)', "小段"='壟砼坑小段'
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='新北市' AND "地區"='五股區' AND "地段"='五股坑段' AND "小段"='壟鈎坑小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_大坡三角堀', "縣市", "地區", "地段", "小段", '桃園市', '新屋區', '大坡段(0641)', '三角堀小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='新屋區' AND "地段"='大坡段' AND "小段"='三角崛小段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='新屋區', "地段"='大坡段(0641)', "小段"='三角堀小段'
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='新屋區' AND "地段"='大坡段' AND "小段"='三角崛小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_大溪南興', "縣市", "地區", "地段", "小段", '桃園市', '大溪區', '南興段(0585)', '', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='大溪區' AND "地段"='南興段' AND "小段"='南興小段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大溪區', "地段"='南興段(0585)', "小段"=''
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='大溪區' AND "地段"='南興段' AND "小段"='南興小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_雙溪口溪洲子', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '雙溪口段(0065)', '溪洲子小段', 'land_section_codes.csv 內政部地政司'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='大園區' AND "地段"='雙溪口段' AND "小段"='溪州子小段';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='雙溪口段(0065)', "小段"='溪洲子小段'
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='大園區' AND "地段"='雙溪口段' AND "小段"='溪州子小段';

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_中壢埔頂', "縣市", "地區", "地段", "小段", '桃園市', '中壢區', '中壢埔頂段(0211)', '', 'downloaded transcript / land_section_codes.csv'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='埔頂段' AND "地號" IN ('0939-0022地號','0939-0021地號','1737-0000地號');
        UPDATE land_master SET "縣市"='桃園市', "地區"='中壢區', "地段"='中壢埔頂段(0211)', "小段"=''
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='中壢區' AND "地段"='埔頂段' AND "地號" IN ('0939-0022地號','0939-0021地號','1737-0000地號');

        INSERT INTO cadastral_fix_log_20260604
        (land_master_id, fix_group, before_city, before_district, before_section, before_sub_section, after_city, after_district, after_section, after_sub_section, official_source)
        SELECT id, '未分類_大園國際', "縣市", "地區", "地段", "小段", '桃園市', '大園區', '國際段(0862)', '', 'downloaded transcript / land_section_codes.csv'
        FROM land_master WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='' AND "地段"='國際段' AND "地號"='0363-0001地號';
        UPDATE land_master SET "縣市"='桃園市', "地區"='大園區', "地段"='國際段(0862)', "小段"=''
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND "縣市"='桃園市' AND "地區"='' AND "地段"='國際段' AND "地號"='0363-0001地號';

        CREATE TABLE IF NOT EXISTS deleted_empty_land_no_20260604 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_master_id INTEGER NOT NULL,
            deleted_reason TEXT NOT NULL,
            row_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO deleted_empty_land_no_20260604 (land_master_id, deleted_reason, row_json)
        SELECT
            id,
            '未分類主表空地號：地號空白或0000-0000地號，老蕭確認可刪除',
            json_object(
                'id', id, '更新日期', "更新日期", '分區', "分區", '位置', "位置",
                '縣市', "縣市", '地區', "地區", '地段', "地段", '小段', "小段", '地號', "地號",
                '所有權人', "所有權人", '統一編號', "統一編號", '系統備註', "系統備註"
            )
        FROM land_master
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND (COALESCE("地號",'')='' OR "地號"='0000-0000地號');
        DELETE FROM land_master
        WHERE "分區"='未分類' AND COALESCE("系統備註",'')='' AND (COALESCE("地號",'')='' OR "地號"='0000-0000地號');

        CREATE TABLE IF NOT EXISTS deleted_unclassified_blank_cadastral_20260604 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_master_id INTEGER NOT NULL,
            deleted_reason TEXT NOT NULL,
            row_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO deleted_unclassified_blank_cadastral_20260604 (land_master_id, deleted_reason, row_json)
        SELECT
            id,
            '未分類主表地區/地段空白且無法定位，老蕭確認可刪除',
            json_object(
                'id', id, '更新日期', "更新日期", '分區', "分區", '位置', "位置",
                '縣市', "縣市", '地區', "地區", '地段', "地段", '小段', "小段", '地號', "地號",
                '公告現值', "公告現值", '登記原因', "登記原因", '所有權人', "所有權人",
                '統一編號', "統一編號", '住址', "住址", '系統備註', "系統備註"
            )
        FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND COALESCE("地區",'')=''
          AND COALESCE("地段",'')=''
          AND COALESCE("地號",'')<>''
          AND "地號"<>'0000-0000地號';
        DELETE FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND COALESCE("地區",'')=''
          AND COALESCE("地段",'')=''
          AND COALESCE("地號",'')<>''
          AND "地號"<>'0000-0000地號';
        """
    )


def normalize_land_no8(value: Any) -> str:
    land_no = normalize_land_no(clean(value))
    if not land_no:
        return ""
    main, sub = land_no.split("-", 1)
    return f"{main}{sub}"


def apply_luzhu_nankankan_old_new_landno(conn: sqlite3.Connection) -> None:
    if not LUZHU_OLD_NEW_XLSX.exists():
        raise FileNotFoundError(f"missing official old/new land-number file: {LUZHU_OLD_NEW_XLSX}")

    wb = load_workbook(LUZHU_OLD_NEW_XLSX, read_only=True, data_only=True)
    ws = wb.active
    mapping: dict[str, dict[str, str]] = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        district_code, district, new_code, new_section, new_land_no, old_code, old_section, old_land_no = row
        old_code_text = clean(old_code).zfill(4)
        old_section_text = clean(old_section)
        if old_code_text != "0030" and old_section_text != "南崁下段":
            continue
        old_land_no8 = normalize_land_no8(old_land_no)
        if not old_land_no8:
            continue
        mapping[old_land_no8] = {
            "old_section_code": old_code_text,
            "old_section": old_section_text,
            "old_land_no8": old_land_no8,
            "new_section_code": clean(new_code).zfill(4),
            "new_section": clean(new_section),
            "new_land_no8": normalize_land_no8(new_land_no),
        }

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nankankan_old_new_landno_log_20260604 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_master_id INTEGER NOT NULL,
            before_city TEXT,
            before_district TEXT,
            before_section TEXT,
            before_sub_section TEXT,
            before_land_no TEXT,
            after_city TEXT,
            after_district TEXT,
            after_section TEXT,
            after_sub_section TEXT,
            after_land_no TEXT,
            official_old_section_code TEXT,
            official_old_section TEXT,
            official_old_land_no8 TEXT,
            official_new_section_code TEXT,
            official_new_section TEXT,
            official_new_land_no8 TEXT,
            source_file TEXT NOT NULL,
            source_url TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )

    rows = conn.execute(
        """
        SELECT id, "縣市", "地區", "地段", "小段", "地號"
        FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND "地區"='蘆竹區'
          AND "地段"='南崁下段(0030)'
        """
    ).fetchall()
    for row in rows:
        land_no8 = normalize_land_no8(row["地號"])
        official = mapping.get(land_no8)
        if not official:
            continue
        after_section = display_section(official["new_section"], official["new_section_code"])
        after_land_no = f"{normalize_land_no(official['new_land_no8'])}地號"
        conn.execute(
            """
            INSERT INTO nankankan_old_new_landno_log_20260604
            (land_master_id, before_city, before_district, before_section, before_sub_section, before_land_no,
             after_city, after_district, after_section, after_sub_section, after_land_no,
             official_old_section_code, official_old_section, official_old_land_no8,
             official_new_section_code, official_new_section, official_new_land_no8, source_file, source_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["縣市"],
                row["地區"],
                row["地段"],
                row["小段"],
                row["地號"],
                "桃園市",
                "蘆竹區",
                after_section,
                "",
                after_land_no,
                official["old_section_code"],
                official["old_section"],
                official["old_land_no8"],
                official["new_section_code"],
                official["new_section"],
                official["new_land_no8"],
                str(LUZHU_OLD_NEW_XLSX),
                LUZHU_OLD_NEW_SOURCE_URL,
            ),
        )
        conn.execute(
            """
            UPDATE land_master
            SET "縣市"='桃園市', "地區"='蘆竹區', "地段"=?, "小段"='', "地號"=?
            WHERE id=?
            """,
            (after_section, after_land_no, row["id"]),
        )


def apply_luzhu_nankankan_confirmed_duplicate_deletes(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS deleted_nankankan_duplicate_20260604 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_master_id INTEGER NOT NULL,
            deleted_reason TEXT NOT NULL,
            matched_existing_ids TEXT NOT NULL,
            row_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        INSERT INTO deleted_nankankan_duplicate_20260604
        (land_master_id, deleted_reason, matched_existing_ids, row_json)
        SELECT
            id,
            '南崁下段0586-0018未分類重複列；同地主同地號已存在區段徵收/捷運綠線版本，老蕭確認刪除未分類重複三筆',
            '5268,5270,5990',
            json_object(
                'id', id, '更新日期', "更新日期", '分區', "分區", '位置', "位置",
                '縣市', "縣市", '地區', "地區", '地段', "地段", '小段', "小段", '地號', "地號",
                '所有權人', "所有權人", '統一編號', "統一編號", '郵遞區號', "郵遞區號",
                '住址', "住址", '系統備註', "系統備註"
            )
        FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND "地區"='蘆竹區'
          AND "地段"='南崁下段(0030)'
          AND "地號"='0586-0018地號'
          AND "所有權人" IN ('林月禎', '林月純', '朱文生')
        """
    )
    conn.execute(
        """
        DELETE FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND "地區"='蘆竹區'
          AND "地段"='南崁下段(0030)'
          AND "地號"='0586-0018地號'
          AND "所有權人" IN ('林月禎', '林月純', '朱文生')
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS deleted_nankankan_unclassified_landnos_20260604 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_master_id INTEGER NOT NULL,
            deleted_reason TEXT NOT NULL,
            row_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        INSERT INTO deleted_nankankan_unclassified_landnos_20260604
        (land_master_id, deleted_reason, row_json)
        SELECT
            id,
            '南崁下段未分類三個待查地號清理：0572-0032、0586-0018、0704-0013；老蕭確認刪除未分類列，已分類捷運綠線列不動',
            json_object(
                'id', id, '更新日期', "更新日期", '分區', "分區", '位置', "位置",
                '縣市', "縣市", '地區', "地區", '地段', "地段", '小段', "小段", '地號', "地號",
                '所有權人', "所有權人", '統一編號', "統一編號", '郵遞區號', "郵遞區號",
                '住址', "住址", '系統備註', "系統備註"
            )
        FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND "地區"='蘆竹區'
          AND "地段"='南崁下段(0030)'
          AND "地號" IN ('0572-0032地號', '0704-0013地號')
        """
    )
    conn.execute(
        """
        DELETE FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND "縣市"='桃園市'
          AND "地區"='蘆竹區'
          AND "地段"='南崁下段(0030)'
          AND "地號" IN ('0572-0032地號', '0704-0013地號')
        """
    )


def apply_airport_city_phase1_zone_rule(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS airport_city_phase1_zone_log_20260604 AS
        SELECT *, '航空城一期已徵收' AS new_zone, datetime('now','localtime') AS logged_at
        FROM land_master
        WHERE 0;

        INSERT INTO airport_city_phase1_zone_log_20260604
        SELECT *, '航空城一期已徵收' AS new_zone, datetime('now','localtime') AS logged_at
        FROM land_master
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND (
            (
              "縣市"='桃園市' AND "地區"='大園區'
              AND (
                "地段" LIKE '%竹圍段%' OR "地段" LIKE '%沙崙段%' OR
                "地段" LIKE '%埔心段%' OR "地段" LIKE '%五塊厝段%' OR
                "地段" LIKE '%圳股頭段%' OR "地段" LIKE '%橫山段%' OR
                "地段" LIKE '%大牛稠段%'
              )
              AND COALESCE("小段",'') NOT LIKE '%三塊石%'
              AND COALESCE("小段",'') NOT LIKE '%崁下%'
            )
            OR
            (
              "縣市"='桃園市' AND "地區"='蘆竹區'
              AND (
                "地段" LIKE '%新庄子段%' OR
                ("地段" LIKE '%坑子口段%' AND "小段" LIKE '%頭前%') OR
                "地段" LIKE '%大竹圍段%'
              )
            )
          );

        UPDATE land_master
        SET "分區"='航空城一期已徵收'
        WHERE "分區"='未分類'
          AND COALESCE("系統備註",'')=''
          AND (
            (
              "縣市"='桃園市' AND "地區"='大園區'
              AND (
                "地段" LIKE '%竹圍段%' OR "地段" LIKE '%沙崙段%' OR
                "地段" LIKE '%埔心段%' OR "地段" LIKE '%五塊厝段%' OR
                "地段" LIKE '%圳股頭段%' OR "地段" LIKE '%橫山段%' OR
                "地段" LIKE '%大牛稠段%'
              )
              AND COALESCE("小段",'') NOT LIKE '%三塊石%'
              AND COALESCE("小段",'') NOT LIKE '%崁下%'
            )
            OR
            (
              "縣市"='桃園市' AND "地區"='蘆竹區'
              AND (
                "地段" LIKE '%新庄子段%' OR
                ("地段" LIKE '%坑子口段%' AND "小段" LIKE '%頭前%') OR
                "地段" LIKE '%大竹圍段%'
              )
            )
          );
        """
    )


def apply_sankuaishi_main_zone_sold_rule(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS marked_sankuaishi_unclassified_sold_20260604;
        CREATE TABLE marked_sankuaishi_unclassified_sold_20260604 AS
        SELECT
          lm.*,
          '' AS logged_at,
          '' AS mark_reason,
          0 AS matched_main_sold_rows,
          0 AS matched_same_seq_sold_rows
        FROM land_master lm
        WHERE 0;

        INSERT INTO marked_sankuaishi_unclassified_sold_20260604 (
          id, "更新日期", "分區", "位置", "縣市", "地區", "地段", "小段", "地號", "公告現值",
          "登記次序", "登記日期", "登記原因", "發生日期", "所有權人", "統一編號", "郵遞區號", "住址",
          "分母", "分子", "土地總坪數", "權利範圍", "備註", "系統備註", "已售出",
          logged_at, mark_reason, matched_main_sold_rows, matched_same_seq_sold_rows
        )
        SELECT
          u.id, u."更新日期", u."分區", u."位置", u."縣市", u."地區", u."地段", u."小段", u."地號", u."公告現值",
          u."登記次序", u."登記日期", u."登記原因", u."發生日期", u."所有權人", u."統一編號", u."郵遞區號", u."住址",
          u."分母", u."分子", u."土地總坪數", u."權利範圍", u."備註", u."系統備註", u."已售出",
          datetime('now', 'localtime') AS logged_at,
          CASE
            WHEN EXISTS (
              SELECT 1
              FROM land_master m
              WHERE m."縣市" = '桃園市'
                AND m."地區" = '大園區'
                AND m."地段" = '竹圍段(0074)'
                AND m."小段" = '三塊石小段'
                AND m."分區" = '區段徵收'
                AND COALESCE(m."系統備註", '') = ''
                AND m."地號" = u."地號"
                AND m."所有權人" = u."所有權人"
                AND COALESCE(m."登記次序", '') = COALESCE(u."登記次序", '')
                AND COALESCE(m."已售出", '') = '是'
            ) THEN '同地號同姓名同登記次序，主力區已售出=是，依老蕭2026-06-04規則標售出'
            ELSE '同地號同姓名，主力區已售出=是，依老蕭2026-06-04規則以主力區為主標售出'
          END AS mark_reason,
          (
            SELECT COUNT(*)
            FROM land_master m
            WHERE m."縣市" = '桃園市'
              AND m."地區" = '大園區'
              AND m."地段" = '竹圍段(0074)'
              AND m."小段" = '三塊石小段'
              AND m."分區" = '區段徵收'
              AND COALESCE(m."系統備註", '') = ''
              AND m."地號" = u."地號"
              AND m."所有權人" = u."所有權人"
              AND COALESCE(m."已售出", '') = '是'
          ) AS matched_main_sold_rows,
          (
            SELECT COUNT(*)
            FROM land_master m
            WHERE m."縣市" = '桃園市'
              AND m."地區" = '大園區'
              AND m."地段" = '竹圍段(0074)'
              AND m."小段" = '三塊石小段'
              AND m."分區" = '區段徵收'
              AND COALESCE(m."系統備註", '') = ''
              AND m."地號" = u."地號"
              AND m."所有權人" = u."所有權人"
              AND COALESCE(m."登記次序", '') = COALESCE(u."登記次序", '')
              AND COALESCE(m."已售出", '') = '是'
          ) AS matched_same_seq_sold_rows
        FROM land_master u
        WHERE u."縣市" = '桃園市'
          AND u."地區" = '大園區'
          AND u."地段" = '竹圍段(0074)'
          AND u."小段" = '三塊石小段'
          AND u."分區" = '未分類'
          AND COALESCE(u."系統備註", '') = ''
          AND COALESCE(u."已售出", '') <> '是'
        AND EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m."縣市" = '桃園市'
              AND m."地區" = '大園區'
              AND m."地段" = '竹圍段(0074)'
              AND m."小段" = '三塊石小段'
              AND m."分區" = '區段徵收'
              AND COALESCE(m."系統備註", '') = ''
              AND m."地號" = u."地號"
              AND m."所有權人" = u."所有權人"
              AND COALESCE(m."已售出", '') = '是'
          );

        UPDATE land_master
        SET
          "已售出" = '是',
          "更新日期" = printf('%03d%s', CAST(strftime('%Y','now','localtime') AS INTEGER) - 1911, strftime('%m%d','now','localtime'))
        WHERE id IN (SELECT id FROM marked_sankuaishi_unclassified_sold_20260604);
        """
    )


def apply_nanzhuang_unclassified_sold_rule(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS marked_nanzhuang_unclassified_sold_20260604;
        CREATE TABLE marked_nanzhuang_unclassified_sold_20260604 AS
        SELECT
          u.*,
          datetime('now','localtime') AS marked_at,
          '南庄段同地號已在主清冊，但主清冊同地號沒有此地主；補標已售出' AS mark_reason
        FROM land_master u
        WHERE u."縣市"='桃園市'
          AND u."地區"='蘆竹區'
          AND u."地段"='南庄段(0881)'
          AND COALESCE(u."小段",'')=''
          AND u."分區"='未分類'
          AND COALESCE(u."系統備註",'')=''
          AND COALESCE(u."已售出",'')<>'是'
          AND EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND COALESCE(m."小段",'')=COALESCE(u."小段",'')
              AND m."地號"=u."地號"
              AND COALESCE(m."分區",'')<>'未分類'
          )
          AND NOT EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND COALESCE(m."小段",'')=COALESCE(u."小段",'')
              AND m."地號"=u."地號"
              AND m."所有權人"=u."所有權人"
              AND COALESCE(m."分區",'')<>'未分類'
          );

        UPDATE land_master
        SET "已售出"='是'
        WHERE id IN (SELECT id FROM marked_nanzhuang_unclassified_sold_20260604);
        """
    )


def apply_sankuaishi_unclassified_duplicate_merges(conn: sqlite3.Connection) -> None:
    base_snapshot_sql = """
        SELECT
          u.*,
          datetime('now','localtime') AS deleted_at,
          {reason_sql} AS delete_reason,
          {matched_main_rows_sql} AS matched_main_rows,
          {matched_main_sold_rows_sql} AS matched_main_sold_rows
        FROM land_master u
        WHERE u."縣市"='桃園市'
          AND u."地區"='大園區'
          AND u."地段"='竹圍段(0074)'
          AND u."小段"='三塊石小段'
          AND u."分區"='未分類'
          {target_note_filter}
          AND EXISTS ({exists_sql})
    """
    same_seq_exists = """
        SELECT 1
        FROM land_master m
        WHERE m.id <> u.id
          AND m."縣市"='桃園市'
          AND m."地區"='大園區'
          AND m."地段"='竹圍段(0074)'
          AND m."小段"='三塊石小段'
          AND m."分區"='區段徵收'
          AND COALESCE(m."系統備註",'')=''
          AND m."地號"=u."地號"
          AND m."所有權人"=u."所有權人"
          AND COALESCE(m."登記次序",'')=COALESCE(u."登記次序",'')
    """
    same_owner_exists = """
        SELECT 1
        FROM land_master m
        WHERE m.id <> u.id
          AND m."縣市"='桃園市'
          AND m."地區"='大園區'
          AND m."地段"='竹圍段(0074)'
          AND m."小段"='三塊石小段'
          AND m."分區"='區段徵收'
          AND COALESCE(m."系統備註",'')=''
          AND m."地號"=u."地號"
          AND m."所有權人"=u."所有權人"
    """
    status_owner_exists = """
        SELECT 1
        FROM land_master m
        WHERE m.id <> u.id
          AND m."縣市"='桃園市'
          AND m."地區"='大園區'
          AND m."地段"='竹圍段(0074)'
          AND m."小段"='三塊石小段'
          AND m."地號"=u."地號"
          AND m."所有權人"=u."所有權人"
          AND (
            COALESCE(m."分區",'') <> '未分類'
            OR COALESCE(m."系統備註",'') IN ('地址隱匿待查', '退件待查')
          )
    """
    main_rows_count = """
        (
          SELECT COUNT(*)
          FROM land_master m
          WHERE m.id <> u.id
            AND m."縣市"='桃園市'
            AND m."地區"='大園區'
            AND m."地段"='竹圍段(0074)'
            AND m."小段"='三塊石小段'
            AND m."地號"=u."地號"
            AND m."所有權人"=u."所有權人"
            AND COALESCE(m."分區",'') <> '未分類'
        )
    """
    main_sold_count = """
        (
          SELECT COUNT(*)
          FROM land_master m
          WHERE m.id <> u.id
            AND m."縣市"='桃園市'
            AND m."地區"='大園區'
            AND m."地段"='竹圍段(0074)'
            AND m."小段"='三塊石小段'
            AND m."地號"=u."地號"
            AND m."所有權人"=u."所有權人"
            AND COALESCE(m."分區",'') <> '未分類'
            AND COALESCE(m."已售出",'')='是'
        )
    """

    def create_and_delete(table: str, select_sql: str) -> None:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.execute(f"CREATE TABLE {table} AS {select_sql}")
        conn.execute(f"DELETE FROM land_master WHERE id IN (SELECT id FROM {table})")

    create_and_delete(
        "deleted_sankuaishi_unclassified_same_owner_seq_duplicate_20260604",
        base_snapshot_sql.format(
            reason_sql="'三塊石未分類同地號同姓名同登記次序已命中主力區段徵收；依老蕭2026-06-04確認，只留主力區一筆，刪除未分類人工重複資料'",
            matched_main_rows_sql=main_rows_count,
            matched_main_sold_rows_sql=main_sold_count,
            target_note_filter="AND COALESCE(u.\"系統備註\",'')=''",
            exists_sql=same_seq_exists,
        ),
    )
    create_and_delete(
        "deleted_sankuaishi_unclassified_same_owner_duplicate_20260604",
        base_snapshot_sql.format(
            reason_sql="'三塊石未分類同地號同姓名已命中主力區段徵收；依老蕭2026-06-04確認，以主力區為主，只留主力區，刪除未分類人工重複資料'",
            matched_main_rows_sql=main_rows_count,
            matched_main_sold_rows_sql=main_sold_count,
            target_note_filter="AND COALESCE(u.\"系統備註\",'')=''",
            exists_sql=same_owner_exists,
        ),
    )
    conn.execute("DROP TABLE IF EXISTS deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604")
    conn.execute(
        """
        CREATE TABLE deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604 AS
        SELECT
          u.*,
          datetime('now','localtime') AS deleted_at,
          '三塊石未分類同地號同姓名命中主力區資料；地址隱匿/退件待查視同主力區分頁，依老蕭2026-06-04確認刪除未分類重複資料' AS delete_reason,
          0 AS matched_main_like_rows
        FROM land_master u
        WHERE 0
        """
    )


def apply_sankuaishi_diff_owner_sold_marks(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS marked_sankuaishi_unclassified_diff_owner_sold_20260604;
        CREATE TABLE marked_sankuaishi_unclassified_diff_owner_sold_20260604 AS
        SELECT
          u.*,
          datetime('now','localtime') AS marked_at,
          '三塊石未分類同完整地籍已有主力區資料但不同姓名；依老蕭確認視為舊人工資料多餘並標已售出' AS mark_reason,
          (
            SELECT COUNT(*)
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND m."分區"='區段徵收'
              AND COALESCE(m."系統備註",'')=''
          ) AS matched_main_land_rows,
          (
            SELECT group_concat(DISTINCT m."所有權人")
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND m."分區"='區段徵收'
              AND COALESCE(m."系統備註",'')=''
          ) AS matched_main_owner_names
        FROM land_master u
        WHERE u."縣市"='桃園市'
          AND u."地區"='大園區'
          AND u."地段"='竹圍段(0074)'
          AND u."小段"='三塊石小段'
          AND u."分區"='未分類'
          AND COALESCE(u."系統備註",'')=''
          AND COALESCE(u."已售出",'')<>'是'
          AND EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND m."分區"='區段徵收'
              AND COALESCE(m."系統備註",'')=''
          );

        UPDATE land_master
        SET "分區"='區段徵收',
            "位置"='市府二期',
            "已售出"='是'
        WHERE id IN (SELECT id FROM marked_sankuaishi_unclassified_diff_owner_sold_20260604);

        DROP TABLE IF EXISTS deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604;
        CREATE TABLE deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604 AS
        SELECT
          u.*,
          datetime('now','localtime') AS deleted_at,
          '三塊石未分類同地號同姓名命中主力區資料；地址隱匿/退件待查視同主力區分頁，依老蕭2026-06-04確認刪除未分類重複資料' AS delete_reason,
          (
            SELECT COUNT(*)
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND m."所有權人"=u."所有權人"
              AND (
                COALESCE(m."分區",'') <> '未分類'
                OR COALESCE(m."系統備註",'') IN ('地址隱匿待查', '退件待查')
              )
          ) AS matched_main_like_rows
        FROM land_master u
        WHERE u."縣市"='桃園市'
          AND u."地區"='大園區'
          AND u."地段"='竹圍段(0074)'
          AND u."小段"='三塊石小段'
          AND u."分區"='未分類'
          AND (
            COALESCE(u."系統備註",'') <> ''
            OR NOT EXISTS (
              SELECT 1
              FROM land_master s
              WHERE s.id <> u.id
                AND s."縣市"=u."縣市"
                AND s."地區"=u."地區"
                AND s."地段"=u."地段"
                AND s."小段"=u."小段"
                AND s."地號"=u."地號"
                AND s."所有權人"=u."所有權人"
                AND s."分區"='未分類'
                AND COALESCE(s."系統備註",'') IN ('地址隱匿待查', '退件待查')
            )
          )
          AND EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND m."所有權人"=u."所有權人"
              AND (
                COALESCE(m."分區",'') <> '未分類'
                OR COALESCE(m."系統備註",'') IN ('地址隱匿待查', '退件待查')
              )
          );

        DELETE FROM deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604
        WHERE id IN (50357, 50363, 50366, 51739);

        DELETE FROM land_master
        WHERE id IN (SELECT id FROM deleted_sankuaishi_unclassified_same_owner_including_status_pages_20260604);

        DROP TABLE IF EXISTS moved_sankuaishi_unclassified_diff_owner_including_status_pages_sold_20260604;
        CREATE TABLE moved_sankuaishi_unclassified_diff_owner_including_status_pages_sold_20260604 AS
        SELECT
          u.*,
          datetime('now','localtime') AS moved_at,
          '三塊石未分類/狀態頁同完整地籍已有主力區或狀態頁資料；依老蕭確認標已售出並補區段徵收/市府二期' AS move_reason,
          '區段徵收' AS new_zone,
          (
            SELECT COUNT(*)
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND (
                COALESCE(m."分區",'') <> '未分類'
                OR COALESCE(m."系統備註",'') IN ('地址隱匿待查', '退件待查')
              )
          ) AS matched_main_like_rows
        FROM land_master u
        WHERE u."縣市"='桃園市'
          AND u."地區"='大園區'
          AND u."地段"='竹圍段(0074)'
          AND u."小段"='三塊石小段'
          AND u."分區"='未分類'
          AND COALESCE(u."已售出",'')<>'是'
          AND EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND COALESCE(m."已售出",'')='是'
              AND (
                COALESCE(m."分區",'') <> '未分類'
                OR COALESCE(m."系統備註",'') IN ('地址隱匿待查', '退件待查')
              )
          );

        UPDATE land_master
        SET "分區"='區段徵收',
            "位置"='市府二期',
            "已售出"='是'
        WHERE id IN (SELECT id FROM moved_sankuaishi_unclassified_diff_owner_including_status_pages_sold_20260604);

        DROP TABLE IF EXISTS moved_sankuaishi_unclassified_second_pass_diff_owner_sold_20260604;
        CREATE TABLE moved_sankuaishi_unclassified_second_pass_diff_owner_sold_20260604 AS
        SELECT
          u.*,
          datetime('now','localtime') AS moved_at,
          '三塊石第二輪同完整地籍已出現已售出主力資料；依老蕭確認補標已售出' AS move_reason,
          '區段徵收' AS new_zone
        FROM land_master u
        WHERE u."縣市"='桃園市'
          AND u."地區"='大園區'
          AND u."地段"='竹圍段(0074)'
          AND u."小段"='三塊石小段'
          AND u."分區"='未分類'
          AND COALESCE(u."已售出",'')<>'是'
          AND EXISTS (
            SELECT 1
            FROM land_master m
            WHERE m.id <> u.id
              AND m."縣市"=u."縣市"
              AND m."地區"=u."地區"
              AND m."地段"=u."地段"
              AND m."小段"=u."小段"
              AND m."地號"=u."地號"
              AND COALESCE(m."已售出",'')='是'
              AND COALESCE(m."分區",'') <> '未分類'
          );

        UPDATE land_master
        SET "分區"='區段徵收',
            "位置"='市府二期',
            "已售出"='是'
        WHERE id IN (SELECT id FROM moved_sankuaishi_unclassified_second_pass_diff_owner_sold_20260604);
        """
    )


def apply_sankuaishi_returned_mainzone_fill(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.sankuaishi_returned_mainzone_fill_map")
    conn.execute(
        """
        CREATE TEMP TABLE sankuaishi_returned_mainzone_fill_map (
            land_no TEXT PRIMARY KEY,
            new_zone TEXT,
            new_pos TEXT,
            new_sold TEXT,
            match_reason TEXT
        )
        """
    )
    rows = [
        (land_no, "區段徵收", "市府二期", "是", "same_owner_all_main_sold_single_class_city2")
        for land_no in SANKUAISHI_RETURNED_SOLD_CITY2_LANDNOS
    ]
    rows += [
        (land_no, "航空城一期已徵收", "", "", "same_owner_all_main_expropriated_airport1")
        for land_no in SANKUAISHI_RETURNED_EXPROPRIATED_AIRPORT1_LANDNOS
    ]
    rows += [
        (land_no, "區段徵收", "市府二期", "", "same_owner_seq_main_not_sold_city2")
        for land_no in SANKUAISHI_RETURNED_CITY2_NOT_SOLD_LANDNOS
    ]
    conn.executemany("INSERT INTO sankuaishi_returned_mainzone_fill_map VALUES (?,?,?,?,?)", rows)
    conn.executescript(
        """
        DROP TABLE IF EXISTS updated_sankuaishi_returned_mainzone_fill_20260604;
        CREATE TABLE updated_sankuaishi_returned_mainzone_fill_20260604 AS
        SELECT
          lm.*,
          datetime('now','localtime') AS updated_at,
          lm.id AS source_id,
          m.match_reason,
          m.new_zone AS new_分區,
          m.new_pos AS new_位置,
          lm."系統備註" AS new_系統備註,
          m.new_sold AS new_已售出
        FROM land_master lm
        JOIN sankuaishi_returned_mainzone_fill_map m ON m.land_no = lm."地號"
        WHERE lm."縣市"='桃園市'
          AND lm."地區"='大園區'
          AND lm."地段"='竹圍段(0074)'
          AND lm."小段"='三塊石小段'
          AND lm."分區"='未分類'
          AND COALESCE(lm."系統備註",'')='退件待查';

        UPDATE land_master
        SET "分區" = (
                SELECT new_分區 FROM updated_sankuaishi_returned_mainzone_fill_20260604 t WHERE t.id = land_master.id
            ),
            "位置" = (
                SELECT new_位置 FROM updated_sankuaishi_returned_mainzone_fill_20260604 t WHERE t.id = land_master.id
            ),
            "已售出" = (
                SELECT new_已售出 FROM updated_sankuaishi_returned_mainzone_fill_20260604 t WHERE t.id = land_master.id
            )
        WHERE id IN (SELECT id FROM updated_sankuaishi_returned_mainzone_fill_20260604);
        """
    )


def apply_sankuaishi_returned_zone_position_fill(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS updated_sankuaishi_returned_zone_position_fill_20260604;
        CREATE TABLE updated_sankuaishi_returned_zone_position_fill_20260604 AS
        SELECT
          lm.*,
          datetime('now','localtime') AS updated_at,
          lm.id AS source_id,
          'cadastral_section_rule_sankuaishi_is_city2' AS reason,
          '區段徵收' AS new_分區,
          '市府二期' AS new_位置,
          lm."系統備註" AS new_系統備註,
          lm."已售出" AS new_已售出
        FROM land_master lm
        WHERE lm."縣市"='桃園市'
          AND lm."地區"='大園區'
          AND lm."地段"='竹圍段(0074)'
          AND lm."小段"='三塊石小段'
          AND lm."分區"='未分類'
          AND COALESCE(lm."系統備註",'')='退件待查';

        UPDATE land_master
        SET "分區"='區段徵收',
            "位置"='市府二期'
        WHERE id IN (SELECT id FROM updated_sankuaishi_returned_zone_position_fill_20260604);
        """
    )


def apply_confirmed_sankuaishi_exception_replay(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.confirmed_sankuaishi_delete_ids")
    conn.execute("CREATE TEMP TABLE confirmed_sankuaishi_delete_ids (id INTEGER PRIMARY KEY)")
    conn.executemany(
        "INSERT INTO confirmed_sankuaishi_delete_ids VALUES (?)",
        [(row_id,) for row_id in CONFIRMED_SANKUAISHI_STATUS_DUPLICATE_DELETE_IDS],
    )
    conn.execute("DROP TABLE IF EXISTS temp.confirmed_sankuaishi_sold_ids")
    conn.execute("CREATE TEMP TABLE confirmed_sankuaishi_sold_ids (id INTEGER PRIMARY KEY)")
    conn.executemany(
        "INSERT INTO confirmed_sankuaishi_sold_ids VALUES (?)",
        [(row_id,) for row_id in CONFIRMED_SANKUAISHI_SOLD_EXCEPTION_IDS],
    )
    conn.executescript(
        """
        DROP TABLE IF EXISTS replayed_sankuaishi_confirmed_sold_exceptions_20260604;
        CREATE TABLE replayed_sankuaishi_confirmed_sold_exceptions_20260604 AS
        SELECT
          lm.*,
          datetime('now','localtime') AS replayed_at,
          'confirmed_formal_db_sankuaishi_sold_exception_id_replay' AS replay_reason
        FROM land_master lm
        JOIN confirmed_sankuaishi_sold_ids s ON s.id = lm.id
        WHERE COALESCE(lm."已售出",'') <> '是';

        UPDATE land_master
        SET "分區"='區段徵收',
            "位置"='市府二期',
            "已售出"='是'
        WHERE id IN (SELECT id FROM replayed_sankuaishi_confirmed_sold_exceptions_20260604);

        DROP TABLE IF EXISTS replayed_sankuaishi_confirmed_delete_exceptions_20260604;
        CREATE TABLE replayed_sankuaishi_confirmed_delete_exceptions_20260604 AS
        SELECT
          lm.*,
          datetime('now','localtime') AS replayed_at,
          'confirmed_formal_db_sankuaishi_status_duplicate_delete_id_replay' AS replay_reason
        FROM land_master lm
        JOIN confirmed_sankuaishi_delete_ids d ON d.id = lm.id;

        DELETE FROM replayed_sankuaishi_confirmed_delete_exceptions_20260604
        WHERE id IN (50357, 50363, 50366, 51739);

        DELETE FROM land_master
        WHERE id IN (SELECT id FROM replayed_sankuaishi_confirmed_delete_exceptions_20260604);
        """
    )


def apply_sankuaishi_government_owner_expropriated_rule(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.sankuaishi_government_owner_expropriated_landnos")
    conn.execute("CREATE TEMP TABLE sankuaishi_government_owner_expropriated_landnos (land_no TEXT PRIMARY KEY)")
    conn.executemany(
        "INSERT INTO sankuaishi_government_owner_expropriated_landnos VALUES (?)",
        [(land_no,) for land_no in SANKUAISHI_GOVERNMENT_OWNER_EXPROPRIATED_LANDNOS],
    )
    conn.executescript(
        """
        DROP TABLE IF EXISTS updated_sankuaishi_government_owner_expropriated_20260604;
        CREATE TABLE updated_sankuaishi_government_owner_expropriated_20260604 AS
        SELECT
          lm.*,
          'foundi_free_estimate_current_owner_government_ROC_or_Taoyuan' AS source_evidence,
          '區段徵收' AS new_分區,
          '市府二期' AS new_位置,
          '已徵收' AS new_系統備註,
          '' AS new_已售出,
          datetime('now','localtime') AS logged_at
        FROM land_master lm
        JOIN sankuaishi_government_owner_expropriated_landnos g ON g.land_no = lm."地號"
        WHERE lm."縣市"='桃園市'
          AND lm."地區"='大園區'
          AND lm."地段"='竹圍段(0074)'
          AND lm."小段"='三塊石小段'
          AND lm."分區"='未分類'
          AND COALESCE(lm."系統備註",'')=''
          AND COALESCE(lm."已售出",'')<>'是';

        UPDATE land_master
        SET "分區"='區段徵收',
            "位置"='市府二期',
            "系統備註"='已徵收',
            "已售出"=''
        WHERE id IN (SELECT id FROM updated_sankuaishi_government_owner_expropriated_20260604);
        """
    )


def apply_confirmed_geo_status_fill(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.confirmed_geo_status_map")
    conn.execute(
        """
        CREATE TEMP TABLE confirmed_geo_status_map (
            new_zone TEXT,
            new_pos TEXT,
            city TEXT,
            district TEXT,
            section TEXT,
            subsection TEXT,
            reason TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO confirmed_geo_status_map VALUES (?,?,?,?,?,?,?)",
        [
            (
                zone,
                pos,
                city,
                district,
                section,
                subsection,
                f"confirmed_cadastral_bucket:{city}/{district}/{section}/{subsection}->{zone}/{pos}",
            )
            for zone, pos, city, district, section, subsection in CONFIRMED_GEO_STATUS_MAP
        ],
    )
    conn.executescript(
        """
        DROP TABLE IF EXISTS updated_confirmed_geo_status_fill_20260604;
        CREATE TABLE updated_confirmed_geo_status_fill_20260604 AS
        SELECT
          lm.*,
          gm.reason,
          gm.new_zone AS new_分區,
          gm.new_pos AS new_位置,
          lm."系統備註" AS new_系統備註,
          lm."已售出" AS new_已售出,
          datetime('now','localtime') AS logged_at
        FROM land_master lm
        JOIN confirmed_geo_status_map gm
          ON lm."縣市" = gm.city
         AND lm."地區" = gm.district
         AND lm."地段" = gm.section
         AND COALESCE(lm."小段",'') = COALESCE(gm.subsection,'')
        WHERE COALESCE(lm."分區",'')='未分類';

        UPDATE land_master
        SET "分區" = (
                SELECT new_分區 FROM updated_confirmed_geo_status_fill_20260604 t WHERE t.id = land_master.id
            ),
            "位置" = (
                SELECT new_位置 FROM updated_confirmed_geo_status_fill_20260604 t WHERE t.id = land_master.id
            )
        WHERE id IN (SELECT id FROM updated_confirmed_geo_status_fill_20260604);
        """
    )


def apply_global_unclassified_exact_duplicate_delete(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS temp.classified_exact_keys;
        CREATE TEMP TABLE classified_exact_keys AS
        SELECT DISTINCT
          COALESCE("縣市",'') AS city,
          COALESCE("地區",'') AS district,
          COALESCE("地段",'') AS section,
          COALESCE("小段",'') AS subsection,
          COALESCE("地號",'') AS land_no,
          COALESCE("所有權人",'') AS owner_name,
          COALESCE("登記次序",'') AS reg_seq
        FROM land_master
        WHERE COALESCE("分區",'') <> '未分類';
        CREATE INDEX idx_temp_classified_exact_keys
          ON classified_exact_keys(city, district, section, subsection, land_no, owner_name, reg_seq);

        DROP TABLE IF EXISTS deleted_global_unclassified_exact_duplicate_20260604;
        CREATE TABLE deleted_global_unclassified_exact_duplicate_20260604 AS
        SELECT
          u.*,
          'same_full_cadastral_owner_sequence_exists_in_classified_main' AS delete_reason,
          datetime('now','localtime') AS deleted_at
        FROM land_master u
        JOIN classified_exact_keys k
          ON COALESCE(u."縣市",'') = k.city
         AND COALESCE(u."地區",'') = k.district
         AND COALESCE(u."地段",'') = k.section
         AND COALESCE(u."小段",'') = k.subsection
         AND COALESCE(u."地號",'') = k.land_no
         AND COALESCE(u."所有權人",'') = k.owner_name
         AND COALESCE(u."登記次序",'') = k.reg_seq
        WHERE COALESCE(u."分區",'') = '未分類';

        DELETE FROM land_master
        WHERE id IN (SELECT id FROM deleted_global_unclassified_exact_duplicate_20260604);
        """
    )


def create_transcript_mode_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS transcript_import_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT NOT NULL DEFAULT 'dry-run',
            source_root TEXT,
            total_files INTEGER NOT NULL DEFAULT 0,
            parsed_files INTEGER NOT NULL DEFAULT 0,
            matched_rows INTEGER NOT NULL DEFAULT 0,
            unmatched_rows INTEGER NOT NULL DEFAULT 0,
            conflict_rows INTEGER NOT NULL DEFAULT 0,
            report_csv TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
        CREATE TABLE IF NOT EXISTS transcript_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            land_master_id INTEGER,
            source_file TEXT NOT NULL,
            city TEXT,
            district TEXT,
            section TEXT,
            sub_section TEXT,
            land_no TEXT,
            registration_sequence TEXT,
            registration_date TEXT,
            registration_reason TEXT,
            cause_date TEXT,
            owner_name TEXT,
            owner_identifier TEXT,
            postal_code TEXT,
            address TEXT,
            share_denominator TEXT,
            share_numerator TEXT,
            ownership_range TEXT,
            announced_value TEXT,
            warrant_no TEXT,
            transcript_query_time TEXT,
            evidence_status TEXT NOT NULL DEFAULT 'pending',
            match_status TEXT NOT NULL DEFAULT 'unmatched',
            notes TEXT,
            raw_json TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            UNIQUE(source_file, city, district, section, sub_section, land_no, registration_sequence, owner_name, owner_identifier)
        );
        CREATE INDEX IF NOT EXISTS idx_transcript_evidence_land
            ON transcript_evidence(city, district, section, sub_section, land_no);
        CREATE INDEX IF NOT EXISTS idx_transcript_evidence_match
            ON transcript_evidence(land_master_id, match_status);
        CREATE INDEX IF NOT EXISTS idx_transcript_evidence_source
            ON transcript_evidence(source_file);
        """
    )


def create_update_triggers(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TRIGGER trg_clean_master_touch_updated_at
        AFTER UPDATE ON land_master
        WHEN COALESCE(NEW."更新日期", '') = COALESCE(OLD."更新日期", '')
        BEGIN
          UPDATE land_master
          SET "更新日期" = printf('%03d%s', CAST(strftime('%Y','now','localtime') AS INTEGER) - 1911, strftime('%m%d','now','localtime'))
          WHERE id = NEW.id;
        END;
        CREATE TRIGGER trg_clean_master_insert_updated_at
        AFTER INSERT ON land_master
        WHEN NEW."更新日期" IS NULL OR TRIM(NEW."更新日期") = ''
        BEGIN
          UPDATE land_master
          SET "更新日期" = printf('%03d%s', CAST(strftime('%Y','now','localtime') AS INTEGER) - 1911, strftime('%m%d','now','localtime'))
          WHERE id = NEW.id;
        END;
        """
    )


def create_human_views(conn: sqlite3.Connection) -> None:
    cols = ", ".join(f'"{name}"' for name in HEADERS)
    section_lookup_name = """
        CASE
            WHEN instr("地段", '(') > 0 THEN trim(substr("地段", 1, instr("地段", '(') - 1))
            WHEN instr("地段", '（') > 0 THEN trim(substr("地段", 1, instr("地段", '（') - 1))
            ELSE trim("地段")
        END
    """
    land_no_norm = """
        CASE
            WHEN trim(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-')) = '' THEN ''
            WHEN instr(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-'), '-') > 0 THEN
                printf(
                    '%04d-%04d',
                    CAST(substr(
                        replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-'),
                        1,
                        instr(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-'), '-') - 1
                    ) AS INTEGER),
                    CAST(substr(
                        replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-'),
                        instr(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-'), '-') + 1
                    ) AS INTEGER)
                )
            WHEN length(trim(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-'))) = 8 THEN
                substr(trim(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-')), 1, 4)
                || '-' ||
                substr(trim(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-')), 5, 4)
            ELSE printf('%04d-0000', CAST(trim(replace(replace(replace("地號", '地號', ''), '－', '-'), '之', '-')) AS INTEGER))
        END
    """
    master_land_key = f"""
        replace("縣市", '臺', '台') || '|' ||
        trim("地區") || '|' ||
        {section_lookup_name} ||
        CASE
            WHEN COALESCE("小段", '') <> '' AND instr({section_lookup_name}, "小段") = 0
            THEN trim("小段")
            ELSE ''
        END ||
        '|' || {land_no_norm}
    """
    sold_date_raw = """COALESCE(NULLIF(r.realprice_trade_date, ''), NULLIF("發生日期", ''), NULLIF("登記日期", ''))"""
    sold_date_iso = f"""
        CASE
            WHEN r.realprice_trade_date IS NOT NULL AND r.realprice_trade_date <> '' THEN r.realprice_trade_date
            WHEN {sold_date_raw} IS NOT NULL
             AND instr({sold_date_raw}, '年') > 0
             AND instr({sold_date_raw}, '月') > 0
             AND instr({sold_date_raw}, '日') > 0
            THEN printf(
                '%04d-%02d-%02d',
                CAST(substr({sold_date_raw}, 1, instr({sold_date_raw}, '年') - 1) AS INTEGER) + 1911,
                CAST(substr(
                    {sold_date_raw},
                    instr({sold_date_raw}, '年') + 1,
                    instr({sold_date_raw}, '月') - instr({sold_date_raw}, '年') - 1
                ) AS INTEGER),
                CAST(substr(
                    {sold_date_raw},
                    instr({sold_date_raw}, '月') + 1,
                    instr({sold_date_raw}, '日') - instr({sold_date_raw}, '月') - 1
                ) AS INTEGER)
            )
            ELSE ''
        END
    """
    conn.execute("DROP TABLE IF EXISTS sold_realprice_latest_cache")
    conn.execute(
        """
        CREATE TABLE sold_realprice_latest_cache (
            land_master_id INTEGER PRIMARY KEY,
            land_key TEXT,
            realprice_trade_date TEXT,
            total_price_wan REAL,
            transaction_target TEXT,
            match_source TEXT,
            realprice_index_id INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
        """
    )
    if LAND_INTEL_DB.exists():
        conn.execute("ATTACH DATABASE ? AS land_intel", (str(LAND_INTEL_DB),))
        has_index = conn.execute(
            """
            SELECT COUNT(*)
            FROM land_intel.sqlite_master
            WHERE type='table' AND name='realprice_land_key_index'
            """
        ).fetchone()[0]
        if has_index:
            conn.execute(
                f"""
                INSERT INTO sold_realprice_latest_cache (
                    land_master_id, land_key, realprice_trade_date, total_price_wan,
                    transaction_target, match_source, realprice_index_id
                )
                SELECT
                    lm.id,
                    {master_land_key} AS land_key,
                    r.trade_date,
                    r.total_price_wan,
                    r.transaction_target,
                    r.match_source,
                    r.id
                FROM land_master lm
                JOIN land_intel.realprice_land_key_index r
                  ON r.id = (
                    SELECT ri.id
                    FROM land_intel.realprice_land_key_index ri
                    WHERE ri.land_key = {master_land_key}
                      AND ri.source_kind = 'sale'
                    ORDER BY ri.trade_date DESC, ri.id DESC
                    LIMIT 1
                  )
                WHERE lm."已售出" = '是'
                  AND COALESCE(lm."分區", '') NOT LIKE '%已徵收%'
                """
            )
        # Keep the attached read-only intel DB until this SQLite connection closes.
        # Detaching inside the surrounding rebuild transaction can hit a transient lock.
    conn.execute("CREATE INDEX idx_sold_realprice_latest_cache_date ON sold_realprice_latest_cache(realprice_trade_date DESC)")
    conn.executescript(
        f"""
        DROP VIEW IF EXISTS land_master_human;
        DROP VIEW IF EXISTS land_master_main_human;
        DROP VIEW IF EXISTS land_master_unclassified_human;
        DROP VIEW IF EXISTS land_master_hidden_address_human;
        DROP VIEW IF EXISTS land_master_returned_mail_human;
        DROP VIEW IF EXISTS land_master_expropriated_human;
        DROP VIEW IF EXISTS land_master_cadastral_lookup;
        DROP VIEW IF EXISTS land_master_sold_human;
        CREATE VIEW land_master_human AS SELECT {cols} FROM land_master;
        CREATE VIEW land_master_main_human AS
            SELECT {cols} FROM land_master WHERE COALESCE("系統備註", '') = '' AND COALESCE("分區", '') <> '未分類';
        CREATE VIEW land_master_unclassified_human AS
            SELECT {cols} FROM land_master WHERE COALESCE("系統備註", '') = '' AND "分區" = '未分類';
        CREATE VIEW land_master_hidden_address_human AS
            SELECT {cols} FROM land_master WHERE "系統備註" = '地址隱匿待查';
        CREATE VIEW land_master_returned_mail_human AS
            SELECT {cols} FROM land_master WHERE "系統備註" = '退件待查';
        CREATE VIEW land_master_expropriated_human AS
            SELECT {cols} FROM land_master
            WHERE COALESCE("分區", '') LIKE '%已徵收%'
               OR COALESCE("系統備註", '') LIKE '%已徵收%';
        CREATE VIEW land_master_sold_human AS
            SELECT
                {sold_date_raw} AS "售出日期",
                CASE
                    WHEN COALESCE(r.realprice_trade_date, '') <> '' THEN '實價登錄'
                    WHEN COALESCE("發生日期", '') <> '' THEN '發生日期'
                    WHEN COALESCE("登記日期", '') <> '' THEN '登記日期'
                    ELSE ''
                END AS "售出日期來源",
                COALESCE(r.total_price_wan, '') AS "實價總價(萬)",
                COALESCE(r.transaction_target, '') AS "實價交易標的",
                COALESCE(r.match_source, '') AS "實價比對來源",
                CASE
                    WHEN {sold_date_iso} >= date('now', 'localtime', '-6 months') THEN '是'
                    ELSE ''
                END AS "半年內售出",
                {cols}
            FROM land_master
            LEFT JOIN sold_realprice_latest_cache r
              ON r.land_master_id = land_master.id
            WHERE "已售出" = '是' AND COALESCE("分區", '') NOT LIKE '%已徵收%'
            ORDER BY
                CASE WHEN {sold_date_iso} >= date('now', 'localtime', '-6 months') THEN 0 ELSE 1 END,
                {sold_date_iso} DESC,
                "地區", "地段", "地號";
        CREATE VIEW land_master_cadastral_lookup AS
            SELECT
                id,
                "縣市",
                "地區",
                "地段",
                {section_lookup_name} AS "地段查詢名",
                "小段",
                "地號",
                "分區",
                "系統備註",
                "所有權人",
                "登記次序",
                "已售出"
            FROM land_master;
        """
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--excel", type=Path, default=DEFAULT_EXCEL)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    full_index, sub_index = load_section_indexes()
    wb = load_workbook(args.excel, read_only=True, data_only=True, keep_vba=True)
    ws = wb["總表"]
    rows = ws.iter_rows(values_only=False)
    next(rows)

    args.db.parent.mkdir(parents=True, exist_ok=True)
    if args.db.exists():
        args.db.unlink()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    run_pre_import_clean_master_hooks(conn, wb)

    insert_sql = f'INSERT INTO land_master ({",".join(f"""\"{h}\"""" for h in HEADERS)}) VALUES ({",".join("?" for _ in HEADERS)})'
    carry_city = ""
    count = 0
    for row in rows:
        transformed, carry_city = transform_row(row, carry_city, full_index, sub_index)
        conn.execute(insert_sql, transformed)
        count += 1
        if args.limit and count >= args.limit:
            break

    if not args.limit:
        for row in wb["隱匿地址"].iter_rows(min_row=2, values_only=True):
            if any(clean(value) for value in row):
                conn.execute(insert_sql, transform_hidden_address_row(row, full_index, sub_index))
                count += 1
        for row in wb["退件區"].iter_rows(min_row=2, values_only=True):
            if any(clean(value) for value in row):
                conn.execute(insert_sql, transform_returned_mail_row(row, full_index, sub_index))
                count += 1
    record_source_import_hook(conn, count)
    run_post_import_clean_master_hooks(conn)
    conn.commit()
    print({"db": str(args.db), "rows": count, "columns": len(HEADERS)})


if __name__ == "__main__":
    main()
