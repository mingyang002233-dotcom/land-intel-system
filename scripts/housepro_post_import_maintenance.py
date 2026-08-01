#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Post-import maintenance for HousePro / transcript identity workflows.

Default mode is conservative:
- check source/cache row counts
- ensure relationship indexes exist
- run strict identity dry-run report

It does not rebuild expensive caches or write enrichment rows unless requested.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = PROJECT_ROOT / "reports" / "housepro_post_import"

ACTIVE_V2_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
HOUSEPRO_SYNC_DB = PROJECT_ROOT / "database" / "housepro_sync.db"
IDENTITY_SEARCH_DB = PROJECT_ROOT / "database" / "housepro_identity_search.db"
ADDRESS_SEARCH_DB = PROJECT_ROOT / "database" / "housepro_address_search.db"
DERIVED_INTEL_DB = PROJECT_ROOT / "database" / "housepro_derived_intel.db"
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"


def count_rows(db_path: Path, table: str) -> int | None:
    if not db_path.exists():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def db_mtime(db_path: Path) -> str | None:
    if not db_path.exists():
        return None
    return datetime.fromtimestamp(db_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")


def run_command(cmd: list[str], apply: bool = True) -> dict[str, object]:
    started = time.time()
    if not apply:
        return {"cmd": cmd, "skipped": True, "seconds": 0}
    proc = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    return {
        "cmd": cmd,
        "returncode": proc.returncode,
        "seconds": round(time.time() - started, 2),
        "output_tail": "\n".join(proc.stdout.splitlines()[-30:]),
    }


def source_status() -> dict[str, object]:
    return {
        "active_people": count_rows(ACTIVE_V2_DB, "active_people"),
        "active_contact_methods": count_rows(ACTIVE_V2_DB, "active_contact_methods"),
        "active_relationship_edges": count_rows(ACTIVE_V2_DB, "active_relationship_edges"),
        "active_relationship_contact_methods": count_rows(ACTIVE_V2_DB, "active_relationship_contact_methods"),
        "raw_relationships": count_rows(HOUSEPRO_SYNC_DB, "relationships"),
        "identity_search": count_rows(IDENTITY_SEARCH_DB, "identity_search"),
        "address_search": count_rows(ADDRESS_SEARCH_DB, "address_search"),
        "derived_family_slots": count_rows(DERIVED_INTEL_DB, "family_slots"),
        "derived_spouse_edges": count_rows(DERIVED_INTEL_DB, "spouse_edges"),
        "derived_parent_child_edges": count_rows(DERIVED_INTEL_DB, "parent_child_edges"),
        "derived_household_edges": count_rows(DERIVED_INTEL_DB, "household_edges"),
        "derived_contact_methods_ext": count_rows(DERIVED_INTEL_DB, "contact_methods_ext"),
        "derived_id_quality": count_rows(DERIVED_INTEL_DB, "id_quality"),
        "derived_web_results_staging": count_rows(DERIVED_INTEL_DB, "web_query_results_staging"),
        "derived_relationship_id_candidates": count_rows(DERIVED_INTEL_DB, "relationship_id_candidates"),
        "land_master_enrichment": count_rows(LAND_MASTER_DB, "land_master_enrichment"),
        "land_master_identity_candidates": count_rows(LAND_MASTER_DB, "land_master_identity_candidates"),
        "db_mtime": {
            "housepro_active_v2": db_mtime(ACTIVE_V2_DB),
            "housepro_sync": db_mtime(HOUSEPRO_SYNC_DB),
            "identity_search": db_mtime(IDENTITY_SEARCH_DB),
            "address_search": db_mtime(ADDRESS_SEARCH_DB),
            "housepro_derived_intel": db_mtime(DERIVED_INTEL_DB),
            "land_master": db_mtime(LAND_MASTER_DB),
        },
    }


def write_report(payload: dict[str, object]) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"post_import_maintenance_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="HousePro post-import maintenance")
    parser.add_argument("--rebuild-caches", action="store_true", help="rebuild identity/address search cache DBs")
    parser.add_argument("--skip-strict-dry-run", action="store_true", help="do not run strict identity dry-run")
    parser.add_argument("--skip-candidate-dry-run", action="store_true", help="do not run candidate review dry-run")
    parser.add_argument("--apply-strict", action="store_true", help="apply strict identity matches to enrichment layer")
    parser.add_argument("--apply-candidates", action="store_true", help="insert candidate review rows")
    parser.add_argument("--skip-relationship-id-candidates", action="store_true", help="do not rebuild master-scoped relationship ID candidates")
    parser.add_argument("--apply-relationship-id-candidates", action="store_true", help="write master-scoped relationship ID candidates")
    parser.add_argument("--strict-limit", type=int, default=100, help="actionable strict matches to collect")
    parser.add_argument("--candidate-limit", type=int, default=100, help="candidate review rows to collect")
    parser.add_argument("--scan-limit", type=int, default=80000, help="land_master rows to scan for strict match")
    parser.add_argument("--candidate-scan-limit", type=int, default=20000, help="land_master rows to scan for candidate review")
    parser.add_argument("--skip-derived-status", action="store_true", help="do not print HousePro derived-intel status")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    payload: dict[str, object] = {
        "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": {
            "rebuild_caches": args.rebuild_caches,
            "skip_strict_dry_run": args.skip_strict_dry_run,
            "skip_candidate_dry_run": args.skip_candidate_dry_run,
            "apply_strict": args.apply_strict,
            "apply_candidates": args.apply_candidates,
            "skip_relationship_id_candidates": args.skip_relationship_id_candidates,
            "apply_relationship_id_candidates": args.apply_relationship_id_candidates,
            "strict_limit": args.strict_limit,
            "candidate_limit": args.candidate_limit,
            "scan_limit": args.scan_limit,
            "candidate_scan_limit": args.candidate_scan_limit,
        },
        "before": source_status(),
        "commands": [],
    }

    commands: list[dict[str, object]] = payload["commands"]  # type: ignore[assignment]

    if args.rebuild_caches:
        commands.append(run_command([sys.executable, "scripts/build_housepro_identity_search.py", "--rebuild"]))
        commands.append(run_command([sys.executable, "scripts/build_housepro_address_search.py", "--rebuild"]))

    commands.append(run_command([sys.executable, "scripts/migration_housepro_derived_intel.py"]))
    if not args.skip_derived_status:
        commands.append(run_command([sys.executable, "scripts/housepro_derived_status.py"]))

    commands.append(run_command([sys.executable, "scripts/migration_housepro_relationship_indexes.py", "--apply"]))

    if not args.skip_strict_dry_run:
        strict_cmd = [
            sys.executable,
            "scripts/strict_master_housepro_identity_match.py",
            "--limit",
            str(args.strict_limit),
            "--scan-limit",
            str(args.scan_limit),
            "--report-only",
        ]
        if args.apply_strict:
            strict_cmd.append("--apply")
        commands.append(run_command(strict_cmd))

    if not args.skip_candidate_dry_run:
        candidate_cmd = [
            sys.executable,
            "scripts/identity_candidate_review.py",
            "--limit",
            str(args.candidate_limit),
            "--scan-limit",
            str(args.candidate_scan_limit),
        ]
        if args.apply_candidates:
            candidate_cmd.append("--apply")
        commands.append(run_command(candidate_cmd))

    if not args.skip_relationship_id_candidates:
        relationship_cmd = [
            sys.executable,
            "scripts/build_master_relationship_id_candidates.py",
            "--show",
            "0",
        ]
        if args.apply_relationship_id_candidates:
            relationship_cmd.extend(["--apply", "--replace"])
        commands.append(run_command(relationship_cmd))

    payload["after"] = source_status()
    payload["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report = write_report(payload)

    failed = [cmd for cmd in commands if cmd.get("returncode") not in (None, 0)]
    print("HousePro post-import maintenance")
    print(f"report={report}")
    print(f"before={payload['before']}")
    print(f"after={payload['after']}")
    if failed:
        print(f"failed_commands={len(failed)}")
        raise SystemExit(1)
    print("status=ok")


if __name__ == "__main__":
    main()
