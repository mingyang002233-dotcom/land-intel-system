#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Supplement latest official realprice UI disclosures for main-force land.

This is a fast freshness layer for periods where the official manual query UI
has newer disclosures than bulk CSV DownloadHistory. It writes Layer 3 snapshot
records only; it never updates land_master ownership data.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
INTEL_DB = PROJECT_ROOT / "db" / "land_intel.db"
NODE_BIN = Path("/Users/xiaomingyang/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node")
NODE_MODULES = Path("/Users/xiaomingyang/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules")

MAIN_FORCE_TAGS = {
    "市府二期",
    "捷運綠線",
    "台鐵紅線",
    "宜蘭高鐵",
    "青埔建地",
    "A20建地",
    "客運園區",
    "安置街廓",
    "經國特區",
    "體育園區",
    "菓林重劃區",
    "建地",
    "苗栗高鐵",
}

CITY_CODES = {
    "基隆市": "C",
    "臺北市": "A",
    "台北市": "A",
    "新北市": "F",
    "桃園市": "H",
    "新竹市": "O",
    "新竹縣": "J",
    "苗栗縣": "K",
    "臺中市": "B",
    "台中市": "B",
    "南投縣": "M",
    "彰化縣": "N",
    "雲林縣": "P",
    "嘉義市": "I",
    "嘉義縣": "Q",
    "臺南市": "D",
    "台南市": "D",
    "高雄市": "E",
    "屏東縣": "T",
    "宜蘭縣": "G",
    "花蓮縣": "U",
    "臺東縣": "V",
    "台東縣": "V",
    "澎湖縣": "X",
    "金門縣": "W",
    "連江縣": "Z",
}


def norm_text(value: object) -> str:
    return re.sub(r"\s+", "", str(value or "").strip())


def norm_section(section: object, sub_section: object = "") -> str:
    base = norm_text(section)
    sub = norm_text(sub_section)
    if sub and sub not in base:
        return f"{base}{sub}"
    return base


def norm_land_no(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.replace("地號", "")
    text = text.replace("－", "-").replace("—", "-").replace(" ", "")
    digits = re.findall(r"\d+", text)
    if not digits:
        return ""
    main = int(digits[0])
    sub = int(digits[1]) if len(digits) > 1 else 0
    return f"{main:04d}-{sub:04d}"


def parse_official_location(raw: object) -> tuple[str, str]:
    text = str(raw or "")
    display = text.split("#")[-1] if "#" in text else text
    display = display.strip()
    match = re.search(r"(?P<section>.+?段(?:.+?小段)?)(?P<land>\d+(?:[-－]\d+)?)地號", display)
    if match:
        return norm_section(match.group("section")), norm_land_no(match.group("land"))
    compact = text.split("#")[0] if "#" in text else text
    match = re.search(r"(?P<section>.+?段(?:.+?小段)?)(?P<land>\d{4,8})地號", compact)
    if not match:
        return "", ""
    digits = match.group("land")
    if len(digits) >= 8:
        land = f"{int(digits[:4])}-{int(digits[4:8])}"
    else:
        land = str(int(digits))
    return norm_section(match.group("section")), norm_land_no(land)


def roc_date_to_iso(raw: object) -> str:
    text = str(raw or "").strip()
    match = re.match(r"(\d{2,3})[/-](\d{1,2})[/-](\d{1,2})", text)
    if not match:
        return ""
    year = int(match.group(1)) + 1911
    month = int(match.group(2))
    day = int(match.group(3))
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def parse_number(raw: object) -> float | None:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def money_to_wan(raw: object) -> float | None:
    value = parse_number(raw)
    if value is None:
        return None
    return value / 10000


def default_release_period(today: date | None = None) -> str:
    today = today or date.today()
    if today.day <= 3:
        release_day = 1
    elif today.day <= 13:
        release_day = 11
    elif today.day <= 23:
        release_day = 21
    else:
        release_day = 21
    return f"{today.year}{today.month:02d}{release_day:02d}"


def default_official_query_roc_year_month(today: date | None = None) -> tuple[int, int]:
    today = today or date.today()
    if today.day <= 13:
        year = today.year
        month = today.month - 1
        if month == 0:
            year -= 1
            month = 12
    else:
        year = today.year
        month = today.month
    return year - 1911, month


def official_query_months(
    roc_year: int | None = None,
    month: int | None = None,
    months_back: int = 3,
    today: date | None = None,
) -> list[tuple[int, int]]:
    """Return trade-date months to query for the current disclosure batch.

    The official UI filters by transaction month. A disclosure batch such as
    20260621 represents newly disclosed registration cases and often contains
    transactions from one or two months earlier, before the same rows appear in
    the bulk CSV. Query a small trailing month window so the UI freshness layer
    catches those cases.
    """
    if roc_year is not None and month is not None:
        return [(roc_year, month)]

    end_roc_year, end_month = default_official_query_roc_year_month(today)
    end_year = end_roc_year + 1911
    months_back = max(1, months_back)
    out: list[tuple[int, int]] = []
    year = end_year
    current_month = end_month
    for _ in range(months_back):
        out.append((year - 1911, current_month))
        current_month -= 1
        if current_month == 0:
            year -= 1
            current_month = 12
    return list(reversed(out))


def ensure_snapshot_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS official_realprice_ui_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            disclosure_period TEXT NOT NULL,
            query_scope TEXT NOT NULL DEFAULT 'main_force',
            source_channel TEXT NOT NULL DEFAULT 'official_manual_ui',
            city TEXT,
            district TEXT,
            city_code TEXT,
            town_code TEXT,
            section_name TEXT,
            land_number TEXT,
            location_raw TEXT,
            trade_date TEXT,
            total_price_wan REAL,
            unit_price_per_ping_wan REAL,
            area_ping REAL,
            transaction_target TEXT,
            note TEXT,
            official_sq TEXT,
            official_type TEXT,
            matched_tags TEXT,
            raw_json TEXT NOT NULL,
            query_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            unique_key TEXT UNIQUE
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_ui_snapshot_land_date
        ON official_realprice_ui_snapshots(city, district, section_name, land_number, trade_date)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_ui_snapshot_period
        ON official_realprice_ui_snapshots(disclosure_period, query_scope)
    """)
    existing_cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(official_realprice_ui_snapshots)").fetchall()
    }
    if "matched_tags" not in existing_cols:
        conn.execute("ALTER TABLE official_realprice_ui_snapshots ADD COLUMN matched_tags TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS official_realprice_ui_district_ranks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            disclosure_period TEXT NOT NULL,
            query_scope TEXT NOT NULL DEFAULT 'main_force_district_top20',
            source_channel TEXT NOT NULL DEFAULT 'official_manual_ui',
            city TEXT,
            district TEXT,
            city_code TEXT,
            town_code TEXT,
            rank_no INTEGER,
            section_name TEXT,
            land_number TEXT,
            location_raw TEXT,
            trade_date TEXT,
            total_price_wan REAL,
            unit_price_per_ping_wan REAL,
            area_ping REAL,
            transaction_target TEXT,
            note TEXT,
            official_sq TEXT,
            official_type TEXT,
            raw_json TEXT NOT NULL,
            query_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            unique_key TEXT UNIQUE
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_ui_rank_period
        ON official_realprice_ui_district_ranks(disclosure_period, city, district, rank_no)
    """)


def load_city_town_codes() -> dict[tuple[str, str], str]:
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as conn:
        rows = conn.execute("""
            SELECT city, district
            FROM land_master_active
            WHERE TRIM(COALESCE(city, '')) <> ''
              AND TRIM(COALESCE(district, '')) <> ''
            GROUP BY city, district
        """).fetchall()
    city_districts = [(str(c), str(d)) for c, d in rows]

    js = f"""
import {{ chromium }} from {json.dumps((NODE_MODULES / "playwright" / "index.mjs").as_posix())};
const wanted = {json.dumps(city_districts, ensure_ascii=False)};
const cities = {json.dumps(CITY_CODES, ensure_ascii=False)};
const browser = await chromium.launch({{headless:true}});
const page = await browser.newPage();
await page.goto('https://lvr.land.moi.gov.tw/jsp/index.jsp', {{waitUntil:'networkidle', timeout:30000}});
const out = {{}};
for (const [city, district] of wanted) {{
  const cityCode = cities[city] || '';
  if (!cityCode) continue;
  const res = await page.evaluate(async (cityCode) => {{
    const r = await fetch('/SERVICE/CITY/' + cityCode + '/');
    return await r.json();
  }}, cityCode);
  for (const item of res) {{
    out[city + '|' + item.title] = item.code;
  }}
}}
await browser.close();
console.log(JSON.stringify(out));
"""
    result = run_node(js)
    return {tuple(k.split("|", 1)): v for k, v in json.loads(result).items()}


def load_main_force_queries(limit: int | None = None) -> list[dict[str, Any]]:
    town_codes = load_city_town_codes()
    placeholders = ",".join("?" for _ in MAIN_FORCE_TAGS)
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(f"""
            SELECT city, district, location_tag,
                   COALESCE(NULLIF(TRIM(normalized_section), ''), section_raw) AS section_name,
                   sub_section,
                   COUNT(DISTINCT COALESCE(NULLIF(TRIM(normalized_land_no), ''), land_no_raw)) AS land_count,
                   COUNT(*) AS owner_rows
            FROM land_master_active
            WHERE location_tag IN ({placeholders})
              AND TRIM(COALESCE(city, '')) <> ''
              AND TRIM(COALESCE(district, '')) <> ''
              AND TRIM(COALESCE(COALESCE(NULLIF(TRIM(normalized_section), ''), section_raw), '')) <> ''
            GROUP BY city, district, location_tag, section_name, sub_section
            ORDER BY city, district, location_tag, section_name, sub_section
        """, sorted(MAIN_FORCE_TAGS))]

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        city = str(row["city"])
        district = str(row["district"])
        key = (city, district)
        item = grouped.setdefault(key, {
            "city": city,
            "district": district,
            "city_code": CITY_CODES.get(city, ""),
            "town_code": town_codes.get((city, district), ""),
            "section_count": 0,
            "tags": set(),
            "land_count": 0,
            "owner_rows": 0,
        })
        item["tags"].add(str(row["location_tag"]))
        item["section_count"] += 1
        item["land_count"] += int(row["land_count"] or 0)
        item["owner_rows"] += int(row["owner_rows"] or 0)

    queries = []
    for item in grouped.values():
        if not item["city_code"] or not item["town_code"]:
            continue
        item["tags"] = "、".join(sorted(item["tags"]))
        queries.append(item)
    queries.sort(key=lambda r: (r["city"], r["district"]))
    return queries[:limit] if limit else queries


def load_main_force_key_index() -> dict[tuple[str, str, str, str], set[str]]:
    placeholders = ",".join("?" for _ in MAIN_FORCE_TAGS)
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(f"""
            SELECT city, district, location_tag,
                   COALESCE(NULLIF(TRIM(normalized_section), ''), section_raw) AS section_name,
                   sub_section,
                   COALESCE(NULLIF(TRIM(normalized_land_no), ''), land_no_raw) AS land_no
            FROM land_master_active
            WHERE location_tag IN ({placeholders})
              AND TRIM(COALESCE(city, '')) <> ''
              AND TRIM(COALESCE(district, '')) <> ''
              AND TRIM(COALESCE(COALESCE(NULLIF(TRIM(normalized_section), ''), section_raw), '')) <> ''
              AND TRIM(COALESCE(COALESCE(NULLIF(TRIM(normalized_land_no), ''), land_no_raw), '')) <> ''
        """, sorted(MAIN_FORCE_TAGS))]

    idx: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for row in rows:
        key = (
            str(row["city"]),
            str(row["district"]),
            norm_section(row["section_name"], row["sub_section"]),
            norm_land_no(row["land_no"]),
        )
        if all(key):
            idx[key].add(str(row["location_tag"]))
    return idx


def run_node(js: str) -> str:
    node = NODE_BIN if NODE_BIN.exists() else Path("node")
    env = os.environ.copy()
    env["NODE_PATH"] = str(NODE_MODULES)
    with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as f:
        f.write(js)
        path = Path(f.name)
    try:
        proc = subprocess.run(
            [str(node), str(path)],
            cwd=str(PROJECT_ROOT),
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    finally:
        path.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"node failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def fetch_ui_rows(queries: list[dict[str, Any]], roc_year: int, month: int, delay_ms: int) -> list[dict[str, Any]]:
    js = f"""
import {{ chromium }} from {json.dumps((NODE_MODULES / "playwright" / "index.mjs").as_posix())};
const queries = {json.dumps(queries, ensure_ascii=False)};
const rocYear = {roc_year};
const month = {month};
const delayMs = {delay_ms};
const browser = await chromium.launch({{headless:true}});
const page = await browser.newPage({{viewport:{{width:1200,height:800}}}});
async function runQuery(q) {{
  const query = {{...q, query_trade_roc_year: rocYear, query_trade_month: month}};
  const form = {{
    qryType:'biz', city:q.city_code, town:q.town_code,
    ptype:'1,2,3,4,5',
    starty:String(rocYear), startm:String(month), endy:String(rocYear), endm:String(month),
    ftype:'', p_build:'', price_s:'', price_e:'', unit_price_s:'', unit_price_e:'',
    area_s:'', area_e:'', buildyear_s:'', buildyear_e:'',
    doorno:'', pattern:'', community:'', floor:'', build_s:'', build_e:'',
    rent_type:'', rent_order:'', p_unusualcode:'', p_purpose:'',
    urban:'', urbantext:'', nurban:'', aa12:'',
    tmoney_unit:'1', pmoney_unit:'1', unit:'2'
  }};
  await page.goto('https://lvr.land.moi.gov.tw/jsp/index.jsp', {{waitUntil:'networkidle', timeout:30000}});
  await page.evaluate((form) => localStorage.setItem('form-data', JSON.stringify(form)), form);
  await page.goto('https://lvr.land.moi.gov.tw/jsp/list.jsp', {{waitUntil:'networkidle', timeout:45000}});
  await page.waitForTimeout(6000);
  const rows = await page.evaluate(() => window.table ? window.table.data().toArray() : []);
  await page.waitForTimeout(delayMs);
  return {{query, rows}};
}}
const out = [];
for (const q of queries) {{
  try {{
    out.push(await runQuery(q));
  }} catch (err) {{
    out.push({{query:{{...q, query_trade_roc_year: rocYear, query_trade_month: month}}, error:String(err), rows:[]}});
  }}
}}
await browser.close();
console.log(JSON.stringify(out));
"""
    return json.loads(run_node(js))


def normalize_rows(
    raw_results: list[dict[str, Any]],
    disclosure_period: str,
    main_force_keys: dict[tuple[str, str, str, str], set[str]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for bundle in raw_results:
        query = bundle.get("query") or {}
        for row in bundle.get("rows") or []:
            section, land_no = parse_official_location(row.get("a"))
            if not section or not land_no:
                continue
            master_key = (query.get("city") or "", query.get("district") or "", section, land_no)
            tags = main_force_keys.get(master_key)
            if not tags:
                continue
            trade_date = roc_date_to_iso(row.get("e"))
            unique_key = "|".join([
                "official_manual_ui",
                disclosure_period,
                query.get("city") or "",
                query.get("district") or "",
                section,
                land_no,
                trade_date,
                str(row.get("sq") or ""),
            ])
            normalized.append({
                "disclosure_period": disclosure_period,
                "query_scope": "main_force",
                "source_channel": "official_manual_ui",
                "city": query.get("city") or "",
                "district": query.get("district") or "",
                "city_code": query.get("city_code") or "",
                "town_code": query.get("town_code") or "",
                "section_name": section,
                "land_number": land_no,
                "location_raw": row.get("a") or "",
                "trade_date": trade_date,
                "total_price_wan": money_to_wan(row.get("tp")),
                "unit_price_per_ping_wan": money_to_wan(row.get("p")),
                "area_ping": parse_number(row.get("s")),
                "transaction_target": row.get("t") or "",
                "note": row.get("note") or "",
                "official_sq": row.get("sq") or "",
                "official_type": row.get("type") or "",
                "matched_tags": "、".join(sorted(tags)),
                "raw_json": json.dumps(row, ensure_ascii=False, sort_keys=True),
                "query_json": json.dumps(query, ensure_ascii=False, sort_keys=True),
                "unique_key": unique_key,
            })
    return normalized


def normalize_rank_rows(
    raw_results: list[dict[str, Any]],
    disclosure_period: str,
    top_n: int = 20,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for bundle in raw_results:
        query = bundle.get("query") or {}
        land_rows = [
            row for row in bundle.get("rows") or []
            if norm_text(row.get("t")) == "土地"
        ]
        ranked = sorted(
            land_rows,
            key=lambda row: money_to_wan(row.get("tp")) or 0,
            reverse=True,
        )[:top_n]
        for idx, row in enumerate(ranked, start=1):
            section, land_no = parse_official_location(row.get("a"))
            trade_date = roc_date_to_iso(row.get("e"))
            unique_key = "|".join([
                "official_manual_ui_rank",
                disclosure_period,
                query.get("city") or "",
                query.get("district") or "",
                str(idx),
                str(row.get("sq") or ""),
            ])
            out.append({
                "disclosure_period": disclosure_period,
                "query_scope": "main_force_district_top20",
                "source_channel": "official_manual_ui",
                "city": query.get("city") or "",
                "district": query.get("district") or "",
                "city_code": query.get("city_code") or "",
                "town_code": query.get("town_code") or "",
                "rank_no": idx,
                "section_name": section,
                "land_number": land_no,
                "location_raw": row.get("a") or "",
                "trade_date": trade_date,
                "total_price_wan": money_to_wan(row.get("tp")),
                "unit_price_per_ping_wan": money_to_wan(row.get("p")),
                "area_ping": parse_number(row.get("s")),
                "transaction_target": row.get("t") or "",
                "note": row.get("note") or "",
                "official_sq": row.get("sq") or "",
                "official_type": row.get("type") or "",
                "raw_json": json.dumps(row, ensure_ascii=False, sort_keys=True),
                "query_json": json.dumps(query, ensure_ascii=False, sort_keys=True),
                "unique_key": unique_key,
            })
    return out


def insert_snapshots(rows: list[dict[str, Any]]) -> int:
    with sqlite3.connect(INTEL_DB) as conn:
        ensure_snapshot_schema(conn)
        if not rows:
            conn.commit()
            return 0
        columns = [
            "disclosure_period", "query_scope", "source_channel", "city", "district",
            "city_code", "town_code", "section_name", "land_number", "location_raw",
            "trade_date", "total_price_wan", "unit_price_per_ping_wan", "area_ping",
            "transaction_target", "note", "official_sq", "official_type", "matched_tags",
            "raw_json", "query_json", "unique_key",
        ]
        sql = f"""
            INSERT OR IGNORE INTO official_realprice_ui_snapshots ({','.join(columns)})
            VALUES ({','.join('?' for _ in columns)})
        """
        before = conn.total_changes
        conn.executemany(sql, [[row.get(col) for col in columns] for row in rows])
        conn.commit()
        return conn.total_changes - before


def insert_rank_snapshots(rows: list[dict[str, Any]]) -> int:
    with sqlite3.connect(INTEL_DB) as conn:
        ensure_snapshot_schema(conn)
        if not rows:
            conn.commit()
            return 0
        periods = sorted({str(row.get("disclosure_period") or "") for row in rows if row.get("disclosure_period")})
        scopes = sorted({str(row.get("query_scope") or "") for row in rows if row.get("query_scope")})
        for period in periods:
            for scope in scopes:
                conn.execute(
                    """
                    DELETE FROM official_realprice_ui_district_ranks
                    WHERE disclosure_period=? AND query_scope=?
                    """,
                    (period, scope),
                )
        before = conn.total_changes
        columns = [
            "disclosure_period", "query_scope", "source_channel", "city", "district",
            "city_code", "town_code", "rank_no", "section_name", "land_number",
            "location_raw", "trade_date", "total_price_wan", "unit_price_per_ping_wan",
            "area_ping", "transaction_target", "note", "official_sq", "official_type",
            "raw_json", "query_json", "unique_key",
        ]
        sql = f"""
            INSERT OR REPLACE INTO official_realprice_ui_district_ranks ({','.join(columns)})
            VALUES ({','.join('?' for _ in columns)})
        """
        conn.executemany(sql, [[row.get(col) for col in columns] for row in rows])
        conn.commit()
        return conn.total_changes - before


def summarize(rows: list[dict[str, Any]]) -> str:
    by_section: dict[tuple[str, str, str], int] = defaultdict(int)
    for row in rows:
        by_section[(row["city"], row["district"], row["section_name"])] += 1
    lines = [f"UI snapshot matched rows: {len(rows):,}"]
    for (city, district, section), count in sorted(by_section.items(), key=lambda item: (-item[1], item[0]))[:20]:
        lines.append(f"  {city}{district}{section}: {count}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="主力區官方人工查詢站實價補抓 snapshot")
    parser.add_argument("--roc-year", type=int, default=None, help="指定交易年份（民國）；需搭配 --month，指定後只查單月")
    parser.add_argument("--month", type=int, default=None, help="指定交易月份；需搭配 --roc-year，指定後只查單月")
    parser.add_argument("--months-back", type=int, default=3, help="未指定單月時，從預設交易月往前回查幾個月；預設 3")
    parser.add_argument("--disclosure-period", default=default_release_period())
    parser.add_argument("--limit", type=int, default=0, help="限制查詢 section 數，0=不限制")
    parser.add_argument("--delay-ms", type=int, default=800)
    parser.add_argument("--apply", action="store_true", help="正式寫入 db/land_intel.db")
    parser.add_argument("--init-schema", action="store_true", help="只建立 / 升級 snapshot 表，不查官方")
    parser.add_argument("--list-queries", action="store_true", help="只列主力區查詢範圍")
    args = parser.parse_args()

    if args.init_schema:
        with sqlite3.connect(INTEL_DB) as conn:
            ensure_snapshot_schema(conn)
            conn.commit()
        print("official_realprice_ui_snapshots schema ready")
        return

    queries = load_main_force_queries(limit=args.limit or None)
    main_force_keys = load_main_force_key_index()
    print(f"主力區查詢範圍: {len(queries):,} districts")
    print(f"主力區地籍比對鍵: {len(main_force_keys):,}")
    if args.list_queries:
        for row in queries[:100]:
            print(f"{row['city']} {row['district']} sections={row['section_count']} tags={row['tags']} lands={row['land_count']}")
        return

    if (args.roc_year is None) ^ (args.month is None):
        parser.error("--roc-year 與 --month 必須一起指定，或都不指定")

    query_months = official_query_months(args.roc_year, args.month, args.months_back)
    print(
        "交易月份查詢範圍: "
        + "、".join(f"{roc_year}年{month}月" for roc_year, month in query_months)
    )
    raw_results: list[dict[str, Any]] = []
    for roc_year, month in query_months:
        raw_results.extend(fetch_ui_rows(queries, roc_year, month, args.delay_ms))
    rows = normalize_rows(raw_results, args.disclosure_period, main_force_keys)
    rank_rows = normalize_rank_rows(raw_results, args.disclosure_period)
    print(summarize(rows))
    print(f"行政區成交總價排行 rows: {len(rank_rows):,}")

    errors = [r for r in raw_results if r.get("error")]
    if errors:
        print(f"查詢錯誤: {len(errors):,}", file=sys.stderr)
        for err in errors[:10]:
            q = err.get("query") or {}
            print(f"  {q.get('city')} {q.get('district')}: {err.get('error')}", file=sys.stderr)

    if args.apply:
        inserted = insert_snapshots(rows)
        rank_inserted = insert_rank_snapshots(rank_rows)
        print(f"已寫入 official_realprice_ui_snapshots 新增 {inserted:,} 筆")
        print(f"已寫入 official_realprice_ui_district_ranks 更新 {rank_inserted:,} 筆")
    else:
        print("dry-run only；加 --apply 才會寫入 official_realprice_ui_snapshots")


if __name__ == "__main__":
    main()
