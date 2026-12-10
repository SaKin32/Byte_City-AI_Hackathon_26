"""Phase 6 tests covering Section 7, F1-F6, P6, all 8 built-in facts and all 49 f.* features."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from app.features import BUILTIN_FACTS, FEATURE_SPECS, compute_facts, extract_required_facts
from app.ledger import process_event
from app.store import SessionState

BASE_TS = datetime.fromisoformat("2026-12-10T23:00:00+06:00")


def _ts_offset(minutes: int = 0, seconds: int = 0) -> str:
    return (BASE_TS - timedelta(minutes=minutes, seconds=seconds)).isoformat()


def _cust(cid: str = "C-1", avg_out: int = 20000, home_geo: str = "Dhaka") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": avg_out,
        "home_geo": home_geo,
    }


def _make_ev(
    ev_type: str,
    *,
    ts: str,
    seq: int = 1,
    acc: str = "A-1",
    cid: str = "C-1",
    amount: int | None = 500,
    card_id: str = "CARD-1",
    device_id: str = "DEV-1",
    cp_acc: str = "X-1",
    agent_id: str = "AG-1",
    success: bool = False,
    first_seen: str | None = None,
    memo: str | None = "hello",
    method: str = "SMS_OTP",
    new_device_id: str = "DEV-NEW",
    geo: str = "Dhaka",
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": "S-1",
        "seq": seq,
        "type": ev_type,
        "ts": ts,
        "received_at": ts,
        "customer": _cust(cid),
    }
    if ev_type in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"):
        ev["account_id"] = acc
        if amount is not None:
            ev["amount"] = amount
    if ev_type == "TRANSFER":
        ev["rail"] = "NPSB"
        ev["device_id"] = device_id
        ev["geo"] = geo
        ev["counterparty"] = {"account_id": cp_acc, "bank": "B", "name": "N", "first_seen": first_seen}
        if memo is not None:
            ev["memo"] = memo
    elif ev_type == "MFS_CASHOUT":
        ev["agent_id"] = agent_id
        ev["geo"] = geo
        if memo is not None:
            ev["memo"] = memo
    elif ev_type == "CARD_TXN":
        ev["card_id"] = card_id
        ev["merchant"] = {"id": "M-1", "category": "GROCERY", "country": "BD"}
        ev["entry_mode"] = "POS"
    elif ev_type == "BILL_PAY":
        ev["biller_category"] = "ELECTRICITY"
    elif ev_type == "LOGIN":
        ev["device_id"] = device_id
        ev["geo"] = geo
        ev["success"] = success
    elif ev_type == "PASSWORD_RESET":
        ev["device_id"] = device_id
        ev["method"] = method
    elif ev_type == "DEVICE_CHANGE":
        ev["old_device_id"] = "DEV-OLD"
        ev["new_device_id"] = new_device_id
    elif ev_type == "BENEFICIARY_ADD":
        ev["beneficiary"] = {"account_id": cp_acc, "bank": "B", "name": "N"}
    return ev


def test_feature_count_matches_pdf() -> None:
    assert len(BUILTIN_FACTS) == 8
    assert len(FEATURE_SPECS) == 49


def test_section7_all_8_builtin_facts() -> None:
    sess = SessionState(session_id="S-1")
    sess.accounts["A-1"] = 75000
    sess.confirmed_fraud_payees.add("X-FRAUD")
    sess.history.append(
        _make_ev("BENEFICIARY_ADD", ts=_ts_offset(minutes=12, seconds=45), seq=2, cid="C-1", cp_acc="X-FRAUD")
    )

    tr = _make_ev(
        "TRANSFER",
        ts=_ts_offset(0),
        seq=3,
        acc="A-1",
        cid="C-1",
        amount=1500,
        cp_acc="X-FRAUD",
        first_seen="2026-12-01",
        geo="Rajshahi",
    )
    tr["customer"]["avg_monthly_out"] = 0  # max(1, 0) = 1

    facts = compute_facts(sess, tr, sorted(BUILTIN_FACTS))
    assert facts["account.balance"] == 75000
    assert facts["txn.hour"] == 23
    assert facts["txn.geo_is_home"] is False
    assert facts["txn.amount_pct_of_monthly_avg"] == 1500 * 100
    assert facts["counterparty.is_new"] is False
    assert facts["counterparty.first_seen_days"] == 9
    assert facts["counterparty.confirmed_fraud"] is True
    assert facts["counterparty.mins_since_beneficiary_add"] == 12  # floor(12m45s) == 12

    # CARD_TXN has no geo and is not TRANSFER
    card = _make_ev("CARD_TXN", ts=_ts_offset(0), seq=4, acc="A-1", amount=500)
    card_facts = compute_facts(sess, card, sorted(BUILTIN_FACTS))
    assert card_facts["txn.geo_is_home"] is None
    assert card_facts["counterparty.is_new"] is None
    assert card_facts["counterparty.first_seen_days"] is None
    assert card_facts["counterparty.confirmed_fraud"] is None
    assert card_facts["counterparty.mins_since_beneficiary_add"] is None


ALL_49_FEATURES = sorted(FEATURE_SPECS.keys())


@pytest.mark.parametrize("fname", ALL_49_FEATURES)
def test_f1_f6_every_feature_table_driven(fname: str) -> None:
    spec = FEATURE_SPECS[fname]
    ev_type = "TRANSFER" if "TRANSFER" in spec.event_types else sorted(spec.event_types)[0]
    w = spec.window_min if spec.window_min is not None else 10

    def _qualifying_kw(amount: int = 100) -> dict[str, Any]:
        kw: dict[str, Any] = {
            "amount": amount,
            "success": (fname == "f.mins_since_login"),
            "first_seen": None,
            "memo": "ok-memo",
            "method": "CALL_CENTER",
            "new_device_id": "D-99",
            "agent_id": "AG-1",
            "acc": "A-1",
            "cid": "C-1",
            "card_id": "CARD-1",
            "device_id": "DEV-1",
            "cp_acc": "X-1",
        }
        if fname == "f.dev_big_60m":
            kw["amount"] = 10000
        elif fname == "f.small_card_10m":
            kw["amount"] = 100
        return kw

    cur_ts = _ts_offset(0)
    cur_kw = _qualifying_kw(amount=200 if fname != "f.small_card_10m" else 50)
    if fname == "f.agents_90m":
        cur_kw["agent_id"] = "AG-CUR"
    if fname in ("f.cp_senders_30m", "f.senders_15m", "f.senders_to_cp_60m"):
        cur_kw["acc"] = "A-CUR"
    cur_ev = _make_ev(ev_type, ts=cur_ts, seq=99, **cur_kw)

    # 1. Nothing counts
    empty_sess = SessionState(session_id="S-1")
    empty_res = compute_facts(empty_sess, cur_ev, [fname])[fname]
    if spec.include_current:
        assert empty_res is not None
    elif spec.agg in ("count", "sum_amount", "distinct"):
        assert empty_res == 0
    else:
        assert empty_res is None

    # 2. Missing key on current event -> None (even for count/sum!)
    no_key_ev = dict(cur_ev)
    if spec.key == "account":
        no_key_ev.pop("account_id", None)
    elif spec.key == "customer":
        no_key_ev.pop("customer", None)
    elif spec.key == "card":
        no_key_ev.pop("card_id", None)
    elif spec.key == "device":
        no_key_ev.pop("device_id", None)
    elif spec.key == "payee":
        no_key_ev.pop("counterparty", None)
    assert compute_facts(empty_sess, no_key_ev, [fname])[fname] is None

    # 3. Window edges + different key + current event inclusion/exclusion
    sess = SessionState(session_id="S-1")
    past_kw = _qualifying_kw(amount=100 if fname != "f.dev_big_60m" else 10000)

    # Just outside window (excluded when windowed)
    if spec.window_min is not None:
        sess.history.append(_make_ev(ev_type, ts=_ts_offset(minutes=w, seconds=1), seq=1, **past_kw))
        # Different key inside window (excluded)
        diff_kw = dict(past_kw)
        if spec.key == "account":
            diff_kw["acc"] = "A-OTHER"
        elif spec.key == "customer":
            diff_kw["cid"] = "C-OTHER"
        elif spec.key == "card":
            diff_kw["card_id"] = "CARD-OTHER"
        elif spec.key == "device":
            diff_kw["device_id"] = "DEV-OTHER"
        elif spec.key == "payee":
            diff_kw["cp_acc"] = "X-OTHER"
        sess.history.append(_make_ev(ev_type, ts=_ts_offset(minutes=1), seq=2, **diff_kw))

        # Exact window start edge [t - W] (included)
        sess.history.append(_make_ev(ev_type, ts=_ts_offset(minutes=w, seconds=0), seq=3, **past_kw))
        # Exact window end [t] (included)
        end_kw = dict(past_kw)
        if spec.agg == "distinct":
            if fname == "f.agents_90m":
                end_kw["agent_id"] = "AG-2"
            elif fname in ("f.cp_senders_30m", "f.senders_15m", "f.senders_to_cp_60m", "f.payers_60m"):
                end_kw["acc"] = "A-2"
            elif fname == "f.dev_people_60m":
                end_kw["cid"] = "C-2"
            elif fname == "f.devices_60m":
                end_kw["device_id"] = "DEV-2"
        if spec.agg == "max_amount":
            end_kw["amount"] = 500
        sess.history.append(_make_ev(ev_type, ts=_ts_offset(minutes=0, seconds=0), seq=4, **end_kw))

        val = compute_facts(sess, cur_ev, [fname])[fname]
        if spec.agg == "count":
            assert val == 2
        elif spec.agg == "sum_amount":
            expected_sum = 2 * past_kw["amount"] + (cur_kw["amount"] if spec.include_current else 0)
            assert val == expected_sum
        elif spec.agg == "max_amount":
            assert val == 500
        elif spec.agg == "distinct":
            expected_dist = 2 + (1 if spec.include_current else 0)
            assert val == expected_dist
    else:
        # Unwindowed (last_* and mins_since_*)
        sess.history.append(
            _make_ev(ev_type, ts=_ts_offset(minutes=5, seconds=50), seq=1, **past_kw)
        )
        val = compute_facts(sess, cur_ev, [fname])[fname]
        if spec.agg == "mins_since":
            assert val == 5  # floor(5m50s)
        elif spec.agg == "last_field":
            assert val is not None


def test_p6_extract_required_facts_and_f1_f2_history() -> None:
    ruleset = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R1",
                "priority": 1,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "event.amount", "op": "gt", "value": 100},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                        {"fact": "f.unknown_metric", "op": "gt", "value": 5},
                    ]
                },
                "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                "stop": True,
            },
            {
                "id": "R2",
                "priority": 2,
                "enabled": True,
                "when": {"fact": "counterparty.is_new", "op": "eq", "value": True},
                "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                "stop": False,
            },
            {
                "id": "R3-DISABLED",
                "priority": 3,
                "enabled": False,
                "when": {"fact": "f.card_cnt_5m", "op": "gte", "value": 1},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
                "stop": False,
            },
        ],
    }
    req = extract_required_facts(ruleset)
    assert req == ["f.out_count_10m", "counterparty.is_new"]

    # F1 + F2: Declined/insufficient event still enters history and is seen after RULES_UPDATE
    sess = SessionState(session_id="S-hist", hold_capacity_per_hour=5)
    sess.accounts["A-1"] = 100  # too small for 500 -> Step 3 INSUFFICIENT_FUNDS
    sess.active_ruleset = ruleset

    ev1 = _make_ev("TRANSFER", ts=_ts_offset(minutes=5), seq=2, amount=500)
    _, r1 = process_event(sess, ev1)
    assert r1["decision"] == "DECLINE"
    assert r1["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert r1["facts"] == {}  # did not reach rule engine (P6)

    # Next TRANSFER at t=0 sees ev1 in f.out_count_10m even though ev1 was declined
    sess.accounts["A-1"] = 5000
    ev2 = _make_ev("TRANSFER", ts=_ts_offset(0), seq=3, amount=200)
    _, r2 = process_event(sess, ev2)
    assert r2["facts"] == {"f.out_count_10m": 1, "counterparty.is_new": True}
