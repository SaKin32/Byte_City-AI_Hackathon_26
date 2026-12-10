"""Phase 8 hostile audit & Night 0 end-to-end replay tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.api import app, compiler, store
from app.compiler import RuleCompiler
from replay import replay_night

NIGHT0_PATH = Path(__file__).resolve().parent.parent / "docs" / "Night_Watch_Night_0.json"


@pytest.fixture(autouse=True)
def reset_store() -> None:
    store.reset()


@pytest.mark.asyncio
async def test_night0_end_to_end_replay_100_percent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replay Night 0 end-to-end (honoring ooo wave [4, 3]) and assert 100% match."""
    night0 = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))

    # Deterministic compiler stub matching Rule Language 1.7 exact JSON for Night 0 texts
    # (Live Gemini API is tested separately when GEMINI_API_KEY is set).
    async def compile_stub(self: RuleCompiler, ruleset: dict[str, Any]) -> dict[str, Any]:
        compiled_rules = []
        for r in ruleset.get("rules", []):
            if r["id"] == "R-ATO-02":
                compiled_rules.append({
                    "id": r["id"],
                    "priority": r["priority"],
                    "enabled": r["enabled"],
                    "when": {
                        "all": [
                            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                            {"fact": "counterparty.is_new", "op": "eq", "value": True},
                            {
                                "any": [
                                    {"fact": "event.amount", "op": "gte", "value": 50000},
                                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                                ]
                            },
                        ]
                    },
                    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                    "stop": True,
                })
            elif r["id"] == "R-ATO-03":
                compiled_rules.append({
                    "id": r["id"],
                    "priority": r["priority"],
                    "enabled": r["enabled"],
                    "when": {
                        "all": [
                            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                        ]
                    },
                    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                    "stop": False,
                })
        return {
            "version": ruleset["version"],
            "default": ruleset["default"],
            "rules": compiled_rules,
        }

    monkeypatch.setattr(RuleCompiler, "compile_ruleset", compile_stub)

    transport = httpx.ASGITransport(app=app)
    passed, total = await replay_night("http://test", NIGHT0_PATH, transport=transport)
    assert passed == total == 7


@pytest.mark.asyncio
async def test_adversarial_last_memo_no_fallback_and_distinct_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """Adversarial check: f.last_memo returns None if latest TRANSFER has no memo; distinct counts types."""
    monkeypatch.setattr(
        RuleCompiler,
        "compile_ruleset",
        lambda self, rs: _async_val({
            "version": rs["version"],
            "default": rs["default"],
            "rules": [
                {
                    "id": "R-MEMO",
                    "priority": 1,
                    "enabled": True,
                    "when": {"fact": "f.last_memo", "op": "is_missing", "value": None},
                    "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
                    "stop": False,
                }
            ],
        }),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/decide", json={
            "session_id": "S-ADV",
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:01+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {"version": "v1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })

        def tr(seq: int, ts: str, memo: str | None) -> dict[str, Any]:
            ev: dict[str, Any] = {
                "session_id": "S-ADV",
                "seq": seq,
                "type": "TRANSFER",
                "ts": ts,
                "received_at": ts,
                "customer": {
                    "id": "C-1",
                    "segment": "SALARIED",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 10000,
                    "home_geo": "Dhaka",
                },
                "account_id": "A-1",
                "amount": 100,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            }
            if memo is not None:
                ev["memo"] = memo
            return ev

        # seq 2 has memo="urgent"
        r2 = await client.post("/decide", json=tr(2, "2026-12-10T22:01:00+06:00", "urgent"))
        assert r2.json()["facts"]["f.last_memo"] is None
        assert r2.json()["decision"] == "HOLD"

        # seq 3 sees seq 2's memo="urgent", and seq 3 itself has NO memo
        r3 = await client.post("/decide", json=tr(3, "2026-12-10T22:02:00+06:00", None))
        assert r3.json()["facts"]["f.last_memo"] == "urgent"
        assert r3.json()["decision"] == "APPROVE"

        # seq 4 MUST see None (because latest TRANSFER seq 3 had no memo; must NOT fall back to seq 2!)
        r4 = await client.post("/decide", json=tr(4, "2026-12-10T22:03:00+06:00", "new"))
        assert r4.json()["facts"]["f.last_memo"] is None
        assert r4.json()["decision"] == "HOLD"


async def _async_val(val: Any) -> Any:
    return val
