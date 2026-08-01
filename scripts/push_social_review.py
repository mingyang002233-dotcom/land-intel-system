#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
push_social_review.py — 推播社群內容到 Telegram 供審核

用法：
  python3 scripts/push_social_review.py                    # 推播今天
  python3 scripts/push_social_review.py --date 2026-05-19  # 指定日期
"""

import argparse
import json
import os
import ssl
import sys
import urllib.request
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_ROOT  = PROJECT_ROOT / 'outputs' / 'social'
REVIEW_ROOT  = OUTPUT_ROOT / 'review_queue'

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode    = ssl.CERT_NONE

PAGE_SIZE = 2
MAX_ITEMS = 5


def _load_env() -> dict:
    env = {}
    for path in [PROJECT_ROOT / '.env', PROJECT_ROOT.parent / '.env']:
        if path.exists():
            for line in path.read_text(encoding='utf-8').splitlines():
                if '=' in line and not line.startswith('#'):
                    k, v = line.split('=', 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    for k in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'):
        if k in os.environ:
            env[k] = os.environ[k]
    return env


# ── Telegram API helpers ──────────────────────────────────

def _send_message(token: str, chat_id: str, text: str) -> bool:
    data = json.dumps({'chat_id': chat_id, 'text': text}).encode('utf-8')
    req  = urllib.request.Request(
        f'https://api.telegram.org/bot{token}/sendMessage',
        data=data, headers={'Content-Type': 'application/json'}
    )
    try:
        with urllib.request.urlopen(req, context=_SSL_CTX, timeout=15) as r:
            return json.loads(r.read()).get('ok', False)
    except Exception as e:
        print(f'  [ERROR] sendMessage: {e}')
        return False


def _send_photo(token: str, chat_id: str, img_path: Path, caption: str = '') -> bool:
    """multipart/form-data 上傳圖片"""
    boundary = 'LandBoundary591'
    ctype    = 'image/png'

    img_bytes = img_path.read_bytes()
    body  = f'--{boundary}\r\n'.encode()
    body += f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'.encode()
    body += f'--{boundary}\r\n'.encode()
    if caption:
        cap_bytes = caption[:1024].encode('utf-8')
        body += f'Content-Disposition: form-data; name="caption"\r\n\r\n'.encode()
        body += cap_bytes + b'\r\n'
        body += f'--{boundary}\r\n'.encode()
    body += (f'Content-Disposition: form-data; name="photo"; filename="{img_path.name}"\r\n'
             f'Content-Type: {ctype}\r\n\r\n').encode()
    body += img_bytes
    body += f'\r\n--{boundary}--\r\n'.encode()

    req = urllib.request.Request(
        f'https://api.telegram.org/bot{token}/sendPhoto',
        data=body,
        headers={'Content-Type': f'multipart/form-data; boundary={boundary}'}
    )
    try:
        with urllib.request.urlopen(req, context=_SSL_CTX, timeout=30) as r:
            return json.loads(r.read()).get('ok', False)
    except Exception as e:
        print(f'  [ERROR] sendPhoto ({img_path.name}): {e}')
        return False


def _load_candidates(folder: Path) -> list[dict]:
    path = folder / 'candidate_news.json'
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _chunk(items: list[dict], size: int) -> list[list[dict]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def _format_item(item: dict, idx: int) -> str:
    title = str(item.get('title') or '未命名新聞')
    link = str(item.get('link') or item.get('google_link') or '')
    bucket = str(item.get('bucket') or '土地情報')
    source = str(item.get('src_name') or item.get('src_url') or '未標示來源')
    return (
        f'{idx}. {title}\n'
        f'主題：{bucket}｜來源：{source}\n'
        f'連結：{link or "未提供"}'
    )


# ── 推播單則貼文 ──────────────────────────────────────────

def _push_one(token: str, chat_id: str, rank: int, folder: Path) -> bool:
    # 讀檔
    def _read(name: str) -> str:
        p = folder / name
        return p.read_text(encoding='utf-8').strip() if p.exists() else ''

    kw      = folder.name.split('_', 2)[-1]   # post_01_航空城 → 航空城
    preview_txt = _read('telegram_preview.txt')
    candidates = _load_candidates(folder)[:MAX_ITEMS]

    # ── 1. 標頭訊息 ──
    header = (
        f'━━━━━━━━━━━━━━━━━━━━━\n'
        f'【每日土地新聞／政策審核快訊 #{rank}】\n\n'
        f'主題：{kw}\n'
        f'候選：{len(candidates)} 則（每日精選）\n'
        f'━━━━━━━━━━━━━━━━━━━━━\n'
        f'只供 Telegram 審核，不會自動發布 FB / IG'
    )
    _send_message(token, chat_id, header)

    # ── 2. 總覽 ──
    if preview_txt:
        _send_message(token, chat_id, preview_txt[:1800])

    # ── 3. 高價值候選分頁 ──
    if candidates:
        pages = _chunk(candidates, PAGE_SIZE)
        total_pages = len(pages)
        for page_idx, page in enumerate(pages, 1):
            body_lines = [f'📌 今日高價值土地情報（{page_idx}/{total_pages}）', '']
            for item_idx, item in enumerate(page, 1):
                global_idx = (page_idx - 1) * PAGE_SIZE + item_idx
                body_lines.append(_format_item(item, global_idx))
                body_lines.append('')
            _send_message(token, chat_id, '\n'.join(body_lines).strip()[:3900])
    else:
        _send_message(token, chat_id, '📌 今日沒有可用的高價值候選新聞。')

    print(f'  ✅ #{rank} {kw} 推播完成')
    return True


# ── 主流程 ────────────────────────────────────────────────

def push_review(target_date: date = None) -> bool:
    d   = target_date or date.today()
    out = REVIEW_ROOT / d.strftime('%Y-%m-%d')

    if not out.exists():
        print(f'[ERROR] 找不到輸出資料夾：{out}')
        print('請先執行 python3 scripts/social_generator.py')
        return False

    folders = sorted(out.glob('post_*'))
    if not folders:
        print(f'[ERROR] {out} 中沒有貼文資料夾')
        return False

    env     = _load_env()
    token   = env.get('TELEGRAM_BOT_TOKEN', '')
    chat_id = env.get('TELEGRAM_CHAT_ID', '')
    if not token or not chat_id:
        print('[ERROR] 未設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID')
        return False

    # 總覽訊息
    overview = (
        f'🏭 老蕭 LAND 每日土地新聞／政策審核快訊\n'
        f'📅 {d.strftime("%Y/%m/%d")}\n\n'
        f'今日會推送 3~5 則高價值土地情報。\n'
        f'優先主題：區段徵收、市地重劃、航空城、捷運、重大政策、建商布局。\n'
        f'每頁約 2 則，避免訊息過長。\n'
        f'不會自動發布 FB / IG。'
    )
    _send_message(token, chat_id, overview)

    for rank, folder in enumerate(folders[:1], 1):
        print(f'\n推播第 {rank} 則：{folder.name}')
        _push_one(token, chat_id, rank, folder)

    # 結尾
    _send_message(token, chat_id,
        '✅ Review preview 推送完成\n\n確認內容後再手動決定是否發布。')

    print('\n✅ 所有推播完成')
    return True


def main():
    parser = argparse.ArgumentParser(description='推播社群審核內容到 Telegram')
    parser.add_argument('--date', default=None, help='指定日期 YYYY-MM-DD')
    args   = parser.parse_args()
    target = date.fromisoformat(args.date) if args.date else None
    push_review(target_date=target)


if __name__ == '__main__':
    main()
