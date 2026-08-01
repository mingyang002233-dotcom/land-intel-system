# 地主身份驗證規則（Identity Resolution Rules）

版本：v2.0<br>
日期：2026-06-01<br>
適用範圍：land-intel-system 主清冊地主身份比對、候選 review、補強層流程

---

## 一、系統定位

本系統的地主資料來自地籍謄本（半匿名）。謄本上只揭露：

- 姓氏首字（個人）或全名（法人）
- 統一編號遮罩片段（常見為英文字母 + 前 3 碼 + 最後 1 碼；建物 / 其他謄本也可能為英文字母 + 後 4 碼）
- 戶籍地址片段（○○路○○號以下隱藏）

**身份驗證（Identity Resolution）的目標**：在不違反隱私規範的前提下，將謄本上的半匿名資料與 CRM 候選記錄進行信心度評分，並在信心度足夠高（或人工確認）後，優先寫入 `land_master_enrichment` 分析補強層，透過 `land_master_enriched_active.display_*` 供操作顯示。raw `land_master` / `land_master_active` 視為原始凍結層，不因 CRM/SQL 分析直接覆蓋。

老蕭口語說的「主清冊貼上層」在系統文件中稱為「補強層」：`land_master_enrichment` 與 `land_master_enriched_active.display_*`。主清冊 / 電傳抽取資料是第一優先；未分類、未驗證的小白機 / HousePro / USB derived 資料只能輔助。這些 Layer 2 資料最多用於補強層與 `🔎 線索查詢`；補強層必須和主清冊 / 電傳地址相輔比對，且需要 strict / official / manual verification。線索查詢只供人工判斷，不代表已確認本人或現任地主。

系統定位為：

```
電傳資料（謄本）→ 主清冊 → CRM 候選池 → 信心度評分 → 人工確認 → 補強層 / 官方 staging
```

**不是**：自動比對後直接覆蓋。

---

## 二、資料來源角色定義

| 層級 | DB / 來源 | 角色 | 可寫回 raw 主清冊？ |
|------|-----------|------|----------------|
| Layer 1 | `land_master.db` | 主清冊主權層（唯一事實來源）；raw 原始凍結，顯示補強走 view | ⚠️ 原則不覆蓋 raw；需另走安全 migration |
| Layer 2 | `housepro_sync.db` | 地主 CRM 層（唯讀補強） | ❌ 不可自動覆蓋 |
| Layer 3 | `land_intel.db` | 市場情報層（實價／591） | ❌ 唯讀 |
| Layer 4 | 官方地政 / 政府開放平台 | 官方驗證 Oracle（最高信心） | ✅ 可進 staging / enrichment；raw 寫入需備份與明確工具 |

人工工作單規則：給老蕭或人員操作的工作單要優先輸出 XLSX，第一頁命名「人工作業」，使用中文欄名、凍結表頭、篩選、合理欄寬、換行、操作提示與下拉選單；CSV 只作機器匯入或短期備查。人工作業 XLSX 只在當次需要時放到正式人工資料夾；處理完或不需要就清掉，不長期堆在 output / reports。

舊 raw 寫入工具已刪除。人工 / 官方驗證結果只先寫 `public_land_identity_verifications` staging，再推進 `land_master_enrichment` 顯示補強層；一般流程不得直接寫 raw `land_master.owner_id_full`。

---

## 三、半匿名資料特性

謄本揭露資料的典型樣態：

| 欄位 | 謄本樣態 | 範例 |
|------|----------|------|
| 所有權人姓名 | 姓氏首字 + ○○ | 林○○ |
| 統一編號 | 英文字母 + 前 3 碼 + 最後 1 碼，中間 5 碼遮罩 | H220*****6 |
| 統一編號 | 英文字母 + 後 4 碼 | H*****0966 / H0966（需指定 last4） |

主清冊 `owner_id_masked` 若為 `H2209` 這種 5 碼緊縮格式，代表電傳 `H220*****9`（英文字母 + 前 3 碼 + 最後 1 碼），不可解讀成後四碼。
| 戶籍地址 | 路段 + 號前截斷 | 台北市信義區忠孝東路四段 |
| 法人全名 | 完整揭露 | 華泰商業銀行股份有限公司 |

**比對限制**：
- 個人姓名無法單獨比對（同姓氏過多）
- 統一編號遮罩後僅能用於縮小候選，不能單獨作為身份確認
- 地址截斷後無法精確到門牌

---

## 四、CRM 候選池建立規則

在進行信心度評分前，先從 `housepro_sync.db` 建立候選池：

### 4.0 per-owner binding（地號查詢強制規則）

**地號查詢時，CRM 候選池必須綁定單一 owner row（每位持分人各自獨立）。**

- 一筆地號可能有多位持分人（如 4 位林先生）
- 每一個 `land_master` row 是一位獨立持分人
- 每位持分人獨立執行 CRM 候選評分（使用該 row 的 `owner_name`、`owner_id_masked`、`address`）
- **禁止**以整個地號或僅以 `owner_name` 批次混查多位持分人

實作：`_crm_candidates_for_owner(master_row)` — 接受單一 row，回傳該持分人的 CRM 候選（評分後排序，最多 5 筆）

### 4.1 入池條件（AND 關係）

1. `owner_contacts.name` 的姓氏首字與謄本 `owner_name` 首字相符
2. `card_id` 符合謄本遮罩：例如 `H220*****6` 對應 `H220?????6`，或後四碼格式 `H*****0966` 對應 `H?????0966`
3. `address` 行政區層級（縣市 + 區）與謄本地址行政區相符

三條件均符合，才列入候選池。  
**姓氏首字不符 → 不入池（直接排除）。**

### 4.2 候選池上限

每筆主清冊地主最多建立 **20 個**候選。超過 20 個候選視為「姓名過泛，無法縮小範圍」，暫不進行自動評分，標記為 `ambiguous`。

### 4.3 法人處理

法人（`owner_name` 不含 ○）以全名精確比對 `housepro_sync.db`。法人信心度邏輯與個人相同，但 `card_id` 比對改為統編全比對。

---

## 五、信心度評分系統（Confidence Score）

### 5.1 分數定義

| 等級 | 分數範圍 | 說明 |
|------|----------|------|
| Official | 100 | 官方地政 / 政府開放平台直接驗證 |
| High | 90–99 | 多欄位強比對，幾乎可確認為同一人 |
| Medium | 70–89 | 部分欄位吻合，需人工確認後才可寫入補強層 |
| Low | < 70 | 不足以識別，禁止寫入補強層或 raw 欄位 |

### 5.2 評分加分項目

| 加分條件 | 分數 |
|----------|------|
| 姓名首字相符 | +20 |
| 統編遮罩片段相符（前 3 + 後 1，或後 4） | +35 |
| 地址行政區（縣市+區）相符 | +15 |
| 地址道路名稱相符（含部分比對） | +15 |
| 地址門牌號碼段相符（截斷前文字相符） | +10 |
| 電話有值（不為空，不驗真實性） | +5 |

滿分加總上限為 100（Official 保留給官方驗證）。

### 5.3 地址模糊比對細則

**High（+25~+30）**：
- 縣市 + 區 + 路名 完整相符，且截斷前地址文字一致
- 縣市 + 區 + 核心路名 + 門牌完全命中；村里、鄰、工業區/園區描述、樓層差異不降級。例如 `新北市林口區東林村10鄰工二區工六路68號` 與 `新北市林口區工六路68號` 視為核心地址完全命中。

**Medium（+15~+24）**：
- 縣市 + 區相符，路名部分相符（含路段號差一個層級以內）
- 或：縣市 + 區相符，截斷前文字有 50% 以上 token 重疊

**Low（+0~+14）**：
- 僅縣市相符，區不符
- 或地址為空

### 5.4 CRM 資料品質降級規則（Data Quality Degradation）

> **背景（2026-05-26 實戰發現）**：housepro_sync.db 的 `card_id` 欄位存在以下問題：
> OCR 錯誤、歷史殘留、多人混合、來源污染。不可直接視為官方真相。

**觸發條件**：主清冊 `partial_id`（謄本遮罩片段）與 CRM `card_id` pattern 不一致。

| 情境 | 判斷邏輯 | 處理方式 |
|------|----------|----------|
| 主清冊 `M2219...` vs CRM `AC...`（首碼不符） | 身分證首碼（性別+縣市）不吻合 | 信心度上限強制降為 **60（Low）**，禁止進入 Medium+ |
| CRM `card_id` 含亂碼或非英數字元 | OCR 污染 | 排除此候選，不計入評分 |
| CRM `card_id` 長度不符（非 10 碼） | 資料殘缺或格式錯誤 | 統編比對分數視為 0，不加分 |
| 同一 `card_id` 對應 5 人以上 | 資料污染（測試值或誤填） | 此 card_id 整組排除，標記為 `crm_polluted` |

**規則摘要**：

1. **主清冊 partial_id 與 CRM card_id 首碼不符 → 信心度上限 60，僅候選模式，禁止 High/Medium**
2. **CRM 身分證不得直接視為官方真相**，只能作為「候選佐證」
3. **官方地政驗證 Oracle（Layer 4）是唯一最終確認來源**
4. CRM 資料品質問題不影響查詢顯示（仍顯示），但影響信心度評分

**CRM 已知資料品質問題類型**：

- OCR 辨識錯誤（例：`AC` 被辨識為 `ACo`、`0` 與 `O` 混淆）
- 歷史殘留（舊資料未更新，身分證已換發）
- 多人混合（同一筆記錄包含不同人的片段資料）
- 來源污染（不同來源資料合併時欄位錯位）
- 測試值殘留（如 `A123456789` 對應多個不同姓名）

---

## 5.5 土增稅試算身分驗證規則（2026-05-29，2026-05-31 補正）

電傳遮罩與小白機候選只用來產生「疑似本人」清單；最終身份確認以官方查詢回應與人工判斷為準。

老蕭補正的目標流程是「土增稅試算」中的身分證驗證：輸入候選完整身分證 + 地段地號等土地條件後，若官方頁面有出現該土地試算 / 查詢資料，即可視為該身分證與該土地條件命中，候選身分證正確。這不是單純公告現值查詢；公告土地現值資料本身可用地段地號查，不能取代身分證驗證。

人工驗證入口 / 線索：

- 統一入口：內政部地政司公開地價頁 `https://www.land.moi.gov.tw/chhtml/landvalue/42`，先選縣市，再進入地方地政系統。
- 主要驗證頁：地方地政系統中的「地價資料查詢(含增值稅試算)」或同等土增稅試算流程。判斷標準是「輸入完整身分證 + 土地條件後，官方頁面有出現該土地資料」。
- 公告土地現值查詢本身只能補土地價格資訊；必須進入需權利人統一編號的土增稅 / 公開地價驗證流程，才可作為身分證正確與否的 Layer 4 依據。
- 桃園地方頁範例：`https://land.tycg.gov.tw/chaspx/SQry1.aspx/517`
- Windows HousePro 已查到自動化線索：`C:\HousePro\web_epland.exe`，目標站 `https://ep.land.nat.gov.tw`，Selenium + ChromeDriver，HiNet 帳密登入。此線索只代表 HousePro 可能包裝官方查詢流程；接回 Mac 前必須先確認送出的欄位、查詢類型與合規方式。

標準流程：

1. 從電傳取得姓氏、統一編號遮罩、土地縣市、行政區、地段、地號。
2. 到 Layer 2 小白機 active DB 產生候選：姓氏相符、ID 遮罩片段相符，地址有揭露時再用地址片段縮小。
3. 若電傳地址隱匿，只用未隱匿的地址片段（例如 `新北市林口區中正路`）縮小候選；候選多時不得自動判定。
4. 老蕭到土增稅試算輸入候選完整身分證與土地條件驗證。
5. 官方頁面有出現該土地資料，狀態填 `確認本人`；查不到就排除該候選。
6. 確認本人後，才用完整身分證回查小白機電話 / 地址；電話缺、地址舊或聯絡不到時，再展開自然人關係圖找父母、子女、配偶等人工聯絡線索。

系統落地方式：

- 先做「驗證工作單」：列出候選身分證、地籍條件、來源分數、待官方驗證狀態。現有工具：`scripts/dryrun_land_master_masked_identity.py --write-workorder`。
- 第二層候選 review 工具：
  - `scripts/identity_candidate_review.py`：收集未達 strict、但有人工價值的候選線索。
  - `scripts/query_identity_candidates.py`：查詢 / 匯出 review 層候選。
  - `scripts/review_identity_candidate.py`：標記 `needs_official_check` / `verified` / `rejected` 等人工狀態。
  - `scripts/backfill_enrichment_contacts.py`：第一層聯絡資料補強。
  - `scripts/apply_verified_identity_to_enrichment.py`：將人工 / 官方驗證後的完整 ID staging 推進補強層。
  - `scripts/export_identity_official_workorders.py --show-full-id`：輸出官方 / 人工驗證工作單。
  Review 標記本身不得直接寫 raw `land_master`，也不得自動升級補強層；必須另由對應 apply 工具處理。
- 土增稅試算驗證結果先寫入獨立 staging table `public_land_identity_verifications`，不直接改 `land_master` 欄位。migration：`scripts/migration_public_land_identity_verifications.py`。
- 匯入官方驗證結果使用 `scripts/import_public_land_identity_results.py <workorder.xlsx|csv> --apply`；查詢狀態使用 `scripts/query_public_land_identity_status.py`。
- 驗證狀態使用中文工作流值：`未查 / 確認本人 / 官方排除 / 多人不確定 / 查無資料 / 暫不處理`。土增稅試算有出現資料時填 `確認本人`。
- 不儲存官方網站帳密，不自動批量嘗試身分證，不把驗證動作混入公告現值批次更新。
- 若官方頁面出現驗證碼、圖形 CAPTCHA、簡訊驗證或「我不是機器人」，必須停在人工確認點，由老蕭或授權人員輸入；系統不得破解、繞過或自動求解 CAPTCHA。

禁止事項：

- 不可只因小白機候選分數高就把完整身分證、電話或地址寫入主清冊。
- 不可把關係人電話自動當成本人電話。
- 不可破解或繞過官方網站 CAPTCHA / 反自動化限制。
- 不可自動操作官方網站或批量嘗試身分證，除非老蕭另行明確授權、確認合規方式，且保留人工 CAPTCHA 節點。

---

## 5.6 主清冊遮罩批次候選（2026-05-29）

主清冊 `owner_id_masked` 可以批次 dry-run 產生 HousePro 候選，但只作人工工作單：

```bash
python3 scripts/dryrun_land_master_masked_identity.py --limit 20 --random
```

判讀原則：

- `H2209` 轉為 `H220_____9` 查候選。
- 姓氏 + 遮罩通常仍會有大量候選，尤其 `先生/小姐` 僅有姓氏時。
- 地址同區、同路、同村里才會提高人工核對優先順序。
- 產生候選後，必須用完整身分證 + 土地條件到官方入口驗證，不能直接判定本人。
- 舊資料中 `owner_id_full` 可能存放 `H2209` 這種遮罩而非完整 10 碼；使用前必須先檢查格式。

## 5.7 嚴格 SQL 身份命中（2026-05-31）

主清冊 / 電傳資料與 HousePro active v2 均已入 SQLite 時，可用嚴格 SQL 規則產生高度可信命中，寫入分析補強層。

分層原則：

- `land_master` / `land_master_active` 是原始凍結層。
- 分析補全結果寫入 `land_master_enrichment`。
- 操作用 view 為 `land_master_enriched_active`，以 `display_*` 欄位呈現補強後資料，並保留 `raw_*` 欄位查核原始值。
- SQL 分析不得直接覆蓋 raw `land_master.owner_id_full`。

必備條件：

1. 主清冊姓名姓氏與 HousePro 姓氏一致。
2. 主清冊五碼遮罩或全碼與 HousePro 完整身分證一致。
3. HousePro 地址強命中主清冊 / 電傳地址：
   - `exactish`：近似完整地址命中；或
   - `road_doorplate`：同縣市區 + 核心路名/巷弄 + 門牌命中；村里、鄰、工業區/園區描述、樓層差異不得造成降級。
4. 以主清冊 / 電傳地址反查 HousePro，必須能找到同一人、同姓同 ID，或候選與該地址戶籍圈存在親屬/戶籍關係邊。

禁止自動補的情形：

- 只有同縣市區。
- 只有同路名/巷弄但無門牌。
- 候選本人地址相近但主清冊 / 電傳地址反查沒有本人、同姓同 ID 或親屬關係。
- 常見姓候選池過大且沒有被地址門牌收斂。

寫入規則：

- 只寫入 `land_master_enrichment`。
- 不覆蓋 raw `land_master.owner_id_full` 或既有完整身分證。
- 不寫電話、地址、姓名、登記欄位或人工備註。
- 寫入前備份，並以 `source=strict_sql_identity_match`、`confidence=strict` 留存證據。

工具：

```bash
python3 scripts/build_housepro_identity_search.py --rebuild
python3 scripts/build_housepro_address_search.py --rebuild
python3 scripts/strict_master_housepro_identity_match.py --report-only
python3 scripts/strict_master_housepro_identity_match.py --report-only --apply
python3 scripts/process_land_transcripts.py --strict-identity
python3 scripts/process_land_transcripts.py --apply-strict-identity
```

同名核心地址補強（2026-06-01）：

- 適用於主清冊已有完整姓名與地址，但缺完整身分證或電話的列。
- 條件必須同時成立：主清冊姓名 = HousePro 姓名、HousePro 有合法完整身分證、候選地址至少到路名門牌，且完整地址互含或同縣市區 + 核心路名/巷弄 + 門牌命中。
- `先生` / `小姐` / `女士` / `太太` 及常見姓氏泛稱（例如 `林先生`、`陳小姐`）一律排除。
- 只寫 `land_master_enrichment`，`source=same_name_core_address_match`、`confidence=high`；可補 `enriched_id_full`、`enriched_phone`、`enriched_mobile`、`enriched_landline`、`enriched_secondary_address`。
- 不覆蓋 raw `land_master`；HousePro 地址作第二地址線索，主地址仍以電傳 / raw 主清冊為準。
- 寫入前必須 dry-run、抽樣檢查、備份。

```bash
python3 scripts/apply_same_name_core_address_enrichment.py --limit 5000
python3 scripts/apply_same_name_core_address_enrichment.py --apply
```

批次效能與地址快搜：

- 大批量嚴格命中需先建立 `database/housepro_identity_search.db` 與 `database/housepro_address_search.db`。
- 身分證候選用 `compact_id + surname` 索引，不逐筆掃 `active_people LIKE`。
- 地址反查用 `city + district + doorplate` 索引，保留全部 HousePro 地址列，再以主清冊最完整路/巷/弄 token 過濾。
- `database/housepro_derived_intel.db` 的 `spouse_edges` / `parent_child_edges` / `household_edges` 是 USB full family 派生的系統判定索引，不只是 Telegram 顯示快取。嚴格身份命中、第二層候選升級、地址 / 電話 / 親屬交叉驗證都可讀這層；完整 USB source 仍只讀保留作證據。
- `database/housepro_derived_intel.db.relationship_id_candidates` 是主清冊錨定的親屬 ID 候選層：只從主清冊 / 補強視圖已有完整身分證的人出發，針對配偶、父母、子女、兄弟姐妹等缺身分證線索補候選。高 / 中信心可供 Telegram 線索顯示與人工判斷；低信心、高歧義、無候選只保留原因。此層不得直接寫 raw `land_master`，也不得自動升級 `land_master_enrichment`，除非另有 strict / official / manual verification。
- 有巷/弄時必須命中巷/弄，不得只用路名 + 門牌成立；但若主清冊多了村里鄰、工業區/園區前綴或樓層，核心路名 + 門牌仍視為強命中。
- 每個 `land_master_id` 批次只取一個候選；`--limit` 以可寫入 `land_master_enrichment` 的 `insert_enrichment` 筆數計。

---

## 六、常見姓名保護規則

以下姓氏或名稱，即使其他欄位吻合，**嚴禁**以姓名單獨推定為同一人：

- 林○○、陳○○、張○○、李○○、王○○（前五大姓）
- 任何候選池超過 5 人且姓名相同的情況

這類情況下：
- 至少需要統編遮罩片段相符（英文字母 + 前 3 碼 + 最後 1 碼），才能提升信心度
- 信心度上限為 85（不可自動寫入補強層，需人工確認）

---

## 七、補強層升級條件

### 7.1 可自動寫入補強層（無需人工確認）

- 信心度 = 100（Official：官方地政驗證）
- 或：信心度 ≥ 90 且候選池唯一（只有一筆候選）

寫入目標預設為 `land_master_enrichment` 或官方 staging table，不是 raw `land_master`。

### 7.2 需人工確認後才可寫入補強層

- 信心度 70–89
- 或：信心度 ≥ 90 但候選池有 2 筆以上

人工確認方式：人工工作單 / review table / Telegram 介面標記確認；確認狀態不得自動覆蓋 raw 主清冊。

### 7.3 禁止寫入補強層

- 信心度 < 70
- 或：候選池標記為 `ambiguous`（超過 20 候選）

### 7.4 寫入欄位規範

補強時，**只允許**寫入 `land_master_enrichment` / staging 所需欄位，其餘 raw 主清冊欄位不得觸碰：

| 欄位 | 說明 |
|------|------|
| `display_owner_id_full` / display 類欄位 | 操作用補強顯示 |
| `source` | `strict_sql_identity_match` / `official` / `manual` |
| `confidence` / `confidence_score` | 評分與信心等級 |
| `evidence_note` | 可追溯證據 |
| staging review 欄位 | 人工狀態、備註、時間 |

第一層補強聯絡欄位規則：

- `display_phone` 可使用 `enriched_phone` / `enriched_mobile` / `enriched_landline` 作操作顯示。
- 含 `#`、分機、總機、疑似公司電話的資料寫入 `enriched_company_phone`，顯示為公司/分機線索。
- HousePro 地址只能寫 `enriched_secondary_address`；主地址仍以電傳 / raw 主清冊地址為準。
- 聯絡備註、來源品質、公司/總機判斷寫 `enriched_contact_note`，不得覆蓋 raw note。
- 人工 Excel 補完整身分證後，先匯入 `public_land_identity_verifications` staging，再由 `apply_verified_identity_to_enrichment.py` 查 HousePro 完整身分證並寫補強層；不得直接寫 raw 主清冊。

**禁止由候選流程直接回填 raw**：`owner_name`、`owner_id_full`、`reg_date`、`reg_reason`、所有登記相關欄位、既有人工備註。若未來確定要寫 raw `owner_id_full`，必須另建 migration / apply script，dry-run、備份、驗證、覆蓋保護與老蕭明確批准都要完整。

---

## 八、禁止事項

1. **禁止**以姓名單獨作為唯一識別鍵進行自動合併
2. **禁止** housepro_sync.db 資料自動覆蓋 land_master.db 已有值的欄位
3. **禁止**在信心度 < 70 時寫入補強層或 raw 欄位
4. **禁止**把完整身分證散落到非必要輸出；完整 ID 只允許在官方驗證工作單、staging、補強層或既有受控欄位中使用，對外顯示預設遮罩
5. **禁止**在未經 dry-run 的情況下執行批量回填
6. **禁止**跨地號批量假設同一地主（即使姓名相同、信心度相同）
7. **禁止**將 Layer 3 實價資料用於身份識別
8. **禁止**自動推斷或補值 `owner_name`（只有官方驗證才能修正）
9. **禁止**刪除或覆蓋 `note` 欄位內容
10. **禁止**以 UPDATE WHERE owner_name = X 批量更新（一律用 `land_master.id`）

---

## 九、決策樹（Decision Tree）

```
謄本取得地主資料
        │
        ▼
  [主清冊查詢]
  land_master / land_master_active raw
        │
        ▼
  [HousePro / CRM 候選池] 唯讀 + 索引快搜
        │
        ├── strict：姓氏 + 五碼/全碼 + 地址/反查/親屬證據成立
        │       └── 寫 land_master_enrichment，不寫 raw
        │
        ├── candidate：有用但不足 strict
        │       └── 寫 land_master_identity_candidates，等人工/官方驗證；可顯示候選電話作撥打線索
        │
        └── low/no-match
                └── 只留報告，不補強
```

第二層候選電話規則：

- `land_master_identity_candidates.candidate_phone` / `candidate_phone_kind` 只代表 HousePro 候選人的聯絡線索。
- 可在 `/地主` 頁面顯示於「第二層候選（未確認本人）」區塊，方便人工嘗試撥打。
- 不可把第二層候選電話寫入 `land_master.phone` 或 `land_master_enrichment.enriched_phone`。
- 若候選經官方或人工確認本人，才可另走正式補強流程。
- `/地主` 可對第一層或第二層出現的完整身分證提供 scoped 親屬 / 同址 / 同電話查詢按鈕；這只讀 HousePro 索引資料，不恢復舊全域模糊入口，也不寫回 DB。

---

## 附：相關文件

- `docs/data_architecture.md` — 三層 DB 架構與資料流
- `docs/query_routing.md` — Telegram / CLI 查詢路由規則
- `docs/development_rules.md` — 開發約束與禁止行為
- `~/.codex/skills/land-db-routing/SKILL.md` — DB 路由 Codex Skill
