#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Buyer lead utility for Layer 3 land_intel.db.

This tool stores market-side buyer sources such as auction winners, developer
association members, commercial real estate contacts, and manually verified
buyer demand. It never writes to land_master.db.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "db" / "land_intel.db"

FIELDS = [
    "lead_name", "lead_type", "tier", "source_type", "source_name", "source_url",
    "contact_name", "phone", "email", "website", "city", "district",
    "preferred_land_type", "budget_min_wan", "budget_max_wan",
    "area_min_ping", "area_max_ping", "confidence", "last_seen", "note",
]


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def _ensure_schema(con: sqlite3.Connection):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "buyer_leads" not in tables:
        raise SystemExit("buyer_leads table 不存在，請先執行：python3 scripts/migration_buyer_leads.py --apply")


def _clean(row: dict) -> dict:
    cleaned = {field: (row.get(field) or "").strip() for field in FIELDS}
    cleaned["lead_type"] = cleaned["lead_type"] or "unknown"
    cleaned["tier"] = (cleaned["tier"] or "C").upper()
    cleaned["source_type"] = cleaned["source_type"] or "manual"
    cleaned["confidence"] = int(float(cleaned["confidence"] or 50))
    for field in ("budget_min_wan", "budget_max_wan", "area_min_ping", "area_max_ping"):
        cleaned[field] = float(cleaned[field]) if cleaned[field] else None
    cleaned["last_seen"] = cleaned["last_seen"] or datetime.now().date().isoformat()
    if not cleaned["lead_name"]:
        raise ValueError("lead_name 不可空白")
    return cleaned


def upsert_lead(con: sqlite3.Connection, row: dict) -> int:
    data = _clean(row)
    columns = ", ".join(FIELDS)
    placeholders = ", ".join("?" for _ in FIELDS)
    updates = ", ".join(
        f"{field}=excluded.{field}" for field in FIELDS if field != "lead_name"
    )
    sql = f"""
        INSERT INTO buyer_leads ({columns}, updated_at)
        VALUES ({placeholders}, datetime('now'))
        ON CONFLICT(lead_name, source_type, source_name) DO UPDATE SET
            {updates},
            updated_at=datetime('now')
    """
    con.execute(sql, [data[field] for field in FIELDS])
    rowid = con.execute(
        "SELECT id FROM buyer_leads WHERE lead_name=? AND source_type=? AND source_name=?",
        (data["lead_name"], data["source_type"], data["source_name"]),
    ).fetchone()["id"]
    return int(rowid)


def import_csv(path: Path, apply: bool):
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    print(f"CSV: {path}")
    print(f"rows: {len(rows)}")
    if not apply:
        print("[dry-run] 不寫入 DB")
        for row in rows[:5]:
            print(_clean(row))
        return

    con = _connect()
    try:
        _ensure_schema(con)
        con.execute("BEGIN")
        count = 0
        for row in rows:
            upsert_lead(con, row)
            count += 1
        con.commit()
        print(f"upserted: {count}")
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def add_one(args):
    row = {field: getattr(args, field) for field in FIELDS}
    if not args.apply:
        print("[dry-run] 不寫入 DB")
        print(_clean(row))
        return
    con = _connect()
    try:
        _ensure_schema(con)
        lead_id = upsert_lead(con, row)
        con.commit()
        print(f"buyer_lead_id: {lead_id}")
    finally:
        con.close()


def list_leads(args):
    con = _connect()
    try:
        _ensure_schema(con)
        where = []
        params = []
        if args.city:
            where.append("city LIKE ?")
            params.append(f"%{args.city}%")
        if args.district:
            where.append("district LIKE ?")
            params.append(f"%{args.district}%")
        if args.source_type:
            where.append("source_type=?")
            params.append(args.source_type)
        if args.tier:
            where.append("tier=?")
            params.append(args.tier.upper())
        sql = """
            SELECT id, lead_name, lead_type, tier, source_type, source_name,
                   city, district, preferred_land_type, confidence, last_seen, phone, note
            FROM buyer_leads
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY tier, confidence DESC, updated_at DESC LIMIT ?"
        params.append(args.limit)
        for r in con.execute(sql, params):
            print(
                f"{r['id']:>4} [{r['tier']}] {r['lead_name']}｜{r['lead_type']}｜"
                f"{r['city'] or ''}{r['district'] or ''}｜{r['preferred_land_type'] or ''}｜"
                f"{r['source_type']}:{r['source_name'] or ''}｜信心 {r['confidence']}｜{r['phone'] or ''}｜{r['note'] or ''}"
            )
    finally:
        con.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 3 買方來源池工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_import = sub.add_parser("import-csv", help="從 CSV 匯入 buyer_leads")
    p_import.add_argument("csv_path")
    p_import.add_argument("--apply", action="store_true")

    p_add = sub.add_parser("add", help="新增或更新單一買方來源")
    for field in FIELDS:
        p_add.add_argument(f"--{field.replace('_', '-')}", dest=field, default="")
    p_add.add_argument("--apply", action="store_true")

    p_list = sub.add_parser("list", help="列出買方來源")
    p_list.add_argument("--city")
    p_list.add_argument("--district")
    p_list.add_argument("--source-type")
    p_list.add_argument("--tier")
    p_list.add_argument("--limit", type=int, default=30)

    args = parser.parse_args()
    if args.cmd == "import-csv":
        import_csv(Path(args.csv_path), apply=args.apply)
    elif args.cmd == "add":
        add_one(args)
    elif args.cmd == "list":
        list_leads(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
