"""Phase 9 release tests covering C3-C6, LLM 429/failure simulation, and git secret scan."""

from __future__ import annotations

import asyncio
import re
import subprocess
import time
from typing import Any

import httpx
import pytest

from app.api import app, store
from app.compiler import CompilationError, RuleCompiler


@pytest.fixture(autouse=True)
def reset_store() -> None:
    store.reset()


@pytest.mark.asyncio
async def test_c5_c6_multi_session_load_burst_under_8s(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate 5 concurrent nights with 30+ parallel requests including out-of-order waves."""
    async def fast_compile(self: RuleCompiler, ruleset: dict[str, Any]) -> dict[str, Any]:
        return {"version": ruleset["version"], "default": ruleset["default"], "rules": []}

    monkeypatch.setattr(RuleCompiler, "compile_ruleset", fast_compile)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Start 5 sessions
        starts = [
            client.post("/decide", json={
                "session_id": f"S-LOAD-{s}",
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
            for s in range(5)
        ]
        start_resps = await asyncio.gather(*starts)
        assert all(r.status_code == 200 for r in start_resps)

        # Burst 30 requests (6 per session, sent out-of-order)
        t0 = time.monotonic()
        burst = []
        for s in range(5):
            for seq in (7, 6, 5, 4, 3, 2):
                burst.append(
                    client.post("/decide", json={
                        "session_id": f"S-LOAD-{s}",
                        "seq": seq,
                        "type": "BILL_PAY",
                        "ts": f"2026-12-10T22:0{seq}:00+06:00",
                        "received_at": f"2026-12-10T22:0{seq}:01+06:00",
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
                        "amount": 1000,
                        "biller_category": "GAS",
                    })
                )
        resps = await asyncio.gather(*burst)
        elapsed = time.monotonic() - t0

    assert len(resps) == 30
    assert all(r.status_code == 200 for r in resps)
    assert elapsed < 8.0
    for s in range(5):
        sess = store.get_session(f"S-LOAD-{s}")
        assert sess is not None
        assert sess.accounts["A-1"] == 50000 - 6000


@pytest.mark.asyncio
async def test_l8_simulate_llm_quota_429_and_total_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate 429 quota error on primary key -> fallback succeeds; total failure -> 422 < 8s."""
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("GEMINI_FALLBACK_API_KEY", "fallback-key")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash-lite")

    async def quota_then_ok(self: RuleCompiler, api_key: str, model: str, rule_text: str) -> dict[str, Any]:
        if api_key == "primary-key":
            raise CompilationError("Gemini HTTP 429")
        return {
            "when": {"fact": "event.amount", "op": "gt", "value": 100},
            "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": False,
        }

    monkeypatch.setattr(RuleCompiler, "_call_gemini", quota_then_ok)
    c1 = RuleCompiler()
    compiled = await c1.compile_ruleset({
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R1", "priority": 1, "enabled": True, "text": "test quota"}],
    })
    assert len(compiled["rules"]) == 1

    async def always_429(self: RuleCompiler, api_key: str, model: str, rule_text: str) -> dict[str, Any]:
        raise CompilationError("Gemini HTTP 429")

    monkeypatch.setattr(RuleCompiler, "_call_gemini", always_429)
    c2 = RuleCompiler()
    t0 = time.monotonic()
    with pytest.raises(CompilationError):
        await c2.compile_ruleset({
            "version": "v1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R1", "priority": 1, "enabled": True, "text": "test total fail"}],
        })
    assert (time.monotonic() - t0) < 2.0


def test_c7_s2_no_secrets_in_git_history() -> None:
    tracked = subprocess.check_output(["git", "ls-files"], text=True)
    assert ".env\n" not in tracked and not tracked.startswith(".env\n")
    history = subprocess.check_output(["git", "log", "-p"], text=True, errors="replace")
    assert not re.search(r"AIza[0-9A-Za-z_-]{20,}", history)
