#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Collect non-strict identity candidates for manual review.

First scope:
- land master surname + compact masked/full ID matches HousePro candidate
- master address and HousePro address share city + district + doorplate
- strongest road/lane token does not match, so it is not strict auto-enrichment

These rows are clues only. With --apply they are inserted into
land_master_identity_candidates, not land_master and not land_master_enrichment.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from strict_master_housepro_identity_match import (
    COMPACT_MASK,
    FULL_ID,
    HOUSEPRO_ADDRESS_SEARCH_DB,
    HOUSEPRO_DB,
    HOUSEPRO_IDENTITY_SEARCH_DB,
    LAND_MASTER_DB,
    OUTPUT_DIR,
    SOURCE as STRICT_SOURCE,
    admin_tokens,
    compact_id_for_master,
    compact_text,
    doorplate,
    fetch_master_rows,
    normalized_full_id,
    road_tokens,
    surname,
)


SOURCE = "sql_identity_candidate_review"


def land_table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM land.sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone())


def phone_rank(kind: str, value: str) -> tuple[int, str]:
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if kind == "mobile" or digits.startswith("09"):
        return (0, value)
    if kind == "phone":
        return (1, value)
    return (2, value)


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def require_schema(conn: sqlite3.Connection) -> None:
    exists = conn.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type='table' AND name='land_master_identity_candidates'
        """
    ).fetchone()
    if not exists:
        raise RuntimeError("缺少 land_master_identity_candidates；請先跑 migration_land_master_identity_candidates.py --apply")


def existing_raw_full_conflict(master_old_full: str, candidate_id: str) -> bool:
    old = normalized_full_id(master_old_full)
    return bool(old and old != candidate_id)


def fetch_candidate_phone_map(id_nos: list[str]) -> dict[str, tuple[str, str]]:
    ids = [id_no for id_no in dict.fromkeys(id_nos) if id_no]
    if not ids:
        return {}
    result: dict[str, tuple[str, str]] = {}
    with connect_ro(HOUSEPRO_DB) as hp:
        for start in range(0, len(ids), 900):
            chunk = ids[start:start + 900]
            ph = ",".join("?" for _ in chunk)
            rows = hp.execute(
                f"""
                SELECT id_no, kind, value
                FROM active_contact_methods
                WHERE id_no IN ({ph})
                  AND kind IN ('mobile', 'phone')
                  AND value IS NOT NULL
                  AND TRIM(value) <> ''
                """,
                tuple(chunk),
            ).fetchall()
            grouped: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                grouped.setdefault(row["id_no"], []).append(row)
            for id_no, values in grouped.items():
                best = sorted(values, key=lambda r: phone_rank(r["kind"], r["value"]))[0]
                result[id_no] = (best["value"], best["kind"])
    return result


def collect_candidates(scan_limit: int, hit_limit: int) -> list[dict[str, object]]:
    with connect_ro(LAND_MASTER_DB) as lm:
        masters = fetch_master_rows(lm, [], scan_limit)

    temp = sqlite3.connect(":memory:")
    temp.row_factory = sqlite3.Row
    try:
        temp.execute("ATTACH DATABASE ? AS land", (str(LAND_MASTER_DB),))
        temp.execute("ATTACH DATABASE ? AS ident", (str(HOUSEPRO_IDENTITY_SEARCH_DB),))
        temp.execute("ATTACH DATABASE ? AS addr", (str(HOUSEPRO_ADDRESS_SEARCH_DB),))
        temp.executescript(
            """
            CREATE TEMP TABLE master_probe (
                land_master_id INTEGER PRIMARY KEY,
                compact_id TEXT NOT NULL,
                surname TEXT NOT NULL,
                addr_city TEXT NOT NULL,
                addr_district TEXT NOT NULL,
                doorplate TEXT NOT NULL,
                road1 TEXT,
                road2 TEXT,
                road3 TEXT,
                owner_name TEXT,
                owner_id_masked TEXT,
                old_owner_id_full TEXT,
                city TEXT,
                district TEXT,
                section_raw TEXT,
                sub_section TEXT,
                land_no_raw TEXT,
                master_address TEXT
            );
            CREATE INDEX idx_master_probe_review
                ON master_probe(compact_id, surname, addr_city, addr_district, doorplate);
            """
        )
        probe_rows = []
        for master in masters:
            old_full = normalized_full_id(master["owner_id_full"])
            compact = compact_id_for_master(master)
            s = surname(master["owner_name"])
            a_city, a_dist = admin_tokens(master["address"])
            door = doorplate(master["address"])
            roads = road_tokens(master["address"])[:3]
            if old_full:
                continue
            if not (compact and COMPACT_MASK.match(compact) and s and a_city and a_dist and door and roads):
                continue
            probe_rows.append(
                (
                    master["id"],
                    compact,
                    s,
                    a_city,
                    a_dist,
                    door,
                    roads[0] if len(roads) > 0 else "",
                    roads[1] if len(roads) > 1 else "",
                    roads[2] if len(roads) > 2 else "",
                    master["owner_name"] or "",
                    master["owner_id_masked"] or "",
                    master["owner_id_full"] or "",
                    master["city"] or "",
                    master["district"] or "",
                    master["section_raw"] or "",
                    master["sub_section"] or "",
                    master["land_no_raw"] or "",
                    master["address"] or "",
                )
            )
        temp.executemany(
            """
            INSERT INTO master_probe (
                land_master_id, compact_id, surname, addr_city, addr_district, doorplate,
                road1, road2, road3, owner_name, owner_id_masked, old_owner_id_full,
                city, district, section_raw, sub_section, land_no_raw, master_address
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            probe_rows,
        )
        rows: list[sqlite3.Row] = []
        for probe in temp.execute("SELECT * FROM master_probe ORDER BY land_master_id"):
            remaining = hit_limit - len(rows)
            if remaining <= 0:
                break
            seen_ids = set()
            candidates = temp.execute(
                """
                SELECT
                    ? AS land_master_id,
                    ? AS owner_name,
                    ? AS owner_id_masked,
                    ? AS old_owner_id_full,
                    ? AS city,
                    ? AS district,
                    ? AS section_raw,
                    ? AS sub_section,
                    ? AS land_no_raw,
                    ? AS master_address,
                    ? AS road1,
                    i.id_no AS candidate_id_full,
                    i.name AS candidate_name,
                    i.best_source_tier,
                    i.source_count,
                    a.address AS candidate_address,
                    'same_admin_doorplate_road_miss' AS match_level
                FROM addr.address_search AS a INDEXED BY idx_address_search_key_id
                JOIN ident.identity_search AS i INDEXED BY idx_identity_search_id_compact_surname
                  ON i.id_no = a.id_no
                 AND i.compact_id = ?
                 AND i.surname = ?
                WHERE a.city = ?
                  AND a.district = ?
                  AND a.doorplate = ?
                  AND ? <> ''
                  AND instr(a.address_norm, ?) = 0
                  AND i.id_no GLOB '[A-Z][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
                  AND NOT EXISTS (
                    SELECT 1
                    FROM land.land_master_enrichment e
                    WHERE e.land_master_id = ?
                      AND e.source = ?
                      AND e.candidate_id_full = i.id_no
                      AND e.status = 'active'
                  )
                  AND NOT EXISTS (
                    SELECT 1
                    FROM land.land_master_identity_candidates c
                    WHERE c.land_master_id = ?
                      AND c.source = ?
                      AND c.candidate_id_full = i.id_no
                      AND c.match_level = 'same_admin_doorplate_road_miss'
                      AND c.status = 'active'
                  )
                ORDER BY i.best_source_tier, i.source_count DESC, i.id_no
                LIMIT 20
                """,
                (
                    probe["land_master_id"],
                    probe["owner_name"],
                    probe["owner_id_masked"],
                    probe["old_owner_id_full"],
                    probe["city"],
                    probe["district"],
                    probe["section_raw"],
                    probe["sub_section"],
                    probe["land_no_raw"],
                    probe["master_address"],
                    probe["road1"],
                    probe["compact_id"],
                    probe["surname"],
                    probe["addr_city"],
                    probe["addr_district"],
                    probe["doorplate"],
                    probe["road1"],
                    probe["road1"],
                    probe["land_master_id"],
                    STRICT_SOURCE,
                    probe["land_master_id"],
                    SOURCE,
                ),
            ).fetchall()
            for candidate in candidates:
                if candidate["candidate_id_full"] in seen_ids:
                    continue
                seen_ids.add(candidate["candidate_id_full"])
                rows.append(candidate)
                if len(rows) >= hit_limit:
                    break
        phone_map = fetch_candidate_phone_map([row["candidate_id_full"] for row in rows])
        items: list[dict[str, object]] = []
        for row in rows:
            if existing_raw_full_conflict(row["old_owner_id_full"] or "", row["candidate_id_full"]):
                continue
            candidate_phone, candidate_phone_kind = phone_map.get(row["candidate_id_full"], ("", ""))
            score = 55
            evidence_note = (
                "候選待確認：姓氏+五碼相符，同縣市區+同門牌，但主清冊最完整路/巷/弄 token "
                f"({row['road1']}) 未命中候選地址；不可自動補強，需人工或親屬/官方驗證。"
            )
            items.append(
                {
                    "land_master_id": row["land_master_id"],
                    "owner_name": row["owner_name"] or "",
                    "owner_id_masked": row["owner_id_masked"] or row["old_owner_id_full"] or "",
                    "old_owner_id_full": row["old_owner_id_full"] or "",
                    "candidate_id_full": row["candidate_id_full"],
                    "candidate_name": row["candidate_name"] or "",
                    "candidate_phone": candidate_phone,
                    "candidate_phone_kind": candidate_phone_kind,
                    "city": row["city"] or "",
                    "district": row["district"] or "",
                    "section_raw": row["section_raw"] or "",
                    "sub_section": row["sub_section"] or "",
                    "land_no_raw": row["land_no_raw"] or "",
                    "master_address": row["master_address"] or "",
                    "candidate_address": row["candidate_address"] or "",
                    "match_level": row["match_level"],
                    "score": score,
                    "evidence_note": evidence_note,
                }
            )
        return items
    finally:
        temp.close()


def export_report(items: list[dict[str, object]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"身份候選待確認_{batch_id}.csv"
    headers = [
        "land_master_id",
        "owner_name",
        "owner_id_masked",
        "old_owner_id_full",
        "candidate_id_full",
        "candidate_name",
        "candidate_phone",
        "candidate_phone_kind",
        "city",
        "district",
        "section_raw",
        "sub_section",
        "land_no_raw",
        "master_address",
        "candidate_address",
        "match_level",
        "score",
        "evidence_note",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(items)
    return path


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_identity_candidates_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def apply_candidates(items: list[dict[str, object]], batch_id: str) -> int:
    conn = sqlite3.connect(str(LAND_MASTER_DB), timeout=20)
    try:
        require_schema(conn)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        inserted = 0
        for item in items:
            evidence = dict(item)
            evidence["batch_id"] = batch_id
            try:
                conn.execute(
                    """
                    INSERT INTO land_master_identity_candidates (
                        land_master_id, source, confidence, status, review_status,
                        candidate_name, candidate_id_full, candidate_phone, candidate_phone_kind,
                        candidate_address,
                        match_level, score, evidence_json, evidence_note,
                        batch_id, created_at, updated_at
                    ) VALUES (?, ?, 'candidate', 'active', 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["land_master_id"],
                        SOURCE,
                        item["candidate_name"],
                        item["candidate_id_full"],
                        item.get("candidate_phone") or "",
                        item.get("candidate_phone_kind") or "",
                        item["candidate_address"],
                        item["match_level"],
                        item["score"],
                        json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                        item["evidence_note"],
                        batch_id,
                        now,
                        now,
                    ),
                )
                inserted += 1
            except sqlite3.IntegrityError:
                continue
        conn.commit()
        return inserted
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect identity candidates for manual review")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--scan-limit", type=int, default=80000)
    parser.add_argument("--apply", action="store_true", help="insert into land_master_identity_candidates")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    batch_id = f"identity_candidate_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    items = collect_candidates(args.scan_limit, args.limit)
    report = export_report(items, batch_id)
    print("身份候選待確認")
    print(f"報告：{report}")
    print(f"候選筆數：{len(items)}")
    if not args.apply:
        print("dry-run：未寫入 land_master_identity_candidates")
        return
    backup = backup_db(batch_id)
    inserted = apply_candidates(items, batch_id)
    print(f"備份：{backup}")
    print(f"實際寫入 land_master_identity_candidates：{inserted}")
    print("未改 land_master raw；未寫 land_master_enrichment；不影響 /地主 顯示")


if __name__ == "__main__":
    main()
