#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ensure Layer 1 active-query objects exist:
- indexes for active/default query patterns
- land_master_active view (single source for archived filter)
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LM_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"

ACTIVE_COND = "(sys_status IS NULL OR TRIM(sys_status) = '' OR sys_status NOT LIKE 'archived_%')"

DDL = [
    "CREATE INDEX IF NOT EXISTS idx_lm_sys_status ON land_master(sys_status)",
    "CREATE INDEX IF NOT EXISTS idx_lm_owner_name ON land_master(owner_name)",
    "CREATE INDEX IF NOT EXISTS idx_lm_cadastral ON land_master(city, district, section_raw, sub_section, land_no_raw)",
    f"CREATE INDEX IF NOT EXISTS idx_lm_active_cadastral ON land_master(city, district, section_raw, sub_section, land_no_raw) WHERE {ACTIVE_COND}",
    f"CREATE INDEX IF NOT EXISTS idx_lm_active_owner_name ON land_master(owner_name) WHERE {ACTIVE_COND}",
    "DROP VIEW IF EXISTS land_master_active",
    f"CREATE VIEW land_master_active AS SELECT * FROM land_master WHERE {ACTIVE_COND}",
]


def backup_db() -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = LM_DB.parent / f"land_master_backup_migration_active_view_{ts}.db"
    shutil.copy2(LM_DB, backup)
    return backup


def run(apply: bool) -> int:
    if not LM_DB.exists():
        raise SystemExit(f"[錯誤] 找不到 DB：{LM_DB}")

    print(f"DB: {LM_DB}")
    print(f"模式: {'APPLY' if apply else 'DRY-RUN'}")
    print("將執行:")
    for stmt in DDL:
        print(f"- {stmt}")

    if not apply:
        print("[dry-run] 不寫入 DB")
        return 0

    b = backup_db()
    print(f"備份: {b}")

    con = sqlite3.connect(str(LM_DB), timeout=30)
    try:
        con.execute("BEGIN")
        for stmt in DDL:
            con.execute(stmt)
        con.commit()
        con.execute("ANALYZE")
        con.execute("PRAGMA optimize")
        con.commit()
    finally:
        con.close()

    con = sqlite3.connect(str(LM_DB), timeout=30)
    try:
        active = con.execute("SELECT COUNT(*) FROM land_master_active").fetchone()[0]
        archived = con.execute("SELECT COUNT(*) FROM land_master WHERE sys_status LIKE 'archived_%'").fetchone()[0]
    finally:
        con.close()
    print(f"驗證: active={active:,} archived={archived:,}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="建立/更新 land_master_active view 與索引")
    p.add_argument("--apply", action="store_true", help="正式寫入 DB（預設 dry-run）")
    args = p.parse_args()
    return run(apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
