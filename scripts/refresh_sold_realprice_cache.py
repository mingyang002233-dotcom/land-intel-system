#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Refresh sold-sheet realprice cache without rebuilding land_master.

This updates only:
- sold_realprice_latest_cache
- land_master_sold_human view
- system_rules note

It never changes land_master rows or the frozen 24 human columns.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MASTER_DB = PROJECT_ROOT / "data/database/rebuild_candidates/clean_original_master_20260603.db"
DEFAULT_INTEL_DB = PROJECT_ROOT / "db/land_intel.db"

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


def clean(value: Any) -> str:
    return str(value or "").strip()


def normalize_city(value: Any) -> str:
    return clean(value).replace("臺", "台")


def section_lookup_name(value: Any) -> str:
    return re.sub(r"[\(（][^\)）]*[\)）]", "", clean(value)).strip()


def normalize_land_no(value: Any) -> str:
    text = clean(value).replace("地號", "").replace("－", "-").replace("之", "-")
    text = re.sub(r"[^0-9-]", "", text)
    if not text:
        return ""
    if "-" in text:
        main, sub = text.split("-", 1)
        sub = sub or "0"
    elif len(text) == 8 and text.isdigit():
        main, sub = text[:4], text[4:]
    else:
        main, sub = text, "0"
    if not main.isdigit() or not sub.isdigit():
        return text
    return f"{int(main):04d}-{int(sub):04d}"


def master_land_key(row: sqlite3.Row) -> str:
    section = section_lookup_name(row["地段"])
    sub = clean(row["小段"])
    if sub and sub not in section:
        section += sub
    return "|".join(
        [
            normalize_city(row["縣市"]),
            clean(row["地區"]),
            section,
            normalize_land_no(row["地號"]),
        ]
    )


def backup_db(path: Path) -> Path:
    backup = path.with_name(f"{path.stem}_before_refresh_sold_realprice_cache_{datetime.now():%Y%m%d_%H%M%S}.db")
    shutil.copy2(path, backup)
    return backup


def ensure_realprice_index(intel_conn: sqlite3.Connection) -> None:
    exists = intel_conn.execute(
        """
        SELECT COUNT(*)
        FROM sqlite_master
        WHERE type='table' AND name='realprice_land_key_index'
        """
    ).fetchone()[0]
    if not exists:
        raise RuntimeError("land_intel.db 缺少 realprice_land_key_index；請先跑 scripts/build_realprice_land_key_index.py")


def create_cache_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS sold_realprice_latest_cache;
        CREATE TABLE sold_realprice_latest_cache (
            land_master_id INTEGER PRIMARY KEY,
            land_key TEXT,
            realprice_trade_date TEXT,
            total_price_wan REAL,
            transaction_target TEXT,
            match_source TEXT,
            realprice_index_id INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX idx_sold_realprice_latest_cache_date
            ON sold_realprice_latest_cache(realprice_trade_date DESC);
        """
    )


def refresh_cache(master_conn: sqlite3.Connection, intel_conn: sqlite3.Connection) -> int:
    sold_rows = master_conn.execute(
        """
        SELECT id, "縣市", "地區", "地段", "小段", "地號"
        FROM land_master
        WHERE "已售出"='是'
          AND COALESCE("分區", '') NOT LIKE '%已徵收%'
        """
    ).fetchall()
    payload: list[tuple[Any, ...]] = []
    for row in sold_rows:
        key = master_land_key(row)
        hit = intel_conn.execute(
            """
            SELECT id, trade_date, total_price_wan, transaction_target, match_source
            FROM realprice_land_key_index
            WHERE land_key = ? AND source_kind = 'sale'
            ORDER BY trade_date DESC, id DESC
            LIMIT 1
            """,
            (key,),
        ).fetchone()
        if hit:
            payload.append(
                (
                    row["id"],
                    key,
                    hit["trade_date"],
                    hit["total_price_wan"],
                    hit["transaction_target"],
                    hit["match_source"],
                    hit["id"],
                )
            )
    master_conn.executemany(
        """
        INSERT INTO sold_realprice_latest_cache (
            land_master_id, land_key, realprice_trade_date, total_price_wan,
            transaction_target, match_source, realprice_index_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        payload,
    )
    return len(payload)


def recreate_sold_view(conn: sqlite3.Connection) -> None:
    cols = ", ".join(f'"{name}"' for name in HEADERS)
    conn.executescript(
        f"""
        DROP VIEW IF EXISTS land_master_sold_human;
        CREATE VIEW land_master_sold_human AS
        WITH sold AS (
            SELECT
                lm.*,
                r.realprice_trade_date,
                r.total_price_wan,
                r.transaction_target,
                r.match_source,
                COALESCE(NULLIF(r.realprice_trade_date, ''), NULLIF(lm."發生日期", ''), NULLIF(lm."登記日期", '')) AS sold_date_raw
            FROM land_master lm
            LEFT JOIN sold_realprice_latest_cache r ON r.land_master_id = lm.id
            WHERE lm."已售出" = '是'
              AND COALESCE(lm."分區", '') NOT LIKE '%已徵收%'
        ), parsed AS (
            SELECT
                *,
                CASE
                    WHEN realprice_trade_date IS NOT NULL AND realprice_trade_date <> '' THEN realprice_trade_date
                    WHEN sold_date_raw IS NOT NULL
                     AND instr(sold_date_raw, '年') > 0
                     AND instr(sold_date_raw, '月') > 0
                     AND instr(sold_date_raw, '日') > 0
                    THEN printf(
                        '%04d-%02d-%02d',
                        CAST(substr(sold_date_raw, 1, instr(sold_date_raw, '年') - 1) AS INTEGER) + 1911,
                        CAST(substr(sold_date_raw, instr(sold_date_raw, '年') + 1, instr(sold_date_raw, '月') - instr(sold_date_raw, '年') - 1) AS INTEGER),
                        CAST(substr(sold_date_raw, instr(sold_date_raw, '月') + 1, instr(sold_date_raw, '日') - instr(sold_date_raw, '月') - 1) AS INTEGER)
                    )
                    ELSE ''
                END AS sold_date_iso
            FROM sold
        )
        SELECT
            sold_date_raw AS "售出日期",
            CASE
                WHEN COALESCE(realprice_trade_date, '') <> '' THEN '實價登錄'
                WHEN COALESCE("發生日期", '') <> '' THEN '發生日期'
                WHEN COALESCE("登記日期", '') <> '' THEN '登記日期'
                ELSE ''
            END AS "售出日期來源",
            COALESCE(total_price_wan, '') AS "實價總價(萬)",
            COALESCE(transaction_target, '') AS "實價交易標的",
            COALESCE(match_source, '') AS "實價比對來源",
            CASE WHEN sold_date_iso >= date('now', 'localtime', '-6 months') THEN '是' ELSE '' END AS "半年內售出",
            {cols}
        FROM parsed
        ORDER BY
            CASE WHEN sold_date_iso >= date('now', 'localtime', '-6 months') THEN 0 ELSE 1 END,
            sold_date_iso DESC,
            "地區", "地段", "地號";
        """
    )


def upsert_rule(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT INTO system_rules (key, value, updated_at)
        VALUES (?, ?, datetime('now', 'localtime'))
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (
            "sold_realprice_cache_refresh_tool_20260604",
            "新實價 CSV 匯入並重建 realprice_land_key_index 後，不需重建主 DB；執行 scripts/refresh_sold_realprice_cache.py 即可刷新 sold_realprice_latest_cache 與 已售出 分頁。",
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--master-db", type=Path, default=DEFAULT_MASTER_DB)
    parser.add_argument("--intel-db", type=Path, default=DEFAULT_INTEL_DB)
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()

    if not args.master_db.exists():
        raise SystemExit(f"master DB not found: {args.master_db}")
    if not args.intel_db.exists():
        raise SystemExit(f"intel DB not found: {args.intel_db}")

    backup = None if args.no_backup else backup_db(args.master_db)

    master_conn = sqlite3.connect(args.master_db)
    master_conn.row_factory = sqlite3.Row
    intel_conn = sqlite3.connect(f"file:{args.intel_db}?mode=ro", uri=True)
    intel_conn.row_factory = sqlite3.Row
    try:
        ensure_realprice_index(intel_conn)
        master_conn.execute("BEGIN")
        before_rows = master_conn.execute("SELECT COUNT(*) FROM land_master").fetchone()[0]
        create_cache_schema(master_conn)
        matched = refresh_cache(master_conn, intel_conn)
        recreate_sold_view(master_conn)
        upsert_rule(master_conn)
        after_rows = master_conn.execute("SELECT COUNT(*) FROM land_master").fetchone()[0]
        if before_rows != after_rows:
            raise RuntimeError(f"land_master row count changed unexpectedly: {before_rows} -> {after_rows}")
        master_conn.commit()
    except Exception:
        master_conn.rollback()
        raise
    finally:
        intel_conn.close()
        master_conn.close()

    verify_conn = sqlite3.connect(args.master_db)
    try:
        sold_rows = verify_conn.execute("SELECT COUNT(*) FROM land_master_sold_human").fetchone()[0]
        recent_rows = verify_conn.execute("SELECT COUNT(*) FROM land_master_sold_human WHERE 半年內售出='是'").fetchone()[0]
    finally:
        verify_conn.close()

    print(f"land_master rows unchanged: {before_rows:,}")
    print(f"sold sheet rows: {sold_rows:,}")
    print(f"realprice matched sold rows: {matched:,}")
    print(f"recent within 6 months: {recent_rows:,}")
    if backup:
        print(f"backup: {backup}")


if __name__ == "__main__":
    main()
