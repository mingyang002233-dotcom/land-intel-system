# Data Architecture

> 版本：2026-06-01
> 這份文件是系統 DB 層定義的唯一正式來源。

---

## 三層資料架構

```
┌─────────────────────────────────────────────────────┐
│  Layer 1：主清冊主權層                               │
│  land_master.db                                     │
│  ← 最終主權，不可被自動覆蓋                          │
└──────────────────────────┬──────────────────────────┘
                           │ strict / candidate review（不覆蓋 raw）
┌──────────────────────────▼──────────────────────────┐
│  Layer 2：地主 CRM 層                                │
│  housepro_sync.db                                   │
│  ← 小白機整理版已落地；唯讀候選/補強，不進 /地主 即時結果 │
└──────────────────────────┬──────────────────────────┘
                           │ 比對（不互寫）
┌──────────────────────────▼──────────────────────────┐
│  Layer 3：市場情報層                                 │
│  land_intel.db                                      │
│  ← 實價登錄 / 591 市場資料，純讀取比對               │
└─────────────────────────────────────────────────────┘
```

---

## Layer 1：主清冊主權層

**DB**：`data/database/land_master.db`

**資料來源**

- 歷史 Excel 大總表匯入
- 仲介輸入
- 電傳資料（foundi YAML ingestion）
- 內政部公告地價與公告土地現值 OpenAPI（僅補官方地價欄位）
- 備註、已售出狀態

**定位**

- 最終主權資料庫，所有人工確認以此為準
- Telegram `/地主` 查詢的核心資料源
- Excel 報表與檢視檔輸出主來源
- 不可被其他 DB 自動覆蓋
- 官方公告地價欄位例外：可由 `scripts/query_land_value.py` 經 dry-run、備份、change log 後補空白 `announced_value` / `announced_land_price`；覆蓋既有值需明確指定 `--overwrite-existing`
- 徵收 / 重劃舊地段以 `sys_status='archived_expropriated_replot'` 留在 SQLite，不物理刪除；active 查詢與匯出預設排除 `archived_%`，舊段資料只供新舊配地與歷史比對。
- Layer 1 active 讀取入口統一為 `land_master_active` view；需要全量含封存資料時才查 `land_master`。
- `land_master` / `land_master_active` 是 raw 原始層；SQL 分析補強（完整身分證、姓名、電話、地址候選）寫入 `land_master_enrichment`，操作視圖為 `land_master_enriched_active` 的 `display_*` 欄位。

**主要用途**

- 地主管理
- 已售出狀態（is_sold）
- 備註（note）
- 主清冊維護
- 地號核心資料

**輸出**

- 人工實價電傳決策工作簿：`/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理/`
- 土地系統檢視 / 稽核報表：`/Users/xiaomingyang/Desktop/excel土地資料維護/output`
- 戰情室專門交付檔：`終極版/戰情室輸出/*.xlsx`（套模板輸出）
- Telegram 回覆（`/地主`、`/owner`、`/land`）

---

## Layer 2：地主 CRM 層

**DB**：`database/housepro_sync.db`

**資料來源**

- HousePro 小白機（Windows SQL Server hm）
- ETL 同步至本機 SQLite

**定位**

- 本地地主 CRM 候選 / 補強資料庫
- **2026-06-01 現況**：Windows 小白機整理版已落地至 `database/housepro_sync.db`；現行查詢庫為 `database/housepro_active_v2.db`。Telegram 舊 `/模糊` / 佩佩豬 / 家園 / 案件偵查入口已停用。`/地主` 只讀 Layer 1 補強視圖；CRM/HousePro 分析結果必須先寫 `land_master_enrichment` 或 `land_master_identity_candidates`，不得即時混入 `/地主`。
- 地主資料補強核心，提供：
  - 身分證 / 統編
  - 電話
  - 地址
  - 親屬關係線索
  - 地主候選池

**不是**：最終主權資料庫

**限制**

- 不可直接覆蓋 land_master.db
- 不直接寫回 raw 主清冊；strict 結果寫 `land_master_enrichment`，非 strict 線索寫 `land_master_identity_candidates`
- 可能包含重複、歷史、多來源 noise
- 親屬關係只作為人工聯絡線索，不得作為自動身份確認或自動寫回依據

**Tables**

2026-05-29 已落地整理版主要結構：

| Table | 說明 |
|-------|------|
| `person_index` | A 級高可信自然人索引，約 15,059,745 筆 |
| `person_candidates` | B/C 級候選資料，約 26,644,388 筆，不混入主索引 |
| `owner_contacts` | CRM 聯絡格式，約 15,059,745 筆 |
| `land_person_candidates` | 土地地主候選池，約 15,053,834 筆，尚未與主清冊比對 |
| `relationships` | 親屬 / 關係線索，約 60,411,883 筆 |
| `person_tags` | 人物標籤，約 63,652,184 筆 |
| `analysis_notes` | 資料限制與分析說明 |

Active 查詢層：

- `database/housepro_active_v2.db`：現行 v2，約 26GB。
  - `active_people` 依 `id_no` 去重，22,793,923 人。
  - `active_contact_methods` 將電話 / 手機 / 地址拆成多筆，46,285,803 筆；同一身分證不同電話不覆蓋。
  - A 級全收；B 級只收「中文姓名 + 身分證 + 電話，缺地址」資料。
  - `no_id_contacts` 保存 Windows/raw 查得的「有姓名 + 電話/手機 + 地址，但無有效 ROC 身分證」線索；只作人工追人線索，不可作本人身份確認，不可接進 `/地主`。
  - 不供 Telegram 舊候選入口使用；候選分析走 SQL strict / candidate review。

**主要用途**

- 先做資料分類、品質盤點、有效資訊篩選
- SQL strict / candidate review 身份補強
- 電話反查
- 身分證查詢
- 地址補完
- 自然人關係圖 / 人工追蹤：先找到本人候選後，才能沿著關係圖列出父母、子女、配偶等可能聯絡人，讓老蕭人工打電話詢問實際地址或本人電話；系統不得自動把關係人電話當成本人電話。關係人本身也可能是地主，需另查 Layer 1。

---

## Layer 3：市場情報層

**DB**：`db/land_intel.db`

**資料來源**

- 實價登錄 CSV（內政部）
- 591 土地情報
- 買方來源池（buyer_leads；標售得標人、建商/工商地產、人工買方需求）
- 內政部公告地價與公告土地現值 OpenAPI 快取（`land_value_prices`）
- 市場監控資料

**定位**

- 市場情報、戰情室、成交異常、提醒
- 實價比對（match_realprice.py）

**限制**

- 不可覆蓋地主資料
- 不可覆蓋主清冊

**主要用途**

- Telegram 實價查詢（自然語 / `/realprice` / `/rank`）
- 命中戰情室上色（realprice_match_status）
- 買方來源雷達（`buyer_leads` / `buyer_interest_areas` / `buyer_lead_events`），只作市場開發線索，不代表地主或買方委託真相
- 公告現值 / 公告地價查詢快取；不得用 Layer 3 直接覆蓋地主資料，主清冊地價欄位更新需走 `query_land_value.py --dry-run-master-update` / `--apply-master-update`

---

## 跨層資料流

```
歷史 Excel / 電傳 YAML / 人工確認
    │ import_land_master.py / process_land_transcripts.py
    ▼
land_master.db  ─────────────────────────► 人工工作簿 / output 檢視 / 戰情室專用終極版
    │                                           │
    │ match_realprice.py（dry-run first）        │
    │ ← 比對 land_intel.db                      │
    ▼                                           ▼
realprice_match_status = 'hit'          戰情室上色（export_war_room.py）

housepro_sync.db / housepro_active_v2.db
    └── strict SQL / candidate review（唯讀候選）
        ├── strict → land_master_enrichment
        └── non-strict → land_master_identity_candidates
```

---

## 地主身份驗證（Identity Resolution）

謄本資料為半匿名（姓氏首字、統編遮罩、地址截斷），需透過多層信心度評分才能與 CRM 聯絡資料對應。

2026-05-29 實務修正：電傳自然人統一編號遮罩格式是「英文字母 + 前 3 碼 + 最後 1 碼」，例如 `H220*****6`，不是後 4 碼。小白機只能依此產生候選；候選需再由老蕭到官方查詢入口輸入完整身分證與土地條件人工驗證。2026-05-31 補正：主要入口是土增稅試算的身分證驗證流程；輸入候選完整身分證 + 土地條件後，官方頁面有出現資料即代表身分證命中。這不是單純公告現值查詢；Windows HousePro 的 `C:\HousePro\web_epland.exe` 可能就是此流程的自動化包裝。輔助工具：`scripts/query_housepro_identity_candidates.py`（只讀 `housepro_active_v2.db`，不寫主清冊、不接 Telegram）。

完整規則見：[`docs/identity_resolution_rules.md`](identity_resolution_rules.md)

驗證流程概要：
```
謄本（Layer 1 half-anonymous）
    → CRM 候選池（Layer 2 housepro_sync.db）
    → 信心度評分（Official=100 / High=90-99 / Medium=70-89 / Low<70）
    → 人工工作單 / candidate review
    → land_master_enrichment / public_land_identity_verifications
```

---

## 黃金規則

1. land_master.db 是最終主權 raw 層，CRM/SQL 分析不得直接覆蓋 raw。
2. housepro_sync.db / active_v2 唯讀候選來源；DB 查無不得判定地主不存在。
3. land_intel.db 唯讀情報，不寫入任何地主資料。
4. 三層資料互不混寫；身份分析結果只進 enrichment / candidate review / staging。
5. 親屬關係是自然人關係圖的邊與人工追人線索：可協助聯絡父母、子女、配偶等關係人詢問本人電話或實際地址，但不得自動確認身份、不得自動寫入本人電話；關係人是否也是地主必須另查 Layer 1。
