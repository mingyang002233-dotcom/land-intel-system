#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Use free municipal doorplate open data to geocode master-list visit addresses.

Scope:
- first-priority: master-list formal land addresses only
- no paid API
- no HousePro/person raw address pool as visit points
- exact doorplate first, then bounded same-lane/street nearby number fallback
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import ssl
import unicodedata
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pyproj import Transformer

import master_address_geocode_queue as master_queue


ROOT = Path("/Users/xiaomingyang/projects/land-intel-system")
CACHE_DB = ROOT / "mobile_web" / "mobile_map_cache.db"
OPEN_DATA_DIR = ROOT / "mobile_web" / "open_data"
NTPC_CSV = OPEN_DATA_DIR / "新北市門牌位置數值資料.csv"
TYCG_CSV = OPEN_DATA_DIR / "桃園市門牌位置坐標資料_latest.csv"
TPE_CSV = OPEN_DATA_DIR / "臺北市門牌位置數值資料.csv"
TCC_CSV = OPEN_DATA_DIR / "臺中市GIS門牌號碼_latest.csv"
KCG_CSV = OPEN_DATA_DIR / "高雄市門牌位置坐標資料_latest.csv"
MIAOLI_CSV = OPEN_DATA_DIR / "苗栗縣門牌位置座標資料_latest.csv"
NTPC_URL = "https://data.ntpc.gov.tw/api/datasets/d7b568ab-3819-40c8-a6e7-a6b199443101/csv/file"
TYCG_DATASET_URL = "https://opendata.tycg.gov.tw/datalist/ec47dbd5-9ed8-4c8d-8ce1-ccb63b1b72e6"
TPE_URL = "https://data.taipei/api/dataset/b7c8e724-1e98-45ee-a0bd-f3840623ed97/resource/ce76ca0c-7f94-4935-ab47-1d2a41ca2abb/download"
TCC_INDEX_URL = "https://newdatacenter.taichung.gov.tw/api/v1/no-auth/resource.download?rid=c5023470-063c-467b-a3f2-fa62fc50c3bf"
KCG_URL = "https://data.kcg.gov.tw/File/directDownload/dd664f27-ddce-4721-88ef-3ece67308d77"
MIAOLI_URL = "https://webws.miaoli.gov.tw/Download.ashx?icon=.csv&n=MTE15bm05LiK5Y2K5bm05bqm6IuX5qCX57ij6ZaA54mM6bue5L2N57at6K2357O757Wx6ZaA54mM5bqn5qiZ6LOH5paZLmNzdg%3D%3D&u=LzAwMS9VcGxvYWQvb3BlbmRhdGEvMjEzNy80MzI2OTU0MC03NzM5LTRmZDUtYTA0Ni1mZGQ5MTcwY2RkMmIuY3N2"

NOW = lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")

NTPC_DISTRICTS_BY_AREACODE = {
    "65000010": "板橋區",
    "65000020": "三重區",
    "65000030": "中和區",
    "65000040": "永和區",
    "65000050": "新莊區",
    "65000060": "新店區",
    "65000070": "樹林區",
    "65000080": "鶯歌區",
    "65000090": "三峽區",
    "65000100": "淡水區",
    "65000110": "汐止區",
    "65000120": "瑞芳區",
    "65000130": "土城區",
    "65000140": "蘆洲區",
    "65000150": "五股區",
    "65000160": "泰山區",
    "65000170": "林口區",
    "65000180": "深坑區",
    "65000190": "石碇區",
    "65000200": "坪林區",
    "65000210": "三芝區",
    "65000220": "石門區",
    "65000230": "八里區",
    "65000240": "平溪區",
    "65000250": "雙溪區",
    "65000260": "貢寮區",
    "65000270": "金山區",
    "65000280": "萬里區",
    "65000290": "烏來區",
}

TYCG_DISTRICTS_BY_AREACODE = {
    "6800100": "桃園區",
    "6800200": "中壢區",
    "6800300": "大溪區",
    "6800400": "楊梅區",
    "6800500": "蘆竹區",
    "6800600": "大園區",
    "6800700": "龜山區",
    "6800800": "八德區",
    "6800900": "龍潭區",
    "6801000": "平鎮區",
    "6801100": "新屋區",
    "6801200": "觀音區",
    "6801300": "復興區",
}

TPE_DISTRICTS_BY_AREACODE = {
    "63000010": "松山區",
    "63000020": "信義區",
    "63000030": "大安區",
    "63000040": "中山區",
    "63000050": "中正區",
    "63000060": "大同區",
    "63000070": "萬華區",
    "63000080": "文山區",
    "63000090": "南港區",
    "63000100": "內湖區",
    "63000110": "士林區",
    "63000120": "北投區",
}

TCC_DISTRICTS_BY_AREACODE = {
    "6600100": "中區",
    "6600200": "東區",
    "6600300": "南區",
    "6600400": "西區",
    "6600500": "北區",
    "6600600": "西屯區",
    "6600700": "南屯區",
    "6600800": "北屯區",
    "6600900": "豐原區",
    "6601000": "東勢區",
    "6601100": "大甲區",
    "6601200": "清水區",
    "6601300": "沙鹿區",
    "6601400": "梧棲區",
    "6601500": "后里區",
    "6601600": "神岡區",
    "6601700": "潭子區",
    "6601800": "大雅區",
    "6601900": "新社區",
    "6602000": "石岡區",
    "6602100": "外埔區",
    "6602200": "大安區",
    "6602300": "烏日區",
    "6602400": "大肚區",
    "6602500": "龍井區",
    "6602600": "霧峰區",
    "6602700": "太平區",
    "6602800": "大里區",
    "6602900": "和平區",
}

KCG_DISTRICTS_BY_AREACODE = {
    "6400100": "鹽埕區",
    "6400200": "鼓山區",
    "6400300": "左營區",
    "6400400": "楠梓區",
    "6400500": "三民區",
    "6400600": "新興區",
    "6400700": "前金區",
    "6400800": "苓雅區",
    "6400900": "前鎮區",
    "6401000": "旗津區",
    "6401100": "小港區",
    "6401200": "鳳山區",
    "6401300": "林園區",
    "6401400": "大寮區",
    "6401500": "大樹區",
    "6401600": "大社區",
    "6401700": "仁武區",
    "6401800": "鳥松區",
    "6401900": "岡山區",
    "6402000": "橋頭區",
    "6402100": "燕巢區",
    "6402200": "田寮區",
    "6402300": "阿蓮區",
    "6402400": "路竹區",
    "6402500": "湖內區",
    "6402600": "茄萣區",
    "6402700": "永安區",
    "6402800": "彌陀區",
    "6402900": "梓官區",
    "6403000": "旗山區",
    "6403100": "美濃區",
    "6403200": "六龜區",
    "6403300": "甲仙區",
    "6403400": "杉林區",
    "6403500": "內門區",
    "6403600": "茂林區",
    "6403700": "桃源區",
    "6403800": "那瑪夏區",
}

MIAOLI_DISTRICTS_BY_AREACODE = {
    "1000501": "苗栗市",
    "1000502": "苑裡鎮",
    "1000503": "通霄鎮",
    "1000504": "竹南鎮",
    "1000505": "頭份市",
    "1000506": "後龍鎮",
    "1000507": "卓蘭鎮",
    "1000508": "大湖鄉",
    "1000509": "公館鄉",
    "1000510": "銅鑼鄉",
    "1000511": "南庄鄉",
    "1000512": "頭屋鄉",
    "1000513": "三義鄉",
    "1000514": "西湖鄉",
    "1000515": "造橋鄉",
    "1000516": "三灣鄉",
    "1000517": "獅潭鄉",
    "1000518": "泰安鄉",
}

CITY_ALIASES = {
    "臺北市": "台北市",
    "桃園縣": "桃園市",
    "臺中市": "台中市",
    "臺南市": "台南市",
    "臺東縣": "台東縣",
    "臺北縣": "新北市",
    "台北縣": "新北市",
}

DISTRICT_ALIASES = {
    ("桃園市", "桃園市"): "桃園區",
    ("桃園市", "中壢市"): "中壢區",
    ("桃園市", "大溪鎮"): "大溪區",
    ("桃園市", "楊梅市"): "楊梅區",
    ("桃園市", "蘆竹鄉"): "蘆竹區",
    ("桃園市", "大園鄉"): "大園區",
    ("桃園市", "龜山鄉"): "龜山區",
    ("桃園市", "八德市"): "八德區",
    ("桃園市", "龍潭鄉"): "龍潭區",
    ("桃園市", "平鎮市"): "平鎮區",
    ("桃園市", "新屋鄉"): "新屋區",
    ("桃園市", "觀音鄉"): "觀音區",
    ("桃園市", "復興鄉"): "復興區",
    ("台中市", "豐原市"): "豐原區",
    ("台中市", "東勢鎮"): "東勢區",
    ("台中市", "大甲鎮"): "大甲區",
    ("台中市", "清水鎮"): "清水區",
    ("台中市", "沙鹿鎮"): "沙鹿區",
    ("台中市", "梧棲鎮"): "梧棲區",
    ("台中市", "后里鄉"): "后里區",
    ("台中市", "神岡鄉"): "神岡區",
    ("台中市", "潭子鄉"): "潭子區",
    ("台中市", "大雅鄉"): "大雅區",
    ("台中市", "新社鄉"): "新社區",
    ("台中市", "石岡鄉"): "石岡區",
    ("台中市", "外埔鄉"): "外埔區",
    ("台中市", "大安鄉"): "大安區",
    ("台中市", "烏日鄉"): "烏日區",
    ("台中市", "大肚鄉"): "大肚區",
    ("台中市", "龍井鄉"): "龍井區",
    ("台中市", "霧峰鄉"): "霧峰區",
    ("台中市", "太平市"): "太平區",
    ("台中市", "大里市"): "大里區",
    ("台中市", "和平鄉"): "和平區",
}

CITY_LIKE_TERMS = {
    "新北市": ["新北市", "台北縣", "臺北縣"],
    "桃園市": ["桃園市", "桃園縣"],
    "台北市": ["台北市", "臺北市"],
    "台中市": ["台中市", "臺中市", "台中縣", "臺中縣"],
}

QUALITY_ORDER = {
    "doorplate_exact": 100,
    "doorplate_nearest_same_alley": 82,
    "doorplate_nearest_same_lane": 72,
    "doorplate_nearest_same_street": 58,
}


@dataclass(frozen=True)
class ParsedAddress:
    city: str
    district: str
    street: str
    lane: str
    alley: str
    number_text: str
    number_int: int | None
    normalized: str


def clean(value: Any) -> str:
    return str(value or "").strip()


def norm_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", clean(value)).replace("臺", "台")
    text = re.sub(r"\s+", "", text)
    text = text.replace("之", "-")
    text = re.sub(r"[，,。．.]", "", text)
    return text


def normalize_number(value: Any) -> str:
    text = norm_text(value)
    m = re.search(r"(\d+(?:-\d+)?)(?:號|巷|弄)?", text)
    return m.group(1) if m else ""


def leading_int(value: str) -> int | None:
    m = re.match(r"(\d+)", normalize_number(value))
    return int(m.group(1)) if m else None


def parse_master_address(value: Any) -> ParsedAddress | None:
    text = norm_text(value)
    m = re.search(r"(台北市|台北縣|新北市|桃園市|桃園縣|基隆市|新竹縣|新竹市|苗栗縣|台中市|台中縣|彰化縣|南投縣|雲林縣|嘉義縣|嘉義市|台南市|台南縣|高雄市|高雄縣|屏東縣|宜蘭縣|花蓮縣|台東縣|澎湖縣|金門縣|連江縣)([^縣市]{1,8}[區鄉鎮市])(.+)", text)
    if not m:
        return None
    raw_city, raw_district, rest = m.group(1), m.group(2), m.group(3)
    city = CITY_ALIASES.get(raw_city, raw_city)
    district = DISTRICT_ALIASES.get((city, raw_district), raw_district)
    rest = re.sub(r"^[^路街大道巷弄號]{1,12}[里村]\d{0,3}鄰?", "", rest)
    rest = re.sub(r"^\d{1,3}鄰", "", rest)
    street_m = re.search(r"(.+?(?:大道|路|街)(?:[一二三四五六七八九十]+段)?)(.*)", rest)
    if street_m:
        street, tail = street_m.group(1), street_m.group(2)
    else:
        rural_m = re.search(r"(.+?)(\d+(?:-\d+)?)號", rest)
        if not rural_m:
            return None
        street, tail = rural_m.group(1), rest[len(rural_m.group(1)) :]
    lane_m = re.search(r"(\d+)巷", tail)
    alley_m = re.search(r"(\d+)弄", tail)
    num_m = re.search(r"(\d+(?:-\d+)?)號", tail)
    if not num_m:
        return None
    number = normalize_number(num_m.group(1))
    return ParsedAddress(
        city=city,
        district=district,
        street=street,
        lane=lane_m.group(1) if lane_m else "",
        alley=alley_m.group(1) if alley_m else "",
        number_text=number,
        number_int=leading_int(number),
        normalized=text,
    )


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(CACHE_DB, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def ensure_schema(con: sqlite3.Connection) -> None:
    master_queue.ensure_schema(con)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS open_doorplate_points (
            source_city TEXT NOT NULL,
            source_dataset TEXT NOT NULL,
            area_code TEXT,
            district TEXT NOT NULL,
            village TEXT,
            neighbor TEXT,
            street TEXT NOT NULL,
            area TEXT,
            lane TEXT,
            alley TEXT,
            number_text TEXT NOT NULL,
            number_int INTEGER,
            x_3826 REAL,
            y_3826 REAL,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            raw_json TEXT,
            imported_at TEXT NOT NULL,
            PRIMARY KEY(source_city, district, street, lane, alley, number_text)
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_open_doorplate_match ON open_doorplate_points(source_city, district, street, lane, alley, number_text)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_open_doorplate_near ON open_doorplate_points(source_city, district, street, lane, alley, number_int)")


def download_ntpc(force: bool = False) -> dict[str, Any]:
    return download_file(NTPC_URL, NTPC_CSV, force=force)


def download_file(url: str, path: Path, force: bool = False) -> dict[str, Any]:
    OPEN_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 1024 and not force:
        return {"file": str(path), "downloaded": False, "bytes": path.stat().st_size}
    tmp = path.with_suffix(path.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        resp_ctx = urllib.request.urlopen(req, timeout=120)
    except Exception:
        # Some Taiwan open-data endpoints currently serve a certificate chain
        # that Python 3.14 rejects. This endpoint is public download-only; no
        # private owner data is sent during this request.
        resp_ctx = urllib.request.urlopen(req, timeout=120, context=ssl._create_unverified_context())
    with resp_ctx as resp, tmp.open("wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
    tmp.replace(path)
    return {"file": str(path), "downloaded": True, "bytes": path.stat().st_size}


def latest_tycg_resource() -> dict[str, Any]:
    req = urllib.request.Request(TYCG_DATASET_URL, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=60, context=ssl._create_unverified_context()).read().decode("utf-8", "ignore")
    pat = re.compile(
        r'"([0-9a-f-]{36})","(\\u002Fapi\\u002Fdataset\\u002Fec47dbd5-9ed8-4c8d-8ce1-ccb63b1b72e6\\u002Fresource\\u002F[0-9a-f-]{36}\\u002Fdownload)","([^"]*門牌位置坐標資料\((\d+)年\s*(\d+)月\)[^"]*)","(TGOS_A68000_[^"]+\.CSV)",(\d+)'
    )
    resources = []
    for m in pat.finditer(html):
        url = "https://opendata.tycg.gov.tw" + m.group(2).encode().decode("unicode_escape")
        resources.append({
            "rid": m.group(1),
            "url": url,
            "title": m.group(3),
            "roc_year": int(m.group(4)),
            "month": int(m.group(5)),
            "filename": m.group(6),
            "bytes": int(m.group(7)),
        })
    if not resources:
        raise RuntimeError("找不到桃園門牌下載資源")
    return max(resources, key=lambda item: (item["roc_year"], item["month"], item["bytes"]))


def download_tycg(force: bool = False) -> dict[str, Any]:
    resource = latest_tycg_resource()
    result = download_file(resource["url"], TYCG_CSV, force=force)
    return {**resource, **result}


def download_tpe(force: bool = False) -> dict[str, Any]:
    return download_file(TPE_URL, TPE_CSV, force=force)


def latest_tcc_resource() -> dict[str, Any]:
    raw = urllib.request.urlopen(
        urllib.request.Request(TCC_INDEX_URL, headers={"User-Agent": "Mozilla/5.0"}),
        timeout=60,
        context=ssl._create_unverified_context(),
    ).read()
    text = raw.decode("utf-8-sig", "ignore").lstrip("\ufeff")
    rows = list(csv.DictReader(text.splitlines()))
    resources = []
    for row in rows:
        title = clean(row.get("檔案名稱"))
        url = clean(row.get("地圖網址"))
        m_date = re.search(r"(\d+)年(\d+)月", title)
        m_file = re.search(r"/file/d/([^/]+)/", url)
        if not (m_date and m_file):
            continue
        fid = m_file.group(1)
        resources.append({
            "title": title,
            "roc_year": int(m_date.group(1)),
            "month": int(m_date.group(2)),
            "file_id": fid,
            "url": f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t",
        })
    if not resources:
        raise RuntimeError("找不到台中門牌下載資源")
    return max(resources, key=lambda item: (item["roc_year"], item["month"]))


def download_tcc(force: bool = False) -> dict[str, Any]:
    resource = latest_tcc_resource()
    result = download_file(resource["url"], TCC_CSV, force=force)
    return {**resource, **result}


def download_kcg(force: bool = False) -> dict[str, Any]:
    return download_file(KCG_URL, KCG_CSV, force=force)


def download_miaoli(force: bool = False) -> dict[str, Any]:
    return download_file(MIAOLI_URL, MIAOLI_CSV, force=force)


def import_ntpc(districts: set[str] | None = None, replace: bool = False) -> dict[str, Any]:
    if not NTPC_CSV.exists():
        download_ntpc()
    return import_doorplate_csv(
        path=NTPC_CSV,
        source_city="新北市",
        source_dataset="新北市門牌位置數值資料",
        districts_by_code=NTPC_DISTRICTS_BY_AREACODE,
        districts=districts,
        replace=replace,
    )


def import_tycg(districts: set[str] | None = None, replace: bool = False) -> dict[str, Any]:
    if not TYCG_CSV.exists():
        download_tycg()
    return import_doorplate_csv(
        path=TYCG_CSV,
        source_city="桃園市",
        source_dataset="桃園市門牌位置坐標資料",
        districts_by_code=TYCG_DISTRICTS_BY_AREACODE,
        districts=districts,
        replace=replace,
    )


def import_tpe(districts: set[str] | None = None, replace: bool = False) -> dict[str, Any]:
    if not TPE_CSV.exists():
        download_tpe()
    return import_doorplate_csv(
        path=TPE_CSV,
        source_city="台北市",
        source_dataset="臺北市門牌位置數值資料",
        districts_by_code=TPE_DISTRICTS_BY_AREACODE,
        districts=districts,
        replace=replace,
    )


def import_tcc(districts: set[str] | None = None, replace: bool = False) -> dict[str, Any]:
    if not TCC_CSV.exists():
        download_tcc()
    return import_doorplate_csv(
        path=TCC_CSV,
        source_city="台中市",
        source_dataset="臺中市GIS門牌號碼",
        districts_by_code=TCC_DISTRICTS_BY_AREACODE,
        districts=districts,
        replace=replace,
    )


def import_kcg(districts: set[str] | None = None, replace: bool = False) -> dict[str, Any]:
    if not KCG_CSV.exists():
        download_kcg()
    return import_doorplate_csv(
        path=KCG_CSV,
        source_city="高雄市",
        source_dataset="高雄市門牌位置坐標資料",
        districts_by_code=KCG_DISTRICTS_BY_AREACODE,
        districts=districts,
        replace=replace,
    )


def import_miaoli(districts: set[str] | None = None, replace: bool = False) -> dict[str, Any]:
    if not MIAOLI_CSV.exists():
        download_miaoli()
    return import_doorplate_csv(
        path=MIAOLI_CSV,
        source_city="苗栗縣",
        source_dataset="苗栗縣門牌位置座標資料",
        districts_by_code=MIAOLI_DISTRICTS_BY_AREACODE,
        districts=districts,
        replace=replace,
        encoding="cp950",
    )


def import_doorplate_csv(
    path: Path,
    source_city: str,
    source_dataset: str,
    districts_by_code: dict[str, str],
    districts: set[str] | None = None,
    replace: bool = False,
    encoding: str = "utf-8-sig",
) -> dict[str, Any]:
    stats: Counter[str] = Counter()
    transformer = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True)
    with connect() as con, path.open("r", encoding=encoding, errors="ignore", newline="") as fh:
        ensure_schema(con)
        if replace:
            if districts:
                con.executemany(
                    "DELETE FROM open_doorplate_points WHERE source_city=? AND district=?",
                    [(source_city, d) for d in districts],
                )
            else:
                con.execute("DELETE FROM open_doorplate_points WHERE source_city=?", (source_city,))
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        code_col = "areacode" if "areacode" in fields else "鄉鎮市區代碼"
        street_col = next((c for c in fields if c.startswith("street")), None) or next((c for c in ("街路段", "街、路段") if c in fields), "街路段")
        lane_col = "lane" if "lane" in fields else "巷"
        alley_col = "alley" if "alley" in fields else "弄"
        number_col = "number" if "number" in fields else "號"
        village_col = "village" if "village" in fields else "村里"
        neighbor_col = "neighbor" if "neighbor" in fields else "鄰"
        area_col = "area" if "area" in fields else "地區"
        x_col = next((c for c in ("x_3826", "橫座標", "TWD97橫坐標") if c in fields), "橫座標")
        y_col = next((c for c in ("y_3826", "縱座標", "TWD97縱坐標") if c in fields), "縱座標")
        for row in reader:
            area_code = clean(row.get(code_col))
            district = districts_by_code.get(area_code, "")
            if districts and district not in districts:
                stats["skipped_district"] += 1
                continue
            area_text = norm_text(row.get(area_col))
            street = norm_text(row.get(street_col)) or area_text
            lane = normalize_number(row.get(lane_col))
            alley = normalize_number(row.get(alley_col))
            number_text = normalize_number(row.get(number_col))
            if not district or not street or not number_text:
                stats["skipped_incomplete"] += 1
                continue
            try:
                x = float(clean(row.get(x_col)))
                y = float(clean(row.get(y_col)))
                lng, lat = transformer.transform(x, y)
            except Exception:
                stats["skipped_coordinate"] += 1
                continue
            con.execute(
                """
                INSERT OR REPLACE INTO open_doorplate_points(
                    source_city, source_dataset, area_code, district, village, neighbor,
                    street, area, lane, alley, number_text, number_int,
                    x_3826, y_3826, lat, lng, raw_json, imported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_city,
                    source_dataset,
                    area_code,
                    district,
                    norm_text(row.get(village_col)),
                    norm_text(row.get(neighbor_col)),
                    street,
                    area_text,
                    lane,
                    alley,
                    number_text,
                    leading_int(number_text),
                    x,
                    y,
                    lat,
                    lng,
                    json.dumps(row, ensure_ascii=False),
                    NOW(),
                ),
            )
            stats["imported"] += 1
            if stats["imported"] % 25000 == 0:
                con.commit()
        con.commit()
    return {"file": str(path), "source_city": source_city, **dict(stats)}


def match_one(con: sqlite3.Connection, parsed: ParsedAddress) -> tuple[sqlite3.Row | None, str, str]:
    exact = con.execute(
        """
        SELECT * FROM open_doorplate_points
        WHERE source_city=? AND district=? AND street=? AND lane=? AND alley=? AND number_text=?
        LIMIT 1
        """,
        (parsed.city, parsed.district, parsed.street, parsed.lane, parsed.alley, parsed.number_text),
    ).fetchone()
    if exact:
        return exact, "doorplate_exact", "公開門牌完全吻合"
    if parsed.number_int is None:
        return None, "", "地址未解析門牌號"

    fallback_rules = []
    if parsed.alley:
        fallback_rules.append(("doorplate_nearest_same_alley", "同巷弄鄰近門牌", 20, True, True))
    if parsed.lane:
        fallback_rules.append(("doorplate_nearest_same_lane", "同巷鄰近門牌", 30, True, False))
    if not parsed.lane and not parsed.alley:
        fallback_rules.append(("doorplate_nearest_same_street", "同路街鄰近門牌", 50, False, False))
    for quality, note, max_delta, require_lane, require_alley in fallback_rules:
        clauses = ["source_city=?", "district=?", "street=?", "number_int IS NOT NULL"]
        params: list[Any] = [parsed.city, parsed.district, parsed.street]
        if require_lane:
            clauses.append("lane=?")
            params.append(parsed.lane)
        if require_alley:
            clauses.append("alley=?")
            params.append(parsed.alley)
        row = con.execute(
            f"""
            SELECT *, ABS(number_int - ?) AS no_delta
            FROM open_doorplate_points
            WHERE {" AND ".join(clauses)}
              AND ABS(number_int - ?) <= ?
            ORDER BY ABS(number_int - ?), CASE WHEN lane=? THEN 0 ELSE 1 END, CASE WHEN alley=? THEN 0 ELSE 1 END
            LIMIT 1
            """,
            [parsed.number_int, *params, parsed.number_int, max_delta, parsed.number_int, parsed.lane, parsed.alley],
        ).fetchone()
        if row:
            return row, quality, f"{note}，原地址{parsed.number_text}號，採用開放資料{row['number_text']}號"
    return None, "", "公開門牌未命中"


def geocode_master(city: str = "新北市", district: str = "", limit: int = 0) -> dict[str, Any]:
    stats: Counter[str] = Counter()
    examples: list[dict[str, Any]] = []
    with connect() as con:
        ensure_schema(con)
        city = CITY_ALIASES.get(city, city)
        city_terms = CITY_LIKE_TERMS.get(city, [city])
        params: list[Any] = [f"{term}%" for term in city_terms]
        clauses = ["(" + " OR ".join("normalized_address LIKE ?" for _ in city_terms) + ")"]
        if district:
            clauses.append("normalized_address LIKE ?")
            params.append(f"%{district}%")
        rows = con.execute(
            f"""
            SELECT address_key, address_text, normalized_address, status
            FROM mobile_geocode_addresses
            WHERE source_scope='master'
              AND (status IN ('pending','exported','failed') OR provider='OpenDoorplate')
              AND {" AND ".join(clauses)}
            ORDER BY owner_count DESC, source_count DESC, address_key
            LIMIT CASE WHEN ? > 0 THEN ? ELSE -1 END
            """,
            [*params, limit, limit],
        ).fetchall()
        for row in rows:
            parsed = parse_master_address(row["normalized_address"])
            if not parsed:
                stats["parse_failed"] += 1
                continue
            match, quality, note = match_one(con, parsed)
            if not match:
                stats["not_matched"] += 1
                continue
            raw_result = {
                "provider": "OpenDoorplate",
                "dataset": match["source_dataset"],
                "quality": quality,
                "note": note,
                "parsed": parsed.__dict__,
                "matched": {
                    "district": match["district"],
                    "village": match["village"],
                    "street": match["street"],
                    "lane": match["lane"],
                    "alley": match["alley"],
                    "number_text": match["number_text"],
                },
            }
            con.execute(
                """
                UPDATE mobile_geocode_addresses
                SET status='geocoded', provider='OpenDoorplate', lat=?, lng=?,
                    confidence=?, provider_note=?, raw_result=?,
                    geocoded_at=?, updated_at=?
                WHERE address_key=?
                """,
                (
                    match["lat"],
                    match["lng"],
                    quality,
                    note,
                    json.dumps(raw_result, ensure_ascii=False),
                    NOW(),
                    NOW(),
                    row["address_key"],
                ),
            )
            stats[quality] += 1
            stats["geocoded"] += 1
            if len(examples) < 8:
                examples.append({
                    "address": row["address_text"],
                    "quality": quality,
                    "note": note,
                    "lat": round(float(match["lat"]), 7),
                    "lng": round(float(match["lng"]), 7),
                })
        points = master_queue.refresh_visit_points(con)
        con.commit()
    return {"city": city, "district": district, **dict(stats), "refreshed_points": points, "examples": examples}


def summary() -> dict[str, Any]:
    with connect() as con:
        ensure_schema(con)
        return {
            "doorplates": dict(con.execute("SELECT district, COUNT(*) FROM open_doorplate_points GROUP BY district ORDER BY COUNT(*) DESC LIMIT 20").fetchall()),
            "geocode_status": dict(con.execute("SELECT status, COUNT(*) FROM mobile_geocode_addresses GROUP BY status").fetchall()),
            "confidence": dict(con.execute("SELECT confidence, COUNT(*) FROM mobile_geocode_addresses WHERE status='geocoded' GROUP BY confidence").fetchall()),
            "visit_points": con.execute("SELECT COUNT(*) FROM mobile_visit_points").fetchone()[0],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="公開門牌座標補主清冊手機拜訪地圖")
    sub = parser.add_subparsers(dest="cmd", required=True)
    dl = sub.add_parser("download-ntpc")
    dl.add_argument("--force", action="store_true")
    dl_ty = sub.add_parser("download-tycg")
    dl_ty.add_argument("--force", action="store_true")
    dl_tpe = sub.add_parser("download-tpe")
    dl_tpe.add_argument("--force", action="store_true")
    dl_tcc = sub.add_parser("download-tcc")
    dl_tcc.add_argument("--force", action="store_true")
    dl_kcg = sub.add_parser("download-kcg")
    dl_kcg.add_argument("--force", action="store_true")
    dl_miaoli = sub.add_parser("download-miaoli")
    dl_miaoli.add_argument("--force", action="store_true")
    im = sub.add_parser("import-ntpc")
    im.add_argument("--district", action="append", default=[])
    im.add_argument("--replace", action="store_true")
    im_ty = sub.add_parser("import-tycg")
    im_ty.add_argument("--district", action="append", default=[])
    im_ty.add_argument("--replace", action="store_true")
    im_tpe = sub.add_parser("import-tpe")
    im_tpe.add_argument("--district", action="append", default=[])
    im_tpe.add_argument("--replace", action="store_true")
    im_tcc = sub.add_parser("import-tcc")
    im_tcc.add_argument("--district", action="append", default=[])
    im_tcc.add_argument("--replace", action="store_true")
    im_kcg = sub.add_parser("import-kcg")
    im_kcg.add_argument("--district", action="append", default=[])
    im_kcg.add_argument("--replace", action="store_true")
    im_miaoli = sub.add_parser("import-miaoli")
    im_miaoli.add_argument("--district", action="append", default=[])
    im_miaoli.add_argument("--replace", action="store_true")
    gm = sub.add_parser("geocode-master")
    gm.add_argument("--city", default="新北市")
    gm.add_argument("--district", default="")
    gm.add_argument("--limit", type=int, default=0)
    sub.add_parser("summary")
    args = parser.parse_args()

    if args.cmd == "download-ntpc":
        result = download_ntpc(force=args.force)
    elif args.cmd == "download-tycg":
        result = download_tycg(force=args.force)
    elif args.cmd == "download-tpe":
        result = download_tpe(force=args.force)
    elif args.cmd == "download-tcc":
        result = download_tcc(force=args.force)
    elif args.cmd == "download-kcg":
        result = download_kcg(force=args.force)
    elif args.cmd == "download-miaoli":
        result = download_miaoli(force=args.force)
    elif args.cmd == "import-ntpc":
        result = import_ntpc(set(args.district) if args.district else None, replace=args.replace)
    elif args.cmd == "import-tycg":
        result = import_tycg(set(args.district) if args.district else None, replace=args.replace)
    elif args.cmd == "import-tpe":
        result = import_tpe(set(args.district) if args.district else None, replace=args.replace)
    elif args.cmd == "import-tcc":
        result = import_tcc(set(args.district) if args.district else None, replace=args.replace)
    elif args.cmd == "import-kcg":
        result = import_kcg(set(args.district) if args.district else None, replace=args.replace)
    elif args.cmd == "import-miaoli":
        result = import_miaoli(set(args.district) if args.district else None, replace=args.replace)
    elif args.cmd == "geocode-master":
        result = geocode_master(city=args.city, district=args.district, limit=args.limit)
    else:
        result = summary()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
