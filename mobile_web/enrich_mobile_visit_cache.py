#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enrich the private mobile visit map cache without touching the master DB."""

from __future__ import annotations

import json
import sqlite3
import sys
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import laoxiao_visit_map as visit_map  # noqa: E402


CACHE_DB = visit_map.CACHE_DB
HOUSEPRO_DB = visit_map.HOUSEPRO_DB
REPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告")


def clean(value: Any) -> str:
    return str(value or "").strip()


def parse_area(value: Any) -> float:
    return visit_map.parse_area_ping(value)


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    else:
        con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def unique_append(items: list[str], value: Any, *, max_len: int = 3) -> None:
    text = clean(value)
    if text and text not in items and len(items) < max_len:
        items.append(text)


def ensure_cache() -> None:
    visit_map.ensure_cache()
    with connect(CACHE_DB) as con:
        for col_name, col_type in (
            ("max_area_ping", "REAL DEFAULT 0"),
            ("large_asset_count_50", "INTEGER DEFAULT 0"),
            ("large_asset_count_100", "INTEGER DEFAULT 0"),
            ("large_asset_count_200", "INTEGER DEFAULT 0"),
            ("large_asset_count_300", "INTEGER DEFAULT 0"),
            ("large_asset_count_500", "INTEGER DEFAULT 0"),
            ("area_source", "TEXT"),
            ("area_confidence", "TEXT"),
            ("owner_identity_source", "TEXT"),
        ):
            cols = {row[1] for row in con.execute("PRAGMA table_info(mobile_visit_points)").fetchall()}
            if col_name not in cols:
                con.execute(f"ALTER TABLE mobile_visit_points ADD COLUMN {col_name} {col_type}")
        con.commit()


def resolve_masked_assets(
    con: sqlite3.Connection,
    limit: int = 0,
    allow_raw_same_address: bool = False,
    title_only: bool = False,
) -> int:
    title_clause = """
            TRIM(COALESCE(owner_id,''))=''
            AND (
                owner_name GLOB '?小姐' OR owner_name GLOB '?先生'
                OR owner_name GLOB '?女士' OR owner_name GLOB '?太太'
            )
    """
    masked_clause = """
            owner_name LIKE '%*%' OR owner_name LIKE '%＊%'
            OR owner_name GLOB '?小姐' OR owner_name GLOB '?先生'
            OR owner_name GLOB '?女士' OR owner_name GLOB '?太太'
            OR owner_id LIKE '%*%' OR owner_id LIKE '%＊%'
    """
    rows = con.execute(
        f"""
        SELECT rowid, *
        FROM mobile_visit_address_assets
        WHERE ({title_clause if title_only else masked_clause})
        ORDER BY source_label, source_ref
        LIMIT CASE WHEN ? > 0 THEN ? ELSE -1 END
        """,
        (limit, limit),
    ).fetchall()
    updated = 0
    for row in rows:
        if not clean(row["owner_id"]):
            resolved = visit_map.resolve_title_owner_by_land_household(
                city=clean(row["city"]),
                district=clean(row["district"]),
                section=clean(row["section"]),
                sub_section=clean(row["sub_section"]),
                land_no=clean(row["land_no"]),
                masked_name=clean(row["owner_name"]),
                address=clean(row["address"]),
            )
        else:
            resolved = visit_map.resolve_masked_land_owner(
                city=clean(row["city"]),
                district=clean(row["district"]),
                section=clean(row["section"]),
                sub_section=clean(row["sub_section"]),
                land_no=clean(row["land_no"]),
                masked_name=clean(row["owner_name"]),
                masked_id=clean(row["owner_id"]),
                address=clean(row["address"]),
                allow_raw_same_address=allow_raw_same_address,
            )
        owner_id = clean(resolved.get("owner_id"))
        if not visit_map.is_full_owner_id(owner_id):
            continue
        phones = [phone for phone in resolved.get("phones", []) if visit_map.looks_like_phone(phone)]
        con.execute(
            """
            UPDATE mobile_visit_address_assets
            SET owner_name=?, owner_id=?,
                phone=CASE WHEN TRIM(COALESCE(phone,''))='' THEN ? ELSE phone END,
                owner_identity_source=?
            WHERE rowid=?
            """,
            (
                clean(resolved.get("owner_name")) or clean(row["owner_name"]),
                owner_id,
                phones[0] if phones else "",
                clean(resolved.get("source")),
                row["rowid"],
            ),
        )
        updated += 1
        if updated % 500 == 0:
            con.commit()
    return updated


def carry_confirmed_same_address_identities(con: sqlite3.Connection) -> int:
    rows = con.execute(
        """
        SELECT rowid, address_key, owner_name, owner_id, phone
        FROM mobile_visit_address_assets
        WHERE (
            owner_name LIKE '%*%' OR owner_name LIKE '%＊%'
            OR owner_name LIKE '%?%' OR owner_name LIKE '%？%'
            OR owner_name GLOB '?小姐' OR owner_name GLOB '?先生'
            OR owner_name GLOB '?女士' OR owner_name GLOB '?太太'
            OR owner_id LIKE '%*%' OR owner_id LIKE '%＊%'
        )
        ORDER BY address_key, rowid
        """
    ).fetchall()
    updated = 0
    for row in rows:
        masked_name = clean(row["owner_name"])
        masked_id = clean(row["owner_id"])
        surname = masked_name[:1] if masked_name else ""
        if not (clean(row["address_key"]) and surname and masked_id):
            continue
        candidates = con.execute(
            """
            SELECT owner_name, owner_id, phone
            FROM mobile_visit_address_assets
            WHERE address_key=?
              AND owner_id IS NOT NULL
              AND owner_id <> ''
              AND owner_id NOT LIKE '%*%'
              AND owner_id NOT LIKE '%＊%'
              AND owner_name LIKE ?
            LIMIT 20
            """,
            (clean(row["address_key"]), f"{surname}%"),
        ).fetchall()
        matches: dict[str, sqlite3.Row] = {}
        for candidate in candidates:
            owner_id = clean(candidate["owner_id"])
            if not visit_map.is_full_owner_id(owner_id):
                continue
            if not visit_map.masked_id_matches(owner_id, masked_id):
                continue
            matches[owner_id] = candidate
        if len(matches) != 1:
            continue
        owner_id, candidate = next(iter(matches.items()))
        con.execute(
            """
            UPDATE mobile_visit_address_assets
            SET owner_name=?, owner_id=?, phone=?,
                owner_identity_source=?
            WHERE rowid=?
            """,
            (
                visit_map.canonical_owner_name_for_id(owner_id, clean(candidate["owner_name"])),
                owner_id,
                clean(row["phone"]) or clean(candidate["phone"]),
                "同拜訪地址已確認身份承接",
                row["rowid"],
            ),
        )
        updated += 1
    return updated


def fill_missing_phones(con: sqlite3.Connection, limit: int = 0) -> int:
    if not HOUSEPRO_DB.exists():
        return 0
    rows = con.execute(
        """
        SELECT DISTINCT owner_id
        FROM mobile_visit_address_assets
        WHERE LENGTH(TRIM(COALESCE(owner_id,''))) >= 8
          AND owner_id NOT LIKE '%*%'
          AND TRIM(COALESCE(phone,''))=''
        ORDER BY owner_id
        LIMIT CASE WHEN ? > 0 THEN ? ELSE -1 END
        """,
        (limit, limit),
    ).fetchall()
    owner_ids = [clean(row["owner_id"]) for row in rows]
    if not owner_ids:
        return 0
    id_to_phone: dict[str, str] = {}

    def choose_phone(row: sqlite3.Row) -> str:
        for field in ("手機", "電話", "市話"):
            phone = clean(row[field])
            if phone and len(phone.replace("-", "").replace(" ", "").replace("#", "").replace("+", "").replace(".", "").replace("/", "")) >= 8:
                return phone
        return ""

    with connect(HOUSEPRO_DB, readonly=True) as hp:
        for idx in range(0, len(owner_ids), 500):
            chunk = owner_ids[idx : idx + 500]
            placeholders = ",".join("?" for _ in chunk)
            for row in hp.execute(
                f"""
                SELECT id_no, 電話, 手機, 市話
                FROM housepro_new_people_first
                WHERE id_no IN ({placeholders})
                """,
                chunk,
            ):
                owner_id = clean(row["id_no"])
                if owner_id not in id_to_phone:
                    phone = choose_phone(row)
                    if phone:
                        id_to_phone[owner_id] = phone
    updated = 0
    for owner_id, phone in id_to_phone.items():
        cur = con.execute(
            """
            UPDATE mobile_visit_address_assets
            SET phone=?
            WHERE owner_id=? AND TRIM(COALESCE(phone,''))=''
            """,
            (phone, owner_id),
        )
        updated += cur.rowcount
    return updated


def fill_missing_area(con: sqlite3.Connection, limit: int = 0) -> int:
    if not HOUSEPRO_DB.exists():
        return 0
    rows = con.execute(
        """
        SELECT rowid, city, district, section, sub_section, land_no, category
        FROM mobile_visit_address_assets
        WHERE asset_type='土地'
          AND (area_ping IS NULL OR TRIM(CAST(area_ping AS TEXT))='')
        ORDER BY city, district, section, land_no
        LIMIT CASE WHEN ? > 0 THEN ? ELSE -1 END
        """,
        (limit, limit),
    ).fetchall()
    updated = 0
    with connect(HOUSEPRO_DB, readonly=True) as hp:
        for row in rows:
            section = clean(row["section"]).split("(", 1)[0]
            land_no = visit_map.norm_land_no(clean(row["land_no"]))
            area_row = hp.execute(
                """
                SELECT area_ping, review_category, review_confidence
                FROM housepro_land_review_index
                WHERE city=? AND district=? AND section=? AND COALESCE(sub_section,'')=? AND land_no=?
                  AND area_ping IS NOT NULL
                LIMIT 1
                """,
                (clean(row["city"]), clean(row["district"]), section, clean(row["sub_section"]), land_no),
            ).fetchone()
            area = clean(area_row["area_ping"]) if area_row else ""
            category = clean(area_row["review_category"]) if area_row else ""
            confidence = clean(area_row["review_confidence"]) if area_row else ""
            source = "HousePro土地評述索引" if area else ""
            if not area:
                continue
            con.execute(
                """
                UPDATE mobile_visit_address_assets
                SET area_ping=?,
                    category=CASE WHEN TRIM(COALESCE(category,''))='' THEN ? ELSE category END,
                    area_source=?,
                    area_confidence=?
                WHERE rowid=?
                """,
                (area, category, source, confidence, row["rowid"]),
            )
            updated += 1
    return updated


def asset_sort_key(row: sqlite3.Row) -> tuple[int, int, int, float, str]:
    return (
        0 if visit_map.is_masked_owner_name(row["owner_name"]) else 1,
        1 if visit_map.is_full_owner_id(clean(row["owner_id"])) else 0,
        1 if clean(row["phone"]) else 0,
        parse_area(row["area_ping"]),
        clean(row["source_label"]),
    )


def owner_display_label(assets: list[sqlite3.Row], max_names: int = 4) -> tuple[str, str]:
    owners: list[dict[str, str]] = []
    by_name: dict[str, dict[str, str]] = {}
    by_id: dict[str, dict[str, str]] = {}
    for asset in sorted(assets, key=asset_sort_key, reverse=True):
        name = visit_map.canonical_owner_name_for_id(clean(asset["owner_id"]), clean(asset["owner_name"]))
        owner_id = clean(asset["owner_id"])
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
    if count <= 1:
        return (names[0] if names else "", owners[0]["owner_id"] if owners else "")
    if count <= max_names:
        return "、".join(names), ""
    return f"{'、'.join(names)} 等{count}位", ""


def refresh_points_smart(con: sqlite3.Connection) -> int:
    con.execute("DELETE FROM mobile_visit_points WHERE point_type='landlord'")
    geocoded = con.execute(
        """
        SELECT *
        FROM mobile_geocode_addresses
        WHERE source_scope IN ('master','housepro_land','mixed') AND status='geocoded'
        ORDER BY address_key
        """
    ).fetchall()
    asset_rows = con.execute(
        """
        SELECT *
        FROM mobile_visit_address_assets
        ORDER BY address_key, source_label, source_ref
        """
    ).fetchall()
    by_address: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in asset_rows:
        by_address[clean(row["address_key"])].append(row)
    inserted = 0
    for geo in geocoded:
        assets = by_address.get(clean(geo["address_key"]), [])
        if not assets:
            continue
        best = max(assets, key=asset_sort_key)
        owners: set[str] = set()
        phones: list[str] = []
        max_area = 0.0
        counts = {50: 0, 100: 0, 200: 0, 300: 0, 500: 0}
        has_building = 0
        for asset in assets:
            owner_key = clean(asset["owner_id"]) or clean(asset["owner_name"])
            if owner_key:
                owners.add(owner_key)
            unique_append(phones, asset["phone"], max_len=5)
            area = parse_area(asset["area_ping"])
            max_area = max(max_area, area)
            for threshold in counts:
                if area >= threshold:
                    counts[threshold] += 1
            if clean(asset["asset_type"]) == "建物":
                has_building = 1
        owner_count = len(owners)
        label_name, owner_id = owner_display_label(assets)
        if not label_name:
            label_name = clean(best["owner_name"]) if owner_count <= 1 else f"{owner_count}位地主"
            owner_id = clean(best["owner_id"]) if owner_count <= 1 else ""
        con.execute(
            """
            INSERT OR REPLACE INTO mobile_visit_points(
                point_id, point_type, lat, lng, city, district, section, sub_section, land_no,
                owner_name, owner_id, address, phone, source_label, source_ref, asset_count, has_building,
                geocode_provider, geocode_confidence, geocode_note,
                max_area_ping, large_asset_count_50, large_asset_count_100, large_asset_count_200,
                large_asset_count_300, large_asset_count_500, area_source, area_confidence
            ) VALUES (?, 'landlord', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"master_addr_{geo['address_key']}",
                geo["lat"],
                geo["lng"],
                clean(best["city"]),
                clean(best["district"]),
                clean(best["section"]),
                clean(best["sub_section"]),
                clean(best["land_no"]),
                label_name,
                owner_id,
                clean(geo["address_text"]),
                " / ".join(phones),
                clean(best["source_label"]),
                clean(best["source_ref"]),
                len(assets),
                has_building,
                clean(geo["provider"]),
                clean(geo["confidence"]),
                clean(geo["provider_note"]),
                max_area,
                counts[50],
                counts[100],
                counts[200],
                counts[300],
                counts[500],
                clean(best["area_source"]),
                clean(best["area_confidence"]),
            ),
        )
        inserted += 1
    return inserted


def snapshot(con: sqlite3.Connection) -> dict[str, int]:
    return {
        "assets": con.execute("SELECT COUNT(*) FROM mobile_visit_address_assets").fetchone()[0],
        "points": con.execute("SELECT COUNT(*) FROM mobile_visit_points WHERE point_type='landlord'").fetchone()[0],
        "masked_owner_assets": con.execute(
            """
            SELECT COUNT(*) FROM mobile_visit_address_assets
            WHERE owner_name LIKE '%*%' OR owner_name LIKE '%＊%'
               OR owner_name GLOB '?小姐' OR owner_name GLOB '?先生'
               OR owner_name GLOB '?女士' OR owner_name GLOB '?太太'
               OR owner_id LIKE '%*%' OR owner_id LIKE '%＊%'
            """
        ).fetchone()[0],
        "masked_owner_points": con.execute(
            """
            SELECT COUNT(*) FROM mobile_visit_points
            WHERE owner_name LIKE '%*%' OR owner_name LIKE '%＊%'
               OR owner_name GLOB '?小姐' OR owner_name GLOB '?先生'
               OR owner_name GLOB '?女士' OR owner_name GLOB '?太太'
               OR owner_id LIKE '%*%' OR owner_id LIKE '%＊%'
            """
        ).fetchone()[0],
        "missing_area_assets": con.execute("SELECT COUNT(*) FROM mobile_visit_address_assets WHERE area_ping IS NULL OR TRIM(CAST(area_ping AS TEXT))=''").fetchone()[0],
        "full_id_no_phone_assets": con.execute(
            """
            SELECT COUNT(*) FROM mobile_visit_address_assets
            WHERE LENGTH(TRIM(COALESCE(owner_id,''))) >= 8
              AND owner_id NOT LIKE '%*%'
              AND owner_id NOT LIKE '%＊%'
              AND TRIM(COALESCE(phone,''))=''
            """
        ).fetchone()[0],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--masked-limit", type=int, default=1000, help="max masked-owner assets to try per run; 0 means skip")
    parser.add_argument("--masked-allow-raw", action="store_true", help="also use slow raw same-address household ladder for masked owners")
    parser.add_argument("--phone-limit", type=int, default=0, help="max phone fills; 0 means no limit")
    parser.add_argument("--area-limit", type=int, default=0, help="max area fills; 0 means no limit")
    parser.add_argument("--skip-phone", action="store_true")
    parser.add_argument("--skip-area", action="store_true")
    parser.add_argument("--skip-refresh", action="store_true")
    parser.add_argument("--title-only", action="store_true", help="only resolve title-style owners without owner_id via land-key + household intersection")
    args = parser.parse_args()
    ensure_cache()
    stats: Counter[str] = Counter()
    before: dict[str, int]
    after: dict[str, int]
    with connect(CACHE_DB) as con:
        before = snapshot(con)
        stats["phones_filled"] = 0 if args.skip_phone else fill_missing_phones(con, limit=args.phone_limit)
        stats["areas_filled"] = 0 if args.skip_area else fill_missing_area(con, limit=args.area_limit)
        stats["masked_assets_resolved"] = resolve_masked_assets(
            con,
            limit=args.masked_limit,
            allow_raw_same_address=args.masked_allow_raw,
            title_only=args.title_only,
        ) if args.masked_limit else 0
        stats["same_address_identity_carried"] = carry_confirmed_same_address_identities(con)
        stats["points_refreshed"] = 0 if args.skip_refresh else refresh_points_smart(con)
        after = snapshot(con)
        con.commit()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cache_db": str(CACHE_DB),
        "read_write_scope": "mobile_map_cache_only",
        "before": before,
        "stats": dict(stats),
        "after": after,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = REPORT_DIR / f"手機地圖快取顯示層補強_{stamp}.json"
    md_path = REPORT_DIR / f"手機地圖快取顯示層補強_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(
        "\n".join(
            [
                "# 手機地圖快取顯示層補強",
                "",
                f"- 產生時間：{report['generated_at']}",
                "- 範圍：只更新手機地圖快取，未修改大總表 DB/Excel。",
                f"- 遮罩同址戶政深查：{'啟用' if args.masked_allow_raw else '未啟用；只跑土地鍵快層'}",
                f"- 補全遮蔽姓名資產：{stats['masked_assets_resolved']}",
                f"- 同拜訪地址承接已確認身分：{stats['same_address_identity_carried']}",
                f"- 補電話資產：{stats['phones_filled']}",
                f"- 補坪數資產：{stats['areas_filled']}",
                f"- 重建點位：{stats['points_refreshed']}",
                "",
                "## Before",
                *[f"- {k}: {v}" for k, v in before.items()],
                "",
                "## After",
                *[f"- {k}: {v}" for k, v in after.items()],
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(json.dumps({"status": "ok", "report": str(md_path), "json": str(json_path), "stats": dict(stats), "after": after}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
