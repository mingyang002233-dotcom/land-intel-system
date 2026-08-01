#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build and maintain the master-list address geocode queue for the private
mobile visit map.

First version scope:
- master-list formal land sheets only
- one point per unique owner mailing/registration address
- master-list formal land sheets + HousePro newly bought land-owner addresses
- no 小白機, no building-owner address points
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
MASTER_DB = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/EXCEL處理區/大總表0609正式版_目前使用/大總表0609正式版.db")
HOUSEPRO_DB = ROOT / "database" / "housepro_new_20260723_holdings.db"
ACTIVE_V2_DB = ROOT / "database" / "housepro_active_v2.db"
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
EXPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告/手機拜訪地圖地址座標")
MASTER_SHEETS = ["主清冊", "建地", "土地雜", "中壢火車站合建", "已售出", "已徵收", "備查", "退件區", "隱匿地址"]
DAILY_LIMIT = 10000
DEFAULT_PRIORITY_KEYWORDS = [
    "林口",
    "工六路",
    "工二區",
    "文化三路",
    "文化二路",
    "青埔",
    "A18",
    "高鐵",
    "領航",
    "大園",
    "蘆竹",
    "航空城",
    "三塊石",
    "沙崙",
    "客運段",
    "竹圍",
    "菓林",
    "拔子林",
    "中壢",
]
HOUSEPRO_PRIORITY_REGIONS = [
    ("新北市", "林口區", "林口"),
    ("新北市", "泰山區", "泰山/塭仔圳"),
    ("新北市", "新莊區", "新莊/塭仔圳"),
    ("桃園市", "大園區", "航空城/大園"),
    ("桃園市", "蘆竹區", "航空城/蘆竹"),
    ("桃園市", "中壢區", "青埔/A18/中壢"),
]
SOURCE_PRIORITY = {
    "主清冊/建地": 800,
    "主清冊/主清冊": 700,
    "主清冊/土地雜": 500,
    "HousePro土地/new_lands": 460,
    "HousePro土地/housepro": 430,
    "主清冊/已售出": 350,
    "主清冊/已徵收": 320,
    "主清冊/中壢火車站合建": 300,
    "主清冊/隱匿地址": 180,
    "主清冊/備查": 120,
    "主清冊/退件區": 80,
}


def clean(value: Any) -> str:
    return str(value or "").strip()


def norm_addr(value: Any) -> str:
    text = clean(value)
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).replace("臺", "台")
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[，,。．.]", "", text)
    return text


def geocodable(addr: str) -> bool:
    if not addr or addr in {"(圖)", "圖"}:
        return False
    if "*" in addr:
        return False
    return bool(re.search(r"[縣市].{0,8}[區鄉鎮市]", addr))


def address_key(normalized: str) -> str:
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:20]


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    else:
        con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def norm_section(value: Any) -> str:
    return re.sub(r"\([^)]*\)", "", clean(value))


def norm_land_no(value: Any) -> str:
    return clean(value).replace("地號", "")


def is_full_owner_id(value: Any) -> bool:
    text = clean(value)
    return bool(text and "*" not in text and len(text) >= 8)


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
    phones: list[str] = []
    for part in re.split(r"[、,，;/\s]+", clean(value)):
        if part and looks_like_phone(part) and part not in phones:
            phones.append(part)
    return " / ".join(phones)


def active_contact_phones(con: sqlite3.Connection | None, owner_id: Any) -> list[str]:
    owner_id = clean(owner_id)
    if con is None or not is_full_owner_id(owner_id):
        return []
    phones: list[str] = []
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
        if looks_like_phone(phone) and phone not in phones:
            phones.append(phone)
    return phones


def housepro_review_area(
    con: sqlite3.Connection | None,
    *,
    city: str,
    district: str,
    section: str,
    sub_section: str,
    land_no: str,
) -> tuple[str, str]:
    if con is None:
        return "", ""
    row = con.execute(
        """
        SELECT area_ping, review_category
        FROM housepro_land_review_index
        WHERE city=? AND district=? AND section=? AND sub_section=? AND land_no=?
          AND area_ping IS NOT NULL
        """,
        (clean(city), clean(district), norm_section(section), clean(sub_section), norm_land_no(land_no)),
    ).fetchone()
    if not row:
        return "", ""
    return clean(row["area_ping"]), clean(row["review_category"])


def area_bucket(area_ping: Any) -> str:
    area = parse_float(area_ping)
    if area >= 500:
        return "500坪以上"
    if area >= 300:
        return "300-499坪"
    if area >= 200:
        return "200-299坪"
    if area >= 100:
        return "100-199坪"
    if area > 0:
        return "100坪以下"
    return "無坪數"


def parse_float(value: Any) -> float:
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


def owner_display_label(rows: list[sqlite3.Row], max_names: int = 4) -> tuple[str, str]:
    owners: list[dict[str, str]] = []
    by_name: dict[str, dict[str, str]] = {}
    by_id: dict[str, dict[str, str]] = {}
    for row in rows:
        name = clean(row["owner_name"])
        owner_id = clean(row["owner_id"])
        if not (name or owner_id):
            continue
        existing = by_name.get(name) if name else None
        if not existing and owner_id:
            existing = by_id.get(owner_id)
        if existing:
            if owner_id and not existing.get("owner_id"):
                existing["owner_id"] = owner_id
                by_id[owner_id] = existing
            if name and not existing.get("owner_name"):
                existing["owner_name"] = name
                by_name[name] = existing
            continue
        item = {"owner_name": name, "owner_id": owner_id}
        owners.append(item)
        if name:
            by_name[name] = item
        if owner_id:
            by_id[owner_id] = item
    names = [item["owner_name"] or item["owner_id"] for item in owners if item.get("owner_name") or item.get("owner_id")]
    count = len(owners)
    best_single_id = owners[0]["owner_id"] if count == 1 and owners else ""
    if count <= 1:
        return (names[0] if names else "", best_single_id)
    if count <= max_names:
        return "、".join(names), ""
    return f"{'、'.join(names[:max_names])} 等{count}位", ""


def upsert_address(
    con: sqlite3.Connection,
    *,
    key: str,
    raw_addr: str,
    normalized: str,
    source_scope: str,
    first_source: str,
    now: str,
) -> None:
    con.execute(
        """
        INSERT INTO mobile_geocode_addresses(
            address_key, address_text, normalized_address, source_scope,
            first_source, source_count, status, updated_at
        ) VALUES (?, ?, ?, ?, ?, 0, 'pending', ?)
        ON CONFLICT(address_key) DO UPDATE SET
            address_text = CASE
                WHEN mobile_geocode_addresses.address_text IS NULL OR mobile_geocode_addresses.address_text=''
                THEN excluded.address_text ELSE mobile_geocode_addresses.address_text END,
            normalized_address = excluded.normalized_address,
            source_scope = CASE
                WHEN mobile_geocode_addresses.source_scope = excluded.source_scope THEN mobile_geocode_addresses.source_scope
                ELSE 'mixed' END,
            first_source = CASE
                WHEN mobile_geocode_addresses.first_source IS NULL OR mobile_geocode_addresses.first_source=''
                THEN excluded.first_source ELSE mobile_geocode_addresses.first_source END,
            source_count = source_count + 1,
            updated_at = excluded.updated_at
        """,
        (key, raw_addr, normalized, source_scope, first_source, now),
    )


def insert_housepro_land_asset(
    out: sqlite3.Connection,
    active: sqlite3.Connection | None,
    row: sqlite3.Row,
    *,
    now: str,
    priority_bucket: str,
) -> bool:
    raw_addr = clean(row["住址"])
    normalized = norm_addr(raw_addr)
    if not geocodable(normalized):
        return False
    key = address_key(normalized)
    source_table = clean(row["source_table"]) or "housepro"
    source_label = f"HousePro土地/{source_table}"
    source_ref = clean(row["source_row_id"]) or clean(row["holding_id"])
    upsert_address(
        out,
        key=key,
        raw_addr=raw_addr,
        normalized=normalized,
        source_scope="housepro_land",
        first_source=source_label,
        now=now,
    )
    phone = display_phone_text(row["電話"])
    if not phone:
        contact_phones = active_contact_phones(active, row["統一編號"])
        if contact_phones:
            phone = contact_phones[0]
    area_ping = clean(row["官方土地面積坪"])
    category = clean(row["土地用途分類"]) or clean(row["分區"])
    out.execute(
        """
        INSERT OR REPLACE INTO mobile_visit_address_assets(
            address_key, source_label, source_ref, asset_type,
            city, district, section, sub_section, land_no,
            owner_name, owner_id, address, phone, area_ping, category,
            area_source, area_confidence
        ) VALUES (?, ?, ?, '土地', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            key,
            source_label,
            source_ref,
            clean(row["縣市"]),
            clean(row["地區"]),
            norm_section(row["地段"]),
            clean(row["小段"]),
            norm_land_no(row["地號"]),
            clean(row["所有權人"]),
            clean(row["統一編號"]),
            raw_addr,
            phone,
            area_ping,
            category,
            "HousePro官方補齊土地面積坪" if area_ping else "",
            "official_indexed" if area_ping else "",
        ),
    )
    out.execute(
        """
        INSERT OR REPLACE INTO mobile_housepro_land_address_imports(
            holding_id, city, district, section, land_no, area_ping, priority_bucket, imported_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(row["holding_id"]),
            clean(row["縣市"]),
            clean(row["地區"]),
            norm_section(row["地段"]),
            norm_land_no(row["地號"]),
            parse_float(area_ping),
            priority_bucket,
            now,
        ),
    )
    return True


def mark_housepro_land_checked(
    out: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    now: str,
    priority_bucket: str,
) -> None:
    out.execute(
        """
        INSERT OR REPLACE INTO mobile_housepro_land_address_imports(
            holding_id, city, district, section, land_no, area_ping, priority_bucket, imported_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(row["holding_id"]),
            clean(row["縣市"]),
            clean(row["地區"]),
            norm_section(row["地段"]),
            norm_land_no(row["地號"]),
            parse_float(row["官方土地面積坪"]),
            priority_bucket,
            now,
        ),
    )


def update_address_counts(con: sqlite3.Connection) -> None:
    con.execute(
        """
        UPDATE mobile_geocode_addresses
        SET source_count = (
            SELECT COUNT(*) FROM mobile_visit_address_assets a
            WHERE a.address_key = mobile_geocode_addresses.address_key
        ),
        owner_count = (
            SELECT COUNT(DISTINCT owner_name || '|' || owner_id)
            FROM mobile_visit_address_assets a
            WHERE a.address_key = mobile_geocode_addresses.address_key
        )
        WHERE source_scope IN ('master','housepro_land','mixed')
        """
    )


def build_housepro_land(limit: int = DAILY_LIMIT, min_area_first: float = 100.0) -> dict[str, Any]:
    stats: Counter[str] = Counter()
    imported_by_bucket: Counter[str] = Counter()
    imported_by_region: Counter[str] = Counter()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    active = connect(ACTIVE_V2_DB, readonly=True) if ACTIVE_V2_DB.exists() else None
    try:
        with connect(CACHE_DB) as out, connect(HOUSEPRO_DB, readonly=False) as hp:
            ensure_schema(out)
            hp.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_hp_official_indexed_land_area_daily_v2
                ON housepro_new_master27_official_indexed(資料類型, 官方土地面積坪 DESC, holding_id)
                """
            )
            hp.commit()
            imported_ids = {
                int(row[0])
                for row in out.execute("SELECT holding_id FROM mobile_housepro_land_address_imports").fetchall()
            }
            replayed_assets = 0
            imported_id_list = sorted(imported_ids)
            for start in range(0, len(imported_id_list), 900):
                chunk = imported_id_list[start : start + 900]
                if not chunk:
                    continue
                replay_rows = hp.execute(
                    f"""
                    SELECT
                        holding_id, 資料來源, source_table, source_row_id,
                        資料類型, 縣市, 地區, 地段, 小段, 地號,
                        所有權人, 統一編號, 住址, 電話,
                        官方土地面積坪, 土地用途分類, 分區
                    FROM housepro_new_master27_official_indexed
                    WHERE holding_id IN ({",".join("?" for _ in chunk)})
                    """,
                    chunk,
                ).fetchall()
                for row in replay_rows:
                    if insert_housepro_land_asset(out, active, row, now=now, priority_bucket=area_bucket(row["官方土地面積坪"])):
                        replayed_assets += 1
            selected: list[tuple[sqlite3.Row, str, str]] = []
            priority_regions = {(city, district) for city, district, _ in HOUSEPRO_PRIORITY_REGIONS}
            offset = 0
            chunk_size = max(limit * 2, 1000)
            while len(selected) < limit:
                rows = hp.execute(
                    """
                    SELECT
                        holding_id, 資料來源, source_table, source_row_id,
                        資料類型, 縣市, 地區, 地段, 小段, 地號,
                        所有權人, 統一編號, 住址, 電話,
                        官方土地面積坪, 土地用途分類, 分區
                    FROM housepro_new_master27_official_indexed
                    WHERE 資料類型='土地'
                      AND COALESCE(住址, '') <> ''
                    ORDER BY
                      官方土地面積坪 DESC,
                      holding_id
                    LIMIT ?
                    OFFSET ?
                    """,
                    (chunk_size, offset),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    if int(row["holding_id"]) in imported_ids:
                        continue
                    bucket = area_bucket(row["官方土地面積坪"])
                    region_label = clean(row["縣市"]) + clean(row["地區"])
                    if (clean(row["縣市"]), clean(row["地區"])) in priority_regions:
                        region_label += "/常用區"
                    selected.append((row, bucket, region_label))
                    imported_ids.add(int(row["holding_id"]))
                    if len(selected) >= limit:
                        break
                offset += chunk_size
            for row, bucket, region_label in selected:
                stats["selected"] += 1
                if insert_housepro_land_asset(out, active, row, now=now, priority_bucket=bucket):
                    stats["imported_assets"] += 1
                    imported_by_bucket[bucket] += 1
                    imported_by_region[region_label] += 1
                else:
                    stats["skipped_non_geocodable"] += 1
                    mark_housepro_land_checked(out, row, now=now, priority_bucket=f"{bucket}/地址不可定位")
            update_address_counts(out)
            stats["points_refreshed"] = refresh_visit_points(out)
            out.commit()
            pending = out.execute(
                "SELECT COUNT(*) FROM mobile_geocode_addresses WHERE source_scope IN ('housepro_land','mixed') AND status='pending'"
            ).fetchone()[0]
            total_assets = out.execute(
                "SELECT COUNT(*) FROM mobile_visit_address_assets WHERE source_label LIKE 'HousePro土地/%'"
            ).fetchone()[0]
            imported_total = out.execute("SELECT COUNT(*) FROM mobile_housepro_land_address_imports").fetchone()[0]
    finally:
        if active is not None:
            active.close()
    return {
        "stats": dict(stats),
        "replayed_existing_assets": replayed_assets,
        "imported_by_bucket": dict(imported_by_bucket),
        "imported_by_region": dict(imported_by_region),
        "housepro_land_assets_in_cache": total_assets,
        "housepro_imported_holding_rows_total": imported_total,
        "housepro_pending_addresses": pending,
        "limit": limit,
        "min_area_first": min_area_first,
    }


def ensure_schema(con: sqlite3.Connection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS mobile_geocode_addresses (
            address_key TEXT PRIMARY KEY,
            address_text TEXT NOT NULL,
            normalized_address TEXT NOT NULL,
            source_scope TEXT NOT NULL DEFAULT 'master',
            first_source TEXT,
            source_count INTEGER DEFAULT 0,
            owner_count INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            provider TEXT,
            lat REAL,
            lng REAL,
            confidence TEXT,
            provider_note TEXT,
            raw_result TEXT,
            exported_at TEXT,
            geocoded_at TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_geocode_status ON mobile_geocode_addresses(status)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_geocode_norm ON mobile_geocode_addresses(normalized_address)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS mobile_visit_address_assets (
            address_key TEXT NOT NULL,
            source_label TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            asset_type TEXT NOT NULL DEFAULT '土地',
            city TEXT,
            district TEXT,
            section TEXT,
            sub_section TEXT,
            land_no TEXT,
            owner_name TEXT,
            owner_id TEXT,
            address TEXT,
            phone TEXT,
            area_ping TEXT,
            category TEXT,
            area_source TEXT,
            area_confidence TEXT,
            share_numerator TEXT,
            share_denominator TEXT,
            share_ratio REAL,
            PRIMARY KEY(address_key, source_label, source_ref)
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_assets_owner ON mobile_visit_address_assets(owner_id, owner_name)")
    asset_cols = {row[1] for row in con.execute("PRAGMA table_info(mobile_visit_address_assets)").fetchall()}
    for col_name, col_type in (
        ("area_source", "TEXT"),
        ("area_confidence", "TEXT"),
        ("share_numerator", "TEXT"),
        ("share_denominator", "TEXT"),
        ("share_ratio", "REAL"),
    ):
        if col_name not in asset_cols:
            con.execute(f"ALTER TABLE mobile_visit_address_assets ADD COLUMN {col_name} {col_type}")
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
    ):
        if col_name not in existing_cols:
            con.execute(f"ALTER TABLE mobile_visit_points ADD COLUMN {col_name} {col_type}")
    con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_visit_points_lat_lng ON mobile_visit_points(lat, lng)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS mobile_housepro_land_address_imports (
            holding_id INTEGER PRIMARY KEY,
            city TEXT,
            district TEXT,
            section TEXT,
            land_no TEXT,
            area_ping REAL,
            priority_bucket TEXT,
            imported_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def build_queue() -> dict[str, Any]:
    CACHE_DB.parent.mkdir(parents=True, exist_ok=True)
    stats: Counter[str] = Counter()
    by_sheet: Counter[str] = Counter()
    unique_first: Counter[str] = Counter()
    seen_first: dict[str, str] = {}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    housepro = connect(HOUSEPRO_DB, readonly=True) if HOUSEPRO_DB.exists() else None
    active = connect(ACTIVE_V2_DB, readonly=True) if ACTIVE_V2_DB.exists() else None
    try:
        with connect(CACHE_DB) as out, connect(MASTER_DB, readonly=True) as master:
            ensure_schema(out)
            out.execute("DELETE FROM mobile_visit_address_assets")
            for row in master.execute(
                f"""
                SELECT sheet_name, row_number, row_json
                FROM all_rows
                WHERE sheet_name IN ({",".join("?" for _ in MASTER_SHEETS)})
                """,
                MASTER_SHEETS,
            ):
                stats["master_rows"] += 1
                data = json.loads(row["row_json"])
                raw_addr = clean(data.get("住址"))
                normalized = norm_addr(raw_addr)
                if not geocodable(normalized):
                    stats["skipped_non_geocodable"] += 1
                    continue
                key = address_key(normalized)
                source_label = f"主清冊/{row['sheet_name']}"
                source_ref = str(row["row_number"])
                by_sheet[row["sheet_name"]] += 1
                if key not in seen_first:
                    seen_first[key] = source_label
                    unique_first[row["sheet_name"]] += 1
                upsert_address(
                    out,
                    key=key,
                    raw_addr=raw_addr,
                    normalized=normalized,
                    source_scope="master",
                    first_source=seen_first[key],
                    now=now,
                )
                area_ping = clean(data.get("土地總坪數"))
                category = clean(data.get("分區"))
                phone = display_phone_text(data.get("電話"))
                if not phone:
                    contact_phones = active_contact_phones(active, data.get("統一編號"))
                    if contact_phones:
                        phone = contact_phones[0]
                        stats["phone_filled_from_active_v2"] += 1
                if not area_ping:
                    fallback_area, fallback_category = housepro_review_area(
                        housepro,
                        city=clean(data.get("縣市")),
                        district=clean(data.get("地區")),
                        section=clean(data.get("地段")),
                        sub_section=clean(data.get("小段")),
                        land_no=clean(data.get("地號")),
                    )
                    if fallback_area:
                        area_ping = fallback_area
                        if not category:
                            category = fallback_category
                        stats["area_filled_from_housepro_review"] += 1
                out.execute(
                    """
                    INSERT OR REPLACE INTO mobile_visit_address_assets(
                        address_key, source_label, source_ref, asset_type,
                        city, district, section, sub_section, land_no,
                    owner_name, owner_id, address, phone, area_ping, category,
                    area_source, area_confidence, share_numerator, share_denominator, share_ratio
                ) VALUES (?, ?, ?, '土地', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key,
                        source_label,
                        source_ref,
                        clean(data.get("縣市")),
                        clean(data.get("地區")),
                        clean(data.get("地段")),
                        clean(data.get("小段")),
                        clean(data.get("地號")),
                        clean(data.get("所有權人")),
                        clean(data.get("統一編號")),
                        raw_addr,
                    phone,
                    area_ping,
                    category,
                    "主清冊土地總坪數" if clean(data.get("土地總坪數")) else ("HousePro評述精準地籍" if area_ping else ""),
                    "",
                    clean(data.get("分子")),
                    clean(data.get("分母")),
                    (parse_float(data.get("分子")) / parse_float(data.get("分母"))) if parse_float(data.get("分母")) else 0,
                    ),
                )
            update_address_counts(out)
            stats["points_refreshed"] = refresh_visit_points(out)
            out.commit()
            stats["unique_addresses"] = out.execute("SELECT COUNT(*) FROM mobile_geocode_addresses WHERE source_scope IN ('master','housepro_land','mixed')").fetchone()[0]
            stats["pending_addresses"] = out.execute("SELECT COUNT(*) FROM mobile_geocode_addresses WHERE source_scope IN ('master','housepro_land','mixed') AND status='pending'").fetchone()[0]
    finally:
        if housepro is not None:
            housepro.close()
        if active is not None:
            active.close()
    return {
        "stats": dict(stats),
        "rows_by_sheet": dict(by_sheet),
        "unique_first_source_by_sheet": dict(unique_first),
    }


def export_batches(batch_size: int = 10000, limit: int = 0) -> list[Path]:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    paths: list[Path] = []
    with connect(CACHE_DB) as con:
        ensure_schema(con)
        rows = con.execute(
            """
            SELECT address_key, address_text, normalized_address, source_count, owner_count, first_source
            FROM mobile_geocode_addresses
            WHERE source_scope IN ('master','housepro_land','mixed') AND status IN ('pending','exported')
            ORDER BY owner_count DESC, source_count DESC, address_key
            LIMIT CASE WHEN ? > 0 THEN ? ELSE -1 END
            """,
            (limit, limit),
        ).fetchall()
        for idx in range(0, len(rows), batch_size):
            chunk = rows[idx : idx + batch_size]
            if not chunk:
                continue
            path = EXPORT_DIR / f"主清冊地址座標_TGOS批次_{stamp}_{idx//batch_size+1:03d}.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["address_key", "地址", "正規化地址", "來源筆數", "地主數", "第一來源"])
                for row in chunk:
                    writer.writerow([row["address_key"], row["address_text"], row["normalized_address"], row["source_count"], row["owner_count"], row["first_source"]])
            paths.append(path)
            con.executemany(
                "UPDATE mobile_geocode_addresses SET status='exported', exported_at=? WHERE address_key=?",
                [(stamp, row["address_key"]) for row in chunk],
            )
        con.commit()
    return paths


def reset_exported_to_pending() -> dict[str, int]:
    with connect(CACHE_DB) as con:
        ensure_schema(con)
        cur = con.execute(
            """
            UPDATE mobile_geocode_addresses
            SET status='pending', exported_at=NULL, updated_at=?
            WHERE source_scope IN ('master','housepro_land','mixed')
              AND status='exported'
              AND lat IS NULL
              AND lng IS NULL
            """,
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),),
        )
        con.commit()
        return {"reset": cur.rowcount}


def _priority_score(row: sqlite3.Row, keywords: list[str]) -> tuple[int, str]:
    haystack = "|".join(
        clean(row[name])
        for name in (
            "address_text",
            "normalized_address",
            "first_source",
            "cities",
            "districts",
            "sections",
            "sub_sections",
            "land_nos",
            "categories",
        )
    ).upper()
    matched: list[str] = []
    score = SOURCE_PRIORITY.get(clean(row["first_source"]), 0)
    city_text = clean(row["cities"] if "cities" in row.keys() else "")
    if "桃園" in city_text or "新北" in city_text:
        score += 750000
    candidate_score = parse_float(row["candidate_priority_score"] if "candidate_priority_score" in row.keys() else 0)
    candidate_grade = clean(row["candidate_priority_tier"] if "candidate_priority_tier" in row.keys() else "")
    if candidate_score:
        score += int(max(min(candidate_score, 200000), -200000))
    if "後段/疑似已蓋" in candidate_grade:
        score -= 250000
    elif "高優先" in candidate_grade:
        score += 120000
    elif "中高優先" in candidate_grade:
        score += 90000
    elif "中優先" in candidate_grade:
        score += 50000
    source_count = int(row["source_count"] or 0)
    owner_count = int(row["owner_count"] or 0)
    score += min(source_count, 50) * 2
    score += min(owner_count, 30) * 3
    max_area = parse_float(row["max_area_ping"] if "max_area_ping" in row.keys() else 0)
    if max_area >= 500:
        score += 100000
    elif max_area >= 300:
        score += 80000
    elif max_area >= 200:
        score += 60000
    elif max_area >= 100:
        score += 40000
    elif max_area > 0:
        score += 1000
    score += min(max_area, 1_000_000) * 100
    if "source_prefix" in row.keys() and clean(row["source_prefix"]) == "HousePro土地":
        score += 500
    for idx, keyword in enumerate(keywords):
        key = keyword.strip()
        if not key:
            continue
        if key.upper() in haystack:
            matched.append(key)
            score += 50 - min(idx, 40)
    return score, ",".join(matched)


def export_daily(limit: int = DAILY_LIMIT, keywords: list[str] | None = None, dry_run: bool = False) -> dict[str, Any]:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    keywords = keywords or DEFAULT_PRIORITY_KEYWORDS
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with connect(CACHE_DB) as con:
        ensure_schema(con)
        has_candidates = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='land_built_surface_sort_candidates'"
        ).fetchone()
        candidate_join = ""
        candidate_select = "0 AS candidate_priority_score, '' AS candidate_priority_tier"
        if has_candidates:
            candidate_join = """
            LEFT JOIN (
                SELECT address_key,
                       MAX(priority_score) AS candidate_priority_score,
                       GROUP_CONCAT(DISTINCT priority_tier) AS candidate_priority_tier
                FROM land_built_surface_sort_candidates
                WHERE run_id = (
                    SELECT MAX(run_id)
                    FROM land_built_surface_sort_candidates
                    WHERE source_scope='mobile_visit_address_assets/all'
                )
                GROUP BY address_key
            ) c ON c.address_key = g.address_key
            """
            candidate_select = "COALESCE(c.candidate_priority_score,0) AS candidate_priority_score, COALESCE(c.candidate_priority_tier,'') AS candidate_priority_tier"
        rows = con.execute(
            f"""
            SELECT
                g.address_key, g.address_text, g.normalized_address,
                g.source_count, g.owner_count, g.first_source,
                GROUP_CONCAT(DISTINCT a.city) AS cities,
                GROUP_CONCAT(DISTINCT a.district) AS districts,
                GROUP_CONCAT(DISTINCT a.section) AS sections,
                GROUP_CONCAT(DISTINCT a.sub_section) AS sub_sections,
                GROUP_CONCAT(DISTINCT a.land_no) AS land_nos,
                GROUP_CONCAT(DISTINCT a.category) AS categories,
                MAX(CAST(COALESCE(NULLIF(a.area_ping, ''), '0') AS REAL)) AS max_area_ping,
                {candidate_select},
                CASE
                    WHEN SUM(CASE WHEN a.source_label LIKE 'HousePro土地/%' THEN 1 ELSE 0 END) > 0 THEN 'HousePro土地'
                    ELSE '主清冊'
                END AS source_prefix
            FROM mobile_geocode_addresses g
            LEFT JOIN mobile_visit_address_assets a ON a.address_key = g.address_key
            {candidate_join}
            WHERE g.source_scope IN ('master','housepro_land','mixed') AND g.status='pending'
            GROUP BY g.address_key
            """
        ).fetchall()
        ranked: list[tuple[int, str, sqlite3.Row]] = []
        keyword_counts: Counter[str] = Counter()
        for row in rows:
            score, matched = _priority_score(row, keywords)
            if matched:
                for key in matched.split(","):
                    keyword_counts[key] += 1
            ranked.append((score, matched, row))
        ranked.sort(
            key=lambda item: (
                -item[0],
                -int(item[2]["owner_count"] or 0),
                -int(item[2]["source_count"] or 0),
                item[2]["address_key"],
            )
        )
        selected = ranked[: max(0, min(limit, DAILY_LIMIT))]
        path = EXPORT_DIR / f"每日熱區主清冊地址座標_TGOS_{stamp}.csv"
        if not dry_run:
            with path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["address_key", "地址", "正規化地址", "來源筆數", "地主數", "第一來源", "候選排序等級", "熱區命中", "排序分數"])
                for score, matched, row in selected:
                    writer.writerow([
                        row["address_key"],
                        row["address_text"],
                        row["normalized_address"],
                        row["source_count"],
                        row["owner_count"],
                        row["first_source"],
                        row["candidate_priority_tier"] if "candidate_priority_tier" in row.keys() else "",
                        matched,
                        score,
                    ])
            con.executemany(
                """
                UPDATE mobile_geocode_addresses
                SET status='exported', exported_at=?, updated_at=?
                WHERE address_key=?
                """,
                [(stamp, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), row["address_key"]) for _, _, row in selected],
            )
            con.commit()
        remaining = con.execute(
            "SELECT COUNT(*) FROM mobile_geocode_addresses WHERE source_scope IN ('master','housepro_land','mixed') AND status='pending'"
        ).fetchone()[0]
    return {
        "file": str(path) if not dry_run else None,
        "selected": len(selected),
        "dry_run": dry_run,
        "limit": max(0, min(limit, DAILY_LIMIT)),
        "priority_keywords": keywords,
        "keyword_hit_addresses": dict(keyword_counts.most_common()),
        "remaining_pending_after_export": remaining,
                "top_preview": [
            {
                "address": row["address_text"],
                "first_source": row["first_source"],
                "source_count": row["source_count"],
                "owner_count": row["owner_count"],
                "max_area_ping": row["max_area_ping"],
                "hit": matched,
                "score": score,
                "candidate_priority_tier": row["candidate_priority_tier"] if "candidate_priority_tier" in row.keys() else "",
            }
            for score, matched, row in selected[:10]
        ],
    }


def import_result(path: Path, address_col: str, lat_col: str, lng_col: str, provider: str) -> dict[str, int]:
    stats: Counter[str] = Counter()
    with path.open("r", encoding="utf-8-sig", newline="") as fh, connect(CACHE_DB) as con:
        ensure_schema(con)
        reader = csv.DictReader(fh)
        for row in reader:
            address = norm_addr(row.get(address_col) or row.get("地址") or "")
            key = clean(row.get("address_key")) or address_key(address)
            try:
                lat = float(clean(row.get(lat_col)))
                lng = float(clean(row.get(lng_col)))
            except ValueError:
                stats["skipped_no_latlng"] += 1
                continue
            con.execute(
                """
                UPDATE mobile_geocode_addresses
                SET status='geocoded', lat=?, lng=?, provider=?, geocoded_at=?,
                    raw_result=?, updated_at=?
                WHERE address_key=?
                """,
                (lat, lng, provider, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), json.dumps(row, ensure_ascii=False), datetime.now().strftime("%Y-%m-%d %H:%M:%S"), key),
            )
            stats["geocoded"] += 1
        refresh_visit_points(con)
        con.commit()
    return dict(stats)


def refresh_visit_points(con: sqlite3.Connection) -> int:
    con.execute("DELETE FROM mobile_visit_points WHERE point_type='landlord'")
    geocoded_rows = con.execute(
        """
        SELECT g.address_key, g.lat, g.lng, g.address_text, g.source_count, g.owner_count,
               g.provider, g.confidence, g.provider_note,
               a.city, a.district, a.section, a.sub_section, a.land_no,
                a.owner_name, a.owner_id, a.phone, a.source_label, a.source_ref,
               COALESCE(agg.max_area_ping, 0) AS max_area_ping,
               COALESCE(agg.large_asset_count_50, 0) AS large_asset_count_50,
               COALESCE(agg.large_asset_count_100, 0) AS large_asset_count_100,
               COALESCE(agg.large_asset_count_200, 0) AS large_asset_count_200,
               COALESCE(agg.large_asset_count_300, 0) AS large_asset_count_300,
               COALESCE(agg.large_asset_count_500, 0) AS large_asset_count_500,
               COALESCE(agg.area_source, '') AS area_source,
               COALESCE(agg.area_confidence, '') AS area_confidence,
               COALESCE(agg.owner_identity_source, '') AS owner_identity_source
        FROM mobile_geocode_addresses g
        JOIN mobile_visit_address_assets a ON a.address_key = g.address_key
        LEFT JOIN (
            SELECT
              address_key,
              MAX(CASE WHEN COALESCE(area_ping,'')<>'' THEN CAST(REPLACE(area_ping, ',', '') AS REAL) ELSE 0 END) AS max_area_ping,
              SUM(CASE WHEN COALESCE(area_ping,'')<>'' AND CAST(REPLACE(area_ping, ',', '') AS REAL) >= 50 THEN 1 ELSE 0 END) AS large_asset_count_50,
              SUM(CASE WHEN COALESCE(area_ping,'')<>'' AND CAST(REPLACE(area_ping, ',', '') AS REAL) >= 100 THEN 1 ELSE 0 END) AS large_asset_count_100,
              SUM(CASE WHEN COALESCE(area_ping,'')<>'' AND CAST(REPLACE(area_ping, ',', '') AS REAL) >= 200 THEN 1 ELSE 0 END) AS large_asset_count_200,
              SUM(CASE WHEN COALESCE(area_ping,'')<>'' AND CAST(REPLACE(area_ping, ',', '') AS REAL) >= 300 THEN 1 ELSE 0 END) AS large_asset_count_300,
              SUM(CASE WHEN COALESCE(area_ping,'')<>'' AND CAST(REPLACE(area_ping, ',', '') AS REAL) >= 500 THEN 1 ELSE 0 END) AS large_asset_count_500,
              GROUP_CONCAT(DISTINCT NULLIF(area_source, '')) AS area_source,
              GROUP_CONCAT(DISTINCT NULLIF(area_confidence, '')) AS area_confidence,
              GROUP_CONCAT(DISTINCT NULLIF(owner_identity_source, '')) AS owner_identity_source
            FROM mobile_visit_address_assets
            GROUP BY address_key
        ) agg ON agg.address_key = g.address_key
        WHERE g.source_scope IN ('master','housepro_land','mixed') AND g.status='geocoded'
        GROUP BY g.address_key
        """
    ).fetchall()
    for row in geocoded_rows:
        asset_rows = con.execute(
            """
            SELECT owner_name, owner_id
            FROM mobile_visit_address_assets
            WHERE address_key=?
            ORDER BY
              CASE WHEN COALESCE(area_ping,'')<>'' THEN CAST(REPLACE(area_ping, ',', '') AS REAL) ELSE 0 END DESC,
              source_label, source_ref
            LIMIT 80
            """,
            (row["address_key"],),
        ).fetchall()
        label_name, label_owner_id = owner_display_label(asset_rows)
        if not label_name:
            label_name = row["owner_name"] if int(row["owner_count"] or 0) <= 1 else f"{row['owner_count']}位地主"
            label_owner_id = row["owner_id"] if int(row["owner_count"] or 0) <= 1 else ""
        con.execute(
            """
            INSERT OR REPLACE INTO mobile_visit_points(
                point_id, point_type, lat, lng, city, district, section, sub_section, land_no,
                owner_name, owner_id, address, phone, source_label, source_ref, asset_count, has_building,
                geocode_provider, geocode_confidence, geocode_note,
                max_area_ping, large_asset_count_50, large_asset_count_100, large_asset_count_200,
                large_asset_count_300, large_asset_count_500, area_source, area_confidence, owner_identity_source
            ) VALUES (?, 'landlord', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"master_addr_{row['address_key']}",
                row["lat"],
                row["lng"],
                row["city"],
                row["district"],
                row["section"],
                row["sub_section"],
                row["land_no"],
                label_name,
                label_owner_id,
                row["address_text"],
                display_phone_text(row["phone"]),
                row["source_label"],
                row["source_ref"],
                row["source_count"],
                row["provider"],
                row["confidence"],
                row["provider_note"],
                row["max_area_ping"],
                row["large_asset_count_50"],
                row["large_asset_count_100"],
                row["large_asset_count_200"],
                row["large_asset_count_300"],
                row["large_asset_count_500"],
                row["area_source"],
                row["area_confidence"],
                row["owner_identity_source"],
            ),
        )
    return len(geocoded_rows)


def summary() -> dict[str, Any]:
    with connect(CACHE_DB) as con:
        ensure_schema(con)
        return {
            "addresses": dict(con.execute("SELECT status, COUNT(*) FROM mobile_geocode_addresses GROUP BY status").fetchall()),
            "assets": con.execute("SELECT COUNT(*) FROM mobile_visit_address_assets").fetchone()[0],
            "points": con.execute("SELECT COUNT(*) FROM mobile_visit_points WHERE point_type='landlord'").fetchone()[0],
            "assets_by_source_prefix": dict(con.execute(
                """
                SELECT CASE WHEN source_label LIKE 'HousePro土地/%' THEN 'HousePro土地' ELSE '主清冊' END AS src,
                       COUNT(*)
                FROM mobile_visit_address_assets
                GROUP BY src
                """
            ).fetchall()),
            "top_pending_sources": dict(con.execute(
                """
                SELECT first_source, COUNT(*)
                FROM mobile_geocode_addresses
                WHERE source_scope IN ('master','housepro_land','mixed') AND status='pending'
                GROUP BY first_source
                ORDER BY COUNT(*) DESC
                LIMIT 12
                """
            ).fetchall()),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="主清冊地址座標佇列")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build-queue")
    hp_p = sub.add_parser("build-housepro-land")
    hp_p.add_argument("--limit", type=int, default=DAILY_LIMIT)
    hp_p.add_argument("--min-area-first", type=float, default=100.0)
    export_p = sub.add_parser("export-tgos")
    export_p.add_argument("--batch-size", type=int, default=10000)
    export_p.add_argument("--limit", type=int, default=0)
    daily_p = sub.add_parser("export-daily")
    daily_p.add_argument("--limit", type=int, default=DAILY_LIMIT)
    daily_p.add_argument("--keyword", action="append", default=[])
    daily_p.add_argument("--dry-run", action="store_true")
    sub.add_parser("reset-exported")
    import_p = sub.add_parser("import-csv")
    import_p.add_argument("csv_path", type=Path)
    import_p.add_argument("--address-col", default="地址")
    import_p.add_argument("--lat-col", default="lat")
    import_p.add_argument("--lng-col", default="lng")
    import_p.add_argument("--provider", default="TGOS")
    sub.add_parser("summary")
    args = parser.parse_args()
    if args.cmd == "build-queue":
        print(json.dumps(build_queue(), ensure_ascii=False, indent=2))
    elif args.cmd == "build-housepro-land":
        print(json.dumps(build_housepro_land(args.limit, args.min_area_first), ensure_ascii=False, indent=2))
    elif args.cmd == "export-tgos":
        paths = export_batches(args.batch_size, args.limit)
        print(json.dumps({"exported_files": [str(p) for p in paths], "count": len(paths)}, ensure_ascii=False, indent=2))
    elif args.cmd == "export-daily":
        keywords = args.keyword or DEFAULT_PRIORITY_KEYWORDS
        print(json.dumps(export_daily(args.limit, keywords, args.dry_run), ensure_ascii=False, indent=2))
    elif args.cmd == "reset-exported":
        print(json.dumps(reset_exported_to_pending(), ensure_ascii=False, indent=2))
    elif args.cmd == "import-csv":
        print(json.dumps(import_result(args.csv_path, args.address_col, args.lat_col, args.lng_col, args.provider), ensure_ascii=False, indent=2))
    elif args.cmd == "summary":
        print(json.dumps(summary(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
