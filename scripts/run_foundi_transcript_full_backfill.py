#!/usr/bin/env python3
"""
Run foundi completed LAND transcript backfill in low-consumption batches.

Each batch:
  1. Download completed transcript JSON pages to 電傳解析/*.yaml.txt.
  2. Run process_land_transcripts.py --dry-run.
  3. If dry-run passes, run process_land_transcripts.py formally.

No Telegram flag is used.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

import browser_cookie3
import requests


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / 'data' / 'database' / 'land_master.db'
INBOX_DIR = PROJECT_ROOT / '電傳解析'
REPORT_ROOT = PROJECT_ROOT / 'reports' / 'foundi_transcript_downloads'
BASE_URL = 'https://agent.foundi.info'


def run_cmd(cmd: list[str], log_path: Path) -> int:
    with log_path.open('w', encoding='utf-8') as fh:
        proc = subprocess.run(
            cmd,
            cwd=PROJECT_ROOT,
            stdout=fh,
            stderr=subprocess.STDOUT,
            text=True,
        )
    return proc.returncode


def scalar_sql(sql: str) -> int:
    with sqlite3.connect(DB_PATH) as con:
        return int(con.execute(sql).fetchone()[0])


def inbox_count() -> int:
    return len([p for p in INBOX_DIR.glob('*.yaml.txt') if p.is_file()])


def foundi_total_pages(ownership: str) -> tuple[int, int]:
    sess = requests.Session()
    sess.cookies.update(browser_cookie3.chrome(domain_name='foundi.info'))
    sess.headers.update({'User-Agent': 'Mozilla/5.0', 'Referer': f'{BASE_URL}/transcript/'})
    resp = sess.get(
        f'{BASE_URL}/transcript/transaction-history/',
        params={'ownership': ownership, 'page': 1},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    count = int(data.get('count') or 0)
    pages = (count + 19) // 20
    return count, pages


def main() -> int:
    ap = argparse.ArgumentParser(description='Full foundi transcript backfill runner')
    ap.add_argument('--start-page', type=int, default=1)
    ap.add_argument('--end-page', type=int, default=None)
    ap.add_argument('--pages-per-batch', type=int, default=5)
    ap.add_argument('--limit-per-batch', type=int, default=100)
    ap.add_argument('--ownership', default='mine')
    args = ap.parse_args()

    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    run_dir = REPORT_ROOT / f'full_backfill_{ts}'
    run_dir.mkdir(parents=True, exist_ok=True)

    backup = DB_PATH.with_name(f'land_master_backup_before_foundi_full_backfill_{ts}.db')
    shutil.copy2(DB_PATH, backup)

    total_count, max_pages = foundi_total_pages(args.ownership)
    end_page = args.end_page or max_pages
    end_page = min(end_page, max_pages)

    summary_path = run_dir / 'summary.csv'
    rows = []
    print(f'run_dir={run_dir}')
    print(f'backup={backup}')
    print(f'foundi_count={total_count} pages={max_pages} running_pages={args.start_page}-{end_page}')

    if inbox_count():
        print(f'[STOP] 電傳解析/ 仍有 {inbox_count()} 個 YAML，請先處理或清空。')
        return 2

    page = args.start_page
    batch_no = 0
    while page <= end_page:
        batch_no += 1
        pages = min(args.pages_per_batch, end_page - page + 1)
        prefix = f'batch_{batch_no:04d}_p{page:04d}-{page + pages - 1:04d}'
        download_log = run_dir / f'{prefix}_download.log'
        dryrun_log = run_dir / f'{prefix}_dryrun.log'
        apply_log = run_dir / f'{prefix}_apply.log'

        before_rows = scalar_sql('SELECT COUNT(*) FROM land_master')
        before_source = scalar_sql("SELECT COUNT(DISTINCT source_file) FROM land_master WHERE source_file IS NOT NULL AND source_file<>''")

        rc = run_cmd([
            'python3', 'scripts/foundi_transcript_api_download.py',
            '--start-page', str(page),
            '--pages', str(pages),
            '--limit', str(args.limit_per_batch),
            '--ownership', args.ownership,
        ], download_log)
        downloaded = inbox_count()
        if rc != 0:
            print(f'[STOP] download failed {prefix}, log={download_log}')
            return rc
        if downloaded == 0:
            print(f'[SKIP] {prefix} no new YAML')
            rows.append({
                'batch': batch_no, 'pages': f'{page}-{page + pages - 1}',
                'downloaded': 0, 'row_delta': 0, 'source_delta': 0, 'status': 'skip',
            })
            page += pages
            continue

        rc = run_cmd(['python3', 'scripts/process_land_transcripts.py', '--dry-run'], dryrun_log)
        if rc != 0:
            print(f'[STOP] dry-run failed {prefix}, yaml={downloaded}, log={dryrun_log}')
            return rc

        rc = run_cmd(['python3', 'scripts/process_land_transcripts.py'], apply_log)
        if rc != 0:
            print(f'[STOP] apply failed {prefix}, yaml={downloaded}, log={apply_log}')
            return rc

        after_rows = scalar_sql('SELECT COUNT(*) FROM land_master')
        after_source = scalar_sql("SELECT COUNT(DISTINCT source_file) FROM land_master WHERE source_file IS NOT NULL AND source_file<>''")
        remaining = inbox_count()
        row = {
            'batch': batch_no,
            'pages': f'{page}-{page + pages - 1}',
            'downloaded': downloaded,
            'row_delta': after_rows - before_rows,
            'source_delta': after_source - before_source,
            'remaining_inbox': remaining,
            'status': 'ok' if remaining == 0 else 'inbox_remaining',
            'download_log': str(download_log),
            'dryrun_log': str(dryrun_log),
            'apply_log': str(apply_log),
        }
        rows.append(row)
        print(f"[OK] {prefix} downloaded={downloaded} row_delta={row['row_delta']} source_delta={row['source_delta']}")
        if remaining:
            print(f'[STOP] inbox still has {remaining} files after apply.')
            break
        page += pages

        with summary_path.open('w', encoding='utf-8-sig', newline='') as fh:
            fieldnames = sorted({k for r in rows for k in r})
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    final_rows = scalar_sql('SELECT COUNT(*) FROM land_master')
    final_active = scalar_sql('SELECT COUNT(*) FROM land_master_active')
    final_source = scalar_sql("SELECT COUNT(DISTINCT source_file) FROM land_master WHERE source_file IS NOT NULL AND source_file<>''")
    print(f'complete rows={final_rows} active={final_active} distinct_source_files={final_source} summary={summary_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
