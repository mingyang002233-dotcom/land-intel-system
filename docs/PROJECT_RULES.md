# LAND Project Rules

> 目的：快速說明 LAND 專案的系統邊界、正式入口與避免重複邏輯的原則。  
> 這份文件是工程規則摘要，詳細架構請見：
> - **[docs/data_architecture.md](data_architecture.md)** — 三層 DB 定義
> - **[docs/query_routing.md](query_routing.md)** — Telegram / CLI 路由規則
> - **[docs/development_rules.md](development_rules.md)** — 開發底線規則

## 1. 三層 DB 架構（摘要）

| 層 | DB | 角色 |
|----|-----|------|
| 主清冊主權層 | `land_master.db` | 最終主權，不可被自動覆蓋 |
| 地主 CRM 層 | `housepro_sync.db` | Windows 小白機整理後接回；唯讀補強 |
| 市場情報層 | `land_intel.db` | 實價登錄 / 591，唯讀比對 |
| 新聞內容情報 | `land_intel.db` | `news_runs` / `news_articles`，只做新聞候選、週報與 AI 分析交接 |

> 詳細定義見 [data_architecture.md](data_architecture.md)

## 2. 系統邊界

本專案有三條正式主線，不可混用。

### A. 地主維護主線（→ land_master.db）

用途：
- foundi 謄本 / YAML ingestion
- 地主異動追蹤
- `land_master.db` 主權資料維護
- Excel MASTER 標題/格式範本與輸出檢視

核心資料：
- `data/database/land_master.db`
- `Desktop/excel土地資料維護/最新完成版/老蕭LAND_MASTER.xlsx`（範本/輸出格式，不是主資料來源）

正式入口：
- `scripts/process_land_transcripts.py`
- `scripts/export_realprice_transcript_workorder.py`（實價命中人工電傳決策正式入口）
- `scripts/import_land_master.py`
- `scripts/telegram_query_bot.py`（/地主 指令）

### B. 地主 CRM 補強（→ housepro_sync.db，唯讀）

用途：
- 電話 / 身分證 / 地址補完
- 地主聯絡資料查詢

核心資料：
- `database/housepro_sync.db` / `database/housepro_active_v2.db` / USB derived 只讀來源

正式入口：
- `scripts/query_unified.py`（地主查詢主入口；Layer 2 補強只讀）
- `scripts/query_housepro_active_v2.py`（active v2 只讀查詢）
- `scripts/query_identity_candidates.py`（候選線索查詢）
- `scripts/query_housepro_identity_candidates.py`（電傳遮罩身分證候選）

### C. 實價 / 591 / 情報推播主線（→ land_intel.db）

用途：
- 實價 CSV 匯入
- 591 土地情報
- 實價旬更、週報、摘要推播、異常成交雷達
- Telegram polling 查詢

核心資料：
- `db/land_intel.db`

正式入口：
- `scripts/monthly_update.sh`
- `scripts/weekly_report.sh`
- `scripts/telegram_summary.py`
- `scripts/radar.py`
- `scripts/telegram_query_bot.py`
- `scripts/query_land.py`

## 2. 正式入口

不要繞過既有入口自行拼流程。

### 地主維護

- `process_land_transcripts.py`
  foundi YAML → SQLite `land_master.db` → 實價電傳決策結案 → Telegram 摘要；Excel 輸出/格式同步需依當前 SQLite-first 規則執行
- `export_realprice_transcript_workorder.py`
  實價登錄命中主清冊的正式人工電傳決策清單；輸出後必須接 `validate_realprice_transcript_workorder.py` 與 `import_realprice_transcript_decisions.py` dry-run
- `import_land_master.py`
  歷史 Excel / 匯入檔 → `land_master.db`
- `telegram_query_bot.py`
  手機端地主查詢、自然人線索查詢、實價 / 排行與新聞候選工作台

### 情報 / 更新 / 推播

- `monthly_update.sh`
  實價登錄旬更總入口；每月 1 / 11 / 21 先試，2 / 12 / 22、3 / 13 / 23 補試，執行下載、維護、通知、591、摘要、radar 與實價電傳決策工作簿
- `weekly_report.sh`
  週報總入口；產新聞週報檔案 + Google Trends 推播
- `telegram_summary.py`
  591 / listings 摘要 Telegram 推播
- `radar.py`
  異常成交雷達；`anomaly --push`
- `keyword_trends.py`
  Google Trends 週趨勢；`--push`
- `social_generator.py`
  每日新聞候選工廠；可 `--push-review` 推審核稿
- `daily_news_review.sh`
  每日新聞候選正式排程入口，包裝 `social_generator.py --push-review`；先檢查今天是否已有成功候選，失敗時推 Telegram 通知
- `push_social_review.py`
  只負責把既有 review queue 推送到 Telegram

## 3. Daily / Weekly / Monthly 分工

### Daily

- `social_generator.py`
  產生每日新聞候選與 review queue
- `daily_news_review.sh`
  每日 08:30 由 `com.laoxiao.land.daily-news-review` 執行，寫入 `news_runs` / `news_articles` 並產出 `AI_WORK_ORDER.md`；`RunAtLoad=true`，Mac 錯過 08:30 時會在開機 / 載入後補跑，已有成功候選則跳過
- `push_social_review.py`
  推送 Telegram 審核稿

這條線的定位是「審核稿」，不是正式自動發布。

### Weekly

- `weekly_report.sh`
  跑 `weekly_report.py` 產生週報檔案
- `keyword_trends.py --push`
  推送 Google Trends 趨勢摘要

### Realprice Decadal Update

- `monthly_update.sh`
  跑實價資料增量、資料維護、Telegram 通知、591 摘要、radar 與實價電傳決策工作簿；檔名沿用 monthly，但實際是每月三次旬更

不要把 daily 邏輯塞進 weekly / realprice update，也不要把實價資料更新責任移到 daily。

## 4. social_generator 與 push 層責任分離

### `social_generator.py` 的責任

- 抓 Google News / 政策 / 區段徵收 / 市地重劃 / 交通建設新聞
- 依既有規則去重、排除低價值新聞、評分、生成候選
- 輸出到 `outputs/social/review_queue/YYYY-MM-DD/post_*`
- 寫入 `db/land_intel.db` 的 `news_runs` / `news_articles`
- 每日候選資料夾產生 `AI_WORK_ORDER.md`，供 GPT / Gemini / Claude / Codex 接續分析

### `push_social_review.py` 的責任

- 讀取既有 review queue
- 包裝 Telegram 審核稿格式
- 控制分頁、訊息長度、連結顯示

規則：
- 不要在 push 層重做第二套新聞抓取規則
- 不要在 push 層重做第二套評分規則
- 不要在 `social_generator.py` 內塞入 Telegram 顯示細節以外的流程耦合

## 5. 正式主檔規則

地主主系統唯一正式主檔：

`/Users/xiaomingyang/projects/land-intel-system/data/database/land_master.db`

MASTER Excel 範本：

`/Users/xiaomingyang/Desktop/excel土地資料維護/最新完成版/老蕭LAND_MASTER.xlsx`

規則：
- `land_master.db` 是主清冊最終主權
- `老蕭LAND_MASTER.xlsx` 保留固定檔名，作為標題/格式範本與必要輸出模板
- 禁止另存 `最新.xlsx` / `完成版.xlsx` / `copy.xlsx` / `timestamp.xlsx`
- 正式資料修改優先寫 SQLite，不直接把 Excel 當資料庫改
- 若要測試，使用 `老蕭LAND_MASTER_TEST.xlsx`

正式業務規則以 `docs/system_current_state.md`、任務 runbook 與對應 Skill 為準。

## 6. 已有規則，不要再建立第二套邏輯

以下規則已存在，新增功能前先確認是否能直接沿用：

- 電傳 → SQLite 入庫規則：`process_land_transcripts.py`（MASTER Excel 不參與資料維護）
- 實價電傳決策 action queue：`export_realprice_transcript_workorder.py`
- 實價異常日期 warning：`check_trade_date_range.py`
- 新聞去重 / 排除規則 / 候選池：`social_generator.py`
- 新聞候選 SQLite 留存：`news_runs` / `news_articles`
- Google Trends 趨勢：`keyword_trends.py`
- 實價異常成交雷達：`radar.py`
- 591 摘要推播：`telegram_summary.py`

原則：
- 同一個概念只能有一個正式入口
- 若已有規則，優先重用，不另開平行版本
- 若必須新增，先明確說明為何不能沿用舊規則

## 7. 腳本狀態判讀

### 正式系統

- `process_land_transcripts.py`
- `export_realprice_transcript_workorder.py`
- `import_realprice_transcript_decisions.py`
- `import_land_master.py`
- `telegram_query_bot.py`
- `monthly_update.sh`
- `weekly_report.sh`
- `telegram_summary.py`
- `radar.py`
- `telegram_query_bot.py`
- `query_land.py`
- `social_generator.py`
- `push_social_review.py`
- `daily_news_review.sh`

### 偏輔助 / 周邊

- `notify_update.py`
- `keyword_trends.py`
- `check_trade_date_range.py`
- `download_watcher.py`

## 8. 不要再亂動的區域

以下區域一旦改動，會牽動正式資料流程：

- `scripts/process_land_transcripts.py`
- `scripts/monthly_update.sh`
- `scripts/social_generator.py` 的新聞抓取 / 評分規則
- SQLite 主檔與 Excel MASTER 範本命名/路徑

若不是明確需求，優先在「包裝層」處理：
- Telegram 顯示格式
- 分頁
- launchd / 排程
- dry-run / 檢查腳本
