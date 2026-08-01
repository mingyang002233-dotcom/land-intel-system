#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build master-scoped HousePro relationship ID candidates.

This is a derived Layer 2 helper. It only starts from people already anchored
by the master list/enrichment view, then resolves missing IDs for core family
relations by indexed HousePro lookups. It never writes land_master raw rows.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
ACTIVE_V2_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
DERIVED_DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"

ROC_ID_RE = re.compile(r"^[A-Z][0-9]{9}$")
SOURCE = "master_scoped_relationship_resolution"


@dataclass(frozen=True)
class MissingRelation:
    source_edge_table: str
    source_edge_id: int
    anchor_id_no: str
    anchor_name: str
    relation_type: str
    related_name: str


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def connect_rw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=60)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_id(value: str | None) -> str:
    value = (value or "").strip().upper()
    return value if ROC_ID_RE.match(value) else ""


def master_people(limit: int | None = None) -> dict[str, str]:
    sql = """
        SELECT display_owner_id_full AS id_no, display_owner_name AS name
        FROM land_master_enriched_active
        WHERE COALESCE(display_owner_id_full, '') <> ''
        UNION
        SELECT owner_id_full AS id_no, owner_name AS name
        FROM land_master_active
        WHERE COALESCE(owner_id_full, '') <> ''
    """
    if limit:
        sql = f"SELECT * FROM ({sql}) LIMIT {int(limit)}"
    people: dict[str, str] = {}
    with connect_ro(LAND_MASTER_DB) as conn:
        for row in conn.execute(sql):
            id_no = normalize_id(row["id_no"])
            if id_no and id_no not in people:
                people[id_no] = (row["name"] or "").strip()
    return people


def missing_relations(derived: sqlite3.Connection, anchors: dict[str, str]) -> list[MissingRelation]:
    if not anchors:
        return []
    anchor_ids = set(anchors)
    out: list[MissingRelation] = []

    for row in derived.execute(
        """
        SELECT edge_id, person_id_no, person_name, spouse_name
        FROM spouse_edges
        WHERE COALESCE(spouse_id_no, '') = ''
          AND COALESCE(spouse_name, '') <> ''
          AND COALESCE(person_id_no, '') <> ''
        """
    ):
        anchor = normalize_id(row["person_id_no"])
        if anchor in anchor_ids:
            out.append(
                MissingRelation(
                    "spouse_edges",
                    int(row["edge_id"]),
                    anchor,
                    (row["person_name"] or anchors.get(anchor) or "").strip(),
                    "配偶",
                    row["spouse_name"].strip(),
                )
            )

    for row in derived.execute(
        """
        SELECT edge_id, child_id_no, child_name, parent_id_no, parent_name, parent_role_hint
        FROM parent_child_edges
        WHERE COALESCE(parent_name, '') <> '' OR COALESCE(child_name, '') <> ''
        """
    ):
        child_id = normalize_id(row["child_id_no"])
        parent_id = normalize_id(row["parent_id_no"])
        if child_id in anchor_ids and not parent_id and (row["parent_name"] or "").strip():
            parent_role = row["parent_role_hint"] or "父母/上層"
            if str(parent_role).startswith("slot"):
                parent_role = "父母/上層"
            out.append(
                MissingRelation(
                    "parent_child_edges",
                    int(row["edge_id"]),
                    child_id,
                    (row["child_name"] or anchors.get(child_id) or "").strip(),
                    parent_role,
                    row["parent_name"].strip(),
                )
            )
        if parent_id in anchor_ids and not child_id and (row["child_name"] or "").strip():
            out.append(
                MissingRelation(
                    "parent_child_edges",
                    int(row["edge_id"]),
                    parent_id,
                    (row["parent_name"] or anchors.get(parent_id) or "").strip(),
                    "子女",
                    row["child_name"].strip(),
                )
            )

    for row in derived.execute(
        """
        SELECT edge_id, person_id_no, person_name, sibling_id_no, sibling_name
        FROM sibling_edges
        WHERE COALESCE(sibling_id_no, '') = ''
          AND COALESCE(sibling_name, '') <> ''
          AND COALESCE(person_id_no, '') <> ''
        """
    ):
        anchor = normalize_id(row["person_id_no"])
        if anchor in anchor_ids:
            out.append(
                MissingRelation(
                    "sibling_edges",
                    int(row["edge_id"]),
                    anchor,
                    (row["person_name"] or anchors.get(anchor) or "").strip(),
                    "兄弟姐妹",
                    row["sibling_name"].strip(),
                )
            )

    return out


def active_name_candidate_count(active: sqlite3.Connection, name: str) -> int:
    count = active.execute(
        "SELECT COUNT(*) FROM active_people WHERE name_norm = ?",
        (name,),
    ).fetchone()[0]
    if count:
        return int(count)
    return int(
        active.execute(
            "SELECT COUNT(*) FROM active_people WHERE name = ?",
            (name,),
        ).fetchone()[0]
    )


def active_name_candidate_counts(active: sqlite3.Connection, names: set[str]) -> dict[str, int]:
    if not names:
        return {}
    clean_names = sorted(name for name in names if name)
    counts = {name: 0 for name in clean_names}
    chunk_size = 500
    for idx in range(0, len(clean_names), chunk_size):
        chunk = clean_names[idx : idx + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        for row in active.execute(
            f"""
            SELECT name_norm AS name, COUNT(*) AS candidate_count
            FROM active_people INDEXED BY idx_ap_name_norm
            WHERE name_norm IN ({placeholders})
            GROUP BY name_norm
            """,
            chunk,
        ):
            counts[row["name"]] = int(row["candidate_count"])
    missing = [name for name, count in counts.items() if count == 0]
    for idx in range(0, len(missing), chunk_size):
        chunk = missing[idx : idx + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        for row in active.execute(
            f"""
            SELECT name, COUNT(*) AS candidate_count
            FROM active_people
            WHERE name IN ({placeholders})
            GROUP BY name
            """,
            chunk,
        ):
            counts[row["name"]] = int(row["candidate_count"])
    return counts


def active_name_candidates(active: sqlite3.Connection, name: str, limit: int) -> list[sqlite3.Row]:
    rows = active.execute(
        """
        SELECT id_no, name, birthday, best_source_tier
        FROM active_people
        WHERE name_norm = ?
        LIMIT ?
        """,
        (name, limit),
    ).fetchall()
    if rows:
        return rows
    return active.execute(
        """
        SELECT id_no, name, birthday, best_source_tier
        FROM active_people
        WHERE name = ?
        LIMIT ?
        """,
        (name, limit),
    ).fetchall()


def contact_values(active: sqlite3.Connection, id_no: str) -> set[str]:
    rows = active.execute(
        """
        SELECT kind, value, COALESCE(normalized_value, value) AS key
        FROM active_contact_methods
        WHERE id_no = ?
        LIMIT 200
        """,
        (id_no,),
    ).fetchall()
    values: set[str] = set()
    for row in rows:
        key = (row["key"] or "").strip()
        if len(key) >= 5 and "#" not in key:
            values.add(key)
    return values


def direct_relation_hits(active: sqlite3.Connection, rel: MissingRelation, candidate_id: str) -> list[str]:
    hits: list[str] = []
    rows = active.execute(
        """
        SELECT relation_type, related_id_no, related_name
        FROM active_relationship_edges
        WHERE person_id_no = ?
          AND related_id_no = ?
        LIMIT 10
        """,
        (rel.anchor_id_no, candidate_id),
    ).fetchall()
    for row in rows:
        label = row["relation_type"] or "關係"
        target = row["related_id_no"] or row["related_name"] or ""
        hits.append(f"active:{label}->{target}")

    rows = active.execute(
        """
        SELECT relation_type, related_id_no, related_name
        FROM active_relationship_edges INDEXED BY idx_are_name_type_person
        WHERE related_name = ?
          AND person_id_no = ?
        LIMIT 10
        """,
        (rel.related_name, rel.anchor_id_no),
    ).fetchall()
    for row in rows:
        label = row["relation_type"] or "關係"
        target = row["related_id_no"] or row["related_name"] or ""
        hits.append(f"active-name:{label}->{target}")

    rows = active.execute(
        """
        SELECT relation_type
        FROM active_relationship_edges
        WHERE related_id_no = ?
          AND person_id_no = ?
        LIMIT 10
        """,
        (rel.anchor_id_no, candidate_id),
    ).fetchall()
    for row in rows:
        hits.append(f"active-reverse:{row['relation_type'] or '關係'}")
    return hits


def score_candidate(
    active: sqlite3.Connection,
    rel: MissingRelation,
    candidate: sqlite3.Row,
    candidate_count: int,
    anchor_contacts: set[str],
) -> tuple[int, str, list[str]]:
    evidence: list[str] = []
    score = 0
    candidate_id = normalize_id(candidate["id_no"])
    direct_hits = direct_relation_hits(active, rel, candidate_id)
    if direct_hits:
        score += 45
        evidence.extend(direct_hits[:3])
    overlap = sorted(anchor_contacts & contact_values(active, candidate_id))
    if overlap:
        score += 30
        evidence.append("同電話/地址:" + ",".join(overlap[:3]))
    if candidate_count == 1:
        score += 15
        evidence.append("同名唯一")
    elif candidate_count <= 5:
        score += 5
        evidence.append(f"同名候選{candidate_count}人")
    else:
        evidence.append(f"同名候選過多:{candidate_count}人")

    if score >= 75:
        confidence = "high"
    elif score >= 45:
        confidence = "medium"
    else:
        confidence = "low"
    return score, confidence, evidence


def build_candidates(
    anchor_limit: int | None,
    relation_limit: int | None,
    max_name_candidates: int,
) -> list[dict[str, object]]:
    anchors = master_people(anchor_limit)
    with connect_ro(DERIVED_DB) as derived, connect_ro(ACTIVE_V2_DB) as active:
        relations = missing_relations(derived, anchors)
        if relation_limit:
            relations = relations[:relation_limit]
        candidate_counts = active_name_candidate_counts(active, {rel.related_name for rel in relations})
        rows: list[dict[str, object]] = []
        contact_cache: dict[str, set[str]] = {}
        for rel in relations:
            candidate_count = candidate_counts.get(rel.related_name, 0)
            if candidate_count == 0:
                rows.append(
                    {
                        "relation": rel,
                        "candidate_count": 0,
                        "candidate_id": "",
                        "candidate_name": "",
                        "score": 0,
                        "confidence": "no_candidate",
                        "evidence": ["active_people查無同名候選"],
                    }
                )
                continue
            if candidate_count > max_name_candidates:
                rows.append(
                    {
                        "relation": rel,
                        "candidate_count": candidate_count,
                        "candidate_id": "",
                        "candidate_name": "",
                        "score": 0,
                        "confidence": "ambiguous",
                        "evidence": [f"同名候選過多:{candidate_count}人；需地址/電話/親屬反查縮小"],
                    }
                )
                continue
            if rel.anchor_id_no not in contact_cache:
                contact_cache[rel.anchor_id_no] = contact_values(active, rel.anchor_id_no)
            candidates = active_name_candidates(active, rel.related_name, max_name_candidates)
            for candidate in candidates[:10]:
                score, confidence, evidence = score_candidate(
                    active,
                    rel,
                    candidate,
                    candidate_count,
                    contact_cache[rel.anchor_id_no],
                )
                rows.append(
                    {
                        "relation": rel,
                        "candidate_count": candidate_count,
                        "candidate_id": normalize_id(candidate["id_no"]),
                        "candidate_name": (candidate["name"] or "").strip(),
                        "score": score,
                        "confidence": confidence,
                        "evidence": evidence,
                    }
                )
    return rows


def apply_rows(rows: list[dict[str, object]], batch_id: str, replace: bool) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with connect_rw(DERIVED_DB) as conn:
        if replace:
            conn.execute("UPDATE relationship_id_candidates SET status = 'superseded' WHERE source = ?", (SOURCE,))
        inserted = 0
        for row in rows:
            rel: MissingRelation = row["relation"]  # type: ignore[assignment]
            conn.execute(
                """
                INSERT OR REPLACE INTO relationship_id_candidates (
                    batch_id, created_at, status, source, anchor_id_no, anchor_name,
                    relation_type, related_name, candidate_related_id_no,
                    candidate_related_name, candidate_count, confidence, score,
                    evidence_json, evidence_note, source_edge_table, source_edge_id
                )
                VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    now,
                    SOURCE,
                    rel.anchor_id_no,
                    rel.anchor_name,
                    rel.relation_type,
                    rel.related_name,
                    row["candidate_id"],
                    row["candidate_name"],
                    row["candidate_count"],
                    row["confidence"],
                    row["score"],
                    json.dumps(row["evidence"], ensure_ascii=False),
                    "；".join(row["evidence"]),  # type: ignore[arg-type]
                    rel.source_edge_table,
                    rel.source_edge_id,
                ),
            )
            inserted += 1
        conn.commit()
    return inserted


def summarize(rows: list[dict[str, object]]) -> dict[str, object]:
    relation_count = len({(r["relation"].source_edge_table, r["relation"].source_edge_id) for r in rows})  # type: ignore[union-attr]
    by_conf: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for row in rows:
        rel: MissingRelation = row["relation"]  # type: ignore[assignment]
        by_conf[str(row["confidence"])] = by_conf.get(str(row["confidence"]), 0) + 1
        by_type[rel.relation_type] = by_type.get(rel.relation_type, 0) + 1
    return {
        "candidate_rows": len(rows),
        "missing_relation_edges": relation_count,
        "by_confidence": by_conf,
        "by_relation_type": by_type,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build master-scoped relationship ID candidates")
    parser.add_argument("--apply", action="store_true", help="write candidates into derived DB")
    parser.add_argument("--replace", action="store_true", help="supersede previous active rows for this source")
    parser.add_argument("--anchor-limit", type=int, help="limit master anchored people for testing")
    parser.add_argument("--relation-limit", type=int, help="limit missing relationship edges for testing")
    parser.add_argument("--max-name-candidates", type=int, default=20, help="do not expand names with more candidates")
    parser.add_argument("--show", type=int, default=20, help="print top N candidate rows")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    batch_id = f"relationship_id_candidates_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    rows = build_candidates(args.anchor_limit, args.relation_limit, args.max_name_candidates)
    summary = summarize(rows)
    print(json.dumps({"batch_id": batch_id, "apply": args.apply, **summary}, ensure_ascii=False, indent=2))
    for row in sorted(rows, key=lambda r: (str(r["confidence"]), -int(r["score"])))[: args.show]:
        rel: MissingRelation = row["relation"]  # type: ignore[assignment]
        print(
            f"{rel.anchor_name} {rel.anchor_id_no} | {rel.relation_type}:{rel.related_name} "
            f"=> {row['confidence']} score={row['score']} cand={row['candidate_id']} {row['candidate_name']} "
            f"ev={'；'.join(row['evidence'])}"
        )
    if args.apply:
        inserted = apply_rows(rows, batch_id=batch_id, replace=args.replace)
        print(f"[OK] inserted_or_replaced={inserted}")
    else:
        print("[DRY-RUN] no database writes; use --apply to write relationship_id_candidates")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
