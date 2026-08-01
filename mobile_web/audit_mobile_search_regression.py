#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression audit for mobile map search/person lookup merging."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import laoxiao_visit_map as app


REPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告")
HOUSEPRO_DB = app.HOUSEPRO_DB


def clean(value: Any) -> str:
    return app.clean(value)


def section_base(value: Any) -> str:
    return re.sub(r"\([^)]*\)", "", clean(value))


def asset_key(item: dict[str, Any], *, include_owner: bool = True, include_seq: bool = True) -> tuple[str, ...]:
    base = (
        clean(item.get("type")) or clean(item.get("asset_type")) or "土地",
        clean(item.get("city")),
        clean(item.get("district")),
        section_base(item.get("section")),
        clean(item.get("sub_section")),
        app.norm_land_no(clean(item.get("land_no"))),
    )
    parts: list[str] = list(base)
    if include_seq:
        parts.append(clean(item.get("seq")) or clean(item.get("register_seq")))
    if include_owner:
        parts.extend([
            clean(item.get("owner_id")) or clean(item.get("owner_id_masked")),
            clean(item.get("owner_name")),
            app.address_match_key(item.get("address")),
        ])
    return tuple(parts)


def count_bad_phones(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    bad: list[dict[str, str]] = []
    for item in items:
        phone = clean(item.get("phone"))
        if not phone:
            continue
        displayed = app.display_phone_text(phone)
        if not displayed or re.fullmatch(r"\d{3,5}-\d{3,5}", phone):
            bad.append({
                "owner_name": clean(item.get("owner_name")),
                "phone": phone,
                "land_no": clean(item.get("land_no")),
                "source": clean(item.get("source")),
            })
    return bad


def duplicate_count(items: list[dict[str, Any]], *, include_owner: bool = True, include_seq: bool = True) -> int:
    keys = [asset_key(item, include_owner=include_owner, include_seq=include_seq) for item in items]
    return sum(count - 1 for count in Counter(keys).values() if count > 1)


def raw_housepro_land_count(owner_name: str) -> int:
    if not HOUSEPRO_DB.exists():
        return 0
    with sqlite3.connect(str(HOUSEPRO_DB)) as con:
        return int(con.execute(
            """
            SELECT COUNT(*)
            FROM housepro_new_master27_official_indexed
            WHERE 所有權人=? AND 資料類型='土地'
            """,
            (owner_name,),
        ).fetchone()[0])


def raw_housepro_unique_land_count_by_id(owner_id: str) -> int:
    owner_id = clean(owner_id)
    if not (owner_id and HOUSEPRO_DB.exists()):
        return 0
    seen: set[tuple[str, str, str, str, str, str]] = set()
    with sqlite3.connect(str(HOUSEPRO_DB)) as con:
        con.row_factory = sqlite3.Row
        for row in con.execute(
            """
            SELECT 資料類型, 縣市, 地區, 地段, 小段, 地號
            FROM housepro_new_master27_official_indexed INDEXED BY idx_hp_official_indexed_id
            WHERE 統一編號=? AND 資料類型='土地'
            LIMIT 500
            """,
            (owner_id,),
        ):
            seen.add((
                clean(row["資料類型"]) or "土地",
                clean(row["縣市"]),
                clean(row["地區"]),
                section_base(row["地段"]),
                clean(row["小段"]),
                app.norm_land_no(row["地號"]),
            ))
    return len(seen)


def top_housepro_names(limit: int = 6) -> list[str]:
    if not HOUSEPRO_DB.exists():
        return []
    with sqlite3.connect(str(HOUSEPRO_DB)) as con:
        rows = con.execute(
            """
            SELECT 所有權人, COUNT(*) AS c
            FROM housepro_new_master27_official_indexed
            WHERE 資料類型='土地'
              AND 所有權人 <> ''
              AND 所有權人 NOT LIKE '%＊%'
              AND 所有權人 NOT LIKE '%*%'
            GROUP BY 所有權人
            HAVING c BETWEEN 5 AND 30
            ORDER BY c DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [clean(row[0]) for row in rows if clean(row[0])]


def choose_click_target(items: list[dict[str, Any]]) -> dict[str, Any]:
    for item in items:
        if clean(item.get("owner_name")) and clean(item.get("address")) and clean(item.get("source")).startswith("主清冊"):
            return item
    for item in items:
        if clean(item.get("owner_name")) and clean(item.get("address")):
            return item
    return items[0] if items else {}


def audit_name(name: str) -> dict[str, Any]:
    started = time.time()
    search = app.district_lookup(name, include_buildings=False, min_area_ping=0, limit=160)
    target = choose_click_target(search)
    detail = {}
    if target:
        target_owner_name = clean(target.get("matched_owner_name")) or clean(target.get("owner_name"))
        detail = app.person_detail(
            owner_id=clean(target.get("owner_id")),
            owner_name=target_owner_name,
            address=clean(target.get("address")),
            include_buildings=False,
            min_area_ping=0,
        )
    assets = list(detail.get("assets") or [])
    detail_owner_id = clean(detail.get("owner_id")) or clean(target.get("owner_id"))
    raw_unique_by_id = raw_housepro_unique_land_count_by_id(detail_owner_id)
    search_bad_phones = count_bad_phones(search)
    detail_bad_phones = count_bad_phones(assets)
    unresolved_drop = bool(raw_unique_by_id >= 3 and int(detail.get("asset_count") or 0) < raw_unique_by_id)
    raw_count = raw_housepro_land_count(name)
    issues: list[str] = []
    if search_bad_phones or detail_bad_phones:
        issues.append("電話欄仍疑似混入地號")
    if unresolved_drop:
        issues.append("點人後同人土地疑似掉筆數")
    if duplicate_count(search, include_owner=True, include_seq=True):
        issues.append("搜尋結果有完全重複")
    if duplicate_count(assets, include_owner=True, include_seq=True):
        issues.append("同人明細有完全重複")
    if raw_unique_by_id >= 8 and int(detail.get("asset_count") or 0) < raw_unique_by_id:
        issues.append("點人筆數少於同身分證 HousePro 唯一土地")
    return {
        "name": name,
        "seconds": round(time.time() - started, 3),
        "search_count": len(search),
        "raw_housepro_land_count": raw_count,
        "raw_housepro_unique_land_count_by_clicked_id": raw_unique_by_id,
        "clicked_source": clean(target.get("source")),
        "clicked_address": clean(target.get("address")),
        "clicked_owner_id_masked": clean(target.get("owner_id_masked")) or app.mask_id(target.get("owner_id")),
        "person_asset_count": int(detail.get("asset_count") or 0),
        "person_owner_id_masked": clean(detail.get("owner_id_masked")),
        "resolved_identity_source": clean((detail.get("resolved_identity") or {}).get("source")),
        "search_duplicate_exact": duplicate_count(search, include_owner=True, include_seq=True),
        "search_duplicate_land_owner_no_seq": duplicate_count(search, include_owner=True, include_seq=False),
        "detail_duplicate_exact": duplicate_count(assets, include_owner=True, include_seq=True),
        "bad_phone_count": len(search_bad_phones) + len(detail_bad_phones),
        "bad_phone_samples": (search_bad_phones + detail_bad_phones)[:5],
        "first_search_items": [
            {
                "source": clean(item.get("source")),
                "owner_name": clean(item.get("owner_name")),
                "matched_owner_name": clean(item.get("matched_owner_name")),
                "owner_id_masked": clean(item.get("owner_id_masked")) or app.mask_id(item.get("owner_id")),
                "location": "".join([
                    clean(item.get("city")),
                    clean(item.get("district")),
                    section_base(item.get("section")),
                    clean(item.get("sub_section")),
                    clean(item.get("land_no")),
                ]),
                "phone": clean(item.get("phone")),
                "area_ping": clean(item.get("area_ping")),
            }
            for item in search[:5]
        ],
        "issues": issues,
    }


def main() -> int:
    fixed_names = ["蕭正順", "林慕軒", "吳義深", "陳太郎", "蘇家和", "蘇銘立", "陳林麗嬌"]
    sample_names: list[str] = []
    # Keep this audit fast enough for regression use. Broad top-owner sampling needs
    # a prepared aggregate index because grouping the raw HousePro table is too slow.
    for name in fixed_names:
        if name and name not in sample_names:
            sample_names.append(name)

    results = []
    for name in sample_names:
        print(f"auditing {name}...", flush=True)
        results.append(audit_name(name))
    failures = [row for row in results if row["issues"]]
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = REPORT_DIR / f"手機地圖搜尋去重回歸抽樣_{now}.json"
    md_path = REPORT_DIR / f"手機地圖搜尋去重回歸抽樣_{now}.md"
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "sample_count": len(results),
        "issue_count": len(failures),
        "results": results,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 手機地圖搜尋去重回歸抽樣",
        "",
        f"- 產生時間：{payload['generated_at']}",
        f"- 抽樣姓名數：{len(results)}",
        f"- 有問題姓名數：{len(failures)}",
        "",
        "## 問題摘要",
    ]
    if failures:
        for row in failures:
            lines.append(
                f"- {row['name']}：{'; '.join(row['issues'])}；搜尋 {row['search_count']}、點人土地 {row['person_asset_count']}、HousePro同名土地 {row['raw_housepro_land_count']}、壞電話 {row['bad_phone_count']}、耗時 {row['seconds']} 秒"
            )
    else:
        lines.append("- 抽樣未發現去重、電話污染或點人掉筆數問題。")
    lines.extend(["", "## 抽樣明細"])
    for row in results:
        lines.append(
            f"- {row['name']}：搜尋 {row['search_count']}；點人土地 {row['person_asset_count']}；HousePro同名土地 {row['raw_housepro_land_count']}；點擊來源 {row['clicked_source'] or '無'}；resolved {row['resolved_identity_source'] or '無'}；耗時 {row['seconds']} 秒"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps({
        "ok": not failures,
        "sample_count": len(results),
        "issue_count": len(failures),
        "issues": [{"name": row["name"], "issues": row["issues"]} for row in failures[:12]],
        "json_path": str(json_path),
        "md_path": str(md_path),
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
