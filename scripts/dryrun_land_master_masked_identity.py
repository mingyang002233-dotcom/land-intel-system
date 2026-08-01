#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dry-run identity candidates from land_master masked owner IDs.

This reads Layer 1 land_master.db and Layer 2 housepro_active_v2.db in read-only
mode. It never writes land_master. The goal is to test whether compact masks
such as H2209 (H220*****9) can produce useful HousePro candidates.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAND_MASTER_DB = PROJECT_ROOT / "data" / "database" / "land_master.db"
HOUSEPRO_DB = PROJECT_ROOT / "database" / "housepro_active_v2.db"
DEFAULT_WORKORDER_DIR = PROJECT_ROOT / "reports" / "identity_workorders"
HUMAN_OUTPUT_DIR = Path.home() / "Desktop" / "excel土地資料維護" / "output"

COMPACT_LAND_MASTER_MASK = re.compile(r"^[A-Z]\d{4}$")
FULL_ROC_ID = re.compile(r"^[A-Z]\d{9}$")
INVALID_OWNER_WORDS = ("公司", "股份", "法人", "公業", "管理", "委員會", "銀行", "寺", "廟")
OFFICIAL_STATUS_OPTIONS = ["未查", "確認本人", "官方排除", "多人不確定", "查無資料", "暫不處理"]
PHONE_STATUS_OPTIONS = ["未撥", "電話正確", "電話錯誤", "未接", "停用空號", "總機/公司", "改查親屬"]
NEXT_ACTION_OPTIONS = ["待官方驗證", "待電話確認", "待親屬追查", "可回填候選", "排除", "暫不處理"]


def connect_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit(f"[ERROR] DB not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_name(value: str | None) -> str:
    return re.sub(r"\s+", "", value or "").replace("＊", "*").replace("○", "*")


def surname(value: str | None) -> str:
    text = normalize_name(value).replace("*", "")
    if text.endswith("先生") or text.endswith("小姐"):
        return text[:1]
    return text[:1]


def mask_to_like(mask: str) -> str:
    text = (mask or "").strip().upper()
    if COMPACT_LAND_MASTER_MASK.match(text):
        return f"{text[:4]}_____{text[-1]}"
    if re.match(r"^[A-Z]\d{3}\*{5}\d$", text):
        return text.replace("*", "_")
    raise ValueError(f"unsupported land_master mask: {mask}")


def display_id(value: str | None) -> str:
    text = (value or "").strip()
    if FULL_ROC_ID.match(text):
        return f"{text[:4]}***{text[-2:]}"
    return text or "-"


def address_tokens(value: str | None) -> list[str]:
    text = re.sub(r"\s+", "", value or "")
    tokens = re.findall(
        r"(?:..市|..縣|..區|..鄉|..鎮|[^0-9]{1,8}[里村]|[^0-9]{1,8}[路街段巷弄])",
        text,
    )
    return [token for token in tokens if len(token) >= 2]


def road_tokens(value: str | None) -> list[str]:
    text = re.sub(r"\s+", "", value or "")
    tokens = re.findall(r"(?:..市..區[^0-9]{1,8}[路街]|..縣..鄉[^0-9]{1,8}[路街]|..縣..鎮[^0-9]{1,8}[路街]|[^0-9]{2,8}[路街])", text)
    clean = []
    for token in tokens:
        if token not in clean:
            clean.append(token)
    return clean


def address_score(master_address: str | None, contacts: list[sqlite3.Row]) -> tuple[int, str]:
    master = re.sub(r"\s+", "", master_address or "")
    if not master:
        return 0, "-"
    tokens = address_tokens(master)
    best_score = 0
    best_addr = "-"
    for row in contacts:
        if row["kind"] != "address":
            continue
        addr = re.sub(r"\s+", "", row["value"] or "")
        if not addr:
            continue
        score = 0
        if addr == master:
            score = 40
        elif addr in master or master in addr:
            score = 35
        else:
            hits = sum(1 for token in tokens if token in addr)
            if hits >= 4:
                score = 30
            elif hits == 3:
                score = 22
            elif hits == 2:
                score = 14
        if score > best_score:
            best_score = score
            best_addr = row["value"]
    return best_score, best_addr


def fetch_contacts(conn: sqlite3.Connection, id_nos: list[str]) -> dict[str, list[sqlite3.Row]]:
    if not id_nos:
        return {}
    ph = ",".join(["?"] * len(id_nos))
    rows = conn.execute(
        f"""
        SELECT id_no, kind, value, quality_note
        FROM active_contact_methods
        WHERE id_no IN ({ph})
        ORDER BY id_no,
            CASE kind WHEN 'mobile' THEN 1 WHEN 'phone' THEN 2 WHEN 'address' THEN 3 ELSE 9 END,
            value
        """,
        tuple(id_nos),
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = (row["id_no"], row["kind"], row["value"])
        if key in seen:
            continue
        seen.add(key)
        grouped[row["id_no"]].append(row)
    return grouped


def same_surname(owner_name: str | None, candidate_name: str | None) -> bool:
    s = surname(owner_name)
    return bool(s and normalize_name(candidate_name).startswith(s))


def candidate_score(master: sqlite3.Row, candidate: sqlite3.Row, contacts: list[sqlite3.Row]) -> tuple[int, str]:
    score = 35
    reasons = ["mask"]
    if same_surname(master["owner_name"], candidate["name"]):
        score += 20
        reasons.append("surname")
    addr_score, addr = address_score(master["address"], contacts)
    score += addr_score
    if addr_score:
        reasons.append(f"addr:{addr_score}")
    if any(row["kind"] == "mobile" for row in contacts):
        score += 5
        reasons.append("mobile")
    elif any(row["kind"] == "phone" for row in contacts):
        score += 3
        reasons.append("phone")
    if FULL_ROC_ID.match((master["owner_id_full"] or "").strip().upper()):
        if master["owner_id_full"].strip().upper() == candidate["id_no"]:
            score += 40
            reasons.append("full_id_exact")
        else:
            score -= 30
            reasons.append("full_id_conflict")
    return min(score, 100), ",".join(reasons)


def land_master_rows(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    where = [
        "owner_id_masked GLOB '[A-Z][0-9][0-9][0-9][0-9]'",
        "owner_name IS NOT NULL",
        "owner_name <> ''",
    ]
    params: list[object] = []
    for word in INVALID_OWNER_WORDS:
        where.append("owner_name NOT LIKE ?")
        params.append(f"%{word}%")
    if args.land_master_id:
        where.append("id = ?")
        params.append(args.land_master_id)
    if args.owner_name:
        where.append("owner_name = ?")
        params.append(args.owner_name)
    order = "ORDER BY RANDOM()" if args.random else "ORDER BY id"
    params.append(args.limit)
    return conn.execute(
        f"""
        SELECT id, city, district, section_raw, land_no_raw, owner_name,
               owner_id_masked, owner_id_full, address, phone
        FROM land_master
        WHERE {' AND '.join(where)}
        {order}
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()


def housepro_candidates(
    conn: sqlite3.Connection,
    master: sqlite3.Row,
    candidate_limit: int,
) -> list[tuple[int, str, sqlite3.Row, list[sqlite3.Row], int, str]]:
    pattern = mask_to_like(master["owner_id_masked"])
    s = surname(master["owner_name"])
    if not s:
        return []
    rows = conn.execute(
        """
        SELECT *
        FROM active_people
        WHERE id_no LIKE ?
          AND name_norm LIKE ?
          AND name_norm NOT IN ('', '(空白)', '空白', '無', '未知')
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT ?
        """,
        (pattern, f"{s}%", candidate_limit),
    ).fetchall()
    contacts = fetch_contacts(conn, [row["id_no"] for row in rows])
    scored = []
    for row in rows:
        crows = contacts.get(row["id_no"], [])
        score, reason = candidate_score(master, row, crows)
        addr_score_value, addr = address_score(master["address"], crows)
        scored.append((score, reason, row, crows, addr_score_value, addr))
    scored.sort(key=lambda item: (-item[0], item[2]["best_source_tier"], item[2]["person_key"]))
    return scored


def name_address_mask_conflicts(
    conn: sqlite3.Connection,
    master: sqlite3.Row,
    pattern: str,
    limit: int = 5,
) -> list[tuple[int, sqlite3.Row, list[sqlite3.Row], str]]:
    name = normalize_name(master["owner_name"])
    if not name or name.endswith("先生") or name.endswith("小姐"):
        return []
    rows = conn.execute(
        """
        SELECT *
        FROM active_people
        WHERE name_norm = ?
          AND id_no NOT LIKE ?
        ORDER BY best_source_tier, source_count DESC, person_key
        LIMIT ?
        """,
        (name, pattern, limit * 5),
    ).fetchall()
    contacts = fetch_contacts(conn, [row["id_no"] for row in rows])
    matches = []
    for row in rows:
        crows = contacts.get(row["id_no"], [])
        score, addr = address_score(master["address"], crows)
        if score >= 14:
            matches.append((score, row, crows, addr))
    matches.sort(key=lambda item: (-item[0], item[1]["best_source_tier"], item[1]["person_key"]))
    return matches[:limit]


def family_address_matches(
    conn: sqlite3.Connection,
    master: sqlite3.Row,
    id_no: str,
    limit: int = 6,
) -> list[tuple[int, str, str, str, str]]:
    rel_rows = conn.execute(
        """
        SELECT related_id_no AS rel_id, related_name AS rel_name, relation_type
        FROM active_relationship_edges
        WHERE person_id_no = ?
          AND related_id_no IS NOT NULL
          AND related_id_no <> ''
        UNION
        SELECT person_id_no AS rel_id, p.name AS rel_name, relation_type
        FROM active_relationship_edges e
        LEFT JOIN active_people p ON p.id_no = e.person_id_no
        WHERE related_id_no = ?
          AND person_id_no IS NOT NULL
          AND person_id_no <> ''
        LIMIT 80
        """,
        (id_no, id_no),
    ).fetchall()
    rel_ids = sorted({row["rel_id"] for row in rel_rows if row["rel_id"] and row["rel_id"] != id_no})
    contact_map = fetch_contacts(conn, rel_ids)
    people = {}
    if rel_ids:
        ph = ",".join(["?"] * len(rel_ids))
        people = {
            row["id_no"]: row["name"]
            for row in conn.execute(f"SELECT id_no, name FROM active_people WHERE id_no IN ({ph})", tuple(rel_ids))
        }
    rel_meta = {row["rel_id"]: (row["rel_name"] or people.get(row["rel_id"], ""), row["relation_type"] or "") for row in rel_rows}
    matches = []
    for rel_id in rel_ids:
        score, addr = address_score(master["address"], contact_map.get(rel_id, []))
        if score < 14:
            continue
        rel_name, rel_type = rel_meta.get(rel_id, ("", ""))
        matches.append((score, rel_name or people.get(rel_id, ""), rel_id, rel_type, addr))
    matches.sort(key=lambda item: (-item[0], item[1], item[2]))
    return matches[:limit]


def land_master_address_support(
    conn: sqlite3.Connection,
    candidate_contacts: list[sqlite3.Row],
    master_id: int,
    limit: int = 5,
) -> list[sqlite3.Row]:
    addresses = [row["value"] for row in candidate_contacts if row["kind"] == "address"]
    if not addresses:
        return []
    seen_ids: set[int] = set()
    support: list[sqlite3.Row] = []
    for address in addresses:
        rows = conn.execute(
            """
            SELECT id, owner_name, owner_id_masked, owner_id_full, city, district,
                   section_raw, land_no_raw, address, '完全同址' AS match_note
            FROM land_master
            WHERE id <> ?
              AND address = ?
            LIMIT ?
            """,
            (master_id, address, limit),
        ).fetchall()
        for row in rows:
            if row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                support.append(row)
        if len(support) >= limit:
            break
        for token in road_tokens(address):
            rows = conn.execute(
                """
                SELECT id, owner_name, owner_id_masked, owner_id_full, city, district,
                       section_raw, land_no_raw, address, ? AS match_note
                FROM land_master
                WHERE id <> ?
                  AND address LIKE ?
                ORDER BY id
                LIMIT ?
                """,
                (f"同路街：{token}", master_id, f"%{token}%", limit),
            ).fetchall()
            for row in rows:
                if row["id"] in seen_ids:
                    continue
                seen_ids.add(row["id"])
                support.append(row)
                if len(support) >= limit:
                    break
            if len(support) >= limit:
                break
        if len(support) >= limit:
            break
    return support[:limit]


def contact_summary(rows: list[sqlite3.Row]) -> str:
    values = []
    labels = {"mobile": "手機", "phone": "電話", "address": "地址"}
    for kind in ("mobile", "phone", "address"):
        vals = [row["value"] for row in rows if row["kind"] == kind]
        if vals:
            values.append(f"{labels[kind]}：{'、'.join(vals[:2])}")
    return " | ".join(values) if values else "-"


def contact_values(rows: list[sqlite3.Row], kind: str) -> str:
    vals = [row["value"] for row in rows if row["kind"] == kind]
    return "、".join(vals[:3])


def candidate_status(score: int, top_score: int, top_count: int, candidate_count: int) -> str:
    if candidate_count == 0:
        return "no_match"
    if score == top_score and top_count == 1 and score >= 90:
        return "high_unique_verify"
    if score == top_score and top_count == 1 and score >= 70:
        return "medium_top_verify"
    if top_count > 1:
        return "ambiguous_same_score"
    return "candidate"


def reason_label(reason: str) -> str:
    labels = {
        "mask": "遮罩符合",
        "surname": "姓氏符合",
        "mobile": "有手機",
        "phone": "有電話",
        "full_id_exact": "完整身分證一致",
        "full_id_conflict": "完整身分證不一致",
    }
    parts = []
    for token in reason.split(","):
        if token.startswith("addr:"):
            parts.append(f"地址相似 {token.split(':', 1)[1]} 分")
        else:
            parts.append(labels.get(token, token))
    return "、".join(parts)


def status_label(status: str) -> str:
    labels = {
        "high_unique_verify": "優先查：高分唯一候選",
        "medium_top_verify": "優先查：最高分候選",
        "ambiguous_same_score": "多筆同分：不可先猜",
        "candidate": "一般候選",
        "no_match": "查無候選",
    }
    return labels.get(status, status)


def official_query_hint(master: sqlite3.Row, candidate_id: str) -> str:
    land = " ".join(
        part
        for part in [
            master["city"] or "",
            master["district"] or "",
            master["section_raw"] or "",
            master["land_no_raw"] or "",
        ]
        if part
    )
    return f"土增稅試算驗證：{candidate_id} + {land}".strip()


def write_xlsx(csv_rows: list[dict[str, object]], fieldnames: list[str], xlsx_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "人工作業"
    ws["A1"] = "主清冊遮罩身份人工驗證工作單"
    ws["A1"].font = Font(size=16, bold=True)
    ws["A2"] = "操作順序：先用土地條件 + 候選身分證做官方驗證，再填下拉狀態、電話確認與下一步處理。"
    ws["A2"].alignment = Alignment(wrap_text=True)
    header_row = 4
    for col_idx, field in enumerate(fieldnames, 1):
        ws.cell(row=header_row, column=col_idx, value=field)

    for row_idx, row in enumerate(csv_rows, header_row + 1):
        for col_idx, field in enumerate(fieldnames, 1):
            ws.cell(row=row_idx, column=col_idx, value=row.get(field, ""))

    header_fill = PatternFill("solid", fgColor="D9EAF7")
    for cell in ws[header_row]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row in ws.iter_rows(min_row=header_row + 1):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    widths = {
        "A": 10, "B": 12, "C": 12, "D": 14, "E": 14,
        "F": 10, "G": 10, "H": 12, "I": 14, "J": 30,
        "K": 10, "L": 18, "M": 10, "N": 28, "O": 12,
        "P": 14, "Q": 10, "R": 12, "S": 24, "T": 18,
        "U": 20, "V": 30, "W": 35, "X": 35, "Y": 30,
        "Z": 16, "AA": 16, "AB": 16, "AC": 24, "AD": 24,
    }
    for col, width in widths.items():
        ws.column_dimensions[col].width = width
    last_row = max(header_row + 1, header_row + len(csv_rows))
    ws.freeze_panes = f"A{header_row + 1}"
    ws.auto_filter.ref = f"A{header_row}:AD{last_row}"

    def add_list_validation(col_name: str, options: list[str]) -> None:
        if col_name not in fieldnames:
            return
        col_idx = fieldnames.index(col_name) + 1
        col_letter = ws.cell(row=header_row, column=col_idx).column_letter
        formula = '"' + ",".join(options) + '"'
        dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"{col_letter}{header_row + 1}:{col_letter}5000")

    add_list_validation("土增稅試算驗證", OFFICIAL_STATUS_OPTIONS)
    add_list_validation("官方身分證驗證", OFFICIAL_STATUS_OPTIONS)
    add_list_validation("電話人工確認", PHONE_STATUS_OPTIONS)
    add_list_validation("下一步處理", NEXT_ACTION_OPTIONS)

    raw = wb.create_sheet("原始資料")
    raw.append(fieldnames)
    for row in csv_rows:
        raw.append([row.get(field, "") for field in fieldnames])
    for cell in raw[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="666666")
    raw.freeze_panes = "A2"
    raw.auto_filter.ref = raw.dimensions

    wb.save(xlsx_path)


def copy_to_human_output(path: Path, label: str) -> Path:
    HUMAN_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    dest = HUMAN_OUTPUT_DIR / f"{label}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    if path.resolve() != dest.resolve():
        shutil.copy2(path, dest)
    return dest


def write_workorders(csv_rows: list[dict[str, object]], md_blocks: list[str], out_dir: Path) -> tuple[Path, Path, Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = out_dir / f"masked_identity_workorder_{stamp}.csv"
    md_path = out_dir / f"masked_identity_workorder_{stamp}.md"
    xlsx_path = out_dir / f"masked_identity_workorder_{stamp}.xlsx"

    fieldnames = [
        "主清冊ID",
        "地主名稱",
        "遮罩統編",
        "遮罩解讀",
        "主清冊原始完整欄",
        "土地縣市",
        "土地區域",
        "地段",
        "地號",
        "主清冊地址",
        "候選順位",
        "人工狀態",
        "候選分數",
        "判斷原因",
        "候選姓名",
        "候選身分證",
        "候選等級",
        "地址相似分",
        "相似地址",
        "候選手機",
        "候選電話",
        "候選地址",
        "親屬地址線索",
        "候選地址反查主清冊",
        "土增稅試算查詢內容",
        "土增稅試算驗證",
        "電話人工確認",
        "確認電話",
        "下一步處理",
        "人工備註",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in csv_rows:
            writer.writerow(row)

    md_path.write_text(
        "\n".join(
            [
                "# 主清冊遮罩身份人工驗證工作單",
                "",
                f"- 產生時間：{stamp}",
                "- 用途：把主清冊遮罩統編轉成小白機候選，方便人工到土增稅試算逐筆驗證。",
                "- 安全規則：只讀產生，不寫回主清冊。",
                "- Excel 版有下拉選單：土增稅試算驗證、電話人工確認、下一步處理。",
                "",
                *md_blocks,
            ]
        ),
        encoding="utf-8",
    )
    write_xlsx(csv_rows, fieldnames, xlsx_path)
    human_xlsx_path = copy_to_human_output(xlsx_path, "遮罩身份人工驗證工作單")
    return csv_path, md_path, xlsx_path, human_xlsx_path


def run(args: argparse.Namespace) -> str:
    with connect_ro(LAND_MASTER_DB) as lm, connect_ro(HOUSEPRO_DB) as hp:
        rows = land_master_rows(lm, args)
        lines = [
            "主清冊遮罩身份候選 dry-run",
            "=" * 34,
            f"樣本數：{len(rows)}；每筆候選上限：{args.candidate_limit}",
            "規則：主清冊 H2209 = 電傳 H220*****9 = LIKE H220_____9",
            "安全：只讀 Layer 1/2，不寫回主清冊。",
            "",
        ]
        totals = {"unique_high": 0, "ambiguous": 0, "no_match": 0, "full_conflict": 0}
        csv_rows: list[dict[str, object]] = []
        md_blocks: list[str] = []
        for master in rows:
            candidates = housepro_candidates(hp, master, args.candidate_limit)
            pattern = mask_to_like(master["owner_id_masked"])
            conflict_matches = name_address_mask_conflicts(hp, master, pattern)
            md_blocks.extend(
                [
                    f"## {master['owner_name']}（主清冊 #{master['id']}）",
                    "",
                    "### 要拿去土增稅試算查的土地",
                    "",
                    f"- 縣市區域：{master['city'] or ''}{master['district'] or ''}",
                    f"- 地段地號：{master['section_raw'] or ''} {master['land_no_raw'] or ''}",
                    f"- 主清冊地址：{master['address'] or '-'}",
                    f"- 遮罩統編：`{master['owner_id_masked']}`，解讀為 `{pattern}`",
                    "",
                ]
            )
            lines.append(
                f"LM#{master['id']} {master['owner_name']} mask:{master['owner_id_masked']} "
                f"like:{pattern} full:{display_id(master['owner_id_full'])} "
                f"{master['city'] or ''}{master['district'] or ''} {master['section_raw'] or ''} {master['land_no_raw'] or ''}"
            )
            lines.append(f"  地址:{master['address'] or '-'}")
            if not candidates:
                totals["no_match"] += 1
                lines.append("  候選：0")
                md_blocks.extend(["### 小白機候選", "", "查無候選。", ""])
                continue
            if conflict_matches:
                lines.append("  ⚠ 同名同址但遮罩不符：可能主清冊姓名/遮罩串位")
                md_blocks.extend(
                    [
                        "### 需要先釐清的疑點",
                        "",
                        "小白機有同名且地址高度相符的人，但身分證不符合主清冊遮罩。這通常代表主清冊姓名、遮罩或來源列可能串位，需先人工確認。",
                        "",
                    ]
                )
                for score_value, conflict, conflict_contacts, conflict_addr in conflict_matches:
                    lines.append(
                        f"  - {conflict['name']} {display_id(conflict['id_no'])} "
                        f"addr_match:{score_value} {conflict_addr}"
                    )
                    md_blocks.extend(
                        [
                            f"- 疑點候選：{conflict['name']} `{conflict['id_no']}`",
                            f"  - 地址線索：{score_value} 分，{conflict_addr}",
                            f"  - 聯絡線索：{contact_summary(conflict_contacts)}",
                        ]
                    )
                md_blocks.append("")
            top_score = candidates[0][0]
            top_count = sum(1 for item in candidates if item[0] == top_score)
            if top_score >= 90 and top_count == 1:
                totals["unique_high"] += 1
            elif len(candidates) > 1:
                totals["ambiguous"] += 1
            if any("full_id_conflict" in item[1] for item in candidates):
                totals["full_conflict"] += 1
            lines.append(f"  候選：{len(candidates)}；最高分:{top_score}；同分:{top_count}")
            md_blocks.extend(
                [
                    "### 小白機候選",
                    "",
                    f"- 候選數：{len(candidates)}",
                    f"- 最高分：{top_score}",
                    f"- 最高同分：{top_count}",
                    "",
                ]
            )
            for rank, (score, reason, cand, contacts, addr_score_value, addr) in enumerate(
                candidates[: args.show_candidates],
                1,
            ):
                status = candidate_status(score, top_score, top_count, len(candidates))
                family_matches = family_address_matches(hp, master, cand["id_no"])
                family_text = "；".join(
                    f"{name or rel_id} {display_id(rel_id)} {rel_type} 地址{match_score}:{match_addr}"
                    for match_score, name, rel_id, rel_type, match_addr in family_matches
                )
                master_support_rows = land_master_address_support(lm, contacts, master["id"])
                master_support_text = "；".join(
                    f"#{row['id']} {row['owner_name']} {row['owner_id_masked'] or row['owner_id_full'] or '-'} "
                    f"{row['section_raw'] or ''} {row['land_no_raw'] or ''}（{row['match_note']}）"
                    for row in master_support_rows
                )
                lines.append(
                    f"  - score:{score} {cand['name']} {display_id(cand['id_no'])} "
                    f"tier:{cand['best_source_tier']} reason:{reason}"
                )
                lines.append(f"    addr_match:{addr_score_value} {addr}｜{contact_summary(contacts)}")
                if family_matches:
                    lines.append(f"    親屬地址線索：{family_text}")
                if master_support_rows:
                    lines.append(f"    候選地址反查主清冊：{master_support_text}")
                hint = official_query_hint(master, cand["id_no"])
                md_blocks.extend(
                    [
                        f"{rank}. {status_label(status)}",
                        f"   - 候選：{cand['name']} `{cand['id_no']}`",
                        f"   - 分數：{score}（{reason_label(reason)}）",
                        f"   - 地址線索：{addr_score_value} 分，{addr}",
                        f"   - 親屬/家戶地址線索：{family_text or '未命中'}",
                        f"   - 候選地址反查主清冊：{master_support_text or '未命中'}",
                        f"   - 聯絡線索：{contact_summary(contacts)}",
                        f"   - 土增稅試算：`{cand['id_no']}` + `{master['city'] or ''}{master['district'] or ''} {master['section_raw'] or ''} {master['land_no_raw'] or ''}`",
                        "   - 人工結果：＿＿＿＿",
                    ]
                )
                csv_rows.append(
                    {
                        "主清冊ID": master["id"],
                        "地主名稱": master["owner_name"],
                        "遮罩統編": master["owner_id_masked"],
                        "遮罩解讀": pattern,
                        "主清冊原始完整欄": master["owner_id_full"] or "",
                        "土地縣市": master["city"] or "",
                        "土地區域": master["district"] or "",
                        "地段": master["section_raw"] or "",
                        "地號": master["land_no_raw"] or "",
                        "主清冊地址": master["address"] or "",
                        "候選順位": rank,
                        "人工狀態": status_label(status),
                        "候選分數": score,
                        "判斷原因": reason_label(reason),
                        "候選姓名": cand["name"],
                        "候選身分證": cand["id_no"],
                        "候選等級": cand["best_source_tier"],
                        "地址相似分": addr_score_value,
                        "相似地址": addr if addr != "-" else "",
                        "候選手機": contact_values(contacts, "mobile"),
                        "候選電話": contact_values(contacts, "phone"),
                        "候選地址": contact_values(contacts, "address"),
                        "親屬地址線索": family_text,
                        "候選地址反查主清冊": master_support_text,
                        "土增稅試算查詢內容": hint,
                        "土增稅試算驗證": "未查",
                        "電話人工確認": "未撥",
                        "確認電話": "",
                        "下一步處理": "待土增稅試算驗證",
                        "人工備註": "",
                    }
                )
            lines.append("")
            md_blocks.append("")
        lines.extend(
            [
                "摘要：",
                f"- unique_high: {totals['unique_high']}",
                f"- ambiguous: {totals['ambiguous']}",
                f"- no_match: {totals['no_match']}",
                f"- full_conflict: {totals['full_conflict']}",
            ]
        )
        if args.write_workorder:
            csv_path, md_path, xlsx_path, human_xlsx_path = write_workorders(csv_rows, md_blocks, Path(args.workorder_dir))
            lines.extend(
                [
                    "",
                    "工作單輸出：",
                    f"- 人工作業 XLSX: {human_xlsx_path}",
                    f"- 專案備份 XLSX: {xlsx_path}",
                    f"- CSV: {csv_path}",
                    f"- MD: {md_path}",
                ]
            )
        return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dry-run land_master masked identity candidates")
    parser.add_argument("--limit", type=int, default=20, help="主清冊樣本數")
    parser.add_argument("--candidate-limit", type=int, default=20, help="每筆 HousePro 候選查詢上限")
    parser.add_argument("--show-candidates", type=int, default=5, help="每筆顯示前幾名候選")
    parser.add_argument("--random", action="store_true", help="隨機抽樣")
    parser.add_argument("--land-master-id", type=int, help="指定 land_master.id")
    parser.add_argument("--owner-name", help="指定 owner_name")
    parser.add_argument("--write-workorder", action="store_true", help="輸出 XLSX/CSV/Markdown 人工驗證工作單")
    parser.add_argument("--workorder-dir", default=str(DEFAULT_WORKORDER_DIR), help="工作單輸出資料夾")
    return parser.parse_args()


def main() -> None:
    print(run(parse_args()))


if __name__ == "__main__":
    main()
