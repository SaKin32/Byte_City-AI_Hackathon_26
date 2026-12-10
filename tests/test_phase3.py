"""Phase 3 tests covering O1-O7, E7, E8: ordering, gaps, duplicates, concurrency, isolation."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app.api import app, compiler, sequencer, store
from app.compiler import CompilationError
from app.sequencer import MAX_TOTAL_GAP_WAIT_S, Sequencer
from app.store import InMemoryStore

TS = "2026-12-10T22:10:00+06:00"
R_TS = "2026-12-10T22:10:02+06:00"


def _session_start(session_id: str = "S-1", gap_timeout_ms: int = 200) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:01+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _login(session_id: str, seq: int, success: bool = True) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": TS,
        "received_at": R_TS,
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
        },
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    }


def _rules_update(session_id: str, seq: int, version: str = "R-2") -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": TS,
        "received_at": R_TS,
        "rules": {
            "version": version,
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    }


@pytest.fixture(autouse=True)
def reset_store() -> None:
    store.reset()


@pytest.mark.asyncio
async def test_o1_o2_reversed_order_wakes_immediately_without_sleep() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Use a large gap_timeout_ms (1500ms) to prove seq 4 wakes immediately when seq 2,3 arrive.
        assert (await client.post("/decide", json=_session_start("S-rev", gap_timeout_ms=1500))).status_code == 200

        t0 = time.monotonic()
        t_seq4 = asyncio.create_task(client.post("/decide", json=_login("S-rev", 4)))
        t_seq3 = asyncio.create_task(client.post("/decide", json=_login("S-rev", 3)))
        await asyncio.sleep(0.04)
        r_seq2 = await client.post("/decide", json=_login("S-rev", 2))
        r_seq3, r_seq4 = await asyncio.gather(t_seq3, t_seq4)
        elapsed = time.monotonic() - t0

    assert r_seq2.status_code == 200
    assert r_seq3.status_code == 200
    assert r_seq4.status_code == 200
    assert elapsed < 0.8  # woke immediately, did NOT sleep 1500ms
    session = store.get_session("S-rev")
    assert session is not None
    assert [ev["seq"] for ev in session.history] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_o2_o3_e8_drop_and_late_copy_stale_seq() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/decide", json=_session_start("S-drop", gap_timeout_ms=120))).status_code == 200
        # Drop seq 2, send seq 3
        r3 = await client.post("/decide", json=_login("S-drop", 3))
        assert r3.status_code == 200

        # Late copy of dropped seq 2 -> 409 STALE_SEQ
        r2_late = await client.post("/decide", json=_login("S-drop", 2))
        assert r2_late.status_code == 409
        assert r2_late.json() == {"error": "STALE_SEQ"}


@pytest.mark.asyncio
async def test_consecutive_drops_stay_under_8s_limit() -> None:
    local_store = InMemoryStore()
    local_seq = Sequencer(local_store)
    await local_seq.dispatch(_session_start("S-consec", gap_timeout_ms=1500))

    # Drop seqs 2, 3, 4, 5, 6 (5 consecutive drops -> 5 * 1.5s = 7.5s if uncapped)
    t0 = time.monotonic()
    status, body = await local_seq.dispatch(_login("S-consec", 7))
    elapsed = time.monotonic() - t0

    assert status == 200
    assert body["decision"] == "ACK"
    assert elapsed < 7.5
    assert elapsed <= MAX_TOTAL_GAP_WAIT_S + 0.5
    session = local_store.get_session("S-consec")
    assert session is not None
    assert session.skipped_seqs == {2, 3, 4, 5, 6}


@pytest.mark.asyncio
async def test_o4_gap_timer_never_skips_seq_in_processing_slow_compilation() -> None:
    class SlowCompiler:
        async def compile_ruleset(self, ruleset: dict[str, Any]) -> dict[str, Any]:
            await asyncio.sleep(0.35)  # longer than gap_timeout_ms=100ms
            return {"version": ruleset["version"], "default": ruleset["default"], "rules": []}

    local_store = InMemoryStore()
    local_seq = Sequencer(local_store, compiler=SlowCompiler())  # type: ignore[arg-type]

    # SESSION_START compiles slowly (0.35s)
    s_start, _ = await local_seq.dispatch(_session_start("S-slow", gap_timeout_ms=100))
    assert s_start == 200

    # seq 2 is slow RULES_UPDATE (0.35s); seq 3 arrives 50ms later with gap_timeout=100ms
    t2 = asyncio.create_task(local_seq.dispatch(_rules_update("S-slow", 2)))
    await asyncio.sleep(0.05)
    t3 = asyncio.create_task(local_seq.dispatch(_login("S-slow", 3)))

    (st2, _), (st3, _) = await asyncio.gather(t2, t3)
    assert st2 == 200
    assert st3 == 200
    session = local_store.get_session("S-slow")
    assert session is not None
    assert 2 not in session.skipped_seqs
    assert [ev["seq"] for ev in session.history] == [1, 2, 3]


@pytest.mark.asyncio
async def test_o5_o6_e7_duplicates_concurrent_and_422_and_payload_mismatch() -> None:
    compile_calls = 0

    class FlakySlowCompiler:
        async def compile_ruleset(self, ruleset: dict[str, Any]) -> dict[str, Any]:
            nonlocal compile_calls
            compile_calls += 1
            await asyncio.sleep(0.15)
            if ruleset["version"] == "BAD":
                raise CompilationError("cannot compile")
            return {"version": ruleset["version"], "default": ruleset["default"], "rules": []}

    local_store = InMemoryStore()
    local_seq = Sequencer(local_store, compiler=FlakySlowCompiler())  # type: ignore[arg-type]

    await local_seq.dispatch(_session_start("S-dup", gap_timeout_ms=150))

    # Concurrent duplicates while original seq 2 is still compiling
    ev2 = _rules_update("S-dup", 2, version="R-2")
    r_orig, r_dup1, r_dup2 = await asyncio.gather(
        local_seq.dispatch(ev2),
        local_seq.dispatch(ev2),
        local_seq.dispatch(ev2),
    )
    assert r_orig == r_dup1 == r_dup2 == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    # Same seq, different payload -> 409 PAYLOAD_MISMATCH
    ev2_diff = _rules_update("S-dup", 2, version="R-999")
    with pytest.raises(Exception) as exc:
        await local_seq.dispatch(ev2_diff)
    assert getattr(exc.value, "status_code", None) == 409
    assert getattr(exc.value, "error_code", None) == "PAYLOAD_MISMATCH"

    # Strict type mismatch in duplicate (extra field 1 vs True)
    ev3 = _login("S-dup", 3, success=True)
    ev3["extra"] = 1
    assert (await local_seq.dispatch(ev3))[0] == 200
    ev3_bool = _login("S-dup", 3, success=True)
    ev3_bool["extra"] = True
    with pytest.raises(Exception) as exc2:
        await local_seq.dispatch(ev3_bool)
    assert getattr(exc2.value, "error_code", None) == "PAYLOAD_MISMATCH"

    # 422 COMPILATION_FAILED takes seq turn and duplicate returns same 422
    ev4_bad = _rules_update("S-dup", 4, version="BAD")
    st4, body4 = await local_seq.dispatch(ev4_bad)
    assert (st4, body4) == (422, {"error": "COMPILATION_FAILED"})
    st4_dup, body4_dup = await local_seq.dispatch(ev4_bad)
    assert (st4_dup, body4_dup) == (422, {"error": "COMPILATION_FAILED"})

    # History has no duplicates and 422 took turn without adding to history
    session = local_store.get_session("S-dup")
    assert session is not None
    assert [ev["seq"] for ev in session.history] == [1, 2, 3]


@pytest.mark.asyncio
async def test_o7_c6_30_parallel_requests_across_many_sessions() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Start 6 isolated sessions
        await asyncio.gather(
            *[client.post("/decide", json=_session_start(f"S-iso-{s}", gap_timeout_ms=500)) for s in range(6)]
        )
        # Send 30 parallel requests (seqs 2..6 in reverse order per session)
        tasks = [
            client.post("/decide", json=_login(f"S-iso-{s}", seq))
            for s in range(6)
            for seq in (6, 5, 4, 3, 2)
        ]
        responses = await asyncio.gather(*tasks)

    assert len(responses) == 30
    assert all(r.status_code == 200 for r in responses)
    for s in range(6):
        sess = store.get_session(f"S-iso-{s}")
        assert sess is not None
        assert [ev["seq"] for ev in sess.history] == [1, 2, 3, 4, 5, 6]
