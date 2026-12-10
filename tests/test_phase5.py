"""Phase 5 tests covering G1-G11: pure rule engine, operators, types, Bangla NFC, nested not."""

from __future__ import annotations

import unicodedata
from typing import Any

import pytest

from app.engine import combine_matched_rules, eval_condition, eval_leaf, evaluate_ruleset


def _rule(
    rid: str,
    priority: int,
    when: dict[str, Any],
    *,
    decision: str = "HOLD",
    reason: str = "ACCOUNT_TAKEOVER",
    freeze: bool = False,
    stop: bool = False,
    enabled: bool = True,
) -> dict[str, Any]:
    return {
        "id": rid,
        "priority": priority,
        "enabled": enabled,
        "when": when,
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def test_g1_g2_g3_g4_ordering_tiebreak_enabled_stop_default_and_combine() -> None:
    ruleset = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            _rule("R-B", 10, {"all": []}, decision="HOLD", reason="MULE_ACTIVITY", stop=False),
            _rule("R-A", 10, {"all": []}, decision="APPROVE", reason="NONE", stop=False),
            _rule("R-DISABLED", 1, {"all": []}, decision="DECLINE", reason="CARD_TESTING", freeze=True, stop=True, enabled=False),
            _rule("R-C", 20, {"all": []}, decision="DECLINE", reason="ACCOUNT_TAKEOVER", freeze=True, stop=True),
            _rule("R-D", 30, {"all": []}, decision="HOLD", reason="DORMANT_REACTIVATION", stop=False),
        ],
    }
    res = evaluate_ruleset(ruleset, {"amount": 100}, {})
    # Priority 10: R-A before R-B (codepoint order); R-DISABLED skipped; R-C stops before R-D
    assert res["matched_rules"] == ["R-A", "R-B", "R-C"]
    # Strictest decision wins (DECLINE > HOLD > APPROVE)
    assert res["decision"] == "DECLINE"
    # Reasons in eval order, NONE stripped, deduped
    assert res["reason_codes"] == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
    assert res["matched_freeze"] is True

    # G3: No match -> default
    no_match = evaluate_ruleset(
        {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [_rule("R1", 1, {"any": []})]},
        {},
        {},
    )
    assert no_match == {
        "decision": "APPROVE",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "matched_freeze": False,
    }

    # G4: All matched have reason NONE -> ["NONE"]
    only_none = combine_matched_rules(
        [_rule("R1", 1, {"all": []}, decision="APPROVE", reason="NONE")],
        {"decision": "APPROVE", "reason": "NONE"},
    )
    assert only_none == ("APPROVE", ["NONE"])


def test_g5_all_any_empty_and_nested_not() -> None:
    assert eval_condition({"all": []}, {}, {}) is True
    assert eval_condition({"any": []}, {}, {}) is False
    assert eval_condition({"not": {"all": []}}, {}, {}) is False
    assert eval_condition({"not": {"any": []}}, {}, {}) is True
    # Nested not over missing fact neq -> not(False) -> True
    cond = {"not": {"fact": "f.missing", "op": "neq", "value": 5}}
    assert eval_condition(cond, {}, {}) is True


def test_g6_g7_g8_g9_g10_every_operator_matrix() -> None:
    event = {
        "amount": 5000,
        "rail": "NPSB",
        "success": True,
        "memo": "",
        "null_field": None,
    }
    facts = {
        "f.count": 10,
        "f.flag": False,
        "f.large": 10**12,  # > 32-bit int
    }

    # is_missing: present (including "" and False and 0), missing, null
    assert eval_leaf("event.memo", "is_missing", None, event, facts) is False
    assert eval_leaf("f.flag", "is_missing", None, event, facts) is False
    assert eval_leaf("event.null_field", "is_missing", None, event, facts) is True
    assert eval_leaf("event.absent", "is_missing", None, event, facts) is True
    assert eval_leaf("f.undefined_kw", "is_missing", None, event, facts) is True

    # eq / neq: present, missing, null, wrong type, bool vs number, case-sensitive no trim
    assert eval_leaf("event.rail", "eq", "NPSB", event, facts) is True
    assert eval_leaf("event.rail", "eq", "npsb", event, facts) is False
    assert eval_leaf("event.rail", "eq", "NPSB ", event, facts) is False
    assert eval_leaf("event.rail", "neq", "RTGS", event, facts) is True
    assert eval_leaf("event.absent", "neq", "RTGS", event, facts) is False
    assert eval_leaf("event.null_field", "neq", "RTGS", event, facts) is False
    assert eval_leaf("event.success", "eq", 1, event, facts) is False  # bool != int
    assert eval_leaf("event.success", "neq", 1, event, facts) is False  # wrong type -> False even for neq
    assert eval_leaf("f.flag", "eq", 0, event, facts) is False
    assert eval_leaf("f.large", "eq", 10**12, event, facts) is True

    # gt / gte / lt / lte: present, missing, null, wrong type, bool vs number
    for op, target, expected in [
        ("gt", 9, True),
        ("gt", 10, False),
        ("gte", 10, True),
        ("lt", 11, True),
        ("lte", 10, True),
    ]:
        assert eval_leaf("f.count", op, target, event, facts) is expected
        assert eval_leaf("event.absent", op, target, event, facts) is False
        assert eval_leaf("event.null_field", op, target, event, facts) is False
        assert eval_leaf("event.rail", op, target, event, facts) is False
        assert eval_leaf("event.success", op, 0, event, facts) is False  # bool is not number
        assert eval_leaf("f.count", op, True, event, facts) is False  # target bool is not number

    # in / not_in: present, missing, null, wrong type, bool vs number, empty list
    assert eval_leaf("event.rail", "in", ["NPSB", "RTGS"], event, facts) is True
    assert eval_leaf("event.rail", "not_in", ["BEFTN", "RTGS"], event, facts) is True
    assert eval_leaf("event.rail", "in", [], event, facts) is False
    assert eval_leaf("event.rail", "not_in", [], event, facts) is True
    assert eval_leaf("event.absent", "in", [], event, facts) is False
    assert eval_leaf("event.absent", "not_in", [], event, facts) is False
    assert eval_leaf("event.null_field", "not_in", ["A"], event, facts) is False
    assert eval_leaf("event.success", "in", [1, 2], event, facts) is False  # bool != 1
    assert eval_leaf("event.success", "not_in", [1, 2], event, facts) is True
    assert eval_leaf("f.count", "in", [True, "10", 10], event, facts) is True
    assert eval_leaf("f.count", "in", [True, "10"], event, facts) is False


def test_g10_contains_any_bangla_nfc_empty_and_non_string() -> None:
    # Decomposed vs composed Bangla NFC normalization (e.g. ক + ে + া vs কো / ড + ় vs ড়)
    decomposed = unicodedata.normalize("NFD", "জরুরি টাকা পাঠাও বড় ভাই")
    composed_needle = unicodedata.normalize("NFC", "বড়")
    event = {"memo": f"Urgent {decomposed} CASH"}

    assert eval_leaf("event.memo", "contains_any", [composed_needle], event, {}) is True
    assert eval_leaf("event.memo", "contains_any", ["cash"], event, {}) is True
    assert eval_leaf("event.memo", "contains_any", [], event, {}) is False
    assert eval_leaf("event.memo", "contains_any", [""], event, {}) is True  # "" matches any present string
    assert eval_leaf("event.absent", "contains_any", [""], event, {}) is False
    assert eval_leaf("event.null", "contains_any", [""], {"null": None}, {}) is False
    assert eval_leaf("event.num", "contains_any", ["1"], {"num": 123}, {}) is False
    assert eval_leaf("event.flag", "contains_any", ["true"], {"flag": True}, {}) is False


def test_g11_undefined_keyword_counts_as_missing() -> None:
    event = {"amount": 500}
    facts = {"f.out_count_10m": 2}
    assert eval_leaf("f.nonexistent_risk_score", "gt", 0, event, facts) is False
    assert eval_leaf("f.nonexistent_risk_score", "is_missing", None, event, facts) is True
