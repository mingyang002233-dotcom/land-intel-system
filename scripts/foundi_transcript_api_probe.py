#!/usr/bin/env python3
"""
Read-only Foundi transcript API probe.

This helper uses the existing Chrome Foundi session to inspect safe endpoints:

- point payer / quota
- transcript request queue
- completed/past land-cadaster transactions for a cadastral id
- optional registration-id lookup endpoint behavior

It deliberately does not call the endpoints that create or process a new
cadaster transaction, because those may spend points. Land transcript requests
can be created without an owner ID when requesting all owners; unified-number
lookup is only an optional selected-owner helper probe.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import browser_cookie3
import requests


BASE_URL = "https://agent.foundi.info"


def chrome_session() -> requests.Session:
    jar = browser_cookie3.chrome(domain_name="foundi.info")
    csrf = next((cookie.value for cookie in jar if cookie.name == "csrftoken"), "")
    sess = requests.Session()
    sess.cookies.update(jar)
    sess.headers.update(
        {
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json,text/plain,*/*",
            "Content-Type": "application/json",
            "Referer": f"{BASE_URL}/transcript/",
            "X-CSRFToken": csrf,
        }
    )
    return sess


def compact_json(data: Any, limit: int) -> str:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...<truncated>"


def print_response(label: str, resp: requests.Response, limit: int) -> None:
    print(f"\n== {label} status={resp.status_code} content_type={resp.headers.get('content-type')}")
    try:
        print(compact_json(resp.json(), limit))
    except Exception:
        print(resp.text[:limit].replace("\n", " "))


def get_json(sess: requests.Session, path: str, **kwargs: Any) -> requests.Response:
    return sess.get(f"{BASE_URL}{path}", timeout=30, **kwargs)


def post_json(sess: requests.Session, path: str, payload: dict[str, Any]) -> requests.Response:
    return sess.post(f"{BASE_URL}{path}", json=payload, timeout=45)


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Foundi transcript API probe")
    parser.add_argument("--cadaster-id", action="append", default=[], help="Foundi cadaster id, e.g. H_06_0896_0099-0000")
    parser.add_argument(
        "--unified-number",
        default="",
        help="Optional owner unified number for selected-owner registration-id lookup; not needed for all-owner transcript requests.",
    )
    parser.add_argument("--queue-days", type=int, default=7)
    parser.add_argument("--limit", type=int, default=3000)
    args = parser.parse_args()

    sess = chrome_session()

    print_response(
        "payers",
        get_json(sess, "/transcript/get-cadaster-transaction-payers/"),
        args.limit,
    )

    start_time = (datetime.now(timezone.utc) - timedelta(days=args.queue_days)).isoformat()
    print_response(
        "transcript-request queue",
        get_json(sess, "/transcript/transcript-request/", params={"start_time": start_time}),
        args.limit,
    )

    if args.cadaster_id:
        print_response(
            "landCadasterTransactions/list",
            post_json(sess, "/transcript/landCadasterTransactions/list/", {"cadaster_ids": args.cadaster_id}),
            args.limit,
        )

    if args.cadaster_id and args.unified_number:
        for cadaster_id in args.cadaster_id:
            print_response(
                f"get-registration-ids {cadaster_id}",
                post_json(
                    sess,
                    "/transcript/get-registration-ids/",
                    {"cadaster_id": cadaster_id, "unified_number": args.unified_number},
                ),
                args.limit,
            )
    elif args.cadaster_id:
        print(
            "\nregistration-id lookup skipped: --unified-number is only for selected-owner lookup; "
            "all-owner transcript requests do not need an owner ID."
        )

    print("\nSAFE MODE: did not call create/process cadaster transaction endpoints.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
