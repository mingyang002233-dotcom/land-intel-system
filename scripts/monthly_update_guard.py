#!/usr/bin/env python3
"""
monthly_update_guard.py

Decides whether the scheduled LAND monthly update needs to run.
No schema changes: success markers are stored in update_history.action_required.
"""
import argparse
import re
import sqlite3
import ssl
import sys
import urllib.request
from datetime import date, datetime, time, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / 'db' / 'land_intel.db'
LOG_DIR = PROJECT_ROOT / 'logs'
SUCCESS_PREFIX = 'monthly_update_success:'
RELEASE_DAYS = (1, 11, 21)
RELEASE_CHECK_TIME = time(12, 0)

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE


def latest_due_window(ref: datetime) -> date:
    """Latest official realprice release window: 1/11/21 after midday."""
    today = ref.date()
    for day in sorted(RELEASE_DAYS, reverse=True):
        candidate = date(today.year, today.month, day)
        if today > candidate or (today == candidate and ref.time() >= RELEASE_CHECK_TIME):
            return candidate
    previous_month = today.replace(day=1) - timedelta(days=1)
    return date(previous_month.year, previous_month.month, 21)


def marker_value(window: date) -> str:
    return f'{SUCCESS_PREFIX}{window.isoformat()}'


def expected_period(window: date) -> str:
    return window.strftime('%Y%m%d')


def fetch_available_periods() -> list[str]:
    url = 'https://plvr.land.moi.gov.tw/DownloadHistory_ajax_list'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'land-intel/1.0'})
        with urllib.request.urlopen(req, context=_SSL_CTX, timeout=15) as r:
            html = r.read().decode('utf-8', errors='replace')
        return sorted(set(re.findall(r"downloadLast\('(\d{8})'\)", html)))
    except Exception:
        return []


def has_success_marker(window: date) -> bool:
    if not DB_PATH.exists():
        return False
    markers = [marker_value(window)]
    legacy_next_day = window + timedelta(days=1)
    if window.day in RELEASE_DAYS:
        markers.append(marker_value(legacy_next_day))
    with sqlite3.connect(str(DB_PATH)) as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM update_history
            WHERE action_required IN ({})
            LIMIT 1
            """.format(','.join('?' for _ in markers)),
            markers,
        ).fetchone()
    return row is not None


def official_period_available(window: date) -> tuple[bool, str | None]:
    available = fetch_available_periods()
    latest = max(available) if available else None
    period = expected_period(window)
    return (period in available, latest)


def latest_update_history_action() -> str | None:
    if not DB_PATH.exists():
        return None
    with sqlite3.connect(str(DB_PATH)) as conn:
        row = conn.execute(
            """
            SELECT action_required
            FROM update_history
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    return row[0] if row else None


def has_success_log(window: date) -> bool:
    if not LOG_DIR.exists():
        return False
    for path in sorted(LOG_DIR.glob('monthly_update_*.log'), reverse=True):
        suffix = path.stem.replace('monthly_update_', '')
        try:
            log_date = datetime.strptime(suffix, '%Y%m%d').date()
        except ValueError:
            continue
        if log_date < window:
            continue
        try:
            text = path.read_text(errors='replace')
        except OSError:
            continue
        if 'LAND 月更新 完成' in text:
            return True
    return False


def current_db_snapshot() -> tuple[str | None, str | None]:
    if not DB_PATH.exists():
        return None, None
    with sqlite3.connect(str(DB_PATH)) as conn:
        row = conn.execute(
            """
            SELECT
              MIN(trade_date),
              MAX(trade_date)
            FROM land_transactions
            WHERE trade_date BETWEEN '1990-01-01' AND '2100-01-01'
            """
        ).fetchone()
    return row if row else (None, None)


def mark_success(window: date) -> None:
    if not DB_PATH.exists():
        raise SystemExit(f'DB not found: {DB_PATH}')
    latest_action = latest_update_history_action()
    if latest_action != 'none':
        raise SystemExit(
            '不寫入成功標記：最新 update_history.action_required='
            f'{latest_action!r}，需確認官方清單已可讀且無待下載期別。'
        )
    coverage_start, coverage_end = current_db_snapshot()
    with sqlite3.connect(str(DB_PATH)) as conn:
        exists = conn.execute(
            "SELECT 1 FROM update_history WHERE action_required = ? LIMIT 1",
            (marker_value(window),),
        ).fetchone()
        if exists:
            print(f'本期成功標記已存在：{window}')
            return
        conn.execute(
            """
            INSERT INTO update_history (
                last_trade_date,
                coverage_start,
                coverage_end,
                missing_intervals,
                action_required
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                coverage_end,
                coverage_start,
                coverage_end,
                '[]',
                marker_value(window),
            ),
        )
        conn.commit()
    print(f'已寫入本期月更新成功標記：{window}')


def status(ref: datetime) -> int:
    window = latest_due_window(ref)
    print(f'本期官方發布窗口：{window}（發布日 1/11/21，中午後開始檢查）')
    period_ok, latest = official_period_available(window)
    if not period_ok:
        latest_text = latest or '無法取得'
        print(f'狀態：官方尚未釋出本期 ZIP（應有 {expected_period(window)}，目前最新 {latest_text}）')
        print('說明：官方未放出時只需輕量追蹤，不應跑完整旬更。')
        return 3
    if has_success_marker(window):
        print('狀態：已完成（update_history success marker）')
        return 0
    if has_success_log(window):
        print('狀態：已完成（找到完成 log；尚未補 success marker）')
        return 0
    print('狀態：需要補跑 monthly_update.sh')
    return 2


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument('--status', action='store_true', help='Check whether catch-up is required.')
    parser.add_argument('--mark-success', action='store_true', help='Mark current due window as successfully completed.')
    parser.add_argument('--date', help='Override current time for testing, YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.')
    return parser.parse_args()


def parse_ref(value: str | None) -> datetime:
    if not value:
        return datetime.now()
    if 'T' in value:
        return datetime.fromisoformat(value)
    return datetime.combine(date.fromisoformat(value), time.min)


def main() -> int:
    args = parse_args()
    ref = parse_ref(args.date)
    window = latest_due_window(ref)
    if args.mark_success:
        mark_success(window)
        return 0
    return status(ref)


if __name__ == '__main__':
    sys.exit(main())
