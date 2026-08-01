# Query Routing Index

版本：2026-06-02

本文件只作查詢入口索引。完整 Telegram / CLI routing 規則以 `docs/unified_identity_query.md`、`docs/system_current_state.md` 與對應 Skills 為準。

## 現行入口

| 入口 | 主要資料層 | 用途 |
|---|---|---|
| `/地主` / `/owner` / `/land` | Layer 1 `land_master_enriched_active` | 正式地主 / 土地查詢 |
| `🔎 線索查詢` / `/線索` / `/lead` | Layer 2 / derived 線索 | 姓名、身分證、電話、地址自然人線索；只供人工確認 |
| `/realprice` / `📈 實價 / 排行` | Layer 3 `land_intel.db` | 實價成交、排行、熱區 |
| `/rank` | Layer 3 `land_intel.db` | 明確排行指令，主選單已併入實價 / 排行 |
| `📰 新聞查詢` | Layer 3 `news_runs` / `news_articles` | 讀最新新聞候選，不重新抓新聞 |

## 固定規則

- `/地主` 不即時混入 CRM / HousePro 候選；主清冊查無時不提示舊 `/模糊`。
- `🔎 線索查詢` 可以讀 CRM / active v2 / no-id / USB derived，但結果必須標示只供人工確認，不代表同一人或現任地主。
- 舊 `佩佩豬`、`佩佩豬家園`、`案件偵查`、`/模糊`、`/親屬`、`/案件` 已停用，只回停用訊息，不作新功能入口。
- Telegram 正式收訊是本機 `scripts/telegram_query_bot.py` polling；不要同時啟用 webhook 收訊。
- 所有會寫 `land_master.db` 的流程必須 dry-run、備份、確認、驗證。

## 深入文件

| 任務 | 文件 / Skill |
|---|---|
| Telegram / CLI routing 詳細流程 | `docs/unified_identity_query.md` |
| 目前系統狀態與 UX 規格 | `docs/system_current_state.md` |
| DB 三層架構 | `docs/data_architecture.md` |
| Telegram routing Skill | `telegram-unified-query` |
| Telegram 分頁 Skill | `telegram-pagination-layer` |
