#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end validation for the private 老蕭 mobile visit map."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

import laoxiao_visit_map as app


REPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告")
BASE_URL = "http://127.0.0.1:8787"
TIMEOUT = 12


@dataclass
class Case:
    name: str
    ok: bool
    seconds: float
    detail: dict[str, Any]
    error: str = ""


def timed(name: str, fn) -> Case:
    start = time.time()
    try:
        detail = fn()
        seconds = round(time.time() - start, 3)
        return Case(name=name, ok=bool(detail.pop("_ok", True)), seconds=seconds, detail=detail)
    except Exception as exc:  # noqa: BLE001
        return Case(name=name, ok=False, seconds=round(time.time() - start, 3), detail={}, error=str(exc))


def assert_true(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)


def cache_con(readonly: bool = True) -> sqlite3.Connection:
    return app._connect(app.CACHE_DB, readonly=readonly)


def coordinate_point_count() -> int:
    with app._connect(app.CACHE_DB) as con:
        return int(con.execute("SELECT COUNT(*) FROM mobile_visit_points WHERE point_type='landlord'").fetchone()[0])


def pick_sample_point(where: str = "asset_count>1") -> sqlite3.Row:
    with cache_con() as con:
        row = con.execute(
            f"""
            SELECT *
            FROM mobile_visit_points
            WHERE point_type='landlord' AND {where}
            ORDER BY max_area_ping DESC, asset_count DESC
            LIMIT 1
            """
        ).fetchone()
    assert_true(row is not None, f"no sample point for {where}")
    return row


def pick_sample_owner() -> sqlite3.Row:
    with cache_con() as con:
        row = con.execute(
            """
            SELECT owner_name, owner_id, address
            FROM mobile_visit_address_assets
            WHERE LENGTH(owner_id)>=8
              AND owner_id NOT LIKE '%*%'
              AND owner_id NOT LIKE '%＊%'
            ORDER BY source_label, source_ref
            LIMIT 1
            """
        ).fetchone()
    assert_true(row is not None, "no sample full-id owner")
    return row


def login_session() -> requests.Session:
    password = app.PASSWORD_FILE.read_text(encoding="utf-8").strip()
    session = requests.Session()
    r = session.get(f"{BASE_URL}/login", timeout=TIMEOUT)
    assert_true(r.status_code == 200 and "password" in r.text, "login page failed")
    r = session.post(f"{BASE_URL}/login", data={"password": password}, allow_redirects=False, timeout=TIMEOUT)
    assert_true(r.status_code in (302, 303), f"login post failed: {r.status_code}")
    return session


def http_get(session: requests.Session, path: str, params: dict[str, Any] | None = None) -> requests.Response:
    url = f"{BASE_URL}{path}"
    r = session.get(url, params=params, timeout=TIMEOUT)
    assert_true(r.status_code == 200, f"{path} returned {r.status_code}: {r.text[:120]}")
    return r


def validate_visit_note(session: requests.Session) -> dict[str, Any]:
    payload = {
        "point_id": "validation_visit_point",
        "owner_name": "驗收地主",
        "owner_id": "",
        "address": "驗收地址",
        "city": "驗收市",
        "district": "驗收區",
        "section": "",
        "sub_section": "",
        "land_no": "",
        "status": "",
        "note": "驗收拜訪備註，測試後刪除",
        "next_action_at": "",
        "mark_visited": False,
    }
    r = session.post(f"{BASE_URL}/api/visit-note", json=payload, timeout=TIMEOUT)
    assert_true(r.status_code == 200, f"visit note post failed: {r.status_code} {r.text[:120]}")
    data = r.json()
    assert_true(data.get("ok") is True, f"visit note not ok: {data}")
    log = data.get("visit_log") or {}
    assert_true(log.get("note") == "驗收拜訪備註，測試後刪除", f"visit note mismatch: {log}")
    assert_true(bool(log.get("updated_at")), f"visit updated_at missing: {log}")
    same_address_log = app.get_visit_log(
        point_id="validation_visit_point",
        owner_name="另一位地主",
        owner_id="",
        address="驗收地址",
        city="驗收市",
        district="驗收區",
    )
    assert_true(same_address_log.get("note") == "驗收拜訪備註，測試後刪除", f"address-level visit note mismatch: {same_address_log}")
    with cache_con(readonly=False) as con:
        con.execute("DELETE FROM mobile_visit_logs WHERE point_id='validation_visit_point'")
        con.commit()
    return {"_ok": True, "status": log.get("status"), "visit_count": log.get("visit_count")}


def validate_lin_muxuan_phone_clean() -> dict[str, Any]:
    items = app.district_lookup("林慕軒", include_buildings=False, min_area_ping=0)
    bad_phones = [item.get("phone") for item in items if item.get("phone")]
    return {"_ok": len(items) == 3 and not bad_phones, "count": len(items), "bad_phones": bad_phones}


def validate_multi_owner_click_expansion() -> dict[str, Any]:
    items = app.district_lookup("蕭正順", include_buildings=False, min_area_ping=0)
    assert_true(bool(items), "no 蕭正順 search items")
    target = items[0]
    detail = app.person_detail(
        owner_name=target.get("matched_owner_name") or target.get("owner_name") or "",
        owner_id=target.get("owner_id") or "",
        address=target.get("address") or "",
        include_buildings=False,
    )
    return {
        "_ok": detail.get("owner_id") == "F120157864" and detail.get("asset_count", 0) > 10,
        "clicked_owner_name": target.get("owner_name"),
        "matched_owner_name": target.get("matched_owner_name"),
        "owner_id": detail.get("owner_id"),
        "asset_count": detail.get("asset_count"),
    }


def validate_search_regression_audit() -> dict[str, Any]:
    import audit_mobile_search_regression as audit

    names = ["蕭正順", "林慕軒", "吳義深", "陳太郎", "蘇家和", "蘇銘立", "陳林麗嬌"]
    results = [audit.audit_name(name) for name in names]
    issues = [row for row in results if row.get("issues")]
    return {
        "_ok": not issues,
        "sample_count": len(results),
        "issue_count": len(issues),
        "issues": [{"name": row["name"], "issues": row["issues"]} for row in issues],
    }


def validate_resolved_person_expansion() -> dict[str, Any]:
    detail = app.person_detail(
        owner_name="蕭正順",
        address="新北市林口區東林里１０鄰工二區工六路６８號",
        include_buildings=False,
    )
    return {**detail, "_ok": detail.get("owner_id") == "F120157864" and detail.get("asset_count", 0) > 10}


def validate_title_masked_owner_resolution() -> dict[str, Any]:
    resolved = app.resolve_masked_land_owner(
        city="桃園市",
        district="蘆竹區",
        section="內興段(0831)",
        land_no="0108-0000地號",
        masked_name="莊先生",
        masked_id="H120*****6",
        address="新竹市香山區東香里13鄰富群街30巷1弄5號",
    )
    unresolved = app.resolve_masked_land_owner(
        city="桃園市",
        district="蘆竹區",
        section="內興段(0831)",
        land_no="0108-0000地號",
        masked_name="黃小姐",
        masked_id="H221*****9",
        address="桃園市大園區青峰里2鄰中山南路二段505號",
    )
    raw_same_address = app.resolve_masked_land_owner(
        city="宜蘭縣",
        district="宜蘭市",
        section="凱旋一段(0684)",
        land_no="0313-0000地號",
        masked_name="辜先生",
        masked_id="F101*****8",
        address="桃園市大園區橫峰里40鄰大智路85號3樓",
    )
    carried_identity = app.confirmed_same_address_identity(
        "桃園市大園區橫峰里40鄰大智路85號三樓",
        "辜先生",
    )
    land_household_male = app.resolve_title_owner_by_land_household(
        city="桃園市",
        district="大園區",
        section="竹圍段(0074)",
        sub_section="三塊石小段",
        land_no="0286-0000地號",
        masked_name="辜先生",
        address="桃園市大園區橫峰里40鄰大智路85號三樓",
    )
    land_household_female = app.resolve_title_owner_by_land_household(
        city="桃園市",
        district="大園區",
        section="竹圍段(0074)",
        sub_section="三塊石小段",
        land_no="0286-0000地號",
        masked_name="辜女士",
        address="桃園市大園區橫峰里40鄰大智路85號三樓",
    )
    ku_address = app.address_assets("master_addr_9ad0c10cbac442525e66")
    ku_owners = {row.get("owner_name"): row.get("owner_id") for row in ku_address.get("owner_summaries", [])}
    return {
        "_ok": resolved.get("owner_name") == "莊金德"
        and resolved.get("owner_id") == "H120955906"
        and unresolved.get("owner_name") == "黃梅桃"
        and unresolved.get("owner_id") == "H221035209"
        and raw_same_address.get("owner_name") == "辜欽海"
        and raw_same_address.get("owner_id") == "F101556418"
        and not carried_identity.get("owner_id")
        and land_household_male.get("owner_name") == "辜竣源"
        and land_household_male.get("owner_id") == "F126057630"
        and land_household_female.get("owner_name") == "辜淑華"
        and land_household_female.get("owner_id") == "F224714330"
        and ku_owners.get("辜竣源") == "F126057630"
        and ku_owners.get("辜淑華") == "F224714330",
        "resolved_owner": resolved.get("owner_name"),
        "resolved_id": resolved.get("owner_id"),
        "same_address_resolved_owner": unresolved.get("owner_name"),
        "same_address_resolved_id": unresolved.get("owner_id"),
        "same_address_source": unresolved.get("source"),
        "raw_same_address_owner": raw_same_address.get("owner_name"),
        "raw_same_address_id": raw_same_address.get("owner_id"),
        "raw_same_address_source": raw_same_address.get("source"),
        "carried_owner": carried_identity.get("owner_name"),
        "carried_id": carried_identity.get("owner_id"),
        "land_household_male": land_household_male,
        "land_household_female": land_household_female,
        "ku_owners": ku_owners,
    }


def validate_same_address_clue_and_masked_identity_ladder() -> dict[str, Any]:
    data = app.address_assets("master_addr_7fb1991ccb7e4e4f9e00")
    summaries = data.get("owner_summaries") or []
    target = next((row for row in summaries if row.get("owner_id") == "H221035209"), {})
    clues = target.get("address_clues") or []
    short_search = app.district_lookup("中山南路505號", include_buildings=False, min_area_ping=0)
    return {
        "_ok": target.get("owner_name") == "黃梅桃"
        and target.get("owner_id") == "H221035209"
        and target.get("can_deep_lookup")
        and any(clue.get("owner_name") == "呂學斌" and clue.get("owner_id") == "H123255547" for clue in clues)
        and not any(clue.get("owner_name") == "黃雅絹" and clue.get("source", "").startswith("HousePro新買人檔地址熱索引") for clue in clues),
        "short_address_search_count": len(short_search),
        "owner_name": target.get("owner_name"),
        "owner_id": target.get("owner_id"),
        "identity_source": target.get("identity_source"),
        "clues": clues,
    }


def validate_address_fuzzy_normalization() -> dict[str, Any]:
    base = "桃園市大園區青峰里2鄰中山南路二段505號十三樓之3"
    variants = [
        "桃園市大園區中山南路2段505號13樓之3",
        "桃園市大園區青峰里２鄰中山南路二段５０５號１三樓之３",
        "桃園縣大園鄉青峰村二鄰中山南路二段505號十三樓之三",
        "桃園市大園區中山南路二段505號",
    ]
    road, door = app.road_door_terms(base)
    exact_matches = [app.same_visit_address(base, variant) for variant in variants]
    floor_key = app.address_match_key("桃園市大園區青峰里2鄰中山南路二段505號1三樓之三")
    return {
        "_ok": road == "中山南路2段"
        and door == "505號"
        and all(exact_matches)
        and "13樓之3" in floor_key,
        "road": road,
        "door": door,
        "exact_matches": exact_matches,
        "floor_key": floor_key,
    }


def validate_same_name_blank_id_owner_dedupe() -> dict[str, Any]:
    point_id = "master_addr_46373e9ce3e72ad7cf27"
    with app._connect(app.CACHE_DB) as con:
        point = con.execute("SELECT owner_name, owner_id, asset_count FROM mobile_visit_points WHERE point_id=?", (point_id,)).fetchone()
    assert_true(point is not None, "missing 粉寮路 golden point")
    data = app.address_assets(point_id)
    summaries = data.get("owner_summaries") or []
    owners = [row.get("owner_name") for row in summaries]
    yang = next((row for row in summaries if row.get("owner_name") == "楊崇賢"), {})
    return {
        "_ok": app.clean(point["owner_name"]) == "楊佩菁、楊崇賢"
        and owners == ["楊佩菁", "楊崇賢"]
        and yang.get("owner_id") == "F120131922"
        and int(yang.get("asset_count") or 0) == 3,
        "point_owner_name": point["owner_name"],
        "point_owner_id": point["owner_id"],
        "point_asset_count": point["asset_count"],
        "owners": owners,
        "yang_summary": yang,
    }


def validate_surface_built_note_golden() -> dict[str, Any]:
    data = app.address_assets("master_addr_46373e9ce3e72ad7cf27")
    target_assets = [
        item
        for item in data.get("assets", [])
        if item.get("section") == "青峰段(0815)" and item.get("land_no") == "0387-0001地號"
    ]
    other_assets = [
        item
        for item in data.get("assets", [])
        if item.get("section") == "青峰段(0815)" and item.get("land_no") == "0415-0001地號"
    ]
    bad_targets = [item for item in target_assets if item.get("value_label") != "疑似已蓋/需確認"]
    wrongly_tagged_other = [item for item in other_assets if item.get("value_label") == "疑似已蓋/需確認"]
    return {
        "_ok": bool(target_assets) and not bad_targets and not wrongly_tagged_other,
        "target_count": len(target_assets),
        "bad_target_count": len(bad_targets),
        "wrong_other_count": len(wrongly_tagged_other),
        "surface_reasons": sorted({item.get("surface_reason") for item in target_assets if item.get("surface_reason")}),
    }


def run_cases() -> list[Case]:
    cases: list[Case] = []

    cases.append(timed("source/status direct", lambda: {
        **app.source_available(),
        "coordinate_points": coordinate_point_count(),
    }))

    session_holder: dict[str, requests.Session] = {}
    cases.append(timed("HTTP login", lambda: {"session": bool(session_holder.setdefault("session", login_session()))}))
    if "session" not in session_holder:
        return cases
    session = session_holder["session"]

    cases.append(timed("HTTP app page", lambda: {
        "_ok": "老蕭土地拜訪地圖" in http_get(session, "/").text and "查附近" in http_get(session, "/").text,
        "has_controls": True,
    }))
    cases.append(timed("HTTP install page", lambda: {
        "_ok": "加入主畫面" in http_get(session, "/install").text,
        "url": "/install",
    }))
    cases.append(timed("HTTP status API", lambda: {
        **http_get(session, "/api/status").json(),
    }))
    cases.append(timed("API visit note write/read", lambda: validate_visit_note(session)))

    nearby_sample = pick_sample_point("max_area_ping>=100")
    cases.append(timed("API nearby 500m owner mode", lambda: {
        **http_get(session, "/api/nearby", {
            "lat": nearby_sample["lat"],
            "lng": nearby_sample["lng"],
            "radius": 500,
            "mode": "landlord",
            "include_buildings": 0,
            "min_area": 100,
        }).json(),
    }))
    cases.append(timed("API nearby min-area 500", lambda: {
        **http_get(session, "/api/nearby", {
            "lat": nearby_sample["lat"],
            "lng": nearby_sample["lng"],
            "radius": 1000,
            "mode": "landlord",
            "include_buildings": 0,
            "min_area": 500,
        }).json(),
    }))
    cases.append(timed("API nearby land mode", lambda: {
        **http_get(session, "/api/nearby", {
            "lat": nearby_sample["lat"],
            "lng": nearby_sample["lng"],
            "radius": 500,
            "mode": "land",
            "include_buildings": 0,
            "min_area": 0,
        }).json(),
    }))

    for query in ("工六路", "蕭正順", "泰山段", "南崁下段"):
        cases.append(timed(f"API search {query}", lambda q=query: {
            **http_get(session, "/api/search", {"q": q, "include_buildings": 0, "min_area": 100 if q != "南崁下段" else 0}).json(),
        }))

    address_point = pick_sample_point("asset_count>10")
    cases.append(timed("API address-assets expand point", lambda: {
        **http_get(session, "/api/address-assets", {"point_id": address_point["point_id"], "min_area": 0}).json(),
    }))
    cases.append(timed("direct address-assets expand point", lambda: {
        **app.address_assets(address_point["point_id"]),
    }))

    owner = pick_sample_owner()
    cases.append(timed("API person full-id land only", lambda: {
        **http_get(session, "/api/person", {
            "owner_name": owner["owner_name"],
            "owner_id": owner["owner_id"],
            "address": owner["address"],
            "include_buildings": 0,
            "min_area": 0,
        }).json(),
    }))
    cases.append(timed("direct person full-id land only", lambda: {
        **app.person_detail(owner_id=owner["owner_id"], owner_name=owner["owner_name"], address=owner["address"], include_buildings=False),
    }))
    cases.append(timed("direct person name+address limited", lambda: {
        **app.person_detail(owner_name="蕭正順", address="新北市林口區東林村10鄰工二區工六路68號", include_buildings=False),
    }))
    cases.append(timed("direct person resolved-id land expansion", validate_resolved_person_expansion))
    cases.append(timed("search 林慕軒 phone-clean golden", validate_lin_muxuan_phone_clean))
    cases.append(timed("search 蕭正順 multi-owner click golden", validate_multi_owner_click_expansion))
    cases.append(timed("title masked owner resolution golden", validate_title_masked_owner_resolution))
    cases.append(timed("same-address clue and masked identity ladder golden", validate_same_address_clue_and_masked_identity_ladder))
    cases.append(timed("address fuzzy normalization golden", validate_address_fuzzy_normalization))
    cases.append(timed("same-name blank-id owner dedupe golden", validate_same_name_blank_id_owner_dedupe))
    cases.append(timed("surface built note golden", validate_surface_built_note_golden))
    cases.append(timed("search/person dedupe regression audit", validate_search_regression_audit))

    return cases


def summarize(cases: list[Case]) -> dict[str, Any]:
    failures = [case for case in cases if not case.ok]
    slow = [case for case in cases if case.seconds > 3 and case.ok]
    return {
        "total": len(cases),
        "passed": len(cases) - len(failures),
        "failed": len(failures),
        "slow_over_3s": [{"name": c.name, "seconds": c.seconds} for c in slow],
        "failures": [{"name": c.name, "seconds": c.seconds, "error": c.error, "detail": c.detail} for c in failures],
    }


def slim_detail(case: Case) -> dict[str, Any]:
    detail = case.detail
    out: dict[str, Any] = {}
    for key in ("count", "asset_count", "point_id", "owner_name", "owner_id", "limited_by_identity", "message"):
        if key in detail:
            out[key] = detail[key]
    if "items" in detail:
        out["items"] = len(detail["items"] or [])
        if detail["items"]:
            first = detail["items"][0]
            out["first"] = {
                "owner_name": first.get("owner_name"),
                "land": " ".join(clean for clean in [first.get("city"), first.get("district"), first.get("section"), first.get("land_no")] if clean),
                "max_area_ping": first.get("max_area_ping") or first.get("area_ping"),
            }
    if "assets" in detail:
        out["assets"] = len(detail["assets"] or [])
    if "owner_summaries" in detail:
        out["owner_summaries"] = len(detail["owner_summaries"] or [])
    return out


def write_reports(cases: list[Case]) -> tuple[Path, Path]:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    summary = summarize(cases)
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_url": BASE_URL,
        "summary": summary,
        "cases": [
            {
                "name": c.name,
                "ok": c.ok,
                "seconds": c.seconds,
                "error": c.error,
                "detail": slim_detail(c),
            }
            for c in cases
        ],
    }
    json_path = REPORT_DIR / f"手機拜訪地圖完整驗收_{stamp}.json"
    md_path = REPORT_DIR / f"手機拜訪地圖完整驗收_{stamp}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 手機拜訪地圖完整驗收",
        "",
        f"- 產生時間：{payload['generated_at']}",
        f"- 服務：{BASE_URL}",
        f"- 結果：{summary['passed']}/{summary['total']} passed，failed={summary['failed']}",
        f"- 超過 3 秒：{len(summary['slow_over_3s'])}",
        "",
        "## 測試項目",
    ]
    for c in cases:
        mark = "PASS" if c.ok else "FAIL"
        lines.append(f"- {mark} {c.name}：{c.seconds}s {c.error}")
    if summary["slow_over_3s"]:
        lines.append("")
        lines.append("## 慢查詢")
        for item in summary["slow_over_3s"]:
            lines.append(f"- {item['name']}：{item['seconds']}s")
    if summary["failures"]:
        lines.append("")
        lines.append("## 失敗")
        for item in summary["failures"]:
            lines.append(f"- {item['name']}：{item['error']}")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md_path, json_path


def main() -> int:
    cases = run_cases()
    md_path, json_path = write_reports(cases)
    result = {"status": "ok" if all(c.ok for c in cases) else "fail", "markdown": str(md_path), "json": str(json_path), "summary": summarize(cases)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if all(c.ok for c in cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
