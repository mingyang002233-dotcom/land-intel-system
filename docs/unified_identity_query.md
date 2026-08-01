# Unified Identity Query — 統一地主查詢入口

版本：v2.0
日期：2026-06-02（最後更新）
實作位置：`scripts/query_unified.py`  
Telegram 入口：`/地主`（別名：`/owner`、`/land`）；自然人/CRM 線索入口：`/線索`（別名：`/lead`）

---

## 一、系統定位與設計原則

`/地主` 是所有地主查詢的**唯一統一入口**。

系統自動偵測查詢類型，決定 routing 到哪一層資料，再整合結果回傳。

Telegram bot（`scripts/telegram_query_bot.py`）目前以本機 polling（Telegram `getUpdates`）常駐，LaunchAgent 名稱為 `com.laoxiao.land.telegram-query-bot`。n8n / webhook 不是現行主要入口；不要同時啟用 webhook 與 polling，也不要未經老蕭確認把 webhook 改回 n8n。若需檢查 webhook，可讀 `.env` token 呼叫 `getWebhookInfo`，但回報不可暴露 token。

### 核心設計原則

1. **land_master 是地主核心資料來源**：地主的存在與否由 `land_master.db` 決定，不依賴 CRM。
2. **CRM 是候選 / 補強來源**：`housepro_sync.db` / `housepro_active_v2.db` 不即時混入 `/地主`；補強需先寫 `land_master_enrichment`。
3. **姓名查詢以 land_master 為主**：`/地主 <姓名>` 先查主清冊；主清冊查無時不顯示 CRM 候選，也不提示舊 `/模糊`。
4. **CRM 不得作為地主查詢的唯一門關**：任何情況下，都不可因 CRM 查無就提早 return 而跳過 land_master 查詢。
5. **低可信候選不進 `/地主`**：CRM 只有在綁定單一主清冊 owner row，且姓名與身分證/遮罩比對達標後才可補入 `/地主`；分數不足不得混入主查詢。舊 `/模糊` Telegram 入口已停用，新的候選流程走 SQL strict / candidate review。
6. **自然人線索另走 `/線索`**：可查姓名、身分證、電話、地址，顯示 CRM / active v2 / no-id 線索，僅供人工確認，不代表同一人或現任地主；不混主清冊土地，正式地主/土地查詢請走 `/地主`。
7. **所有查詢均以 `mode=ro`（read-only URI）連線**，不寫入任何資料庫。

```
使用者：/地主 <查詢內容>
        │
        ▼
detect_query_type(text)
        │
   ┌────┴────┬──────┬──────┬────────┐
   ▼         ▼      ▼      ▼        ▼
land_no   id_card phone  name   address
   │         │      │      │        │
   ▼         ▼      ▼      ▼        ▼
Layer 1  Layer 1  Layer 1 Layer 1  Layer 1
補強視圖  補強視圖 補強視圖 補強視圖 補強視圖
```

---

## 二、Query Type Detection

函式：`detect_query_type(text: str) → str`

| 類型 | 判斷條件 | 範例 |
|------|----------|------|
| `land_no` | 含「段」字（正則：`[一-鿿0-9]{1,6}段`） | 中運段45、桃園市中壢區中運段0045-0000 |
| `id_card` | 英數組合，首字母英文（完整或部分碼） | A123456789、F1243 |
| `phone` | 數字開頭，含連字號或 0 開頭 | 0912、03-3、0912345678 |
| `address` | 含路/街/巷/弄 或行政區名（縣市區鄉鎮） | 林口區中正路、桃園市南崁路 |
| `name` | 純中文 2–6 字（含 ○），或含先生/小姐/女士 | 陳明為、謝先生 |

**偵測優先順序**：`land_no` → `id_card` → `phone` → `address` → `name`（fallback）

---

## 三、Routing 流程

Telegram 主 routing：

```
telegram_query_bot.py::process_update()
    ├─ /start | /help → LAND 工作台 Reply Keyboard
    ├─ /地主 /owner /land → _handle_paged_query()
    ├─ /線索 /lead → _handle_paged_lead_query()
    ├─ /realprice /rank → _handle_paged_realprice()
    ├─ pager callback → _handle_callback()
    ├─ land_owner_mode session → _handle_paged_query()
    ├─ lead_mode session → _handle_paged_lead_query()
    └─ realprice_mode / fallback → _handle_paged_realprice()
```

`handle_query()` 只保留舊版 session 相容，不作新功能入口。

### 3.1 land_no（地號 → Layer 1 補強視圖）

```
text
  → parse_master_query()                     # 解析地段/地號/縣市/區域
  → land_master_enriched_active（mode=ro）直查 # display_* 補強欄位
  → 每位持分人（owner row）獨立：
      _fmt_owner_page()                       # 格式化單頁，不即時混入 CRM 候選
  → build_owner_pages()                       # 回傳 list[str]，每位持分人一頁
  → Telegram 分頁 InlineKeyboard（⬅️ / ➡️）
```

**重要**：`/地主` 不再即時跑 CRM per-owner 補充比對；CRM / 小白 / 家戶線索必須先由嚴格流程寫入 `land_master_enrichment`，或進 `land_master_identity_candidates` 待確認。舊 `/模糊` / 家園 / 案件偵查 Telegram 入口已停用。

### 3.2 id_card（身分證 → Layer 1 補強視圖）

```
text（去除空格連字號，轉大寫）
  → land_master_enriched_active display_owner_id / raw owner_id 欄位（mode=ro）
  → 顯示主清冊持分人，不查即時 CRM 候選
```

### 3.3 phone（電話 → Layer 1 補強視圖）

```
text（去除空白）
  → land_master_enriched_active display_phone / raw phone 欄位（mode=ro）
  → 同時比對可能遺失前導 0 的版本
```

### 3.4 name（姓名 → Layer 1 補強視圖）

```
text（先查原字串；查無時才去除稱謂後綴：先生/小姐/女士）
  → [Layer 1] land_master_enriched_active display_owner_name = ? 精確查（mode=ro）
  → 主清冊查無：只回查無，不顯示 CRM 候選，不提示舊 /模糊
  → 主清冊命中：直接顯示 display_* 補強資料
```

**Query Logic 規則：**
- land_master_enriched_active 是主結果；補強資料必須先進 land_master_enrichment
- 主清冊查無但 CRM 有人，不得在 `/地主` 顯示；舊 `/模糊` 入口已停用，不再提示
- CRM 資料庫不存在或查無，不影響主清冊顯示
- CRM 候選不顯示於 `/地主`

**Display Logic 規則：**
- name route 以主清冊持分人卡片為主
- 不顯示即時 `📇【CRM補充】`
- 主清冊查無時只顯示查無

| 情況 | page 1 | page 2+ |
|---|---|---|
| 主清冊有地主 + 補強層有資料 | 主清冊持分人 + display_* 補強資料 | 其他持分人分頁 |
| 主清冊有地主 + 補強層無資料 | 主清冊持分人 | 其他持分人分頁 |
| 主清冊查無 + CRM 有候選 | 回主清冊查無，不提示舊 `/模糊` | — |

### 3.5 address（地址 → Layer 1 補強視圖）

```
text
  → 拆解：行政區（_DISTRICT_RE）+ 路名（_ROAD_RE）
  → land_master_enriched_active 地主地址 / raw address（mode=ro）
  → 不查即時 CRM 地址候選
```

---

## 四、Layer 1 / Layer 2 關係與 Join 規則

### 資料來源定位

| 層 | 資料庫 | 定位 | 地主查詢角色 |
|---|---|---|---|
| Layer 1 | `land_master.db` | **地主核心資料**：土地所有權、地段地號、登記事由 | 主來源，永遠查詢 |
| Layer 2 | `housepro_sync.db` / `housepro_active_v2.db` | **候選 / 補強來源**：電話、地址、身分證、關係圖 | 不即時混入 `/地主`；先進 enrichment / candidate review |

### Join 方向

| 方向 | 鍵 | 說明 |
|---|---|---|
| Layer 2 → Layer 1 | 僅限專門候選工具 | 產生候選 / review，不是 `/地主` 即時路由 |
| Layer 1 → Layer 2 | 僅限 strict / candidate review 工具 | 補強後寫 enrichment / candidate table，再由 `/地主` 顯示 |

### name route 現行規則（2026-06-01）

- 只查 `land_master_enriched_active`。
- 主清冊查無只回查無，不顯示 CRM 候選、不提示舊 `/模糊`。
- CRM 候選若要進操作顯示，必須先由 strict / official / manual review 寫入 `land_master_enrichment`。

---

## 五、Telegram 回傳格式

### 工作台鍵盤與 callback

主入口使用 `ReplyKeyboardMarkup` 常駐工作台，不改回左側 slash command 清單。現行鍵盤：

```text
[ 🏠 地主查詢 ]  [ 🔎 線索查詢 ]
[ 📈 實價 / 排行 ]
[ 📰 新聞查詢 ]
```

- `answerCallbackQuery` 必須在處理 callback 前立即呼叫，避免 Telegram loading 卡住。
- `allowed_updates` 必須包含 `message` 與 `callback_query`。
- `📰 新聞查詢` 只讀 Layer 3 `news_runs` / `news_articles` 最新一輪候選，不重新抓新聞、不自動發布、不鎖定 session。
- 舊 `佩佩豬`、`佩佩豬家園`、`案件偵查`、`/模糊`、`/親屬`、`/案件` 已停用，只回停用訊息並清 session；現行自然人查找走 `🔎 線索查詢`。

### 地號查詢（land_no）— 分頁模式

每位持分人一頁，透過 InlineKeyboard 導覽：

```
第 1/4 位持分人
────────────────
📍 桃園市中壢區 中運段 0177-0000地號
👤 地主：林先生
🪪 遮罩編號：H1204
📅 登記：112年11月24日（共有物分割）

補強資料若已寫入 `land_master_enrichment`，會以 `display_*` 欄位呈現；未寫入的 CRM 候選不顯示。

[⬅️ 上一位] [下一位 ➡️]
```

**callback_data 格式**：`owner_page:{cache_key}:{page_idx}`  
**快取**：`_PAGE_CACHE[cache_key]` = `list[str]`，key = `{chat_id}_{timestamp}`  
**規則**：只有 1 位持分人時不顯示分頁按鈕

### 身分證 / 電話 / 姓名 / 地址查詢

```

### Scoped 線索按鈕與親屬摘要

- `/地主` 頁面若有完整身分證（主清冊、補強層、或高信心候選），可放單一 scoped inline button：`線索 <ID>`。
- 不恢復兩顆重複按鈕 `親屬` / `同址/電話`，也不恢復舊全域 `/模糊`、佩佩豬家園、案件偵查。
- callback 只讀 HousePro / active v2 / derived relationship 索引，不寫 `land_master`、不寫補強層。
- 親屬摘要優先讀 `database/housepro_derived_intel.db` 的 `spouse_edges`、`parent_child_edges`、`household_edges`；舊 `trace_housepro_household.py` 只作電話 / 地址輔助。
- Telegram 顯示姓名以 Mac active v2 / `person_index` / 主清冊可信姓名優先；USB family slot 名字只作來源提示，不可覆蓋 canonical name。
- 摘要需手機可操作：本人、親屬、同址 / 同電話、地址、電話、建議撥打。公司 / 分機 / 總機電話只列線索，不排在優先撥打前面，也不能用來擴展關係圖節點。
【主清冊】
  縣市 地段 地號地號
  地主：XXX　登記：日期（原因）
  身分證/電話/地址：display_* 補強值或 raw 值
  備註：...
```

---

## 八、route_type 行為對照表

| route_type | 第一查詢來源 | 第二查詢來源 | CRM 無資料行為 | 說明 |
|---|---|---|---|---|
| `land_no` | Layer 1（land_master_enriched_active） | 無即時 CRM | 不影響主清冊顯示 | 地號為主，補強層為 display |
| `id_card` | Layer 1（land_master_enriched_active） | 無即時 CRM | 主清冊查無 | 以補強視圖為準 |
| `phone` | Layer 1（land_master_enriched_active） | 無即時 CRM | 主清冊查無 | 以補強視圖為準，含缺 0 版本 |
| `name` | Layer 1（land_master_enriched_active） | 無即時 CRM | 主清冊查無時不提示舊 `/模糊` | 地主主查詢以補強視圖為準 |
| `address` | Layer 1（land_master_enriched_active） | 無即時 CRM | 主清冊查無 | 地主地址，不是土地位置 |

---

## 十一、Admin 身分證顯示規則（私人地主工作台模式）

| 身份 | 身分證顯示 |
|------|-----------|
| Admin（Telegram user_id = `8011793092`） | 完整顯示，例如：`A123456789` |
| 其他人 | 一律遮罩，例如：`A123****89` |

設定位置：`query_unified.py` 中的 `_ADMIN_IDS` set。

> 若日後開放多人使用，將 admin 設定移至 `.env` 或資料表管理，預設切回遮罩模式。

---

## 十二、query_logs

每次 `/地主` 查詢均自動寫入 `land_master.db` 的 `query_logs` 資料表。

Schema：
```sql
CREATE TABLE IF NOT EXISTS query_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT    NOT NULL,   -- ISO 8601 UTC
    user_id       TEXT,              -- Telegram user_id
    query_text    TEXT,              -- 原始查詢文字
    route_type    TEXT,              -- land_no / id_card / phone / name / address
    hit_count     INTEGER DEFAULT 0, -- Layer 2 或 Layer 1 命中筆數
    source_layer  TEXT               -- Layer1+Layer2 / Layer2+Layer1
);
```

查詢 log：
```bash
python3 -c "
import sqlite3
con = sqlite3.connect('data/database/land_master.db')
for r in con.execute('SELECT ts, user_id, route_type, hit_count, query_text FROM query_logs ORDER BY id DESC LIMIT 20').fetchall():
    print(r)
"
```

---

## 十三、已整合路徑與停用邏輯

### 單一 Pipeline（現況）

```
Telegram /地主 text
    │
    ▼ telegram_query_bot.py → _handle_paged_query()
    │
    ▼ query_unified.py → build_query_pages() → detect_query_type()
    │
    ▼ build_owner_pages / build_name_owner_pages / _items_id_card / _items_phone / _items_address
    │
    ▼ land_master_enriched_active（mode=ro）
```

### 線索查詢 Pipeline（自然人 / CRM 線索）

```
Telegram /線索 text
    │
    ▼ telegram_query_bot.py → _handle_paged_lead_query()
    │
    ▼ query_unified.py → build_lead_query_pages()
    │
    ├─ 單一條件 → detect_query_type() → _items_name / _items_id_card / _items_phone / _items_address
    └─ 自然語混搭 → _parse_lead_natural_hints() → _items_lead_natural()
    │
    ▼ housepro_sync.db + housepro_active_v2.db + no_id_contacts（mode=ro）
```

`/線索` 不處理地段地號；輸入地段地號時回覆改用 `🏠 地主查詢`。線索結果必須標示「僅供人工確認，不代表同一人或現任地主」，且不把主清冊持有土地混進自然人/CRM 線索。

自然語混搭支援姓名、電話、地址、縣市區同句輸入，例如 `蕭志育 0981002233 林口`、`0981002233 新北市林口區`。混搭結果依姓名/電話/地址命中加權排序，並顯示命中原因；no-id 線索不得當作已確認身份。候選有地址或電話時，會再用 active v2 的 `active_contact_methods` / `active_relationship_contact_methods` 做同址、同電話反查統整，只作家戶/來源污染判斷線索。效能規則：active v2 姓名查詢走 `name_norm` index，電話查詢走 `active_contact_methods.value` index，同址門牌走 `active_contact_methods(kind,value)` prefix range。

### 已停用 / 不作現行規則的元件

| 元件 | 位置 | 取代者 |
|------|------|--------|
| `handle_master_query()` | `query_land_master.py` | `query_unified.build_query_pages()` |
| `find_land_number()` | `query_land.py`（地主路徑） | `query_unified.detect_query_type()` + `build_owner_pages()` |
| `LAND_NUMBER_INLINE_PATTERN`（地主路徑） | `query_land.py` | `query_unified._SECTION_RE` |
| `/模糊`、`/fuzzy`、佩佩豬 | Telegram 舊入口 | `/線索` 自然人線索查詢 + SQL strict / candidate review |
| `/親屬`、`/relatives`、佩佩豬家園 | Telegram 舊入口 | CLI / SQL 人工線索工具 |
| `/案件`、`/case`、案件偵查 | Telegram 舊入口 | `/線索` 自然人線索查詢；正式候選處理走 SQL strict / candidate review |

> 舊相容入口 `handle_unified_query()` 與 `_route_*` dispatch 已移除；地主查詢只保留分頁主路徑。

### 保留不動的元件

| 元件 | 位置 | 原因 |
|------|------|------|
| `parse_natural_query()` | `query_land.py` | 實價登錄自然語查詢（Layer 3），與地主查詢無關 |
| Layer 3 相關所有函式 | `query_land.py`、`telegram_query_bot.py` | 實價登錄查詢（不動） |

---

## 附：相關文件

- `docs/identity_resolution_rules.md` — 身份驗證規則（信心度評分、回填規則）
- `docs/data_architecture.md` — 三層 DB 架構
- `~/.codex/skills/land-identity-resolution/SKILL.md` — AI agent 遵循規則
- `~/.codex/skills/land-db-routing/SKILL.md` — DB 路由 Skill
