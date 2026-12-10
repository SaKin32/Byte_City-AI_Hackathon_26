"""Replay docs/Night_Watch_Night_0.json against any base URL, honoring waves."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx


def _strict_equal(actual: Any, expected: Any) -> bool:
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        if actual.keys() != expected.keys():
            return False
        return all(_strict_equal(actual[k], expected[k]) for k in expected)
    if isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(_strict_equal(a, e) for a, e in zip(actual, expected))
    return actual == expected


def compare_delivery(
    actual_status: int,
    actual_body: Any,
    expected_status: int,
    expected_body: dict[str, Any],
) -> list[str]:
    """Compare HTTP status and every body field except explanation."""
    diffs: list[str] = []
    if actual_status != expected_status:
        diffs.append(f"status: got {actual_status}, expected {expected_status}")
    if not isinstance(actual_body, dict):
        diffs.append(f"body is not a dict: {actual_body!r}")
        return diffs

    for key, exp_val in expected_body.items():
        if key == "explanation":
            if not isinstance(actual_body.get("explanation"), str) or not actual_body["explanation"]:
                diffs.append("explanation: missing or empty string")
            continue
        if key not in actual_body:
            diffs.append(f"missing key '{key}'")
            continue
        if not _strict_equal(actual_body[key], exp_val):
            diffs.append(f"{key}: got {actual_body[key]!r}, expected {exp_val!r}")

    return diffs


def _group_waves(deliveries: list[dict[str, Any]]) -> list[tuple[str, int | None, list[dict[str, Any]]]]:
    groups: list[tuple[str, int | None, list[dict[str, Any]]]] = []
    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        wave = d.get("wave", "seq")
        if wave == "ooo":
            block = d.get("block", 0)
            chunk = [d]
            j = i + 1
            while j < len(deliveries) and deliveries[j].get("wave") == "ooo" and deliveries[j].get("block", 0) == block:
                chunk.append(deliveries[j])
                j += 1
            groups.append(("ooo", block, chunk))
            i = j
        else:
            groups.append(("seq", None, [d]))
            i += 1
    return groups


async def replay_night(
    base_url: str,
    night_path: Path,
    *,
    unique_session: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[int, int]:
    """Replay all deliveries in night_path against base_url. Returns (passed, total)."""
    data = json.loads(night_path.read_text(encoding="utf-8"))
    deliveries: list[dict[str, Any]] = data["deliveries"]
    waves_meta: list[dict[str, Any]] = data.get("waves", [])
    session_override = f"S-REPLAY-{uuid.uuid4().hex[:8]}" if unique_session else None

    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/"), timeout=15.0, transport=transport
    ) as client:
        health = await client.get("/health")
        if health.status_code != 200 or health.json() != {"status": "ok"}:
            print(f"[FAIL] /health returned {health.status_code} {health.text}")
            return 0, len(deliveries)

        results: dict[int, tuple[int, Any, list[str]]] = {}

        async def _send_one(delivery: dict[str, Any]) -> None:
            ev = copy.deepcopy(delivery["event"])
            if session_override is not None:
                ev["session_id"] = session_override
            resp = await client.post("/decide", json=ev)
            try:
                body = resp.json()
            except Exception:  # noqa: BLE001
                body = resp.text
            diffs = compare_delivery(resp.status_code, body, delivery["status"], delivery["body"])
            results[ev["seq"]] = (resp.status_code, body, diffs)

        for kind, block_idx, chunk in _group_waves(deliveries):
            if kind == "seq":
                await _send_one(chunk[0])
            else:
                order = (
                    waves_meta[block_idx].get("order")
                    if block_idx is not None and block_idx < len(waves_meta)
                    else None
                )
                by_seq = {d["event"]["seq"]: d for d in chunk}
                ordered_chunk = (
                    [by_seq[s] for s in order if s in by_seq] if order else list(chunk)
                )
                tasks = []
                for idx, item in enumerate(ordered_chunk):
                    if idx > 0:
                        await asyncio.sleep(0.02)
                    tasks.append(asyncio.create_task(_send_one(item)))
                await asyncio.gather(*tasks)

    passed = 0
    for d in deliveries:
        seq = d["event"]["seq"]
        st, _, diffs = results[seq]
        if not diffs:
            passed += 1
            print(f"[PASS] seq={seq} type={d['event']['type']} status={st}")
        else:
            print(f"[FAIL] seq={seq} type={d['event']['type']} diffs={diffs}")

    total = len(deliveries)
    pct = (passed / total * 100.0) if total else 0.0
    print(f"Summary: {passed}/{total} ({pct:.1f}%)")
    return passed, total


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay Night_Watch_Night_0.json against a Night Watch service.")
    parser.add_argument("base_url", help="Base URL of the Night Watch service, e.g. http://127.0.0.1:8000")
    parser.add_argument(
        "--file",
        default="docs/Night_Watch_Night_0.json",
        help="Path to Night JSON file (default: docs/Night_Watch_Night_0.json)",
    )
    parser.add_argument(
        "--unique-session",
        action="store_true",
        help="Rewrite session_id to a fresh ID so repeated runs against a live server don't collide",
    )
    args = parser.parse_args()
    passed, total = asyncio.run(
        replay_night(args.base_url, Path(args.file), unique_session=args.unique_session)
    )
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
