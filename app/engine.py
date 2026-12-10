"""Pure-function fraud rule engine (Phase 5 implements full operator semantics)."""

from __future__ import annotations

from typing import Any

DECISION_SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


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
    """Phase 1 stub for rule evaluation (Phase 5 implements full logic)."""
    default_outcome = compiled_ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
    decision, reason_codes = combine_matched_rules([], default_outcome)
    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": [],
        "matched_freeze": False,
    }
