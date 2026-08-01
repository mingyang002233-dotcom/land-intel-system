#!/usr/bin/env python3
"""
Ensure land_master has structured fields for important transcript details.
"""

import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LM_DB = PROJECT_ROOT / 'data' / 'database' / 'land_master.db'

EXTRA_COLUMNS = {
    'source_file': 'TEXT',
    'land_use_zone': 'TEXT',
    'land_use_category': 'TEXT',
    'announced_land_price': 'REAL',
    'announced_land_price_ym': 'TEXT',
    'announced_value_ym': 'TEXT',
    'land_mark_reg_reason': 'TEXT',
    'land_mark_reg_date': 'TEXT',
    'transcript_query_time': 'TEXT',
    'land_other_notes': 'TEXT',
    'land_value_notes': 'TEXT',
    'building_numbers': 'TEXT',
    'owner_other_notes': 'TEXT',
    'warrant_no': 'TEXT',
    'previous_transfer_value_json': 'TEXT',
    'declared_land_value': 'REAL',
    'declared_land_value_ym': 'TEXT',
}


def main() -> int:
    with sqlite3.connect(str(LM_DB), timeout=10) as con:
        existing = {row[1] for row in con.execute('PRAGMA table_info(land_master)').fetchall()}
        added = []
        for name, typ in EXTRA_COLUMNS.items():
            if name not in existing:
                con.execute(f'ALTER TABLE land_master ADD COLUMN {name} {typ}')
                added.append(name)
        con.commit()
    if added:
        print('Added columns: ' + ', '.join(added))
    else:
        print('OK: transcript extra fields already exist')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
