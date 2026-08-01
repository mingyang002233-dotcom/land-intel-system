#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repair blank mobile-map phones from full-ID active_v2 contact evidence."""

from __future__ import annotations

import argparse
import re
import sqlite3
from pathlib import Path
from typing import Any


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
ACTIVE_V2_DB = ROOT / "database" / "housepro_active_v2.db"


def clean(value: Any) -> str:
    return str(value or "").strip()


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


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    else:
        con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def best_phone(active: sqlite3.Connection, owner_id: str) -> str:
    if not is_full_owner_id(owner_id):
        return ""
    for row in active.execute(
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
        LIMIT 30
        """,
        (owner_id,),
    ):
        phone = clean(row["value"] or row["normalized_value"])
        if looks_like_phone(phone):
            return phone
    return ""


def repair(apply: bool) -> dict[str, int | bool]:
    updates: list[tuple[str, int]] = []
    point_updates = 0
    with connect(CACHE_DB, readonly=not apply) as cache, connect(ACTIVE_V2_DB, readonly=True) as active:
        rows = cache.execute(
            """
            SELECT rowid, owner_id
            FROM mobile_visit_address_assets
            WHERE COALESCE(phone, '')=''
              AND owner_id GLOB '[A-Z][12][0-9][0-9][0-9]*'
            """
        ).fetchall()
        memo: dict[str, str] = {}
        for row in rows:
            owner_id = clean(row["owner_id"])
            if owner_id not in memo:
                memo[owner_id] = best_phone(active, owner_id)
            if memo[owner_id]:
                updates.append((memo[owner_id], int(row["rowid"])))
        if apply and updates:
            cache.executemany("UPDATE mobile_visit_address_assets SET phone=? WHERE rowid=?", updates)
            cache.execute("SELECT 1")
        if apply:
            dirty_assets = cache.execute(
                """
                SELECT rowid, phone
                FROM mobile_visit_address_assets
                WHERE COALESCE(phone, '') <> ''
                """
            ).fetchall()
            cleaned_asset_updates = [
                (display_phone_text(row["phone"]), int(row["rowid"]))
                for row in dirty_assets
                if display_phone_text(row["phone"]) != clean(row["phone"])
            ]
            if cleaned_asset_updates:
                cache.executemany("UPDATE mobile_visit_address_assets SET phone=? WHERE rowid=?", cleaned_asset_updates)
            cache.execute(
                """
                WITH best_asset_phone AS (
                    SELECT address_key, MIN(phone) AS phone
                    FROM mobile_visit_address_assets
                    WHERE COALESCE(phone, '') <> ''
                    GROUP BY address_key
                )
                UPDATE mobile_visit_points
                SET phone = COALESCE(NULLIF(phone, ''), (
                    SELECT phone FROM best_asset_phone
                    WHERE best_asset_phone.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')
                ))
                WHERE point_id LIKE 'master_addr_%'
                  AND COALESCE(phone, '')=''
                  AND EXISTS (
                    SELECT 1 FROM best_asset_phone
                    WHERE best_asset_phone.address_key = REPLACE(mobile_visit_points.point_id, 'master_addr_', '')
                  )
                """
            )
            point_updates = cache.execute("SELECT changes()").fetchone()[0]
            dirty_points = cache.execute(
                """
                SELECT rowid, phone
                FROM mobile_visit_points
                WHERE COALESCE(phone, '') <> ''
                """
            ).fetchall()
            cleaned_point_updates = [
                (display_phone_text(row["phone"]), int(row["rowid"]))
                for row in dirty_points
                if display_phone_text(row["phone"]) != clean(row["phone"])
            ]
            if cleaned_point_updates:
                cache.executemany("UPDATE mobile_visit_points SET phone=? WHERE rowid=?", cleaned_point_updates)
                point_updates += len(cleaned_point_updates)
            cache.commit()
        remaining_assets = cache.execute(
            """
            SELECT COUNT(*) FROM mobile_visit_address_assets
            WHERE COALESCE(phone, '')='' AND owner_id GLOB '[A-Z][12][0-9][0-9][0-9]*'
            """
        ).fetchone()[0]
        remaining_points = cache.execute(
            """
            SELECT COUNT(*) FROM mobile_visit_points
            WHERE COALESCE(phone, '')='' AND owner_id GLOB '[A-Z][12][0-9][0-9][0-9]*'
            """
        ).fetchone()[0]
    return {
        "apply": apply,
        "asset_updates": len(updates),
        "point_updates": point_updates,
        "remaining_assets_blank_phone_full_id": remaining_assets,
        "remaining_points_blank_phone_full_id": remaining_points,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(repair(args.apply))


if __name__ == "__main__":
    main()
