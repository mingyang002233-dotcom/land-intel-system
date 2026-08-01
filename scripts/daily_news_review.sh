#!/bin/bash
# daily_news_review.sh — 每日土地新聞候選 + Telegram 審核推播
# 由 launchd 每天 08:30 觸發，也可手動執行。

set -euo pipefail

PROJECT_DIR="/Users/xiaomingyang/projects/land-intel-system"
PYTHON="/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"
LOG_DIR="$PROJECT_DIR/logs"
LOG_FILE="$LOG_DIR/daily_news_review_$(date +%Y%m%d).log"

cd "$PROJECT_DIR"
mkdir -p "$LOG_DIR"

has_successful_run_today() {
  "$PYTHON" - "$PROJECT_DIR/db/land_intel.db" <<'PY'
import sqlite3
import sys
from datetime import date

db_path = sys.argv[1]
conn = sqlite3.connect(db_path)
try:
    row = conn.execute(
        """
        SELECT COUNT(*)
        FROM news_runs
        WHERE run_date = ?
          AND status = 'ok'
          AND total_candidates > 0
        """,
        (date.today().isoformat(),),
    ).fetchone()
    print(1 if row and row[0] else 0)
finally:
    conn.close()
PY
}

notify_failure() {
  local status="$1"
  "$PYTHON" - "$LOG_FILE" "$status" <<'PY'
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

project = Path('/Users/xiaomingyang/projects/land-intel-system')
env = {}
for line in (project / '.env').read_text(encoding='utf-8').splitlines():
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k.strip()] = v.strip().strip('"').strip("'")

token = env.get('TELEGRAM_BOT_TOKEN', '')
chat_id = env.get('TELEGRAM_CHAT_ID', '')
if not token or not chat_id:
    sys.exit(0)

log_path = Path(sys.argv[1])
status = sys.argv[2]
tail = ''
if log_path.exists():
    tail = '\n'.join(log_path.read_text(errors='replace').splitlines()[-25:])[-3000:]

text = f"""❌ 每日土地新聞候選流程失敗

狀態碼：{status}
log：{log_path}

最後紀錄：
{tail}"""
data = urllib.parse.urlencode({'chat_id': chat_id, 'text': text}).encode()
try:
    with urllib.request.urlopen(
        f'https://api.telegram.org/bot{token}/sendMessage',
        data=data,
        timeout=15,
    ) as r:
        json.loads(r.read())
except Exception:
    pass
PY
}

set +e
{
  echo "======================================================"
  echo "  LAND 每日新聞候選 開始：$(date '+%Y-%m-%d %H:%M:%S')"
  echo "======================================================"

  if [ "$(has_successful_run_today)" = "1" ]; then
    echo "  今日已有成功新聞候選，略過補跑。"
    exit 0
  fi

  "$PYTHON" scripts/social_generator.py --push-review

  echo "======================================================"
  echo "  LAND 每日新聞候選 完成：$(date '+%Y-%m-%d %H:%M:%S')"
  echo "======================================================"

} 2>&1 | tee -a "$LOG_FILE"

status=${PIPESTATUS[0]}
set -e
if [ "$status" -ne 0 ]; then
  notify_failure "$status"
  exit "$status"
fi
