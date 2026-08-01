#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build or dry-run HousePro active v2 query DB.

v2 keeps one row per person id, but preserves every phone/mobile/address as
separate contact-method rows. It reads housepro_sync.db only and never writes
land_master.db or Telegram routing.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DB = PROJECT_ROOT / "database" / "housepro_sync.db"
TARGET_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"

CORE_RELATIONS = [
    "父", "母", "夫", "妻",
    "子", "女",
    "長子", "次子", "三子", "參子", "肆子", "四子",
    "長女", "次女", "三女", "參女", "肆女", "四女",
]

EXTENDED_RELATIONS = [
    "媳", "長媳", "次媳", "女婿",
    "戶長", "家屬",
]


def quote_uri(path: Path) -> str:
    return f"file:{path}?mode=ro"


def connect_source() -> sqlite3.Connection:
    if not SOURCE_DB.exists():
        raise SystemExit(f"[ERROR] source DB not found: {SOURCE_DB}")
    conn = sqlite3.connect(quote_uri(SOURCE_DB), uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def relations(scope: str) -> list[str]:
    if scope == "core":
        return CORE_RELATIONS
    if scope == "core_extended":
        return CORE_RELATIONS + EXTENDED_RELATIONS
    raise ValueError(f"unknown relationship scope: {scope}")


def placeholders(items: list[str]) -> str:
    return ",".join(["?"] * len(items))


def count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0] if row else 0)


def b_name_phone_where(prefix: str = "") -> str:
    p = f"{prefix}." if prefix else ""
    return """
        {p}quality_level = 'B'
        AND {p}missing_fields = 'address'
        AND {p}name_norm IS NOT NULL AND {p}name_norm <> ''
        AND {p}name_norm GLOB '*[一-龥]*'
        AND {p}id_no IS NOT NULL AND {p}id_no <> ''
        AND (
              ({p}phone_main IS NOT NULL AND {p}phone_main <> '')
           OR ({p}mobile_main IS NOT NULL AND {p}mobile_main <> '')
        )
    """.format(p=p)


def dry_run(scope: str) -> dict[str, int | str]:
    rels = relations(scope)
    ph = placeholders(rels)
    with connect_source() as conn:
        result: dict[str, int | str] = {
            "source_db": str(SOURCE_DB),
            "target_db": str(TARGET_DB),
            "relationship_scope": scope,
        }
        result["a_people"] = count(
            conn,
            """
            SELECT COUNT(*)
            FROM person_index
            WHERE value_tier = 'A'
              AND confidence = 'high'
              AND name_norm IS NOT NULL AND name_norm <> ''
              AND id_no IS NOT NULL AND id_no <> ''
              AND (
                    (phone_main IS NOT NULL AND phone_main <> '')
                 OR (mobile_main IS NOT NULL AND mobile_main <> '')
                 OR (address_main IS NOT NULL AND address_main <> '')
              )
            """,
        )
        result["b_name_phone_people"] = count(
            conn,
            f"SELECT COUNT(*) FROM person_candidates WHERE {b_name_phone_where()}",
        )
        result["b_overlap_a"] = count(
            conn,
            f"""
            SELECT COUNT(*)
            FROM person_candidates pc
            JOIN person_index pi ON pi.id_no = pc.id_no
            WHERE {b_name_phone_where('pc')}
            """,
        )
        result["relationship_edges"] = count(
            conn,
            f"""
            SELECT COUNT(*)
            FROM relationships
            WHERE relation_type IN ({ph})
              AND related_name IS NOT NULL AND related_name <> ''
            """,
            tuple(rels),
        )
        result["excluded_c"] = count(conn, "SELECT COUNT(*) FROM person_candidates WHERE quality_level = 'C'")
        result["excluded_b_no_phone"] = count(
            conn,
            "SELECT COUNT(*) FROM person_candidates WHERE quality_level = 'B' AND missing_fields <> 'address'",
        )
    return result


def print_dry_run(result: dict[str, int | str]) -> None:
    b_unique = int(result["b_name_phone_people"]) - int(result["b_overlap_a"])
    print("HousePro active v2 dry-run")
    print("=" * 34)
    print(f"source_db: {result['source_db']}")
    print(f"target_db: {result['target_db']}")
    print(f"relationship_scope: {result['relationship_scope']}")
    print()
    print("Will include:")
    print(f"- A people with usable contact/address: {int(result['a_people']):,}")
    print(f"- B people with name + id + phone, missing address: {int(result['b_name_phone_people']):,}")
    print(f"- B overlap with A by id_no: {int(result['b_overlap_a']):,}")
    print(f"- Estimated unique people: {int(result['a_people']) + b_unique:,}")
    print(f"- Relationship edges: {int(result['relationship_edges']):,}")
    print()
    print("Will preserve:")
    print("- One active_people row per id_no")
    print("- Multiple phone/mobile/address values in active_contact_methods")
    print()
    print("Will exclude from v2 first pass:")
    print(f"- C candidates: {int(result['excluded_c']):,}")
    print(f"- B candidates without phone: {int(result['excluded_b_no_phone']):,}")
    print()
    print("Safety:")
    print("- land_master.db: not read or written")
    print("- Telegram / Unified Query: not modified")
    print("- housepro_sync.db: read-only")


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE active_people (
            person_key INTEGER PRIMARY KEY AUTOINCREMENT,
            id_no TEXT NOT NULL UNIQUE,
            id_masked TEXT,
            name TEXT,
            name_norm TEXT,
            birthday TEXT,
            person_type TEXT DEFAULT 'natural',
            best_source_tier TEXT NOT NULL,
            confidence TEXT,
            source_group TEXT,
            source_count INTEGER DEFAULT 1,
            included_rule TEXT NOT NULL,
            created_at TEXT
        );

        CREATE TABLE active_contact_methods (
            contact_method_id INTEGER PRIMARY KEY AUTOINCREMENT,
            id_no TEXT NOT NULL,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            normalized_value TEXT,
            source_tier TEXT NOT NULL,
            source_table TEXT NOT NULL,
            source_pk INTEGER,
            confidence TEXT,
            quality_note TEXT,
            created_at TEXT
        );

        CREATE TABLE active_relationship_edges (
            relation_id INTEGER PRIMARY KEY,
            person_id_no TEXT NOT NULL,
            related_id_no TEXT,
            related_name TEXT,
            relation_type TEXT,
            relation_scope TEXT,
            marital_status TEXT,
            confidence TEXT,
            source_table TEXT
        );

        CREATE TABLE active_relationship_contact_methods (
            row_id INTEGER PRIMARY KEY AUTOINCREMENT,
            edge_id INTEGER NOT NULL,
            person_id_no TEXT NOT NULL,
            relation_type TEXT,
            relation_scope TEXT,
            related_name TEXT,
            related_id_no TEXT,
            contact_method_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            quality_note TEXT,
            trace_note TEXT
        );

        CREATE TABLE active_meta (
            key TEXT PRIMARY KEY,
            value TEXT,
            created_at TEXT NOT NULL
        );
        """
    )


def quality_note_sql(value_expr: str, kind_expr: str) -> str:
    return f"""
        CASE
            WHEN {value_expr} IN ('0','00','000','0000','0000000000','#','##') THEN '疑似無效'
            WHEN instr({value_expr}, '_') > 0 THEN '疑似遮罩/缺碼'
            WHEN instr({value_expr}, '#') > 0 THEN '含分機/總機'
            WHEN {kind_expr} = 'mobile' AND {value_expr} NOT LIKE '09________' THEN '手機格式待確認'
            ELSE ''
        END
    """


def insert_contact_from_select(conn: sqlite3.Connection, select_sql: str, created_at: str) -> None:
    conn.execute(
        f"""
        INSERT INTO active_contact_methods (
            id_no, kind, value, normalized_value, source_tier, source_table,
            source_pk, confidence, quality_note, created_at
        )
        {select_sql}
        """,
        (created_at,),
    )


def build_active_db(scope: str, overwrite: bool = False) -> None:
    rels = relations(scope)
    if TARGET_DB.exists() and not overwrite:
        raise SystemExit(
            f"[ERROR] target exists: {TARGET_DB}\n"
            "Use --overwrite with --apply if you intentionally want to rebuild v2."
        )
    if TARGET_DB.exists():
        TARGET_DB.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(TARGET_DB) + suffix)
        if sidecar.exists():
            sidecar.unlink()

    TARGET_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(TARGET_DB), timeout=60, uri=True)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-200000")
        conn.execute("ATTACH DATABASE ? AS src", (quote_uri(SOURCE_DB),))
        create_schema(conn)
        now = datetime.now().isoformat(timespec="seconds")

        print("[1/8] inserting A active_people ...")
        conn.execute(
            """
            INSERT INTO active_people (
                id_no, id_masked, name, name_norm, birthday, person_type,
                best_source_tier, confidence, source_group, source_count,
                included_rule, created_at
            )
            SELECT
                id_no, id_masked, canonical_name, name_norm, birthday, person_type,
                'A', confidence, source_group, source_count,
                'A: name+id+usable contact/address', ?
            FROM src.person_index
            WHERE value_tier = 'A'
              AND confidence = 'high'
              AND name_norm IS NOT NULL AND name_norm <> ''
              AND id_no IS NOT NULL AND id_no <> ''
              AND (
                    (phone_main IS NOT NULL AND phone_main <> '')
                 OR (mobile_main IS NOT NULL AND mobile_main <> '')
                 OR (address_main IS NOT NULL AND address_main <> '')
              )
            """,
            (now,),
        )
        conn.commit()

        print("[2/8] inserting B name+phone active_people ...")
        conn.execute(
            f"""
            INSERT OR IGNORE INTO active_people (
                id_no, id_masked, name, name_norm, birthday, person_type,
                best_source_tier, confidence, source_group, source_count,
                included_rule, created_at
            )
            SELECT
                id_no, id_masked, canonical_name, name_norm, birthday, 'natural',
                'B', confidence, source_group, 1,
                'B: name+id+phone; missing address', ?
            FROM src.person_candidates
            WHERE {b_name_phone_where()}
            """,
            (now,),
        )
        conn.commit()

        print("[3/8] inserting A phone contact methods ...", flush=True)
        insert_contact_from_select(
            conn,
            f"""
            SELECT id_no, 'phone', phone, phone, 'A', 'owner_contacts',
                   contact_id, confidence, {quality_note_sql('phone', "'phone'")}, ?
            FROM src.owner_contacts
            WHERE id_no IS NOT NULL AND id_no <> ''
              AND phone IS NOT NULL AND phone <> ''
            """,
            now,
        )
        conn.commit()
        print("[3/8] inserting A mobile contact methods ...", flush=True)
        insert_contact_from_select(
            conn,
            f"""
            SELECT id_no, 'mobile', mobile, mobile, 'A', 'owner_contacts',
                   contact_id, confidence, {quality_note_sql('mobile', "'mobile'")}, ?
            FROM src.owner_contacts
            WHERE id_no IS NOT NULL AND id_no <> ''
              AND mobile IS NOT NULL AND mobile <> ''
            """,
            now,
        )
        conn.commit()
        print("[3/8] inserting A address contact methods ...", flush=True)
        insert_contact_from_select(
            conn,
            f"""
            SELECT id_no, 'address', address, address, 'A', 'owner_contacts',
                   contact_id, confidence, {quality_note_sql('address', "'address'")}, ?
            FROM src.owner_contacts
            WHERE id_no IS NOT NULL AND id_no <> ''
              AND address IS NOT NULL AND address <> ''
            """,
            now,
        )
        conn.commit()
        print("[3/8] inserting B phone contact methods ...", flush=True)
        insert_contact_from_select(
            conn,
            f"""
            SELECT id_no, 'phone', phone_main, phone_main, 'B', 'person_candidates',
                   cand_id, confidence, {quality_note_sql('phone_main', "'phone'")}, ?
            FROM src.person_candidates
            WHERE {b_name_phone_where()}
              AND phone_main IS NOT NULL AND phone_main <> ''
            """,
            now,
        )
        conn.commit()
        print("[3/8] inserting B mobile contact methods ...", flush=True)
        insert_contact_from_select(
            conn,
            f"""
            SELECT id_no, 'mobile', mobile_main, mobile_main, 'B', 'person_candidates',
                   cand_id, confidence, {quality_note_sql('mobile_main', "'mobile'")}, ?
            FROM src.person_candidates
            WHERE {b_name_phone_where()}
              AND mobile_main IS NOT NULL AND mobile_main <> ''
            """,
            now,
        )
        conn.commit()

        print("[4/8] indexing people/contact methods ...")
        conn.executescript(
            """
            CREATE INDEX idx_ap_name_norm ON active_people(name_norm);
            CREATE INDEX idx_ap_id_masked ON active_people(id_masked);
            CREATE INDEX idx_ap_tier ON active_people(best_source_tier);

            CREATE INDEX idx_acm_id_no ON active_contact_methods(id_no);
            CREATE INDEX idx_acm_kind_value ON active_contact_methods(kind, value);
            CREATE INDEX idx_acm_value ON active_contact_methods(value);
            CREATE INDEX idx_acm_tier ON active_contact_methods(source_tier);
            """
        )
        conn.commit()

        print("[5/8] inserting relationship edges ...")
        conn.execute("CREATE TEMP TABLE allowed_relation_type (relation_type TEXT PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO allowed_relation_type (relation_type) VALUES (?)",
            [(x,) for x in rels],
        )
        conn.execute(
            """
            INSERT INTO active_relationship_edges (
                relation_id, person_id_no, related_id_no, related_name,
                relation_type, relation_scope, marital_status, confidence, source_table
            )
            SELECT
                r.relation_id, r.person_id_no, r.related_id_no, r.related_name,
                r.relation_type,
                CASE
                    WHEN r.relation_type IN (
                        '父','母','夫','妻','子','女',
                        '長子','次子','三子','參子','肆子','四子',
                        '長女','次女','三女','參女','肆女','四女'
                    )
                    THEN 'core'
                    ELSE 'extended'
                END,
                r.marital_status, r.confidence, r.source_table
            FROM src.relationships r
            JOIN allowed_relation_type a ON a.relation_type = r.relation_type
            WHERE r.related_name IS NOT NULL AND r.related_name <> ''
            """
        )
        conn.commit()

        print("[6/8] inserting relationship contact methods ...")
        conn.execute(
            """
            INSERT INTO active_relationship_contact_methods (
                edge_id, person_id_no, relation_type, relation_scope,
                related_name, related_id_no, contact_method_id, kind, value,
                quality_note, trace_note
            )
            SELECT
                e.relation_id, e.person_id_no, e.relation_type, e.relation_scope,
                e.related_name, e.related_id_no,
                c.contact_method_id, c.kind, c.value, c.quality_note,
                'manual_trace_only_not_owner_data'
            FROM active_relationship_edges e
            JOIN active_contact_methods c ON c.id_no = e.related_id_no
            """
        )
        conn.commit()

        print("[7/8] final indexes and metadata ...")
        conn.executescript(
            """
            CREATE INDEX idx_are_person ON active_relationship_edges(person_id_no);
            CREATE INDEX idx_are_related ON active_relationship_edges(related_id_no);
            CREATE INDEX idx_are_name ON active_relationship_edges(related_name);
            CREATE INDEX idx_are_type ON active_relationship_edges(relation_type);

            CREATE INDEX idx_arcm_person ON active_relationship_contact_methods(person_id_no);
            CREATE INDEX idx_arcm_related ON active_relationship_contact_methods(related_id_no);
            CREATE INDEX idx_arcm_name ON active_relationship_contact_methods(related_name);
            CREATE INDEX idx_arcm_kind_value ON active_relationship_contact_methods(kind, value);
            """
        )
        meta = {
            "source_db": str(SOURCE_DB),
            "source_role": "housepro_sync staging archive",
            "active_generated_at": now,
            "rules_version": "20260529_v2",
            "relationship_scope": scope,
            "include_tiers": "A plus B missing address with Chinese name+id+phone",
            "exclude_tiers": "C,D,E and B rows without phone from v2 first pass",
            "person_rule": "dedupe by id_no; B rows require Chinese name",
            "contact_rule": "preserve multiple phone/mobile/address rows in active_contact_methods",
            "relationship_rule": "natural-person graph; manual trace only; not owner identity",
            "telegram_connected": "false",
            "land_master_written": "false",
        }
        conn.executemany(
            "INSERT INTO active_meta (key, value, created_at) VALUES (?, ?, ?)",
            [(k, v, now) for k, v in meta.items()],
        )
        conn.commit()

        print("[8/8] checkpoint ...")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()

    print(f"[OK] active v2 DB built: {TARGET_DB}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build HousePro active v2 query DB")
    parser.add_argument(
        "--relationship-scope",
        choices=["core", "core_extended"],
        default="core",
        help="relationship graph scope to include; default is conservative core",
    )
    parser.add_argument("--apply", action="store_true", help="actually create housepro_active_v2.db")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="allow replacing an existing housepro_active_v2.db; only valid with --apply",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.overwrite and not args.apply:
        raise SystemExit("[ERROR] --overwrite is only valid with --apply")
    if args.apply:
        build_active_db(args.relationship_scope, overwrite=args.overwrite)
        return
    print_dry_run(dry_run(args.relationship_scope))


if __name__ == "__main__":
    main()
