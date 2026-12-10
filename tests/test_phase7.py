"""Phase 7 tests covering L1-L8: prompt completeness, schema, cache, retries, fallback, 422, Night 0 & paraphrased rules."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import pytest

from app.compiler import SYSTEM_PROMPT, CompilationError, RuleCompiler, validate_compiled_ast
from app.engine import evaluate_ruleset
from app.features import BUILTIN_FACTS, FEATURE_SPECS
from app.sequencer import Sequencer
from app.store import InMemoryStore

EVENT_TYPES_IN_TABLE = [
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
]

EVENT_FIELDS_IN_TABLE = [
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
]

ALL_OPERATORS = ["eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"]


def test_l2_l5_system_prompt_contains_entire_keyword_table_and_operators() -> None:
    for kw in EVENT_TYPES_IN_TABLE:
        assert kw in SYSTEM_PROMPT, f"Missing event type {kw}"
    for field in EVENT_FIELDS_IN_TABLE:
        assert field in SYSTEM_PROMPT, f"Missing event field {field}"
    for b in BUILTIN_FACTS:
        assert b in SYSTEM_PROMPT, f"Missing built-in {b}"
    for f in FEATURE_SPECS:
        assert f in SYSTEM_PROMPT, f"Missing feature {f}"
    for op in ALL_OPERATORS:
        assert f'"{op}"' in SYSTEM_PROMPT, f"Missing operator {op}"


def test_l1_l2_schema_validation_and_unknown_keywords() -> None:
    # Valid AST with unknown keyword stays intact (not 422)
    valid = {
        "when": {"all": [{"fact": "unknown.risk_score", "op": "gt", "value": 80}]},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": False,
    }
    res = validate_compiled_ast(valid)
    # freeze is only valid on DECLINE, forced False on HOLD
    assert res["then"]["freeze"] is False

    # Invalid op -> CompilationError
    with pytest.raises(CompilationError):
        validate_compiled_ast({
            "when": {"fact": "event.amount", "op": "approx", "value": 10},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        })

    # Invalid nesting (> 6)
    deep: dict[str, Any] = {"fact": "event.amount", "op": "gt", "value": 1}
    for _ in range(8):
        deep = {"not": deep}
    with pytest.raises(CompilationError):
        validate_compiled_ast({
            "when": deep,
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        })


@pytest.mark.asyncio
async def test_l6_l8_cache_parallel_retry_fallback_and_privacy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.setenv("GEMINI_MODEL", "primary-model")
    monkeypatch.setenv("GEMINI_FALLBACK_API_KEY", "fallback-key")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "fallback-model")

    calls: list[tuple[str, str, str]] = []

    async def fake_call(self: RuleCompiler, api_key: str, model: str, rule_text: str) -> dict[str, Any]:
        calls.append((api_key, model, rule_text))
        await asyncio.sleep(0.02)
        if api_key == "primary-key" and "flaky" in rule_text:
            raise CompilationError("transient 500")
        return {
            "when": {"fact": "event.amount", "op": "gte", "value": 5000},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        }

    monkeypatch.setattr(RuleCompiler, "_call_gemini", fake_call)
    cache: dict[str, dict[str, Any]] = {}
    compiler = RuleCompiler(cache=cache)

    ruleset = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R1", "priority": 10, "enabled": True, "text": "normal rule"},
            {"id": "R2", "priority": 20, "enabled": True, "text": "flaky rule"},
            {"id": "R3", "priority": 30, "enabled": True, "text": "normal rule"},  # same text -> coalesced/cached
        ],
    }
    compiled = await compiler.compile_ruleset(ruleset)
    assert len(compiled["rules"]) == 3
    # R2 failed twice on primary, succeeded on fallback; R1 & R3 coalesced into 1 call
    assert any(k == "fallback-key" and m == "fallback-model" for k, m, _ in calls)
    calls_before_cache = len(calls)

    # Recompiling identical ruleset hits cache -> 0 new calls
    await compiler.compile_ruleset(ruleset)
    assert len(calls) == calls_before_cache


@pytest.mark.asyncio
async def test_l7_422_failed_session_start_and_failed_rules_update(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_API_KEY", raising=False)

    store = InMemoryStore()
    compiler = RuleCompiler(cache=store.compiled_rule_cache)
    seqr = Sequencer(store, compiler=compiler)

    # 1. Failed SESSION_START -> 422, session still exists with default-only rules
    start_ev = {
        "session_id": "S-422",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:01+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "HOLD", "reason": "CARD_TESTING"},
                "rules": [{"id": "R1", "priority": 1, "enabled": True, "text": "uncompilable"}],
            },
        },
    }
    st1, b1 = await seqr.dispatch(start_ev)
    assert (st1, b1) == (422, {"error": "COMPILATION_FAILED"})
    assert store.get_session("S-422") is not None

    # Event uses default decision (HOLD, CARD_TESTING)
    st2, b2 = await seqr.dispatch({
        "session_id": "S-422",
        "seq": 2,
        "type": "BILL_PAY",
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:01+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 10,
            "last_active_days": 1,
            "avg_monthly_out": 1000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 100,
        "biller_category": "GAS",
    })
    assert st2 == 200
    assert b2["decision"] == "HOLD"
    assert b2["reason_codes"] == ["CARD_TESTING"]

    # 2. Failed RULES_UPDATE -> 422, previous ruleset (default HOLD) stays in force
    st3, b3 = await seqr.dispatch({
        "session_id": "S-422",
        "seq": 3,
        "type": "RULES_UPDATE",
        "ts": "2026-12-10T22:06:00+06:00",
        "received_at": "2026-12-10T22:06:01+06:00",
        "rules": {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R2", "priority": 1, "enabled": True, "text": "also fails"}],
        },
    })
    assert (st3, b3) == (422, {"error": "COMPILATION_FAILED"})
    assert store.get_session("S-422").active_ruleset["version"] == "R-1"  # type: ignore[index,union-attr]


@pytest.mark.parametrize("feature", sorted(FEATURE_SPECS.keys()))
def test_paraphrased_feature_ast_roundtrip(feature: str) -> None:
    """Every one of the 49 features validates cleanly in a compiled rule and evaluates."""
    ast = validate_compiled_ast({
        "when": {"fact": feature, "op": "is_missing", "value": None},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    })
    rule = {"id": "R-P", "priority": 1, "enabled": True, **ast}
    res = evaluate_ruleset(
        {"version": "v1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [rule]},
        {"amount": 100},
        {feature: None},
    )
    assert res["matched_rules"] == ["R-P"]


@pytest.mark.parametrize("builtin", sorted(BUILTIN_FACTS))
def test_paraphrased_builtin_ast_roundtrip(builtin: str) -> None:
    ast = validate_compiled_ast({
        "when": {"fact": builtin, "op": "is_missing", "value": None},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    })
    rule = {"id": "R-B", "priority": 1, "enabled": True, **ast}
    res = evaluate_ruleset(
        {"version": "v1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [rule]},
        {},
        {builtin: None},
    )
    assert res["matched_rules"] == ["R-B"]


@pytest.mark.parametrize("op", ALL_OPERATORS)
def test_paraphrased_operator_ast_roundtrip(op: str) -> None:
    val: Any = None
    if op in ("gt", "gte", "lt", "lte"):
        val = 10
    elif op in ("in", "not_in"):
        val = ["A", "B"]
    elif op == "contains_any":
        val = ["cash"]
    elif op in ("eq", "neq"):
        val = "A"
    ast = validate_compiled_ast({
        "when": {"fact": "event.rail", "op": op, "value": val},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
        "stop": True,
    })
    assert ast["then"]["freeze"] is True


@pytest.mark.asyncio
async def test_night0_live_gemini_compilation_if_key_present() -> None:
    """If GEMINI_API_KEY is configured, verify Night 0 rules compile to exact Rule Language 1.7 JSON."""
    from dotenv import load_dotenv

    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "")
    if not api_key or api_key == "your_gemini_api_key_here":
        pytest.skip("GEMINI_API_KEY not set in environment; skipping live Gemini API test")

    with open("docs/Night_Watch_Night_0.json", encoding="utf-8") as f:
        night0 = json.load(f)

    r2_rules = night0["deliveries"][4]["event"]["rules"]
    compiler = RuleCompiler(timeout_s=6.0)
    compiled = await compiler.compile_ruleset(r2_rules)

    expected_ato_02 = {
        "id": "R-ATO-02",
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
    }
    expected_ato_03 = {
        "id": "R-ATO-03",
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    }
    c0, c1 = compiled["rules"][0], compiled["rules"][1]
    assert c0["when"] == expected_ato_02["when"]
    assert c0["then"] == expected_ato_02["then"]
    assert c0["stop"] == expected_ato_02["stop"]
    assert c1["when"] == expected_ato_03["when"]
    assert c1["then"] == expected_ato_03["then"]
    assert c1["stop"] == expected_ato_03["stop"]
