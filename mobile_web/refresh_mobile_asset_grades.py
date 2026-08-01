#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


CACHE_DB = Path("/Users/xiaomingyang/projects/land-intel-system/mobile_web/mobile_map_cache.db")
REPORT_DIR = Path("/Users/xiaomingyang/Desktop/名揚EXCEL/處理報告")


def clean(value: object) -> str:
    return str(value or "").strip()


def norm_section(value: object) -> str:
    return re.sub(r"\([^)]*\)", "", clean(value)).replace(" ", "")


def norm_land_no(value: object) -> str:
    raw = clean(value).replace("地號", "").replace("－", "-").replace("—", "-").replace("–", "-")
    nums = re.findall(r"\d+", raw)
    if not nums:
        return ""
    main = int(nums[0])
    sub = int(nums[1]) if len(nums) > 1 else 0
    return f"{main:04d}-{sub:04d}"


def land_key(row: sqlite3.Row) -> str:
    return "|".join([
        clean(row["city"]).replace("臺", "台"),
        clean(row["district"]),
        norm_section(row["section"]),
        norm_land_no(row["land_no"]),
    ])


def row_value(row: Any, key: str, default: Any = "") -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except Exception:
        return default


def parse_float(value: object) -> float:
    try:
        return float(clean(value).replace(",", ""))
    except Exception:
        return 0.0


def ensure_columns(con: sqlite3.Connection) -> None:
    point_cols = {row[1] for row in con.execute("PRAGMA table_info(mobile_visit_points)").fetchall()}
    for col_name, col_type in (
        ("asset_grade", "TEXT"),
        ("asset_grade_label", "TEXT"),
        ("asset_marker_color", "TEXT"),
        ("asset_grade_reason", "TEXT"),
    ):
        if col_name not in point_cols:
            con.execute(f"ALTER TABLE mobile_visit_points ADD COLUMN {col_name} {col_type}")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS mobile_land_surface_observations (
            land_key TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            evidence_source TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_mobile_land_surface_observations_active ON mobile_land_surface_observations(active)")


def latest_candidate_run(con: sqlite3.Connection) -> str:
    exists = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='land_built_surface_sort_candidates'"
    ).fetchone()
    if not exists:
        return ""
    row = con.execute(
        """
        SELECT run_id
        FROM land_built_surface_sort_candidates
        WHERE source_scope='mobile_visit_address_assets/all'
        GROUP BY run_id
        ORDER BY run_id DESC
        LIMIT 1
        """
    ).fetchone()
    return clean(row[0]) if row else ""


def manual_observation_candidates(
    assets: list[sqlite3.Row],
    observations: dict[str, sqlite3.Row],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for asset in assets:
        key = land_key(asset)
        if not key or key in seen:
            continue
        seen.add(key)
        row = observations.get(key)
        if not row:
            continue
        out.append(
            {
                "land_key": key,
                "status": clean(row["status"]),
                "reason": clean(row["reason"]) or clean(row["evidence_source"]),
                "category": clean(asset["category"]),
                "coowner_count": 999999,
            }
        )
    return out


def grade_address(assets: list[sqlite3.Row], candidates: list[Any]) -> tuple[str, str, str, str]:
    max_area = max([parse_float(row["area_ping"]) for row in assets] + [0.0])
    categories = " ".join(clean(row["category"]) for row in assets)
    land_keys = {land_key(row) for row in assets if clean(row["land_no"])}
    built_candidates = [row for row in candidates if clean(row_value(row, "status")) == "疑似已蓋/需確認"]
    live_candidates = [row for row in candidates if clean(row_value(row, "status")) != "疑似已蓋/需確認"]
    built_land_keys = {clean(row_value(row, "land_key")) for row in built_candidates if clean(row_value(row, "land_key"))}
    live_land_keys = {clean(row_value(row, "land_key")) for row in live_candidates if clean(row_value(row, "land_key"))}
    all_built = bool(built_land_keys) and bool(land_keys) and land_keys.issubset(built_land_keys)
    built_reason = "；".join(dict.fromkeys(clean(row_value(row, "reason")) for row in built_candidates if clean(row_value(row, "reason"))))[:220]
    candidate_land_keys = live_land_keys
    distinct_land_count = max(len(land_keys), len(candidate_land_keys))
    few_coowner_land_count = len(
        {
            clean(row_value(row, "land_key"))
            for row in live_candidates
            if clean(row_value(row, "land_key")) and int(row_value(row, "coowner_count", 999999) or 999999) <= 3
        }
    )
    high_share_assets = 0
    for row in assets:
        ratio = parse_float(row["share_ratio"]) if "share_ratio" in row.keys() else 0
        if ratio >= 1 / 3:
            high_share_assets += 1
    high_share_or_simple_count = max(few_coowner_land_count, high_share_assets)
    high_share_multi = distinct_land_count >= 2 and high_share_or_simple_count >= 2
    is_buildable = "建地" in categories or any(clean(row_value(row, "category")) == "建地" for row in live_candidates)
    if all_built:
        return ("low_built", "疑似已蓋/低優先", "#8b949e", built_reason or "實價/建物/人工觀察候選顯示疑似已蓋")
    if is_buildable and max_area >= 400:
        reason = f"建地且最大面積約 {max_area:.2f} 坪"
        if built_candidates:
            reason += f"；另有疑似已蓋候選：{built_reason or '需確認'}"
        return ("buildable_400", "建地400坪以上", "#d93025", reason)
    if high_share_multi:
        return (
            "multi_land_few_coowners",
            "多筆土地且持分單純",
            "#f97316",
            f"同地址/地主點至少 {distinct_land_count} 筆土地，且至少 {high_share_or_simple_count} 筆持分比例高或持分人少",
        )
    if max_area >= 500:
        return ("large_500", "500坪以上", "#7c3aed", f"最大面積約 {max_area:.2f} 坪")
    return ("normal", "一般", "#2563eb", "一般土地點")


def main() -> int:
    if not CACHE_DB.exists():
        raise FileNotFoundError(CACHE_DB)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with sqlite3.connect(CACHE_DB) as con:
        con.row_factory = sqlite3.Row
        ensure_columns(con)
        run_id = latest_candidate_run(con)
        assets_by_addr: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for row in con.execute("SELECT * FROM mobile_visit_address_assets"):
            assets_by_addr[clean(row["address_key"])].append(row)
        observations = {
            clean(row["land_key"]): row
            for row in con.execute("SELECT * FROM mobile_land_surface_observations WHERE active=1")
        }
        candidates_by_addr: dict[str, list[sqlite3.Row]] = defaultdict(list)
        if run_id:
            for row in con.execute(
                """
                SELECT *
                FROM land_built_surface_sort_candidates
                WHERE run_id=?
                """,
                (run_id,),
            ):
                candidates_by_addr[clean(row["address_key"])].append(row)
        stats: Counter[str] = Counter()
        updates = []
        for row in con.execute("SELECT point_id FROM mobile_visit_points WHERE point_type='landlord'"):
            point_id = clean(row["point_id"])
            if not point_id.startswith("master_addr_"):
                continue
            address_key = point_id.replace("master_addr_", "", 1)
            assets = assets_by_addr.get(address_key, [])
            candidates = [*candidates_by_addr.get(address_key, []), *manual_observation_candidates(assets, observations)]
            grade, label, color, reason = grade_address(assets, candidates)
            stats[grade] += 1
            updates.append((grade, label, color, reason, point_id))
        con.executemany(
            """
            UPDATE mobile_visit_points
            SET asset_grade=?, asset_grade_label=?, asset_marker_color=?, asset_grade_reason=?
            WHERE point_id=?
            """,
            updates,
        )
        con.commit()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "candidate_run_id": run_id,
        "updated_points": len(updates),
        "grade_counts": dict(stats),
        "cache_db": str(CACHE_DB),
    }
    json_path = REPORT_DIR / f"手機地圖資產顏色分級_{stamp}.json"
    md_path = REPORT_DIR / f"手機地圖資產顏色分級_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(
        "\n".join(
            [
                "# 手機地圖資產顏色分級",
                "",
                f"- 產生時間：{report['generated_at']}",
                f"- 候選 run_id：`{run_id}`",
                f"- 更新點位：`{len(updates)}`",
                "",
                "## 分級",
                *[f"- {k}: `{v}`" for k, v in stats.most_common()],
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"status": "OK", "report": str(md_path), **report}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
