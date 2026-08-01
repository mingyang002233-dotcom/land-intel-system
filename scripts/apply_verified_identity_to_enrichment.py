#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Promote manually/officially verified full IDs into land_master_enrichment.

Input source is public_land_identity_verifications, usually imported from a
human Excel workorder. This does not write raw land_master fields. After a full
ID is confirmed, HousePro active v2 is queried by the full ID to fill contact
operation fields. Raw/transcript address remains primary; HousePro address is
stored as enriched_secondary_address.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from backfill_enrichment_contacts import choose_contacts


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
HOUSEPRO_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
OUTPUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
SOURCE = "official_identity_verified_enrichment"
FULL_ID = re.compile(r"^[A-Z][12]\d{8}$")
CONFIRMED = {"確認本人", "命中"}


def connect(path: Path, ro: bool = False) -> sqlite3.Connection:
    if ro:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    else:
        conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def require_schema(conn: sqlite3.Connection) -> None:
    for table in ("public_land_identity_verifications", "land_master_enrichment"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            raise RuntimeError(f"missing table: {table}")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(land_master_enrichment)")}
    missing = {
        "enriched_mobile",
        "enriched_landline",
        "enriched_company_phone",
        "enriched_secondary_address",
        "enriched_contact_note",
    } - columns
    if missing:
        raise RuntimeError(f"missing enrichment contact columns: {sorted(missing)}")


def mask_matches(masked: str | None, full_id: str) -> bool:
    masked = (masked or "").strip().upper().replace("＊", "*")
    full_id = (full_id or "").strip().upper()
    if not masked:
        return True
    if len(masked) == 5:
        return full_id[:4] == masked[:4] and full_id[-1] == masked[-1]
    if "*" in masked and len(masked) == len(full_id):
        return all(m == "*" or m == f for m, f in zip(masked, full_id))
    return True


def fetch_verified(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    sql = """
        SELECT
            v.verification_id,
            v.land_master_id,
            UPPER(TRIM(v.candidate_id_no)) AS candidate_id_no,
            v.candidate_name,
            v.official_status,
            v.verified_at,
            v.verified_by,
            v.evidence_note,
            v.source_workorder,
            lm.owner_name,
            lm.owner_id_masked,
            lm.owner_id_full,
            lm.address AS master_address
        FROM public_land_identity_verifications v
        JOIN land_master lm ON lm.id = v.land_master_id
        WHERE v.official_status IN ('確認本人', '命中')
        ORDER BY v.updated_at DESC, v.verification_id DESC
    """
    if limit:
        sql += " LIMIT ?"
        return conn.execute(sql, (limit,)).fetchall()
    return conn.execute(sql).fetchall()


def fetch_housepro_by_id(hp: sqlite3.Connection, id_no: str) -> tuple[sqlite3.Row | None, dict[str, str]]:
    person = hp.execute(
        """
        SELECT id_no, name, name_norm, birthday, best_source_tier, confidence, source_group, source_count
        FROM active_people
        WHERE id_no = ?
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT 1
        """,
        (id_no,),
    ).fetchone()
    contacts = hp.execute(
        """
        SELECT id_no, kind, value, quality_note, source_tier, contact_method_id
        FROM active_contact_methods
        WHERE id_no = ?
          AND kind IN ('mobile', 'phone', 'address')
          AND value IS NOT NULL
          AND TRIM(value) <> ''
        ORDER BY CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
                 source_tier,
                 contact_method_id
        """,
        (id_no,),
    ).fetchall()
    return person, choose_contacts(contacts)


def classify(rows: list[sqlite3.Row], hp: sqlite3.Connection) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    seen_lm: dict[int, set[str]] = {}
    for row in rows:
        lm_id = int(row["land_master_id"])
        full_id = row["candidate_id_no"] or ""
        seen_lm.setdefault(lm_id, set()).add(full_id)
    conflicts = {lm_id for lm_id, ids in seen_lm.items() if len(ids) > 1}

    for row in rows:
        lm_id = int(row["land_master_id"])
        full_id = row["candidate_id_no"] or ""
        old_full = (row["owner_id_full"] or "").strip().upper()
        action = "insert_or_update_enrichment"
        reason = "官方/人工確認本人，寫入補強層並查 HousePro 聯絡欄位"
        if lm_id in conflicts:
            action = "skip_conflict"
            reason = "同一 land_master_id 有多個確認本人身分證"
        elif not FULL_ID.match(full_id):
            action = "skip_invalid_id"
            reason = "candidate_id_no 不是完整自然人身分證"
        elif old_full and old_full != full_id:
            action = "skip_raw_conflict"
            reason = f"raw 主清冊已有不同完整身分證：{old_full}"
        elif not mask_matches(row["owner_id_masked"], full_id):
            action = "skip_mask_conflict"
            reason = f"候選身分證與遮罩不符：{row['owner_id_masked'] or ''}"

        person = None
        contacts: dict[str, str] = {}
        if action == "insert_or_update_enrichment":
            person, contacts = fetch_housepro_by_id(hp, full_id)
        out.append(
            {
                "action": action,
                "reason": reason,
                "verification_id": row["verification_id"],
                "land_master_id": lm_id,
                "owner_name": row["owner_name"] or "",
                "owner_id_masked": row["owner_id_masked"] or "",
                "old_owner_id_full": old_full,
                "candidate_id_full": full_id,
                "candidate_name": row["candidate_name"] or (person["name"] if person else ""),
                "housepro_name": person["name"] if person else "",
                "housepro_tier": person["best_source_tier"] if person else "",
                "master_address": row["master_address"] or "",
                "verified_at": row["verified_at"] or "",
                "verified_by": row["verified_by"] or "",
                "source_workorder": row["source_workorder"] or "",
                "evidence_note": row["evidence_note"] or "",
                **contacts,
            }
        )
    return out


def export_report(changes: list[dict[str, object]], batch_id: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"官方確認身分補強層_{batch_id}.csv"
    headers = [
        "action",
        "reason",
        "verification_id",
        "land_master_id",
        "owner_name",
        "owner_id_masked",
        "old_owner_id_full",
        "candidate_id_full",
        "candidate_name",
        "housepro_name",
        "housepro_tier",
        "enriched_phone",
        "enriched_mobile",
        "enriched_landline",
        "enriched_company_phone",
        "enriched_secondary_address",
        "enriched_contact_note",
        "master_address",
        "verified_at",
        "verified_by",
        "source_workorder",
        "evidence_note",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(changes)
    return path


def backup_db(batch_id: str) -> Path:
    backup = LAND_MASTER_DB.with_name(f"land_master_backup_verified_enrichment_{batch_id}.db")
    shutil.copy2(LAND_MASTER_DB, backup)
    return backup


def apply_changes(conn: sqlite3.Connection, changes: list[dict[str, object]], batch_id: str) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    written = 0
    for change in changes:
        if change["action"] != "insert_or_update_enrichment":
            continue
        existing = conn.execute(
            """
            SELECT enrichment_id
            FROM land_master_enrichment
            WHERE land_master_id = ?
              AND candidate_id_full = ?
              AND status = 'active'
            ORDER BY enrichment_id DESC
            LIMIT 1
            """,
            (change["land_master_id"], change["candidate_id_full"]),
        ).fetchone()
        evidence = {
            "verification_id": change["verification_id"],
            "verified_at": change["verified_at"],
            "verified_by": change["verified_by"],
            "source_workorder": change["source_workorder"],
            "master_address_kept_primary": change["master_address"],
            "housepro_secondary_address": change.get("enriched_secondary_address") or "",
            "batch_id": batch_id,
        }
        note = (
            f"官方/人工確認身分證：{change['candidate_id_full']}；"
            "HousePro 地址僅作第二地址，主地址仍以電傳/主清冊為準；"
            f"批次={batch_id}"
        )
        params = (
            SOURCE,
            "official",
            change["candidate_name"] or change["housepro_name"] or change["owner_name"],
            change["candidate_id_full"],
            change.get("enriched_phone") or "",
            change.get("enriched_secondary_address") or "",
            change["candidate_name"] or change["housepro_name"] or "",
            change["candidate_id_full"],
            change.get("enriched_phone") or "",
            change.get("enriched_mobile") or "",
            change.get("enriched_landline") or "",
            change.get("enriched_company_phone") or "",
            change.get("enriched_secondary_address") or "",
            change.get("enriched_contact_note") or "官方/人工確認後查 HousePro 聯絡欄位",
            json.dumps(evidence, ensure_ascii=False, sort_keys=True),
            note,
            "verified",
            batch_id,
            now,
            now,
        )
        if existing:
            conn.execute(
                """
                UPDATE land_master_enrichment
                SET source = ?,
                    confidence = ?,
                    enriched_name = COALESCE(NULLIF(enriched_name, ''), ?),
                    enriched_id_full = COALESCE(NULLIF(enriched_id_full, ''), ?),
                    enriched_phone = COALESCE(NULLIF(enriched_phone, ''), ?),
                    enriched_address = COALESCE(NULLIF(enriched_address, ''), ?),
                    candidate_name = COALESCE(NULLIF(candidate_name, ''), ?),
                    candidate_id_full = COALESCE(NULLIF(candidate_id_full, ''), ?),
                    candidate_phone = COALESCE(NULLIF(candidate_phone, ''), ?),
                    enriched_mobile = COALESCE(NULLIF(enriched_mobile, ''), ?),
                    enriched_landline = COALESCE(NULLIF(enriched_landline, ''), ?),
                    enriched_company_phone = COALESCE(NULLIF(enriched_company_phone, ''), ?),
                    enriched_secondary_address = COALESCE(NULLIF(enriched_secondary_address, ''), ?),
                    enriched_contact_note = COALESCE(NULLIF(enriched_contact_note, ''), ?),
                    evidence_json = ?,
                    evidence_note = ?,
                    review_status = ?,
                    batch_id = ?,
                    updated_at = ?
                WHERE enrichment_id = ?
                """,
                (*params[:-1], existing["enrichment_id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO land_master_enrichment (
                    land_master_id, source, confidence, status,
                    enriched_name, enriched_id_full, enriched_phone, enriched_address,
                    candidate_name, candidate_id_full, candidate_phone,
                    enriched_mobile, enriched_landline, enriched_company_phone,
                    enriched_secondary_address, enriched_contact_note,
                    evidence_json, evidence_note, review_status, batch_id, created_at, updated_at
                ) VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (change["land_master_id"], *params),
            )
        written += 1
    conn.commit()
    return written


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Promote official identity verification rows into enrichment")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    batch_id = f"verified_enrichment_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    with connect(LAND_MASTER_DB) as lm:
        require_schema(lm)
        rows = fetch_verified(lm, args.limit)
    with connect(HOUSEPRO_DB, ro=True) as hp:
        changes = classify(rows, hp)
    report = export_report(changes, batch_id)
    counts: dict[str, int] = {}
    for change in changes:
        counts[str(change["action"])] = counts.get(str(change["action"]), 0) + 1
    print("官方/人工確認身分補強層")
    print(f"verified_rows={len(rows)} actions={counts}")
    print(f"report={report}")
    if not args.apply:
        print("dry-run：未寫入 land_master_enrichment")
        return
    backup = backup_db(batch_id)
    with connect(LAND_MASTER_DB) as lm:
        require_schema(lm)
        written = apply_changes(lm, changes, batch_id)
    print(f"backup={backup}")
    print(f"written={written}")
    print("未改 raw land_master；HousePro 地址只作第二地址")


if __name__ == "__main__":
    main()
