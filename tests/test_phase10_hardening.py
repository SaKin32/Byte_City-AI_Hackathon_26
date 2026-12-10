"""Phase 10: regression tests for the cancellation deadlock, compile time budget, and spec edge cases."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any

import httpx
import pytest

from app.compiler import CompilationError, RuleCompiler, validate_compiled_ast
from app.engine import eval_leaf, evaluate_ruleset
from app.sequencer import Sequencer
from app.store import InMemoryStore
from app.validation import ValidationError, validate_event

TS = "2026-12-10T23:{:02d}:00+06:00"

COMPILED = {
    "when": {"fact": "event.amount", "op": "gte", "value": 50000},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
    "stop": True,
}


def _customer(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid, "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka",
    }


def _start(sid: str, rules: list[dict[str, Any]] | None = None, capacity: int = 5) -> dict[str, Any]:
    return {
        "session_id": sid, "seq": 1, "type": "SESSION_START", "ts": TS.format(0), "received_at": TS.format(0),
        "config": {
            "night_start": TS.format(0), "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": capacity, "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
            ],
            "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules or []},
        },
    }


def _rules_update(sid: str, seq: int, text: str = "slow rule") -> dict[str, Any]:
    return {
        "session_id": sid, "seq": seq, "type": "RULES_UPDATE", "ts": TS.format(seq), "received_at": TS.format(seq),
        "rules": {
            "version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": text}],
        },
    }


def _transfer(sid: str, seq: int, amount: int, *, rail: str = "NPSB", cp: str = "X-9",
              account: str = "A-1", cust: str = "C-1") -> dict[str, Any]:
    return {
        "session_id": sid, "seq": seq, "type": "TRANSFER", "ts": TS.format(seq), "received_at": TS.format(seq),
        "customer": _customer(cust), "account_id": account, "amount": amount, "rail": rail,
        "device_id": "D-1", "geo": "Dhaka",
        "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": None},
    }


def _verdict(sid: str, seq: int, ref: int, verdict: str) -> dict[str, Any]:
    return {"session_id": sid, "seq": seq, "type": "ANALYST_VERDICT", "ts": TS.format(seq),
            "received_at": TS.format(seq), "ref_seq": ref, "verdict": verdict}


def _slow_compiler(delay: float = 0.4) -> RuleCompiler:
    compiler = RuleCompiler()

    async def slow(_text: str) -> dict[str, Any]:
        await asyncio.sleep(delay)
        return copy.deepcopy(COMPILED)

    compiler._compile_single_text = slow  # type: ignore[method-assign]
    return compiler


# --- 1. Cancellation can no longer deadlock a night -------------------------------------------


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_cancel_shared_compile() -> None:
    compiler = _slow_compiler()
    rule = {"id": "R1", "priority": 1, "enabled": True, "text": "same text"}
    original = asyncio.create_task(compiler.compile_rule(rule))
    await asyncio.sleep(0.05)
    duplicate = asyncio.create_task(compiler.compile_rule(rule))
    await asyncio.sleep(0.05)
    duplicate.cancel()
    result = await original
    assert result["then"]["decision"] == "DECLINE"


@pytest.mark.asyncio
async def test_duplicate_rules_update_during_compile_keeps_night_alive() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_slow_compiler(0.4))
    sid = "S-DUP-RU"
    assert (await seqr.dispatch(_start(sid)))[0] == 200

    ru = _rules_update(sid, 2)
    first = asyncio.create_task(seqr.dispatch(copy.deepcopy(ru)))
    await asyncio.sleep(0.05)
    dups = [asyncio.create_task(seqr.dispatch(copy.deepcopy(ru))) for _ in range(5)]
    nxt = asyncio.create_task(seqr.dispatch(_transfer(sid, 3, 60000)))
    results = await asyncio.wait_for(asyncio.gather(first, *dups, nxt), timeout=4)

    assert all(r == results[0] for r in results[:6])
    assert results[0][0] == 200 and results[0][1]["decision"] == "ACK"
    status, body = results[6]
    assert status == 200 and body["decision"] == "DECLINE" and body["matched_rules"] == ["R-1"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]


@pytest.mark.asyncio
async def test_cancelled_request_releases_its_slot() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_slow_compiler(1.0))
    sid = "S-CANCEL"
    assert (await seqr.dispatch(_start(sid)))[0] == 200

    ru_task = asyncio.create_task(seqr.dispatch(_rules_update(sid, 2)))
    await asyncio.sleep(0.05)
    ru_task.cancel()  # e.g. server shutdown / client abort mid-compile
    with pytest.raises(asyncio.CancelledError):
        await ru_task
    session = store.get_session(sid)
    assert session is not None and 2 not in session.pending and 2 not in session.in_processing

    # The night must not hang: seq 3 gives up seq 2 after the gap timeout and proceeds.
    t0 = time.monotonic()
    status, body = await asyncio.wait_for(seqr.dispatch(_transfer(sid, 3, 100)), timeout=4)
    assert status == 200 and body["decision"] == "APPROVE"
    assert time.monotonic() - t0 < 2.5


# --- 2. Compile budget fits inside the 8 s request limit --------------------------------------


@pytest.mark.asyncio
async def test_compile_retries_respect_total_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "m")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "m2")
    compiler = RuleCompiler(total_budget_s=1.0)
    calls: list[str] = []

    async def hang(_self: RuleCompiler, _key: str, model: str, _text: str) -> dict[str, Any]:
        calls.append(model)
        await asyncio.sleep(10)
        raise AssertionError("unreachable")

    monkeypatch.setattr(RuleCompiler, "_call_gemini", hang)
    t0 = time.monotonic()
    with pytest.raises(CompilationError):
        await compiler._compile_single_text("anything")
    assert time.monotonic() - t0 < 1.3
    assert len(calls) == 1  # budget spent; no further attempts started


def test_default_budget_leaves_headroom_under_8s() -> None:
    assert RuleCompiler().total_budget_s <= 6.0


@pytest.mark.asyncio
async def test_api_key_sent_in_header_not_url(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        seen["url"] = url
        seen["headers"] = kwargs.get("headers", {})
        body = {"candidates": [{"content": {"parts": [
            {"text": "thinking...", "thought": True},
            {"text": '{"when":{"all":[]},"then":{"decision":"APPROVE","reason":"NONE"},"stop":false}'},
        ]}}]}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    ast = await RuleCompiler()._call_gemini("SECRET-KEY", "models/m", "rule")
    assert "SECRET-KEY" not in seen["url"] and seen["url"].endswith("/models/m:generateContent")
    assert seen["headers"]["x-goog-api-key"] == "SECRET-KEY"
    assert ast["when"] == {"all": []}  # thought part ignored


# --- 3. Rule language edge cases ---------------------------------------------------------------


def test_typed_mismatch_values_compile_and_evaluate_false() -> None:
    ast = validate_compiled_ast({
        "when": {"any": [
            {"fact": "event.amount", "op": "gt", "value": "7000"},
            {"fact": "event.amount", "op": "in", "value": "7000"},
            {"fact": "event.memo", "op": "contains_any", "value": [1, "cash"]},
        ]},
        "then": {"decision": "HOLD", "reason": "NONE"}, "stop": False,
    })
    event = {"type": "TRANSFER", "amount": 9000, "memo": "no"}
    assert evaluate_ruleset({"default": {"decision": "APPROVE", "reason": "NONE"},
                             "rules": [{"id": "r", "priority": 1, "enabled": True, **ast}]},
                            event, {})["decision"] == "APPROVE"
    event["memo"] = "CASH now"
    assert eval_leaf("event.memo", "contains_any", [1, "cash"], event, {}) is True


def test_integral_floats_normalised_to_int() -> None:
    ast = validate_compiled_ast({
        "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 50000.0},
                         {"fact": "event.amount", "op": "in", "value": [1.0, 2.5]}]},
        "then": {"decision": "DECLINE", "reason": "NONE", "freeze": False}, "stop": True,
    })
    leaves = ast["when"]["all"]
    assert type(leaves[0]["value"]) is int and leaves[1]["value"] == [1, 2.5]
    assert type(leaves[1]["value"][0]) is int


@pytest.mark.parametrize("path", ["event.seq", "event.ts", "event.session_id", "event.received_at",
                                  "event.customer", "event.counterparty", "event.config"])
def test_event_paths_outside_keyword_table_are_missing(path: str) -> None:
    event = {"seq": 5, "ts": "x", "session_id": "S", "received_at": "y", "customer": {"id": "C"},
             "counterparty": {"account_id": "X"}, "config": {}}
    assert eval_leaf(path, "is_missing", None, event, {}) is True
    assert eval_leaf(path, "neq", "zzz", event, {}) is False


def test_empty_string_event_field_is_present() -> None:
    assert eval_leaf("event.memo", "is_missing", None, {"memo": ""}, {}) is False
    assert eval_leaf("event.memo", "eq", "", {"memo": ""}, {}) is True


@pytest.mark.parametrize("bad_ts", ["2026-12-10T23:00:00+06:00\n", "2026-12-10T23:00:00+06:00 ",
                                    "2026-12-10T23:00:00Z", "2026-12-10T23:00:00.5+06:00",
                                    "2026-02-30T23:00:00+06:00", "2026-12-10 23:00:00+06:00"])
def test_malformed_timestamps_rejected(bad_ts: str) -> None:
    ev = _transfer("S", 2, 100)
    ev["ts"] = bad_ts
    with pytest.raises(ValidationError) as exc:
        validate_event(ev, session_exists=True, session_accounts={"A-1"})
    assert (exc.value.status_code, exc.value.error_code) == (400, "INVALID_FIELD")


def test_first_seen_trailing_newline_rejected() -> None:
    ev = _transfer("S", 2, 100)
    ev["counterparty"]["first_seen"] = "2026-01-01\n"
    with pytest.raises(ValidationError):
        validate_event(ev, session_exists=True, session_accounts={"A-1"})


# --- 4. Ledger / pipeline scenarios over the real sequencer -------------------------------------


def _stub_compiler(table: dict[str, dict[str, Any]]) -> RuleCompiler:
    compiler = RuleCompiler()

    async def by_text(text: str) -> dict[str, Any]:
        if text not in table:
            raise CompilationError("unknown")
        return copy.deepcopy(table[text])

    compiler._compile_single_text = by_text  # type: ignore[method-assign]
    return compiler


HOLD_BIG = {"when": {"fact": "event.amount", "op": "gte", "value": 500},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}


@pytest.mark.asyncio
async def test_hold_capacity_verdicts_and_internal_credit() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_stub_compiler({"hold big": HOLD_BIG}))
    sid = "S-LEDGER"
    rules = [{"id": "H", "priority": 1, "enabled": True, "text": "hold big"}]
    assert (await seqr.dispatch(_start(sid, rules, capacity=1)))[1]["decision"] == "ACK"

    s, b = await seqr.dispatch(_transfer(sid, 2, 1000, rail="INTERNAL", cp="A-2"))
    assert (b["decision"], b["balance_after"]) == ("HOLD", 99000)
    s, b = await seqr.dispatch(_transfer(sid, 3, 1000, rail="INTERNAL", cp="A-2"))
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b["matched_rules"] == ["H"] and b["balance_after"] == 98000
    assert store.get_session(sid).accounts["A-2"] == 2000  # approved INTERNAL credited now

    await seqr.dispatch(_verdict(sid, 4, 2, "LEGIT"))  # captured + credits receiver
    assert store.get_session(sid).accounts == {"A-1": 98000, "A-2": 3000}
    await seqr.dispatch(_verdict(sid, 5, 2, "FRAUD"))  # already resolved: no money effect
    assert store.get_session(sid).accounts == {"A-1": 98000, "A-2": 3000}
    # ...but FRAUD on a TRANSFER still confirms the payee
    assert "A-2" in store.get_session(sid).confirmed_fraud_payees


@pytest.mark.asyncio
async def test_fraud_verdict_releases_hold_and_future_ref_is_noop() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_stub_compiler({"hold big": HOLD_BIG}))
    sid = "S-FRAUD"
    await seqr.dispatch(_start(sid, [{"id": "H", "priority": 1, "enabled": True, "text": "hold big"}]))
    await seqr.dispatch(_verdict(sid, 2, 3, "FRAUD"))  # refers to the future: nothing
    s, b = await seqr.dispatch(_transfer(sid, 3, 4000))
    assert (b["decision"], b["balance_after"]) == ("HOLD", 96000)
    assert store.get_session(sid).confirmed_fraud_payees == set()
    await seqr.dispatch(_verdict(sid, 4, 3, "FRAUD"))
    assert store.get_session(sid).accounts["A-1"] == 100000


@pytest.mark.asyncio
async def test_failed_session_start_uses_default_and_duplicate_repeats_422() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_stub_compiler({}))
    sid = "S-422"
    start = _start(sid, [{"id": "X", "priority": 1, "enabled": True, "text": "untranslatable"}])
    start["config"]["rules"]["default"] = {"decision": "HOLD", "reason": "NONE"}
    assert await seqr.dispatch(copy.deepcopy(start)) == (422, {"error": "COMPILATION_FAILED"})
    assert await seqr.dispatch(copy.deepcopy(start)) == (422, {"error": "COMPILATION_FAILED"})
    s, b = await seqr.dispatch(_transfer(sid, 2, 100))
    assert (s, b["decision"], b["matched_rules"], b["facts"]) == (200, "HOLD", [], {})


@pytest.mark.asyncio
async def test_rush_on_one_account_never_overdraws() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_stub_compiler({}))
    sid = "S-RUSH"
    await seqr.dispatch(_start(sid))
    # A-2 holds 1000; 30 concurrent 100-Taka cash-outs, delivered in reverse order.
    events = []
    for seq in range(2, 32):
        ev = _transfer(sid, seq, 100, account="A-2", cust="C-2")
        events.append(ev)
    results = await asyncio.gather(*(seqr.dispatch(e) for e in reversed(events)))
    decisions = [b["decision"] for _, b in results]
    assert decisions.count("APPROVE") == 10
    assert store.get_session(sid).accounts["A-2"] == 0
    by_seq = sorted(zip((e["seq"] for e in reversed(events)), results))
    assert [b["reason_codes"] for _, (_, b) in by_seq][10:] == [["INSUFFICIENT_FUNDS"]] * 20


@pytest.mark.asyncio
async def test_stale_and_mismatch_after_gap_giveup() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_stub_compiler({}))
    sid = "S-GAP"
    await seqr.dispatch(_start(sid))
    s, _ = await seqr.dispatch(_transfer(sid, 3, 100))  # seq 2 lost -> given up after 1.5 s
    assert s == 200
    with pytest.raises(ValidationError) as exc:
        await seqr.dispatch(_transfer(sid, 2, 100))
    assert exc.value.error_code == "STALE_SEQ"
    changed = _transfer(sid, 3, 999)
    with pytest.raises(ValidationError) as exc:
        await seqr.dispatch(changed)
    assert (exc.value.status_code, exc.value.error_code) == (409, "PAYLOAD_MISMATCH")


@pytest.mark.asyncio
async def test_invalid_event_does_not_take_its_turn() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store, compiler=_stub_compiler({}))
    sid = "S-INV"
    await seqr.dispatch(_start(sid))
    bad = _transfer(sid, 2, 100)
    bad["amount"] = 0
    with pytest.raises(ValidationError):
        await seqr.dispatch(bad)
    s, b = await seqr.dispatch(_transfer(sid, 2, 100))  # valid copy later takes seq 2
    assert s == 200 and b["balance_after"] == 99900
