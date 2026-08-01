#!/usr/bin/env python3
"""
foundi_transcript_api_download.py

Use the user's existing Chrome foundi session to download already-completed
LAND transcript JSON and save it as the YAML format consumed by
process_land_transcripts.py.

This script does not request new transcripts. It reads completed history only.
It may trigger macOS Keychain permission through browser_cookie3 when reading
Chrome cookies.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import browser_cookie3
import requests
import yaml


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / 'data' / 'database' / 'land_master.db'
INBOX_DIR = PROJECT_ROOT / '電傳解析'
DONE_DIR = Path('/Users/xiaomingyang/Desktop/excel土地資料維護/電傳已完成')
REPORT_DIR = PROJECT_ROOT / 'reports' / 'foundi_transcript_downloads'
BASE_URL = 'https://agent.foundi.info'


def clean_filename(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\\s]+', '', str(s or '').strip())
    return s or 'unknown'


def roc_ymd_from_iso(iso: str | None) -> str:
    if not iso:
        return datetime.now().strftime('%Y%m%d')
    try:
        return datetime.fromisoformat(iso.replace('Z', '+00:00')).strftime('%Y%m%d')
    except ValueError:
        return datetime.now().strftime('%Y%m%d')


def session_from_chrome() -> requests.Session:
    sess = requests.Session()
    sess.cookies.update(browser_cookie3.chrome(domain_name='foundi.info'))
    sess.headers.update({
        'User-Agent': 'Mozilla/5.0',
        'Referer': f'{BASE_URL}/transcript/',
        'Accept': 'application/json,text/plain,*/*',
    })
    return sess


def processed_filenames() -> set[str]:
    names = set()
    if DB_PATH.exists():
        with sqlite3.connect(f'file:{DB_PATH}?mode=ro', uri=True) as con:
            try:
                rows = con.execute(
                    "SELECT DISTINCT source_file FROM land_master "
                    "WHERE source_file IS NOT NULL AND TRIM(source_file)<>''"
                ).fetchall()
                names.update(r[0] for r in rows if r[0])
            except sqlite3.OperationalError:
                pass
    for folder in (INBOX_DIR, DONE_DIR):
        if folder.exists():
            names.update(p.name for p in folder.glob('*.yaml*') if p.is_file())
            names.update(p.name for p in folder.glob('*.txt') if p.is_file())
    return names


def iter_history(sess: requests.Session, start_page: int, max_pages: int | None, ownership: str):
    page = start_page
    pages_seen = 0
    while True:
        if max_pages is not None and pages_seen >= max_pages:
            return
        resp = sess.get(
            f'{BASE_URL}/transcript/transaction-history/',
            params={'ownership': ownership, 'page': page},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        for item in data.get('results') or []:
            yield page, item, data.get('count')
        pages_seen += 1
        if not data.get('next'):
            return
        page += 1


def request_land_cadaster(sess: requests.Session, application_id: str) -> dict[str, Any]:
    resp = sess.get(f'{BASE_URL}/transcript/landCadaster/{application_id}/', timeout=30)
    resp.raise_for_status()
    return resp.json()


def address_for_owner(data: dict[str, Any], order: str) -> str | None:
    for owner in (data.get('info') or {}).get('owners') or []:
        if str(owner.get('order') or '') == str(order or ''):
            return owner.get('cadaster_owner_address')
    return None


def to_yaml_payload(data: dict[str, Any]) -> dict[str, Any]:
    display = data.get('display') or {}
    land = display.get('land_description') or {}
    key = data.get('cadaster_key') or {}
    clean_cadaster_key = (
        f"{key.get('city') or ''}{key.get('locality') or ''}"
        f"{key.get('section_name') or ''}{key.get('key') or ''}地號"
    )
    owners = []
    for owner in display.get('owners') or []:
        owners.append({
            '其他登記事項': owner.get('registration_notes') or ['(空白)'],
            '前次移轉現值或原規定地價': [
                {
                    '年月': item.get('date'),
                    '地價': item.get('value'),
                    '歷次取得權利範圍': item.get('right_region'),
                }
                for item in (owner.get('last_transfer') or [])
            ],
            '原因發生日期': owner.get('reason_happening_date'),
            '地價備註事項': owner.get('declared_value_notes') or ['(空白)'],
            '地址': address_for_owner(data, owner.get('order')) or '(圖)',
            '地號': clean_cadaster_key or owner.get('cadaster_key') or land.get('cadaster_key'),
            '所有權人': owner.get('owner_name'),
            '查詢時間': owner.get('lookup_time') or land.get('lookup_time'),
            '權利範圍': owner.get('right_portion'),
            '權狀字號': owner.get('certificate_number'),
            '當期申報地價': owner.get('land_owners_declared_value'),
            '當期申報地價年月': owner.get('land_owners_declared_value_date'),
            '登記原因': owner.get('registration_reason'),
            '登記日期': owner.get('registration_date'),
            '登記次序': owner.get('order'),
            '統一編號': owner.get('owner_id'),
        })
    return {
        '土地標示部': {
            '使用分區': land.get('use_zoning'),
            '使用地類別': land.get('use_classification'),
            '公告土地現值': land.get('current_value'),
            '公告地價': land.get('declared_value'),
            '公告地價年月': land.get('declared_value_date'),
            '公告現值年月': land.get('current_value_date'),
            '其他登記事項': land.get('registration_notes') or ['(空白)'],
            '地上建物建號': land.get('build_keys') or [],
            '地價備註事項': land.get('declared_value_notes') or ['(空白)'],
            '地號': clean_cadaster_key or land.get('cadaster_key'),
            '查詢時間': land.get('lookup_time'),
            '登記原因': land.get('registration_reason'),
            '登記日期': land.get('registration_date'),
            '面積': land.get('land_area'),
        },
        '土地所有權部': owners,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='Download foundi completed LAND transcripts to 電傳解析 YAML')
    ap.add_argument('--limit', type=int, default=20)
    ap.add_argument('--start-page', type=int, default=1)
    ap.add_argument('--pages', type=int, default=None)
    ap.add_argument('--ownership', default='mine')
    ap.add_argument('--delay', type=float, default=0.4)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    known = processed_filenames()
    sess = session_from_chrome()
    manifest = []
    saved = 0
    seen = 0
    total_count = None

    for page, item, count in iter_history(sess, args.start_page, args.pages, args.ownership):
        total_count = count
        if item.get('cadaster_type') != 'LAND' or item.get('status') != 2:
            continue
        app_id = item.get('application_id')
        address = item.get('address') or app_id
        ymd = roc_ymd_from_iso(item.get('create_time'))
        filename = f'{clean_filename(address)}_{ymd}.yaml.txt'
        if filename in known:
            manifest.append({'status': 'skip_exists', 'page': page, 'application_id': app_id, 'filename': filename, 'address': address})
            continue
        seen += 1
        if args.limit and seen > args.limit:
            break
        if args.dry_run:
            print(f'[DRY] page={page} {filename} {app_id}')
            manifest.append({'status': 'dry-run', 'page': page, 'application_id': app_id, 'filename': filename, 'address': address})
            continue
        try:
            data = request_land_cadaster(sess, app_id)
            payload = to_yaml_payload(data)
            out = INBOX_DIR / filename
            out.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding='utf-8')
            known.add(filename)
            saved += 1
            print(f'[SAVE] page={page} {filename}')
            manifest.append({'status': 'saved', 'page': page, 'application_id': app_id, 'filename': filename, 'address': address})
            time.sleep(args.delay)
        except Exception as exc:
            print(f'[ERROR] page={page} {filename} {exc}')
            manifest.append({'status': 'error', 'page': page, 'application_id': app_id, 'filename': filename, 'address': address, 'error': str(exc)})

    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    report = REPORT_DIR / f'foundi_api_download_{ts}.csv'
    with report.open('w', encoding='utf-8-sig', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=['status', 'page', 'application_id', 'filename', 'address', 'error'])
        writer.writeheader()
        writer.writerows(manifest)
    print(f'foundi_count={total_count} selected={seen if not args.dry_run else len(manifest)} saved={saved} manifest={report}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
