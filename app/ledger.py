"""Bank ledger state, balances, holds, freezes, verdicts, and decision pipeline (P1-P5, M1-M8)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app import engine, features
from app.store import SessionState
from app.validation import MONEY_IN_TYPES, MONEY_TYPES

ACK_RESPONSE: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def _build_explanation(
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    facts: dict[str, Any],
    note: str = "",
) -> str:
    reasons_str = ", ".join(reason_codes)
    if matched_rules:
        rules_str = ", ".join(matched_rules)
        facts_str = ", ".join(f"{k}={facts[k]}" for k in facts)
        base = f"{decision} by {rules_str} ({reasons_str})"
        if facts_str:
            base += f"; facts: {facts_str}"
        if note:
            base += f" [{note}]"
        return base + "."
    if note:
        return f"{decision} ({reasons_str}): {note}."
    return f"{decision} ({reasons_str})."


def _handle_analyst_verdict(session: SessionState, event: dict[str, Any]) -> None:
    ref_seq: int = event["ref_seq"]
    verdict: str = event["verdict"]

    # M6: Only open HOLDs have a money effect.
    hold = session.open_holds.pop(ref_seq, None)
    if hold is not None:
        if verdict == "FRAUD":
            session.accounts[hold["account_id"]] += hold["amount"]
        elif verdict == "LEGIT":
            if hold["is_internal"] and hold["receiver_account_id"] is not None:
                session.accounts[hold["receiver_account_id"]] += hold["amount"]

    # M7: FRAUD verdict on any processed TRANSFER confirms payee as fraudster.
    if verdict == "FRAUD":
        ref_event = session.processed_events_by_seq.get(ref_seq)
        if ref_event is not None and ref_event["type"] == "TRANSFER":
            session.confirmed_fraud_payees.add(ref_event["counterparty"]["account_id"])


def process_event(
    session: SessionState,
    cleaned_event: dict[str, Any],
    compiled_ruleset: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute the synchronous bank pipeline for a validated, in-order event."""
    seq: int = cleaned_event["seq"]
    event_type: str = cleaned_event["type"]

    if event_type in ("SESSION_START", "RULES_UPDATE"):
        if compiled_ruleset is not None:
            session.active_ruleset = compiled_ruleset
        session.history.append(cleaned_event)
        session.processed_events_by_seq[seq] = cleaned_event
        return 200, dict(ACK_RESPONSE)

    if event_type == "ANALYST_VERDICT":
        _handle_analyst_verdict(session, cleaned_event)
        session.history.append(cleaned_event)
        session.processed_events_by_seq[seq] = cleaned_event
        return 200, dict(ACK_RESPONSE)

    if event_type not in MONEY_TYPES:
        session.history.append(cleaned_event)
        session.processed_events_by_seq[seq] = cleaned_event
        return 200, dict(ACK_RESPONSE)

    account_id: str = cleaned_event["account_id"]
    amount: int = cleaned_event["amount"]

    # Step 1: Money coming in (credited even into frozen account; no rules).
    if event_type in MONEY_IN_TYPES:
        session.accounts[account_id] += amount
        balance_after = session.accounts[account_id]
        session.history.append(cleaned_event)
        session.processed_events_by_seq[seq] = cleaned_event
        return 200, {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_after,
            "facts": {},
            "explanation": _build_explanation(
                "APPROVE", ["NONE"], [], {}, note=f"credited {amount} to {account_id}"
            ),
        }

    # Step 2: Frozen source account.
    if account_id in session.frozen_accounts:
        balance_after = session.accounts[account_id]
        session.history.append(cleaned_event)
        session.processed_events_by_seq[seq] = cleaned_event
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_after,
            "facts": {},
            "explanation": _build_explanation(
                "DECLINE", ["ACCOUNT_FROZEN"], [], {}, note=f"account {account_id} is frozen"
            ),
        }

    # Step 3: Insufficient available balance.
    available = session.accounts[account_id]
    if available < amount:
        session.history.append(cleaned_event)
        session.processed_events_by_seq[seq] = cleaned_event
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": available,
            "facts": {},
            "explanation": _build_explanation(
                "DECLINE",
                ["INSUFFICIENT_FUNDS"],
                [],
                {},
                note=f"available {available} < amount {amount}",
            ),
        }

    # Step 4: Rule engine.
    ruleset = session.active_ruleset or {
        "version": "",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [],
    }
    required_facts = features.extract_required_facts(ruleset)
    computed_facts = features.compute_facts(session, cleaned_event, required_facts)
    eval_res = engine.evaluate_ruleset(ruleset, cleaned_event, computed_facts)

    decision: str = eval_res["decision"]
    reason_codes: list[str] = list(eval_res["reason_codes"])
    matched_rules: list[str] = list(eval_res["matched_rules"])
    matched_freeze: bool = bool(eval_res.get("matched_freeze", False))

    # Step 5: Hold capacity check (Dhaka clock date + hour of event ts).
    dt = datetime.fromisoformat(cleaned_event["ts"])
    hour_key = (dt.date(), dt.hour)
    capacity_note = ""
    if decision == "HOLD":
        used = session.hold_capacity_used.get(hour_key, 0)
        if used >= session.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            capacity_note = "hold capacity exceeded"

    # Step 6: Freeze action if final DECLINE and any matched DECLINE rule had freeze=true.
    actions: list[dict[str, str]] = []
    if decision == "DECLINE" and matched_freeze:
        actions = [{"type": "FREEZE", "account_id": account_id}]
        session.frozen_accounts.add(account_id)

    # Step 7: Apply money effect and set balance_after.
    if decision == "APPROVE":
        session.accounts[account_id] -= amount
        if event_type == "TRANSFER" and cleaned_event["rail"] == "INTERNAL":
            session.accounts[cleaned_event["counterparty"]["account_id"]] += amount
    elif decision == "HOLD":
        session.accounts[account_id] -= amount
        session.hold_capacity_used[hour_key] = session.hold_capacity_used.get(hour_key, 0) + 1
        is_internal = event_type == "TRANSFER" and cleaned_event["rail"] == "INTERNAL"
        session.open_holds[seq] = {
            "account_id": account_id,
            "amount": amount,
            "is_internal": is_internal,
            "receiver_account_id": cleaned_event["counterparty"]["account_id"] if is_internal else None,
        }

    balance_after = session.accounts[account_id]
    session.history.append(cleaned_event)
    session.processed_events_by_seq[seq] = cleaned_event

    return 200, {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "facts": computed_facts,
        "explanation": _build_explanation(
            decision, reason_codes, matched_rules, computed_facts, note=capacity_note
        ),
    }
