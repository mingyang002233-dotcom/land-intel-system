#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only quality audit for land_master_enrichment.

This script does not modify SQLite. It checks the enrichment/display layer for
conditions that could confuse /地主 display or future identity promotion.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "database" / "land_master.db"
DEFAULT_OUT_DIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")
ROC_ID_RE = re.compile(r"^[A-Z][12][0-9]{8}$")
GENERIC_OWNER_SUFFIXES = ("先生", "小姐", "女士", "太太")


def clean(raw: object) -> str:
    return str(raw or "").strip()


def norm_id(raw: object) -> str:
    return re.sub(r"\s+", "", clean(raw)).upper()


def is_full_roc_id(raw: object) -> bool:
    return bool(ROC_ID_RE.match(norm_id(raw)))


def first_cjk(raw: object) -> str:
    s = clean(raw)
    return s[0] if s else ""


def is_generic_owner_name(raw: object) -> bool:
    s = clean(raw)
    return any(s.endswith(suffix) and len(s) <= 4 for suffix in GENERIC_OWNER_SUFFIXES)


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (name,),
    ).fetchone())


def rows_to_csv(rows: list[dict[str, object]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    headers = list(rows[0].keys())
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def fetch_enrichment(conn: sqlite3.Connection) -> list[dict[str, object]]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(
        """
        SELECT
            e.enrichment_id,
            e.land_master_id,
            e.source,
            e.confidence,
            e.status,
            e.enriched_name,
            e.enriched_id_full,
            e.enriched_phone,
            e.enriched_address,
            e.enriched_mobile,
            e.enriched_landline,
            e.enriched_company_phone,
            e.enriched_secondary_address,
            e.candidate_name,
            e.candidate_id_full,
            e.candidate_phone,
            e.candidate_address,
            e.evidence_note,
            e.batch_id,
            e.created_at,
            e.updated_at,
            lm.owner_name AS raw_owner_name,
            lm.owner_id_full AS raw_owner_id_full,
            lm.owner_id_masked AS raw_owner_id_masked,
            lm.phone AS raw_phone,
            lm.address AS raw_address,
            lm.city,
            lm.district,
            lm.section_raw,
            lm.sub_section,
            lm.land_no_raw,
            lm.reg_seq,
            lm.reg_date,
            lm.sys_status,
            CASE WHEN active.id IS NULL THEN 0 ELSE 1 END AS in_active_view
        FROM land_master_enrichment e
        LEFT JOIN land_master lm ON lm.id = e.land_master_id
        LEFT JOIN land_master_active active ON active.id = e.land_master_id
        ORDER BY e.enrichment_id
        """
    )]


def add_issue(issues: list[dict[str, object]], row: dict[str, object], issue: str, severity: str, detail: str) -> None:
    issues.append({
        "severity": severity,
        "issue": issue,
        "detail": detail,
        "enrichment_id": row.get("enrichment_id"),
        "land_master_id": row.get("land_master_id"),
        "source": row.get("source"),
        "confidence": row.get("confidence"),
        "raw_owner_name": row.get("raw_owner_name"),
        "raw_owner_id_full": row.get("raw_owner_id_full"),
        "enriched_name": row.get("enriched_name"),
        "enriched_id_full": row.get("enriched_id_full"),
        "candidate_name": row.get("candidate_name"),
        "candidate_id_full": row.get("candidate_id_full"),
        "city": row.get("city"),
        "district": row.get("district"),
        "section_raw": row.get("section_raw"),
        "sub_section": row.get("sub_section"),
        "land_no_raw": row.get("land_no_raw"),
        "reg_seq": row.get("reg_seq"),
    })


def audit(rows: list[dict[str, object]]) -> tuple[dict[str, object], list[dict[str, object]]]:
    issues: list[dict[str, object]] = []
    active_rows = [r for r in rows if clean(r.get("status")) == "active"]

    by_land_active: dict[int, list[dict[str, object]]] = {}
    by_full_id_names: dict[str, set[str]] = {}
    source_counts = Counter()
    confidence_counts = Counter()

    for row in rows:
        source_counts[clean(row.get("source")) or "(blank)"] += 1
        confidence_counts[clean(row.get("confidence")) or "(blank)"] += 1
        if clean(row.get("status")) == "active":
            by_land_active.setdefault(int(row.get("land_master_id") or 0), []).append(row)

        enriched_id = norm_id(row.get("enriched_id_full"))
        candidate_id = norm_id(row.get("candidate_id_full"))
        raw_id = norm_id(row.get("raw_owner_id_full"))
        row_id = enriched_id or candidate_id

        if enriched_id and not is_full_roc_id(enriched_id):
            add_issue(issues, row, "invalid_enriched_id_full", "high", f"enriched_id_full={enriched_id}")
        if candidate_id and not is_full_roc_id(candidate_id):
            add_issue(issues, row, "invalid_candidate_id_full", "medium", f"candidate_id_full={candidate_id}")
        if raw_id and is_full_roc_id(raw_id) and enriched_id and is_full_roc_id(enriched_id) and raw_id != enriched_id:
            add_issue(issues, row, "raw_full_id_conflict", "critical", f"raw={raw_id} enriched={enriched_id}")

        raw_surname = first_cjk(row.get("raw_owner_name"))
        enriched_name = clean(row.get("enriched_name"))
        candidate_name = clean(row.get("candidate_name"))
        compare_name = enriched_name or candidate_name
        if raw_surname and compare_name and raw_surname != first_cjk(compare_name):
            add_issue(issues, row, "surname_mismatch", "high", f"raw={row.get('raw_owner_name')} candidate={compare_name}")

        if clean(row.get("status")) == "active" and int(row.get("in_active_view") or 0) == 0:
            add_issue(issues, row, "active_enrichment_not_in_active_view", "medium", "land_master row is archived/sold/missing from land_master_active")

        if not row_id and not any(clean(row.get(k)) for k in (
            "enriched_phone", "enriched_mobile", "enriched_landline", "enriched_company_phone",
            "enriched_address", "enriched_secondary_address",
        )):
            add_issue(issues, row, "empty_enrichment_payload", "medium", "no ID/contact/address payload")

        if clean(row.get("source")) == "same_name_core_address_match":
            if not candidate_id and not enriched_id:
                add_issue(issues, row, "same_name_missing_full_id", "high", "same-name core-address enrichment without full ID")
            if candidate_name and clean(row.get("raw_owner_name")) and candidate_name != clean(row.get("raw_owner_name")):
                add_issue(issues, row, "same_name_source_name_differs", "medium", f"raw={row.get('raw_owner_name')} candidate={candidate_name}")

        if row_id and is_full_roc_id(row_id):
            raw_name = clean(row.get("raw_owner_name"))
            if raw_name and not is_generic_owner_name(raw_name):
                by_full_id_names.setdefault(row_id, set()).add(raw_name)

    for land_master_id, group in by_land_active.items():
        if land_master_id == 0:
            continue
        if len(group) > 1:
            distinct_ids = sorted({norm_id(r.get("enriched_id_full")) or norm_id(r.get("candidate_id_full")) for r in group if norm_id(r.get("enriched_id_full")) or norm_id(r.get("candidate_id_full"))})
            add_issue(
                issues,
                group[-1],
                "multiple_active_enrichments_same_land_master_id",
                "medium",
                f"active enrichment rows={len(group)} distinct_ids={','.join(distinct_ids)}",
            )

    for full_id, names in by_full_id_names.items():
        names.discard("")
        if len(names) > 1:
            sample = next(r for r in active_rows if (norm_id(r.get("enriched_id_full")) or norm_id(r.get("candidate_id_full"))) == full_id)
            add_issue(
                issues,
                sample,
                "same_enriched_id_multiple_raw_names",
                "medium",
                f"{full_id} raw_names={','.join(sorted(names)[:8])}",
            )

    summary = {
        "total_rows": len(rows),
        "active_rows": len(active_rows),
        "source_counts": dict(source_counts),
        "confidence_counts": dict(confidence_counts),
        "issue_counts": dict(Counter(i["issue"] for i in issues)),
        "severity_counts": dict(Counter(i["severity"] for i in issues)),
    }
    return summary, issues


def write_summary(summary: dict[str, object], issues: list[dict[str, object]], path: Path) -> None:
    lines = [
        "# 補強層品質稽核",
        "",
        f"- total_rows: {summary['total_rows']:,}",
        f"- active_rows: {summary['active_rows']:,}",
        "",
        "## Source Counts",
    ]
    for key, value in summary["source_counts"].items():
        lines.append(f"- {key}: {value:,}")
    lines.extend(["", "## Confidence Counts"])
    for key, value in summary["confidence_counts"].items():
        lines.append(f"- {key}: {value:,}")
    lines.extend(["", "## Severity Counts"])
    for key, value in summary["severity_counts"].items():
        lines.append(f"- {key}: {value:,}")
    lines.extend(["", "## Issue Counts"])
    for key, value in summary["issue_counts"].items():
        lines.append(f"- {key}: {value:,}")
    lines.extend([
        "",
        "## Notes",
        "- This is read-only. No SQLite rows were modified.",
        "- Medium issues are review signals, not automatic errors.",
        "- raw land_master remains authoritative; enrichment is display/analysis layer.",
        "",
        "## Sample Issues",
    ])
    for row in issues[:30]:
        lines.append(
            f"- [{row['severity']}] {row['issue']} LM#{row['land_master_id']} "
            f"{row.get('raw_owner_name') or ''} {row.get('city') or ''}{row.get('district') or ''}"
            f"{row.get('section_raw') or ''}{row.get('land_no_raw') or ''}: {row['detail']}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit land_master_enrichment quality")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    detail_path = args.out_dir / f"補強層品質稽核_issues_{stamp}.csv"
    summary_path = args.out_dir / f"補強層品質稽核_摘要_{stamp}.md"
    with sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=30) as conn:
        if not table_exists(conn, "land_master_enrichment"):
            raise RuntimeError("missing land_master_enrichment")
        rows = fetch_enrichment(conn)
    summary, issues = audit(rows)
    rows_to_csv(issues, detail_path)
    write_summary(summary, issues, summary_path)
    print("land_master_enrichment quality audit")
    print(f"db={args.db}")
    print(f"rows={summary['total_rows']:,} active={summary['active_rows']:,}")
    print(f"severity_counts={summary['severity_counts']}")
    print(f"issue_counts={summary['issue_counts']}")
    print(f"summary={summary_path}")
    print(f"details={detail_path}")
    print("read-only: no SQLite writes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
