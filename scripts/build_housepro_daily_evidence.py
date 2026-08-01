#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the compact daily HousePro evidence cache.

This cache is intentionally smaller and safer than the full USB-derived source:
it keeps only the evidence rows needed by daily APP/Telegram display for a
chosen ID scope, while preserving the full DB as the rebuild/cold source.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATABASE_DIR = PROJECT_ROOT / "database"
ACTIVE_DB = DATABASE_DIR / "housepro_active_v2.db"
ADDRESS_DB = DATABASE_DIR / "housepro_address_search.db"
USB_FULL_DB = DATABASE_DIR / "usb_imports" / "housepro_derived_intel_windows_full_20260601.db"
TARGET_DB = DATABASE_DIR / "housepro_daily_evidence.db"
MASTER_DB = (
    Path("/Users/xiaomingyang/Desktop/名揚EXCEL")
    / "EXCEL處理區"
    / "大總表0609正式版_目前使用"
    / "大總表0609正式版.db"
)

SMALLWHITE_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/飛機銜接待用檔案_資料確認後使用")
SMALLWHITE_LINK = SMALLWHITE_DIR / "17_小白機_Mac日常精簡證據_daily_evidence.db"

CONTACT_KINDS = (
    "company",
    "company_phone",
    "company_address",
    "other_address",
    "old_address",
    "phone_b",
    "phone_f",
    "mobile",
)
BRIDGE_KINDS = ("alias",)
MAX_VALUES_PER_KIND = 4
BATCH_SIZE = 500


def norm_id(value: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()


def norm_masked_id(value: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9*]", "", str(value or "")).upper()


def norm_text(value: str | None) -> str:
    text = str(value or "").replace("臺", "台").replace("禀", "稟")
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return text.strip()


def norm_name(value: str | None) -> str:
    text = norm_text(value)
    return re.sub(r"[\s　,，。．.]", "", text)


def usable_exact_owner_name(value: str | None) -> str:
    name = norm_name(value)
    if not name:
        return ""
    if any(token in name for token in ("先生", "小姐", "女士", "太太", "代理人", "管理者", "等")):
        return ""
    if len(name) < 2:
        return ""
    return name


def honorific_surname(value: str | None) -> str:
    name = norm_name(value)
    m = re.fullmatch(r"([\u4e00-\u9fff])(?:先生|小姐|女士|太太)", name)
    return m.group(1) if m else ""


def masked_prefix_suffix(masked_id: str) -> tuple[str, str] | None:
    clean = norm_masked_id(masked_id)
    compact = clean.replace("*", "")
    if len(compact) < 5:
        return None
    prefix = compact[:4]
    suffix = compact[-1]
    if not re.fullmatch(r"[A-Z][12]\d{2}", prefix):
        return None
    if not re.fullmatch(r"\d", suffix):
        return None
    return prefix, suffix


def compact_address(value: str | None) -> str:
    text = norm_text(value).replace("巿", "市")
    return re.sub(r"[\s　,，。．.]", "", text)


def normalized_admin(city: str, district: str) -> tuple[str, str]:
    city = city.replace("臺", "台")
    district = district.replace("臺", "台")
    old_city = {
        "台北縣": "新北市",
        "桃園縣": "桃園市",
        "台中縣": "台中市",
        "台南縣": "台南市",
        "高雄縣": "高雄市",
    }
    if city in old_city:
        city = old_city[city]
        if district.endswith(("鄉", "鎮", "市")):
            district = district[:-1] + "區"
    return city, district


def address_admin_door(value: str | None) -> tuple[str, str, str]:
    text = compact_address(value)
    city_m = re.search(r"(.{2,3}[市縣])", text)
    rest = text[city_m.end():] if city_m else text
    district_m = re.search(r"(.{1,4}[區鄉鎮市])", rest)
    door_m = re.search(r"([0-9]+(?:之[0-9]+)?號)", text)
    city = city_m.group(1) if city_m else ""
    district = district_m.group(1) if district_m else ""
    city, district = normalized_admin(city, district)
    return city, district, door_m.group(1) if door_m else ""


def route_token(value: str | None) -> str:
    text = compact_address(value)
    # Prefer stable road/street tokens. Lane/alley alone is too weak for masked expansion.
    tokens = re.findall(r"([\u4e00-\u9fff0-9一二三四五六七八九十]+(?:大道|路|街)(?:[一二三四五六七八九十0-9]+段)?)", text)
    if not tokens:
        return ""
    token = max(tokens, key=len)
    return token if len(token) >= 2 else ""


def connect_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"[ERROR] missing DB: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def init_schema(con: sqlite3.Connection, *, rebuild: bool) -> None:
    if rebuild:
        con.executescript(
            """
            DROP TABLE IF EXISTS daily_contact_evidence;
            DROP TABLE IF EXISTS daily_bridge_ids;
            DROP TABLE IF EXISTS daily_evidence_ids;
            DROP TABLE IF EXISTS daily_evidence_meta;
            """
        )
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS daily_evidence_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS daily_evidence_ids (
            id_no TEXT PRIMARY KEY,
            name TEXT,
            scope TEXT NOT NULL,
            included_via TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS daily_contact_evidence (
            evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
            id_no TEXT NOT NULL,
            name TEXT,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            normalized_value TEXT,
            source_field TEXT,
            source TEXT,
            source_pk INTEGER,
            source_note TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(id_no, kind, value, source_field, source_pk)
        );

        CREATE TABLE IF NOT EXISTS daily_bridge_ids (
            bridge_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
            id_no TEXT NOT NULL,
            linked_id_no TEXT NOT NULL,
            linked_name TEXT,
            bridge_type TEXT NOT NULL,
            slot_no INTEGER,
            source_note TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(id_no, linked_id_no, bridge_type, slot_no, source_note)
        );

        CREATE INDEX IF NOT EXISTS idx_dce_id_kind ON daily_contact_evidence(id_no, kind);
        CREATE INDEX IF NOT EXISTS idx_dce_kind_value ON daily_contact_evidence(kind, normalized_value);
        CREATE INDEX IF NOT EXISTS idx_dbi_id ON daily_bridge_ids(id_no);
        CREATE INDEX IF NOT EXISTS idx_dbi_linked ON daily_bridge_ids(linked_id_no);
        """
    )
    con.commit()


def set_meta(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT OR REPLACE INTO daily_evidence_meta(key, value) VALUES (?, ?)",
        (key, value),
    )


def active_ids(limit: int = 0) -> list[str]:
    sql = "SELECT id_no FROM active_people WHERE id_no IS NOT NULL AND id_no <> '' ORDER BY person_key"
    params: tuple[object, ...] = ()
    if limit:
        sql += " LIMIT ?"
        params = (limit,)
    with connect_ro(ACTIVE_DB) as con:
        return [norm_id(row["id_no"]) for row in con.execute(sql, params).fetchall() if norm_id(row["id_no"])]


def master_scope_ids(limit: int = 0) -> list[str]:
    ids: list[str] = []
    masked: list[tuple[str, str]] = []
    honorific_masked: list[tuple[str, str, str]] = []
    if not MASTER_DB.exists():
        return ids
    sql = """
        SELECT json_extract(row_json, '$.統一編號') AS id_no,
               json_extract(row_json, '$.所有權人') AS owner,
               json_extract(row_json, '$.住址') AS address
        FROM all_rows
        WHERE json_extract(row_json, '$.統一編號') IS NOT NULL
          AND json_extract(row_json, '$.統一編號') <> ''
        ORDER BY sheet_name, row_number
    """
    params: tuple[object, ...] = ()
    if limit:
        sql += " LIMIT ?"
        params = (limit,)
    with connect_ro(MASTER_DB) as con:
        for row in con.execute(sql, params):
            raw = str(row["id_no"] or "")
            if "*" in raw:
                owner = usable_exact_owner_name(row["owner"])
                if owner:
                    masked.append((norm_masked_id(raw), owner))
                    continue
                surname = honorific_surname(row["owner"])
                address = str(row["address"] or "").strip()
                if surname and address:
                    honorific_masked.append((norm_masked_id(raw), surname, address))
                continue
            value = norm_id(raw)
            if re.fullmatch(r"[A-Z][12]\d{8}", value):
                ids.append(value)
    if masked and ACTIVE_DB.exists():
        with connect_ro(ACTIVE_DB) as con:
            for mask, owner in dict.fromkeys(masked):
                parts = masked_prefix_suffix(mask)
                if not parts:
                    continue
                prefix, suffix = parts
                rows = con.execute(
                    """
                    SELECT id_no
                    FROM active_people
                    WHERE id_no >= ?
                      AND id_no < ?
                      AND substr(id_no, length(id_no), 1) = ?
                      AND name_norm = ?
                    ORDER BY best_source_tier, source_count DESC
                    LIMIT 2
                    """,
                    (prefix, next_prefix(prefix), suffix, owner),
                ).fetchall()
                if len(rows) == 1:
                    ids.append(norm_id(rows[0]["id_no"]))
    if honorific_masked and ACTIVE_DB.exists() and ADDRESS_DB.exists():
        with connect_ro(ACTIVE_DB) as active_con, connect_ro(ADDRESS_DB) as addr_con:
            for mask, surname, address in dict.fromkeys(honorific_masked):
                parts = masked_prefix_suffix(mask)
                city, district, door = address_admin_door(address)
                route = route_token(address)
                if not parts or not city or not district or not door or not route:
                    continue
                prefix, suffix = parts
                address_rows = addr_con.execute(
                    """
                    SELECT id_no, address_norm
                    FROM address_search
                    WHERE city = ?
                      AND district = ?
                      AND doorplate = ?
                    LIMIT 300
                    """,
                    (city, district, door),
                ).fetchall()
                address_ids = [
                    norm_id(row["id_no"])
                    for row in address_rows
                    if route in compact_address(row["address_norm"])
                    and norm_id(row["id_no"]).startswith(prefix)
                    and norm_id(row["id_no"]).endswith(suffix)
                ]
                address_ids = list(dict.fromkeys(address_ids))
                if not address_ids:
                    continue
                ph = ",".join("?" for _ in address_ids)
                rows = active_con.execute(
                    f"""
                    SELECT id_no
                    FROM active_people
                    WHERE id_no IN ({ph})
                      AND name_norm >= ?
                      AND name_norm < ?
                    LIMIT 2
                    """,
                    (*address_ids, surname, next_prefix(surname)),
                ).fetchall()
                if len(rows) == 1:
                    ids.append(norm_id(rows[0]["id_no"]))
    return list(dict.fromkeys(ids))


def next_prefix(text: str) -> str:
    if not text:
        return "\U0010ffff"
    return text[:-1] + chr(ord(text[-1]) + 1)


def lookup_names(ids: list[str]) -> dict[str, str]:
    names: dict[str, str] = {}
    if not ids:
        return names
    with connect_ro(ACTIVE_DB) as con:
        for batch in chunks(ids, BATCH_SIZE):
            ph = ",".join("?" for _ in batch)
            for row in con.execute(f"SELECT id_no, name FROM active_people WHERE id_no IN ({ph})", batch):
                names[norm_id(row["id_no"])] = str(row["name"] or "").strip()
    return names


def chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def fetch_bridge_ids(src: sqlite3.Connection, ids: list[str]) -> dict[str, set[str]]:
    linked: dict[str, set[str]] = {id_no: set() for id_no in ids}
    if not ids:
        return linked
    for batch in chunks(ids, BATCH_SIZE):
        ph = ",".join("?" for _ in batch)
        for row in src.execute(
            f"""
            SELECT id_no, value
            FROM housepro_contact_methods_ext INDEXED BY idx_cme_id
            WHERE id_no IN ({ph}) AND kind = 'alias'
            """,
            batch,
        ):
            base = norm_id(row["id_no"])
            candidate = norm_id(row["value"])
            if re.fullmatch(r"[A-Z][12]\d{8}", candidate) and candidate != base:
                linked.setdefault(base, set()).add(candidate)
        for row in src.execute(
            f"""
            SELECT person_id_no, related_id_no
            FROM housepro_family_slots INDEXED BY idx_fs_pid
            WHERE person_id_no IN ({ph})
            """,
            batch,
        ):
            base = norm_id(row["person_id_no"])
            candidate = norm_id(row["related_id_no"])
            if re.fullmatch(r"[A-Z][12]\d{8}", candidate) and candidate != base:
                linked.setdefault(base, set()).add(candidate)
    return linked


def insert_scope_ids(dst: sqlite3.Connection, ids: list[str], names: dict[str, str], scope: str, via: str, now: str) -> int:
    rows = [(id_no, names.get(id_no, ""), scope, via, now) for id_no in ids]
    dst.executemany(
        """
        INSERT OR IGNORE INTO daily_evidence_ids(id_no, name, scope, included_via, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )
    return dst.total_changes


def insert_contact_evidence(src: sqlite3.Connection, dst: sqlite3.Connection, ids: list[str], now: str) -> int:
    before = dst.total_changes
    kind_ph = ",".join("?" for _ in CONTACT_KINDS)
    for batch in chunks(ids, BATCH_SIZE):
        ph = ",".join("?" for _ in batch)
        caps: dict[tuple[str, str], int] = {}
        seen_values: set[tuple[str, str, str]] = set()
        rows: list[tuple[object, ...]] = []
        for row in src.execute(
            f"""
            SELECT ext_id, id_no, name, kind, value, source_field, source
            FROM housepro_contact_methods_ext INDEXED BY idx_cme_id
            WHERE id_no IN ({ph})
              AND kind IN ({kind_ph})
            ORDER BY id_no, kind, ext_id
            """,
            (*batch, *CONTACT_KINDS),
        ):
            id_no = norm_id(row["id_no"])
            kind = str(row["kind"] or "")
            value = str(row["value"] or "").strip()
            if not id_no or not kind or not value:
                continue
            value_key = (id_no, kind, norm_text(value))
            if value_key in seen_values:
                continue
            seen_values.add(value_key)
            cap_key = (id_no, kind)
            if caps.get(cap_key, 0) >= MAX_VALUES_PER_KIND:
                continue
            caps[cap_key] = caps.get(cap_key, 0) + 1
            rows.append(
                (
                    id_no,
                    str(row["name"] or "").strip(),
                    kind,
                    value,
                    norm_text(value),
                    str(row["source_field"] or ""),
                    str(row["source"] or ""),
                    row["ext_id"],
                    "USB full derived compact evidence",
                    now,
                )
            )
        if rows:
            dst.executemany(
                """
                INSERT OR IGNORE INTO daily_contact_evidence(
                    id_no, name, kind, value, normalized_value, source_field,
                    source, source_pk, source_note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    return dst.total_changes - before


def insert_bridge_rows(src: sqlite3.Connection, dst: sqlite3.Connection, ids: list[str], now: str) -> tuple[int, list[str]]:
    before = dst.total_changes
    all_linked: list[str] = []
    for batch in chunks(ids, BATCH_SIZE):
        ph = ",".join("?" for _ in batch)
        rows: list[tuple[object, ...]] = []
        for row in src.execute(
            f"""
            SELECT id_no, value
            FROM housepro_contact_methods_ext INDEXED BY idx_cme_id
            WHERE id_no IN ({ph}) AND kind IN ({','.join('?' for _ in BRIDGE_KINDS)})
            ORDER BY id_no, ext_id
            """,
            (*batch, *BRIDGE_KINDS),
        ):
            base = norm_id(row["id_no"])
            linked = norm_id(row["value"])
            if re.fullmatch(r"[A-Z][12]\d{8}", linked) and linked != base:
                rows.append((base, linked, "", "alias", None, "USB alias bridge", now))
                all_linked.append(linked)
        for row in src.execute(
            f"""
            SELECT person_id_no, person_name, related_id_no, related_name, slot_no, slot_semantic_hint
            FROM housepro_family_slots INDEXED BY idx_fs_pid
            WHERE person_id_no IN ({ph})
            ORDER BY person_id_no, slot_no
            """,
            batch,
        ):
            base = norm_id(row["person_id_no"])
            linked = norm_id(row["related_id_no"])
            if re.fullmatch(r"[A-Z][12]\d{8}", linked) and linked != base:
                note = str(row["slot_semantic_hint"] or "USB family slot").strip()
                rows.append((base, linked, str(row["related_name"] or "").strip(), "family_slot", row["slot_no"], note, now))
                all_linked.append(linked)
        if rows:
            dst.executemany(
                """
                INSERT OR IGNORE INTO daily_bridge_ids(
                    id_no, linked_id_no, linked_name, bridge_type, slot_no, source_note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    return dst.total_changes - before, list(dict.fromkeys(all_linked))


def ensure_smallwhite_link() -> str:
    SMALLWHITE_DIR.mkdir(parents=True, exist_ok=True)
    if SMALLWHITE_LINK.exists() or SMALLWHITE_LINK.is_symlink():
        if SMALLWHITE_LINK.is_symlink() and SMALLWHITE_LINK.resolve() == TARGET_DB:
            return "exists"
        return "exists_different"
    SMALLWHITE_LINK.symlink_to(TARGET_DB)
    return "created"


def build(args: argparse.Namespace) -> None:
    explicit_ids = [norm_id(value) for value in args.id for value in value.split(",")]
    explicit_ids = [value for value in explicit_ids if re.fullmatch(r"[A-Z][12]\d{8}", value)]
    ids: list[str] = []
    scope = "explicit"
    if explicit_ids:
        ids = explicit_ids
    elif args.master_scope:
        scope = "master"
        ids = master_scope_ids(limit=args.limit_ids)
    elif args.full_active:
        scope = "full_active"
        ids = active_ids()
    elif args.limit_active_ids:
        scope = "active_sample"
        ids = active_ids(args.limit_active_ids)
    else:
        raise SystemExit("[ERROR] choose --id, --master-scope, --limit-active-ids, or --full-active")
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise SystemExit("[ERROR] no valid IDs in selected scope")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    names = lookup_names(ids)

    TARGET_DB.parent.mkdir(parents=True, exist_ok=True)
    src = connect_ro(USB_FULL_DB)
    dst = sqlite3.connect(str(TARGET_DB), timeout=60)
    try:
        dst.execute("PRAGMA journal_mode=WAL")
        dst.execute("PRAGMA synchronous=NORMAL")
        init_schema(dst, rebuild=args.rebuild)
        set_meta(dst, "created_at", now)
        set_meta(dst, "source_usb_full_db", str(USB_FULL_DB))
        set_meta(dst, "source_active_db", str(ACTIVE_DB))
        set_meta(dst, "scope", scope)
        set_meta(dst, "max_values_per_kind", str(MAX_VALUES_PER_KIND))

        insert_scope_ids(dst, ids, names, scope, "base_scope", now)
        contact_rows = insert_contact_evidence(src, dst, ids, now)
        bridge_rows, linked_ids = insert_bridge_rows(src, dst, ids, now)

        linked_inserted = linked_contact_rows = 0
        if args.include_bridge_contacts and linked_ids:
            linked_ids = [value for value in linked_ids if value not in set(ids)]
            linked_names = lookup_names(linked_ids)
            insert_scope_ids(dst, linked_ids, linked_names, scope, "bridge_expansion", now)
            linked_inserted = len(linked_ids)
            linked_contact_rows = insert_contact_evidence(src, dst, linked_ids, now)

        dst.commit()
        link_state = ensure_smallwhite_link()

        total_ids = dst.execute("SELECT COUNT(*) FROM daily_evidence_ids").fetchone()[0]
        total_contacts = dst.execute("SELECT COUNT(*) FROM daily_contact_evidence").fetchone()[0]
        total_bridges = dst.execute("SELECT COUNT(*) FROM daily_bridge_ids").fetchone()[0]
        print("HousePro daily evidence build complete")
        print(f"target_db={TARGET_DB}")
        print(f"smallwhite_link={SMALLWHITE_LINK} ({link_state})")
        print(f"scope={scope}")
        print(f"base_ids={len(ids):,}")
        print(f"linked_ids_inserted={linked_inserted:,}")
        print(f"new_contact_rows={contact_rows + linked_contact_rows:,}")
        print(f"new_bridge_rows={bridge_rows:,}")
        print(f"total_ids={total_ids:,}")
        print(f"total_contact_rows={total_contacts:,}")
        print(f"total_bridge_rows={total_bridges:,}")
    finally:
        src.close()
        dst.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build compact daily HousePro evidence DB")
    parser.add_argument("--rebuild", action="store_true", help="drop and recreate target tables")
    parser.add_argument("--id", action="append", default=[], help="one ID or comma-separated IDs; may be repeated")
    parser.add_argument("--master-scope", action="store_true", help="build from full IDs present in current master DB")
    parser.add_argument("--limit-ids", type=int, default=0, help="limit master-scope IDs")
    parser.add_argument("--limit-active-ids", type=int, default=0, help="sample first N active_people IDs")
    parser.add_argument("--full-active", action="store_true", help="build for every active_people ID; may be slow")
    parser.add_argument("--include-bridge-contacts", action="store_true", help="also cache compact evidence for linked bridge IDs")
    return parser.parse_args()


def main() -> None:
    build(parse_args())


if __name__ == "__main__":
    main()
