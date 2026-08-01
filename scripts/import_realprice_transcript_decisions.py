#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read completed realprice transcript decision workbooks.

Rows with 電傳決策=要調閱 become transcript request work orders. Rows marked
不調閱 are counted for the decision round but this tool does not modify
land_master or request transcripts.
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
DEFAULT_INPUT_DIR = Path("/Users/xiaomingyang/Desktop/人工資料處理區/處理完成AI處理區")
DEFAULT_OUT_DIR = PROJECT_ROOT / "reports" / "realprice_transcript_decisions"
PENDING_DECISION = "待判斷是否調閱電傳"
LATEST_NOTE_VALUES = {"已是最新資料", "人工另調電傳"}
MAX_REQUEST_REPRESENTATIVES_PER_LAND = 5
DECISION_KEY_HEADER = "決策唯一鍵"


REQUIRED_HEADERS = ["電傳決策", "所有權人"]
DECISION_SHEETS = ["人工作業", "實價備查命中", "隱匿地址", "信件退回"]


def _header_row(ws) -> list[str]:
    return [str(c.value or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1))]


def _technical_rows(wb) -> tuple[dict[int, dict[str, object]], dict[str, dict[str, object]]]:
    if "技術備查" not in wb.sheetnames:
        return {}, {}
    ws = wb["技術備查"]
    headers = _header_row(ws)
    if "人工作業列號" not in headers:
        return {}, {}
    line_idx = headers.index("人工作業列號")
    key_idx = headers.index(DECISION_KEY_HEADER) if DECISION_KEY_HEADER in headers else None
    rows: dict[int, dict[str, object]] = {}
    rows_by_key: dict[str, dict[str, object]] = {}
    for r in ws.iter_rows(min_row=2, values_only=True):
        item = {headers[i]: r[i] if i < len(r) else "" for i in range(len(headers))}
        raw_line = r[line_idx] if line_idx < len(r) else None
        try:
            line_no = int(raw_line)
        except (TypeError, ValueError):
            line_no = 0
        if line_no:
            rows[line_no] = item
        if key_idx is not None:
            raw_key = r[key_idx] if key_idx < len(r) else None
            key = str(raw_key or "").strip()
            if key:
                if key in rows_by_key:
                    raise ValueError(f"技術備查 決策唯一鍵重複，停止匯入: {key}")
                rows_by_key[key] = item
    return rows, rows_by_key


def _norm(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def _visible_matches_tech(item: dict[str, object], tech: dict[str, object]) -> bool:
    for key in ["縣市", "地區", "地段", "小段", "地號"]:
        if _norm(item.get(key)) != _norm(tech.get(key)):
            return False
    return True


def read_workbook(path: Path) -> list[dict[str, object]]:
    wb = load_workbook(path, data_only=True, read_only=True)
    if "人工作業" not in wb.sheetnames:
        raise ValueError(f"{path.name}: missing sheet 人工作業")
    tech_by_line, tech_by_key = _technical_rows(wb)
    rows: list[dict[str, object]] = []
    for sheet_name in DECISION_SHEETS:
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]
        headers = _header_row(ws)
        missing = [h for h in REQUIRED_HEADERS if h not in headers]
        if missing:
            if sheet_name == "人工作業":
                raise ValueError(f"{path.name}: missing headers {missing}")
            continue
        for row_no, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            item = {headers[i]: r[i] if i < len(r) else "" for i in range(len(headers))}
            decision = str(item.get("電傳決策") or "").strip()
            if not decision:
                continue
            item["人工作業列號"] = row_no
            item["_source_sheet"] = sheet_name
            if sheet_name == "人工作業":
                decision_key = str(item.get(DECISION_KEY_HEADER) or "").strip()
                if decision_key:
                    tech = tech_by_key.get(decision_key)
                    if tech is None:
                        raise ValueError(
                            f"{path.name}: 人工作業 row {row_no} 決策唯一鍵找不到技術備查對應，停止匯入: {decision_key}"
                        )
                else:
                    tech = tech_by_line.get(row_no, {})
                    if tech and not _visible_matches_tech(item, tech):
                        raise ValueError(
                            f"{path.name}: 人工作業 row {row_no} 可見地籍與技術備查列號不一致，"
                            "疑似排序/移動列後的舊格式檔；請改用含決策唯一鍵的新工作簿"
                        )
            else:
                tech = {}
            for key in [
                "主清冊ID", "實價ID", "實價唯一鍵", "比對鍵",
                "縣市", "地區", "地段", "小段", "地號",
                "代表登記次序", "同地號命中登記次序",
                "實價原始日期", "主清冊登記原始日期", "交易土地筆數",
                "同地號命中地主數", "同地號命中主清冊ID", "代表人判斷",
                "調閱代表人數", "調閱人數上限", "調閱防呆",
            ]:
                if key in tech and not item.get(key):
                    item[key] = tech[key]
            if "區域" not in item and item.get("地區"):
                item["區域"] = item.get("地區")
            if "主清冊流水號" not in item and item.get("主清冊ID"):
                item["主清冊流水號"] = item.get("主清冊ID")
            item["_source_file"] = str(path)
            rows.append(item)
    return rows


def normalize_decision(v: object) -> str:
    s = str(v or "").strip()
    if s in {"要調閱", "調閱", "需要調閱"}:
        return "要調閱"
    if s in {"不調閱", "不用調閱", "取消", "排除", "已是最新資料", "人工另調電傳"}:
        return "不調閱"
    if s == PENDING_DECISION:
        return ""
    return s


def collect(input_path: Path) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    paths: list[Path]
    if input_path.is_dir():
        paths = sorted(input_path.glob("*.xlsx"))
    else:
        paths = [input_path]
    request_rows: list[dict[str, object]] = []
    no_request_rows: list[dict[str, object]] = []
    for path in paths:
        if path.name.startswith("~$"):
            continue
        for row in read_workbook(path):
            decision = normalize_decision(row.get("電傳決策"))
            note = str(row.get("人工備註") or "").strip()
            if not decision and any(value in note for value in LATEST_NOTE_VALUES):
                decision = "不調閱"
            row["電傳決策"] = decision
            if decision == "要調閱":
                request_rows.append(row)
            elif decision == "不調閱":
                no_request_rows.append(row)
    return request_rows, no_request_rows


def _int_value(raw: object, default: int = 0) -> int:
    try:
        return int(float(str(raw or "").replace(",", "").strip()))
    except (TypeError, ValueError):
        return default


def validate_request_limits(request_rows: list[dict[str, object]]) -> None:
    by_land: dict[tuple[str, str, str, str, str], int] = {}
    for row in request_rows:
        land_key = (
            str(row.get("縣市") or "").strip(),
            str(row.get("地區") or row.get("區域") or "").strip(),
            str(row.get("地段") or "").strip(),
            str(row.get("小段") or "").strip(),
            str(row.get("地號") or "").strip(),
        )
        representatives = _int_value(row.get("調閱代表人數"), default=1)
        limit = _int_value(row.get("調閱人數上限"), default=MAX_REQUEST_REPRESENTATIVES_PER_LAND)
        if representatives > MAX_REQUEST_REPRESENTATIVES_PER_LAND or representatives > limit:
            raise ValueError(
                f"同地號調閱代表人數超過上限：{land_key} representatives={representatives} limit={limit}"
            )
        by_land[land_key] = by_land.get(land_key, 0) + representatives

    violations = [
        (land_key, count)
        for land_key, count in by_land.items()
        if count > MAX_REQUEST_REPRESENTATIVES_PER_LAND
    ]
    if violations:
        sample = "; ".join(f"{key}={count}" for key, count in violations[:10])
        raise ValueError(
            f"同地號累計調閱代表人數超過{MAX_REQUEST_REPRESENTATIVES_PER_LAND}人，停止產生工作單：{sample}"
        )


def norm_text(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip())


def norm_land_no(raw: object) -> str:
    s = str(raw or "").strip()
    s = s.replace("之", "-")
    s = re.sub(r"[^\d\-]", "", s)
    if not s:
        return ""
    m = re.match(r"^(\d+)-(\d+)$", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):04d}"
    m = re.match(r"^(\d+)$", s)
    if m:
        return f"{int(m.group(1)):04d}-0000"
    return s


def reg_seq_number(raw: object) -> int:
    digits = re.sub(r"\D", "", str(raw or ""))
    return int(digits) if digits else 0


def land_key_from_row(row: dict[str, object]) -> tuple[str, str, str, str, str]:
    return (
        str(row.get("縣市") or "").strip(),
        str(row.get("地區") or row.get("區域") or "").strip(),
        norm_text(row.get("地段")),
        norm_text(row.get("小段")),
        norm_land_no(row.get("地號")),
    )


def parse_trade_sort(raw: object) -> str:
    s = str(raw or "").strip()
    m = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", s)
    if m:
        return f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s


def latest_representatives_for_land(
    land_key: tuple[str, str, str, str, str],
    limit: int = MAX_REQUEST_REPRESENTATIVES_PER_LAND,
) -> list[dict[str, object]]:
    city, district, section, sub_section, land_no = land_key
    with sqlite3.connect(f"file:{LAND_DB}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            """
            SELECT id, city, district, section_raw, sub_section, land_no_raw,
                   normalized_section, normalized_land_no, owner_name, reg_seq,
                   reg_date, reg_reason, actual_owned_area, share_numer, share_denom,
                   source_file, transcript_query_time
            FROM land_master_active
            WHERE city = ?
              AND district = ?
              AND COALESCE(NULLIF(normalized_section, ''), section_raw, '') = ?
              AND COALESCE(NULLIF(normalized_land_no, ''), land_no_raw, '') = ?
            """,
            (city, district, section, land_no),
        )]
    if sub_section:
        scoped = [row for row in rows if norm_text(row.get("sub_section")) == sub_section]
        if scoped:
            rows = scoped
    if not rows:
        return []
    return sorted(
        rows,
        key=lambda row: (
            reg_seq_number(row.get("reg_seq")),
            str(row.get("reg_date") or ""),
            int(row.get("id") or 0),
        ),
        reverse=True,
    )[:limit]


def representative_summary(rows: list[dict[str, object]]) -> str:
    parts: list[str] = []
    for row in rows:
        seq = row.get("reg_seq") or "無次序"
        owner = row.get("owner_name") or "未命名"
        row_id = row.get("id") or ""
        parts.append(f"{seq}:{owner}#{row_id}")
    return "；".join(parts)


def aggregate_request_rows(request_rows: list[dict[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    by_land: dict[tuple[str, str, str, str, str], list[dict[str, object]]] = {}
    for row in request_rows:
        by_land.setdefault(land_key_from_row(row), []).append(row)

    aggregated: list[dict[str, object]] = []
    manual_review: list[dict[str, object]] = []
    for land_key, rows in by_land.items():
        rows = sorted(
            rows,
            key=lambda row: (
                parse_trade_sort(row.get("實價原始日期") or row.get("實價成交日期")),
                str(row.get("人工作業列號") or ""),
            ),
            reverse=True,
        )
        base = dict(rows[0])
        requested_count = len(rows)
        if requested_count > MAX_REQUEST_REPRESENTATIVES_PER_LAND:
            base["合併人工作業列數"] = requested_count
            base["合併人工作業列號"] = "、".join(str(row.get("人工作業列號") or "") for row in rows)
            base["調閱代表人數"] = requested_count
            base["調閱人數上限"] = MAX_REQUEST_REPRESENTATIVES_PER_LAND
            base["人工判定原因"] = (
                f"同地號原人工作業列數 {requested_count} 筆，超過一次調閱上限 "
                f"{MAX_REQUEST_REPRESENTATIVES_PER_LAND} 筆；需人工拆案"
            )
            manual_review.append(base)
            continue
        latest_rows = latest_representatives_for_land(land_key)
        selected_latest = latest_rows[:requested_count]
        selected_have_transcript_source = all(
            str(r.get("source_file") or "").strip() or str(r.get("transcript_query_time") or "").strip()
            for r in selected_latest
        )
        if (
            selected_latest
            and len(selected_latest) == requested_count
            and all(reg_seq_number(r.get("reg_seq")) > 0 for r in selected_latest)
            and selected_have_transcript_source
        ):
            base_common = dict(base)
            base_common["合併人工作業列數"] = requested_count
            base_common["合併人工作業列號"] = "、".join(str(row.get("人工作業列號") or "") for row in rows)
            base_common["合併實價日期"] = "、".join(
                dict.fromkeys(str(row.get("實價成交日期") or row.get("實價原始日期") or "") for row in rows)
            )
            base_common["調閱代表人數"] = 1
            base_common["調閱人數上限"] = MAX_REQUEST_REPRESENTATIVES_PER_LAND
            base_common["調閱選人規則"] = (
                "同地號原人工作業幾列，就補幾位最新登記次序；"
                "多人持分先用房地電傳估價次序核對，不調閱全部"
            )
            base_common["同地號最新次序候補"] = representative_summary(latest_rows)
            base_common["調閱防呆"] = (
                "補件數量等於原本同地號人工作業列數；若房地電傳估價顯示 SQL 沒有的更新次序，"
                "以估價清單為準，不可用較舊 SQL 次序代替"
            )
            for latest in selected_latest:
                item = dict(base_common)
                item["調閱主清冊ID"] = latest.get("id") or ""
                item["調閱登記次序"] = latest.get("reg_seq") or ""
                item["調閱所有權人"] = latest.get("owner_name") or ""
                item["調閱登記日期"] = latest.get("reg_date") or ""
                item["調閱登記原因"] = latest.get("reg_reason") or ""
                aggregated.append(item)
            continue
        else:
            base["調閱主清冊ID"] = base.get("主清冊ID") or ""
            base["調閱登記次序"] = base.get("代表登記次序") or base.get("登記次序") or ""
            base["調閱所有權人"] = base.get("所有權人") or ""
            base["調閱登記日期"] = base.get("登記日期") or ""
            base["調閱登記原因"] = base.get("登記原因") or ""
            base["調閱選人規則"] = "系統無法從 SQL 判定足夠的最新登記次序，不自動調閱"
            base["同地號最新次序候補"] = representative_summary(latest_rows)
            base["人工判定原因"] = (
                "找不到同地號 active 資料"
                if not latest_rows
                else "同地號 active 候補不足、缺登記次序或缺解析電傳來源；請用房地電傳估價次序核對"
            )
        base["合併人工作業列數"] = len(rows)
        base["合併人工作業列號"] = "、".join(str(row.get("人工作業列號") or "") for row in rows)
        base["合併實價日期"] = "、".join(
            dict.fromkeys(str(row.get("實價成交日期") or row.get("實價原始日期") or "") for row in rows)
        )
        base["調閱代表人數"] = 0
        base["調閱人數上限"] = MAX_REQUEST_REPRESENTATIVES_PER_LAND
        base["調閱防呆"] = "需人工先看房地電傳估價次序；不可用較舊 SQL 次序硬補"
        if base.get("人工判定原因"):
            manual_review.append(base)
        else:
            aggregated.append(base)
    return aggregated, manual_review


def write_csv(rows: list[dict[str, object]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "電傳決策", "人工備註", "縣市", "地區", "地段", "小段", "地號", "主清冊ID",
        "地籍", "所有權人", "身分證字號", "地主地址", "電話", "比對電話", "主清冊備註",
        "登記次序", "代表登記次序", "同地號命中登記次序",
        "調閱主清冊ID", "調閱登記次序", "調閱所有權人", "調閱登記日期", "調閱登記原因",
        "調閱選人規則", "同地號最新次序候補", "合併人工作業列數", "合併人工作業列號", "合併實價日期",
        "登記日期", "登記原因", "實價成交日期", "實價原始日期", "實價總價(萬)",
        "實價單價(元/㎡)", "交易標的", "同地號命中地主數", "同地號命中主清冊ID", "代表人判斷",
        "調閱代表人數", "調閱人數上限", "調閱防呆", "人工判定原因",
        "電傳證據狀態", "主清冊電傳來源", "_source_file",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import realprice transcript decisions")
    parser.add_argument("input", nargs="?", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    requests, no_requests = collect(args.input)
    request_workorders, manual_review = aggregate_request_rows(requests)
    validate_request_limits(request_workorders)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    request_csv = args.out_dir / f"realprice_transcript_requests_{stamp}.csv"
    manual_review_csv = args.out_dir / f"realprice_transcript_manual_review_{stamp}.csv"
    no_request_csv = args.out_dir / f"realprice_transcript_no_request_{stamp}.csv"
    write_csv(request_workorders, request_csv)
    write_csv(manual_review, manual_review_csv)
    write_csv(no_requests, no_request_csv)
    print("Realprice transcript decisions")
    print(f"input={args.input}")
    print(f"要調閱={len(request_workorders):,} land requests from {len(requests):,} decided rows -> {request_csv}")
    print(f"系統無法判定，轉人工={len(manual_review):,} -> {manual_review_csv}")
    print(f"不調閱={len(no_requests):,} -> {no_request_csv}")
    print("dry-run only: no foundi request, no SQLite write")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
