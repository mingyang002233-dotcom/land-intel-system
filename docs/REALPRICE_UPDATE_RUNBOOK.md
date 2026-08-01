# 實價登錄旬更 Runbook

本文件是實價登錄增量匯入的判斷入口。其他 AI 接手時，請先看這份，再執行任何下載、匯入或排程修正。

## 一、定位

實價登錄屬於 Layer 3 市場情報：

```text
DB: db/land_intel.db
主要 table: land_transactions
匯入紀錄: import_logs
更新紀錄: update_history
```

它只能用於查詢、排行、提醒、比對，不可直接覆蓋 `land_master.db` 的地主主權資料。

Schema 基礎工具：`scripts/init_db.py` 建立空的 `land_intel.db`，`scripts/migrate_schema.py` 只用於升級既有 Layer 3 實價資料庫 schema。它們不是主清冊、人工工作簿或 Telegram 查詢入口。

## 二、排程

雖然腳本叫 `monthly_update.sh`，但實際是旬更追蹤：

| 類型 | 日期 |
|---|---|
| 官方可能發布資料 | 每月 1 / 11 / 21 |
| 老蕭系統檢查 | 每天 08:30 輕量追蹤；每月 1 / 11 / 21 14:00 先試 |
| 實價最新命中輸出 | 每天 08:50；每月 1 / 11 / 21 14:20 再產一次 |

發布日當天下午先抓；若官方清單尚未釋出，不寫成功標記，也不跑完整旬更，只做輕量追蹤。之後每天 08:30 自動再查一次；一旦官方補放本期期別，才跑下載、匯入、維護 pipeline 與後續提醒。

LaunchAgent：

```text
~/Library/LaunchAgents/com.laoxiao.land.update.plist
```

日常給使用者看的「實價最新命中」另由 APP 與獨立排程產生：

```text
APP: 實價登錄 -> 實價最新命中 -> 查詢/產生
script: /Users/xiaomingyang/Desktop/名揚EXCEL/一鍵工具/系統腳本_勿動/產生實價最新命中.py
output: /Users/xiaomingyang/Desktop/名揚EXCEL/實價提醒輸出/實價最新命中.xlsx
LaunchAgent: ~/Library/LaunchAgents/com.mingyang.land.realprice-latest-hit.plist
```

這份輸出以目前主清冊/建地/土地雜等 active 大總表資料為比對基準，不寫回大總表；來源欄必須分清楚 `正式CSV` 與 `政府網頁暫時線索`。後者只是官方網頁暫時查詢線索，不得當成正式 DB 寫回依據。

注意用詞：

- `20260621` 這類數字是公告 / 揭露批次，不是交易日期。
- 政府網站人工查詢 UI 用「交易期間」篩選；6/21 公告的新資料可能是 4 月、5 月交易，6/1-6/10 才登記完成並揭露。
- 因此 `official_realprice_ui_snapshot.py` 預設以最新公告批次為標籤，回查近 3 個交易月份；不要只查公告月份本身。
- 正式 CSV 仍以 DownloadHistory 批次判斷是否可下載；網站暫時線索可能先於正式 CSV 出現。

檢查：

```bash
launchctl list | grep com.laoxiao.land.update
python3 scripts/monthly_update_guard.py --status
```

`monthly_update_guard.py --status` 狀態碼：

- `0`：本期已完成。
- `2`：官方已放出但本機尚未完成，`monthly_update.sh` 會跑完整更新。
- `3`：官方尚未放出本期期別，`monthly_update.sh` 只做輕量檢查後停止。

## 三、標準檢查順序

```bash
cd /Users/xiaomingyang/projects/land-intel-system
python3 scripts/system_health.py
python3 scripts/check_update_schedule.py
python3 scripts/monthly_update_guard.py --status
```

`check_update_schedule.py` 預設只讀，不會寫入 `update_history`。正式排程內才使用：

```bash
python3 scripts/check_update_schedule.py --record
```

## 四、完成依據

主要依據是 SQL 成功標記：

```sql
SELECT checked_at, coverage_end, action_required
FROM update_history
ORDER BY id DESC
LIMIT 10;
```

看到這種資料代表該窗口已完成：

```text
monthly_update_success:YYYY-MM-DD
```

log 只是輔助：

```text
logs/monthly_update_YYYYMMDD.log
```

如果 guard 判斷本期已完成，`monthly_update.sh` 會直接跳過，可能不產生新的 log。不可只因為沒有 log 就判斷排程失敗。

## 五、原始檔與 SQL 的關係

`csv/`、ZIP、CSV 可以被清掉當暫存檔整理。清掉後：

- SQL 內既有 `land_transactions` 不會消失
- `import_logs.source_file` 仍可證明哪個期別已匯入
- `download_realprice.py --period auto` 應先看 DB 匯入紀錄，不應只看 ZIP 是否存在

檢查匯入期別：

```sql
SELECT source_file, COUNT(*)
FROM import_logs
WHERE source_file LIKE 'csv/monthly/%'
GROUP BY source_file
ORDER BY MAX(imported_at) DESC
LIMIT 20;
```

## 六、正式流程

`scripts/monthly_update.sh` 會依序做：

1. `monthly_update_guard.py --status`
2. `download_realprice.py --period auto`
3. `maintenance_pipeline.py`
4. `check_trade_date_range.py`
5. `check_update_schedule.py --record`
6. `notify_update.py`
7. `realprice_heat_alert.py --push`
8. `official_realprice_ui_snapshot.py --apply`
9. `export_realprice_transcript_workorder.py --copy-human-queue`
10. `validate_realprice_transcript_workorder.py`
11. `import_realprice_transcript_decisions.py <workbook>` dry-run
12. `intel_591.py scrape`
13. `intel_591.py snapshot`
14. `telegram_summary.py`
15. `radar.py anomaly --push`
16. `system_health.py`
17. `monthly_update_guard.py --mark-success`

推播內容會列出地段地號；持分 / 共有人交易另列警示，不計入市場熱度。

同事判斷「要不要調閱電傳」的正式入口是簡化人工作業清單：

```bash
python3 scripts/export_realprice_transcript_workorder.py --copy-human-queue
```

這份清單主比對讀 `land_master_active`，並另讀全量已解析電傳證據層（`land_master.source_file` 非空）。排除異常 / 未來實價日期；現在不可只用 active 主清冊 `登記日期 >= 實價成交日` 排除。正式判斷順序是：已解析電傳更新證據、active 最新登記次序高於已解析電傳舊次序（人工另調謄本 / 外部更新資料）、同代表登記次序已在已解析電傳中命中、active 所有權人已是政府機關/公法人；同地號沒有可用登記次序時，才退回用登記日期與實價成交日判斷。
`location_tag` 分成三個實價輸出層：

- 後台庫存：`航空城一期`、`中壢體育園區已徵收`、`中路二段已徵收`、`泰山已徵收`，以及非航空城一期但只留後台的 `公西段`。這些是政府已收走 / 配地前舊資料或人工舊資料，只保留 SQL 後台，不輸出到一般實價電傳人工作業，也不進實價備查型檢視。
- 實價備查型：`實價備查`、`龍科三期`、`嘉義太保`、`南科`、`彰化水五金`、`台中航空城`、`屏東高鐵`、`苗栗大矽谷`。這些不混入第一頁主力 `人工作業`；若有實價命中，放到正式工作簿的 `實價備查命中` 分頁，該分頁仍有 `電傳決策` / `人工備註` 可由老蕭決定是否調閱。
- 主力 / 隨時注意：`市府二期`、`捷運綠線`、`台鐵紅線`、`青埔建地`、`宜蘭高鐵`、`A20建地`、`客運園區`、`安置街廓`、`經國特區`、`體育園區`、`菓林重劃區`、`建地`、`苗栗高鐵`。這些若實價命中，不混入備查檢視，走主力判斷。

主力工作單前台表頭需顯示兩層分類：

- `主力大類=區段徵收`：`市府二期`、`捷運綠線`、`台鐵紅線`、`宜蘭高鐵`
- `主力大類=重劃區建地`：`青埔建地`、`A20建地`、`客運園區`、`安置街廓`、`經國特區`、`體育園區`、`菓林重劃區`、`苗栗高鐵`
- `主力大類=集中建地`：`建地`

`細分類` 保留原本 `location_tag`；`建地` 是到處調閱後集中整理的建地分類，比較雜，不等同特定重劃區。

`水汴頭段` 屬於 `經國特區` 主力 / 重劃區建地；先前曾考慮實價備查是舊想法，現行不採用。

`豐興段` 已更正為 `A20建地`，不可再當 `A20已徵收` 排除。

實價備查型檢視前台也需顯示兩層分類：

- `備查大類=一般實價備查`：`實價備查`
- `備查大類=徵收區備查`：`龍科三期`、`嘉義太保`、`南科`、`彰化水五金`、`台中航空城`、`屏東高鐵`、`苗栗大矽谷`

`分類` 欄保留原本 `location_tag`。
登記日期只能判斷土地事件的新舊；牽涉到持分人、誰賣掉、要調閱哪一位時，`登記次序` 是絕對判斷鍵。若 active 最新登記次序高於已解析電傳舊次序，代表主清冊可能已反映人工另調謄本或外部更新資料，不應再因同地號實價命中而重複輸出調閱。若同地號代表登記次序已在已解析電傳中命中，代表該次序已完成謄本檢查。日期不得取代登記次序來判斷售出持分人，也不得用「差幾天」推定是哪個持分人賣掉；只有沒有可用登記次序時才退回日期判斷。
第一張 `人工作業` 只保留人工判斷欄位：`電傳決策`、`人工備註`、縣市/地區/地段/小段/登記次序/地號、登記日期、持分、持分坪數、土地總坪數、實價移轉坪數、實價成交日期、總價、單價、地主、身分證字號、地址、原始電話、比對電話與實價訊號；不放重複的 `地籍` 合併欄。`持分坪數` 是主清冊代表人持分，`實價移轉坪數` 是該實價交易面積，兩者不得混為同一件事。輸出優先讀 `land_master_enriched_active`，讓完整身分證與補強電話直接出現在清單。`主清冊ID` / `實價ID` / 比對鍵放在隱藏 `技術備查`，匯回時仍可精準對回 SQL。
可見頁有 `電傳證據狀態` 與 `主清冊電傳來源` 欄；前者用短文字區分 `無解析電傳來源` 或 `同地號有解析電傳，未證明本次實價/代表次序`，後者顯示該代表列或同地號是否有 `source_file` / `transcript_query_time` / `warrant_no`；技術備查則保留全量命中與排除原因。`人工備註` 欄有下拉但可手打，標準值包含 `已是最新資料`、`人工另調電傳`、`需再查證`、`地址需確認`；匯回時只填 `已是最新資料` 或 `人工另調電傳` 也會歸入 `不調閱`。
`隱匿地址` / `信件退回` 地址追蹤資料不混入第一頁 `人工作業`。即使命中實價，也留在各自分頁最上方，該分頁提供 `電傳決策` / `人工備註`；置頂前仍套同一套已反映 / 最新登記次序排除規則。這兩頁的人工欄位不得顯示英文技術碼，也不要顯示 `不寄信` 可見欄；`隱匿地址` 與 `信件退回` 的人工備註下拉都只留 `地址已確認`，空白即代表待查證，不提供 `地址待查證`、`人工另調電傳` 或 `需再查證`。
`實價備查命中` 分頁也要能回收人工決策：前欄固定為 `電傳決策`、`人工備註`、`實價比對=實價命中`、`同批命中筆數`，顏色與下拉同其他人工決策分頁，並依最新實價成交日排序；匯入器需讀回此分頁的 `要調閱` / `不調閱`。同一地籍若已在 `隱匿地址` / `信件退回` 命中實價，第一頁 `人工作業` 排除，只留地址追蹤分頁；例：內興段 `0632-0000` 留在 `信件退回`，不重複出現在第一頁。
`電腦推測已蓋地上物` 分頁是建地開發專用固定分流頁，不是決策匯入來源。它只從第一頁 `人工作業` 移出建地 / 重劃區建地類案件，若 `交易標的` 含 `房地(土地+建物)`、`租賃房屋`、`車位`，或 `實價備註` 含建物、車位、裝潢、增建、預售屋線索，就不再留在 `人工作業`，而是集中列到此頁並保留 `原人工作業列號`，依最新實價成交日排序。這代表該筆土地可能已不再是可開發空建地。此規則不適用工業地、農舍、農地或其他非建地用途；那些有地上物未必代表土地失效。`菓林重劃區` 也套同一規則；若實價標的是純 `土地` 就自然留在 `人工作業`，若未來命中房地 / 建物 / 車位線索就抽到此頁。
`官方排行前20` 分頁來自官方人工查詢 UI 的主力行政區土地類成交總價排行，是市場觀察，不是主清冊命中/缺失判斷。它只收 `交易標的=土地`，用來看土地、農地、建地、工業地等土地市場，不收房屋、房地、建物或車位資訊。它不得顯示 `命中狀態`、`主力大類`、`分類`、`主清冊ID`、`實價ID` 等主清冊比對標籤；只保留官方揭露期別、行政區排行、縣市區、可解析的地段地號、成交日期、價格、移轉坪數、交易標的、位置/門牌和備註。此頁仍有 `電傳決策` / `人工備註`，用途是讓老蕭看土地市場大額交易、判斷是否為查買方線索而調電傳；匯入 dry-run 不應把此頁當成主清冊命中資料回寫。
若懷疑「電傳已解析但主清冊某列沒有連 source_file」，先跑只讀稽核：

```bash
python3 scripts/audit_transcript_master_backfill_gaps.py
```

這個工具會分開列出精準補證據鏈候選與同地號證據。2026-06-01 稽核結果：active 無 `source_file` 117,468 列；其中 21,550 列同地號已有解析電傳，但只有 413 列符合「同地號 + 同地主 + 同登記次序 + 同登記日期 + 同登記原因 + 同持分」的精準候選，其餘 21,137 列只能作實價排除/同地號證據，不可自動回填到所有共有人。
2026-06-01 已用 `scripts/apply_transcript_source_backfill.py --apply` 將 413 筆精準候選補回空白證據欄，套用後精準候選為 0；剩餘同地號 evidence-only 不可自動補到每個共有人。
`所有權人` 必須維持 raw 主清冊姓名；補強層只用來顯示 `身分證字號` 與 `比對電話`，不可把候選姓名覆蓋到人工作業表。
同地號多共有人或同日拆分實價命中時，第一張 `人工作業` 以地號 + 實價成交日只顯示代表人一列：優先取持分坪數最大者，沒有持分坪數時取持分比例最大者。不要因為代表人缺登記次序而改換顯示對象；全部命中的主清冊 ID、登記次序、實價 ID、地主數、拆分筆數與代表人選擇原因放在隱藏 `技術備查`。
電傳調閱防呆：同地號不得展開成大量持分人調閱；正常偏好是 1-2 人做開發聯繫，硬上限為 5 人。`技術備查` 固定記錄 `調閱代表人數` / `調閱人數上限` / `調閱防呆`，匯入決策時若同地號累計超過 5 人會直接停止。若人工回傳 `要調閱`，`import_realprice_transcript_decisions.py` 會先依同地號合併工作列，補件數量等於原本同地號人工作業列數（最多 5）；多人持分必須先看 foundi `電傳估價` 目前登記次序清單，取最新同數量次序，不可只抓 1 人，也不可因同地號有很多歷史共有人就調閱整筆所有持分。若 foundi 估價顯示 SQL 尚未有的新次序，以估價清單作選人證據，不可用 SQL 舊次序硬代替。
若老蕭選擇自己在 FD/foundi 下載電傳 TXT，AI 不再嘗試教學或操作 FD 表單；後續以老蕭下載回來的 TXT/YAML 為優先證據，走 `電傳解析/` 匯入、dry-run、正式入庫流程。AI 的工作是讀 TXT、比對人工 Excel 的 `電傳決策` / `人工備註`、整理 SQL 狀態與輸出結果；`人工備註` 保留作為不調閱、已是最新、贈與/關係、已售出等判斷原因，不用再反推網站操作流程。

foundi `電傳估價` 人工確認但尚未調閱/解析入 SQL 的次序證據，保存在 `data/manual/foundi_estimate_sequence_notes.csv`，匯出工作簿時會顯示在 `隱匿地址` / `信件退回` 的 `電傳比對`。2026-06-02 已記錄：蘆興段 `0522-0000` 現況 15 位，原退件 0005/0006 非現況，補最新 `0027、0028`；國際段 `0506-0003` 現況 `0034-0039`，原隱匿 0032/0033 非現況，補最新 `0038、0039`。
系統無法判定時不調閱：若找不到同地號 active 對應、最新資料列缺登記次序、或資料不足以判定最新次序，匯入器必須輸出 `realprice_transcript_manual_review_*.csv`，交回人工判定，不得自動送 foundi 付費調閱。
同地號實價命中代表可能有新的電傳權利狀態：例如主清冊原本有 5 位共有人，調閱最新電傳後只剩 1 位且權利範圍 1/1，通常代表原本多人已一起移轉。這個判斷必須等新電傳 YAML 解析入 SQL 後，依電傳 owner list / share / 登記次序正式處理；實價命中本身只產生調閱工作單，不直接標售出。
`人工備註` 是人工原因欄，匯入決策時必須保留。

若要查明某一地號為什麼出現或沒有出現在電傳決策工作簿，使用只讀診斷 `scripts/audit_realprice_transcript_cases.py`。它只輸出原因分析，不寫 SQL、不產正式人工工作簿；正式人工清單仍以 `scripts/export_realprice_transcript_workorder.py --copy-human-queue` 為入口。
`電傳決策` 預設顯示 `待判斷是否調閱電傳`，下拉選單為 `待判斷是否調閱電傳`、`要調閱`、`不調閱`；匯回時預設值視為未決策。
產生後必須執行 `python3 scripts/validate_realprice_transcript_workorder.py`。桌面 `人工資料處理區/產生實價電傳決策清單.command` 已包含匯出、驗證與匯入 dry-run。

## 七、n8n / Telegram 關係

實價登錄與 591 自動更新不依賴 n8n。

目前正式自動更新來源是 Mac 本機：

```text
~/Library/LaunchAgents/com.laoxiao.land.update.plist
```

該 LaunchAgent 執行 `scripts/monthly_update.sh`，所以停用 n8n webhook 不會停止：

- 實價登錄下載
- `land_intel.db` 匯入
- 591 scrape / snapshot
- 591 摘要與 radar 推播

Telegram 查詢目前由本機 `telegram_query_bot.py` polling 收訊。n8n 只保留為未來外部服務串接選項，不是本流程必要條件。

## 八、目前已知狀態

截至 2026-05-28：

```text
land_transactions: 599,532
最新有效 trade_date: 2026-04-27
已處理官方期別: 20260511
最近成功窗口: 2026-05-22 08:30
下一窗口: 2026-06-02 08:30
```

最新狀態仍需以實際指令重新確認，不可只引用本段。

最後更新：2026-05-28
