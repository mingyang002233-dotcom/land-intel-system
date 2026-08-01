#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trace possible HousePro household leads from a person candidate.

This is a CLI-only investigation tool. It reads database/housepro_active_v2.db,
does not write land_master.db, and must not be treated as official identity or
registered-household proof.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from collections import defaultdict
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ACTIVE_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
RAW_DB = PROJECT_ROOT / "database" / "housepro_sync.db"

CORE_CHILD_RELATIONS = {
    "子", "女",
    "長子", "次子", "三子", "參子", "肆子", "四子",
    "長女", "次女", "三女", "參女", "肆女", "四女",
}

CORE_RELATIONS = CORE_CHILD_RELATIONS | {"父", "母", "夫", "妻"}
BLANK_PARENT_ID_VALUES = {"", "-", "—", "NULL", "None", "none"}
UNKNOWN_BIRTHDAY_PREFIXES = {"1898", "1900"}
KNOWN_SWITCHBOARDS = {
    "0222482688": "疑似中和區公所總機/分機，工作線索待確認",
}


def valid_birthday(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if any(text.startswith(prefix) for prefix in UNKNOWN_BIRTHDAY_PREFIXES):
        return ""
    if not re.match(r"^(18|19|20)\d{2}([/-]\d{1,2}([/-]\d{1,2})?)?$", text):
        return ""
    return text


def birth_year(value: str | None) -> int | None:
    text = valid_birthday(value)
    if not text:
        return None
    return int(text[:4])


def birthday_text(row: sqlite3.Row | None) -> str:
    if not row:
        return ""
    birthday = valid_birthday(row["birthday"] if "birthday" in row.keys() else "")
    return f"｜生日:{birthday}" if birthday else ""


def generation_note(child: sqlite3.Row | None, older: sqlite3.Row | None, relation_label: str) -> str:
    child_year = birth_year(child["birthday"] if child and "birthday" in child.keys() else "")
    older_year = birth_year(older["birthday"] if older and "birthday" in older.keys() else "")
    if child_year is None or older_year is None:
        return ""
    diff = child_year - older_year
    if diff >= 12:
        return f"｜年差:{diff}年"
    if diff >= 0:
        return f"｜年差:{diff}年，{relation_label}年齡偏近需複核"
    return f"｜年差:{diff}年，{relation_label}年齡反向需複核"


def reverse_relation_label(src_id: str, edge: sqlite3.Row) -> str:
    relation_type = edge["relation_type"]
    dst_id = edge["person_id_no"]
    dst_name = edge["person_name"] or dst_id
    if relation_type in CORE_CHILD_RELATIONS:
        return f"{src_id} 底下 {relation_type}：{dst_name}"
    if relation_type in {"夫", "妻"}:
        return f"{src_id} 的配偶/婚姻反向關係：{dst_name}（{relation_type}）"
    if relation_type in {"父", "母"}:
        return f"{src_id} 的父母反向關係：{dst_name}（{relation_type}）"
    return f"{src_id} 的反向關係：{dst_name}（{relation_type}）"


def connect() -> sqlite3.Connection:
    if not ACTIVE_DB.exists():
        raise SystemExit(f"[ERROR] active v2 DB not found: {ACTIVE_DB}")
    conn = sqlite3.connect(f"file:{ACTIVE_DB}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def connect_raw() -> sqlite3.Connection | None:
    if not RAW_DB.exists():
        return None
    conn = sqlite3.connect(f"file:{RAW_DB}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_query(value: str) -> str:
    return re.sub(r"\s+", "", value or "").strip()


def phone_lookup_variants(value: str | None) -> list[str]:
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return []
    variants = [digits]
    if digits.startswith("0") and len(digits) >= 4:
        variants.append(digits[1:])
    elif 7 <= len(digits) <= 11:
        variants.insert(0, "0" + digits)
    return list(dict.fromkeys(variants))


def phone_display_value(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    digits = re.sub(r"\D", "", text)
    for prefix, label in KNOWN_SWITCHBOARDS.items():
        if digits.startswith(prefix):
            return f"{text} [{label}]"
    compact = re.sub(r"[\s\-]", "", text)
    m = re.match(r"^([1-9]\d{6,10})(#.*)?$", compact)
    if m:
        return f"0{m.group(1)}{m.group(2) or ''}（原始:{text}，疑似缺0）"
    return text


def looks_like_hint(value: str) -> bool:
    text = normalize_query(value)
    if not text:
        return False
    return bool(
        re.search(r"[\u4e00-\u9fff]{1,8}(?:區|鄉|鎮|縣|市)", text)
        or re.search(r"[\u4e00-\u9fff0-9]{1,12}(?:路|街|段|巷|弄)", text)
        or re.search(r"0\d{2,12}", text)
    )


def active_name_exists(conn: sqlite3.Connection, name: str) -> bool:
    if not name:
        return False
    return bool(conn.execute(
        "SELECT 1 FROM active_people WHERE name_norm = ? LIMIT 1",
        (name,),
    ).fetchone())


def is_id_query(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z]\d{5,9}$", re.sub(r"[\s\-]", "", value or "")))


def split_name_hint_query(conn: sqlite3.Connection, query: str) -> tuple[str, list[str]]:
    """Split natural queries like '許靜宜大園' or '林口區蕭正順' into name + hint terms."""
    raw = (query or "").strip()
    compact = normalize_query(raw)
    if not compact or is_id_query(compact):
        return compact, []

    parts = [part for part in re.split(r"[\s,，、]+", raw) if part]
    if len(parts) >= 2:
        normalized_parts = [normalize_query(part) for part in parts if normalize_query(part)]
        first = normalized_parts[0]
        last = normalized_parts[-1]
        if looks_like_hint(first) and active_name_exists(conn, last):
            return last, normalized_parts[:-1]
        if active_name_exists(conn, first):
            return first, normalized_parts[1:]
        for idx, part in enumerate(normalized_parts):
            if active_name_exists(conn, part):
                hints = normalized_parts[:idx] + normalized_parts[idx + 1:]
                return part, hints
        return first, normalized_parts[1:]

    if active_name_exists(conn, compact):
        return compact, []

    # Prefer real CRM names inside the compact query. This covers both
    # 許靜宜大園 and 林口區蕭正順 without guessing a fixed word order.
    for name_len in range(min(5, len(compact) - 1), 1, -1):
        for start in range(0, len(compact) - name_len + 1):
            name = compact[start:start + name_len]
            hint = compact[:start] + compact[start + name_len:]
            if not hint or not active_name_exists(conn, name):
                continue
            if looks_like_hint(hint) or len(compact) <= 6:
                return name, [hint]
    return compact, []


def person_candidates(conn: sqlite3.Connection, query: str, limit: int) -> list[sqlite3.Row]:
    q, hints = split_name_hint_query(conn, query)
    if is_id_query(q):
        return conn.execute(
            """
            SELECT *
            FROM active_people
            WHERE id_no = ? OR id_masked = ?
            ORDER BY best_source_tier, source_count DESC, person_key
            LIMIT ?
            """,
            (q.upper(), q.upper(), limit),
        ).fetchall()
    if hints:
        clauses = []
        params: list[str | int] = []
        for hint in hints:
            like = f"%{hint}%"
            clauses.append(
                """
                (
                    EXISTS (
                        SELECT 1
                        FROM active_contact_methods c
                        WHERE c.id_no = active_people.id_no
                          AND c.value LIKE ?
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM active_relationship_edges e
                        WHERE e.person_id_no = active_people.id_no
                          AND (e.related_name LIKE ? OR e.related_id_no LIKE ?)
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM active_relationship_edges e
                        LEFT JOIN active_people p ON p.id_no = e.person_id_no
                        WHERE e.related_id_no = active_people.id_no
                          AND p.name LIKE ?
                    )
                )
                """
            )
            params.extend([like, like, like, like])
        score_expr = " + ".join([f"CASE WHEN {clause} THEN 1 ELSE 0 END" for clause in clauses])
        return conn.execute(
            f"""
            SELECT active_people.*, ({score_expr}) AS hint_score
            FROM active_people
            WHERE name_norm = ?
            ORDER BY hint_score DESC, best_source_tier, source_count DESC, person_key
            LIMIT ?
            """,
            (*params, q, limit),
        ).fetchall()
    return conn.execute(
        """
        SELECT *
        FROM active_people
        WHERE name_norm = ?
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT ?
        """,
        (q, limit),
    ).fetchall()


def contacts(conn: sqlite3.Connection, id_nos: list[str]) -> dict[str, list[sqlite3.Row]]:
    if not id_nos:
        return {}
    ph = ",".join(["?"] * len(id_nos))
    rows = conn.execute(
        f"""
        SELECT *
        FROM active_contact_methods
        WHERE id_no IN ({ph})
        ORDER BY
            id_no,
            CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
            source_tier,
            contact_method_id
        """,
        tuple(id_nos),
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = (row["id_no"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        grouped[row["id_no"]].append(row)
    return grouped


def upstream_edges_of_child(conn: sqlite3.Connection, id_no: str) -> list[sqlite3.Row]:
    ph = ",".join(["?"] * len(CORE_CHILD_RELATIONS))
    return conn.execute(
        f"""
        SELECT
            MIN(relation_id) AS relation_id,
            person_id_no,
            relation_type,
            related_name,
            related_id_no,
            relation_scope,
            marital_status,
            confidence,
            source_table,
            COUNT(*) AS duplicate_rows
        FROM active_relationship_edges
        WHERE person_id_no = ?
          AND relation_type IN ({ph})
          AND related_name IS NOT NULL
          AND related_name <> ''
        GROUP BY person_id_no, relation_type, COALESCE(related_id_no, ''), related_name, marital_status
        ORDER BY
            CASE relation_type
                WHEN '長女' THEN 1 WHEN '次女' THEN 2 WHEN '三女' THEN 3
                WHEN '參女' THEN 4 WHEN '肆女' THEN 5 WHEN '四女' THEN 6
                WHEN '女' THEN 7
                WHEN '長子' THEN 8 WHEN '次子' THEN 9 WHEN '三子' THEN 10
                WHEN '參子' THEN 11 WHEN '肆子' THEN 12 WHEN '四子' THEN 13
                WHEN '子' THEN 14
                ELSE 20
            END,
            relation_id
        """,
        (id_no, *sorted(CORE_CHILD_RELATIONS)),
    ).fetchall()


def child_edges_of_parent(conn: sqlite3.Connection, parent_id: str) -> list[sqlite3.Row]:
    ph = ",".join(["?"] * len(CORE_CHILD_RELATIONS))
    return conn.execute(
        f"""
        SELECT
            MIN(e.relation_id) AS relation_id,
            e.person_id_no,
            p.name AS person_name,
            e.relation_type,
            e.related_name,
            e.related_id_no,
            e.relation_scope,
            e.confidence,
            e.source_table,
            COUNT(*) AS duplicate_rows
        FROM active_relationship_edges e
        LEFT JOIN active_people p ON p.id_no = e.person_id_no
        WHERE e.related_id_no = ?
          AND e.relation_type IN ({ph})
        GROUP BY e.person_id_no, p.name, e.relation_type, e.related_name, e.related_id_no
        ORDER BY
            CASE e.relation_type
                WHEN '長女' THEN 1 WHEN '次女' THEN 2 WHEN '三女' THEN 3
                WHEN '參女' THEN 4 WHEN '肆女' THEN 5 WHEN '四女' THEN 6
                WHEN '女' THEN 7
                WHEN '長子' THEN 8 WHEN '次子' THEN 9 WHEN '三子' THEN 10
                WHEN '參子' THEN 11 WHEN '肆子' THEN 12 WHEN '四子' THEN 13
                WHEN '子' THEN 14
                ELSE 20
            END,
            relation_id
        """,
        (parent_id, *sorted(CORE_CHILD_RELATIONS)),
    ).fetchall()


def raw_non_core_edges_of_parents(parent_ids: list[str], limit: int = 80) -> list[sqlite3.Row]:
    ids = sorted({id_no for id_no in parent_ids if id_no})
    if not ids:
        return []
    raw = connect_raw()
    if raw is None:
        return []
    try:
        id_ph = ",".join(["?"] * len(ids))
        core_ph = ",".join(["?"] * len(CORE_CHILD_RELATIONS))
        return raw.execute(
            f"""
            SELECT
                r.person_id_no,
                COALESCE(pi.canonical_name, pc.canonical_name, r.person_id_no) AS person_name,
                r.relation_type,
                r.related_name,
                r.related_id_no,
                COUNT(*) AS duplicate_rows
            FROM relationships r
            LEFT JOIN person_index pi ON pi.id_no = r.person_id_no
            LEFT JOIN person_candidates pc ON pc.id_no = r.person_id_no
            WHERE r.related_id_no IN ({id_ph})
              AND (r.relation_type IS NULL OR r.relation_type NOT IN ({core_ph}))
            GROUP BY r.person_id_no, pi.canonical_name, pc.canonical_name,
                     r.relation_type, r.related_name, r.related_id_no
            ORDER BY r.person_id_no, r.related_name, r.relation_type
            LIMIT ?
            """,
            (*ids, *sorted(CORE_CHILD_RELATIONS), limit),
        ).fetchall()
    finally:
        raw.close()


def raw_context_edges(id_nos: list[str], limit: int = 80) -> list[sqlite3.Row]:
    ids = sorted({id_no for id_no in id_nos if id_no})
    if not ids:
        return []
    raw = connect_raw()
    if raw is None:
        return []
    try:
        id_ph = ",".join(["?"] * len(ids))
        return raw.execute(
            f"""
            SELECT
                CASE WHEN r.person_id_no IN ({id_ph}) THEN 'out' ELSE 'in' END AS direction,
                r.person_id_no,
                COALESCE(pi.canonical_name, pc.canonical_name, r.person_id_no) AS person_name,
                r.relation_type,
                r.related_name,
                r.related_id_no,
                COUNT(*) AS duplicate_rows
            FROM relationships r
            LEFT JOIN person_index pi ON pi.id_no = r.person_id_no
            LEFT JOIN person_candidates pc ON pc.id_no = r.person_id_no
            WHERE r.person_id_no IN ({id_ph})
               OR r.related_id_no IN ({id_ph})
            GROUP BY direction, r.person_id_no, pi.canonical_name, pc.canonical_name,
                     r.relation_type, r.related_name, r.related_id_no
            ORDER BY direction, r.person_id_no, r.related_name, r.relation_type
            LIMIT ?
            """,
            (*ids, *ids, *ids, limit),
        ).fetchall()
    finally:
        raw.close()


def scoped_name_only_child_edges(
    conn: sqlite3.Connection,
    parent_names: list[str],
    context_ids: list[str],
    context_contact_values: list[str],
    limit: int = 80,
) -> list[sqlite3.Row]:
    """Find child edges where parent name matches but parent ID is missing.

    A global related_name search is too broad for common names, so this only
    looks at already-connected people or people sharing a known family contact.
    """
    names = sorted({name for name in parent_names if name})
    ids = sorted({id_no for id_no in context_ids if id_no})
    values = sorted({value for value in context_contact_values if value})
    if not names or (not ids and not values):
        return []

    rel_ph = ",".join(["?"] * len(CORE_CHILD_RELATIONS))
    name_ph = ",".join(["?"] * len(names))
    clauses: list[str] = []
    params: list[str | int] = []
    if ids:
        id_ph = ",".join(["?"] * len(ids))
        clauses.append(f"e.person_id_no IN ({id_ph})")
        params.extend(ids)
    if values:
        value_ph = ",".join(["?"] * len(values))
        clauses.append(
            f"""
            EXISTS (
                SELECT 1
                FROM active_contact_methods c
                WHERE c.id_no = e.person_id_no
                  AND c.value IN ({value_ph})
            )
            """
        )
        params.extend(values)

    blank_ph = ",".join(["?"] * len(BLANK_PARENT_ID_VALUES))
    params.extend(sorted(CORE_CHILD_RELATIONS))
    params.extend(names)
    params.extend(sorted(BLANK_PARENT_ID_VALUES))
    params.append(limit)

    return conn.execute(
        f"""
        SELECT
            MIN(e.relation_id) AS relation_id,
            e.person_id_no,
            p.name AS person_name,
            e.relation_type,
            e.related_name,
            e.related_id_no,
            e.relation_scope,
            e.confidence,
            e.source_table,
            COUNT(*) AS duplicate_rows
        FROM active_relationship_edges e
        LEFT JOIN active_people p ON p.id_no = e.person_id_no
        WHERE ({' OR '.join(clauses)})
          AND e.relation_type IN ({rel_ph})
          AND e.related_name IN ({name_ph})
          AND (e.related_id_no IS NULL OR e.related_id_no IN ({blank_ph}))
        GROUP BY e.person_id_no, p.name, e.relation_type, e.related_name, e.related_id_no
        ORDER BY e.person_id_no, e.related_name, e.relation_type
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()


def sibling_nodes(conn: sqlite3.Connection, parent_ids: list[str], exclude_id: str) -> list[sqlite3.Row]:
    if not parent_ids:
        return []
    ph = ",".join(["?"] * len(parent_ids))
    rel_ph = ",".join(["?"] * len(CORE_CHILD_RELATIONS))
    return conn.execute(
        f"""
        SELECT
            e.person_id_no,
            p.name AS person_name,
            p.best_source_tier,
            COUNT(DISTINCT e.related_id_no) AS shared_parent_count,
            group_concat(DISTINCT e.relation_type || ':' || e.related_name) AS parent_edges
        FROM active_relationship_edges e
        LEFT JOIN active_people p ON p.id_no = e.person_id_no
        WHERE e.related_id_no IN ({ph})
          AND e.relation_type IN ({rel_ph})
          AND e.person_id_no <> ?
        GROUP BY e.person_id_no, p.name, p.best_source_tier
        ORDER BY shared_parent_count DESC, e.person_id_no
        LIMIT 20
        """,
        (*parent_ids, *sorted(CORE_CHILD_RELATIONS), exclude_id),
    ).fetchall()


def people_by_address(conn: sqlite3.Connection, addresses: list[str], limit: int) -> list[sqlite3.Row]:
    if not addresses:
        return []
    clauses = []
    params: list[str | int] = []
    for address in addresses:
        text = address.strip()
        if not text:
            continue
        clauses.append("c.value = ?")
        params.append(text)
    if not clauses:
        return []
    params.append(limit)
    return conn.execute(
        f"""
        SELECT DISTINCT p.id_no, p.name, p.best_source_tier, c.value AS address
        FROM active_contact_methods c
        JOIN active_people p ON p.id_no = c.id_no
        WHERE c.kind = 'address'
          AND ({' OR '.join(clauses)})
        ORDER BY c.value, p.id_no
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()


def contact_lines(rows: list[sqlite3.Row]) -> list[str]:
    labels = {"phone": "電話", "mobile": "手機", "address": "地址"}
    lines = []
    for row in rows:
        label = labels.get(row["kind"], row["kind"])
        note = f" [{row['quality_note']}]" if row["quality_note"] else ""
        value = phone_display_value(row["value"]) if row["kind"] in {"phone", "mobile"} else row["value"]
        lines.append(f"{label}:{value}{note}")
    return lines


def format_person(row: sqlite3.Row, contact_map: dict[str, list[sqlite3.Row]]) -> str:
    bits = contact_lines(contact_map.get(row["id_no"], []))
    suffix = " | ".join(bits) if bits else "無聯絡方式"
    birthday = birthday_text(row)
    return f"{row['name']} {row['id_no']} tier:{row['best_source_tier']}{birthday}｜{suffix}"


def people_by_ids(conn: sqlite3.Connection, id_nos: list[str]) -> dict[str, sqlite3.Row]:
    if not id_nos:
        return {}
    ph = ",".join(["?"] * len(id_nos))
    rows = conn.execute(
        f"""
        SELECT *
        FROM active_people
        WHERE id_no IN ({ph})
        """,
        tuple(id_nos),
    ).fetchall()
    return {row["id_no"]: row for row in rows}


def relation_neighbors(conn: sqlite3.Connection, id_no: str, per_node_limit: int) -> list[sqlite3.Row]:
    rel_ph = ",".join(["?"] * len(CORE_RELATIONS))
    return conn.execute(
        f"""
        SELECT
            'out' AS direction,
            MIN(relation_id) AS relation_id,
            e.person_id_no,
            p.name AS person_name,
            e.relation_type,
            e.related_name,
            e.related_id_no,
            COUNT(*) AS duplicate_rows
        FROM active_relationship_edges e
        LEFT JOIN active_people p ON p.id_no = e.person_id_no
        WHERE e.person_id_no = ?
          AND e.relation_type IN ({rel_ph})
          AND e.related_id_no IS NOT NULL
          AND e.related_id_no <> ''
        GROUP BY e.person_id_no, p.name, e.relation_type, e.related_id_no, e.related_name
        UNION ALL
        SELECT
            'in' AS direction,
            MIN(relation_id) AS relation_id,
            e.person_id_no,
            p.name AS person_name,
            e.relation_type,
            e.related_name,
            e.related_id_no,
            COUNT(*) AS duplicate_rows
        FROM active_relationship_edges e
        LEFT JOIN active_people p ON p.id_no = e.person_id_no
        WHERE e.related_id_no = ?
          AND e.relation_type IN ({rel_ph})
          AND e.person_id_no IS NOT NULL
          AND e.person_id_no <> ''
        GROUP BY e.person_id_no, p.name, e.relation_type, e.related_id_no, e.related_name
        LIMIT ?
        """,
        (id_no, *sorted(CORE_RELATIONS), id_no, *sorted(CORE_RELATIONS), per_node_limit),
    ).fetchall()


def people_by_contact_value(
    conn: sqlite3.Connection,
    kind: str,
    value: str,
    limit: int,
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT DISTINCT p.*
        FROM active_contact_methods c
        JOIN active_people p ON p.id_no = c.id_no
        WHERE c.kind = ?
          AND c.value = ?
        ORDER BY p.best_source_tier, p.source_count DESC, p.person_key
        LIMIT ?
        """,
        (kind, value, limit),
    ).fetchall()


def is_weak_phone(value: str) -> bool:
    text = value or ""
    return "#" in text or text in {"0", "00", "000", "0000", "0000000000"}


def can_expand_contact(kind: str, value: str) -> bool:
    if kind == "address":
        return True
    if kind in {"phone", "mobile"}:
        return not is_weak_phone(value)
    return False


def run_multihop_trace(
    conn: sqlite3.Connection,
    root: sqlite3.Row,
    *,
    depth: int,
    max_nodes: int,
    per_node_limit: int,
    per_clue_limit: int,
) -> tuple[dict[str, dict], list[dict], dict[str, sqlite3.Row], dict[str, list[sqlite3.Row]]]:
    root_id = root["id_no"]
    nodes: dict[str, dict] = {
        root_id: {
            "id_no": root_id,
            "depth": 0,
            "reasons": ["本人候選"],
        }
    }
    events: list[dict] = []
    frontier = [root_id]

    for level in range(depth):
        if not frontier or len(nodes) >= max_nodes:
            break

        current_contacts = contacts(conn, frontier)
        next_frontier: list[str] = []

        for src_id in frontier:
            for edge in relation_neighbors(conn, src_id, per_node_limit):
                if edge["direction"] == "out":
                    dst_id = edge["related_id_no"]
                    reason = f"{src_id} 的上層 {edge['related_name']}（{src_id} 為 {edge['relation_type']}）"
                else:
                    dst_id = edge["person_id_no"]
                    reason = reverse_relation_label(src_id, edge)
                if not dst_id:
                    continue
                events.append({
                    "type": "relation",
                    "src": src_id,
                    "dst": dst_id,
                    "label": reason,
                    "level": level + 1,
                })
                if dst_id not in nodes and len(nodes) < max_nodes:
                    nodes[dst_id] = {"id_no": dst_id, "depth": level + 1, "reasons": [reason]}
                    next_frontier.append(dst_id)
                elif dst_id in nodes:
                    nodes[dst_id]["reasons"].append(reason)

        for src_id, rows in current_contacts.items():
            for contact in rows:
                kind = contact["kind"]
                value = contact["value"]
                if kind not in {"address", "phone", "mobile"}:
                    continue
                if not can_expand_contact(kind, value):
                    continue
                matches = people_by_contact_value(conn, kind, value, per_clue_limit)
                for person in matches:
                    dst_id = person["id_no"]
                    if dst_id == src_id:
                        continue
                    reason = f"與 {src_id} 同{ {'address':'地址','phone':'電話','mobile':'手機'}[kind] }：{value}"
                    events.append({
                        "type": kind,
                        "src": src_id,
                        "dst": dst_id,
                        "label": reason,
                        "value": value,
                        "level": level + 1,
                    })
                    if dst_id not in nodes and len(nodes) < max_nodes:
                        nodes[dst_id] = {"id_no": dst_id, "depth": level + 1, "reasons": [reason]}
                        next_frontier.append(dst_id)
                    elif dst_id in nodes:
                        nodes[dst_id]["reasons"].append(reason)

        frontier = sorted(set(next_frontier))

    people = people_by_ids(conn, sorted(nodes))
    contact_map = contacts(conn, sorted(nodes))
    return nodes, events, people, contact_map


def ranked_contact_values(
    nodes: dict[str, dict],
    contact_map: dict[str, list[sqlite3.Row]],
    kind: str,
) -> list[tuple[str, int, list[str]]]:
    value_to_ids: dict[str, set[str]] = defaultdict(set)
    for id_no in nodes:
        for contact in contact_map.get(id_no, []):
            if contact["kind"] == kind:
                value_to_ids[contact["value"]].add(id_no)
    ranked = []
    for value, ids in value_to_ids.items():
        score = len(ids)
        if kind == "mobile":
            score += 2
        if kind == "phone" and "#" not in value:
            score += 1
        ranked.append((value, score, sorted(ids)))
    ranked.sort(key=lambda item: (-item[1], item[0]))
    return ranked


def call_priority(
    people: dict[str, sqlite3.Row],
    contact_map: dict[str, list[sqlite3.Row]],
    root_id: str,
    limit: int = 12,
) -> list[str]:
    candidates: list[tuple[int, str]] = []
    for id_no, rows in contact_map.items():
        if id_no == root_id:
            continue
        person = people.get(id_no)
        name = person["name"] if person else "—"
        for contact in rows:
            kind = contact["kind"]
            if kind not in {"mobile", "phone"}:
                continue
            value = contact["value"]
            score = 0
            if kind == "mobile":
                score += 100
            elif "#" not in value:
                score += 70
            else:
                score += 40
            if person and person["best_source_tier"] == "A":
                score += 10
            candidates.append((score, f"{name} {id_no}｜{kind}:{value}"))
    seen = set()
    lines = []
    for _score, line in sorted(candidates, key=lambda item: (-item[0], item[1])):
        if line in seen:
            continue
        seen.add(line)
        lines.append(line)
        if len(lines) >= limit:
            break
    return lines


def family_edge_summary(
    conn: sqlite3.Connection,
    people: dict[str, sqlite3.Row],
    id_nos: list[str],
    per_person_limit: int = 12,
) -> list[str]:
    if not id_nos:
        return []
    lines: list[str] = []
    for id_no in id_nos:
        person = people.get(id_no)
        name = person["name"] if person else "—"
        up_edges = upstream_edges_of_child(conn, id_no)[:per_person_limit]
        down_edges = child_edges_of_parent(conn, id_no)[:per_person_limit]
        if not up_edges and not down_edges:
            continue
        lines.append(f"  - {name} {id_no} 關係：")
        for edge in up_edges:
            related = edge["related_id_no"] or "—"
            lines.append(
                f"    · 上層 {edge['related_name']} {related}（此人為 {edge['relation_type']}）"
                f" dup:{edge['duplicate_rows']}"
            )
        for edge in down_edges:
            child_id = edge["person_id_no"] or "—"
            child_name = edge["person_name"] or child_id
            lines.append(
                f"    · 底下 {edge['relation_type']} {child_name} {child_id} "
                f"dup:{edge['duplicate_rows']}"
            )
    return lines


def trace(
    conn: sqlite3.Connection,
    person: sqlite3.Row,
    household_limit: int,
    depth: int,
    max_nodes: int,
    per_node_limit: int,
    per_clue_limit: int,
) -> str:
    person_id = person["id_no"]
    upstream_edges = upstream_edges_of_child(conn, person_id)
    suspect_spouse_edges = [
        row for row in upstream_edges
        if len(upstream_edges) > 2
        and (row["marital_status"] or "") in {"有偶", "婚姻關係消滅", "離婚", "喪偶"}
        and not (row["related_id_no"] or "").strip()
    ]
    suspect_spouse_keys = {
        (row["relation_type"], row["related_name"], row["related_id_no"] or "")
        for row in suspect_spouse_edges
    }
    parent_upstream_edges = [
        row for row in upstream_edges
        if (row["relation_type"], row["related_name"], row["related_id_no"] or "") not in suspect_spouse_keys
    ]
    parent_ids = sorted({row["related_id_no"] for row in parent_upstream_edges if row["related_id_no"]})
    child_edges = child_edges_of_parent(conn, person_id)
    child_ids = sorted({row["person_id_no"] for row in child_edges if row["person_id_no"]})
    sibling_rows = sibling_nodes(conn, parent_ids, person_id)
    non_core_parent_edges = raw_non_core_edges_of_parents(parent_ids)
    raw_person_edges = raw_context_edges([person_id])

    ids = [person_id]
    ids.extend(parent_ids)
    ids.extend(child_ids)
    ids.extend([row["person_id_no"] for row in sibling_rows])
    ids.extend([row["person_id_no"] for row in non_core_parent_edges])
    contact_map = contacts(conn, sorted(set(ids)))
    parent_names = sorted({row["related_name"] for row in parent_upstream_edges if row["related_name"]})
    context_contact_values = [
        row["value"]
        for rows in contact_map.values()
        for row in rows
        if row["kind"] in {"address", "phone", "mobile"}
    ]
    name_only_edges = scoped_name_only_child_edges(
        conn,
        parent_names,
        ids,
        context_contact_values,
    )
    name_only_ids = [row["person_id_no"] for row in name_only_edges if row["person_id_no"]]
    if name_only_ids:
        ids.extend(name_only_ids)
        contact_map = contacts(conn, sorted(set(ids)))
    relation_people = people_by_ids(conn, sorted(set(ids)))

    child_addresses = [
        row["value"]
        for child_id in child_ids
        for row in contact_map.get(child_id, [])
        if row["kind"] == "address"
    ]
    same_address_people = people_by_address(conn, sorted(set(child_addresses)), household_limit)
    nodes, events, people, multihop_contacts = run_multihop_trace(
        conn,
        person,
        depth=depth,
        max_nodes=max_nodes,
        per_node_limit=per_node_limit,
        per_clue_limit=per_clue_limit,
    )
    ranked_addresses = ranked_contact_values(nodes, multihop_contacts, "address")
    ranked_mobiles = ranked_contact_values(nodes, multihop_contacts, "mobile")
    ranked_phones = ranked_contact_values(nodes, multihop_contacts, "phone")
    call_lines = call_priority(people, multihop_contacts, person_id)
    key_relation_ids = [person_id]
    key_relation_ids.extend(parent_ids)
    key_relation_ids.extend(child_ids)
    key_relation_ids.extend([row["person_id_no"] for row in sibling_rows])
    key_relation_ids.extend(name_only_ids)
    key_relation_ids.extend([row["person_id_no"] for row in non_core_parent_edges])
    key_relation_ids.extend([
        id_no
        for id_no, info in sorted(nodes.items(), key=lambda item: (item[1]["depth"], item[0]))
        if info["depth"] <= 2
    ])
    people.update(people_by_ids(conn, sorted(set(key_relation_ids))))
    relation_summary = family_edge_summary(conn, people, sorted(set(key_relation_ids)))

    lines = [
        "HousePro 家戶圈追蹤 dry-run",
        "=" * 34,
        "定位：親屬/同址/同電話只能作為可能家戶、曾經戶籍、可撥打線索，不可直接回填。",
        "",
        f"本人候選：{format_person(person, contact_map)}",
        "",
        "上層父母/長輩關係邊：",
    ]
    if not parent_upstream_edges:
        lines.append("  — 無上層關係邊")
    else:
        for edge in parent_upstream_edges:
            parent_id = edge["related_id_no"] or "—"
            parent = relation_people.get(parent_id)
            parent_contacts = " | ".join(contact_lines(contact_map.get(parent_id, []))) or "無 active 聯絡方式"
            parent_birth = birthday_text(parent)
            age_note = generation_note(person, parent, "父母/上層")
            lines.append(
                f"  - {edge['related_name']} {parent_id}{parent_birth}（本人為其 {edge['relation_type']}）"
                f"{age_note}"
                f" dup:{edge['duplicate_rows']}｜{parent_contacts}"
            )

    lines.extend(["", "婚姻狀態/配偶姓名線索："])
    if not suspect_spouse_edges:
        lines.append("  — 無")
    else:
        for edge in suspect_spouse_edges:
            lines.append(
                f"  - {edge['related_name']}（配偶線索；婚姻狀態:{edge['marital_status']}；"
                f"原始稱謂欄:{edge['relation_type']}；需以 HousePro 右鍵夫妻關係、地址、子女、電話複核）"
            )

    lines.extend(["", "同上層兄弟姊妹 / 家戶圈人物："])
    if not sibling_rows:
        lines.append("  — 無")
    else:
        for node in sibling_rows:
            node_id = node["person_id_no"]
            node_person = relation_people.get(node_id)
            node_contacts = " | ".join(contact_lines(contact_map.get(node_id, []))) or "無 active 聯絡方式"
            lines.append(
                f"  - {node['person_name'] or '—'} {node_id}{birthday_text(node_person)} "
                f"shared_parents:{node['shared_parent_count']} tier:{node['best_source_tier'] or '—'}"
            )
            lines.append(f"    上層邊：{node['parent_edges']}")
            lines.append(f"    聯絡：{node_contacts}")

    lines.extend(["", "缺父母 ID 但同家戶可收斂的關係邊："])
    if not name_only_edges:
        lines.append("  — 無")
    else:
        for edge in name_only_edges:
            child_id = edge["person_id_no"] or "—"
            child_name = edge["person_name"] or child_id
            child_person = relation_people.get(child_id)
            child_contacts = " | ".join(contact_lines(contact_map.get(child_id, []))) or "無 active 聯絡方式"
            lines.append(
                f"  - {child_name} {child_id}{birthday_text(child_person)}（此人為 {edge['related_name']} 的 {edge['relation_type']}，"
                f"父母ID缺漏）dup:{edge['duplicate_rows']}｜{child_contacts}"
            )

    lines.extend(["", "同父母完整 ID 但非子女稱謂的家戶邊："])
    if not non_core_parent_edges:
        lines.append("  — 無")
    else:
        for edge in non_core_parent_edges:
            member_id = edge["person_id_no"] or "—"
            member_name = edge["person_name"] or member_id
            member_person = relation_people.get(member_id)
            member_contacts = " | ".join(contact_lines(contact_map.get(member_id, []))) or "無 active 聯絡方式"
            lines.append(
                f"  - {member_name} {member_id}{birthday_text(member_person)}（{edge['relation_type'] or '—'} → "
                f"{edge['related_name']} {edge['related_id_no'] or '—'}）"
                f" dup:{edge['duplicate_rows']}｜{member_contacts}"
            )

    lines.extend(["", "本人原始關係補查（家戶/婚姻/非標準稱謂）："])
    if not raw_person_edges:
        lines.append("  — 無")
    else:
        for edge in raw_person_edges:
            person_label = f"{edge['person_name'] or edge['person_id_no']} {edge['person_id_no']}"
            related_id = edge["related_id_no"] or "—"
            if edge["direction"] == "out":
                lines.append(
                    f"  - {person_label}（{edge['relation_type'] or '—'} → "
                    f"{edge['related_name'] or '—'} {related_id}）dup:{edge['duplicate_rows']}"
                )
            else:
                lines.append(
                    f"  - 反向：{person_label}（{edge['relation_type'] or '—'} → "
                    f"{edge['related_name'] or '—'} {related_id}）dup:{edge['duplicate_rows']}"
                )

    lines.extend(["", "下層兒女 / 晚輩關係邊："])
    if not child_edges:
        lines.append("  — 無")
    else:
        for edge in child_edges:
            child_id = edge["person_id_no"] or "—"
            child_name = edge["person_name"] or child_id
            child_person = relation_people.get(child_id)
            child_contacts = " | ".join(contact_lines(contact_map.get(child_id, []))) or "無 active 聯絡方式"
            lines.append(
                f"  - {edge['relation_type']} {child_name} {child_id}{birthday_text(child_person)} "
                f"{generation_note(child_person, person, '子女/晚輩')}"
                f"dup:{edge['duplicate_rows']}｜{child_contacts}"
            )

    lines.extend(["", "下層兒女地址反查同地址家戶："])
    if not same_address_people:
        lines.append("  — 無")
    else:
        for row in same_address_people:
            lines.append(f"  - {row['address']}｜{row['name']} {row['id_no']} tier:{row['best_source_tier']}")

    lines.extend(["", f"多層線索圖（depth={depth}, nodes={len(nodes)}, events={len(events)}）："])
    for id_no, info in sorted(nodes.items(), key=lambda item: (item[1]["depth"], item[0]))[:max_nodes]:
        p = people.get(id_no)
        name = p["name"] if p else "—"
        tier = p["best_source_tier"] if p else "—"
        reason = "；".join(info["reasons"][:3])
        lines.append(f"  - L{info['depth']} {name} {id_no} tier:{tier}｜{reason}")

    lines.extend(["", "人物底下關係邊（用稱謂找下一層，但仍需地址/電話交叉驗證）："])
    if not relation_summary:
        lines.append("  — 無")
    else:
        lines.extend(relation_summary[:80])

    lines.extend(["", "可能曾經地址 / 家戶地址排名："])
    if not ranked_addresses:
        lines.append("  — 無")
    else:
        for value, score, ids in ranked_addresses[:10]:
            names = [people.get(id_no)["name"] if people.get(id_no) else id_no for id_no in ids[:5]]
            lines.append(f"  - score:{score} {value}｜{', '.join(names)}")

    lines.extend(["", "電話線索排名："])
    phone_rank = ranked_mobiles[:8] + ranked_phones[:8]
    if not phone_rank:
        lines.append("  — 無")
    else:
        for value, score, ids in phone_rank[:12]:
            names = [people.get(id_no)["name"] if people.get(id_no) else id_no for id_no in ids[:5]]
            value_display = phone_display_value(value)
            digits = re.sub(r"\D", "", value)
            tag = "公司/總機可能" if "#" in value else "可撥打"
            for prefix, label in KNOWN_SWITCHBOARDS.items():
                if digits.startswith(prefix):
                    tag = label
                    break
            lines.append(f"  - score:{score} {value_display}｜{tag}｜{', '.join(names)}")

    lines.extend(["", "建議撥打順序："])
    if not call_lines:
        lines.append("  — 無")
    else:
        for line in call_lines:
            lines.append(f"  - {line}")

    lines.extend([
        "",
        "人工建議：",
        "- 優先撥打有手機的關係人，其次同地址家戶電話，再來才是公司/總機電話。",
        "- 詢問本人目前電話 / 現住址 / 是否仍在該戶籍圈。",
        "- 未經官方或人工確認，不回填 land_master.db。",
    ])
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Trace HousePro household leads")
    parser.add_argument("query", help="姓名或身分證")
    parser.add_argument("--candidate", type=int, default=1, help="使用第幾個候選，從 1 開始")
    parser.add_argument("--limit", type=int, default=10, help="姓名候選上限")
    parser.add_argument("--household-limit", type=int, default=30, help="同地址家戶顯示上限")
    parser.add_argument("--depth", type=int, default=2, help="多層線索圖深度，預設 2")
    parser.add_argument("--max-nodes", type=int, default=80, help="多層線索圖節點上限")
    parser.add_argument("--per-node-limit", type=int, default=60, help="每個節點關係邊上限")
    parser.add_argument("--per-clue-limit", type=int, default=20, help="每個同地址/同電話線索擴展上限")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    with connect() as conn:
        candidates = person_candidates(conn, args.query, args.limit)
        if not candidates:
            raise SystemExit("查無候選")
        idx = args.candidate - 1
        if idx < 0 or idx >= len(candidates):
            raise SystemExit(f"candidate out of range: 1-{len(candidates)}")
        print(
            trace(
                conn,
                candidates[idx],
                args.household_limit,
                args.depth,
                args.max_nodes,
                args.per_node_limit,
                args.per_clue_limit,
            )
        )


if __name__ == "__main__":
    main()
