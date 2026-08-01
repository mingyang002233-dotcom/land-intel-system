#!/usr/bin/env python3
"""
foundi_transcript_batch_download.py

從已登入的 Chrome / foundi 電傳明細頁，批次下載「已完成」案件的文字檔。

安全邊界：
  - 只操作目前 Chrome 已登入頁面，不處理登入、不破解驗證碼。
  - 只點「已完成」列與「下載文字檔」，不點調閱/送出/購買類按鈕。
  - 下載後仍由 download_watcher.py 搬到 電傳解析/。
  - 本腳本不寫入 SQLite；入庫仍走 process_land_transcripts.py --dry-run / 正式執行。

使用前 Chrome 需開啟：
  顯示方式 > 開發人員選項 > 允許 Apple 事件的 JavaScript

建議流程：
  python3 scripts/download_watcher.py
  python3 scripts/foundi_transcript_batch_download.py --limit 20 --dry-run
  python3 scripts/foundi_transcript_batch_download.py --limit 20
  python3 scripts/process_land_transcripts.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = PROJECT_ROOT / 'reports' / 'foundi_transcript_downloads'
TRANSCRIPT_DIR = PROJECT_ROOT / '電傳解析'


def run_osascript(script: str, timeout: int = 20) -> str:
    proc = subprocess.run(
        ['osascript', '-e', script],
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip())
    return proc.stdout.strip()


def chrome_js(js: str, timeout: int = 20) -> str:
    apple = (
        'tell application "Google Chrome" to execute active tab of front window '
        f'javascript {json.dumps(js)}'
    )
    return run_osascript(apple, timeout=timeout)


def preflight() -> dict:
    js = """
    JSON.stringify({
      url: location.href,
      title: document.title,
      bodySample: (document.body && document.body.innerText || '').slice(0, 300)
    })
    """
    try:
        raw = chrome_js(js)
    except RuntimeError as exc:
        msg = str(exc)
        if 'AppleScript' in msg or 'JavaScript' in msg or 'Apple 事件' in msg:
            raise SystemExit(
                'Chrome 尚未允許 Apple 事件執行 JavaScript。\n'
                '請在 Chrome 開啟：顯示方式 > 開發人員選項 > 允許 Apple 事件的 JavaScript，'
                '再重新執行本腳本。'
            ) from exc
        raise
    data = json.loads(raw)
    if 'foundi' not in data.get('url', ''):
        raise SystemExit(f'目前 Chrome 分頁不是 foundi：{data.get("url")}')
    if '電傳' not in data.get('bodySample', '') and 'transcript' not in data.get('url', ''):
        raise SystemExit('目前分頁看起來不是 foundi 電傳明細頁，請先切到電傳明細。')
    return data


def list_completed_rows() -> list[dict]:
    js = r"""
    (() => {
      const visible = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
      };
      const rows = [...document.querySelectorAll('tr, [role="row"]')]
        .filter(visible)
        .map((row, idx) => ({idx, text: row.innerText.replace(/\s+/g, ' ').trim()}))
        .filter(r => r.text.includes('已完成'))
        .filter(r => !/(調閱中|失敗|取消|未完成)/.test(r.text));
      return JSON.stringify(rows);
    })()
    """
    return json.loads(chrome_js(js))


def existing_download_names() -> set[str]:
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    return {p.name for p in TRANSCRIPT_DIR.glob('*.yaml*')}


def click_row(row_idx: int) -> None:
    js = rf"""
    (() => {{
      const visible = el => {{
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
      }};
      const rows = [...document.querySelectorAll('tr, [role="row"]')]
        .filter(visible)
        .map((row, idx) => ({{row, idx, text: row.innerText.replace(/\s+/g, ' ').trim()}}))
        .filter(r => r.text.includes('已完成'))
        .filter(r => !/(調閱中|失敗|取消|未完成)/.test(r.text));
      const target = rows[{row_idx}];
      if (!target) return 'NO_ROW';
      const clickable = [...target.row.querySelectorAll('a,button,[role="button"]')].filter(visible)[0] || target.row;
      clickable.click();
      return 'OK';
    }})()
    """
    result = chrome_js(js)
    if result != 'OK':
        raise RuntimeError(f'無法點開第 {row_idx + 1} 筆已完成列：{result}')


def click_download_text_file() -> str:
    js = r"""
    (() => {
      const visible = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
      };
      const textOf = el => [
        el.innerText || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || ''
      ].join(' ').replace(/\s+/g, ' ').trim();

      const download = [...document.querySelectorAll('a,button,[role="button"],[role="menuitem"]')]
        .filter(visible)
        .find(el => textOf(el).includes('下載文字檔'));
      if (download) {
        download.click();
        return 'DOWNLOADED';
      }

      const candidates = [...document.querySelectorAll('button,[role="button"]')]
        .filter(visible)
        .filter(el => /(更多|More|menu|操作|⋮|…)/i.test(textOf(el)) || el.querySelector('svg'));
      const menuButton = candidates[candidates.length - 1];
      if (!menuButton) return 'NO_MENU';
      menuButton.click();
      return 'MENU_OPENED';
    })()
    """
    first = chrome_js(js)
    if first == 'DOWNLOADED':
        return first
    if first != 'MENU_OPENED':
        return first
    time.sleep(0.5)
    second = chrome_js(js)
    return second


def close_modal() -> None:
    js = r"""
    (() => {
      const visible = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
      };
      const buttons = [...document.querySelectorAll('button,[role="button"]')].filter(visible);
      const close = buttons.find(el => /關閉|Close|×|取消/.test([
        el.innerText || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || ''
      ].join(' ')));
      if (close) {
        close.click();
        return 'CLOSED';
      }
      document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      return 'ESC';
    })()
    """
    chrome_js(js)


def write_manifest(rows: list[dict], dry_run: bool) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    suffix = 'dryrun' if dry_run else 'run'
    path = REPORT_DIR / f'foundi_download_{datetime.now():%Y%m%d_%H%M%S}_{suffix}.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=['status', 'row_text', 'note'])
        writer.writeheader()
        writer.writerows(rows)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description='批次下載 foundi 已完成電傳文字檔')
    ap.add_argument('--limit', type=int, default=20, help='本次最多處理幾筆已完成列')
    ap.add_argument('--dry-run', action='store_true', help='只列出目前頁面已完成列，不點擊下載')
    ap.add_argument('--delay', type=float, default=1.2, help='每個動作間隔秒數')
    args = ap.parse_args()

    info = preflight()
    print(f'Chrome 分頁：{info["title"]} / {info["url"]}')

    rows = list_completed_rows()
    if not rows:
        print('目前頁面沒有可下載的「已完成」列。')
        return 0

    rows = rows[: max(args.limit, 0)]
    existing = existing_download_names()
    manifest: list[dict] = []
    print(f'本頁可處理已完成列：{len(rows)}，本次上限：{args.limit}')

    for pos, row in enumerate(rows, start=1):
        row_text = row['text']
        if args.dry_run:
            print(f'[DRY] {pos}. {row_text}')
            manifest.append({'status': 'dry-run', 'row_text': row_text, 'note': ''})
            continue

        before = existing_download_names()
        try:
            click_row(pos - 1)
            time.sleep(args.delay)
            result = click_download_text_file()
            time.sleep(args.delay)
            close_modal()
            time.sleep(args.delay)
            after = existing_download_names()
            new_files = sorted(after - before - existing)
            note = ';'.join(new_files) if new_files else result
            status = 'downloaded' if result == 'DOWNLOADED' else 'check'
            print(f'[{status}] {pos}. {row_text} {note}')
            manifest.append({'status': status, 'row_text': row_text, 'note': note})
        except Exception as exc:
            print(f'[error] {pos}. {row_text} {exc}', file=sys.stderr)
            manifest.append({'status': 'error', 'row_text': row_text, 'note': str(exc)})
            close_modal()

    manifest_path = write_manifest(manifest, args.dry_run)
    print(f'紀錄：{manifest_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
