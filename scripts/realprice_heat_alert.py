#!/usr/bin/env python3
"""
realprice_heat_alert.py

Latest-period realprice heat alert. Layer 3 only.
Groups newly imported realprice rows by city/district/section/category and sends
Telegram when market成交 or 持分/共有人 signals pass thresholds.
"""

import argparse
import json
import os
import re
import sqlite3
import ssl
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / 'db' / 'land_intel.db'
PUSH_LOG = PROJECT_ROOT / 'logs' / 'realprice_heat_alert_log.json'

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE

PERIOD_RE = re.compile(r'csv/monthly/\d{4}/(\d{8})/')


def _load_env() -> dict[str, str]:
    env = {}
    for path in (PROJECT_ROOT / '.env', PROJECT_ROOT.parent / '.env'):
        if path.exists():
            for line in path.read_text(encoding='utf-8').splitlines():
                if '=' in line and not line.startswith('#'):
                    k, v = line.split('=', 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    for key in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def _send_telegram(token: str, chat_id: str, text: str) -> bool:
    ok_all = True
    chunks = [text[i:i + 3500] for i in range(0, len(text), 3500)] or ['']
    for chunk in chunks:
        data = urllib.parse.urlencode({'chat_id': chat_id, 'text': chunk}).encode()
        req = urllib.request.Request(
            f'https://api.telegram.org/bot{token}/sendMessage',
            data=data,
        )
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=15) as resp:
                ok_all = json.loads(resp.read()).get('ok', False) and ok_all
        except Exception as exc:
            print(f'[ERROR] Telegram 發送失敗：{exc}')
            ok_all = False
    return ok_all


def _load_push_log() -> dict:
    if not PUSH_LOG.exists():
        return {}
    try:
        return json.loads(PUSH_LOG.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save_push_log(log: dict) -> None:
    PUSH_LOG.parent.mkdir(parents=True, exist_ok=True)
    PUSH_LOG.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding='utf-8')


def latest_imported_period(db_path: str = str(DB_PATH)) -> str | None:
    sql = """
        SELECT source_file
        FROM import_logs
        WHERE source_file LIKE 'csv/monthly/%'
          AND status = 'success'
        ORDER BY imported_at DESC, id DESC
        LIMIT 200
    """
    with sqlite3.connect(db_path) as conn:
        for (source_file,) in conn.execute(sql):
            match = PERIOD_RE.search(source_file or '')
            if match:
                return match.group(1)
    return None


def _share_expr(alias: str = 'lt') -> str:
    return (
        f"COALESCE({alias}.note, '') LIKE '%持分%' "
        f"OR COALESCE({alias}.note, '') LIKE '%共有人%' "
        f"OR COALESCE({alias}.raw_json, '') LIKE '%持分%' "
        f"OR COALESCE({alias}.original_csv_row, '') LIKE '%持分%'"
    )


def _same_buyer_share_expr(alias: str = 'lt') -> str:
    return (
        f"({_share_expr(alias)}) AND ("
        f"COALESCE({alias}.note, '') LIKE '%買受人%' "
        f"OR COALESCE({alias}.raw_json, '') LIKE '%買受人%')"
    )


def _abnormal_expr(alias: str = 'lt') -> str:
    return (
        f"({_share_expr(alias)}) "
        f"OR COALESCE({alias}.note, '') LIKE '%親友%' "
        f"OR COALESCE({alias}.note, '') LIKE '%特殊關係%' "
        f"OR COALESCE({alias}.note, '') LIKE '%道路用地%' "
        f"OR COALESCE({alias}.note, '') LIKE '%既成道路%' "
        f"OR COALESCE({alias}.note, '') LIKE '%原住民保留地%' "
        f"OR COALESCE({alias}.note, '') LIKE '%政府機關標讓售%' "
        f"OR COALESCE({alias}.transaction_target, '') LIKE '%車位%'"
    )


def _unit_expr(alias: str = 'lt') -> str:
    return f"""
        CASE
            WHEN (COALESCE({alias}.transaction_target, '') LIKE '%房地%'
                  OR COALESCE({alias}.transaction_target, '') LIKE '%建物%')
                 AND {alias}.building_area_sqm IS NOT NULL
                 AND {alias}.building_area_sqm > 0
                 AND {alias}.total_price_wan IS NOT NULL
            THEN {alias}.total_price_wan / ({alias}.building_area_sqm / 3.305785)
            ELSE COALESCE({alias}.total_price_wan / NULLIF({alias}.area_ping, 0), {alias}.unit_price_per_ping_wan)
        END
    """


def _market_case(alias: str = 'lt') -> str:
    return (
        f"CASE WHEN NOT ({_abnormal_expr(alias)}) "
        f"AND ({alias}.area_ping IS NULL OR {alias}.area_ping >= 5) "
        f"AND ({alias}.total_price_wan IS NULL OR {alias}.area_ping IS NULL OR {_unit_expr(alias)} >= 0.5) "
        "THEN 1 ELSE 0 END"
    )


def _period_label(period: str) -> str:
    d = date(int(period[:4]), int(period[4:6]), int(period[6:8]))
    return f'{d.year - 1911}年{d.month}月{d.day}日'


def _norm_land_number(raw: str | None) -> str:
    if not raw:
        return ''
    text = str(raw).strip()
    if not text:
        return ''
    match = re.fullmatch(r'(\d{4})(\d{4})', text)
    if match:
        return f'{match.group(1)}-{match.group(2)}'
    return text


def _extract_land_number(text: str | None) -> str:
    if not text:
        return ''
    match = re.search(r'(\d[\d\-\/]*)\s*地號', text)
    return match.group(1) if match else ''


def _record_land_numbers(conn: sqlite3.Connection, record_id: str | None, fallback: str | None, limit: int = 6) -> list[str]:
    seen = []

    def add(value: str | None) -> None:
        value = _norm_land_number(value)
        if value and value not in seen:
            seen.append(value)

    add(fallback)
    add(_extract_land_number(fallback))
    if record_id:
        rows = conn.execute(
            """
            SELECT land_number, location_raw
            FROM land_details
            WHERE record_id = ?
            ORDER BY id
            LIMIT ?
            """,
            (record_id, limit),
        ).fetchall()
        for land_no, loc in rows:
            add(land_no)
            add(_extract_land_number(loc))
    return seen[:limit]


def _sample_transactions(conn: sqlite3.Connection, period: str, row: dict, limit: int = 5) -> list[dict]:
    prefix = f'csv/monthly/{period[:4]}/{period}/%'
    market_case = _market_case('lt')
    sql = f"""
        SELECT
            lt.record_id, lt.city, lt.district, lt.section_name, lt.land_number,
            lt.location_raw, lt.trade_date, lt.total_price_wan, lt.area_ping,
            {_unit_expr('lt')} AS unit_wan,
            lt.note,
            {market_case} AS is_market,
            CASE WHEN {_share_expr('lt')} THEN 1 ELSE 0 END AS is_share,
            CASE WHEN {_same_buyer_share_expr('lt')} THEN 1 ELSE 0 END AS is_same_buyer_share
        FROM land_transactions lt
        WHERE lt.source_file LIKE ?
          AND lt.city IS ?
          AND lt.district IS ?
          AND lt.section_name IS ?
          AND COALESCE(lt.target_category, '') IS ?
          AND COALESCE(lt.source_kind, '') != 'rent'
          AND (lt.trade_date IS NULL OR (lt.trade_date BETWEEN '1990-01-01' AND date('now')))
        ORDER BY is_market DESC, lt.trade_date DESC, lt.total_price_wan DESC
        LIMIT ?
    """
    samples = []
    for r in conn.execute(
        ' '.join(sql.split()),
        (
            prefix,
            row.get('city'),
            row.get('district'),
            row.get('section_name'),
            row.get('target_category') or '',
            limit,
        ),
    ):
        item = dict(r)
        item['land_numbers'] = _record_land_numbers(
            conn,
            item.get('record_id'),
            item.get('land_number') or item.get('location_raw'),
        )
        samples.append(item)
    return samples


def build_alerts(
    period: str,
    db_path: str = str(DB_PATH),
    top_n: int = 8,
    min_market_count: int = 3,
    min_share_count: int = 3,
) -> list[dict]:
    prefix = f'csv/monthly/{period[:4]}/{period}/%'
    market_case = _market_case('lt')
    share_expr = _share_expr('lt')
    same_buyer_share_expr = _same_buyer_share_expr('lt')
    unit_expr = _unit_expr('lt')
    market_total_expr = f"CASE WHEN ({market_case}) = 1 THEN COALESCE(lt.total_price_wan, 0) ELSE 0 END"
    market_unit_expr = f"CASE WHEN ({market_case}) = 1 THEN {unit_expr} ELSE NULL END"

    sql = f"""
        SELECT
            lt.city,
            lt.district,
            lt.section_name,
            COALESCE(lt.target_category, '') AS target_category,
            COUNT(*) AS total_count,
            SUM({market_case}) AS market_count,
            SUM(CASE WHEN {share_expr} THEN 1 ELSE 0 END) AS share_count,
            SUM(CASE WHEN {same_buyer_share_expr} THEN 1 ELSE 0 END) AS same_buyer_share_count,
            MAX(lt.trade_date) AS latest_date,
            SUM({market_total_expr}) AS market_total_wan,
            AVG({market_unit_expr}) AS avg_unit_wan,
            (SUM({market_case}) * 10 + MIN(SUM({market_total_expr}) / 5000.0, 20)) AS heat_score
        FROM land_transactions lt
        WHERE lt.source_file LIKE ?
          AND COALESCE(lt.source_kind, '') != 'rent'
          AND lt.section_name IS NOT NULL
          AND TRIM(lt.section_name) != ''
          AND (lt.trade_date IS NULL OR (lt.trade_date BETWEEN '1990-01-01' AND date('now')))
        GROUP BY lt.city, lt.district, lt.section_name, COALESCE(lt.target_category, '')
        HAVING market_count >= ? OR share_count >= ?
        ORDER BY heat_score DESC, market_count DESC, share_count DESC, market_total_wan DESC
        LIMIT ?
    """
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = [
            dict(r)
            for r in conn.execute(
                ' '.join(sql.split()),
                (prefix, min_market_count, min_share_count, top_n),
            ).fetchall()
        ]
        for row in rows:
            row['period'] = period
            row['samples'] = _sample_transactions(conn, period, row)
    return rows


def _money_wan(value) -> str:
    if value is None:
        return 'N/A'
    value = float(value)
    if value >= 10000:
        return f'{value / 10000:.2f}億'
    return f'{value:.0f}萬'


def _unit(value) -> str:
    return f'{float(value):.1f}萬/坪' if value is not None else 'N/A'


def format_alerts(alerts: list[dict], period: str) -> str:
    if not alerts:
        return f'✅ 實價熱度成交提醒｜{period}（{_period_label(period)}）\n\n未達熱區提醒門檻。'

    lines = [
        f'🔥 實價熱度成交提醒｜{period}（{_period_label(period)}）',
        '只算一般市場成交；持分/共有人另列，不灌進熱度。',
        ''
    ]
    for i, row in enumerate(alerts, 1):
        place = f"{row.get('city') or ''}{row.get('district') or ''}"
        section = row.get('section_name') or ''
        category = row.get('target_category') or '未分類'
        market_count = int(row.get('market_count') or 0)
        share_count = int(row.get('share_count') or 0)
        same_buyer_share_count = int(row.get('same_buyer_share_count') or 0)
        lines.append(f'{i}. {place}｜{section}｜{category}')
        lines.append(
            f'市場成交 {market_count} 筆｜最新 {row.get("latest_date") or "N/A"}｜'
            f'均價 {_unit(row.get("avg_unit_wan"))}｜總額 {_money_wan(row.get("market_total_wan"))}'
        )
        if share_count:
            msg = f'⚠️ 持分/共有人 {share_count} 筆，已排除在熱度外'
            if same_buyer_share_count:
                msg += f'；其中 {same_buyer_share_count} 筆疑似同買方持分整合'
            lines.append(msg)
        lines.append('地段地號：')
        for sample in row.get('samples', [])[:5]:
            land_numbers = '、'.join(f'{x}地號' for x in sample.get('land_numbers', [])) or '地號未解析'
            total = _money_wan(sample.get('total_price_wan'))
            unit = _unit(sample.get('unit_wan'))
            tags = []
            if sample.get('is_share'):
                tags.append('持分')
            if sample.get('is_same_buyer_share'):
                tags.append('疑似同買方持分整合')
            tag = f'（{" / ".join(tags)}）' if tags else ''
            lines.append(f'  - {sample.get("trade_date") or "N/A"}｜{section}｜{land_numbers}｜{total}｜{unit}{tag}')
        lines.append('')
    return '\n'.join(lines).rstrip()


def push_alerts(alerts: list[dict], period: str, dry_run: bool = False) -> int:
    if not alerts:
        print(format_alerts(alerts, period))
        return 0

    log = _load_push_log()
    new_alerts = []
    for row in alerts:
        key = '|'.join([
            period,
            row.get('city') or '',
            row.get('district') or '',
            row.get('section_name') or '',
            row.get('target_category') or '',
        ])
        if log.get(key):
            print(f'[skip] 已推播：{key}')
            continue
        row['_push_key'] = key
        new_alerts.append(row)

    if not new_alerts:
        print('✅ 本期熱度提醒已推播過，跳過。')
        return 0

    msg = format_alerts(new_alerts, period)
    print(msg)
    if dry_run:
        print('\n[dry-run] 未發送 Telegram，未寫入推播紀錄。')
        return 0

    env = _load_env()
    token = env.get('TELEGRAM_BOT_TOKEN', '')
    chat_id = env.get('TELEGRAM_CHAT_ID', '')
    if not token or not chat_id:
        print('[ERROR] 未設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID')
        return 0

    if not _send_telegram(token, chat_id, msg):
        return 0

    today = date.today().isoformat()
    for row in new_alerts:
        log[row['_push_key']] = today
    _save_push_log(log)
    print(f'[push] 已推播 {len(new_alerts)} 組熱度成交提醒')
    return len(new_alerts)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='最新實價登錄熱度成交提醒')
    parser.add_argument('--db', default=str(DB_PATH))
    parser.add_argument('--period', help='指定期別，例如 20260511；預設使用最新匯入期別')
    parser.add_argument('--top', type=int, default=8)
    parser.add_argument('--min-market-count', type=int, default=3)
    parser.add_argument('--min-share-count', type=int, default=3)
    parser.add_argument('--push', action='store_true', help='推播到 Telegram')
    parser.add_argument('--dry-run', action='store_true', help='只印出，不推播且不寫去重紀錄')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    period = args.period or latest_imported_period(args.db)
    if not period:
        print('找不到最新匯入期別。')
        return 0
    alerts = build_alerts(
        period,
        db_path=args.db,
        top_n=args.top,
        min_market_count=args.min_market_count,
        min_share_count=args.min_share_count,
    )
    if args.push:
        push_alerts(alerts, period, dry_run=args.dry_run)
    else:
        print(format_alerts(alerts, period))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
