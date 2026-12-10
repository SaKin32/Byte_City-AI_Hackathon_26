"""Pure-function fraud rule engine (G1-G11)."""

from __future__ import annotations

import unicodedata
from typing import Any

DECISION_SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
_MISSING = object()


def _is_int(val: Any) -> bool:
    """Strict integer check: booleans are NOT numbers (G8)."""
    return type(val) is int


def _strict_eq(a: Any, b: Any) -> bool:
    """Strict JSON primitive equality: bool != int, strings exact."""
    return type(a) is type(b) and a == b


# Rule Language §2 "Event fields": the only event.<path> keywords. Anything else
# (event.seq, event.ts, event.session_id, event.customer as a whole, ...) counts as missing.
EVENT_FIELD_KEYWORDS = frozenset(
    {
        "event.type", "event.amount", "event.account_id",
        "event.customer.id", "event.customer.segment", "event.customer.age_band",
        "event.customer.account_age_days", "event.customer.last_active_days",
        "event.customer.avg_monthly_out", "event.customer.home_geo",
        "event.geo", "event.device_id", "event.rail", "event.memo",
        "event.counterparty.account_id", "event.counterparty.bank",
        "event.counterparty.name", "event.counterparty.first_seen",
        "event.agent_id", "event.card_id",
        "event.merchant.id", "event.merchant.category", "event.merchant.country",
        "event.entry_mode", "event.biller_category", "event.source", "event.source_country",
        "event.success", "event.old_device_id", "event.new_device_id", "event.method",
        "event.beneficiary.account_id", "event.beneficiary.bank", "event.beneficiary.name",
        "event.ref_seq", "event.verdict",
    }
)


def _resolve_fact(fact_name: str, event: dict[str, Any], facts: dict[str, Any]) -> Any:
    """Resolve event.<path> or computed fact; return _MISSING if absent, null, or undefined."""
    if fact_name.startswith("event."):
        if fact_name not in EVENT_FIELD_KEYWORDS:
            return _MISSING
        cur: Any = event
        for part in fact_name.split(".")[1:]:
            if not isinstance(cur, dict) or part not in cur:
                return _MISSING
            cur = cur[part]
        return _MISSING if cur is None else cur

    if fact_name not in facts:
        return _MISSING
    val = facts[fact_name]
    return _MISSING if val is None else val


def eval_leaf(
    fact_name: str,
    op: str,
    target: Any,
    event: dict[str, Any],
    facts: dict[str, Any],
) -> bool:
    """Evaluate a single leaf condition with strict types and missing-fact semantics."""
    val = _resolve_fact(fact_name, event, facts)

    if op == "is_missing":
        return val is _MISSING

    if val is _MISSING:
        return False

    if op == "eq":
        return _strict_eq(val, target)

    if op == "neq":
        if type(val) is not type(target):
            return False
        return val != target

    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_int(val) and _is_int(target)):
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        return val <= target

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_eq(val, el) for el in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return not any(_strict_eq(val, el) for el in target)

    if op == "contains_any":
        if type(val) is not str or not isinstance(target, list):
            return False
        norm_val = unicodedata.normalize("NFC", val).lower()
        for el in target:
            if type(el) is str:
                norm_el = unicodedata.normalize("NFC", el).lower()
                if norm_el in norm_val:
                    return True
        return False

    return False


def eval_condition(
    condition: dict[str, Any],
    event: dict[str, Any],
    facts: dict[str, Any],
) -> bool:
    """Recursively evaluate all / any / not / leaf condition nodes."""
    if "all" in condition:
        return all(eval_condition(c, event, facts) for c in condition["all"])
    if "any" in condition:
        return any(eval_condition(c, event, facts) for c in condition["any"])
    if "not" in condition:
        return not eval_condition(condition["not"], event, facts)
    if "fact" in condition and "op" in condition:
        return eval_leaf(condition["fact"], condition["op"], condition.get("value"), event, facts)
    return False


def combine_matched_rules(
    matched: list[dict[str, Any]],
    default_outcome: dict[str, str],
) -> tuple[str, list[str]]:
    """Combine matched rule outcomes (G4 [DECIDE]): strictest decision, ordered deduped reasons."""
    if not matched:
        reason = default_outcome.get("reason", "NONE")
        return default_outcome["decision"], [reason] if reason else ["NONE"]

    best_decision = max(
        (r["then"]["decision"] for r in matched),
        key=lambda d: DECISION_SEVERITY.get(d, -1),
    )

    seen: set[str] = set()
    reasons: list[str] = []
    for rule in matched:
        reason = rule["then"].get("reason", "NONE")
        if reason and reason != "NONE" and reason not in seen:
            seen.add(reason)
            reasons.append(reason)

    if not reasons:
        reasons = ["NONE"]
    return best_decision, reasons


def evaluate_ruleset(
    compiled_ruleset: dict[str, Any],
    event: dict[str, Any],
    facts: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate enabled rules in (priority, id) order; return decision, reasons, ids, freeze."""
    default_outcome = compiled_ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
    enabled_rules = [r for r in compiled_ruleset.get("rules", []) if r.get("enabled", True)]
    ordered_rules = sorted(enabled_rules, key=lambda r: (r["priority"], r["id"]))

    matched_objs: list[dict[str, Any]] = []
    matched_ids: list[str] = []

    for rule in ordered_rules:
        if eval_condition(rule["when"], event, facts):
            matched_objs.append(rule)
            matched_ids.append(rule["id"])
            if rule.get("stop"):
                break

    decision, reason_codes = combine_matched_rules(matched_objs, default_outcome)
    matched_freeze = any(
        bool(r["then"].get("freeze", False))
        for r in matched_objs
        if r["then"]["decision"] == "DECLINE"
    )

    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_ids,
        "matched_freeze": matched_freeze,
    }
