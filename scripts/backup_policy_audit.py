#!/usr/bin/env python3
"""
Read-only backup and local artifact policy audit.

This script reports whether the LAND workspace follows the current retention
policy. It never deletes, moves, or writes DB data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MASTER_DIR = PROJECT_ROOT / "data/database"
INTEL_BACKUP_DIR = PROJECT_ROOT / "db/backups"
HOUSEPRO_DIR = PROJECT_ROOT / "database"
EVIDENCE_DIR = PROJECT_ROOT / "evidence/official"

GENERAL_MASTER_BACKUP_RE = re.compile(r"^land_master_backup_(\d{8}_\d{6})\.db$")
KEEP_GENERAL_MASTER = 5


@dataclass
class Finding:
    level: str
    title: str
    detail: str


def size_bytes(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def fmt_size(size: int) -> str:
    if size >= 1024**3:
        return f"{size / 1024**3:.1f}G"
    if size >= 1024**2:
        return f"{size / 1024**2:.1f}M"
    if size >= 1024:
        return f"{size / 1024:.1f}K"
    return f"{size}B"


def add(findings: list[Finding], level: str, title: str, detail: str) -> None:
    findings.append(Finding(level, title, detail))


def audit_master_backups(findings: list[Finding]) -> None:
    current = MASTER_DIR / "land_master.db"
    if current.exists():
        add(findings, "ok", "current land_master.db", fmt_size(size_bytes(current)))
    else:
        add(findings, "error", "current land_master.db missing", str(current))

    general: list[tuple[str, Path]] = []
    named: list[Path] = []
    for path in MASTER_DIR.glob("land_master_backup_*.db"):
        match = GENERAL_MASTER_BACKUP_RE.match(path.name)
        if match:
            general.append((match.group(1), path))
        else:
            named.append(path)
    general.sort(key=lambda item: item[0], reverse=True)
    stale = general[KEEP_GENERAL_MASTER:]
    add(
        findings,
        "ok" if len(general) <= KEEP_GENERAL_MASTER else "warn",
        "general land_master backups",
        f"{len(general)} found; keep latest {KEEP_GENERAL_MASTER}; stale candidates {len(stale)}",
    )
    add(
        findings,
        "ok",
        "named milestone land_master backups",
        f"{len(named)} retained; total {fmt_size(sum(size_bytes(p) for p in named))}",
    )
    if stale:
        detail = ", ".join(path.name for _, path in stale[:8])
        if len(stale) > 8:
            detail += f", ... +{len(stale) - 8}"
        add(findings, "warn", "stale general backup candidates", detail)


def audit_intel_backups(findings: list[Finding]) -> None:
    backups = sorted(INTEL_BACKUP_DIR.glob("*.db"))
    total = sum(size_bytes(path) for path in backups)
    level = "ok" if len(backups) <= 1 else "warn"
    add(findings, level, "land_intel backup DBs", f"{len(backups)} found; total {fmt_size(total)}")
    for path in backups:
        add(findings, "info", f"land_intel backup: {path.name}", fmt_size(size_bytes(path)))


def audit_housepro(findings: list[Finding]) -> None:
    expected = {
        "housepro_sync.db": "raw CRM source",
        "housepro_active_v2.db": "current query DB",
    }
    for name, role in expected.items():
        path = HOUSEPRO_DIR / name
        level = "ok" if path.exists() else "error"
        add(findings, level, f"HousePro {role}", f"{name}: {fmt_size(size_bytes(path)) if path.exists() else 'missing'}")

    v1 = HOUSEPRO_DIR / "housepro_active.db"
    add(
        findings,
        "warn" if v1.exists() else "ok",
        "HousePro v1 derived DB",
        "present; should normally stay deleted" if v1.exists() else "absent",
    )


def audit_zero_sidecars(findings: list[Finding]) -> None:
    zero_files = []
    for base in (MASTER_DIR, HOUSEPRO_DIR):
        for pattern in ("*.db-wal", "*.db-shm", "*.empty_placeholder_*"):
            for path in base.glob(pattern):
                if path.exists() and path.stat().st_size == 0:
                    zero_files.append(path)
    level = "ok" if not zero_files else "warn"
    detail = "none" if not zero_files else ", ".join(str(path.relative_to(PROJECT_ROOT)) for path in zero_files)
    add(findings, level, "zero-byte SQLite sidecars/placeholders", detail)


def audit_evidence(findings: list[Finding]) -> None:
    manifest = EVIDENCE_DIR / "manifest.yaml"
    readme = EVIDENCE_DIR / "README.md"
    evidence_files = [p for p in EVIDENCE_DIR.rglob("*") if p.is_file() and p.name not in {"README.md", "manifest.yaml"}]
    add(findings, "ok" if manifest.exists() else "warn", "official evidence manifest", "present" if manifest.exists() else "missing")
    add(findings, "ok" if readme.exists() else "warn", "official evidence README", "present" if readme.exists() else "missing")
    add(findings, "ok", "official evidence attachments", f"{len(evidence_files)} local files; total {fmt_size(sum(size_bytes(p) for p in evidence_files))}")


def print_findings(findings: list[Finding]) -> None:
    icons = {"ok": "OK", "warn": "WARN", "error": "ERROR", "info": "INFO"}
    print("LAND Backup Policy Audit")
    print("========================")
    for finding in findings:
        print(f"[{icons[finding.level]}] {finding.title}: {finding.detail}")
    errors = sum(1 for f in findings if f.level == "error")
    warnings = sum(1 for f in findings if f.level == "warn")
    print("========================")
    print(f"summary: {errors} errors, {warnings} warnings")


def main() -> int:
    findings: list[Finding] = []
    audit_master_backups(findings)
    audit_intel_backups(findings)
    audit_housepro(findings)
    audit_zero_sidecars(findings)
    audit_evidence(findings)
    print_findings(findings)
    return 1 if any(f.level == "error" for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
