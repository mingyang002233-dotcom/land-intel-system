#!/usr/bin/env python3
"""
Read-only LAND smoke test.

Run this after code changes or AI handoff work. It intentionally avoids writes
and treats the current official 20260521 realprice unavailability as an expected
warning, not a failure.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_INTEL_DB = PROJECT_ROOT / "db" / "land_intel.db"


@dataclass
class Check:
    name: str
    cmd: list[str]
    ok_codes: set[int]
    must_contain: list[str] | None = None
    must_contain_any: list[str] | None = None
    requires_land_intel_db: bool = False
    requires_path: str | None = None


def existing_python_files() -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "ls-files", "*.py"],
            cwd=PROJECT_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        files = proc.stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        files = [str(path.relative_to(PROJECT_ROOT)) for path in PROJECT_ROOT.rglob("*.py")]
    return [path for path in files if (PROJECT_ROOT / path).exists()]


def run_check(check: Check) -> bool:
    if check.requires_land_intel_db and not LAND_INTEL_DB.exists():
        print(f"[SKIP] {check.name}")
        print(f"  private local DB not found: {LAND_INTEL_DB}")
        return True
    if check.requires_path and not (PROJECT_ROOT / check.requires_path).exists():
        print(f"[SKIP] {check.name}")
        print(f"  private/local path not found: {PROJECT_ROOT / check.requires_path}")
        return True

    missing_scripts = [
        arg for arg in check.cmd[1:]
        if arg.endswith(".py") and not (PROJECT_ROOT / arg).exists()
    ]
    if missing_scripts:
        print(f"[SKIP] {check.name}")
        print("  missing local script(s): " + ", ".join(missing_scripts))
        return True

    proc = subprocess.run(
        check.cmd,
        cwd=PROJECT_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = proc.stdout.strip()
    ok = proc.returncode in check.ok_codes
    if check.must_contain:
        ok = ok and all(token in output for token in check.must_contain)
    if check.must_contain_any:
        ok = ok and any(token in output for token in check.must_contain_any)

    icon = "PASS" if ok else "FAIL"
    print(f"[{icon}] {check.name}")
    if not ok:
        print(f"  command: {' '.join(check.cmd)}")
        print(f"  exit: {proc.returncode}")
        print("  output:")
        for line in output.splitlines()[-30:]:
            print(f"    {line}")
    return ok


def main() -> int:
    py = sys.executable
    checks = [
        Check(
            "Python compile tracked files",
            [py, "-m", "py_compile", *existing_python_files()],
            {0},
        ),
        Check("System health", [py, "scripts/system_health.py"], {0}, ["LAND 系統健康檢查"], requires_land_intel_db=True),
        Check(
            "Realprice guard status",
            [py, "scripts/monthly_update_guard.py", "--status"],
            {0, 2, 3},
            ["本期官方發布窗口"],
            requires_land_intel_db=True,
        ),
        Check(
            "Schedule status read-only",
            [py, "scripts/check_update_schedule.py"],
            {0},
            ["LAND 更新狀態檢查"],
            requires_land_intel_db=True,
        ),
        Check(
            "HousePro active v2 ID lookup",
            [py, "scripts/query_housepro_active_v2.py", "F129477081", "--limit", "1", "--contact-limit", "2"],
            {0},
            ["HousePro Active v2 CLI"],
            requires_path="database/housepro_active_v2.db",
        ),
        Check(
            "HousePro USB-derived read-only ID lookup or disconnected cold store",
            [py, "scripts/query_housepro_usb_derived.py", "F120157864", "--limit", "1", "--contact-limit", "2"],
            {0, 1},
            must_contain_any=["HousePro USB Derived CLI", "USB-derived DB not found"],
        ),
        Check(
            "Identity candidate review lookup",
            [py, "scripts/query_identity_candidates.py", "--limit", "1"],
            {0},
            ["身份候選待確認查詢"],
            requires_path="data/database/land_master.db",
        ),
        Check(
            "Official Linkou Gongyi evidence dry-run",
            [py, "scripts/archive_linkou_gongyi_official_allocation.py", "--no-log"],
            {0},
            ["land_master.db：未寫入"],
            requires_path="data/database/land_master.db",
        ),
        Check(
            "Dashboard renders",
            [py, "scripts/system_dashboard.py"],
            {0},
            ["LAND System Dashboard", "Layer 1 Master", "Layer 3 Intel"],
        ),
        Check(
            "Backup policy audit renders",
            [py, "scripts/backup_policy_audit.py"],
            {0},
            ["LAND Backup Policy Audit", "summary:"],
            requires_path="data/database/land_master.db",
        ),
    ]
    results = [run_check(check) for check in checks]
    failed = len([r for r in results if not r])
    print(f"\nsmoke_test: {len(results) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
