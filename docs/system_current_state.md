# System Current State

版本日期：2026-06-02

本文件只記錄 `land-intel-system` 的現行判斷框架。詳細 SOP 不放在這裡，請讀對應專門文件：

| 主題 | 正式文件 / Skill |
|---|---|
| DB 分層 | `docs/data_architecture.md`, `land-db-routing` |
| Telegram 查詢 | `docs/query_routing.md`, `docs/unified_identity_query.md`, `telegram-unified-query` |
| 身份線索 / 小白機 | `docs/identity_resolution_rules.md`, `land-identity-resolution` |
| 實價旬更 | `docs/REALPRICE_UPDATE_RUNBOOK.md`, `land-realprice-update-flow` |
| 實價比對 | `land-realprice-match` |
| 電傳解析 | `land-foundi-transcript-flow` |
| 人工工作簿輸出 | `land-master-output-flow` |
| 大總表乾淨重建 | `land-clean-master-rebuild` |
| SQLite 寫入 | `land-db-safe-update` |

若本文件與專門文件衝突，以最新人工工作簿規則與專門文件為準；不要把本文件當成全部 SOP。

## 1. 架構

- Layer 1：`data/database/land_master.db`
  - 主清冊主權層；`land_master_active` / `land_master_enriched_active` 是操作查詢視圖。
  - raw `land_master` 不因 CRM / SQL 分析自動覆蓋。
- Layer 2：`database/housepro_sync.db`、`database/housepro_active_v2.db`、HousePro derived indexes
  - 小白機 / CRM / 親屬圖線索層，只讀。
  - 可產生候選、補強、人工追人線索；不能直接證明現任地主。
- Layer 3：`db/land_intel.db`
  - 實價登錄、591、新聞 / 熱點等市場情報。
  - 可比對、查詢、排行；不得用來做身份證明或覆蓋地主資料。

## 2. Telegram

- 現行 bot：`scripts/telegram_query_bot.py`
- 收訊模式：本機 polling / Telegram `getUpdates`
- LaunchAgent：`com.laoxiao.land.telegram-query-bot`
- 不要同時啟用 n8n webhook 與本機 polling；未經老蕭確認不要改回 n8n。

現行入口：

| 入口 | 用途 |
|---|---|
| `/地主` / `/owner` / `/land` / `🏠 地主查詢` | 正式地主 / 土地查詢，走 Layer 1 `land_master_enriched_active` |
| `/線索` / `/lead` / `🔎 線索查詢` | 自然人線索查詢，可混搭姓名、電話、身分證、地址、縣市區 |
| `/realprice` / `/rank` / `📈 實價 / 排行` | Layer 3 實價 / 排行查詢 |
| `📰 新聞查詢` | Layer 3 最新新聞候選，只讀，不自動發布 |

舊 `/模糊`、`/fuzzy`、`/親屬`、`/relatives`、`/案件`、`/case`、佩佩豬、佩佩豬家園、案件偵查都只保留停用相容回覆，不恢復舊流程。

## 3. `/地主` 與 `🔎 線索查詢`

- `/地主` 是正式主清冊查詢，不即時混入 CRM / HousePro 候選。
- `/地主 <姓名>` 先查主清冊補強視圖；主清冊查無時只回查無，不提示舊 `/模糊`，不顯示 CRM 候選。
- 主清冊補強結果必須先寫入 `land_master_enrichment` 或候選 review 層，再由 `display_*` 欄位呈現。
- Layer 2 小白機 / HousePro / USB derived 可用於主清冊補強層與線索查詢。主清冊 / 電傳抽取資料是第一優先；未分類、未驗證的小白機 / USB derived 資料只能輔助。strict / official / manual verified 才能推進 `land_master_enrichment`；未確認的自然人、電話、地址、親屬資料只在線索查詢或 `land_master_identity_candidates` 呈現。
- `🔎 線索查詢` 可讀 CRM / active v2 / no-id / relationship indexes，但必須標示「僅供人工確認，不代表同一人或現任地主」。
- 線索查詢不處理地段地號；輸入地段地號時提示改用 `🏠 地主查詢`。
- Scoped 線索 callback 只讀 HousePro / active v2 / `housepro_derived_intel.db`，不寫 DB，不恢復舊全域親屬入口。

## 4. SQLite-first / Excel

- `land_master.db` 是正式主清冊與批次修正主戰場。
- `老蕭LAND_MASTER.xlsx` 只作 MASTER 標頭 / 欄寬範本，不讀內容列、不作資料來源。
- 主清冊檢視、戰情室、人工工作簿都從 SQLite 匯出。
- 給人處理的人工工作簿放 `/Users/xiaomingyang/Desktop/人工資料處理區/待人工處理/`。
- 人工處理完成、要給 AI 匯回或分析的檔案放 `/Users/xiaomingyang/Desktop/人工資料處理區/處理完成AI處理區/`。
- 退信照片放 `處理完成AI處理區/信件退回照片`；Excel 待 AI 分析放 `處理完成AI處理區/Excel處理區`。

## 5. 實價 / 電傳決策工作簿

正式入口：`scripts/export_realprice_transcript_workorder.py --copy-human-queue`

產生後必須驗證：

```bash
python3 scripts/validate_realprice_transcript_workorder.py <workbook.xlsx>
python3 scripts/import_realprice_transcript_decisions.py <workbook.xlsx>
```

現行核心規則：

- 第一張 `人工作業` 只問 `電傳決策` 與 `人工備註`；可見表不顯示 `主清冊ID`、`實價ID`、match key 或重複合併 `地籍` 欄。
- `電腦推測已蓋地上物` 是建地開發專用固定分流分頁：只針對建地 / 重劃區建地，若實價 `交易標的` 或備註顯示房地、建物、租賃房屋、車位、裝潢、增建等線索，就從 `人工作業` 移出並集中列到此頁，保留 `原人工作業列號`；不參與匯入決策。工業地、農舍、農地或其他非建地用途不適用此失效判斷。`菓林重劃區` 也套同一規則，純土地留在 `人工作業`，有建物/車位線索才抽出。
- `官方排行前20` 是官方人工查詢 UI 的土地類市場觀察分頁，用來看主力行政區最近大額土地交易與市場上可能還在買的人；它只收 `交易標的=土地`，排除房屋、房地、建物、車位資訊。它不是主清冊比對分頁，不顯示 `命中/未命中主清冊`、`主力大類`、`分類`、`主清冊ID` 或 `實價ID`。此頁仍保留 `電傳決策` / `人工備註`，讓老蕭可人工決定是否為了查買方線索而調電傳。
- 同地號 + 同實價成交日只顯示一列代表人；技術欄放在 hidden `技術備查`。
- 同地號多人持分調閱有硬上限 5 人；人工回傳 `要調閱` 後，補件數量等於原本同地號人工作業列數（最多 5）。
- 多人持分先看 foundi `電傳估價` 目前登記次序清單，取最新同數量次序；不得只抓 1 人，也不得調閱全筆歷史持分。
- 系統無法判定最新資料列 / 登記次序時，不自動送 foundi 付費調閱，改輸出 manual review。
- 判斷是否已反映實價時，有登記次序優先用登記次序；沒有登記次序才退回日期判斷。
- 實價命中本身只產生調閱工作單；售出判定必須等新電傳 YAML 解析入 SQL 後，依 owner list / share / 登記次序處理。
- `foundi_estimate_sequence_notes.csv` 是人工確認 foundi 估價次序證據，會顯示於地址追蹤分頁的 `電傳比對`。

## 6. location_tag 分流

- 後台庫存 / 已徵收：`航空城一期`、`中壢體育園區已徵收`、`中路二段已徵收`、`泰山已徵收`、`公西段` 等，不進一般實價電傳工作單。
- 實價備查型：`實價備查`、`龍科三期`、`嘉義太保`、`南科`、`彰化水五金`、`台中航空城`、`屏東高鐵`、`苗栗大矽谷`。命中時進 `實價備查命中` 分頁，仍有 `電傳決策` / `人工備註`。
- 主力 / 隨時注意：`市府二期`、`捷運綠線`、`台鐵紅線`、`青埔建地`、`宜蘭高鐵`、`A20建地`、`客運園區`、`安置街廓`、`經國特區`、`體育園區`、`菓林重劃區`、`建地`、`苗栗高鐵`。
- 前台大類：
  - `區段徵收`：市府二期 / 捷運綠線 / 台鐵紅線 / 宜蘭高鐵
  - `重劃區建地`：青埔建地 / A20建地 / 客運園區 / 安置街廓 / 經國特區 / 體育園區 / 菓林重劃區 / 苗栗高鐵
  - `集中建地`：建地
  - `一般實價備查`：實價備查
  - `徵收區備查`：龍科三期 / 嘉義太保 / 南科 / 彰化水五金 / 台中航空城 / 屏東高鐵 / 苗栗大矽谷

## 7. 地址隱匿 / 信件退回

- `大總表可更新.xlsm` 的 `隱匿地址` / `退件區` 是重要地址追蹤資料，寫入 `land_master_address_followups`。
- 這批資料不混入 `land_master_active`；不論是否命中實價，都留在人工工作簿的 `隱匿地址` / `信件退回` 分頁追蹤。
- 比對核心是 `地段 + 地號 + 登記次序`；地址只作結果比較，不作主比對鍵。
- `隱匿地址` / `信件退回` 若命中實價，不放到第一頁 `人工作業`；留在各自分頁最上方，該分頁也有 `電傳決策` / `人工備註`。
- 兩個分頁不得顯示英文技術碼，不顯示 `不寄信` 欄。
- `人工備註` 下拉只保留 `地址已確認`；空白即代表待查證。
- 同一地籍若已在地址追蹤分頁且 `實價追蹤=實價命中`，第一頁 `人工作業` 必須排除，只留地址追蹤分頁處理，排除原因放 `技術備查`。

## 8. 實價旬更

- 官方資料發布日：每月 1 / 11 / 21。
- 系統檢查日：每月 1 / 11 / 21 14:00 先試；2 / 12 / 22、3 / 13 / 23 08:30 補試。
- 歷史檔名仍叫 `monthly_update.sh`，但實際是旬更。
- 完成依據優先看 `update_history.action_required = monthly_update_success:YYYY-MM-DD`；log 只是輔助。
- 最新期別匯入後會推播 `realprice_heat_alert.py --push`，再產生正式實價電傳決策工作簿並跑驗證 / dry-run。

## 9. Official UI Only

- 已知官方 UI 與批次下載資料可能不一致。
- 目前案例：`桃園市龍潭區大湖段815地號`，官方實價登錄查詢頁查得到，但本機已下載批次 ZIP / CSV 查不到。
- 2026-06-03 確認：官方查詢首頁已公告 `115年06月01日` 提供登記日期 `115年5月11日至115年5月20日` 的買賣案件查詢及下載；但 `plvr.land.moi.gov.tw/DownloadHistory_ajax_list` 仍只列到 `20260521`，直接打 `DownloadHistory?fileName=20260601` 也沒有 ZIP。判斷最新揭露時需分清「人工查詢 UI」與「批次 CSV 下載」兩條管道。
- 人工查詢 UI 補抓第一階段只抓主力區，寫入 Layer 3：`official_realprice_ui_snapshots` 只存可用地段地號對到主力主清冊鍵的 UI-only 命中；`official_realprice_ui_district_ranks` 存主力行政區成交總價排行前 20，作市場觀察，不回寫主清冊。
- 命中進人工工作簿時，所有人工判斷分頁都必須以最新官方揭露 / 實價日期排序放在最上面，包含 `人工作業`、`實價備查命中`、`隱匿地址`、`信件退回`、`電腦推測已蓋地上物`，方便優先判斷是否調閱電傳或土地狀態是否已變。
- `官方排行前20` 只顯示 `交易標的=土地` 的官方揭露期別、行政區排行、縣市區、地段地號（若官方地段位置可解析）、成交日期、總價、單價、移轉坪數、交易標的、位置/門牌與備註；不得標主清冊命中與否。它的用途是土地市場觀察與人工決定是否調電傳追買方，不是主清冊資料缺失清單。
- 若要精準查最近揭露，需要在 Layer 3 匯入時落地官方揭露 / 批次日期欄位。

## 10. 禁止事項

- 不可讓 Layer 2 自動覆蓋 Layer 1 raw。
- 不可讓 Layer 3 寫回地主資料或作身份證明。
- 不可在未 dry-run、未備份、未驗證時做正式資料修改。
- 不可用 AI 自動猜測不存在的地籍資訊。
- 不可因 CRM 查無就提早 return 跳過 land_master 查詢。
- 不可把低可信 CRM 候選混入 `/地主` 主查詢。
- 不可恢復舊 Telegram `/模糊`、佩佩豬、案件偵查、全域親屬入口。
- 不可把 Excel 當主資料庫或寫入 `老蕭LAND_MASTER.xlsx` 內容列。
