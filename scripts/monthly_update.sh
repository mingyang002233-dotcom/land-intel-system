#!/bin/bash
# monthly_update.sh
# LAND 系統實價登錄旬更腳本。
# 由 launchd 在官方發布日 1/11/21 下午先試，2/12/22 與 3/13/23 早上補試。

set -euo pipefail

PROJECT_DIR="/Users/xiaomingyang/projects/land-intel-system"
PYTHON="/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"
LOG_DIR="$PROJECT_DIR/logs"
LOG_FILE="$LOG_DIR/monthly_update_$(date +%Y%m%d).log"

# ── 進入專案目錄 ──────────────────────────────────────
cd "$PROJECT_DIR"
mkdir -p "$LOG_DIR"

if [ "${LAND_FORCE_UPDATE:-0}" != "1" ]; then
  set +e
  "$PYTHON" scripts/monthly_update_guard.py --status
  GUARD_STATUS=$?
  set -e
  case "$GUARD_STATUS" in
    0)
      echo "[monthly_update] 本期已完成，跳過旬更。若要強制執行，設定 LAND_FORCE_UPDATE=1。"
      exit 0
      ;;
    2)
      echo "[monthly_update] 本期尚未完成，開始旬更。"
      ;;
    3)
      echo "[monthly_update] 官方尚未釋出本期期別，只做輕量檢查後停止。"
      exit 0
      ;;
    *)
      echo "[monthly_update] 補跑檢查失敗，停止執行。status=$GUARD_STATUS"
      exit "$GUARD_STATUS"
      ;;
  esac
fi

notify_failure() {
  status=$?
  if [ "$status" -ne 0 ]; then
    "$PYTHON" scripts/notify_update.py --failure "$LOG_FILE" || true
  fi
  exit "$status"
}
trap notify_failure EXIT

# ── 執行並同時輸出到終端與 log ──────────────────────
{
  echo "======================================================"
  echo "  LAND 實價旬更 開始：$(date '+%Y-%m-%d %H:%M:%S')"
  echo "======================================================"

  # Step 1: 下載新期別
  echo ""
  echo "[Step 1] 下載最新增量期別"
  "$PYTHON" scripts/download_realprice.py --period auto
  echo ""

  # Step 2: 維護 pipeline
  echo "[Step 2] 維護 pipeline（parse + backfill + cleanup + validate）"
  "$PYTHON" scripts/maintenance_pipeline.py
  echo ""

  # Step 2b: trade_date 範圍唯讀檢查（警告用，不中斷流程）
  echo "[Step 2b] 檢查 trade_date 異常（warning only）"
  set +e
  TRADE_DATE_CHECK_OUTPUT=$("$PYTHON" scripts/check_trade_date_range.py 2>&1)
  TRADE_DATE_CHECK_STATUS=$?
  set -e
  echo "$TRADE_DATE_CHECK_OUTPUT"
  if [ "$TRADE_DATE_CHECK_STATUS" -ne 0 ]; then
    echo "[警告] trade_date 檢查腳本執行失敗，不中斷月更新。status=$TRADE_DATE_CHECK_STATUS"
  else
    BAD_DATE_COUNT=$(printf '%s\n' "$TRADE_DATE_CHECK_OUTPUT" | sed -n 's/^異常筆數:[[:space:]]*//p' | tr -d ',[:space:]')
    if [ -n "${BAD_DATE_COUNT:-}" ] && [ "$BAD_DATE_COUNT" -gt 0 ] 2>/dev/null; then
      echo "[警告] 偵測到 trade_date 異常資料 $BAD_DATE_COUNT 筆，不中斷月更新。"
    fi
  fi
  echo ""

  # Step 3: 更新覆蓋狀態紀錄
  echo "[Step 3] 檢查更新覆蓋狀態並寫入 update_history"
  "$PYTHON" scripts/check_update_schedule.py --record
  echo ""

  # Step 4: Telegram 通知
  echo "[Step 4] 發送 Telegram 更新通知"
  "$PYTHON" scripts/notify_update.py
  echo ""

  # Step 5: 最新期別實價熱度成交提醒（含地段地號）
  echo "[Step 5] 最新期別實價熱度成交提醒"
  "$PYTHON" scripts/realprice_heat_alert.py --push
  echo ""

  # Step 6: 官方人工查詢站主力行政區補抓（UI 與 CSV 不同步時的快速市場層）
  echo "[Step 6] 官方人工查詢站主力行政區補抓"
  "$PYTHON" scripts/official_realprice_ui_snapshot.py --apply
  echo ""

  # Step 7: 主清冊 × 實價登錄電傳決策清單（正式人工入口）
  echo "[Step 7] 主清冊實價電傳決策清單"
  "$PYTHON" scripts/import_master_address_followups.py --apply
  "$PYTHON" scripts/reconcile_address_followups_with_transcripts.py --apply
  "$PYTHON" scripts/update_address_followup_realprice_tracking.py --apply
  "$PYTHON" scripts/export_realprice_transcript_workorder.py --copy-human-queue
  "$PYTHON" scripts/validate_realprice_transcript_workorder.py
  "$PYTHON" scripts/import_realprice_transcript_decisions.py \
    "/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理/實價登錄命中主清冊_電傳決策_日期修正版_$(date +%Y%m%d).xlsx"
  echo ""

  # Step 8: 591 土地情報收集 + 情報摘要推播
  echo "[Step 8] 591 土地情報收集"
  "$PYTHON" scripts/intel_591.py scrape
  "$PYTHON" scripts/intel_591.py snapshot
  echo ""

  echo "[Step 8b] 土地情報摘要推播"
  "$PYTHON" scripts/telegram_summary.py
  echo ""

  # Step 9: 實價雷達推播（僅 S/A 級）
  echo "[Step 9] 實價異常成交雷達推播"
  "$PYTHON" scripts/radar.py anomaly --push
  echo ""

  # Step 10: 只讀健康檢查（失敗只記錄，不中斷已完成流程）
  echo "[Step 10] 系統健康檢查"
  if python3 scripts/system_health.py; then
    echo "[健康檢查] OK"
  else
    echo "[健康檢查] FAIL（請查看上方 system_health.py 輸出）"
  fi
  echo ""

  # Step 11: 寫入本期成功標記，供後續補跑判斷使用
  echo "[Step 11] 寫入旬更成功標記"
  "$PYTHON" scripts/monthly_update_guard.py --mark-success
  echo ""

  echo "======================================================"
  echo "  LAND 實價旬更 完成：$(date '+%Y-%m-%d %H:%M:%S')"
  echo "======================================================"

} 2>&1 | tee "$LOG_FILE"
