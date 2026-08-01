# Development Rules

> 版本：2026-05-30
> 這份文件是所有程式開發的底線規則，任何新功能、修改都必須符合。

---

## 0. 修改後文件同步規則（必讀，所有修改皆適用）

任何核心 routing / query / pagination / pipeline / Telegram UX 修改完成後，
AI 必須主動判斷以下四個文件是否需要同步更新，**不等使用者提醒**：

| 文件 | 需更新的情況 |
|------|-------------|
| `docs/system_current_state.md` | routing 邏輯、session mode、UX 行為、已知問題、待辦有變動 |
| `docs/development_rules.md`（本文件） | 新增或修改通用開發規則、驗收流程、禁止事項 |
| `docs/REALPRICE_UPDATE_RUNBOOK.md` | 實價登錄下載、旬更排程、完成依據、CSV/ZIP 暫存規則有變動 |
| `~/.codex/skills/*` | 對應 Skill 的 decision tree、介面規範、禁止事項有實質變動 |

**判斷原則**：
- 改了程式行為 → 先問自己「下一個 AI session 讀文件，會不會誤解現況？」若會，就更新。
- 改了規則或禁止事項 → 一定要寫進文件，不能只存在對話紀錄裡。
- 只改提示文字、log、error message 等不影響 routing 的細節 → 可不更新。
- 若判斷不需更新，commit message 內應簡短說明原因（例：`僅改提示文字，routing 不變`）。

**禁止事項**：
- 禁止修改核心 routing 後不更新 `system_current_state.md`
- 禁止新增 Skill 後不更新 `development_rules.md §12` 的 Skill 索引
- 禁止以「文件之後再補」為由跳過同步

---

## 1. DB 層定義（不可違反）

| 層 | DB | 角色 | 寫入權 |
|----|-----|------|--------|
| 主清冊主權層 | `land_master.db` | 最終主權，所有確認以此為準 | 人工 + 有限自動（需 dry-run） |
| 地主 CRM 層 | `housepro_sync.db` | 地主補強資料，唯讀補查 | ETL 同步只可（不可單筆回寫） |
| 市場情報層 | `land_intel.db` | 市價 / 實價登錄，唯讀比對 | 只可由 ETL 批量匯入 |

## 2. SQLite-first

- `land_master.db` 是所有批次修正的主戰場。
- Excel 不是主資料庫。MASTER Excel = 空白輸入模板；output Excel = 輸出檢視。
- 批次修正邏輯只寫進 SQLite，不直接修改 Excel。
- 所有批次 UPDATE 使用 `land_master.id` 做 key，不用多欄組合 key。

## 3. 自動寫回規則

凡會修改 `land_master.db` 的操作：

1. **先 dry-run**：輸出影響筆數 + sample。
2. **人工確認後才 --apply**。
3. **--apply 前備份 SQLite**：`land_master_backup_TIMESTAMP.db`。
4. **執行後輸出 change_log.csv**：含 id / before / after / action / timestamp。

housepro_sync.db 資料補回主清冊，需人工確認每一筆，不可批量自動同步。

## 4. 跨層禁止行為

- `land_intel.db` 資料不可自動寫入 `land_master.db`
- `housepro_sync.db` 資料不可自動覆蓋 `land_master.db`
- 三層 DB 不可混用做 JOIN 寫入
- 不可用任何 DB 覆蓋主清冊的 `note`（備註欄）
- 不可 commit Excel 檔案到 git

## 5. ETL 規則

- 所有 ETL 必須寫 `_sync_log`（table 或 CSV）
- sync_log 最低欄位：timestamp / source / target / row_count / status / message
- ETL 失敗必須 rollback，不可留下半寫狀態
- 純狀態檢查預設只讀；若需要寫稽核紀錄，必須用明確參數（例如 `--record`）
- 實價登錄旬更完成與否以 `update_history.action_required = monthly_update_success:YYYY-MM-DD` 為主要依據，log 只能輔助判斷
- 已匯入的實價期別以 `import_logs` / `land_transactions` 判斷，不可只因 ZIP/CSV 暫存檔不存在就判定未匯入

## 6. 查詢規則

- Telegram 回覆必須明確標示查的是哪一層 DB
- 查詢模組必須以唯讀模式連接（`mode=ro`）
- 所有查詢設上限（LIMIT）
- Layer 1 主清冊「預設 active 查詢」一律走 DB view：`land_master_active`
- 只有在明確需要歷史 / 舊段比對時，才可查 `land_master` 全量資料（例如 CLI `--include-archived`）
- 不可在程式內重複散落 `archived_%` 字串條件；active 過濾邏輯以 DB view 為單一來源

## 7. 程式設計底線

- 最小修改：不加入 task 範圍外的功能
- 不提前抽象：三段相似程式才考慮共用函式
- 不猜測資料：地段、小段、地號不可 AI 推測補完
- 不添加過度工程：不用 ORM、不用 async、不加 feature flag
- 每個腳本必須有 dry-run 預設（`--apply` 才正式執行）
- 目前正式人工工作簿的欄位、分頁、顏色、下拉、輸出位置與處理邏輯是最新規則；舊文件、舊 Skill、舊 changelog 若有衝突，只能當歷史背景，不可拿來覆蓋現況。
- Excel 輸出位置依用途分流，不可一律丟 `終極版/`：給同事/老蕭處理的人工工作簿放 `/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理`；處理完成給 AI 匯回的檔案放 `/Users/xiaomingyang/Desktop/人工資料處理區/處理完成AI處理區`；土地系統輸出檢視與報告放 `/Users/xiaomingyang/Desktop/excel土地資料維護/output`；戰情室等專門交付檔才依對應流程放 `終極版/` 子資料夾。
- Excel 讀取入口採白名單：只允許目前正式流程腳本；舊 Excel 維護腳本已移除，不再提供環境變數繞過入口
- 會讀 Excel 範本或報表的正式腳本應提供 `--strict-template`，先驗證工作表與必要欄位再執行

## 8. 程式碼 Comment 規則

在以下情況加 comment：
- 說明查的是哪一層 DB（每個腳本開頭的 DB_PATH 宣告旁）
- 說明為何不用 JOIN 跨層（如有跨層查詢邏輯）
- Dry-run vs apply 的分界點
- 地號正規化非直觀的轉換邏輯

不加 comment：
- 說明「這行做什麼」（命名清楚就夠）
- 說明任務背景、PR 背景
- 多行 docstring

## 9. 版本控制

- 不 commit Excel 檔
- 不 commit `.env`
- 不 commit `housepro_sync.db` / `housepro_active_v2.db` / USB derived DB（Layer 2 小白機資料庫不可進 Git）
- Commit message 格式：`feat/fix/refactor/docs: 動作說明`

## 10. 禁止的捷徑

- 不 `--no-verify` 跳過 hook
- 不 `git reset --hard` 捨棄未確認的修改
- 不刪除 backup/ 下的任何備份（除非明確確認）
- 不在 `main` 上 force push

## 11. Telegram 功能修改驗收規則

任何 Telegram bot 功能修改（新增查詢、按鈕、分頁、提示文字、routing），**不論大小**，都必須完成以下驗收清單才算完成：

目前正式收訊模式是本機 `telegram_query_bot.py` polling。不要在未確認的情況下重新設定 Telegram webhook 到 n8n，因為 webhook active 會讓本機 `getUpdates` 失效。

### 11.1 主選單（LAND 工作台 Reply Keyboard）

- 新功能是否需要對應按鈕？若需要，確認已加入 `WORKBENCH_KEYBOARD`
- 工作台按鈕至少應包含 `🏠 地主查詢`、`🔎 線索查詢`、`📈 實價 / 排行`、`📰 新聞查詢`
- 舊 `INLINE_KEYBOARD_START` 只作既有訊息 callback 相容，不作正式主入口

### 11.2 Callback Handler

- 點按工作台按鈕或舊 callback 後是否進入正確 mode（`_QUERY_MODE[chat_id] = 'xxx_mode'`）
- 是否有提示使用者「下一步輸入什麼」
- `_handle_callback()` 是否有對應 `elif data == 'mode:xxx'` 分支

### 11.3 Session Mode Routing

- `process_update()` session routing 是否有處理新 mode
- 使用者輸入文字後，是否走到正確 handler
- 確認沒有被 `realprice_mode` / `land_owner_mode` / `None` fallback 誤吃

### 11.4 查詢函式連結

- 是否真的呼叫對應 `build_xxx_pages()` 或 `_handle_paged_xxx()`
- 必須有 dry-run 驗證（`python3 -c "..."` 或腳本模擬）

### 11.5 Pagination

- 多頁結果是否有 ⬅️ / ➡️ 按鈕
- `callback_data` 是否使用統一格式 `pager:{cache_key}:{idx}`，與既有 handler 相容
- 頁碼狀態按鈕使用 `pager_status:{cache_key}:{idx}`，只顯示目前頁數提示
- 翻頁優先使用 `editMessageText` 更新原訊息，不要讓每次翻頁都新增一則訊息

### 11.6 Bot 重啟

- 修改後必須重啟 bot（`launchctl unload/load`）
- 回報新 PID 與最後 log 行
- 確認 launchd 只跑一個 bot process
- 確認 Telegram webhook URL 為空；若 URL 不為空，先釐清是否有人刻意改回 n8n webhook

### 11.7 實機驗證

- 列出應在 Telegram 手動測試的指令清單
- AI 無法直接操作 Telegram；必須明確告知使用者哪些項目需要手動驗收
- 不可只靠 dry-run 聲稱「功能正常」

### 11.8 文件同步

- routing / UX / session mode 有變 → 更新 `docs/system_current_state.md`
- 通用開發規則有變 → 更新 `docs/development_rules.md`
- Skill 有涉及 → 確認 `~/.codex/skills/` 是否需同步

### 禁止事項

- **禁止**只改 handler，忘記工作台按鈕
- **禁止**只改文件，沒驗證 bot 行為
- **禁止**改 routing 後不做 dry-run
- **禁止**新增功能後不回報重啟狀態與 PID
- **禁止**同時大改多條 routing（一次一條，驗收後再繼續）

---

## 12. Codex Skills 清單

所有 AI / Claude / Codex agent 必須在對應任務前讀取以下 Skill：

| Skill | 路徑 | 適用任務 |
|-------|------|----------|
| laoxiao-workspace-handoff | `~/.codex/skills/laoxiao-workspace-handoff/SKILL.md` | 老蕭工作環境接手、AI 交接中心、長期記憶保存、文件更新判斷、AI 產出放置規則 |
| **telegram-pagination-layer** | `~/.codex/skills/telegram-pagination-layer/SKILL.md` | **Telegram 分頁架構、InlineKeyboard、pager callback、新增查詢類型必讀** |
| **telegram-unified-query** | `~/.codex/skills/telegram-unified-query/SKILL.md` | **Telegram bot 開發、/地主 routing、session mode、InlineKeyboard** |
| land-identity-resolution | `~/.codex/skills/land-identity-resolution/SKILL.md` | 地主身份確認、CRM 比對、strict 補強、candidate review、官方驗證 |
| land-db-routing | `~/.codex/skills/land-db-routing/SKILL.md` | DB 查詢路由、三層 DB 架構 |
| land-db-safe-update | `~/.codex/skills/land-db-safe-update/SKILL.md` | 任何 SQLite UPDATE / migration / 打標 |
| land-export-warroom | `~/.codex/skills/land-export-warroom/SKILL.md` | Excel 戰情室輸出 |
| land-master-output-flow | `~/.codex/skills/land-master-output-flow/SKILL.md` | 主清冊 Excel / SQLite 匯出、目前正式實價電傳決策工作簿、電傳解析輸出定位 |
| land-realprice-match | `~/.codex/skills/land-realprice-match/SKILL.md` | 實價登錄比對 |
| land-realprice-update-flow | `~/.codex/skills/land-realprice-update-flow/SKILL.md` | 實價登錄下載、匯入、每月三次旬更、trade_date 檢查 |
| land-foundi-transcript-flow | `~/.codex/skills/land-foundi-transcript-flow/SKILL.md` | 房地電傳、電傳估價、同地號多人持分次序、補最新電傳、已售出判定 |
| land-index-first | `~/.codex/skills/land-index-first/SKILL.md` | 地址快取、自然語混搭搜尋、名字/電話/地址/身分證/縣市區查詢、2 億級查詢效能 |
| land-official-old-new-landno | `~/.codex/skills/land-official-old-new-landno/SKILL.md` | 地段重測、舊新地號官方對照 |
| land-591-intel | `~/.codex/skills/land-591-intel/SKILL.md` | 591 土地情報、刊登快照、降價、新刊登、摘要推播 |
| land-news-intel-flow | `~/.codex/skills/land-news-intel-flow/SKILL.md` | 每日土地新聞候選、Google Trends 關鍵字、AI 新聞分析交接、週報、Telegram 審核推播 |
| land-housepro-reconnect | `~/.codex/skills/land-housepro-reconnect/SKILL.md` | 小白機 / HousePro CRM DB 接回、驗證、唯讀補強 |
| land-cadastral-validation | `~/.codex/skills/land-cadastral-validation/SKILL.md` | 地段/地號格式驗證 |
| land-audit-restore | `~/.codex/skills/land-audit-restore/SKILL.md` | 資料稽核與還原 |
| laoxiao-end-of-day-closeout | `~/.codex/skills/laoxiao-end-of-day-closeout/SKILL.md` | 老蕭說結束今天、收工、記錄好、放到 AI 交接中心時的收尾流程 |

完整索引以 `/Users/xiaomingyang/projects/laoxiao-ai-workbench/SKILL_INDEX.md` 為準；本節是開發文件中的最低必讀清單。

補充：不要為了翻譯英文資料夾或檔名而新增/維護中文說明對照文件；需要讓老蕭看懂時，使用中文資料夾名稱、中文檔名或在回報中用中文說明。

補充：AI 新產出的檔案應放到既有分類資料夾；不確定分類時先放 `/Users/xiaomingyang/Desktop/AI產出暫放`，不要散落在 Desktop、Downloads 或專案根目錄。

補充：若老蕭要求「保存記憶」「以後都照這樣」「讓其他 AI 知道」，不可只留在聊天裡；應依影響範圍寫入 AI 交接中心、對應 Skill 或專案文件。
