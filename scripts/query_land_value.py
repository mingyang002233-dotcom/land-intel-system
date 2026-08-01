#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Query MOI announced land value / announced land price by cadastral fields.

Default mode is read-only: resolve the official section code, call MOI
LandPrice/Lastest, and print the requested land number. Use --save-cache to
store the fetched section data in land_intel.db as Layer 3 market/reference
data. land_master.db is updated only with --apply-master-update after a backup
and change log are created.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import ssl
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parents[1]
SECTION_CODES_CSV = BASE_DIR / "data/reference/land_section_codes.csv"
LAND_INTEL_DB = BASE_DIR / "db/land_intel.db"
LAND_MASTER_DB = BASE_DIR / "data/database/land_master.db"
DEFAULT_OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
MOI_LANDPRICE_URL = "https://openapi.land.moi.gov.tw/WEBAPI/LandPrice/Lastest"

CITY_CODES = {
    "臺北市": "A",
    "臺中市": "B",
    "基隆市": "C",
    "臺南市": "D",
    "高雄市": "E",
    "新北市": "F",
    "宜蘭縣": "G",
    "桃園市": "H",
    "嘉義市": "I",
    "新竹縣": "J",
    "苗栗縣": "K",
    "南投縣": "M",
    "彰化縣": "N",
    "新竹市": "O",
    "雲林縣": "P",
    "嘉義縣": "Q",
    "屏東縣": "T",
    "花蓮縣": "U",
    "臺東縣": "V",
    "金門縣": "W",
    "澎湖縣": "X",
    "連江縣": "Z",
}


@dataclass(frozen=True)
class SectionCode:
    city: str
    district: str
    section: str
    sub_section: str
    section_code: str
    office: str


@dataclass(frozen=True)
class LandValueResult:
    land_no: str
    announced_land_price: int | None
    announced_value: int | None
    provider: str
    owner: str
    owner_section: str
    contact: str
    tel: str
    raw: dict[str, Any]


def normalize_city_for_compare(value: str) -> str:
    return value.strip().replace("台", "臺")


def normalize_section_name(value: str) -> str:
    value = (value or "").strip()
    if "(" in value:
        value = value.split("(", 1)[0].strip()
    if value.endswith("段"):
        value = value[:-1]
    return value


def normalize_sub_section_name(value: str, section: str = "") -> str:
    value = (value or "").strip()
    if "(" in value:
        value = value.split("(", 1)[0].strip()
    section_with_suffix = normalize_section_name(section) + "段"
    if section_with_suffix and value.startswith(section_with_suffix):
        value = value[len(section_with_suffix):]
    if value.endswith("小段"):
        value = value[:-2]
    return value


def normalize_land_no(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("地號不可空白")
    value = value.replace("－", "-").replace(" ", "")
    if "-" in value:
        main, sub = value.split("-", 1)
    elif len(value) == 8 and value.isdigit():
        main, sub = value[:4], value[4:]
    else:
        main, sub = value, "0"
    if not main.isdigit() or not sub.isdigit():
        raise ValueError(f"地號格式無法解析：{value}")
    main_num = int(main)
    sub_num = int(sub)
    if main_num > 9999 or sub_num > 9999:
        raise ValueError(f"地號超出 ####-#### 格式範圍：{value}")
    return f"{main_num:04d}{sub_num:04d}"


def display_land_no(value: str) -> str:
    land_no = normalize_land_no(value)
    return f"{land_no[:4]}-{land_no[4:]}"


def to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(str(value).replace(",", "")))
    except ValueError:
        return None


def load_section_codes(path: Path = SECTION_CODES_CSV) -> list[SectionCode]:
    rows: list[SectionCode] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(
                SectionCode(
                    city=row["縣市名稱"].strip(),
                    district=row["鄉鎮市區名稱"].strip(),
                    section=row["段名"].strip(),
                    sub_section=row["小段名"].strip(),
                    section_code=row["段代碼"].strip(),
                    office=row["地政事務所"].strip(),
                )
            )
    return rows


def resolve_section_code(
    city: str,
    district: str,
    section: str,
    sub_section: str = "",
    section_codes: list[SectionCode] | None = None,
) -> SectionCode:
    section_codes = section_codes or load_section_codes()
    want_city = normalize_city_for_compare(city)
    want_district = district.strip()
    want_section = normalize_section_name(section)
    want_sub = normalize_sub_section_name(sub_section, section)

    candidates = [
        row
        for row in section_codes
        if normalize_city_for_compare(row.city) == want_city
        and row.district == want_district
        and row.section == want_section
    ]
    if not candidates:
        raise LookupError(f"查無段代碼：{city} {district} {section}")

    if want_sub:
        sub_matches = [
            row for row in candidates
            if normalize_sub_section_name(row.sub_section) == want_sub
        ]
        if not sub_matches:
            valid = "、".join(row.sub_section or "(無小段)" for row in candidates[:12])
            raise LookupError(f"小段未命中：{sub_section}；可用小段：{valid}")
        if len(sub_matches) == 1:
            return sub_matches[0]
        raise LookupError(f"小段對應多筆，請人工確認：{city} {district} {section} {sub_section}")

    no_sub = [row for row in candidates if not row.sub_section]
    if len(no_sub) == 1:
        return no_sub[0]
    if len(candidates) == 1:
        return candidates[0]

    valid = "、".join(row.sub_section or "(無小段)" for row in candidates[:12])
    raise LookupError(f"此地段有多個小段，請加 --sub-section。可用小段：{valid}")


def fetch_section_land_values(city_code: str, section_code: str, timeout: int = 30) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"city": city_code, "sec": section_code})
    url = f"{MOI_LANDPRICE_URL}?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "land-intel-system/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ssl.SSLCertVerificationError):
            context = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
                body = resp.read().decode("utf-8")
        else:
            raise RuntimeError(f"內政部 OpenAPI 查詢失敗：{exc}") from exc

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"內政部 OpenAPI 回傳不是 JSON：{body[:200]}") from exc
    if not isinstance(data, list):
        raise RuntimeError(f"內政部 OpenAPI 回傳格式不符：{data}")
    return data


def pick_land_value(rows: list[dict[str, Any]], land_no: str) -> LandValueResult | None:
    normalized = normalize_land_no(land_no)
    for row in rows:
        if normalize_land_no(str(row.get("LANDNO", ""))) == normalized:
            return LandValueResult(
                land_no=normalized,
                announced_land_price=to_int(row.get("LANDPRICE")),
                announced_value=to_int(row.get("CURRENTVALUE")),
                provider=str(row.get("PROVIDER") or ""),
                owner=str(row.get("OWNER") or ""),
                owner_section=str(row.get("OWNERSECTION") or ""),
                contact=str(row.get("CONTACT") or ""),
                tel=str(row.get("TEL") or ""),
                raw=row,
            )
    return None


def ensure_cache_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS land_value_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT NOT NULL,
            city_code TEXT NOT NULL,
            district TEXT NOT NULL,
            section TEXT NOT NULL,
            sub_section TEXT,
            section_code TEXT NOT NULL,
            land_no TEXT NOT NULL,
            announced_land_price INTEGER,
            announced_value INTEGER,
            provider TEXT,
            owner TEXT,
            owner_section TEXT,
            contact TEXT,
            tel TEXT,
            source_url TEXT,
            raw_json TEXT,
            fetched_at TEXT NOT NULL,
            UNIQUE(city_code, section_code, land_no)
        );
        CREATE INDEX IF NOT EXISTS idx_lvp_location
            ON land_value_prices(city, district, section, sub_section, land_no);
        """
    )


def save_cache(conn: sqlite3.Connection, section: SectionCode, rows: list[dict[str, Any]]) -> int:
    ensure_cache_schema(conn)
    city_code = CITY_CODES[normalize_city_for_compare(section.city)]
    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    source_url = f"{MOI_LANDPRICE_URL}?{urllib.parse.urlencode({'city': city_code, 'sec': section.section_code})}"
    count = 0
    for row in rows:
        land_no = normalize_land_no(str(row.get("LANDNO", "")))
        conn.execute(
            """
            INSERT INTO land_value_prices (
                city, city_code, district, section, sub_section, section_code,
                land_no, announced_land_price, announced_value, provider,
                owner, owner_section, contact, tel, source_url, raw_json, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(city_code, section_code, land_no) DO UPDATE SET
                city=excluded.city,
                district=excluded.district,
                section=excluded.section,
                sub_section=excluded.sub_section,
                announced_land_price=excluded.announced_land_price,
                announced_value=excluded.announced_value,
                provider=excluded.provider,
                owner=excluded.owner,
                owner_section=excluded.owner_section,
                contact=excluded.contact,
                tel=excluded.tel,
                source_url=excluded.source_url,
                raw_json=excluded.raw_json,
                fetched_at=excluded.fetched_at
            """,
            (
                section.city,
                city_code,
                section.district,
                section.section,
                section.sub_section,
                section.section_code,
                land_no,
                to_int(row.get("LANDPRICE")),
                to_int(row.get("CURRENTVALUE")),
                str(row.get("PROVIDER") or ""),
                str(row.get("OWNER") or ""),
                str(row.get("OWNERSECTION") or ""),
                str(row.get("CONTACT") or ""),
                str(row.get("TEL") or ""),
                source_url,
                json.dumps(row, ensure_ascii=False),
                fetched_at,
            ),
        )
        count += 1
    conn.execute(
        """
        INSERT INTO import_logs (
            source_file, records_added, records_skipped, status, message, source_kind, rows_total
        ) VALUES (?, ?, 0, 'success', ?, 'land_value_price', ?)
        """,
        (source_url, count, f"cached MOI LandPrice section {city_code}-{section.section_code}", count),
    )
    conn.commit()
    return count


def load_master_row(master_id: int) -> dict[str, Any]:
    uri = f"file:{LAND_MASTER_DB}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """
            SELECT id, city, district, section_raw, sub_section,
                   COALESCE(normalized_land_no, land_no_raw) AS land_no
            FROM land_master
            WHERE id = ?
            """,
            (master_id,),
        ).fetchone()
    if row is None:
        raise LookupError(f"land_master id 查無資料：{master_id}")
    return dict(row)


def load_master_batch_rows(
    limit: int,
    overwrite_existing: bool = False,
    min_id: int | None = None,
    max_id: int | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    uri = f"file:{LAND_MASTER_DB}?mode=ro"
    source_table = "land_master" if include_archived else "land_master_active"
    value_filter = "" if overwrite_existing else """
          AND (
              announced_value IS NULL OR announced_value = 0
              OR announced_land_price IS NULL OR announced_land_price = 0
          )
    """
    id_filters = []
    params: list[Any] = []
    if min_id is not None:
        id_filters.append("AND id >= ?")
        params.append(min_id)
    if max_id is not None:
        id_filters.append("AND id <= ?")
        params.append(max_id)
    sql = """
        SELECT id, city, district, section_raw, sub_section,
               COALESCE(normalized_land_no, land_no_raw) AS land_no,
               announced_value, announced_land_price
        FROM {source_table}
        WHERE city IS NOT NULL AND city != ''
          AND district IS NOT NULL AND district != ''
          AND section_raw IS NOT NULL AND section_raw != ''
          AND COALESCE(normalized_land_no, land_no_raw) IS NOT NULL
          AND COALESCE(normalized_land_no, land_no_raw) != ''
          {value_filter}
          {id_filter}
        ORDER BY id
        LIMIT ?
    """.format(
        source_table=source_table,
        value_filter=value_filter,
        id_filter=" ".join(id_filters),
    )
    params.append(limit)
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params)]


def write_batch_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "land_master_id",
        "縣市",
        "地區",
        "地段",
        "小段",
        "地號",
        "段代碼",
        "原公告現值",
        "原公告地價",
        "公告現值",
        "公告地價",
        "狀態",
        "訊息",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def run_batch_master_missing(args: argparse.Namespace) -> int:
    if args.limit <= 0:
        print("[錯誤] --limit 必須大於 0", file=sys.stderr)
        return 2
    if args.apply_master_update and args.dry_run_master_update:
        print("[錯誤] --dry-run-master-update 與 --apply-master-update 不可同時使用", file=sys.stderr)
        return 2
    if args.overwrite_existing and not (args.dry_run_master_update or args.apply_master_update):
        print("[錯誤] --overwrite-existing 必須搭配主清冊 dry-run/apply 更新使用", file=sys.stderr)
        return 2

    master_rows = load_master_batch_rows(
        args.limit,
        overwrite_existing=args.overwrite_existing,
        min_id=args.min_id,
        max_id=args.max_id,
        include_archived=args.include_archived,
    )
    section_codes = load_section_codes()
    fetched_sections: dict[tuple[str, str], list[dict[str, Any]]] = {}
    resolved_sections: dict[tuple[str, str, str, str], SectionCode] = {}
    output_rows: list[dict[str, Any]] = []
    sections_to_cache: dict[tuple[str, str], tuple[SectionCode, list[dict[str, Any]]]] = {}

    for row in master_rows:
        city = str(row.get("city") or "")
        district = str(row.get("district") or "")
        section_name = str(row.get("section_raw") or "")
        sub_section = str(row.get("sub_section") or "")
        land_no = str(row.get("land_no") or "")
        out = {
            "land_master_id": row.get("id"),
            "縣市": city,
            "地區": district,
            "地段": section_name,
            "小段": sub_section,
            "地號": land_no,
            "段代碼": "",
            "原公告現值": row.get("announced_value") or "",
            "原公告地價": row.get("announced_land_price") or "",
            "公告現值": "",
            "公告地價": "",
            "狀態": "",
            "訊息": "",
        }
        try:
            section_key = (
                normalize_city_for_compare(city),
                district,
                normalize_section_name(section_name),
                normalize_sub_section_name(sub_section, section_name),
            )
            if section_key not in resolved_sections:
                resolved_sections[section_key] = resolve_section_code(
                    city, district, section_name, sub_section, section_codes
                )
            section = resolved_sections[section_key]
            city_code = CITY_CODES[normalize_city_for_compare(section.city)]
            fetch_key = (city_code, section.section_code)
            if fetch_key not in fetched_sections:
                fetched_sections[fetch_key] = fetch_section_land_values(
                    city_code, section.section_code, timeout=args.timeout
                )
                sections_to_cache[fetch_key] = (section, fetched_sections[fetch_key])
            result = pick_land_value(fetched_sections[fetch_key], land_no)
            out["段代碼"] = f"{city_code}-{section.section_code}"
            if result is None:
                out["狀態"] = "not_found"
                out["訊息"] = "OpenAPI 此地段回傳資料內查無地號"
            else:
                out["公告現值"] = result.announced_value or ""
                out["公告地價"] = result.announced_land_price or ""
                old_value = to_int(row.get("announced_value"))
                old_price = to_int(row.get("announced_land_price"))
                value_changed = result.announced_value is not None and result.announced_value != old_value
                price_changed = result.announced_land_price is not None and result.announced_land_price != old_price
                if args.overwrite_existing:
                    should_update = value_changed or price_changed
                else:
                    should_update = (
                        old_value in (None, 0)
                        and result.announced_value is not None
                    ) or (
                        old_price in (None, 0)
                        and result.announced_land_price is not None
                    )
                out["狀態"] = "update_ready" if should_update else "no_change"
                out["訊息"] = "可更新主清冊" if should_update else "主清冊值已存在或無差異"
        except (LookupError, ValueError, RuntimeError, KeyError) as exc:
            out["狀態"] = "error"
            out["訊息"] = str(exc)
        output_rows.append(out)

    if args.output:
        out_path = args.output
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = DEFAULT_OUTPUT_DIR / f"公告現值查詢結果_{ts}.csv"
    write_batch_csv(out_path, output_rows)

    cached = 0
    if args.save_cache and sections_to_cache:
        with sqlite3.connect(LAND_INTEL_DB) as conn:
            for section, rows in sections_to_cache.values():
                cached += save_cache(conn, section, rows)

    found = sum(1 for row in output_rows if row["狀態"] == "found")
    update_ready = [row for row in output_rows if row["狀態"] == "update_ready"]
    backup_path = ""
    change_log_path = ""
    if args.dry_run_master_update or args.apply_master_update:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        change_log_path = DEFAULT_OUTPUT_DIR / f"公告現值主清冊更新change_log_{ts}.csv"
        write_master_change_log(change_log_path, update_ready, dry_run=args.dry_run_master_update)

    if args.apply_master_update:
        if not update_ready:
            print("批次公告現值查詢完成")
            print(f"  主清冊讀取：{len(master_rows):,} 筆")
            print("  可更新：0 筆")
            print(f"  輸出：{out_path}")
            print("  land_master.db：未寫入（沒有可更新資料）")
            return 0
        backup_path = backup_land_master()
        apply_count = apply_master_land_value_updates(update_ready)
        verify_count = count_master_batch_id(update_ready[0]["batch_id"])
    else:
        apply_count = 0
        verify_count = 0

    found = sum(1 for row in output_rows if row["狀態"] in ("update_ready", "no_change"))
    print("批次公告現值查詢完成")
    print(f"  主清冊讀取：{len(master_rows):,} 筆")
    print(f"  命中：{found:,} 筆")
    print(f"  可更新：{len(update_ready):,} 筆")
    print(f"  輸出：{out_path}")
    if args.dry_run_master_update:
        print(f"  dry-run change log：{change_log_path}")
    if args.apply_master_update:
        print(f"  備份：{backup_path}")
        print(f"  change log：{change_log_path}")
        print(f"  實際更新：{apply_count:,} 筆")
        print(f"  驗證 batch 筆數：{verify_count:,} 筆")
    if args.save_cache:
        print(f"  Layer 3 快取：{cached:,} 筆寫入 {LAND_INTEL_DB}")
    else:
        print("  Layer 3 快取：未寫入")
    print("  land_master.db：未寫入" if not args.apply_master_update else "  land_master.db：已寫入公告現值 / 公告地價欄位")
    return 0


def write_master_change_log(path: Path, rows: list[dict[str, Any]], dry_run: bool) -> None:
    batch_id = datetime.now().strftime("moi_landvalue_%Y%m%d_%H%M%S")
    for row in rows:
        row["batch_id"] = batch_id
        row["dry_run"] = "yes" if dry_run else "no"
        row["action"] = "update_announced_land_values"
    headers = [
        "batch_id",
        "dry_run",
        "action",
        "land_master_id",
        "縣市",
        "地區",
        "地段",
        "小段",
        "地號",
        "段代碼",
        "原公告現值",
        "公告現值",
        "原公告地價",
        "公告地價",
        "狀態",
        "訊息",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def backup_land_master() -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = LAND_MASTER_DB.with_name(f"land_master_backup_{ts}.db")
    shutil.copy2(LAND_MASTER_DB, backup_path)
    return backup_path


def apply_master_land_value_updates(rows: list[dict[str, Any]]) -> int:
    batch_id = rows[0]["batch_id"]
    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(LAND_MASTER_DB) as conn:
        count = 0
        for row in rows:
            cur = conn.execute(
                """
                UPDATE land_master
                SET announced_value = CASE
                        WHEN ? IS NOT NULL THEN ?
                        ELSE announced_value
                    END,
                    announced_land_price = CASE
                        WHEN ? IS NOT NULL THEN ?
                        ELSE announced_land_price
                    END,
                    sys_source = CASE
                        WHEN sys_source IS NULL OR sys_source = '' THEN 'moi_landprice_openapi'
                        ELSE sys_source
                    END,
                    sys_updated_at = ?,
                    sys_batch_id = ?
                WHERE id = ?
                """,
                (
                    to_int(row.get("公告現值")),
                    to_int(row.get("公告現值")),
                    to_int(row.get("公告地價")),
                    to_int(row.get("公告地價")),
                    updated_at,
                    batch_id,
                    row["land_master_id"],
                ),
            )
            count += cur.rowcount
        conn.commit()
    return count


def count_master_batch_id(batch_id: str) -> int:
    uri = f"file:{LAND_MASTER_DB}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM land_master WHERE sys_batch_id = ?",
                (batch_id,),
            ).fetchone()[0]
        )


def print_result(section: SectionCode, land_no: str, result: LandValueResult | None, rows_count: int) -> None:
    city_code = CITY_CODES[normalize_city_for_compare(section.city)]
    print("公告土地現值 / 公告地價查詢")
    print(f"  位置：{section.city} {section.district} {section.section}段", end="")
    if section.sub_section:
        print(f"{section.sub_section}小段", end="")
    print(f" {display_land_no(land_no)}")
    print(f"  段代碼：{city_code}-{section.section_code}（{section.office}）")
    print(f"  本次 OpenAPI 回傳地號數：{rows_count:,}")
    if result is None:
        print("  結果：查無此地號")
        return
    print(f"  公告現值：{result.announced_value:,} 元/平方公尺" if result.announced_value is not None else "  公告現值：")
    print(f"  公告地價：{result.announced_land_price:,} 元/平方公尺" if result.announced_land_price is not None else "  公告地價：")
    print(f"  來源：{result.provider} / {result.owner} / {result.owner_section}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="查詢內政部公告土地現值及公告地價")
    parser.add_argument("--city", help="縣市，例如：臺中市")
    parser.add_argument("--district", help="鄉鎮市區，例如：南屯區")
    parser.add_argument("--section", help="地段，例如：山子腳段")
    parser.add_argument("--sub-section", default="", help="小段，例如：一小段；無小段可省略")
    parser.add_argument("--land-no", help="地號，例如：0266-0001")
    parser.add_argument("--master-id", type=int, help="從 land_master.db 指定 id 讀取地籍欄位")
    parser.add_argument("--batch-master", action="store_true", help="批次查詢主清冊公告現值 / 公告地價並輸出 CSV")
    parser.add_argument("--batch-master-missing", action="store_true", help="舊參數：同 --batch-master，預設只補空白")
    parser.add_argument("--limit", type=int, default=100, help="批次查詢筆數上限，預設 100")
    parser.add_argument("--min-id", type=int, help="批次只處理 land_master.id >= 此值")
    parser.add_argument("--max-id", type=int, help="批次只處理 land_master.id <= 此值")
    parser.add_argument("--include-archived", action="store_true", help="批次包含封存資料；預設只讀 land_master_active")
    parser.add_argument("--output", type=Path, help="批次結果 CSV 輸出路徑")
    parser.add_argument("--dry-run-master-update", action="store_true", help="輸出主清冊更新 change log，但不寫入 land_master.db")
    parser.add_argument("--apply-master-update", action="store_true", help="備份後正式更新 land_master.db 公告現值 / 公告地價欄位")
    parser.add_argument("--overwrite-existing", action="store_true", help="允許用最新官方資料覆蓋既有公告現值 / 公告地價")
    parser.add_argument("--save-cache", action="store_true", help="將整個地段回傳資料快取到 db/land_intel.db")
    parser.add_argument("--json", action="store_true", help="輸出 JSON")
    parser.add_argument("--timeout", type=int, default=30)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.batch_master or args.batch_master_missing:
        return run_batch_master_missing(args)

    values: dict[str, Any] = {}
    if args.master_id:
        try:
            values.update(load_master_row(args.master_id))
        except LookupError as exc:
            print(f"[錯誤] {exc}", file=sys.stderr)
            return 1

    city = args.city or values.get("city")
    district = args.district or values.get("district")
    section_name = args.section or values.get("section_raw")
    sub_section = args.sub_section or values.get("sub_section") or ""
    land_no = args.land_no or values.get("land_no")

    missing = [
        name
        for name, value in {
            "--city": city,
            "--district": district,
            "--section": section_name,
            "--land-no": land_no,
        }.items()
        if not value
    ]
    if missing:
        print(f"[錯誤] 缺少必要參數：{', '.join(missing)}", file=sys.stderr)
        return 2

    try:
        section = resolve_section_code(str(city), str(district), str(section_name), str(sub_section))
        city_code = CITY_CODES[normalize_city_for_compare(section.city)]
        rows = fetch_section_land_values(city_code, section.section_code, timeout=args.timeout)
        result = pick_land_value(rows, str(land_no))
    except (LookupError, ValueError, RuntimeError, KeyError) as exc:
        print(f"[錯誤] {exc}", file=sys.stderr)
        return 1

    if args.save_cache:
        with sqlite3.connect(LAND_INTEL_DB) as conn:
            cached = save_cache(conn, section, rows)
        cache_info = {"saved_cache_rows": cached, "cache_db": str(LAND_INTEL_DB)}
    else:
        cache_info = {"saved_cache_rows": 0, "cache_db": None}

    if args.json:
        payload = {
            "query": {
                "city": section.city,
                "district": section.district,
                "section": section.section,
                "sub_section": section.sub_section,
                "section_code": section.section_code,
                "city_code": city_code,
                "land_no": normalize_land_no(str(land_no)),
            },
            "rows_count": len(rows),
            "result": None if result is None else {
                "land_no": result.land_no,
                "display_land_no": display_land_no(result.land_no),
                "announced_land_price": result.announced_land_price,
                "announced_value": result.announced_value,
                "provider": result.provider,
                "owner": result.owner,
                "owner_section": result.owner_section,
                "contact": result.contact,
                "tel": result.tel,
            },
            "cache": cache_info,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_result(section, str(land_no), result, len(rows))
        if args.save_cache:
            print(f"  快取：已寫入 {cache_info['saved_cache_rows']:,} 筆到 {cache_info['cache_db']}")
        else:
            print("  快取：未寫入（如需保存 Layer 3 快取，加 --save-cache）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
