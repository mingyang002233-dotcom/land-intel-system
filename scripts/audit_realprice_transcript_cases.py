#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Audit why specific land lots do or do not appear in the realprice transcript workorder.

Read-only diagnostic for field complaints such as:
- a lot already has newer master registration but still appears
- representative registration sequence looks wrong
- common-share lots should not name a specific seller
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
from pathlib import Path

from export_realprice_transcript_workorder import (
    LAND_DB,
    OUTPUT_DIR,
    ambiguous_common_share,
    build_rows,
    compare_phone,
    full_owner_id,
    government_acquisition_reason,
    load_city_alias,
    load_master,
    load_parsed_transcript_index,
    load_transactions,
    norm_land_no,
    numeric_value,
    parse_to_date,
    representative_owner,
    roc_date,
    share_ratio,
    transaction_key,
)


DEFAULT_CASES = [
    ("桃園市", "蘆竹區", "內興段", "0718-0000"),
    ("桃園市", "蘆竹區", "內興段", "0894-0000"),
    ("苗栗縣", "頭份市", "山下段", "0824-0000"),
    ("苗栗縣", "頭份市", "山下段", "0457-0000"),
    ("桃園市", "蘆竹區", "五福段", "1065-0000"),
    ("桃園市", "蘆竹區", "八股段", "0779-0000"),
    ("桃園市", "桃園區", "西埔段", "0779-0000"),
]


def case_key(city: str, district: str, section: str, land_no: str) -> tuple[str, str, str, str]:
    return (city.strip(), district.strip(), section.strip(), norm_land_no(land_no))


def parse_case(raw: str) -> tuple[str, str, str, str]:
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 4:
        raise SystemExit(f"--case 格式需為 縣市,地區,地段,地號：{raw}")
    return case_key(*parts)


def fmt_master(row: dict) -> str:
    ratio = share_ratio(row)
    return (
        f"LM#{row.get('id')} seq={row.get('reg_seq') or ''} "
        f"{row.get('owner_name') or ''} id={full_owner_id(row) or row.get('display_owner_id_full') or ''} "
        f"reg={roc_date(row.get('reg_date'))} {row.get('reg_reason') or ''} "
        f"area={row.get('actual_owned_area') or ''} ratio={ratio:.8f} "
        f"phone={compare_phone(row) or row.get('phone') or ''}"
    )


def fmt_tx(row: dict) -> str:
    return (
        f"RP#{row.get('id')} trade={roc_date(row.get('trade_date'))} "
        f"area_ping={row.get('area_ping') or ''} total_wan={row.get('total_price_wan') or ''} "
        f"unit_wan_ping={row.get('unit_price_per_ping_wan') or ''} key={row.get('unique_key') or ''}"
    )


def audit_cases(cases: list[tuple[str, str, str, str]], from_date, through_date) -> list[dict[str, str]]:
    city_alias = load_city_alias()
    _master_rows, master_idx = load_master(city_alias)
    transcript_idx = load_parsed_transcript_index(city_alias)
    transactions, _stats = load_transactions(city_alias, from_date, through_date)
    work_rows, tech_rows, _reference_rows, _match_stats = build_rows(
        master_idx,
        transactions,
        window_days=90,
        transcript_idx=transcript_idx,
    )

    tx_by_key: dict[tuple[str, str, str, str], list[dict]] = {}
    for tx in transactions:
        tx_by_key.setdefault(transaction_key(tx, city_alias), []).append(tx)

    visible_keys = {
        (
            str(row.get("縣市") or ""),
            str(row.get("地區") or ""),
            str(row.get("地段") or ""),
            norm_land_no(row.get("地號")),
        )
        for row in work_rows
    }
    visible_by_key: dict[tuple[str, str, str, str], dict] = {}
    for row in work_rows:
        key = (
            str(row.get("縣市") or ""),
            str(row.get("地區") or ""),
            str(row.get("地段") or ""),
            norm_land_no(row.get("地號")),
        )
        visible_by_key.setdefault(key, row)
    excluded_by_key: dict[tuple[str, str, str, str], list[str]] = {}
    for row in tech_rows:
        reason = str(row.get("已排除原因") or "").strip()
        if not reason:
            continue
        key = (
            str(row.get("縣市") or ""),
            str(row.get("地區") or ""),
            str(row.get("地段") or ""),
            norm_land_no(row.get("地號")),
        )
        excluded_by_key.setdefault(key, []).append(reason)

    results: list[dict[str, str]] = []
    for key in cases:
        masters = master_idx.get(key, [])
        parsed_transcripts = transcript_idx.get(key, [])
        txs = sorted(tx_by_key.get(key, []), key=lambda r: str(r.get("trade_date") or ""), reverse=True)
        representative = representative_owner(masters) if masters else {}
        ambiguous = ambiguous_common_share(masters, representative) if masters else False
        gov_reason = government_acquisition_reason(masters, txs) if masters else ""

        latest_tx = txs[0] if txs else {}
        total_area = sum(numeric_value(tx.get("area_ping")) for tx in txs)
        total_price = sum(numeric_value(tx.get("total_price_wan")) for tx in txs)
        unit = (total_price / total_area) if total_area else 0
        status = (
            "VISIBLE_WORKORDER" if key in visible_keys else
            "EXCLUDED" if key in excluded_by_key or gov_reason else
            "NO_REALPRICE_MATCH" if not txs else
            "NO_ACTIVE_MASTER_MATCH" if not masters else
            "NOT_VISIBLE_UNKNOWN"
        )
        visible_row = visible_by_key.get(key, {})
        results.append(
            {
                "case": "|".join(key),
                "status": status,
                "master_count": str(len(masters)),
                "parsed_transcript_files": str(len({str(r.get("source_file") or "") for r in parsed_transcripts if r.get("source_file")})),
                "realprice_count": str(len(txs)),
                "visible_in_workorder": "yes" if key in visible_keys else "no",
                "ambiguous_common_share": "yes" if ambiguous else "no",
                "representative": fmt_master(representative) if representative else "",
                "visible_owner": str(visible_row.get("所有權人") or ""),
                "visible_reg_seq": str(visible_row.get("登記次序") or ""),
                "visible_note": str(visible_row.get("主清冊備註") or ""),
                "latest_realprice": fmt_tx(latest_tx) if latest_tx else "",
                "summed_unit_wan_per_ping": f"{unit:.4f}" if unit else "",
                "excluded_reason": "；".join(dict.fromkeys(excluded_by_key.get(key, []) + ([gov_reason] if gov_reason else [])))[:800],
                "master_samples": " || ".join(fmt_master(row) for row in masters[:8])[:1200],
                "realprice_samples": " || ".join(fmt_tx(row) for row in txs[:8])[:1200],
            }
        )
    return results


def write_csv(rows: list[dict[str, str]], out_path: Path | None) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if out_path is None:
        out_path = OUTPUT_DIR / f"實價電傳決策案例稽核_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    headers = [
        "case",
        "status",
        "master_count",
        "parsed_transcript_files",
        "realprice_count",
        "visible_in_workorder",
        "ambiguous_common_share",
        "representative",
        "visible_owner",
        "visible_reg_seq",
        "visible_note",
        "latest_realprice",
        "summed_unit_wan_per_ping",
        "excluded_reason",
        "master_samples",
        "realprice_samples",
    ]
    with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)
    return out_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit selected realprice transcript workorder cases")
    parser.add_argument("--case", action="append", default=[], help="縣市,地區,地段,地號；可重複")
    parser.add_argument("--from-date", default="2024-01-01")
    parser.add_argument("--through-date", default="")
    parser.add_argument("--csv", action="store_true")
    parser.add_argument("--output", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cases = [parse_case(raw) for raw in args.case] if args.case else DEFAULT_CASES
    from_date = parse_to_date(args.from_date) if args.from_date.strip() else None
    through_date = parse_to_date(args.through_date) if args.through_date.strip() else datetime.now().date()
    if through_date is None:
        raise SystemExit(f"through-date 無法解析：{args.through_date}")
    rows = audit_cases(cases, from_date, through_date)
    print("實價電傳決策案例稽核（只讀）")
    print("=" * 40)
    for row in rows:
        print(f"{row['case']}: {row['status']} visible={row['visible_in_workorder']} master={row['master_count']} transcripts={row['parsed_transcript_files']} rp={row['realprice_count']}")
        if row["representative"]:
            print(f"  representative: {row['representative']}")
        if row["visible_in_workorder"] == "yes":
            print(
                "  visible_row: "
                f"owner={row['visible_owner']} seq={row['visible_reg_seq']} note={row['visible_note']}"
            )
        if row["latest_realprice"]:
            print(f"  latest_realprice: {row['latest_realprice']}")
        if row["summed_unit_wan_per_ping"]:
            print(f"  summed_unit_wan_per_ping: {row['summed_unit_wan_per_ping']}")
        if row["excluded_reason"]:
            print(f"  excluded_reason: {row['excluded_reason']}")
        print()
    if args.csv:
        path = write_csv(rows, Path(args.output) if args.output else None)
        print(f"CSV: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
