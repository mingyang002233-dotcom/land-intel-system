# 老蕭 Land Intel System

主動追蹤地主動態的土地情報系統。核心流程：foundi 謄本調閱 → YAML 自動解析 → SQLite 主資料庫 → 查詢、稽核與報表輔助工具。

## 快速開始

```bash
# 調閱謄本後下載 YAML，download_watcher 自動搬入 電傳解析/
# 執行 ingestion（先更新 SQLite；正式 Excel 寫回需另走受控流程）
python3 scripts/process_land_transcripts.py

# 統一查詢入口
python3 scripts/query_unified.py --help

# HousePro active v2 查詢
python3 scripts/query_housepro_active_v2.py F129477081 --limit 1

# 系統煙霧測試
python3 scripts/smoke_test.py
```

## 文件

目前狀態、資料架構、查詢路由與開發規則請見 `docs/` 內的現行文件。

## 主要 Scripts

| Script | 功能 |
|--------|------|
| `download_watcher.py` | 監控 ~/Downloads → 搬入 電傳解析/ |
| `process_land_transcripts.py` | foundi YAML ingestion 主流程 |
| `import_land_master.py` | 批量匯入 Excel 到 SQLite |
| `query_unified.py` | 統一查詢入口 |
| `query_housepro_active_v2.py` | HousePro active v2 查詢 |
| `update_excel_realprice.py` | 主清冊加實價比對欄 |
| `system_dashboard.py` | 系統狀態摘要 |

## 正式資料檔案

| 檔案 | 說明 |
|------|------|
| `data/database/land_master.db` | SQLite 主資料庫 |
| `Desktop/excel土地資料維護/最新完成版/老蕭LAND_MASTER.xlsx` | Excel 主清冊（唯一正式主檔） |
| `Desktop/excel土地資料維護/最新完成版/實價提醒報表_最新完成版.xlsx` | 實價提醒報表 |
