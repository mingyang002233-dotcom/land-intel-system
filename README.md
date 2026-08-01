# 老蕭 Land Intel System

主動追蹤地主動態的土地情報系統。核心流程：foundi 謄本調閱 → YAML 自動解析 → SQLite 主清冊更新 → 實價電傳決策工作簿 / 需要時輸出清冊檢視 → Telegram 查詢與推播。

## 快速開始

```bash
# 調閱謄本後下載 YAML，download_watcher 自動搬入 電傳解析/
# 執行 ingestion（更新 SQLite 主清冊；預設不更新主清冊 Excel）
python3 scripts/process_land_transcripts.py

# 需要人工檢視主清冊時，另外由 SQLite 匯出檢視檔
# 可直接雙擊：Desktop/excel土地資料維護/輸出主清冊檢視.command

# 產生正式實價電傳決策工作簿
python3 scripts/export_realprice_transcript_workorder.py --copy-human-queue
python3 scripts/validate_realprice_transcript_workorder.py

# 查看背景服務狀態
launchctl list | grep landmaster

# 查看實價登錄旬更狀態（只讀）
python3 scripts/system_health.py
python3 scripts/check_update_schedule.py
python3 scripts/monthly_update_guard.py --status
```

## 三層資料架構

| 層 | DB | 角色 |
|----|-----|------|
| 主清冊主權層 | `data/database/land_master.db` | 最終主權，不可被自動覆蓋 |
| 地主 CRM 層 | `database/housepro_sync.db` | Windows 小白機處理完成後再接回；Mac 端目前可不存在 |
| 市場情報層 | `db/land_intel.db` | 實價登錄 / 591，唯讀比對 |

## 文件

| 文件 | 說明 |
|------|------|
| **[docs/data_architecture.md](docs/data_architecture.md)** | 三層 DB 定義、資料流、黃金規則 |
| **[docs/query_routing.md](docs/query_routing.md)** | Telegram / CLI 路由規則、地號正規化 |
| **[docs/development_rules.md](docs/development_rules.md)** | 開發底線規則、禁止行為、commit 規範 |
| **[docs/REALPRICE_UPDATE_RUNBOOK.md](docs/REALPRICE_UPDATE_RUNBOOK.md)** | 實價登錄每月三次旬更、成功標記、log 判斷 |
| **[docs/PROJECT_RULES.md](docs/PROJECT_RULES.md)** | 系統邊界、正式入口摘要 |

## 主要 Scripts

| Script | 功能 |
|--------|------|
| `download_watcher.py` | 監控 ~/Downloads → 搬入 電傳解析/ |
| `process_land_transcripts.py` | foundi YAML ingestion 主流程；只寫 SQLite，不維護主清冊 Excel 內容 |
| `export_realprice_transcript_workorder.py` | 實價命中主清冊正式人工電傳決策工作簿 |
| `validate_realprice_transcript_workorder.py` | 驗證人工工作簿格式、分頁、下拉與技術備查 |
| `import_realprice_transcript_decisions.py` | 匯回人工 `電傳決策` / `人工備註` |
| `monthly_update.sh` | 實價登錄旬更入口；每月 1 / 11 / 21 14:00 先試，2 / 12 / 22、3 / 13 / 23 08:30 補試 |
| `check_update_schedule.py` | 只讀檢查實價期別與 DB 覆蓋；正式排程加 `--record` |
| `import_land_master.py` | 批量匯入 Excel 到 SQLite |
| `telegram_query_bot.py` | Telegram bot（常駐查詢入口） |
| `update_excel_realprice.py` | SQLite-first 主清冊檢視輸出輔助 |

## 正式資料檔案

| 檔案 | 說明 |
|------|------|
| `data/database/land_master.db` | SQLite 主資料庫；主清冊最終主權 |
| `Desktop/excel土地資料維護/最新完成版/老蕭LAND_MASTER.xlsx` | MASTER 標頭 / 格式範本；內容列不使用、不作為資料來源 |
