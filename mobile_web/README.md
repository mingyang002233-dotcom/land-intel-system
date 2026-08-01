# 老蕭土地拜訪地圖

私人手機 Web App。資料留在 Mac，本服務只讀本機 DB。

## 第一版模式

- 附近地主：以主清冊正式土地列的地主戶籍/登記地址作拜訪點。
- 附近土地：以地段地號/地籍位置作土地點。
- 預設半徑 500 公尺。
- 建物預設不顯示，勾選「包含建物」後只作人員明細輔助，不當作第一版附近拜訪點。
- 每筆保留來源，第一版座標只用主清冊正式土地地址；不使用小白機 2 億人地址。

## 主清冊地址座標佇列

工具：`/Users/xiaomingyang/projects/land-intel-system/mobile_web/master_address_geocode_queue.py`
公開門牌補點工具：`/Users/xiaomingyang/projects/land-intel-system/mobile_web/open_doorplate_geocode.py`

- 已建立主清冊正式土地地址佇列：45,204 個唯一地址，對應 146,420 筆主清冊土地資料。
- 已先用免費公開資料匯入新北、桃園、台北、台中、高雄、苗栗門牌位置資料；資料只存在本機。
- 主清冊地址已補成 33,535 個手機拜訪點；其中門牌完全吻合 30,358 個，其餘保留同巷/同路街概略標記。
- 手機附近地主卡片會顯示座標品質；點「看這個地址的土地」會列出該拜訪地址底下所有主清冊土地、地主、面積坪、分類與來源，並可用地址開 Google 地圖導航。
- 地址點展開地主時，若主清冊身分證空白或遮罩，會用 HousePro 新買土地/建物資料的「同名 + 同地址」全碼身分證解析同一人；解析成功後個人檔會用該全碼身分證展開同人土地，並同時保留主清冊同地址但身分證空白的舊列。電話補強接 active_v2/owner_contacts；有全碼身分證時只用身分證查，不用姓名 OR，避免同名不同人混入。
- 手機畫面固定區分「拜訪地址/戶籍登記地址」與「持有土地所在地」；建物只標示為「建物/住址線索」，避免把戶籍地或建物持分誤看成土地所在地。
- 低開發價值資料不刪除但預設收起：若地主地址同區、土地分類/來源屬土地雜或住家線索、面積偏小，會標示「疑似住家/已蓋」；手機附近/搜尋預設勾選「隱藏疑似住家」，取消勾選可查看。地址點地主卡會同時顯示此地址筆數、同人全部土地/建物筆數與其他地方筆數，避免把住家持分誤判成唯一資產。
- 坪數篩選是全域條件：不限、50、100、200、300、500 坪以上會同步套用在附近、搜尋、看人與看地址土地明細。手機 cache 會先用主清冊 `土地總坪數`，空值再用 HousePro 土地評述/official indexed/NLSC 土地標示的精準地籍面積補強；若只找到同段同地號但小段不同且面積唯一，會標示「小段待校正」只供手機顯示/篩選，不寫回主清冊；仍查無面積者標示「需新舊地號/外部補查」。
- 手機坪數/分類修復工具：`python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/repair_mobile_area_cache.py --apply`。它會輸出缺坪數原因分類與抽樣檔，並重算 `mobile_visit_points.max_area_ping`。
- 手機缺坪數 NLSC 補抓工具：`python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/fetch_mobile_missing_nlsc.py`。只抓手機 cache 缺面積的不重複地籍鍵，成功寫入 HousePro NLSC cache 後再跑修復工具同步回手機 DB。
- 手機新舊地號二階補面積工具：`python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/repair_mobile_old_new_area_cache.py --apply --fetch-missing-targets`。目前已匯入新北市資料開放平台「新莊地政事務所新舊地號對照表」全量 CSV，針對手機缺面積的新北舊地號做三層處理：官方一對一精準對照、官方一對多新號面積合計候選、上下鄰接子號同目標推定候選。後兩者只供手機顯示/篩選，不寫回主清冊。
- 手機電話補回工具：`python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/repair_mobile_phone_cache.py --apply`。用完整身分證從 `housepro_active_v2.db` 的 phone/mobile 證據補手機 cache 電話；不靠姓名猜、不使用小白機候選。`master_address_geocode_queue.py` 重建時也會套用同樣 full-ID 電話補回邏輯。
- TGOS 每日批次以 10,000 筆為上限，優先林口、工六路、工二區、青埔/A18、高鐵、領航、大園、蘆竹、航空城、三塊石、沙崙、客運段、竹圍、菓林、拔子林、中壢等常查區域/地段，再慢慢往外擴。
- 每日輸出指令：`python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/master_address_geocode_queue.py export-daily --limit 10000`
- TGOS 回傳後匯入指令：`python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/master_address_geocode_queue.py import-csv 回傳檔.csv --lat-col lat --lng-col lng`
- 匯入後會更新本機 `mobile_visit_points`，手機 500 公尺附近查詢才會真正有座標點。
- 新北公開門牌重建指令：
  `python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/open_doorplate_geocode.py download-ntpc`
  `python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/open_doorplate_geocode.py import-ntpc --replace`
  `python3 /Users/xiaomingyang/projects/land-intel-system/mobile_web/open_doorplate_geocode.py geocode-master --city 新北市`
- 其他已接公開門牌來源可用同工具重建：`download-tycg/import-tycg/geocode-master --city 桃園市`、`download-tpe/import-tpe/geocode-master --city 台北市`、`download-tcc/import-tcc/geocode-master --city 台中市`、`download-kcg/import-kcg/geocode-master --city 高雄市`、`download-miaoli/import-miaoli/geocode-master --city 苗栗縣`。

## 現況限制

精準 500 公尺附近查詢需要本機座標快取 `mobile_visit_points`。
目前先走 TGOS/官方地址定位批次；官方 NLSC WFS `EMAP_ADDRESS`、`LANDSECT`、`CADAS_MERGE` 在本機測試回 `Permission Denied`，
需申請/綁 IP 後才能作地籍圖資/土地點批次。

沒有座標快取時，手機頁仍可用地區、地主姓名、地段搜尋，並可點人展開土地/建物。

## 啟動

服務已由 LaunchAgent `com.laoxiao.land.visit-map` 常駐，Mac 登入後會自動啟動。

```bash
/Users/xiaomingyang/Desktop/名揚EXCEL/一鍵工具/老蕭土地拜訪地圖.command
```

密碼會自動產生並放在 `~/.laoxiao_land_map_password`。

## iPhone 安裝

用 iPhone Safari 開：

```text
http://100.82.150.41:8787/install
```

按「下載 iPhone 桌面入口」後，到 iPhone「設定」最上方安裝描述檔，即可在主畫面看到「老蕭土地拜訪地圖」。
這是 WebClip 桌面入口，不是 App Store 原生 App；資料仍只連回這台 Mac 的私有服務。
