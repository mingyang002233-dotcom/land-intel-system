#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Private mobile visit map for 老蕭 LAND.

The service is intentionally local/private. It reads the existing master and
HousePro DBs, and it never sends owner names, IDs, phones, or addresses to map
tile providers. Precise 500m nearby search uses a local coordinate cache table;
when that cache is empty, the UI still supports district/person/land lookup.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import logging
import math
import os
import re
import resource
import secrets
import socket
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from flask import Response, Flask, jsonify, redirect, render_template_string, request, session, url_for


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
MASTER_DB = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/EXCEL處理區/大總表0609正式版_目前使用/大總表0609正式版.db")
HOUSEPRO_DB = ROOT / "database" / "housepro_new_20260723_holdings.db"
HOUSEPRO_RAW_DBS = [
    ROOT / "database" / "housepro_new_20260723_mac_v2.db",
    ROOT / "database" / "housepro_new_20260723_mac.db",
]
ACTIVE_V2_DB = ROOT / "database" / "housepro_active_v2.db"
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
PASSWORD_FILE = Path.home() / ".laoxiao_land_map_password"
CERT_DIR = ROOT / "mobile_web" / "certs"
CA_CERT_PEM = CERT_DIR / "laoxiao-map-ca.crt"
CA_CERT_DER = CERT_DIR / "laoxiao-map-ca.der"
SERVER_CERT = CERT_DIR / "laoxiao-map-server.crt"
SERVER_KEY = CERT_DIR / "laoxiao-map-server.key"
PUBLIC_BASE_URL = os.environ.get("LAOXIAO_MAP_PUBLIC_URL", "https://100.82.150.41:8788").rstrip("/")
LOGIN_SESSION_DAYS = int(os.environ.get("LAOXIAO_MAP_LOGIN_SESSION_DAYS", "180"))

DEFAULT_RADIUS_M = 500
MAX_RADIUS_M = 3000
MAX_RESULTS = 300
MASTER_SHEETS = {"主清冊", "建地", "土地雜", "中壢火車站合建", "已售出", "已徵收", "備查", "退件區", "隱匿地址"}
INCLUDE_HOUSEPRO = os.environ.get("LAOXIAO_MAP_INCLUDE_HOUSEPRO", "1") == "1"

TAIWAN_CENTER = {"lat": 24.9937, "lng": 121.3009}


def _secret() -> str:
    key_file = Path.home() / ".laoxiao_land_map_secret"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(48)
    key_file.write_text(token, encoding="utf-8")
    key_file.chmod(0o600)
    return token


def _password() -> str:
    env_pw = os.environ.get("LAOXIAO_MAP_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    if PASSWORD_FILE.exists():
        return PASSWORD_FILE.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(12)
    PASSWORD_FILE.write_text(token, encoding="utf-8")
    PASSWORD_FILE.chmod(0o600)
    return token


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            return bool(super().__exit__(exc_type, exc, tb))
        finally:
            self.close()


def _connect(path: Path, readonly: bool = True) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20, factory=ClosingConnection)
    else:
        con = sqlite3.connect(path, timeout=30, factory=ClosingConnection)
    con.row_factory = sqlite3.Row
    return con


def clean(value: Any) -> str:
    return str(value or "").strip()


def normalize_section_alias_text(value: Any) -> str:
    text = clean(value)
    return (
        text.replace("％", "%")
        .replace("果林段", "菓林段")
        .replace("\ue2f3", "菓")
    )


COMMON_SECTION_ALIASES = {
    "三塊石": "三塊石小段",
    "三塊石段": "三塊石小段",
    "三塊石小段": "三塊石小段",
    "菓林": "菓林段",
    "果林": "菓林段",
    "菓林段": "菓林段",
    "果林段": "菓林段",
    "拔子林": "拔子林小段",
    "八字林": "拔子林小段",
    "拔子林小段": "拔子林小段",
    "客運": "客運一段",
    "客運段": "客運一段",
    "客運一段": "客運一段",
    "大江": "大江段",
    "大江段": "大江段",
    "沙崙": "沙崙段",
    "沙崙段": "沙崙段",
}


def infer_common_section_land_query(text: str) -> tuple[str, str]:
    raw = normalize_section_alias_text(text)
    compact = re.sub(r"\s+", "", raw)
    compact = re.sub(r"([\u4e00-\u9fff]{1,10}段)\([0-9A-Za-z]{3,6}\)", r"\1", compact)
    match = re.fullmatch(r"([%\u4e00-\u9fff]{1,10})([0-9０-９]{1,4}(?:[-－之][0-9０-９]{1,4})?)", compact)
    if not match:
        return "", ""
    section_text = COMMON_SECTION_ALIASES.get(match.group(1), "")
    if not section_text:
        return "", ""
    return section_text, norm_land_no(match.group(2))


ZH_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "兩": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def zh_number_to_int(text: str) -> str:
    text = clean(text)
    if not text:
        return ""
    if text.isdigit():
        return text
    if any(ch.isdigit() for ch in text):
        return "".join(str(ZH_DIGITS.get(ch, ch)) for ch in text)
    if text == "十":
        return "10"
    if "十" in text:
        left, _, right = text.partition("十")
        tens = ZH_DIGITS.get(left, 1) if left else 1
        ones = ZH_DIGITS.get(right, 0) if right else 0
        return str(tens * 10 + ones)
    return "".join(str(ZH_DIGITS.get(ch, ch)) for ch in text)


def normalize_address_numbers(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        return f"{zh_number_to_int(match.group(1))}{match.group(2)}"

    number_chars = "零〇一二兩三四五六七八九十\\d"
    for unit in ("鄰", "樓", "號", "段", "巷", "弄", "室", "房"):
        text = re.sub(rf"([{number_chars}]+)({unit})", repl, text)
    text = re.sub(rf"之([{number_chars}]+)", lambda m: "之" + zh_number_to_int(m.group(1)), text)
    return text


def norm_addr_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", clean(value)).replace("臺", "台")
    upgrades = {
        "台北縣": "新北市",
        "桃園縣": "桃園市",
        "台中縣": "台中市",
        "台南縣": "台南市",
        "高雄縣": "高雄市",
    }
    for old, new in upgrades.items():
        text = text.replace(old, new)
    for city in ("新北市", "桃園市", "台中市", "台南市", "高雄市"):
        text = re.sub(rf"({city})([\u4e00-\u9fff]{{1,6}})(?:鄉|鎮|市)", r"\1\2區", text, count=1)
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[，,。．.]", "", text)
    text = text.replace("村", "里")
    return normalize_address_numbers(text)


def address_match_key(value: Any) -> str:
    text = norm_addr_text(value)
    text = re.sub(r"\d{1,3}鄰", "", text)
    return text


def strip_address_locality(value: Any) -> str:
    text = address_match_key(value)
    match = re.match(r"^(.+?[縣市].+?(?:區|鄉|鎮|市))(.*)$", text)
    if not match:
        return text
    prefix, rest = match.group(1), match.group(2)
    rest = re.sub(r"^[\u4e00-\u9fff]{1,10}里", "", rest)
    return prefix + rest


def address_road_door_key(value: Any) -> str:
    text = strip_address_locality(value)
    prefix = ""
    rest = text
    match = re.match(r"^(.+?[縣市].+?(?:區|鄉|鎮|市))(.*)$", text)
    if match:
        prefix, rest = match.group(1), match.group(2)
    rest = re.sub(r"\d+樓.*$", "", rest)
    rest = re.sub(r"(?:之\d+)?(?:室|房).*?$", "", rest)
    return prefix + rest


def address_admin_prefix(value: Any) -> str:
    text = address_match_key(value)
    match = re.match(r"^(.+?[縣市].+?(?:區|鄉|鎮|市))", text)
    return match.group(1) if match else ""


def same_visit_address(left: Any, right: Any) -> bool:
    left_exact = address_match_key(left)
    right_exact = address_match_key(right)
    if left_exact and left_exact == right_exact:
        return True
    left_admin = address_admin_prefix(left)
    right_admin = address_admin_prefix(right)
    if left_admin and right_admin and left_admin != right_admin:
        return False
    left_core = address_road_door_key(left)
    right_core = address_road_door_key(right)
    if left_core and right_core and left_core == right_core:
        return True
    left_road, left_door = road_door_terms(left)
    right_road, right_door = road_door_terms(right)
    if not (left_road and left_door and right_road and right_door and left_door == right_door):
        return False

    def road_without_section(road: str) -> str:
        return re.sub(r"[一二三四五六七八九十\d]+段$", "", road)

    return bool(
        left_road == right_road
        or wildcard_token_match(left_road, right_road)
        or wildcard_token_match(right_road, left_road)
        or left_road.startswith(right_road)
        or right_road.startswith(left_road)
        or road_without_section(left_road) == road_without_section(right_road)
    )


def same_city_road_door(left: Any, right: Any) -> bool:
    left_key = address_match_key(left)
    right_key = address_match_key(right)
    if not (left_key and right_key):
        return False
    city_pattern = r"(台北市|臺北市|新北市|桃園市|台中市|臺中市|台南市|臺南市|高雄市|基隆市|新竹市|嘉義市|宜蘭縣|新竹縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義縣|屏東縣|花蓮縣|台東縣|臺東縣|澎湖縣)"
    left_city = re.search(city_pattern, left_key)
    right_city = re.search(city_pattern, right_key)
    if left_city and right_city and left_city.group(1).replace("臺", "台") != right_city.group(1).replace("臺", "台"):
        return False
    left_road, left_door = road_door_terms(left_key)
    right_road, right_door = road_door_terms(right_key)
    return bool(left_road and left_door and left_road == right_road and left_door == right_door)


def road_door_terms(value: Any) -> tuple[str, str]:
    text = strip_address_locality(value)
    prefix_match = re.match(r"^.+?[縣市].+?(?:區|鄉|鎮|市)(.*)$", text)
    if prefix_match:
        text = prefix_match.group(1)
    match = re.search(r"([%\u4e00-\u9fff]+(?:路|街|大道)(?:[一二三四五六七八九十\d]+段)?)(\d+(?:之\d+)?號)", text)
    if not match:
        match = re.search(r"([%\u4e00-\u9fff\d]+巷(?:\d+弄)?)(\d+(?:之\d+)?號)", text)
    if not match:
        return "", ""
    return match.group(1), match.group(2)


def road_query_variants(road: str) -> list[str]:
    road = clean(road)
    if not road:
        return []
    variants = [road]
    digit_to_zh = {
        "1": "一",
        "2": "二",
        "3": "三",
        "4": "四",
        "5": "五",
        "6": "六",
        "7": "七",
        "8": "八",
        "9": "九",
        "10": "十",
    }
    zh_road = re.sub(r"(\d+)段", lambda m: digit_to_zh.get(m.group(1), m.group(1)) + "段", road)
    if zh_road not in variants:
        variants.append(zh_road)
    for variant in list(variants):
        if "菓林" in variant:
            variants.extend([variant.replace("菓林", "果林"), variant.replace("菓林", "%林")])
        if "果林" in variant:
            variants.append(variant.replace("果林", "菓林"))
    out: list[str] = []
    for variant in variants:
        variant = clean(variant).replace("％", "%")
        if variant and variant not in out:
            out.append(variant)
    return out


def wildcard_like_pattern(value: Any) -> str:
    text = clean(value).replace("％", "%")
    escaped = text.replace("\\", "\\\\").replace("_", "\\_")
    return f"%{escaped}%"


def wildcard_token_match(token: str, text: str) -> bool:
    token = clean(token).replace("％", "%")
    haystack = clean(text)
    if not token:
        return True
    if "%" not in token:
        return token in haystack
    pattern = ".*".join(re.escape(part) for part in token.split("%"))
    return bool(re.search(pattern, haystack))


def text_alias_variants(value: Any) -> list[str]:
    text = clean(value).replace("％", "%")
    variants = [text] if text else []
    if text in COMMON_SECTION_ALIASES:
        variants.append(COMMON_SECTION_ALIASES[text])
    if "菓林" in text:
        variants.extend([text.replace("菓林", "果林"), text.replace("菓林", "%林")])
    if "果林" in text:
        variants.append(text.replace("果林", "菓林"))
    out: list[str] = []
    for variant in variants:
        if variant and variant not in out:
            out.append(variant)
    return out


def strict_text_alias_variants(value: Any) -> list[str]:
    return [variant for variant in text_alias_variants(value) if "%" not in variant and "％" not in variant]


def door_query_variants(door: str) -> list[str]:
    door = clean(door)
    if not door:
        return []
    variants = [door]
    digit_to_zh = {
        "0": "零",
        "1": "一",
        "2": "二",
        "3": "三",
        "4": "四",
        "5": "五",
        "6": "六",
        "7": "七",
        "8": "八",
        "9": "九",
    }
    fullwidth = door.translate(str.maketrans("0123456789", "０１２３４５６７８９"))
    if fullwidth not in variants:
        variants.append(fullwidth)
    zh = "".join(digit_to_zh.get(ch, ch) for ch in door)
    if zh not in variants:
        variants.append(zh)
    return variants


def is_full_owner_id(value: str) -> bool:
    text = clean(value)
    return bool(text and "*" not in text and len(text) >= 8)


def is_masked_owner_name(value: Any) -> bool:
    text = clean(value)
    if not text:
        return False
    if "＊" in text or "*" in text:
        return True
    return bool(re.fullmatch(r"[\u4e00-\u9fff](?:先生|小姐|女士|太太)", text))


def title_gender_code(value: Any) -> str:
    text = clean(value)
    if text.endswith("先生"):
        return "1"
    if text.endswith(("小姐", "女士", "太太")):
        return "2"
    return ""


def masked_id_matches(owner_id: Any, masked_id: Any) -> bool:
    full = clean(owner_id)
    masked = clean(masked_id)
    if not masked or ("*" not in masked and "＊" not in masked):
        return True
    if not full or len(full) != len(masked):
        return False
    for full_char, masked_char in zip(full, masked):
        if masked_char in {"*", "＊"}:
            continue
        if full_char != masked_char:
            return False
    return True


def confirmed_same_address_identity(address: str, masked_name: str, exclude_owner_id: str = "") -> dict[str, Any]:
    address = clean(address)
    masked_name = clean(masked_name)
    surname = masked_name[:1]
    gender_code = title_gender_code(masked_name)
    if not (CACHE_DB.exists() and address and surname and is_masked_owner_name(masked_name)):
        return {}
    cache_key = (address_road_door_key(address), masked_name, clean(exclude_owner_id))
    if cache_key in CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE:
        return CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE[cache_key]
    road, door = road_door_terms(address)
    road_variants = road_query_variants(road) if road else []
    if not (road_variants and door):
        CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE[cache_key] = {}
        return {}
    candidates: dict[str, dict[str, str]] = {}
    for clue in raw_same_address_people(address, owner_hint=masked_name, limit=20):
        owner_id = clean(clue.get("owner_id"))
        owner_name = clean(clue.get("owner_name"))
        if not (is_full_owner_id(owner_id) and owner_name.startswith(surname)):
            continue
        if clean(exclude_owner_id) and owner_id == clean(exclude_owner_id):
            continue
        if gender_code and len(owner_id) > 1 and owner_id[1:2] != gender_code:
            continue
        if not (same_visit_address(address, clue.get("address")) or same_city_road_door(address, clue.get("address"))):
            continue
        candidates[owner_id] = {
            "owner_id": owner_id,
            "owner_name": owner_name,
            "owner_id_masked": mask_id(owner_id),
            "address": clean(clue.get("address")),
            "phone": display_phone_text(clue.get("phone")),
            "source": clean(clue.get("source")) or "HousePro新買人檔地址熱索引",
        }
    if len(candidates) == 1:
        result = next(iter(candidates.values()))
        result["source"] = f"同拜訪地址已確認身份承接：{result['source']}"
        CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE[cache_key] = result
        return result
    if len(candidates) > 1:
        CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE[cache_key] = {}
        return {}
    with _connect(CACHE_DB) as con:
        for table in ("mobile_visit_address_assets", "mobile_visit_points"):
            try:
                road_where = " OR ".join("address LIKE ?" for _ in road_variants)
                params = [f"{surname}%", *[f"%{variant}%" for variant in road_variants], f"%{door}%"]
                rows = con.execute(
                    f"""
                    SELECT owner_name, owner_id, address, phone, owner_identity_source
                    FROM {table}
                    WHERE owner_id IS NOT NULL
                      AND owner_id <> ''
                      AND owner_id NOT LIKE '%*%'
                      AND owner_id NOT LIKE '%＊%'
                      AND owner_name LIKE ?
                      AND ({road_where})
                      AND address LIKE ?
                    LIMIT 80
                    """,
                    params,
                ).fetchall()
            except sqlite3.Error:
                continue
            for row in rows:
                owner_id = clean(row["owner_id"])
                owner_name = clean(row["owner_name"])
                if not (is_full_owner_id(owner_id) and owner_name.startswith(surname)):
                    continue
                if clean(exclude_owner_id) and owner_id == clean(exclude_owner_id):
                    continue
                if gender_code and len(owner_id) > 1 and owner_id[1:2] != gender_code:
                    continue
                if not same_visit_address(address, row["address"]):
                    continue
                if owner_id not in candidates:
                    candidates[owner_id] = {
                        "owner_id": owner_id,
                        "owner_name": owner_name,
                        "owner_id_masked": mask_id(owner_id),
                        "address": clean(row["address"]),
                        "phone": display_phone_text(row["phone"]),
                        "source": clean(row["owner_identity_source"]) or "同拜訪地址已確認身份",
                    }
                elif not candidates[owner_id].get("phone"):
                    candidates[owner_id]["phone"] = display_phone_text(row["phone"])
    if len(candidates) != 1:
        CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE[cache_key] = {}
        return {}
    result = next(iter(candidates.values()))
    result["source"] = f"同拜訪地址已確認身份承接：{result['source']}"
    CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE[cache_key] = result
    return result


def replace_confirmed_title_names(owner_name: str, address: str) -> tuple[str, list[dict[str, Any]]]:
    owner_name = clean(owner_name)
    if not owner_name:
        return owner_name, []
    resolved: list[dict[str, Any]] = []
    out = owner_name
    for token in re.findall(r"[\u4e00-\u9fff](?:先生|小姐|女士|太太)", owner_name):
        identity = confirmed_same_address_identity(address, token)
        if not identity.get("owner_name"):
            continue
        out = out.replace(token, clean(identity.get("owner_name")))
        resolved.append(identity)
    return out, resolved


def resolve_title_owner_by_land_household(
    *,
    city: str = "",
    district: str = "",
    section: str = "",
    sub_section: str = "",
    land_no: str = "",
    masked_name: str = "",
    address: str = "",
) -> dict[str, Any]:
    masked_name = clean(masked_name)
    surname = masked_name[:1]
    gender_code = title_gender_code(masked_name)
    normalized_land_no = norm_land_no(land_no)
    if not (surname and gender_code and normalized_land_no and HOUSEPRO_DB.exists()):
        return {}
    cache_key = (
        clean(city),
        clean(district),
        re.sub(r"\([^)]*\)", "", clean(section)),
        clean(sub_section),
        normalized_land_no,
        masked_name,
        address_road_door_key(address),
    )
    if cache_key in TITLE_LAND_HOUSEHOLD_RESOLVE_CACHE:
        return TITLE_LAND_HOUSEHOLD_RESOLVE_CACHE[cache_key]
    land_people: dict[str, sqlite3.Row] = {}
    variants = _section_variants(section, sub_section)
    with _connect(HOUSEPRO_DB) as con:
        for variant_section, variant_sub in variants:
            queries = [
                (
                    """
                    SELECT 所有權人, 統一編號, 住址
                    FROM housepro_new_holdings
                    WHERE 縣市 = ?
                      AND 地區 = ?
                      AND 標準地段 = ?
                      AND 標準小段 = ?
                      AND 標準地號 = ?
                    LIMIT 200
                    """,
                    [clean(city), clean(district), variant_section, variant_sub, normalized_land_no],
                ),
                (
                    """
                    SELECT 所有權人, 統一編號, 住址
                    FROM housepro_new_master27_official_indexed
                    WHERE 縣市 = ?
                      AND 地區 = ?
                      AND 地號 = ?
                      AND 地段 = ?
                      AND 小段 = ?
                    LIMIT 200
                    """,
                    [clean(city), clean(district), normalized_land_no, variant_section, variant_sub],
                ),
            ]
            for sql, params in queries:
                for row in con.execute(sql, params):
                    owner_id = clean(row["統一編號"])
                    owner_name = clean(row["所有權人"])
                    if (
                        is_full_owner_id(owner_id)
                        and owner_name.startswith(surname)
                        and owner_id[1:2] == gender_code
                    ):
                        land_people[owner_id] = row
    household_people: dict[str, dict[str, str]] = {}
    for owner_id in land_people:
        clues = raw_same_address_people(address, owner_hint=masked_name, masked_id=owner_id, limit=5)
        for clue in clues:
            clue_id = clean(clue.get("owner_id"))
            if clue_id == owner_id and (same_visit_address(address, clue.get("address")) or same_city_road_door(address, clue.get("address"))):
                household_people[owner_id] = clue
                break
    matched_ids = [owner_id for owner_id in land_people if owner_id in household_people]
    if len(matched_ids) != 1:
        result = {
            "candidate_count": len(land_people),
            "matched_count": len(matched_ids),
            "source": "HousePro土地鍵+同址戶政候選未唯一，不自動補姓名",
        }
        TITLE_LAND_HOUSEHOLD_RESOLVE_CACHE[cache_key] = result
        return result
    owner_id = matched_ids[0]
    land_row = land_people[owner_id]
    clue = household_people[owner_id]
    phones: list[str] = []
    for phone in [display_phone_text(clue.get("phone")), *active_contact_phones(owner_id)]:
        if phone and phone not in phones:
            phones.append(phone)
    result = {
        "owner_id": owner_id,
        "owner_name": clean(land_row["所有權人"]) or clean(clue.get("owner_name")),
        "owner_id_masked": mask_id(owner_id),
        "addresses": [clean(clue.get("address")), clean(land_row["住址"])],
        "phones": phones,
        "candidate_count": len(land_people),
        "matched_count": 1,
        "source": "HousePro土地鍵+同址戶政唯一交集",
    }
    TITLE_LAND_HOUSEHOLD_RESOLVE_CACHE[cache_key] = result
    return result


def masked_id_prefix(value: Any) -> str:
    text = clean(value).upper().replace("＊", "*")
    prefix = []
    for ch in text:
        if ch == "*":
            break
        prefix.append(ch)
    return "".join(prefix)


def next_lexicographic_prefix(prefix: str) -> str:
    if not prefix:
        return ""
    chars = list(prefix)
    last = chars[-1]
    if "0" <= last <= "8":
        chars[-1] = chr(ord(last) + 1)
        return "".join(chars)
    if last == "9":
        chars[-1] = ":"
        return "".join(chars)
    if "A" <= last <= "Y":
        chars[-1] = chr(ord(last) + 1)
        return "".join(chars)
    return prefix + "\uffff"


def raw_same_address_people(address: str = "", owner_hint: str = "", masked_id: str = "", limit: int = 20, land_no: str = "") -> list[dict[str, str]]:
    address = clean(address)
    road, door = road_door_terms(address)
    hint_text = clean(owner_hint)
    hint_surname = hint_text[:1] if re.match(r"[\u4e00-\u9fff]", hint_text) else ""
    clues: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    road_door_key = address_road_door_key(address)
    normalized_land_no = norm_land_no(land_no)
    if not (address and ((road and door) or normalized_land_no)):
        return []
    if HOUSEPRO_DB.exists() and road_door_key:
        try:
            with _connect(HOUSEPRO_DB) as con:
                has_land_hint = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='housepro_new_people_land_hints'"
                ).fetchone()
                if has_land_hint and normalized_land_no:
                    clauses = ["h.land_no = ?"]
                    params: list[Any] = [normalized_land_no]
                    if hint_surname:
                        clauses.append("h.surname = ?")
                        params.append(hint_surname)
                    if masked_id:
                        id_prefix = masked_id_prefix(masked_id)
                        id_upper = next_lexicographic_prefix(id_prefix)
                        if id_prefix and id_upper:
                            clauses.append("h.id_no >= ? AND h.id_no < ?")
                            params.extend([id_prefix, id_upper])
                    params.append(limit * 10)
                    for row in con.execute(
                        f"""
                        SELECT h.id_no,
                               COALESCE(
                                 (SELECT l.owner_name FROM housepro_new_people_address_lookup l WHERE l.id_no = h.id_no LIMIT 1),
                                 (SELECT p.owner_name FROM housepro_new_people_first p WHERE p.id_no = h.id_no LIMIT 1),
                                 h.owner_name
                               ) AS owner_name,
                               h.owner_name AS hint_owner_name,
                               h.address,
                               h.land_no
                        FROM housepro_new_people_land_hints h
                        WHERE {' AND '.join(clauses)}
                        ORDER BY h.source_people_id
                        LIMIT ?
                        """,
                        params,
                    ):
                        owner_id = clean(row["id_no"])
                        owner_name = clean(row["owner_name"])
                        hint_owner_name = clean(row["hint_owner_name"])
                        if hint_surname and not owner_name.startswith(hint_surname) and hint_owner_name.startswith(hint_surname):
                            owner_name = hint_owner_name
                        row_address = clean(row["address"])
                        if masked_id and not masked_id_matches(owner_id, masked_id):
                            continue
                        if hint_surname and not owner_name.startswith(hint_surname):
                            continue
                        if len(hint_text) > 1 and not is_masked_owner_name(hint_text) and owner_name != hint_text:
                            continue
                        if not (same_visit_address(address, row_address) or same_city_road_door(address, row_address)):
                            continue
                        key = (owner_id, owner_name, address_match_key(row_address))
                        id_seen = any(owner_id and owner_id == clean(item.get("owner_id")) for item in clues)
                        if key in seen or id_seen:
                            continue
                        seen.add(key)
                        clues.append({
                            "owner_name": owner_name,
                            "owner_id": owner_id,
                            "owner_id_masked": mask_id(owner_id),
                            "address": row_address,
                            "phone": "",
                            "source": "HousePro新買人檔同址同地號線索（電話欄已拆出）",
                            "source_land_no": normalized_land_no,
                            "raw_db": HOUSEPRO_DB.name,
                        })
                        if len(clues) >= limit:
                            return clues
                    if clues:
                        return clues
                has_lookup = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='housepro_new_people_address_lookup'"
                ).fetchone()
                if has_lookup:
                    road, door = road_door_terms(address)
                    short_keys = [f"{road}|{door}"] if road and door else [""]
                    city_match = re.search(r"(台北市|臺北市|新北市|桃園市|台中市|臺中市|台南市|臺南市|高雄市|基隆市|新竹市|嘉義市|宜蘭縣|新竹縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義縣|屏東縣|花蓮縣|台東縣|臺東縣|澎湖縣)", address_match_key(address))
                    if city_match and road and door:
                        short_keys.append(f"{city_match.group(1)}{road}|{door}")
                    short_keys = list(dict.fromkeys(short_keys))
                    lookup_seen = False
                    query_specs: list[tuple[str, list[Any]]] = [("road_door_key = ?", [road_door_key])]
                    if short_keys:
                        query_specs.append((
                            "road_door_short_key IN (" + ",".join("?" for _ in short_keys) + ")",
                            list(short_keys),
                        ))
                    for key_clause, key_params in query_specs:
                        clauses = [key_clause]
                        params: list[Any] = list(key_params)
                        if hint_surname:
                            clauses.append("surname = ?")
                            params.append(hint_surname)
                        if masked_id:
                            id_prefix = masked_id_prefix(masked_id)
                            id_upper = next_lexicographic_prefix(id_prefix)
                            if id_prefix and id_upper:
                                clauses.append("id_no >= ? AND id_no < ?")
                                params.extend([id_prefix, id_upper])
                        params.append(limit * 5)
                        for row in con.execute(
                            f"""
                            SELECT id_no, owner_name, address, phone
                            FROM housepro_new_people_address_lookup
                            WHERE {' AND '.join(clauses)}
                            LIMIT ?
                            """,
                            params,
                        ):
                            lookup_seen = True
                            owner_id = clean(row["id_no"])
                            owner_name = clean(row["owner_name"])
                            row_address = clean(row["address"])
                            if masked_id and not masked_id_matches(owner_id, masked_id):
                                continue
                            if hint_surname and not owner_name.startswith(hint_surname):
                                continue
                            if len(hint_text) > 1 and not is_masked_owner_name(hint_text) and owner_name != hint_text:
                                continue
                            if not (same_visit_address(address, row_address) or same_city_road_door(address, row_address)):
                                continue
                            key = (owner_id, owner_name, address_match_key(row_address))
                            if key in seen:
                                continue
                            seen.add(key)
                            clues.append({
                                "owner_name": owner_name,
                                "owner_id": owner_id,
                                "owner_id_masked": mask_id(owner_id),
                                "address": row_address,
                                "phone": display_phone_text(row["phone"]),
                                "source": "HousePro新買人檔地址熱索引",
                                "raw_db": HOUSEPRO_DB.name,
                            })
                            if len(clues) >= limit:
                                return clues
                    if clues:
                        return clues
                    if hint_surname and not masked_id:
                        return []
        except sqlite3.Error:
            pass
    for raw_db in [db for db in HOUSEPRO_RAW_DBS if db.exists()]:
        with _connect(raw_db) as con:
            id_prefix = masked_id_prefix(masked_id)
            id_upper = next_lexicographic_prefix(id_prefix)
            if id_prefix and id_upper:
                params: list[Any] = [id_prefix, id_upper]
                where = "CardID >= ? AND CardID < ?"
                if hint_surname:
                    where += " AND PName LIKE ?"
                    params.append(f"{hint_surname}%")
                for row in con.execute(
                    f"""
                    SELECT ID, PName, Birthday, Telc, TelF, TelM, TelB, CellPhone,
                           ADDRESS, CardID, NickName, Remarks
                    FROM new_people INDEXED BY idx_new_people_cardid
                    WHERE {where}
                    """,
                    params,
                ):
                    row_address = clean(row["ADDRESS"])
                    owner_id = clean(row["CardID"])
                    owner_name = clean(row["PName"])
                    if not masked_id_matches(owner_id, masked_id):
                        continue
                    if hint_surname and not owner_name.startswith(hint_surname):
                        continue
                    if not (same_visit_address(address, row_address) or same_city_road_door(address, row_address)):
                        continue
                    phone_values = [
                        display_phone_text(row["Telc"]),
                        display_phone_text(row["TelF"]),
                        display_phone_text(row["TelM"]),
                        display_phone_text(row["TelB"]),
                        display_phone_text(row["CellPhone"]),
                    ]
                    phone = next((p for p in phone_values if p), "")
                    key = (owner_id, owner_name, address_match_key(row_address))
                    if key in seen:
                        continue
                    seen.add(key)
                    clues.append({
                        "owner_name": owner_name,
                        "owner_id": owner_id,
                        "owner_id_masked": mask_id(owner_id),
                        "address": row_address,
                        "phone": phone,
                        "source": "HousePro raw new_people 同址戶政線索（身分證遮罩索引）",
                        "raw_db": raw_db.name,
                    })
                    if len(clues) >= limit:
                        return clues
                if clues:
                    return clues
                return []

            raw_roads = road_query_variants(road)
            raw_doors = door_query_variants(door)
            raw_where = f"({' OR '.join('ADDRESS LIKE ?' for _ in raw_roads)}) AND ({' OR '.join('ADDRESS LIKE ?' for _ in raw_doors)})"
            raw_params: list[Any] = [f"%{variant}%" for variant in raw_roads]
            raw_params.extend(f"%{variant}%" for variant in raw_doors)
            if hint_surname:
                raw_where = f"PName >= ? AND PName < ? AND ({raw_where})"
                raw_params.insert(0, next_lexicographic_prefix(hint_surname))
                raw_params.insert(0, hint_surname)
            raw_params.append(max(limit * 30, 300))
            from_clause = "new_people INDEXED BY idx_new_people_pname" if hint_surname else "new_people"
            for row in con.execute(
                f"""
                SELECT ID, PName, Birthday, Telc, TelF, TelM, TelB, CellPhone,
                       ADDRESS, CardID, NickName, Remarks
                FROM {from_clause}
                WHERE {raw_where}
                LIMIT ?
                """,
                raw_params,
            ):
                row_address = clean(row["ADDRESS"])
                if not (same_visit_address(address, row_address) or same_city_road_door(address, row_address)):
                    continue
                owner_name = clean(row["PName"])
                phone_values = [
                    display_phone_text(row["Telc"]),
                    display_phone_text(row["TelF"]),
                    display_phone_text(row["TelM"]),
                    display_phone_text(row["TelB"]),
                    display_phone_text(row["CellPhone"]),
                ]
                phone = next((p for p in phone_values if p), "")
                owner_id = clean(row["CardID"])
                link_note = ""
                if not owner_id and owner_name:
                    linked = con.execute(
                        """
                        SELECT CardID, NickName
                        FROM new_people
                        WHERE PName = ?
                          AND COALESCE(CardID, '') <> ''
                          AND (
                            (? <> '' AND (Telc = ? OR TelF = ? OR TelM = ? OR TelB = ? OR CellPhone = ?))
                            OR (? <> '' AND Remarks = ?)
                          )
                        ORDER BY
                          CASE WHEN NickName LIKE '付費名單%' THEN 0 ELSE 1 END,
                          ID
                        LIMIT 1
                        """,
                        (
                            owner_name,
                            phone,
                            phone,
                            phone,
                            phone,
                            phone,
                            phone,
                            clean(row["Remarks"]),
                            clean(row["Remarks"]),
                        ),
                    ).fetchone()
                    if linked:
                        owner_id = clean(linked["CardID"])
                        link_note = "；同名同電話/備註連到有身分證列"
                if masked_id and owner_id and not masked_id_matches(owner_id, masked_id):
                    continue
                key = (owner_id, owner_name, address_match_key(row_address))
                if key in seen:
                    continue
                seen.add(key)
                clues.append({
                    "owner_name": owner_name,
                    "owner_id": owner_id,
                    "owner_id_masked": mask_id(owner_id),
                    "address": row_address,
                    "phone": phone,
                    "source": f"HousePro raw new_people 同址戶政線索{link_note}",
                    "raw_db": raw_db.name,
                })
                if len(clues) >= limit:
                    return clues
    return clues


def owner_name_matches(data_owner: Any, query_owner: Any) -> bool:
    data_text = clean(data_owner)
    query_text = clean(query_owner)
    if not query_text:
        return True
    if data_text == query_text:
        return True
    if not data_text:
        return False
    tokens = [clean(part) for part in re.split(r"[、,，;/；]+", data_text) if clean(part)]
    if query_text in tokens:
        return True
    return bool(("、" in data_text or "," in data_text or "，" in data_text) and query_text in data_text)


def id_front4_back1(value: Any) -> tuple[str, str] | None:
    text = re.sub(r"[^A-Za-z0-9*＊]", "", clean(value)).upper()
    if "*" in text or "＊" in text:
        compact = text.replace("*", "").replace("＊", "")
        if len(compact) >= 5:
            return compact[:4], compact[-1]
    if len(text) == 5 and re.fullmatch(r"[A-Z][12]\d{3}", text):
        return text[:4], text[-1]
    return None


def full_id_matches_query(full_id: Any, query_id: Any) -> bool:
    full = re.sub(r"[^A-Za-z0-9]", "", clean(full_id)).upper()
    query = re.sub(r"[^A-Za-z0-9*＊]", "", clean(query_id)).upper()
    if not full or not query:
        return True
    if full == query:
        return True
    parts = id_front4_back1(query)
    if parts:
        prefix, suffix = parts
        return full.startswith(prefix) and full.endswith(suffix)
    return full.startswith(query)


def split_leading_name_from_address(text: str) -> tuple[str, str]:
    text = re.sub(r"\s+", " ", clean(text)).strip()
    if not text or not re.search(r"(路|街|大道|巷|弄|號)", text):
        return "", text
    city_match = re.search(r"(台北市|臺北市|新北市|桃園市|台中市|臺中市|台南市|臺南市|高雄市|彰化縣|新竹縣|苗栗縣|宜蘭縣|花蓮縣|台東縣|臺東縣)", text)
    if city_match and city_match.start() > 0:
        return text[: city_match.start()].strip(), text[city_match.start():].strip()
    spaced = re.match(r"^([\u4e00-\u9fff]{1,4})\s+(.+)$", text)
    if spaced and re.search(r"(路|街|大道|巷|弄|號)", spaced.group(2)):
        return spaced.group(1), spaced.group(2)
    return "", text


def parse_natural_search_query(q: Any) -> dict[str, str]:
    raw = normalize_section_alias_text(q)
    inferred_section, inferred_land_no = infer_common_section_land_query(raw)
    id_match = re.search(r"[A-Za-z][0-9*＊]{2,9}", raw)
    section_code_land_match = re.search(
        r"([%\u4e00-\u9fff\d]{1,10}段)\s*(?:\([0-9A-Za-z]{3,6}\)\s*)?([0-9０-９]{1,4}(?:[-－之][0-9０-９]{1,4})?)\s*地號",
        raw,
    ) or re.search(
        r"([%\u4e00-\u9fff\d]{1,10}段)\s*\([0-9A-Za-z]{3,6}\)\s*([0-9０-９]{1,4}(?:[-－之][0-9０-９]{1,4})?)",
        raw,
    )
    land_match = section_code_land_match or re.search(r"([%\u4e00-\u9fff\d]{1,10}段)\s*([0-9０-９]{1,4}(?:[-－之][0-9０-９]{1,4})?)?", raw)
    if land_match and not section_code_land_match and any(token in land_match.group(1) for token in ("路", "街", "大道", "巷", "弄")):
        land_match = None
    residue = raw
    for match in (id_match, land_match):
        if match:
            residue = residue.replace(match.group(0), " ")
    if inferred_section and inferred_land_no:
        residue = " "
    name = ""
    address = ""
    if re.search(r"(路|街|大道|巷|弄|號)", residue):
        name, address = split_leading_name_from_address(residue)
    else:
        name = re.sub(r"[^一-龥A-Za-z0-9]", "", residue).strip()
    if name.endswith(("先生", "小姐", "女士", "太太")) and len(name) <= 4:
        name = name[:1]
    if len(name) > 6:
        name = ""
    return {
        "name": name,
        "id_no": re.sub(r"[^A-Za-z0-9*＊]", "", clean(id_match.group(0))).upper() if id_match else "",
        "address": address,
        "section": inferred_section or (normalize_section_alias_text(land_match.group(1)) if land_match else ""),
        "land_no": inferred_land_no or (norm_land_no(land_match.group(2)) if land_match and land_match.group(2) else ""),
    }


def looks_like_phone(value: Any) -> bool:
    text = clean(value)
    if not text or text == "-1":
        return False
    if re.fullmatch(r"\d{3,5}[-－]\d{3,5}(?:地號)?", text):
        return False
    digits = re.sub(r"\D+", "", text)
    if not digits or len(set(digits)) <= 2:
        return False
    if digits.startswith("09") and len(digits) == 10:
        return True
    if digits.startswith("0") and 8 <= len(digits) <= 11:
        return True
    return False


def display_phone_text(value: Any) -> str:
    text = clean(value)
    if not text:
        return ""
    phones: list[str] = []
    for part in re.split(r"[、,，;/\s]+", text):
        part = clean(part)
        if part and looks_like_phone(part) and part not in phones:
            phones.append(part)
    if phones:
        return " / ".join(phones)
    return text if looks_like_phone(text) else ""


def dedupe_lookup_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str, str, str, str, str]] = set()
    for item in items:
        item["owner_name"] = canonical_owner_name_for_id(clean(item.get("owner_id")), clean(item.get("owner_name")))
        key = (
            clean(item.get("type")),
            clean(item.get("city")),
            clean(item.get("district")),
            re.sub(r"\([^)]*\)", "", clean(item.get("section"))),
            clean(item.get("sub_section")),
            norm_land_no(clean(item.get("land_no"))),
            clean(item.get("owner_id")) or clean(item.get("owner_id_masked")),
            clean(item.get("owner_name")),
            address_match_key(item.get("address")),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def active_contact_phones(owner_id: str = "") -> list[str]:
    owner_id = clean(owner_id)
    phones: list[str] = []
    if not (ACTIVE_V2_DB.exists() and is_full_owner_id(owner_id)):
        return phones
    with _connect(ACTIVE_V2_DB) as con:
        for row in con.execute(
            """
            SELECT value, normalized_value
            FROM active_contact_methods
            WHERE id_no=?
              AND kind IN ('phone', 'mobile')
              AND COALESCE(value, normalized_value, '') <> ''
            ORDER BY
              CASE source_tier WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END,
              CASE confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
              kind
            LIMIT 20
            """,
            (owner_id,),
        ):
            phone = clean(row["value"] or row["normalized_value"])
            if phone and looks_like_phone(phone) and phone not in phones:
                phones.append(phone)
    return phones


def likely_home_share_payload(
    *,
    point_type: str = "",
    source_label: str = "",
    city: str = "",
    district: str = "",
    category: str = "",
    area_ping: Any = "",
    address: str = "",
) -> dict[str, Any]:
    if clean(point_type) != "landlord":
        return {"likely_home_share": False, "value_label": ""}
    text = " ".join([clean(source_label), clean(category)])
    if not any(token in text for token in ("土地雜", "建物", "已蓋", "住家")):
        return {"likely_home_share": False, "value_label": ""}
    try:
        area_value = float(clean(area_ping).replace(",", "")) if clean(area_ping) else 0.0
    except ValueError:
        area_value = 0.0
    addr_key = address_match_key(address)
    same_admin = bool(clean(city) and clean(district) and clean(city) in addr_key and clean(district) in addr_key)
    if same_admin and (area_value == 0.0 or area_value <= 80.0):
        return {"likely_home_share": True, "value_label": "疑似住家/已蓋"}
    return {"likely_home_share": False, "value_label": ""}


def apply_surface_note(item: dict[str, Any]) -> None:
    note = land_surface_note_payload(
        city=item.get("city", ""),
        district=item.get("district", ""),
        section=item.get("section", ""),
        land_no=item.get("land_no", ""),
    )
    item.update(note)
    if note.get("surface_status") == "疑似已蓋/需確認":
        item["likely_home_share"] = True
        item["value_label"] = "疑似已蓋/需確認"


def parse_area_ping(value: Any) -> float:
    text = clean(value).replace(",", "")
    if not text:
        return 0.0
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return 0.0
    try:
        return float(match.group(0))
    except ValueError:
        return 0.0


def min_area_threshold(value: Any) -> float:
    area = parse_area_ping(value)
    allowed = {0, 50, 100, 200, 300, 500}
    return area if int(area) in allowed else 0.0


def meets_min_area(item: dict[str, Any], min_area_ping: float) -> bool:
    if min_area_ping <= 0:
        return True
    area = parse_area_ping(item.get("max_area_ping") or item.get("area_ping"))
    return area >= min_area_ping


def norm_land_no(value: str) -> str:
    text = clean(value).replace("地號", "")
    if not text:
        return ""
    if "-" in text:
        a, b = text.split("-", 1)
        if a.isdigit() and b.isdigit():
            return f"{int(a):04d}-{int(b):04d}"
    if text.isdigit():
        return f"{int(text):04d}-0000"
    return text


def norm_section_key(value: Any) -> str:
    return re.sub(r"\([^)]*\)", "", normalize_section_alias_text(value)).replace(" ", "")


def land_surface_key(*, city: Any = "", district: Any = "", section: Any = "", land_no: Any = "") -> str:
    parts = [
        clean(city).replace("臺", "台"),
        clean(district),
        norm_section_key(section),
        norm_land_no(clean(land_no)),
    ]
    return "|".join(parts) if all(parts) else ""


def land_surface_note_payload(
    *,
    city: Any = "",
    district: Any = "",
    section: Any = "",
    land_no: Any = "",
) -> dict[str, Any]:
    key = land_surface_key(city=city, district=district, section=section, land_no=land_no)
    if not key or not CACHE_DB.exists():
        return {"surface_status": "", "surface_reason": "", "surface_source": ""}
    try:
        with _connect(CACHE_DB) as con:
            row = con.execute(
                """
                SELECT status, reason, evidence_source
                FROM mobile_land_surface_observations
                WHERE land_key=? AND active=1
                """,
                (key,),
            ).fetchone()
            if not row:
                row = con.execute(
                    """
                    SELECT status, reason, source_label AS evidence_source
                    FROM land_built_surface_sort_candidates
                    WHERE land_key=? AND status='疑似已蓋/需確認'
                      AND run_id=(
                          SELECT MAX(run_id)
                          FROM land_built_surface_sort_candidates
                          WHERE source_scope='mobile_visit_address_assets/all'
                      )
                    ORDER BY reason DESC
                    LIMIT 1
                    """,
                    (key,),
                ).fetchone()
    except sqlite3.Error:
        row = None
    if not row:
        return {"surface_status": "", "surface_reason": "", "surface_source": ""}
    return {
        "surface_status": clean(row["status"]),
        "surface_reason": clean(row["reason"]),
        "surface_source": clean(row["evidence_source"]),
    }


def land_no_query_variants(value: Any) -> list[str]:
    land_no = norm_land_no(clean(value))
    if not land_no:
        return []
    variants = [land_no]
    if not land_no.endswith("地號"):
        variants.append(f"{land_no}地號")
    return list(dict.fromkeys(variants))


def mask_id(value: str) -> str:
    text = clean(value)
    if len(text) >= 10 and text[0].isalpha():
        return text[:4] + "***" + text[-3:]
    return text


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


VISIT_STATUSES = {
    "",
    "未拜訪",
    "已拜訪",
    "再訪",
    "有意願",
    "無意願",
    "電話聯絡",
    "待確認",
}


def visit_key_for(
    *,
    point_id: str = "",
    owner_id: str = "",
    owner_name: str = "",
    address: str = "",
    city: str = "",
    district: str = "",
    section: str = "",
    sub_section: str = "",
    land_no: str = "",
) -> str:
    address_key = address_match_key(address)
    clean_point = clean(point_id)
    if clean_point.startswith("master_addr_"):
        parts = ["address_point", clean_point, address_key]
    elif address_key:
        parts = ["address", address_key]
    else:
        parts = [
            "asset",
            clean_point,
            clean(owner_id),
            clean(owner_name),
            clean(city),
            clean(district),
            clean(section),
            clean(sub_section),
            norm_land_no(clean(land_no)),
        ]
    raw = "|".join(parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def visit_log_payload(row: sqlite3.Row | None) -> dict[str, Any]:
    if not row:
        return {
            "status": "",
            "note": "",
            "visit_count": 0,
            "last_visit_at": "",
            "next_action_at": "",
            "updated_at": "",
        }
    return {
        "status": clean(row["status"]),
        "note": clean(row["note"]),
        "visit_count": int(row["visit_count"] or 0),
        "last_visit_at": clean(row["last_visit_at"]),
        "next_action_at": clean(row["next_action_at"]),
        "updated_at": clean(row["updated_at"]),
    }


def get_visit_log(**kwargs: Any) -> dict[str, Any]:
    key = visit_key_for(**{name: clean(value) for name, value in kwargs.items()})
    con = None
    try:
        con = _connect(CACHE_DB)
        row = con.execute("SELECT * FROM mobile_visit_logs WHERE visit_key=?", (key,)).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        if con is not None:
            con.close()
    payload = visit_log_payload(row)
    payload["visit_key"] = key
    return payload


def save_visit_log(data: dict[str, Any]) -> dict[str, Any]:
    ensure_cache()
    status = clean(data.get("status"))
    if status not in VISIT_STATUSES:
        raise ValueError("不支援的拜訪狀態")
    note = clean(data.get("note"))[:1200]
    next_action_at = clean(data.get("next_action_at"))[:40]
    mark_visited = bool(data.get("mark_visited"))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    fields = {
        "point_id": clean(data.get("point_id")),
        "owner_name": clean(data.get("owner_name")),
        "owner_id": clean(data.get("owner_id")),
        "address": clean(data.get("address")),
        "city": clean(data.get("city")),
        "district": clean(data.get("district")),
        "section": clean(data.get("section")),
        "sub_section": clean(data.get("sub_section")),
        "land_no": clean(data.get("land_no")),
    }
    visit_key = visit_key_for(**fields)
    con = _connect(CACHE_DB, readonly=False)
    try:
        existing = con.execute("SELECT * FROM mobile_visit_logs WHERE visit_key=?", (visit_key,)).fetchone()
        visit_count = int(existing["visit_count"] or 0) if existing else 0
        last_visit_at = clean(existing["last_visit_at"]) if existing else ""
        if mark_visited or status == "已拜訪":
            visit_count += 1
            last_visit_at = now
            if not status:
                status = "已拜訪"
        con.execute(
            """
            INSERT INTO mobile_visit_logs(
                visit_key, point_id, owner_name, owner_id, address, city, district, section,
                sub_section, land_no, status, note, visit_count, last_visit_at, next_action_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(visit_key) DO UPDATE SET
                point_id=excluded.point_id,
                owner_name=excluded.owner_name,
                owner_id=excluded.owner_id,
                address=excluded.address,
                city=excluded.city,
                district=excluded.district,
                section=excluded.section,
                sub_section=excluded.sub_section,
                land_no=excluded.land_no,
                status=excluded.status,
                note=excluded.note,
                visit_count=excluded.visit_count,
                last_visit_at=excluded.last_visit_at,
                next_action_at=excluded.next_action_at,
                updated_at=excluded.updated_at
            """,
            (
                visit_key,
                fields["point_id"],
                fields["owner_name"],
                fields["owner_id"],
                fields["address"],
                fields["city"],
                fields["district"],
                fields["section"],
                fields["sub_section"],
                fields["land_no"],
                status,
                note,
                visit_count,
                last_visit_at,
                next_action_at,
                now,
                now,
            ),
        )
        row = con.execute("SELECT * FROM mobile_visit_logs WHERE visit_key=?", (visit_key,)).fetchone()
        con.commit()
    finally:
        con.close()
    payload = visit_log_payload(row)
    payload["visit_key"] = visit_key
    return payload


def ensure_cache() -> None:
    CACHE_DB.parent.mkdir(parents=True, exist_ok=True)
    with _connect(CACHE_DB, readonly=False) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS mobile_visit_points (
                point_id TEXT PRIMARY KEY,
                point_type TEXT NOT NULL,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                city TEXT,
                district TEXT,
                section TEXT,
                sub_section TEXT,
                land_no TEXT,
                owner_name TEXT,
                owner_id TEXT,
                address TEXT,
                phone TEXT,
                source_label TEXT,
                source_ref TEXT,
                asset_count INTEGER DEFAULT 0,
                has_building INTEGER DEFAULT 0,
                geocode_provider TEXT,
                geocode_confidence TEXT,
                geocode_note TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        existing_cols = {row[1] for row in con.execute("PRAGMA table_info(mobile_visit_points)").fetchall()}
        for col_name, col_type in (
            ("geocode_provider", "TEXT"),
            ("geocode_confidence", "TEXT"),
            ("geocode_note", "TEXT"),
            ("max_area_ping", "REAL DEFAULT 0"),
            ("large_asset_count_50", "INTEGER DEFAULT 0"),
            ("large_asset_count_100", "INTEGER DEFAULT 0"),
            ("large_asset_count_200", "INTEGER DEFAULT 0"),
            ("large_asset_count_300", "INTEGER DEFAULT 0"),
            ("large_asset_count_500", "INTEGER DEFAULT 0"),
            ("area_source", "TEXT"),
            ("area_confidence", "TEXT"),
            ("asset_grade", "TEXT"),
            ("asset_grade_label", "TEXT"),
            ("asset_marker_color", "TEXT"),
            ("asset_grade_reason", "TEXT"),
        ):
            if col_name not in existing_cols:
                con.execute(f"ALTER TABLE mobile_visit_points ADD COLUMN {col_name} {col_type}")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_points_lat_lng ON mobile_visit_points(lat, lng)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_points_owner ON mobile_visit_points(owner_id, owner_name)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_points_land ON mobile_visit_points(section, land_no)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_points_max_area ON mobile_visit_points(max_area_ping)")
        asset_cols = {row[1] for row in con.execute("PRAGMA table_info(mobile_visit_address_assets)").fetchall()}
        for col_name, col_type in (
            ("area_source", "TEXT"),
            ("area_confidence", "TEXT"),
            ("owner_identity_source", "TEXT"),
        ):
            if asset_cols and col_name not in asset_cols:
                con.execute(f"ALTER TABLE mobile_visit_address_assets ADD COLUMN {col_name} {col_type}")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_assets_land ON mobile_visit_address_assets(section, land_no)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_assets_address ON mobile_visit_address_assets(address_key)")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS mobile_masked_owner_resolutions (
                resolution_key TEXT PRIMARY KEY,
                city TEXT,
                district TEXT,
                section TEXT,
                sub_section TEXT,
                land_no TEXT,
                masked_name TEXT,
                address_key TEXT,
                status TEXT NOT NULL,
                owner_name TEXT,
                owner_id TEXT,
                phones TEXT,
                candidate_count INTEGER DEFAULT 0,
                matched_count INTEGER DEFAULT 0,
                source TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_masked_owner_resolutions_status ON mobile_masked_owner_resolutions(status)")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS mobile_visit_logs (
                visit_key TEXT PRIMARY KEY,
                point_id TEXT,
                owner_name TEXT,
                owner_id TEXT,
                address TEXT,
                city TEXT,
                district TEXT,
                section TEXT,
                sub_section TEXT,
                land_no TEXT,
                status TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                visit_count INTEGER NOT NULL DEFAULT 0,
                last_visit_at TEXT,
                next_action_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_logs_point ON mobile_visit_logs(point_id)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_logs_owner ON mobile_visit_logs(owner_id, owner_name)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_logs_updated ON mobile_visit_logs(updated_at)")
        con.commit()


def refresh_point_area_summaries() -> None:
    if not CACHE_DB.exists():
        return
    ensure_cache()
    with _connect(CACHE_DB, readonly=False) as con:
        con.execute(
            """
            WITH asset_area AS (
                SELECT
                    address_key,
                    MAX(CAST(REPLACE(area_ping, ',', '') AS REAL)) AS max_area_ping,
                    SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 50 THEN 1 ELSE 0 END) AS c50,
                    SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 100 THEN 1 ELSE 0 END) AS c100,
                    SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 200 THEN 1 ELSE 0 END) AS c200,
                    SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 300 THEN 1 ELSE 0 END) AS c300,
                    SUM(CASE WHEN CAST(REPLACE(area_ping, ',', '') AS REAL) >= 500 THEN 1 ELSE 0 END) AS c500
                FROM mobile_visit_address_assets
                WHERE COALESCE(area_ping, '') <> ''
                GROUP BY address_key
            )
            UPDATE mobile_visit_points
            SET
                max_area_ping = COALESCE((SELECT max_area_ping FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
                large_asset_count_50 = COALESCE((SELECT c50 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
                large_asset_count_100 = COALESCE((SELECT c100 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
                large_asset_count_200 = COALESCE((SELECT c200 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
                large_asset_count_300 = COALESCE((SELECT c300 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0),
                large_asset_count_500 = COALESCE((SELECT c500 FROM asset_area WHERE asset_area.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')), 0)
            WHERE point_id LIKE 'master_addr_%'
            """
        )
        con.commit()


def source_available() -> dict[str, bool]:
    return {
        "master_db": MASTER_DB.exists() and MASTER_DB.stat().st_size > 0,
        "housepro_db": INCLUDE_HOUSEPRO and HOUSEPRO_DB.exists() and HOUSEPRO_DB.stat().st_size > 0,
        "coordinate_cache": CACHE_DB.exists(),
    }


def webclip_profile() -> str:
    app_url = f"{PUBLIC_BASE_URL}/"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>PayloadContent</key>
    <array>
        <dict>
            <key>FullScreen</key>
            <true/>
            <key>IsRemovable</key>
            <true/>
            <key>Label</key>
            <string>老蕭土地拜訪地圖</string>
            <key>PayloadDescription</key>
            <string>把老蕭土地拜訪地圖加入 iPhone 主畫面。</string>
            <key>PayloadDisplayName</key>
            <string>老蕭土地拜訪地圖</string>
            <key>PayloadIdentifier</key>
            <string>com.laoxiao.land.visitmap.webclip</string>
            <key>PayloadType</key>
            <string>com.apple.webClip.managed</string>
            <key>PayloadUUID</key>
            <string>2B13EF6F-C861-43A5-99AA-1158407538B8</string>
            <key>PayloadVersion</key>
            <integer>1</integer>
            <key>Precomposed</key>
            <true/>
            <key>URL</key>
            <string>{html.escape(app_url)}</string>
        </dict>
    </array>
    <key>PayloadDescription</key>
    <string>老蕭土地拜訪地圖 iPhone 桌面入口。</string>
    <key>PayloadDisplayName</key>
    <string>老蕭土地拜訪地圖</string>
    <key>PayloadIdentifier</key>
    <string>com.laoxiao.land.visitmap.profile</string>
    <key>PayloadOrganization</key>
    <string>名揚</string>
    <key>PayloadRemovalDisallowed</key>
    <false/>
    <key>PayloadType</key>
    <string>Configuration</string>
    <key>PayloadUUID</key>
    <string>A505E12F-6568-4D45-9E07-FA617F90F09E</string>
    <key>PayloadVersion</key>
    <integer>1</integer>
</dict>
</plist>
"""


def ca_profile() -> str:
    cert_data = CA_CERT_DER.read_bytes()
    encoded = "\n".join(
        html.escape(__import__("base64").b64encode(cert_data).decode("ascii"))[i : i + 64]
        for i in range(0, len(__import__("base64").b64encode(cert_data).decode("ascii")), 64)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>PayloadContent</key>
    <array>
        <dict>
            <key>PayloadCertificateFileName</key>
            <string>laoxiao-map-ca.crt</string>
            <key>PayloadContent</key>
            <data>
{encoded}
            </data>
            <key>PayloadDescription</key>
            <string>信任老蕭土地拜訪地圖的本機 HTTPS 憑證。</string>
            <key>PayloadDisplayName</key>
            <string>老蕭土地拜訪地圖 HTTPS 憑證</string>
            <key>PayloadIdentifier</key>
            <string>com.laoxiao.land.visitmap.ca</string>
            <key>PayloadType</key>
            <string>com.apple.security.root</string>
            <key>PayloadUUID</key>
            <string>C1D0682C-7501-4434-A9F3-6F8579D99D2B</string>
            <key>PayloadVersion</key>
            <integer>1</integer>
        </dict>
    </array>
    <key>PayloadDescription</key>
    <string>老蕭土地拜訪地圖本機 HTTPS 信任憑證。</string>
    <key>PayloadDisplayName</key>
    <string>老蕭地圖 HTTPS 憑證</string>
    <key>PayloadIdentifier</key>
    <string>com.laoxiao.land.visitmap.ca.profile</string>
    <key>PayloadOrganization</key>
    <string>名揚</string>
    <key>PayloadRemovalDisallowed</key>
    <false/>
    <key>PayloadType</key>
    <string>Configuration</string>
    <key>PayloadUUID</key>
    <string>834A2048-F4BA-4D87-A110-B9C0B4E70D33</string>
    <key>PayloadVersion</key>
    <integer>1</integer>
</dict>
</plist>
"""


def nearby_points(lat: float, lng: float, radius_m: int, mode: str, include_buildings: bool, min_area_ping: float = 0.0) -> list[dict[str, Any]]:
    ensure_cache()
    radius_m = max(50, min(radius_m, MAX_RADIUS_M))
    # Bounding box first; exact Haversine second.
    lat_delta = radius_m / 111320.0
    lng_delta = radius_m / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    params: list[Any] = [lat - lat_delta, lat + lat_delta, lng - lng_delta, lng + lng_delta]
    clauses = ["lat BETWEEN ? AND ?", "lng BETWEEN ? AND ?"]
    if mode == "land":
        clauses.append("point_type = 'land'")
    else:
        clauses.append("point_type = 'landlord'")
    if not include_buildings:
        clauses.append("has_building = 0")
    if min_area_ping > 0:
        clauses.append("COALESCE(max_area_ping, 0) >= ?")
        params.append(min_area_ping)
    with _connect(CACHE_DB) as con:
        rows = con.execute(
            f"""
            SELECT *
            FROM mobile_visit_points
            WHERE {" AND ".join(clauses)}
            LIMIT ?
            """,
            [*params, MAX_RESULTS * 3],
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        d = haversine_m(lat, lng, float(row["lat"]), float(row["lng"]))
        if d <= radius_m:
            out.append(point_payload(row, d, enrich_identity=False))
    out.sort(key=lambda item: (item["distance_m"], item.get("owner_name") or ""))
    return out[:MAX_RESULTS]


def point_payload(row: sqlite3.Row, distance_m: float | None = None, enrich_identity: bool = True) -> dict[str, Any]:
    owner_name = clean(row["owner_name"])
    owner_id = clean(row["owner_id"])
    phone = clean(row["phone"])
    identity_source = ""
    resolved_display_id = ""
    resolved_display_phone = ""
    original_masked_tokens = re.findall(r"[\u4e00-\u9fff][＊*]{1,4}", owner_name)
    if not is_full_owner_id(owner_id) and original_masked_tokens:
        replaced_name = owner_name
        resolved_tokens: list[dict[str, Any]] = []
        for token in original_masked_tokens[:4]:
            identity = resolve_masked_land_owner(
                city=clean(row["city"]),
                district=clean(row["district"]),
                section=clean(row["section"]),
                sub_section=clean(row["sub_section"]),
                land_no=clean(row["land_no"]),
                masked_name=token,
                masked_id=owner_id,
                address=clean(row["address"]),
                allow_raw_same_address=False,
            )
            if identity.get("owner_name"):
                replaced_name = replaced_name.replace(token, clean(identity.get("owner_name")), 1)
                resolved_tokens.append(identity)
        if replaced_name != owner_name:
            owner_name = replaced_name
            identity_source = "HousePro土地鍵快速補全遮罩顯示"
            if len(resolved_tokens) == 1 and re.fullmatch(r"[\u4e00-\u9fff]+", owner_name):
                resolved_display_id = clean(resolved_tokens[0].get("owner_id"))
                phones = resolved_tokens[0].get("phones") or []
                resolved_display_phone = phones[0] if phones else ""
    single_masked_owner = len(original_masked_tokens) == 1 and clean(row["owner_name"]) == original_masked_tokens[0]
    if enrich_identity and not is_full_owner_id(owner_id) and is_masked_owner_name(clean(row["owner_name"])) and single_masked_owner:
        if not owner_id:
            resolved_identity = resolve_masked_land_owner(
                city=clean(row["city"]),
                district=clean(row["district"]),
                section=clean(row["section"]),
                sub_section=clean(row["sub_section"]),
                land_no=clean(row["land_no"]),
                masked_name=clean(row["owner_name"]),
                address=clean(row["address"]),
                allow_raw_same_address=False,
            )
            if not resolved_identity.get("owner_id"):
                resolved_identity = resolve_title_owner_by_land_household(
                    city=clean(row["city"]),
                    district=clean(row["district"]),
                    section=clean(row["section"]),
                    sub_section=clean(row["sub_section"]),
                    land_no=clean(row["land_no"]),
                    masked_name=clean(row["owner_name"]),
                    address=clean(row["address"]),
                )
                if not resolved_identity.get("owner_id"):
                    resolved_identity = confirmed_same_address_identity(
                        clean(row["address"]),
                        clean(row["owner_name"]),
                        exclude_owner_id=owner_id,
                    )
        else:
            resolved_identity = resolve_masked_land_owner(
                city=clean(row["city"]),
                district=clean(row["district"]),
                section=clean(row["section"]),
                sub_section=clean(row["sub_section"]),
                land_no=clean(row["land_no"]),
                masked_name=owner_name,
                masked_id=owner_id,
                address=clean(row["address"]),
                allow_raw_same_address=False,
            )
            if not resolved_identity.get("owner_id"):
                resolved_identity = confirmed_same_address_identity(
                    clean(row["address"]),
                    owner_name,
                    exclude_owner_id=owner_id,
                )
        if resolved_identity.get("owner_id"):
            owner_name = clean(resolved_identity.get("owner_name")) or owner_name
            owner_id = clean(resolved_identity.get("owner_id"))
            identity_source = clean(resolved_identity.get("source"))
            phones = resolved_identity.get("phones") or []
            phone = phone or (phones[0] if phones else "")
    if not owner_id and resolved_display_id:
        owner_id = resolved_display_id
    if not phone and resolved_display_phone:
        phone = resolved_display_phone
    owner_name = canonical_owner_name_for_id(owner_id, owner_name)
    if enrich_identity and re.search(r"[\u4e00-\u9fff](?:先生|小姐|女士|太太)", owner_name):
        replaced_name = owner_name
        title_identities = []
        for token in re.findall(r"[\u4e00-\u9fff](?:先生|小姐|女士|太太)", owner_name):
            identity = resolve_title_owner_by_land_household(
                city=clean(row["city"]),
                district=clean(row["district"]),
                section=clean(row["section"]),
                sub_section=clean(row["sub_section"]),
                land_no=clean(row["land_no"]),
                masked_name=token,
                address=clean(row["address"]),
            )
            if not identity.get("owner_id"):
                identity = confirmed_same_address_identity(clean(row["address"]), token)
            if identity.get("owner_name"):
                replaced_name = replaced_name.replace(token, clean(identity.get("owner_name")))
                title_identities.append(identity)
        if replaced_name != owner_name:
            owner_name = replaced_name
            identity_source = identity_source or "同拜訪地址已確認身份承接"
            if not owner_id and len(title_identities) == 1 and is_masked_owner_name(clean(row["owner_name"])):
                identity = title_identities[0]
                owner_id = clean(identity.get("owner_id"))
                phone = phone or display_phone_text(identity.get("phone"))
    payload = {
        "point_id": row["point_id"],
        "type": row["point_type"],
        "lat": row["lat"],
        "lng": row["lng"],
        "distance_m": round(distance_m, 1) if distance_m is not None else None,
        "city": clean(row["city"]),
        "district": clean(row["district"]),
        "section": clean(row["section"]),
        "sub_section": clean(row["sub_section"]),
        "land_no": clean(row["land_no"]),
        "owner_name": owner_name,
        "owner_id": owner_id,
        "owner_id_masked": mask_id(owner_id),
        "address": clean(row["address"]),
        "phone": phone,
        "source": clean(row["source_label"]),
        "asset_count": int(row["asset_count"] or 0),
        "has_building": bool(row["has_building"]),
        "max_area_ping": round(float(row["max_area_ping"] or 0), 2) if "max_area_ping" in row.keys() else 0,
        "large_asset_count_50": int(row["large_asset_count_50"] or 0) if "large_asset_count_50" in row.keys() else 0,
        "large_asset_count_100": int(row["large_asset_count_100"] or 0) if "large_asset_count_100" in row.keys() else 0,
        "large_asset_count_200": int(row["large_asset_count_200"] or 0) if "large_asset_count_200" in row.keys() else 0,
        "large_asset_count_300": int(row["large_asset_count_300"] or 0) if "large_asset_count_300" in row.keys() else 0,
        "large_asset_count_500": int(row["large_asset_count_500"] or 0) if "large_asset_count_500" in row.keys() else 0,
        "asset_grade": clean(row["asset_grade"]) if "asset_grade" in row.keys() else "normal",
        "asset_grade_label": clean(row["asset_grade_label"]) if "asset_grade_label" in row.keys() else "一般",
        "asset_marker_color": clean(row["asset_marker_color"]) if "asset_marker_color" in row.keys() else "#2563eb",
        "asset_grade_reason": clean(row["asset_grade_reason"]) if "asset_grade_reason" in row.keys() else "",
        "identity_source": identity_source,
        "geocode_provider": clean(row["geocode_provider"]) if "geocode_provider" in row.keys() else "",
        "geocode_confidence": clean(row["geocode_confidence"]) if "geocode_confidence" in row.keys() else "",
        "geocode_note": clean(row["geocode_note"]) if "geocode_note" in row.keys() else "",
    }
    payload.update(likely_home_share_payload(
        point_type=payload["type"],
        source_label=payload["source"],
        city=payload["city"],
        district=payload["district"],
        address=payload["address"],
    ))
    apply_surface_note(payload)
    payload["visit_log"] = get_visit_log(
        point_id=payload["point_id"] if str(payload["point_id"]).startswith("master_addr_") else "",
        address=payload["address"],
        city=payload["city"],
        district=payload["district"],
    )
    return payload


def cache_lookup(q: str, include_buildings: bool, min_area_ping: float = 0.0, limit: int = 80) -> list[dict[str, Any]]:
    query = clean(q)
    query_key = address_match_key(query)
    query_road, query_door = road_door_terms(query)
    fuzzy_address_query = bool(query_road and query_door)
    simple_person_query = bool(re.fullmatch(r"[\u4e00-\u9fff]{2,6}", query)) and not any(
        token in query for token in ("市", "區", "鄉", "鎮", "段", "路", "街", "巷", "弄", "號")
    )
    if not (query_key and CACHE_DB.exists()):
        return []
    ensure_cache()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    with _connect(CACHE_DB) as con:
        if simple_person_query:
            for row in con.execute(
                """
                SELECT *
                FROM mobile_visit_points
                WHERE (? OR has_building = 0)
                  AND (owner_name = ? OR owner_id = ?)
                ORDER BY city, district, section, sub_section, land_no, owner_name
                LIMIT ?
                """,
                (1 if include_buildings else 0, query, query, min(limit * 4, 500)),
            ):
                point_id = clean(row["point_id"])
                if point_id in seen:
                    continue
                seen.add(point_id)
                item = point_payload(row)
                if owner_name_matches(item.get("owner_name"), query):
                    item["matched_owner_name"] = query
                if not meets_min_area(item, min_area_ping):
                    continue
                out.append(item)
                if len(out) >= limit:
                    break
            return out
        scan_clauses = ["(? OR has_building = 0)"]
        scan_params: list[Any] = [1 if include_buildings else 0]
        if min_area_ping > 0:
            scan_clauses.append("COALESCE(max_area_ping, 0) >= ?")
            scan_params.append(min_area_ping)
        section_only_query = bool("段" in query) and not any(token in query for token in ("路", "街", "巷", "弄", "號"))
        if section_only_query:
            section_variants = text_alias_variants(query)
            scan_clauses.append(
                "(" + " OR ".join("(section LIKE ? OR sub_section LIKE ?)" for _ in section_variants) + ")"
            )
            for variant in section_variants:
                pattern = wildcard_like_pattern(variant)
                scan_params.extend([pattern, pattern])
        for row in con.execute(
            f"""
            SELECT *
            FROM mobile_visit_points
            WHERE {' AND '.join(scan_clauses)}
            ORDER BY city, district, section, sub_section, land_no, owner_name
            LIMIT 60000
            """,
            scan_params,
        ):
            haystack = "|".join(
                address_match_key(row[field])
                for field in ("city", "district", "section", "sub_section", "land_no", "owner_name", "owner_id", "address")
            )
            if query_key not in haystack and not (fuzzy_address_query and same_visit_address(query, row["address"])):
                continue
            point_id = clean(row["point_id"])
            if point_id in seen:
                continue
            seen.add(point_id)
            item = point_payload(row, enrich_identity=fuzzy_address_query or simple_person_query)
            if simple_person_query and owner_name_matches(item.get("owner_name"), query):
                item["matched_owner_name"] = query
            if not meets_min_area(item, min_area_ping):
                continue
            out.append(item)
            if len(out) >= limit:
                break
    return out


def parsed_cache_lookup(parsed: dict[str, str], include_buildings: bool, min_area_ping: float = 0.0, limit: int = 80) -> list[dict[str, Any]]:
    if not CACHE_DB.exists():
        return []
    name = clean(parsed.get("name"))
    id_no = clean(parsed.get("id_no"))
    address = clean(parsed.get("address"))
    section = clean(parsed.get("section"))
    land_no = norm_land_no(parsed.get("land_no"))
    if not any((name, id_no, address, section, land_no)):
        return []
    address_road, address_door = road_door_terms(address)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    ensure_cache()
    with _connect(CACHE_DB) as con:
        clauses = ["(? OR has_building = 0)"]
        values: list[Any] = [1 if include_buildings else 0]
        if name:
            clauses.append("owner_name LIKE ?")
            values.append(f"{name}%")
        if id_no:
            parts = id_front4_back1(id_no)
            if parts:
                prefix, suffix = parts
                clauses.append("owner_id LIKE ?")
                values.append(f"{prefix}%{suffix}")
            else:
                clauses.append("owner_id LIKE ?")
                values.append(f"{id_no}%")
        if section:
            section_variants = strict_text_alias_variants(section) if land_no else text_alias_variants(section)
            clauses.append(
                "("
                + " OR ".join("(section LIKE ? OR sub_section LIKE ?)" for _ in section_variants)
                + ")"
            )
            for variant in section_variants:
                pattern = wildcard_like_pattern(variant)
                values.extend([pattern, pattern])
        if land_no:
            land_no_variants = land_no_query_variants(land_no)
            clauses.append("(" + " OR ".join("land_no = ?" for _ in land_no_variants) + ")")
            values.extend(land_no_variants)
        if address and address_road:
            road_variants = road_query_variants(address_road)
            clauses.append("(" + " OR ".join("address LIKE ?" for _ in road_variants) + ")")
            values.extend(f"%{variant}%" for variant in road_variants)
        if address and address_door:
            door_variants = door_query_variants(address_door)
            clauses.append("(" + " OR ".join("address LIKE ?" for _ in door_variants) + ")")
            values.extend(f"%{variant}%" for variant in door_variants)
        sql = f"""
            SELECT *
            FROM mobile_visit_points
            WHERE {' AND '.join(clauses)}
            ORDER BY city, district, section, sub_section, land_no, owner_name
            LIMIT ?
        """
        values.append(min(limit * 8, 800))
        for row in con.execute(sql, values):
            if address:
                row_address = clean(row["address"])
                if address_road and address_door:
                    if not same_visit_address(address, row_address):
                        continue
                elif address_match_key(address) not in address_match_key(row_address):
                    continue
            if id_no and not full_id_matches_query(row["owner_id"], id_no):
                continue
            if section:
                row_section = f"{clean(row['section'])}|{clean(row['sub_section'])}"
                section_variants = strict_text_alias_variants(section) if land_no else text_alias_variants(section)
                if not any(wildcard_token_match(variant, row_section) for variant in section_variants):
                    continue
            point_id = clean(row["point_id"])
            if point_id in seen:
                continue
            seen.add(point_id)
            item = point_payload(row, enrich_identity=bool(address or name or id_no))
            if name and owner_name_matches(item.get("owner_name"), name):
                item["matched_owner_name"] = name
            if not meets_min_area(item, min_area_ping):
                continue
            out.append(item)
            if len(out) >= limit:
                break
    return out


def parsed_housepro_lookup(parsed: dict[str, str], include_buildings: bool, min_area_ping: float = 0.0, limit: int = 80) -> list[dict[str, Any]]:
    if not (INCLUDE_HOUSEPRO and HOUSEPRO_DB.exists()):
        return []
    name = clean(parsed.get("name"))
    id_no = clean(parsed.get("id_no"))
    address = clean(parsed.get("address"))
    section = clean(parsed.get("section"))
    land_no = norm_land_no(parsed.get("land_no"))
    if not any((name, id_no, address, section, land_no)):
        return []
    address_road, address_door = road_door_terms(address)
    type_clause = "" if include_buildings else "AND 資料類型 = '土地'"
    clauses = [f"1=1 {type_clause}"]
    values: list[Any] = []
    if name:
        clauses.append("所有權人 LIKE ?")
        values.append(f"{name}%")
    if id_no:
        parts = id_front4_back1(id_no)
        if parts:
            prefix, suffix = parts
            clauses.append("統一編號 LIKE ?")
            values.append(f"{prefix}%{suffix}")
        else:
            clauses.append("統一編號 LIKE ?")
            values.append(f"{id_no}%")
    if section:
        section_variants = strict_text_alias_variants(section) if land_no else text_alias_variants(section)
        clauses.append(
            "("
            + " OR ".join("(地段 LIKE ? OR 小段 LIKE ?)" for _ in section_variants)
            + ")"
        )
        for variant in section_variants:
            pattern = wildcard_like_pattern(variant)
            values.extend([pattern, pattern])
        if land_no:
            land_no_variants = land_no_query_variants(land_no)
            clauses.append("(" + " OR ".join("地號 = ?" for _ in land_no_variants) + ")")
            values.extend(land_no_variants)
    if address and address_road:
        road_variants = road_query_variants(address_road)
        clauses.append("(" + " OR ".join("住址 LIKE ?" for _ in road_variants) + ")")
        values.extend(f"%{variant}%" for variant in road_variants)
    if address and address_door:
        door_variants = door_query_variants(address_door)
        clauses.append("(" + " OR ".join("住址 LIKE ?" for _ in door_variants) + ")")
        values.extend(f"%{variant}%" for variant in door_variants)
    out: list[dict[str, Any]] = []
    with _connect(HOUSEPRO_DB) as con:
        for row in con.execute(
            f"""
            SELECT holding_id, 資料類型, 縣市, 地區, 地段, 小段, 地號,
                   所有權人, 統一編號, 住址, 電話, 官方土地面積坪,
                   土地用途分類, 資料來源
            FROM housepro_new_master27_official_indexed
            WHERE {' AND '.join(clauses)}
            ORDER BY 資料類型, 縣市, 地區, 地段, 小段, 地號, 登記次序
            LIMIT ?
            """,
            (*values, limit),
        ):
            if id_no and not full_id_matches_query(row["統一編號"], id_no):
                continue
            if section:
                row_section = f"{clean(row['地段'])}|{clean(row['小段'])}"
                section_variants = strict_text_alias_variants(section) if land_no else text_alias_variants(section)
                if not any(wildcard_token_match(variant, row_section) for variant in section_variants):
                    continue
            item = {
                "source": "HousePro新資料",
                "source_ref": str(row["holding_id"]),
                "type": clean(row["資料類型"]) or "土地",
                "city": clean(row["縣市"]),
                "district": clean(row["地區"]),
                "section": clean(row["地段"]),
                "sub_section": clean(row["小段"]),
                "land_no": clean(row["地號"]),
                "owner_name": clean(row["所有權人"]),
                "owner_id": clean(row["統一編號"]),
                "owner_id_masked": mask_id(row["統一編號"]),
                "address": clean(row["住址"]),
                "phone": display_phone_text(row["電話"]),
                "area_ping": clean(row["官方土地面積坪"]),
                "category": clean(row["土地用途分類"]),
                "note": "",
            }
            if meets_min_area(item, min_area_ping):
                out.append(item)
    return out[:limit]


def district_lookup(q: str, include_buildings: bool, min_area_ping: float = 0.0, limit: int = 80) -> list[dict[str, Any]]:
    query = clean(q)
    if not query:
        return []
    parsed = parse_natural_search_query(query)
    parsed_component_count = sum(1 for key in ("name", "id_no", "address", "section", "land_no") if parsed.get(key))
    address_has_door = bool(parsed.get("address") and road_door_terms(parsed.get("address"))[1])
    if parsed_component_count >= 2 or address_has_door:
        parsed_items = parsed_cache_lookup(parsed, include_buildings, min_area_ping, limit)
        exact_land_key_query = bool(parsed.get("section") and parsed.get("land_no"))
        if parsed_items and (address_has_door or exact_land_key_query or len(parsed_items) >= limit):
            return dedupe_lookup_items(parsed_items)[:limit]
        parsed_items.extend(parsed_housepro_lookup(parsed, include_buildings, min_area_ping, max(0, limit - len(parsed_items))))
        parsed_items = dedupe_lookup_items(parsed_items)
        if parsed_items:
            return parsed_items[:limit]
    simple_person_query = bool(re.fullmatch(r"[\u4e00-\u9fff]{2,6}", query)) and not any(
        token in query for token in ("市", "區", "鄉", "鎮", "段", "路", "街", "巷", "弄", "號")
    )
    items: list[dict[str, Any]] = cache_lookup(query, include_buildings, min_area_ping, limit)
    if items and re.search(r"\d|號|路|街|巷|弄|村|里|段|地號", query):
        return items[:limit]
    if len(items) >= limit:
        return items[:limit]
    scan_master_lookup = not simple_person_query
    if scan_master_lookup and MASTER_DB.exists():
        with _connect(MASTER_DB) as con:
            for row in con.execute(
                """
                SELECT sheet_name, row_number, row_json
                FROM all_rows
                WHERE sheet_name IN ({})
                  AND row_json LIKE ?
                LIMIT ?
                """.format(",".join("?" for _ in sorted(MASTER_SHEETS))),
                (*sorted(MASTER_SHEETS), f"%{query}%", min(limit, 120)),
            ):
                data = json.loads(row["row_json"])
                data_owner = clean(data.get("所有權人"))
                matched_owner_name = query if simple_person_query and owner_name_matches(data_owner, query) else ""
                item = {
                    "source": f"主清冊/{row['sheet_name']}",
                    "source_ref": str(row["row_number"]),
                    "type": "土地",
                    "city": clean(data.get("縣市")),
                    "district": clean(data.get("地區")),
                    "section": clean(data.get("地段")),
                    "sub_section": clean(data.get("小段")),
                    "land_no": clean(data.get("地號")),
                    "owner_name": data_owner,
                    "matched_owner_name": matched_owner_name,
                    "owner_id_masked": mask_id(data.get("統一編號")),
                    "address": clean(data.get("住址")),
                    "phone": display_phone_text(data.get("電話")),
                    "area_ping": clean(data.get("土地總坪數")),
                    "category": clean(data.get("分區")),
                    "note": clean(data.get("備註")),
                }
                if meets_min_area(item, min_area_ping):
                    items.append(item)
    if INCLUDE_HOUSEPRO and HOUSEPRO_DB.exists() and len(items) < limit:
        type_clause = "" if include_buildings else "AND 資料類型 = '土地'"
        with _connect(HOUSEPRO_DB) as con:
            if simple_person_query:
                housepro_where = f"所有權人 = ? {type_clause}"
                housepro_params: tuple[Any, ...] = (query, max(0, limit - len(items)))
            else:
                housepro_where = f"(縣市 LIKE ? OR 地區 LIKE ? OR 地段 LIKE ? OR 住址 LIKE ? OR 所有權人 = ?) {type_clause}"
                housepro_params = (f"%{query}%", f"%{query}%", f"%{query}%", f"%{query}%", query, max(0, limit - len(items)))
            for row in con.execute(
                f"""
                SELECT holding_id, 資料類型, 縣市, 地區, 地段, 小段, 地號,
                       所有權人, 統一編號, 住址, 電話, 官方土地面積坪,
                       土地用途分類, 資料來源
                FROM housepro_new_master27_official_indexed
                WHERE {housepro_where}
                LIMIT ?
                """,
                housepro_params,
            ):
                item = {
                    "source": "HousePro新資料",
                    "source_ref": str(row["holding_id"]),
                    "type": clean(row["資料類型"]) or "土地",
                    "city": clean(row["縣市"]),
                    "district": clean(row["地區"]),
                    "section": clean(row["地段"]),
                    "sub_section": clean(row["小段"]),
                    "land_no": clean(row["地號"]),
                    "owner_name": clean(row["所有權人"]),
                    "owner_id": clean(row["統一編號"]),
                    "owner_id_masked": mask_id(row["統一編號"]),
                    "address": clean(row["住址"]),
                    "phone": display_phone_text(row["電話"]),
                    "area_ping": clean(row["官方土地面積坪"]),
                    "category": clean(row["土地用途分類"]),
                    "note": "",
                }
                if meets_min_area(item, min_area_ping):
                    items.append(item)
            if include_buildings and len(items) < limit:
                if simple_person_query:
                    building_where = "所有權人 = ?"
                    building_params: tuple[Any, ...] = (query, max(0, limit - len(items)))
                else:
                    building_where = "(縣市 LIKE ? OR 地區 LIKE ? OR 地段 LIKE ? OR 住址 LIKE ? OR 所有權人 = ?)"
                    building_params = (f"%{query}%", f"%{query}%", f"%{query}%", f"%{query}%", query, max(0, limit - len(items)))
                for row in con.execute(
                    """
                    SELECT holding_id, kind AS 資料類型, 縣市, 地區, 地段, 小段, 地號,
                           所有權人, 統一編號, 住址, 電話, area AS 面積,
                           資料來源
                    FROM housepro_new_holdings
                    WHERE kind = '建物'
                      AND {}
                    LIMIT ?
                    """.format(building_where),
                    building_params,
                ):
                    item = {
                        "source": "HousePro新資料",
                        "source_ref": str(row["holding_id"]),
                        "type": clean(row["資料類型"]) or "建物",
                        "city": clean(row["縣市"]),
                        "district": clean(row["地區"]),
                        "section": clean(row["地段"]),
                        "sub_section": clean(row["小段"]),
                        "land_no": clean(row["地號"]),
                        "owner_name": clean(row["所有權人"]),
                        "owner_id": clean(row["統一編號"]),
                        "owner_id_masked": mask_id(row["統一編號"]),
                        "address": clean(row["住址"]),
                        "phone": display_phone_text(row["電話"]),
                        "area_ping": clean(row["面積"]),
                        "category": "",
                        "note": "",
                    }
                    if meets_min_area(item, min_area_ping):
                        items.append(item)
    return dedupe_lookup_items(items)[:limit]


def resolve_owner_identity(owner_name: str = "", address: str = "") -> dict[str, str]:
    owner_name = clean(owner_name)
    target_key = address_match_key(address)
    if not (owner_name and target_key and HOUSEPRO_DB.exists()):
        return {}
    matches: dict[str, sqlite3.Row] = {}
    with _connect(HOUSEPRO_DB) as con:
        for row in con.execute(
            """
            SELECT 所有權人, 統一編號, 住址, 電話
            FROM housepro_new_master27_official_indexed
            WHERE 所有權人=?
            LIMIT 500
            """,
            (owner_name,),
        ):
            row_key = address_match_key(row["住址"])
            if row_key == target_key:
                owner_id = clean(row["統一編號"])
                if is_full_owner_id(owner_id):
                    matches[owner_id] = row
        if not matches:
            for row in con.execute(
                """
                SELECT owner_name AS 所有權人, id_no AS 統一編號, 住址, 電話
                FROM housepro_new_people_first
                WHERE owner_name=?
                LIMIT 200
                """,
                (owner_name,),
            ):
                row_key = address_match_key(row["住址"])
                if row_key == target_key:
                    owner_id = clean(row["統一編號"])
                    if is_full_owner_id(owner_id):
                        matches[owner_id] = row
    if len(matches) != 1:
        return {}
    owner_id, row = next(iter(matches.items()))
    return {
        "owner_id": owner_id,
        "owner_name": owner_name,
        "address": clean(row["住址"]) or clean(address),
        "phone": display_phone_text(row["電話"]),
        "source": "HousePro新資料同名同址補身分證",
    }


MASKED_OWNER_RESOLVE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
CONFIRMED_SAME_ADDRESS_IDENTITY_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
TITLE_LAND_HOUSEHOLD_RESOLVE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
OWNER_CONTACT_ADDRESS_CACHE: dict[str, list[str]] = {}
ACTIVE_CONTACT_PHONE_CACHE: dict[str, list[str]] = {}
CANONICAL_OWNER_NAME_CACHE: dict[str, str] = {}


def has_private_use_char(value: Any) -> bool:
    return any(0xE000 <= ord(ch) <= 0xF8FF for ch in clean(value))


def owner_name_quality(value: Any) -> int:
    name = clean(value)
    if not name:
        return 0
    if is_masked_owner_name(name) or "?" in name or "？" in name or "*" in name or "＊" in name:
        return 0
    if has_private_use_char(name):
        return 1
    if re.fullmatch(r"[\u4e00-\u9fff]{2,5}", name):
        return 3
    return 2


def canonical_owner_name_for_id(owner_id: str = "", fallback: str = "") -> str:
    owner_id = clean(owner_id)
    fallback = clean(fallback)
    if not is_full_owner_id(owner_id):
        return fallback
    if owner_id in CANONICAL_OWNER_NAME_CACHE:
        return CANONICAL_OWNER_NAME_CACHE[owner_id] or fallback
    names: dict[str, int] = {}
    if HOUSEPRO_DB.exists():
        try:
            with _connect(HOUSEPRO_DB) as con:
                for sql in (
                    "SELECT 所有權人 AS name, COUNT(*) AS n FROM housepro_new_holdings WHERE 統一編號=? GROUP BY 所有權人",
                    "SELECT 所有權人 AS name, COUNT(*) AS n FROM housepro_new_master27_official_indexed WHERE 統一編號=? GROUP BY 所有權人",
                    "SELECT owner_name AS name, COUNT(*) AS n FROM housepro_new_people_first WHERE id_no=? GROUP BY owner_name",
                    "SELECT owner_name AS name, COUNT(*) AS n FROM housepro_new_people_address_lookup WHERE id_no=? GROUP BY owner_name",
                ):
                    try:
                        for row in con.execute(sql, (owner_id,)):
                            name = clean(row["name"])
                            if not name:
                                continue
                            names[name] = names.get(name, 0) + int(row["n"] or 1)
                    except sqlite3.Error:
                        continue
        except sqlite3.Error:
            pass
    if fallback:
        names[fallback] = names.get(fallback, 0) + 1
    best = max(
        names,
        key=lambda name: (
            owner_name_quality(name),
            names[name],
            -len(name),
        ),
        default="",
    )
    if owner_name_quality(best) <= 0 and owner_name_quality(fallback) > 0:
        best = fallback
    CANONICAL_OWNER_NAME_CACHE[owner_id] = best
    return best or fallback


def _section_variants(section: str = "", sub_section: str = "") -> set[tuple[str, str]]:
    base = re.sub(r"\([^)]*\)", "", clean(section))
    sub = clean(sub_section)
    variants = {(base, sub)}
    if base and sub:
        variants.add((base + sub, ""))
    if base:
        variants.add((base, ""))
    expanded: set[tuple[str, str]] = set()
    for variant_section, variant_sub in variants:
        for section_alias in text_alias_variants(variant_section) or [variant_section]:
            expanded.add((section_alias, variant_sub))
    return {(a, b) for a, b in expanded if a or b}


def masked_resolution_cache_key(
    *,
    city: str = "",
    district: str = "",
    section: str = "",
    sub_section: str = "",
    land_no: str = "",
    masked_name: str = "",
    address: str = "",
) -> tuple[str, str, str, str, str, str, str, str]:
    section_base = re.sub(r"\([^)]*\)", "", clean(section))
    address_key = address_road_door_key(address)
    raw_key = "|".join([clean(city), clean(district), section_base, clean(sub_section), norm_land_no(land_no), clean(masked_name), address_key])
    return (
        hashlib.sha1(raw_key.encode("utf-8")).hexdigest(),
        clean(city),
        clean(district),
        section_base,
        clean(sub_section),
        norm_land_no(land_no),
        clean(masked_name),
        address_key,
    )


def cached_masked_owner_resolution(**kwargs: Any) -> dict[str, Any]:
    if not CACHE_DB.exists():
        return {}
    resolution_key, *_ = masked_resolution_cache_key(**kwargs)
    try:
        with _connect(CACHE_DB) as con:
            row = con.execute(
                """
                SELECT status, owner_name, owner_id, phones, candidate_count, matched_count, source
                FROM mobile_masked_owner_resolutions
                WHERE resolution_key=?
                """,
                (resolution_key,),
            ).fetchone()
    except sqlite3.Error:
        return {}
    if not row:
        return {}
    phones = [phone for phone in clean(row["phones"]).split(" / ") if phone]
    if clean(row["status"]) == "resolved" and is_full_owner_id(clean(row["owner_id"])):
        return {
            "owner_name": clean(row["owner_name"]),
            "owner_id": clean(row["owner_id"]),
            "owner_id_masked": mask_id(row["owner_id"]),
            "phones": phones,
            "candidate_count": int(row["candidate_count"] or 0),
            "matched_count": int(row["matched_count"] or 0),
            "source": clean(row["source"]) or "HousePro新資料土地鍵+地址補全遮罩姓名",
        }
    return {
        "candidate_count": int(row["candidate_count"] or 0),
        "matched_count": int(row["matched_count"] or 0),
        "source": clean(row["source"]) or "HousePro新資料候選未唯一，不自動補姓名",
    }


def owner_contact_addresses(owner_id: str = "") -> list[str]:
    owner_id = clean(owner_id)
    if not (ACTIVE_V2_DB.exists() and is_full_owner_id(owner_id)):
        return []
    if owner_id in OWNER_CONTACT_ADDRESS_CACHE:
        return OWNER_CONTACT_ADDRESS_CACHE[owner_id]
    addresses: list[str] = []
    with _connect(ACTIVE_V2_DB) as con:
        for row in con.execute(
            """
            SELECT value, normalized_value
            FROM active_contact_methods
            WHERE id_no=?
              AND kind='address'
              AND COALESCE(value, normalized_value, '') <> ''
            ORDER BY
              CASE source_tier WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END,
              CASE confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END
            LIMIT 20
            """,
            (owner_id,),
        ):
            addr = clean(row["normalized_value"] or row["value"])
            if addr and addr not in addresses:
                addresses.append(addr)
    OWNER_CONTACT_ADDRESS_CACHE[owner_id] = addresses
    return addresses


def same_address_people_clues(address: str = "", owner_hint: str = "", limit: int = 5, land_no: str = "") -> list[dict[str, str]]:
    address = clean(address)
    if not (address and HOUSEPRO_DB.exists()):
        return []
    road, door = road_door_terms(address)
    if not (road and door):
        return []
    hint_text = clean(owner_hint)
    hint_surname = hint_text[:1] if re.match(r"[\u4e00-\u9fff]", hint_text) else ""
    normalized_land_no = norm_land_no(land_no)
    clue_key = hashlib.sha1("|".join(["v7", address_road_door_key(address), hint_text, normalized_land_no, str(limit)]).encode("utf-8")).hexdigest()
    if CACHE_DB.exists():
        try:
            with _connect(CACHE_DB, readonly=False) as cache_con:
                cache_con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS mobile_same_address_people_clues (
                        clue_key TEXT PRIMARY KEY,
                        road TEXT,
                        door TEXT,
                        owner_hint TEXT,
                        payload_json TEXT NOT NULL,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                cached = cache_con.execute(
                    "SELECT payload_json FROM mobile_same_address_people_clues WHERE clue_key=?",
                    (clue_key,),
                ).fetchone()
                if cached:
                    return json.loads(cached["payload_json"])
                cache_con.commit()
        except sqlite3.Error:
            pass
    clues: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    def collect(raw_clues: list[dict[str, str]]) -> None:
        for clue in raw_clues:
            key = (clean(clue.get("owner_id")), clean(clue.get("owner_name")), address_match_key(clue.get("address")))
            if key in seen:
                continue
            seen.add(key)
            clue = dict(clue)
            clue["source"] = clean(clue.get("source")) + "，不等於此地主"
            clues.append(clue)
            if len(clues) >= limit:
                break

    collect(raw_same_address_people(address, owner_hint=owner_hint, limit=limit * 3, land_no=normalized_land_no))
    if not clues and normalized_land_no:
        collect(raw_same_address_people(address, owner_hint=owner_hint, limit=limit * 3, land_no=""))
    if CACHE_DB.exists():
        try:
            with _connect(CACHE_DB, readonly=False) as cache_con:
                cache_con.execute(
                    """
                    INSERT OR REPLACE INTO mobile_same_address_people_clues(
                        clue_key, road, door, owner_hint, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (clue_key, road, door, hint_surname, json.dumps(clues, ensure_ascii=False)),
                )
                cache_con.commit()
        except sqlite3.Error:
            pass
    return clues


def resolve_masked_land_owner(
    *,
    city: str = "",
    district: str = "",
    section: str = "",
    sub_section: str = "",
    land_no: str = "",
    masked_name: str = "",
    masked_id: str = "",
    address: str = "",
    allow_raw_same_address: bool = True,
) -> dict[str, Any]:
    masked_name = clean(masked_name)
    masked_id = clean(masked_id)
    surname = masked_name[:1]
    normalized_land_no = norm_land_no(land_no)
    cache_key = (
        clean(city),
        clean(district),
        re.sub(r"\([^)]*\)", "", clean(section)),
        clean(sub_section),
        normalized_land_no,
        surname,
        masked_id,
        address_road_door_key(address),
        "raw" if allow_raw_same_address else "fast",
    )
    if cache_key in MASKED_OWNER_RESOLVE_CACHE:
        return MASKED_OWNER_RESOLVE_CACHE[cache_key]
    if not masked_id:
        cached = cached_masked_owner_resolution(
            city=city,
            district=district,
            section=section,
            sub_section=sub_section,
            land_no=land_no,
            masked_name=masked_name,
            address=address,
        )
        if cached:
            MASKED_OWNER_RESOLVE_CACHE[cache_key] = cached
            return cached
    if not (is_masked_owner_name(masked_name) and surname and normalized_land_no and HOUSEPRO_DB.exists()):
        return {}

    candidates: dict[str, dict[str, Any]] = {}

    def add_candidate(row: sqlite3.Row, source: str) -> None:
        owner_id = clean(row["統一編號"])
        owner_name = clean(row["所有權人"])
        if not (is_full_owner_id(owner_id) and owner_name.startswith(surname)):
            return
        if not masked_id_matches(owner_id, masked_id):
            return
        if owner_id not in candidates:
            candidates[owner_id] = {
                "owner_id": owner_id,
                "owner_name": owner_name,
                "addresses": [],
                "source": source,
                "candidate_sources": set(),
            }
        candidates[owner_id]["candidate_sources"].add(source)
        row_address = clean(row["住址"])
        if row_address and row_address not in candidates[owner_id]["addresses"]:
            candidates[owner_id]["addresses"].append(row_address)

    variants = _section_variants(section, sub_section)
    with _connect(HOUSEPRO_DB) as con:
        for variant_section, variant_sub in variants:
            for row in con.execute(
                """
                SELECT 所有權人, 統一編號, 住址
                FROM housepro_new_holdings
                WHERE 縣市 = ?
                  AND 地區 = ?
                  AND 標準地段 = ?
                  AND 標準小段 = ?
                  AND 標準地號 = ?
                LIMIT 120
                """,
                [clean(city), clean(district), variant_section, variant_sub, normalized_land_no],
            ):
                add_candidate(row, "HousePro新資料土地鍵")
            for row in con.execute(
                """
                SELECT 所有權人, 統一編號, 住址
                FROM housepro_new_master27_official_indexed
                WHERE 縣市 = ?
                  AND 地區 = ?
                  AND 地號 = ?
                  AND 地段 = ?
                  AND 小段 = ?
                LIMIT 120
                """,
                [clean(city), clean(district), normalized_land_no, variant_section, variant_sub],
            ):
                add_candidate(row, "HousePro新資料官方索引")
        has_land_hint = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='housepro_new_people_land_hints'"
        ).fetchone()
        if has_land_hint:
            for row in con.execute(
                """
                SELECT COALESCE(
                         (SELECT l.owner_name FROM housepro_new_people_address_lookup l WHERE l.id_no = h.id_no LIMIT 1),
                         (SELECT p.owner_name FROM housepro_new_people_first p WHERE p.id_no = h.id_no LIMIT 1),
                         h.owner_name
                       ) AS 所有權人,
                       h.id_no AS 統一編號,
                       h.address AS 住址
                FROM housepro_new_people_land_hints h
                WHERE h.land_no = ?
                  AND h.surname = ?
                ORDER BY h.source_people_id
                LIMIT 200
                """,
                (normalized_land_no, surname),
            ):
                add_candidate(row, "HousePro新買人檔同址同地號線索（電話欄已拆出）")
        for owner_id, candidate in list(candidates.items()):
            for addr in owner_contact_addresses(owner_id):
                if addr not in candidate["addresses"]:
                    candidate["addresses"].append(addr)
            for row in con.execute(
                """
                SELECT 住址
                FROM housepro_new_people_first
                WHERE id_no=?
                LIMIT 20
                """,
                (owner_id,),
            ):
                addr = clean(row["住址"])
                if addr and addr not in candidate["addresses"]:
                    candidate["addresses"].append(addr)

    address_matches = [
        candidate
        for candidate in candidates.values()
        if address and any(same_visit_address(address, candidate_address) for candidate_address in candidate["addresses"])
    ]
    unique_matches: list[dict[str, Any]]
    if address_matches:
        unique_matches = address_matches
    elif len(candidates) == 1 and (masked_id or not address):
        unique_matches = list(candidates.values())
    else:
        unique_matches = []

    if len(unique_matches) != 1:
        if allow_raw_same_address:
            raw_identity_matches = [
                clue
                for clue in raw_same_address_people(address, owner_hint=masked_name, masked_id=masked_id, limit=20, land_no=normalized_land_no)
                if is_full_owner_id(clean(clue.get("owner_id")))
                and clean(clue.get("owner_name")).startswith(surname)
                and masked_id_matches(clue.get("owner_id"), masked_id)
            ]
            by_id: dict[str, dict[str, str]] = {}
            for clue in raw_identity_matches:
                by_id.setdefault(clean(clue.get("owner_id")), clue)
            if len(by_id) == 1:
                clue = next(iter(by_id.values()))
                owner_id = clean(clue.get("owner_id"))
                phones = []
                clue_phone = display_phone_text(clue.get("phone"))
                if clue_phone:
                    phones.append(clue_phone)
                if owner_id not in ACTIVE_CONTACT_PHONE_CACHE:
                    ACTIVE_CONTACT_PHONE_CACHE[owner_id] = active_contact_phones(owner_id)
                for phone in ACTIVE_CONTACT_PHONE_CACHE[owner_id]:
                    if phone not in phones:
                        phones.append(phone)
                result = {
                    "owner_id": owner_id,
                    "owner_name": canonical_owner_name_for_id(owner_id, clean(clue.get("owner_name"))),
                    "owner_id_masked": mask_id(owner_id),
                    "addresses": [clean(clue.get("address"))],
                    "phones": phones,
                    "candidate_count": len(candidates),
                    "matched_count": 1,
                    "source": "HousePro raw 同址戶政+遮罩ID唯一線索（非土地鍵）",
                }
                MASKED_OWNER_RESOLVE_CACHE[cache_key] = result
                return result
        result = {
            "candidate_count": len(candidates),
            "matched_count": len(address_matches),
            "source": "HousePro新資料候選未唯一，不自動補姓名",
        }
        MASKED_OWNER_RESOLVE_CACHE[cache_key] = result
        return result

    candidate = unique_matches[0]
    if candidate["owner_id"] not in ACTIVE_CONTACT_PHONE_CACHE:
        ACTIVE_CONTACT_PHONE_CACHE[candidate["owner_id"]] = active_contact_phones(candidate["owner_id"])
    phones = ACTIVE_CONTACT_PHONE_CACHE[candidate["owner_id"]]
    result = {
        "owner_id": candidate["owner_id"],
        "owner_name": canonical_owner_name_for_id(candidate["owner_id"], candidate["owner_name"]),
        "owner_id_masked": mask_id(candidate["owner_id"]),
        "addresses": candidate["addresses"],
        "phones": phones,
        "candidate_count": len(candidates),
        "source": "HousePro新資料土地鍵+地址補全遮罩姓名",
    }
    MASKED_OWNER_RESOLVE_CACHE[cache_key] = result
    return result


def person_detail(owner_id: str = "", owner_name: str = "", address: str = "", include_buildings: bool = False, min_area_ping: float = 0.0) -> dict[str, Any]:
    owner_id = clean(owner_id)
    owner_name = clean(owner_name)
    address = clean(address)
    resolved_identity: dict[str, str] = {}
    if is_full_owner_id(owner_id):
        resolved_identity = {"source": "使用點位 full ID 深查"}
    elif owner_name and address:
        resolved_identity = resolve_owner_identity(owner_name, address)
        if is_full_owner_id(clean(resolved_identity.get("owner_id"))):
            owner_id = clean(resolved_identity.get("owner_id"))
            owner_name = clean(resolved_identity.get("owner_name")) or owner_name
    rows: list[dict[str, Any]] = []
    addresses: list[str] = []
    phones: list[str] = []
    asset_keys: set[tuple[str, str, str, str, str, str, str]] = set()

    def canonical_asset_key(item: dict[str, Any]) -> tuple[str, str, str, str, str, str, str]:
        section = re.sub(r"\([^)]*\)", "", clean(item.get("section")))
        return (
            clean(item.get("type")) or "土地",
            clean(item.get("city")),
            clean(item.get("district")),
            section,
            clean(item.get("sub_section")),
            norm_land_no(clean(item.get("land_no"))),
            clean(item.get("seq")),
        )

    def add_asset(item: dict[str, Any]) -> None:
        if not meets_min_area(item, min_area_ping):
            return
        item["owner_name"] = canonical_owner_name_for_id(clean(item.get("owner_id")), clean(item.get("owner_name")))
        key = canonical_asset_key(item)
        if key in asset_keys:
            return
        item.update(likely_home_share_payload(
            point_type="landlord",
            source_label=item.get("source", ""),
            city=item.get("city", ""),
            district=item.get("district", ""),
            category=item.get("category", ""),
            area_ping=item.get("area_ping", ""),
            address=item.get("address", ""),
        ))
        apply_surface_note(item)
        item["visit_log"] = get_visit_log(
            address=clean(item.get("address")),
            city=clean(item.get("city")),
            district=clean(item.get("district")),
        )
        asset_keys.add(key)
        rows.append(item)
    scan_master_rows = not (is_full_owner_id(owner_id) and INCLUDE_HOUSEPRO and HOUSEPRO_DB.exists())
    if scan_master_rows and MASTER_DB.exists() and (owner_id or owner_name or address):
        with _connect(MASTER_DB) as con:
            params: list[Any] = [*sorted(MASTER_SHEETS)]
            clauses: list[str] = []
            if owner_name:
                clauses.append("row_json LIKE ?")
                params.append(f"%{owner_name}%")
            if owner_id:
                clauses.append("row_json LIKE ?")
                params.append(f"%{owner_id}%")
            if address:
                clauses.append("row_json LIKE ?")
                params.append(f"%{address}%")
            if clauses:
                for row in con.execute(
                    f"""
                    SELECT sheet_name, row_number, row_json
                    FROM all_rows
                    WHERE sheet_name IN ({",".join("?" for _ in sorted(MASTER_SHEETS))})
                      AND {" AND ".join(clauses)}
                    LIMIT 300
                    """,
                    params,
                ):
                    data = json.loads(row["row_json"])
                    data_owner = clean(data.get("所有權人"))
                    data_id = clean(data.get("統一編號"))
                    data_addr = clean(data.get("住址"))
                    if owner_name and not owner_name_matches(data_owner, owner_name):
                        continue
                    same_resolved_person = is_full_owner_id(owner_id) and data_id == owner_id
                    same_context_person = bool(address and address_match_key(data_addr) == address_match_key(address))
                    if is_full_owner_id(owner_id) and not (same_resolved_person or same_context_person):
                        continue
                    if not is_full_owner_id(owner_id) and address and not same_context_person:
                        continue
                    addr = data_addr
                    phone = display_phone_text(data.get("電話"))
                    if addr and addr not in addresses:
                        addresses.append(addr)
                    if phone and phone not in phones:
                        phones.append(phone)
                    add_asset({
                        "source": f"主清冊/{row['sheet_name']}",
                        "type": "土地",
                        "city": clean(data.get("縣市")),
                        "district": clean(data.get("地區")),
                        "section": clean(data.get("地段")),
                        "sub_section": clean(data.get("小段")),
                        "land_no": clean(data.get("地號")),
                        "seq": clean(data.get("登記次序")),
                        "owner_name": clean(data.get("所有權人")),
                        "owner_id": clean(data.get("統一編號")),
                        "address": addr,
                        "phone": phone,
                        "area_ping": clean(data.get("土地總坪數")),
                        "category": clean(data.get("分區")),
                        "area_source": "master_list_area" if clean(data.get("土地總坪數")) else "missing_area_needs_old_new_or_external_lookup",
                        "area_confidence": "主清冊原有土地總坪數" if clean(data.get("土地總坪數")) else "主清冊此列未帶土地總坪數；需新舊地號/外部補查",
                    })
    if INCLUDE_HOUSEPRO and HOUSEPRO_DB.exists() and is_full_owner_id(owner_id):
        clauses: list[str] = []
        params: list[Any] = []
        clauses.append("統一編號 = ?")
        params.append(owner_id)
        type_clause = "" if include_buildings else "AND 資料類型 = '土地'"
        with _connect(HOUSEPRO_DB) as con:
            if clauses:
                where_sql = " AND ".join(clauses)
            else:
                where_sql = "1=0"
            for row in con.execute(
                f"""
                SELECT holding_id, 資料類型, 縣市, 地區, 地段, 小段, 地號,
                       登記次序, 所有權人, 統一編號, 住址, 電話,
                       官方土地面積坪, 土地用途分類, 資料來源, 官方校正狀態
                FROM housepro_new_master27_official_indexed INDEXED BY idx_hp_official_indexed_id
                WHERE {where_sql} {type_clause}
                ORDER BY 資料類型 DESC, 縣市, 地區, 地段, 地號
                LIMIT 200
                """,
                params,
            ):
                addr = clean(row["住址"])
                phone = display_phone_text(row["電話"])
                if addr and addr not in addresses:
                    addresses.append(addr)
                if phone and phone not in phones:
                    phones.append(phone)
                add_asset({
                    "source": "HousePro新資料",
                    "type": clean(row["資料類型"]),
                    "city": clean(row["縣市"]),
                    "district": clean(row["地區"]),
                    "section": clean(row["地段"]),
                    "sub_section": clean(row["小段"]),
                    "land_no": clean(row["地號"]),
                    "seq": clean(row["登記次序"]),
                    "owner_name": clean(row["所有權人"]),
                    "owner_id": clean(row["統一編號"]),
                    "address": addr,
                    "phone": phone,
                    "area_ping": clean(row["官方土地面積坪"]),
                    "category": clean(row["土地用途分類"]),
                    "area_source": "housepro_official_indexed" if clean(row["官方土地面積坪"]) else "missing_area_needs_old_new_or_external_lookup",
                    "area_confidence": clean(row["官方校正狀態"]) or ("HousePro official indexed" if clean(row["官方土地面積坪"]) else "HousePro此列尚無官方土地面積坪"),
                })
            if include_buildings:
                for row in con.execute(
                    f"""
                    SELECT holding_id, kind AS 資料類型, 縣市, 地區, 地段, 小段, 地號,
                           登記次序, 所有權人, 統一編號, 住址, 電話,
                           area AS 面積, 資料來源
                    FROM housepro_new_holdings
                    WHERE kind = '建物' AND {where_sql}
                    ORDER BY 縣市, 地區, 地段, 地號
                    LIMIT 200
                    """,
                    params,
                ):
                    addr = clean(row["住址"])
                    phone = display_phone_text(row["電話"])
                    if addr and addr not in addresses:
                        addresses.append(addr)
                    if phone and phone not in phones:
                        phones.append(phone)
                    add_asset({
                        "source": "HousePro新資料",
                        "type": clean(row["資料類型"]),
                        "city": clean(row["縣市"]),
                        "district": clean(row["地區"]),
                        "section": clean(row["地段"]),
                        "sub_section": clean(row["小段"]),
                        "land_no": clean(row["地號"]),
                        "seq": clean(row["登記次序"]),
                        "owner_name": clean(row["所有權人"]),
                        "owner_id": clean(row["統一編號"]),
                        "address": addr,
                        "phone": phone,
                        "area_ping": clean(row["面積"]),
                        "category": "",
                        "area_source": "housepro_new_holdings_area" if clean(row["面積"]) else "missing_area_needs_old_new_or_external_lookup",
                        "area_confidence": "HousePro新資料原始面積欄" if clean(row["面積"]) else "HousePro原始資料此列未帶面積",
                    })
    enriched_phones = owner_contact_phones(owner_id=owner_id, owner_name=owner_name)
    for phone in enriched_phones:
        if phone and phone not in phones:
            phones.append(phone)
    if enriched_phones:
        for row in rows:
            if not clean(row.get("phone")):
                row["phone"] = enriched_phones[0]
    return {
        "owner_name": owner_name or (rows[0]["owner_name"] if rows else ""),
        "owner_id": owner_id or (rows[0]["owner_id"] if rows else ""),
        "owner_id_masked": mask_id(owner_id or (rows[0]["owner_id"] if rows else "")),
        "resolved_identity": resolved_identity,
        "limited_by_identity": not is_full_owner_id(owner_id),
        "context_address": address,
        "addresses": addresses[:20],
        "phones": phones[:20],
        "assets": rows,
        "asset_count": len(rows),
    }


def owner_contact_phones(owner_id: str = "", owner_name: str = "") -> list[str]:
    owner_id = clean(owner_id)
    owner_name = clean(owner_name)
    phones: list[str] = []

    def add(value: Any) -> None:
        text = clean(value)
        if text and looks_like_phone(text) and text not in phones:
            phones.append(text)

    if ACTIVE_V2_DB.exists() and is_full_owner_id(owner_id):
        with _connect(ACTIVE_V2_DB) as con:
            for row in con.execute(
                """
                SELECT value, normalized_value, kind, source_tier, confidence
                FROM active_contact_methods
                WHERE id_no=?
                  AND kind IN ('phone', 'mobile')
                  AND COALESCE(value, '') <> ''
                ORDER BY
                  CASE source_tier WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END,
                  CASE confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                  kind
                LIMIT 20
                """,
                (owner_id,),
            ):
                add(row["value"] or row["normalized_value"])

    if not is_full_owner_id(owner_id):
        return phones[:10]

    if HOUSEPRO_DB.exists() and (owner_id or owner_name):
        with _connect(HOUSEPRO_DB) as con:
            if owner_id:
                for row in con.execute(
                    """
                    SELECT 電話, 手機, 市話
                    FROM housepro_new_people_first
                    WHERE id_no=?
                    LIMIT 20
                    """,
                    (owner_id,),
                ):
                    add(row["電話"])
                    add(row["手機"])
                    add(row["市話"])
            clauses: list[str] = []
            params: list[Any] = []
            if is_full_owner_id(owner_id):
                clauses.append("統一編號=?")
                params.append(owner_id)
            elif owner_name:
                clauses.append("所有權人=?")
                params.append(owner_name)
            if clauses:
                for row in con.execute(
                    f"""
                    SELECT 電話
                    FROM housepro_new_master27_official_indexed INDEXED BY idx_hp_official_indexed_id
                    WHERE {" OR ".join(clauses)}
                      AND 電話 <> ''
                    LIMIT 80
                    """,
                    params,
                ):
                    add(row["電話"])
    return phones[:10]


def owner_total_asset_counts(owner_id: str = "", owner_name: str = "", address: str = "") -> dict[str, int]:
    if not (is_full_owner_id(owner_id) or (owner_name and address)):
        return {"total": 0, "land": 0, "building": 0}
    detail = person_detail(owner_id=owner_id, owner_name=owner_name, address=address, include_buildings=True)
    counts = {"total": int(detail.get("asset_count") or 0), "land": 0, "building": 0}
    for asset in detail.get("assets", []):
        if clean(asset.get("type")) == "建物":
            counts["building"] += 1
        else:
            counts["land"] += 1
    return counts


def address_assets(point_id: str, min_area_ping: float = 0.0) -> dict[str, Any]:
    point_id = clean(point_id)
    if not point_id.startswith("master_addr_"):
        return {"point_id": point_id, "assets": [], "asset_count": 0}
    address_key = point_id.replace("master_addr_", "", 1)
    with _connect(CACHE_DB) as con:
        point = con.execute("SELECT * FROM mobile_visit_points WHERE point_id=?", (point_id,)).fetchone()
        rows = con.execute(
            """
            SELECT *
            FROM mobile_visit_address_assets
            WHERE address_key=?
            ORDER BY source_label, city, district, section, sub_section, land_no, owner_name
            LIMIT 500
            """,
            (address_key,),
        ).fetchall()
        nearby_same_coord = []
        if point:
            nearby_same_coord = con.execute(
                """
                SELECT point_id, owner_name, owner_id, address, city, district, section, sub_section, land_no,
                       max_area_ping, source_label
                FROM mobile_visit_points
                WHERE point_id <> ?
                  AND ABS(lat - ?) < 0.0000005
                  AND ABS(lng - ?) < 0.0000005
                ORDER BY owner_name, city, district, section, sub_section, land_no
                LIMIT 30
                """,
                (point_id, float(point["lat"]), float(point["lng"])),
            ).fetchall()
    assets = []
    owners: list[str] = []
    phones: list[str] = []
    owner_summaries: dict[str, dict[str, Any]] = {}
    for row in rows:
        owner = clean(row["owner_name"])
        owner_id = clean(row["owner_id"])
        original_owner = owner
        original_owner_id = owner_id
        row_address = clean(row["address"])
        if min_area_ping > 0 and parse_area_ping(row["area_ping"]) < min_area_ping:
            continue
        resolved_identity = {}
        if not is_full_owner_id(owner_id) and is_masked_owner_name(owner):
            if not owner_id:
                resolved_identity = resolve_title_owner_by_land_household(
                    city=clean(row["city"]),
                    district=clean(row["district"]),
                    section=clean(row["section"]),
                    sub_section=clean(row["sub_section"]),
                    land_no=clean(row["land_no"]),
                    masked_name=owner,
                    address=row_address,
                )
                if not resolved_identity.get("owner_id"):
                    resolved_identity = confirmed_same_address_identity(
                        row_address,
                        owner,
                        exclude_owner_id=owner_id,
                    )
            else:
                resolved_identity = resolve_masked_land_owner(
                    city=clean(row["city"]),
                    district=clean(row["district"]),
                    section=clean(row["section"]),
                    sub_section=clean(row["sub_section"]),
                    land_no=clean(row["land_no"]),
                    masked_name=owner,
                    masked_id=owner_id,
                    address=row_address,
                )
                if not resolved_identity.get("owner_id"):
                    resolved_identity = confirmed_same_address_identity(
                        row_address,
                        owner,
                        exclude_owner_id=owner_id,
                    )
            if resolved_identity.get("owner_id"):
                owner = clean(resolved_identity.get("owner_name")) or owner
                owner_id = clean(resolved_identity.get("owner_id")) or owner_id
        enriched_phones = [phone for phone in resolved_identity.get("phones", []) if looks_like_phone(phone)]
        phone = display_phone_text(row["phone"]) or (enriched_phones[0] if enriched_phones else "")
        if owner and owner not in owners:
            owners.append(owner)
        for candidate_phone in ([phone] if phone else []) + enriched_phones:
            if candidate_phone and candidate_phone not in phones:
                phones.append(candidate_phone)
        owner_key = f"name:{owner}" if owner else f"id:{owner_id}"
        if owner_key not in owner_summaries:
            address_clues = []
            identity_source_text = clean(resolved_identity.get("source"))
            if is_masked_owner_name(original_owner) or not is_full_owner_id(original_owner_id) or identity_source_text.startswith("HousePro raw 同址"):
                clue_hint = "" if clean(resolved_identity.get("source")).startswith("HousePro raw 同址") else original_owner
                address_clues = same_address_people_clues(
                    row_address or (clean(point["address"]) if point else ""),
                    owner_hint=clue_hint,
                    limit=8,
                    land_no=clean(row["land_no"]),
                )
                address_clues = [
                    clue for clue in address_clues
                    if not (
                        (clean(clue.get("owner_id")) and clean(clue.get("owner_id")) == owner_id)
                        or (not clean(clue.get("owner_id")) and clean(clue.get("owner_name")) == owner)
                    )
                ]
                if not address_clues and clean(row["land_no"]):
                    address_clues = same_address_people_clues(
                        row_address or (clean(point["address"]) if point else ""),
                        owner_hint=clue_hint,
                        limit=8,
                        land_no="",
                    )
                    address_clues = [
                        clue for clue in address_clues
                        if not (
                            (clean(clue.get("owner_id")) and clean(clue.get("owner_id")) == owner_id)
                            or (not clean(clue.get("owner_id")) and clean(clue.get("owner_name")) == owner)
                        )
                    ]
                deduped_clues = []
                clue_seen = set()
                for clue in address_clues:
                    clue_key = (clean(clue.get("owner_id")), clean(clue.get("owner_name")))
                    if clue_key in clue_seen:
                        continue
                    clue_seen.add(clue_key)
                    deduped_clues.append(clue)
                address_clues = deduped_clues
            owner_summaries[owner_key] = {
                "owner_name": owner,
                "owner_id": owner_id,
                "owner_id_masked": mask_id(owner_id),
                "context_address": row_address,
                "identity_source": identity_source_text or (clean(row["owner_identity_source"]) if "owner_identity_source" in row.keys() else ""),
                "address_clues": address_clues,
                "phones": enriched_phones or ([phone] if phone else []),
                "asset_count": 0,
                "person_total_asset_count": 0,
                "person_total_land_count": 0,
                "person_total_building_count": 0,
                "person_other_asset_count": 0,
                "likely_home_share_count": 0,
                "visit_log": get_visit_log(
                    point_id=point_id,
                    address=row_address or (clean(point["address"]) if point else ""),
                ),
            }
        elif owner_id and not clean(owner_summaries[owner_key].get("owner_id")):
            owner_summaries[owner_key]["owner_id"] = owner_id
            owner_summaries[owner_key]["owner_id_masked"] = mask_id(owner_id)
            if clean(resolved_identity.get("source")):
                owner_summaries[owner_key]["identity_source"] = clean(resolved_identity.get("source"))
        if (
            clean(owner_summaries[owner_key].get("identity_source")).startswith("HousePro raw 同址")
            and not owner_summaries[owner_key].get("address_clues")
        ):
            fallback_clues = same_address_people_clues(
                row_address or (clean(point["address"]) if point else ""),
                owner_hint="",
                limit=8,
                land_no="",
            )
            owner_summaries[owner_key]["address_clues"] = [
                clue for clue in fallback_clues
                if not (
                    (clean(clue.get("owner_id")) and clean(clue.get("owner_id")) == owner_id)
                    or (not clean(clue.get("owner_id")) and clean(clue.get("owner_name")) == owner)
                )
            ]
        owner_summaries[owner_key]["asset_count"] += 1
        for candidate_phone in enriched_phones or ([phone] if phone else []):
            if candidate_phone and candidate_phone not in owner_summaries[owner_key]["phones"]:
                owner_summaries[owner_key]["phones"].append(candidate_phone)
        asset_item = {
            "source": clean(row["source_label"]),
            "source_ref": clean(row["source_ref"]),
            "type": clean(row["asset_type"]) or "土地",
            "city": clean(row["city"]),
            "district": clean(row["district"]),
            "section": clean(row["section"]),
            "sub_section": clean(row["sub_section"]),
            "land_no": clean(row["land_no"]),
            "owner_name": owner,
            "owner_id": owner_id,
            "owner_id_masked": mask_id(owner_id),
            "address": row_address,
            "phone": phone,
            "area_ping": clean(row["area_ping"]),
            "area_source": clean(row["area_source"]) if "area_source" in row.keys() else "",
            "area_confidence": clean(row["area_confidence"]) if "area_confidence" in row.keys() else "",
            "category": clean(row["category"]),
        }
        if not meets_min_area(asset_item, min_area_ping):
            continue
        asset_item["visit_log"] = get_visit_log(
            point_id=point_id,
            address=asset_item["address"] or (clean(point["address"]) if point else ""),
            city=asset_item["city"],
            district=asset_item["district"],
        )
        asset_item.update(likely_home_share_payload(
            point_type="landlord",
            source_label=asset_item["source"],
            city=asset_item["city"],
            district=asset_item["district"],
            category=asset_item["category"],
            area_ping=asset_item["area_ping"],
            address=asset_item["address"],
        ))
        apply_surface_note(asset_item)
        if asset_item.get("likely_home_share"):
            owner_summaries[owner_key]["likely_home_share_count"] += 1
        assets.append(asset_item)
    for summary in owner_summaries.values():
        summary["can_deep_lookup"] = is_full_owner_id(clean(summary.get("owner_id")))
        summary["person_assets"] = []
        if summary["can_deep_lookup"]:
            detail = person_detail(
                owner_id=clean(summary.get("owner_id")),
                owner_name=clean(summary.get("owner_name")),
                address=clean(summary.get("context_address")),
                include_buildings=False,
                min_area_ping=min_area_ping,
            )
            person_assets = detail.get("assets", [])
            summary["person_assets"] = person_assets[:80]
            summary["person_total_asset_count"] = int(detail.get("asset_count") or len(person_assets))
            summary["person_total_land_count"] = sum(1 for asset in person_assets if clean(asset.get("type")) != "建物")
            summary["person_total_building_count"] = sum(1 for asset in person_assets if clean(asset.get("type")) == "建物")
            summary["person_other_asset_count"] = max(0, int(summary["person_total_asset_count"]) - int(summary.get("asset_count") or 0))
        else:
            summary["person_total_asset_count"] = int(summary.get("asset_count") or 0)
            summary["person_total_land_count"] = int(summary.get("asset_count") or 0)
            summary["person_total_building_count"] = 0
            summary["person_other_asset_count"] = 0
    return {
        "point_id": point_id,
        "address": clean(point["address"]) if point else "",
        "lat": point["lat"] if point else None,
        "lng": point["lng"] if point else None,
        "owners": owners[:80],
        "owner_summaries": list(owner_summaries.values())[:120],
        "phones": phones[:40],
        "assets": assets,
        "asset_count": len(assets),
        "same_coord_points": [
            {
                "point_id": clean(row["point_id"]),
                "owner_name": clean(row["owner_name"]),
                "owner_id": clean(row["owner_id"]),
                "owner_id_masked": mask_id(row["owner_id"]),
                "address": clean(row["address"]),
                "land_text": " ".join(clean(row[col]) for col in ("city", "district", "section", "sub_section", "land_no") if clean(row[col])),
                "max_area_ping": round(float(row["max_area_ping"] or 0), 2),
                "source": clean(row["source_label"]),
            }
            for row in nearby_same_coord
        ],
        "geocode_confidence": clean(point["geocode_confidence"]) if point and "geocode_confidence" in point.keys() else "",
        "geocode_note": clean(point["geocode_note"]) if point and "geocode_note" in point.keys() else "",
    }


app = Flask(__name__, static_folder=str(ROOT / "mobile_web" / "static"), static_url_path="/static")
app.secret_key = _secret()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("LAOXIAO_MAP_HTTPS", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=LOGIN_SESSION_DAYS),
)
logging.getLogger("werkzeug").setLevel(logging.ERROR)


def allowed_client_ip(remote_addr: str = "") -> bool:
    try:
        ip = ipaddress.ip_address(clean(remote_addr))
    except ValueError:
        return False
    tailscale_net = ipaddress.ip_network("100.64.0.0/10")
    return bool(ip.is_loopback or ip.is_private or ip in tailscale_net)


@app.before_request
def restrict_private_network() -> Response | None:
    if allowed_client_ip(request.remote_addr or ""):
        return None
    return Response("只允許本機、內網或 Tailscale 連線。", status=403, mimetype="text/plain")


@app.after_request
def security_headers(response: Response) -> Response:
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Pragma", "no-cache")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://*.tile.openstreetmap.org; "
        "connect-src 'self'; "
        "navigate-to 'self' https://www.google.com; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'",
    )
    return response


def require_login():
    if session.get("ok") is True:
        return None
    return redirect(url_for("login"))


@app.get("/login")
def login():
    return render_template_string(LOGIN_HTML, error="", app_url=PUBLIC_BASE_URL, session_days=LOGIN_SESSION_DAYS)


@app.post("/login")
def login_post():
    if request.form.get("password", "") == _password():
        session.clear()
        session.permanent = True
        session["ok"] = True
        return redirect(url_for("index"))
    return render_template_string(LOGIN_HTML, error="密碼錯誤", app_url=PUBLIC_BASE_URL, session_days=LOGIN_SESSION_DAYS)


@app.get("/install")
def install():
    return render_template_string(
        INSTALL_HTML,
        app_url=PUBLIC_BASE_URL,
        profile_url="/laoxiao-land-map.mobileconfig",
        ca_profile_url="/laoxiao-map-ca.mobileconfig",
    )


@app.get("/laoxiao-land-map.mobileconfig")
def mobileconfig():
    return Response(
        webclip_profile(),
        mimetype="application/x-apple-aspen-config",
        headers={"Content-Disposition": "attachment; filename=laoxiao-land-map.mobileconfig"},
    )


@app.get("/laoxiao-map-ca.mobileconfig")
def ca_mobileconfig():
    if not CA_CERT_DER.exists():
        return Response("HTTPS 憑證尚未建立，請先在 Mac 端產生憑證。", status=404, mimetype="text/plain")
    return Response(
        ca_profile(),
        mimetype="application/x-apple-aspen-config",
        headers={"Content-Disposition": "attachment; filename=laoxiao-map-ca.mobileconfig"},
    )


@app.get("/")
def index():
    guard = require_login()
    if guard:
        return guard
    return render_template_string(APP_HTML, center=TAIWAN_CENTER, radius=DEFAULT_RADIUS_M)


@app.get("/api/status")
def api_status():
    guard = require_login()
    if guard:
        return guard
    ensure_cache()
    with _connect(CACHE_DB) as con:
        count = con.execute("SELECT COUNT(*) FROM mobile_visit_points").fetchone()[0]
    return jsonify({
        "ok": True,
        "sources": source_available(),
        "coordinate_points": count,
        "default_radius_m": DEFAULT_RADIUS_M,
        "note": "精準附近查詢需要 mobile_visit_points 座標快取；無座標時可先用地區/人名/地段搜尋。",
    })


@app.get("/api/nearby")
def api_nearby():
    guard = require_login()
    if guard:
        return guard
    lat = float(request.args.get("lat", TAIWAN_CENTER["lat"]))
    lng = float(request.args.get("lng", TAIWAN_CENTER["lng"]))
    radius = int(float(request.args.get("radius", DEFAULT_RADIUS_M)))
    mode = request.args.get("mode", "landlord")
    include_buildings = request.args.get("include_buildings") == "1"
    min_area = min_area_threshold(request.args.get("min_area", "0"))
    items = nearby_points(lat, lng, radius, mode, include_buildings, min_area)
    return jsonify({
        "items": items,
        "count": len(items),
        "radius_m": max(50, min(radius, MAX_RADIUS_M)),
        "min_area": min_area,
        "mode": mode,
        "coordinate_cache_ready": bool(items),
        "message": "" if items else "定位成功；這個範圍目前沒有已定位的主清冊地主。可放大範圍或用下方地區/地主/地段搜尋。",
    })


@app.get("/api/search")
def api_search():
    guard = require_login()
    if guard:
        return guard
    q = request.args.get("q", "")
    include_buildings = request.args.get("include_buildings") == "1"
    min_area = min_area_threshold(request.args.get("min_area", "0"))
    return jsonify({"items": district_lookup(q, include_buildings, min_area), "q": q, "min_area": min_area})


@app.get("/api/person")
def api_person():
    guard = require_login()
    if guard:
        return guard
    return jsonify(person_detail(
        owner_id=request.args.get("owner_id", ""),
        owner_name=request.args.get("owner_name", ""),
        address=request.args.get("address", ""),
        include_buildings=request.args.get("include_buildings") == "1",
        min_area_ping=min_area_threshold(request.args.get("min_area", "0")),
    ))


@app.get("/api/address-assets")
def api_address_assets():
    guard = require_login()
    if guard:
        return guard
    return jsonify(address_assets(request.args.get("point_id", ""), min_area_threshold(request.args.get("min_area", "0"))))


@app.post("/api/visit-note")
def api_visit_note():
    guard = require_login()
    if guard:
        return guard
    try:
        payload = request.get_json(force=True, silent=False) or {}
        return jsonify({"ok": True, "visit_log": save_visit_log(payload)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


LOGIN_HTML = """
<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>老蕭土地拜訪地圖</title>
  <style>
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; font-family: -apple-system, BlinkMacSystemFont, "PingFang TC", sans-serif; background: #f4f6f8; color: #1c2430; }
    form { width: min(360px, calc(100vw - 32px)); background: white; border: 1px solid #d8dee6; border-radius: 8px; padding: 24px; box-shadow: 0 18px 40px rgba(30, 41, 59, .12); }
    h1 { font-size: 22px; margin: 0 0 18px; }
    input, button { width: 100%; box-sizing: border-box; font-size: 16px; padding: 12px; border-radius: 6px; }
    input { border: 1px solid #b8c2cc; }
    button { margin-top: 12px; color: white; border: 0; background: #2166a5; font-weight: 700; }
    .hint { color: #526070; font-size: 13px; line-height: 1.45; margin: -6px 0 12px; word-break: break-all; }
    .error { color: #b42318; min-height: 24px; margin-top: 8px; }
  </style>
</head>
<body>
  <form method="post">
    <h1>老蕭土地拜訪地圖</h1>
    <div class="hint">固定用 {{ app_url }}；換 http/https、8787/8788、127.0.0.1/100.82... 會被手機視為不同登入。此裝置可保留約 {{ session_days }} 天。</div>
    <input name="password" type="password" placeholder="密碼" autofocus>
    <button>進入</button>
    <div class="error">{{ error }}</div>
  </form>
</body>
</html>
"""


INSTALL_HTML = """
<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>安裝老蕭土地拜訪地圖</title>
  <style>
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; font-family: -apple-system, BlinkMacSystemFont, "PingFang TC", sans-serif; background: #f6f8fb; color: #17202a; }
    main { width: min(440px, calc(100vw - 28px)); background: #fff; border: 1px solid #d7dee8; border-radius: 8px; padding: 22px; box-shadow: 0 18px 40px rgba(30, 41, 59, .10); }
    h1 { margin: 0 0 10px; font-size: 22px; }
    p { color: #526070; line-height: 1.55; }
    a.button { display: block; text-align: center; margin: 14px 0 10px; padding: 13px 14px; border-radius: 7px; background: #2166a5; color: white; text-decoration: none; font-weight: 700; }
    a.secondary { background: #2f7d4f; }
    a.ghost { background: #edf3f8; color: #1d4f80; }
    ol { padding-left: 22px; line-height: 1.6; color: #273444; }
    code { word-break: break-all; color: #1d4f80; }
  </style>
</head>
<body>
  <main>
    <h1>老蕭土地拜訪地圖</h1>
    <p>iPhone 最穩的安裝方式是用 Safari 把 HTTPS 地圖加入主畫面。資料仍留在 Mac。</p>
    <a class="button" href="{{ app_url }}">打開 HTTPS 地圖</a>
    <ol>
      <li>先按「打開 HTTPS 地圖」。</li>
      <li>若 iPhone 提示憑證不受信任，先回本頁下載下方 HTTPS 憑證並到設定信任。</li>
      <li>地圖打開後，按 Safari 分享鍵。</li>
      <li>選「加入主畫面」，名稱填「老蕭土地拜訪地圖」。</li>
      <li>用主畫面圖示打開後，再按定位。</li>
    </ol>
    <a class="button secondary" href="{{ ca_profile_url }}">備援：下載 HTTPS 憑證</a>
    <a class="button ghost" href="{{ profile_url }}">備援：下載描述檔桌面入口</a>
    <p>直接網址：<code>{{ app_url }}</code></p>
  </main>
</body>
</html>
"""


APP_HTML = """
<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>老蕭土地拜訪地圖</title>
  <link rel="stylesheet" href="/static/leaflet/leaflet.css">
  <script src="/static/leaflet/leaflet.js"></script>
  <style>
    :root { color-scheme: light; --line: #d7dee8; --text: #17202a; --muted: #617080; --brand: #2166a5; --land: #2f7d4f; --owner: #8a5a12; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang TC", sans-serif; color: var(--text); background: #f6f8fb; }
    header { height: 52px; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; background: #fff; border-bottom: 1px solid var(--line); }
    h1 { font-size: 18px; margin: 0; }
    main { display: grid; grid-template-rows: 46vh 1fr; height: calc(100vh - 52px); }
    #map { min-height: 280px; }
    .panel { overflow: auto; border-top: 1px solid var(--line); background: #fff; }
    .controls { display: grid; gap: 8px; padding: 10px; border-bottom: 1px solid var(--line); }
    .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .seg button { border: 1px solid var(--line); background: #fff; color: var(--text); padding: 9px 12px; border-radius: 6px; }
    .seg button.active { background: var(--brand); color: white; border-color: var(--brand); }
    button, select, input { font: inherit; }
    button { border: 1px solid var(--line); background: #fff; border-radius: 6px; padding: 9px 11px; }
    button.primary { background: var(--brand); color: white; border-color: var(--brand); font-weight: 700; }
    input[type="search"] { flex: 1; min-width: 190px; border: 1px solid var(--line); border-radius: 6px; padding: 10px; }
    label { color: var(--muted); font-size: 14px; }
    #status { padding: 9px 10px; font-size: 13px; color: var(--muted); border-bottom: 1px solid var(--line); }
    .list { display: grid; gap: 8px; padding: 10px; }
    .card { border: 1px solid var(--line); border-radius: 8px; padding: 10px; background: #fff; }
    .card.clickable { cursor: pointer; }
    .card.clickable:active { background: #f1f6fb; }
    .card h2 { font-size: 17px; margin: 0 0 6px; display: flex; justify-content: space-between; gap: 8px; }
    .meta { color: var(--muted); font-size: 13px; line-height: 1.45; }
    .asset { margin-top: 8px; padding-top: 8px; border-top: 1px solid #edf1f5; font-size: 14px; line-height: 1.45; }
    .leaflet-popup-content {
      max-width: min(310px, calc(100vw - 72px));
      max-height: min(230px, calc(46vh - 78px));
      overflow-y: auto;
      -webkit-overflow-scrolling: touch;
      overscroll-behavior: contain;
      padding-right: 4px;
    }
    .leaflet-popup-content-wrapper { border-radius: 8px; }
    .group-popup-head {
      position: sticky;
      top: 0;
      z-index: 1;
      background: #fff;
      padding-bottom: 6px;
      border-bottom: 1px solid #edf1f5;
    }
    .group-popup-row button { margin-top: 6px; }
    .pill { display: inline-flex; align-items: center; border-radius: 999px; padding: 2px 8px; font-size: 12px; background: #eef4fb; color: #1d4f80; white-space: nowrap; }
    .pill.land { background: #ecf7ef; color: var(--land); }
    .pill.owner { background: #fff4df; color: var(--owner); }
    .visit { margin-top: 8px; padding-top: 8px; border-top: 1px solid #edf1f5; display: grid; gap: 6px; }
    .visit textarea { width: 100%; min-height: 58px; resize: vertical; border: 1px solid var(--line); border-radius: 6px; padding: 8px; }
    .visit .saved { color: #2f7d4f; font-size: 12px; min-height: 18px; }
    .owner-marker-label {
      border: 1px solid rgba(33, 102, 165, .35);
      border-radius: 6px;
      background: rgba(255, 255, 255, .96);
      color: #17202a;
      font-size: 13px;
      font-weight: 700;
      padding: 2px 6px;
      box-shadow: 0 2px 8px rgba(23, 32, 42, .14);
      white-space: nowrap;
    }
    .coord-group-label {
      border: 1px solid rgba(33, 102, 165, .45);
      border-radius: 8px;
      background: rgba(255, 255, 255, .98);
      color: #17202a;
      font-size: 12px;
      font-weight: 700;
      line-height: 1.35;
      padding: 4px 7px;
      box-shadow: 0 3px 10px rgba(23, 32, 42, .18);
      min-width: 132px;
      max-width: 180px;
      white-space: normal;
      word-break: keep-all;
    }
    .visit-group-marker {
      width: 34px;
      height: 34px;
      border-radius: 999px;
      display: grid;
      place-items: center;
      background: #2166a5;
      color: #fff;
      border: 3px solid #fff;
      font-size: 15px;
      font-weight: 800;
      box-shadow: 0 4px 12px rgba(23, 32, 42, .28);
    }
    .visit-group-marker::after {
      content: "";
      position: absolute;
      left: 50%;
      bottom: -8px;
      width: 10px;
      height: 10px;
      background: inherit;
      border-right: 3px solid #fff;
      border-bottom: 3px solid #fff;
      transform: translateX(-50%) rotate(45deg);
    }
    .asset-pin {
      --pin-color: #2563eb;
      width: 30px;
      height: 30px;
      border-radius: 999px 999px 999px 0;
      background: var(--pin-color);
      border: 3px solid #fff;
      transform: rotate(-45deg);
      box-shadow: 0 4px 12px rgba(23, 32, 42, .28);
    }
    .asset-pin::after {
      content: "";
      position: absolute;
      width: 10px;
      height: 10px;
      border-radius: 999px;
      background: #fff;
      left: 50%;
      top: 50%;
      transform: translate(-50%, -50%);
    }
    @media (min-width: 820px) {
      main { grid-template-columns: minmax(460px, 1fr) 430px; grid-template-rows: 1fr; }
      .panel { border-top: 0; border-left: 1px solid var(--line); }
    }
  </style>
</head>
<body>
  <header>
    <h1>老蕭土地拜訪地圖</h1>
    <button id="locate">定位</button>
  </header>
  <main>
    <div id="map"></div>
    <section class="panel">
      <div class="controls">
        <div class="row seg">
          <button id="modeOwner" class="active">附近地主</button>
          <button id="modeLand">附近土地</button>
        </div>
        <div class="row">
          <label>範圍
            <select id="radius">
              <option value="250">250 公尺</option>
              <option value="500" selected>500 公尺</option>
              <option value="1000">1000 公尺</option>
            </select>
          </label>
          <label>坪數
            <select id="minArea">
              <option value="0" selected>不限</option>
              <option value="50">50 坪以上</option>
              <option value="100">100 坪以上</option>
              <option value="200">200 坪以上</option>
              <option value="300">300 坪以上</option>
              <option value="500">500 坪以上</option>
            </select>
          </label>
          <label><input type="checkbox" id="includeBuildings"> 包含建物</label>
          <label><input type="checkbox" id="hideHomeShares" checked> 隱藏疑似住家</label>
          <button class="primary" id="nearby">查附近</button>
        </div>
        <div class="row">
          <input type="search" id="q" placeholder="先可輸入林口、青埔、地段、地主姓名">
          <button id="search">搜尋</button>
        </div>
      </div>
      <div id="status">等待定位或搜尋。</div>
      <div id="list" class="list"></div>
    </section>
  </main>
  <script>
    let mode = "landlord";
    let coordinatePoints = 0;
    let current = {{ center|tojson }};
    const map = L.map("map").setView([current.lat, current.lng], 15);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(map);
    const markers = L.layerGroup().addTo(map);
    const posMarker = L.marker([current.lat, current.lng]).addTo(map).bindPopup("目前定位");
    const statusEl = document.querySelector("#status");
    const listEl = document.querySelector("#list");
    const includeBuildings = () => document.querySelector("#includeBuildings").checked ? "1" : "0";
    const minArea = () => document.querySelector("#minArea").value || "0";
    const minAreaText = () => minArea() === "0" ? "不限坪數" : `${minArea()} 坪以上`;
    const hideHomeShares = () => document.querySelector("#hideHomeShares").checked;
    const visitTargets = new Map();
    let visitSeq = 0;
    function setStatus(text) { statusEl.textContent = text; }
    function setMode(next) {
      mode = next;
      document.querySelector("#modeOwner").classList.toggle("active", mode === "landlord");
      document.querySelector("#modeLand").classList.toggle("active", mode === "land");
      setStatus(mode === "landlord" ? "附近地主：以戶籍/登記地址作拜訪點。" : "附近土地：以地段地號/地籍位置作土地點。");
    }
    function esc(text) {
      return String(text || "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
    }
    function landText(item) {
      return [item.city, item.district, item.section, item.sub_section, item.land_no].filter(Boolean).join(" ");
    }
    function assetKindLabel(type) {
      return String(type || "土地") === "建物" ? "建物/住址線索" : "持有土地";
    }
    function valuePills(item) {
      return item && item.likely_home_share ? `<span class="pill owner">${esc(item.value_label || "疑似住家/已蓋")}</span>` : "";
    }
    function surfaceReasonText(item) {
      return item && item.surface_reason ? `<br><span class="muted">已蓋判斷：${esc(item.surface_reason)}</span>` : "";
    }
    function geocodeText(item) {
      const labels = {
        doorplate_exact: "門牌吻合",
        doorplate_nearest_same_alley: "同巷弄概略",
        doorplate_nearest_same_lane: "同巷概略",
        doorplate_nearest_same_street: "同路街概略"
      };
      return labels[item.geocode_confidence] || item.geocode_confidence || "";
    }
    function areaText(item) {
      const area = item.max_area_ping || item.area_ping || "";
      if (!area) return "";
      return item.max_area_ping ? `最大面積坪：${esc(area)}` : `面積坪：${esc(area)}`;
    }
    function assetAreaText(item) {
      return item && item.area_ping ? esc(item.area_ping) : "未取得";
    }
    function areaSourceText(item) {
      if (!item || !item.area_source) return "";
      if (String(item.area_source).includes("missing_area")) return "面積來源：尚未取得，需新舊地號對照/外部補查";
      if (String(item.area_source).includes("master_list_area")) return "面積來源：主清冊/既有快取";
      if (String(item.area_source).includes("multi_target")) return "面積來源：官方新舊地號多新號合計候選";
      if (String(item.area_source).includes("neighbor_inferred")) return "面積來源：官方新舊地號鄰接子號推定候選";
      if (String(item.area_source).includes("old_new")) return "面積來源：官方新舊地號對照 + NLSC土地標示";
      if (String(item.area_source).includes("same_section_unique")) return "面積來源：同段同地號唯一候選，小段待校正";
      if (String(item.area_source).includes("nlsc")) return "面積來源：NLSC土地標示";
      if (String(item.area_source).includes("housepro_new_holdings")) return "面積來源：HousePro原始資料";
      if (String(item.area_source).includes("review")) return "面積來源：HousePro土地評述";
      if (String(item.area_source).includes("official")) return "面積來源：官方indexed";
      return `面積來源：${esc(item.area_source)}`;
    }
    function markerColor(item) {
      return item.asset_marker_color || "#2563eb";
    }
    function markerIcon(item) {
      const color = markerColor(item);
      return L.divIcon({
        className: "",
        html: `<div class="asset-pin" style="--pin-color:${esc(color)}" title="${esc(item.asset_grade_label || "")}"></div>`,
        iconSize: [30, 30],
        iconAnchor: [15, 30],
        popupAnchor: [0, -28]
      });
    }
    function groupMarkerIcon(groupItems) {
      const priority = ["#d93025", "#f97316", "#7c3aed", "#8b949e", "#2563eb"];
      const colors = (groupItems || []).map(markerColor);
      const color = priority.find(c => colors.includes(c)) || colors[0] || "#2563eb";
      const count = (groupItems || []).length;
      return L.divIcon({
        className: "",
        html: `<div class="visit-group-marker" style="background:${esc(color)}">${esc(count)}</div>`,
        iconSize: [34, 42],
        iconAnchor: [17, 42],
        popupAnchor: [0, -40]
      });
    }
    function registerVisitTarget(item) {
      const key = `visit_${++visitSeq}`;
      const addressLevel = item.address || "";
      const addressPointId = String(item.point_id || "").startsWith("master_addr_") ? item.point_id : "";
      visitTargets.set(key, {
        point_id: addressPointId,
        owner_name: "",
        owner_id: "",
        address: addressLevel,
        city: item.city || "",
        district: item.district || "",
        section: "",
        sub_section: "",
        land_no: ""
      });
      return key;
    }
    function visitSummary(log) {
      log = log || {};
      return log.note ? "已有備註" : "尚未紀錄";
    }
    function visitBlock(key, log) {
      log = log || {};
      return `<div class="visit" data-visit-key="${esc(key)}" onclick="event.stopPropagation()">
        <b>這個地址拜訪備註</b>
        <div class="meta">${esc(visitSummary(log))}</div>
        <textarea id="visitNote_${esc(key)}" placeholder="拜訪備註、意願、下次要問的事" onclick="event.stopPropagation()">${esc(log.note || "")}</textarea>
        <button onclick="event.stopPropagation(); saveVisit('${esc(key)}')">儲存備註</button>
        <div class="saved" id="visitSaved_${esc(key)}"></div>
      </div>`;
    }
    window.saveVisit = async function(key) {
      const target = visitTargets.get(key);
      if (!target) return;
      const payload = {
        ...target,
        status: "",
        note: document.getElementById(`visitNote_${key}`).value,
        next_action_at: "",
        mark_visited: false
      };
      const res = await fetch("/api/visit-note", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      const saved = document.getElementById(`visitSaved_${key}`);
      if (!data.ok) {
        if (saved) saved.textContent = data.error || "儲存失敗";
        return;
      }
      if (saved) saved.textContent = "已儲存";
      setStatus("拜訪紀錄已寫入本機 DB。");
    };
    function quickSearch(q) {
      document.querySelector("#q").value = q;
      runSearch();
    }
    window.openExternalNavigation = function(address) {
      if (!address) return;
      const ok = confirm("會開啟 Google 地圖，並只把這一筆地址送到 Google 作導航。要繼續嗎？");
      if (!ok) return;
      window.open(`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(address)}`, "_blank", "noopener");
    };
    window.expandAddressPoint = function(pointId) {
      loadAddressAssets({ point_id: pointId });
    };
    window.expandOwner = function(ownerName, ownerId, address) {
      loadPerson({ owner_name: ownerName || "", owner_id: ownerId || "", address: address || "", force_land_only: true });
    };
    function renderEmpty(message) {
      listEl.innerHTML = `<div class="card meta">${esc(message || "沒有可顯示資料。")}
        <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:10px;">
          ${["林口","青埔","大園","蘆竹","航空城","沙崙","三塊石","客運段"].map(q => `<button onclick="quickSearch('${q}')">${q}</button>`).join("")}
        </div>
      </div>`;
    }
    function render(items, withMarkers, emptyMessage) {
      listEl.innerHTML = "";
      markers.clearLayers();
      const markerCoords = [];
      const originalCount = items.length;
      if (hideHomeShares()) {
        items = items.filter(item => !item.likely_home_share);
      }
      const hiddenCount = originalCount - items.length;
      if (!items.length) {
        renderEmpty(emptyMessage);
        if (hiddenCount) setStatus(`已隱藏 ${hiddenCount} 筆疑似住家/已蓋持分。取消勾選可查看。`);
        return 0;
      }
      const coordCounts = {};
      const coordSeen = {};
      const coordNames = {};
      const coordItems = {};
      if (withMarkers) {
        for (const item of items) {
          if (item.lat && item.lng) {
            const lat = Number(item.lat);
            const lng = Number(item.lng);
            if (Number.isFinite(lat) && Number.isFinite(lng)) {
              const key = `${lat.toFixed(7)},${lng.toFixed(7)}`;
              coordCounts[key] = (coordCounts[key] || 0) + 1;
              if (!coordNames[key]) coordNames[key] = [];
              const name = item.owner_name || landText(item);
              if (name && !coordNames[key].includes(name)) coordNames[key].push(name);
              if (!coordItems[key]) coordItems[key] = [];
              coordItems[key].push(item);
            }
          }
        }
      }
      for (const item of items) {
        const card = document.createElement("div");
        card.className = "card clickable";
        const dist = item.distance_m != null ? `<span class="pill">${Math.round(item.distance_m)}m</span>` : "";
        const kind = item.type || "土地";
        const visitKey = registerVisitTarget(item);
        card.innerHTML = `
          <h2><span>${esc(item.owner_name || landText(item) || "未命名")}</span>${dist}</h2>
          <div class="meta">
            <span class="pill ${kind === "土地" ? "land" : "owner"}">${esc(kind)}</span>
            <span class="pill">${esc(item.source || "")}</span>
            ${valuePills(item)}
            ${item.asset_grade_label ? `<span class="pill" style="background:${esc(item.asset_marker_color || "#2563eb")}22;color:${esc(item.asset_marker_color || "#2563eb")}">${esc(item.asset_grade_label)}</span>` : ""}
            ${geocodeText(item) ? `<span class="pill">${esc(geocodeText(item))}</span>` : ""}
            <div>${String(item.point_id || "").startsWith("master_addr_") ? "拜訪地址土地摘要" : "土地/建物位置"}：${esc(landText(item))}</div>
            ${areaText(item) ? `<div>${areaText(item)}</div>` : ""}
            <div>身分證/統編：${esc(item.owner_id_masked || "")}</div>
            ${item.identity_source ? `<div>身分來源：${esc(item.identity_source)}</div>` : ""}
            <div>拜訪地址/戶籍登記地址：${esc(item.address || "")}</div>
            <div>電話：${esc(item.phone || "")}</div>
            ${surfaceReasonText(item)}
          </div>
          ${visitBlock(visitKey, item.visit_log)}
        `;
        const btn = document.createElement("button");
        const isAddressPoint = String(item.point_id || "").startsWith("master_addr_");
        const openItem = () => isAddressPoint ? loadAddressAssets(item) : loadPerson(item);
        btn.textContent = isAddressPoint ? "看這個點" : "看這個地主";
        btn.onclick = (event) => { event.stopPropagation(); openItem(); };
        card.onclick = openItem;
        card.appendChild(btn);
        listEl.appendChild(card);
        if (withMarkers && item.lat && item.lng) {
          const baseLat = Number(item.lat);
          const baseLng = Number(item.lng);
          if (!Number.isFinite(baseLat) || !Number.isFinite(baseLng)) continue;
          const coordKey = `${baseLat.toFixed(7)},${baseLng.toFixed(7)}`;
          const overlapTotal = coordCounts[coordKey] || 1;
          const overlapIndex = coordSeen[coordKey] || 0;
          coordSeen[coordKey] = overlapIndex + 1;
          let markerLat = baseLat;
          let markerLng = baseLng;
          if (overlapTotal > 1) {
            if (overlapIndex > 0) continue;
          }
          markerCoords.push([markerLat, markerLng]);
          const popupTitle = esc(item.owner_name || landText(item));
          const popupLand = esc(landText(item));
          const popupAddr = esc(item.address || "");
          const popupButton = String(item.point_id || "").startsWith("master_addr_")
            ? `<br><button onclick="window.expandAddressPoint('${esc(item.point_id)}')">看這個點</button>`
            : `<br><button onclick="window.expandOwner('${esc(item.matched_owner_name || item.owner_name || "")}', '${esc(item.owner_id || "")}', '${esc(item.address || "")}')">看這個地主</button>`;
          const overlapNote = overlapTotal > 1 ? `<br><span class="muted">同門牌重疊點 ${overlapIndex + 1}/${overlapTotal}</span>` : "";
          const overlapNames = overlapTotal > 1
            ? `<br><span class="muted">同門牌全部點：${esc((coordNames[coordKey] || []).slice(0, 8).join("、"))}</span>`
            : "";
          let marker;
          if (overlapTotal > 1) {
            const groupRows = (coordItems[coordKey] || []).slice(0, 12).map(g => {
              const gTitle = esc(g.owner_name || landText(g));
              const gLand = esc(landText(g));
              const gAddr = esc(g.address || "");
              const gButton = String(g.point_id || "").startsWith("master_addr_")
                ? `<button onclick="window.expandAddressPoint('${esc(g.point_id)}')">看這個點</button>`
                : `<button onclick="window.expandOwner('${esc(g.matched_owner_name || g.owner_name || "")}', '${esc(g.owner_id || "")}', '${esc(g.address || "")}')">看這個地主</button>`;
              return `<div class="asset group-popup-row"><b>${gTitle}</b><br>${gLand}<br>${gAddr}<br>${gButton}</div>`;
            }).join("");
            marker = L.marker([markerLat, markerLng], { icon: groupMarkerIcon(coordItems[coordKey] || []), title: `同座標/同門牌 ${overlapTotal} 筆` }).addTo(markers).bindPopup(`<div class="group-popup-head"><b>同座標/同門牌 ${overlapTotal} 筆</b>${overlapNames}</div>${groupRows}`);
          } else {
            const surfaceNote = item.surface_status ? `<br>${esc(item.surface_status)}${item.surface_reason ? `：${esc(item.surface_reason)}` : ""}` : "";
            marker = L.marker([markerLat, markerLng], { icon: markerIcon(item), title: item.asset_grade_label || "" }).addTo(markers).bindPopup(`${popupTitle}<br>${popupLand}<br>${popupAddr}<br>${esc(item.asset_grade_label || "")}${item.asset_grade_reason ? `：${esc(item.asset_grade_reason)}` : ""}${surfaceNote}${overlapNote}${overlapNames}${popupButton}`);
          }
        }
      }
      if (withMarkers && markerCoords.length) {
        if (markerCoords.length === 1) {
          map.setView(markerCoords[0], Math.max(map.getZoom(), 17));
        } else {
          map.fitBounds(markerCoords, { padding: [28, 28], maxZoom: 17 });
        }
      }
      if (hiddenCount) {
        setStatus(`顯示 ${items.length} 筆；坪數 ${minAreaText()}；已隱藏 ${hiddenCount} 筆疑似住家/已蓋持分。`);
      }
      return markerCoords.length;
    }
    async function loadNearby() {
      const radius = document.querySelector("#radius").value;
      setStatus(`查詢 ${radius} 公尺內資料中...`);
      const res = await fetch(`/api/nearby?lat=${current.lat}&lng=${current.lng}&radius=${radius}&mode=${mode}&include_buildings=${includeBuildings()}&min_area=${minArea()}`);
      const data = await res.json();
      setStatus(data.message || `找到 ${data.count} 筆；坪數 ${minAreaText()}。`);
      render(data.items || [], true, data.message);
    }
    async function runSearch() {
      const q = document.querySelector("#q").value.trim();
      if (!q) return;
      setStatus("搜尋中...");
      const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&include_buildings=${includeBuildings()}&min_area=${minArea()}`);
      const data = await res.json();
      const items = data.items || [];
      const markerCount = render(items, true, `搜尋「${q}」沒有資料。`);
      if (!items.length) {
        setStatus(`搜尋「${q}」沒有資料。`);
      } else if (markerCount) {
        setStatus(`搜尋「${q}」找到 ${items.length} 筆，其中 ${markerCount} 筆已帶到地圖；坪數 ${minAreaText()}。`);
      } else {
        setStatus(`搜尋「${q}」找到 ${items.length} 筆，但這些地址尚未座標化，地圖暫時無法定位。`);
      }
    }
    async function loadPerson(item) {
      setStatus("讀取人檔持有土地...");
      const includeBuildingsParam = item.force_land_only ? "0" : includeBuildings();
      const ownerName = item.matched_owner_name || item.owner_name || "";
      const params = new URLSearchParams({ owner_name: ownerName, owner_id: item.owner_id || "", address: item.address || "", include_buildings: includeBuildingsParam, min_area: minArea() });
      const res = await fetch(`/api/person?${params.toString()}`);
      const data = await res.json();
      const personVisitKey = registerVisitTarget({ address: item.address || data.context_address || (data.addresses || [])[0] || "" });
      const personVisitLog = data.assets && data.assets[0] ? data.assets[0].visit_log : {};
      listEl.innerHTML = `<div class="card"><h2>${esc(data.owner_name || ownerName)}</h2>
        <div class="meta">身分證/統編：${esc(data.owner_id || data.owner_id_masked || "")}<br>${data.resolved_identity && data.resolved_identity.source ? `身分來源：${esc(data.resolved_identity.source)}<br>` : ""}拜訪地址/戶籍登記地址：${esc((data.addresses || []).join(" / "))}<br>電話：${esc((data.phones || []).join(" / "))}</div>
        ${visitBlock(personVisitKey, personVisitLog)}
        ${(data.assets || []).map(a => `<div class="asset"><b>${esc(assetKindLabel(a.type))}</b> ${valuePills(a)} ${esc([a.city,a.district,a.section,a.sub_section,a.land_no].filter(Boolean).join(" "))}<br>身分證/統編：${esc(a.owner_id || a.owner_id_masked || "")}<br>電話：${esc(a.phone) || "無"}　面積坪：${assetAreaText(a)}　分類：${esc(a.category)}　次序：${esc(a.seq)}${areaSourceText(a) ? `<br>${areaSourceText(a)}` : ""}${surfaceReasonText(a)}</div>`).join("")}
      </div>`;
      setStatus(`這個人目前列出 ${data.asset_count} 筆持有土地/建物線索；坪數 ${minAreaText()}。`);
    }
    async function loadAddressAssets(item) {
      setStatus("讀取這個拜訪地址下的地主與土地...");
      const params = new URLSearchParams({ point_id: item.point_id || "", min_area: minArea() });
      const res = await fetch(`/api/address-assets?${params.toString()}`);
      const data = await res.json();
      const navAddress = encodeURIComponent(data.address || "");
      const addressVisitKey = registerVisitTarget({ point_id: data.point_id, address: data.address || item.address || "" });
      const addressVisitLog = data.owner_summaries && data.owner_summaries[0] ? data.owner_summaries[0].visit_log : {};
      listEl.innerHTML = `<div class="card"><h2>拜訪地址：${esc(data.address || item.address)}</h2>
        <div class="meta">
          ${geocodeText(data) ? `<span class="pill">${esc(geocodeText(data))}</span>` : ""}
          這個拜訪地址的地主：${esc((data.owners || []).join(" / "))}<br>
          電話：${esc((data.phones || []).join(" / "))}
        </div>
        ${visitBlock(addressVisitKey, addressVisitLog)}
        ${data.address ? `<button onclick="window.openExternalNavigation(decodeURIComponent('${navAddress}'))">用 Google 地圖導航</button>` : ""}
        ${(data.same_coord_points || []).length ? `<div class="asset"><b>同門牌/同座標其他拜訪點</b>${(data.same_coord_points || []).map(p => `<div class="asset"><b>${esc(p.owner_name)}</b> ${esc(p.owner_id || p.owner_id_masked || "")}<br>${esc(p.land_text || "")}<br>${esc(p.address || "")}<br>最大面積坪：${esc(p.max_area_ping || "")}　來源：${esc(p.source || "")}<br><button onclick="window.expandAddressPoint('${esc(p.point_id)}')">看這個點</button></div>`).join("")}</div>` : ""}
        ${(data.owner_summaries || []).map(o => `<div class="asset"><b>${esc(o.owner_name)}</b> ${esc(o.owner_id || o.owner_id_masked || "")}<br>${o.identity_source ? `身分來源：${esc(o.identity_source)}<br>` : ""}電話：${esc((o.phones || []).join(" / ")) || "無"}<br>此拜訪地址直接命中土地：${esc(o.asset_count)}　同人全部土地：${esc(o.person_total_land_count || o.asset_count)}　疑似住家/已蓋：${esc(o.likely_home_share_count || 0)}${o.can_deep_lookup ? "" : "<br>尚未有 full ID，只顯示此地址可確定資料"}${(o.address_clues || []).length ? `<br><span class="muted">同址線索（不等於此地主）：${(o.address_clues || []).map(c => `${esc(c.owner_name || "")} ${esc(c.owner_id || c.owner_id_masked || "")}${c.phone ? " " + esc(c.phone) : ""}`).join(" / ")}</span>` : ""}<br><button onclick="window.expandOwner('${esc(o.owner_name)}','${esc(o.owner_id || "")}','${esc(o.context_address || data.address || "")}')">看同人完整頁</button>${(o.person_assets || []).length ? `<div class="meta">這個人名下土地</div>${(o.person_assets || []).map(a => `<div class="asset"><b>${esc(assetKindLabel(a.type))}</b> ${valuePills(a)} ${esc([a.city,a.district,a.section,a.sub_section,a.land_no].filter(Boolean).join(" "))}<br>身分證/統編：${esc(a.owner_id || a.owner_id_masked || "")}<br>電話：${esc(a.phone) || "無"}　面積坪：${assetAreaText(a)}　分類：${esc(a.category)}　來源：${esc(a.source || "")}${areaSourceText(a) ? `<br>${areaSourceText(a)}` : ""}${surfaceReasonText(a)}</div>`).join("")}` : ""}</div>`).join("")}
        ${(data.assets || []).map(a => `<div class="asset"><b>${esc(assetKindLabel(a.type))}</b> ${valuePills(a)} ${esc(a.owner_name)} ${esc(a.owner_id || a.owner_id_masked || "")}<br>土地/建物位置：${esc([a.city,a.district,a.section,a.sub_section,a.land_no].filter(Boolean).join(" "))}<br>拜訪地址/戶籍登記地址：${esc(a.address || data.address || "")}<br>電話：${esc(a.phone) || "無"}　面積坪：${assetAreaText(a)}　分類：${esc(a.category)}　來源：${esc(a.source)}${areaSourceText(a) ? `<br>${areaSourceText(a)}` : ""}${surfaceReasonText(a)}</div>`).join("")}
      </div>`;
      setStatus(`這個拜訪地址目前列出 ${data.asset_count} 筆土地/建物線索；坪數 ${minAreaText()}。`);
    }
    document.querySelector("#modeOwner").onclick = () => setMode("landlord");
    document.querySelector("#modeLand").onclick = () => setMode("land");
    document.querySelector("#nearby").onclick = loadNearby;
    document.querySelector("#search").onclick = runSearch;
    document.querySelector("#hideHomeShares").onchange = () => {
      const q = document.querySelector("#q").value.trim();
      if (q) runSearch(); else loadNearby();
    };
    document.querySelector("#minArea").onchange = () => {
      const q = document.querySelector("#q").value.trim();
      if (q) runSearch(); else loadNearby();
    };
    document.querySelector("#q").addEventListener("keydown", e => { if (e.key === "Enter") runSearch(); });
    document.querySelector("#locate").onclick = () => {
      if (!navigator.geolocation) { setStatus("手機不支援定位。"); return; }
      setStatus("定位中...");
      navigator.geolocation.getCurrentPosition(pos => {
        current = { lat: pos.coords.latitude, lng: pos.coords.longitude };
        map.setView([current.lat, current.lng], 16);
        posMarker.setLatLng([current.lat, current.lng]).bindPopup("目前定位").openPopup();
        loadNearby();
      }, err => setStatus(`定位失敗：${err.message}`), { enableHighAccuracy: true, timeout: 12000 });
    };
    fetch("/api/status").then(r => r.json()).then(data => {
      coordinatePoints = data.coordinate_points || 0;
      if (!coordinatePoints) {
        setStatus("手機地圖已啟動；定位可用，但主清冊地址座標尚未匯入。先用搜尋。");
        renderEmpty("目前尚未匯入主清冊地址座標，500 公尺附近查詢暫時不會有點。");
      }
    });
  </script>
</body>
</html>
"""


def main() -> int:
    target = int(os.environ.get("LAOXIAO_MAP_NOFILE_TARGET", "4096"))
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        new_soft = min(max(soft, target), hard if hard > 0 else target)
        if new_soft > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
            print(f"Raised open-file limit from {soft} to {new_soft}", flush=True)
    except Exception as exc:
        print(f"Unable to raise open-file limit: {type(exc).__name__}: {exc}", flush=True)
    ensure_cache()
    if os.environ.get("LAOXIAO_MAP_REFRESH_AREA_ON_START", "0") == "1":
        refresh_point_area_summaries()
    host = os.environ.get("LAOXIAO_MAP_HOST", "0.0.0.0")
    port = int(os.environ.get("LAOXIAO_MAP_PORT", "8787"))
    ssl_context = None
    if os.environ.get("LAOXIAO_MAP_HTTPS", "0") == "1":
        ssl_context = (str(SERVER_CERT), str(SERVER_KEY))
    _password()
    # Avoid slow reverse-DNS lookup in Python's HTTPServer.server_bind on this Mac.
    socket.getfqdn = lambda name="": name or "localhost"  # type: ignore[assignment]
    scheme = "https" if ssl_context else "http"
    print(f"老蕭土地拜訪地圖：{scheme}://127.0.0.1:{port}")
    print(f"Tailscale 可試：{scheme}://100.82.150.41:{port}")
    print(f"密碼檔：{PASSWORD_FILE}")
    app.run(host=host, port=port, debug=False, ssl_context=ssl_context)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
