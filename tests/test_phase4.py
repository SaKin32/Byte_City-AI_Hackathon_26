"""Phase 4 tests covering P1-P5 and M1-M8 (all bullets & pipeline steps)."""

from __future__ import annotations

from typing import Any

import pytest

from app import engine
from app.sequencer import Sequencer
from app.store import InMemoryStore

TS_22 = "2026-12-10T22:10:00+06:00"
TS_23 = "2026-12-10T23:59:59+06:00"
TS_00 = "2026-12-11T00:00:00+06:00"
R_TS = "2026-12-10T22:10:02+06:00"


def _customer(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _start(
    session_id: str = "S-1",
    *,
    cap: int = 1,
    gap_ms: int = 80,
    bal1: int = 10000,
    bal2: int = 5000,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:01+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap_ms,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": bal1},
                {"account_id": "A-2", "customer_id": "C-2", "balance": bal2},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _transfer(
    session_id: str,
    seq: int,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    rail: str = "NPSB",
    cp_acc: str = "X-1",
    ts: str = TS_22,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": R_TS,
        "customer": _customer(),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_acc,
            "bank": "Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }


def _verdict(session_id: str, seq: int, ref_seq: int, verdict: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": TS_22,
        "received_at": R_TS,
        "ref_seq": ref_seq,
        "verdict": verdict,
    }


@pytest.mark.asyncio
async def test_p1_p2_p3_m1_money_in_and_out_responses() -> None:
    store = InMemoryStore()
    seqr = Sequencer(store)

    st, body = await seqr.dispatch(_start("S-p1", bal1=10000))
    assert st == 200
    assert body == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    # M1 Money-in: SALARY_CREDIT & REMITTANCE_IN
    st, body = await seqr.dispatch({
        "session_id": "S-p1",
        "seq": 2,
        "type": "SALARY_CREDIT",
        "ts": TS_22,
        "received_at": R_TS,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 5000,
        "source": "Employer",
    })
    assert st == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 15000
    assert body["facts"] == {}
    assert isinstance(body["explanation"], str) and len(body["explanation"]) > 0

    st, body = await seqr.dispatch({
        "session_id": "S-p1",
        "seq": 3,
        "type": "REMITTANCE_IN",
        "ts": TS_22,
        "received_at": R_TS,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 2000,
        "source_country": "MY",
    })
    assert body["balance_after"] == 17000

    # M1 Money-out: BILL_PAY, CARD_TXN, MFS_CASHOUT, TRANSFER
    for idx, ev in enumerate(
        [
            {
                "session_id": "S-p1",
                "seq": 4,
                "type": "BILL_PAY",
                "ts": TS_22,
                "received_at": R_TS,
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "GAS",
            },
            {
                "session_id": "S-p1",
                "seq": 5,
                "type": "CARD_TXN",
                "ts": TS_22,
                "received_at": R_TS,
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "card_id": "C-1",
                "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                "entry_mode": "POS",
            },
            {
                "session_id": "S-p1",
                "seq": 6,
                "type": "MFS_CASHOUT",
                "ts": TS_22,
                "received_at": R_TS,
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "agent_id": "AG-1",
                "geo": "Dhaka",
            },
            _transfer("S-p1", 7, amount=1000),
        ],
        start=1,
    ):
        st, body = await seqr.dispatch(ev)
        assert st == 200
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == 17000 - (idx * 1000)
        assert isinstance(body["explanation"], str)


@pytest.mark.asyncio
async def test_m2_step2_step3_step6_m8_freeze_and_insufficient_funds(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryStore()
    seqr = Sequencer(store)
    await seqr.dispatch(_start("S-frz", bal1=5000))

    # Step 3: INSUFFICIENT_FUNDS
    _, body_ins = await seqr.dispatch(_transfer("S-frz", 2, amount=6000))
    assert body_ins["decision"] == "DECLINE"
    assert body_ins["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body_ins["matched_rules"] == []
    assert body_ins["actions"] == []
    assert body_ins["balance_after"] == 5000
    assert body_ins["facts"] == {}

    # Step 4 + Step 6: Rule engine DECLINE with freeze=true
    monkeypatch.setattr(
        engine,
        "evaluate_ruleset",
        lambda rs, ev, facts: {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_TAKEOVER"],
            "matched_rules": ["R-FRZ"],
            "matched_freeze": True,
        },
    )
    _, body_frz = await seqr.dispatch(_transfer("S-frz", 3, amount=1000))
    assert body_frz["decision"] == "DECLINE"
    assert body_frz["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body_frz["matched_rules"] == ["R-FRZ"]
    assert body_frz["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert body_frz["balance_after"] == 5000

    # Step 2 + M8: Later money-out is blocked with ACCOUNT_FROZEN
    _, body_blocked = await seqr.dispatch(_transfer("S-frz", 4, amount=500))
    assert body_blocked["decision"] == "DECLINE"
    assert body_blocked["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body_blocked["matched_rules"] == []
    assert body_blocked["actions"] == []
    assert body_blocked["balance_after"] == 5000

    # Step 1 + M8: Money-in STILL credits frozen account
    _, body_in = await seqr.dispatch({
        "session_id": "S-frz",
        "seq": 5,
        "type": "SALARY_CREDIT",
        "ts": TS_22,
        "received_at": R_TS,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 3000,
        "source": "Employer",
    })
    assert body_in["decision"] == "APPROVE"
    assert body_in["balance_after"] == 8000


@pytest.mark.asyncio
async def test_m2_step5_m5_hold_capacity_across_hour_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryStore()
    seqr = Sequencer(store)
    await seqr.dispatch(_start("S-cap", cap=1, bal1=50000))

    monkeypatch.setattr(
        engine,
        "evaluate_ruleset",
        lambda rs, ev, facts: {
            "decision": "HOLD",
            "reason_codes": ["MULE_ACTIVITY"],
            "matched_rules": ["R-H1"],
            "matched_freeze": False,
        },
    )

    # First HOLD at 23:59:59+06:00 uses hour 23 capacity (1/1)
    _, b1 = await seqr.dispatch(_transfer("S-cap", 2, amount=1000, ts=TS_23))
    assert b1["decision"] == "HOLD"
    assert b1["reason_codes"] == ["MULE_ACTIVITY"]
    assert b1["matched_rules"] == ["R-H1"]
    assert b1["balance_after"] == 49000

    # Resolving hold does NOT restore capacity in hour 23 (M5)
    await seqr.dispatch(_verdict("S-cap", 3, ref_seq=2, verdict="FRAUD"))
    assert store.get_session("S-cap").accounts["A-1"] == 50000  # type: ignore[union-attr]

    # Second HOLD in same hour 23 -> HOLD_CAPACITY_EXCEEDED, becomes APPROVE, matched_rules kept
    _, b2 = await seqr.dispatch(_transfer("S-cap", 4, amount=1000, ts=TS_23))
    assert b2["decision"] == "APPROVE"
    assert b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b2["matched_rules"] == ["R-H1"]
    assert b2["balance_after"] == 49000

    # Cross midnight to 00:00:00+06:00 next day -> fresh capacity (0/1 -> 1/1)
    _, b3 = await seqr.dispatch(_transfer("S-cap", 5, amount=2000, ts=TS_00))
    assert b3["decision"] == "HOLD"
    assert b3["reason_codes"] == ["MULE_ACTIVITY"]
    assert b3["balance_after"] == 47000


@pytest.mark.asyncio
async def test_m4_m6_internal_holds_and_double_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryStore()
    seqr = Sequencer(store)
    await seqr.dispatch(_start("S-int", cap=5, bal1=10000, bal2=5000))

    # 1. Approved INTERNAL transfer credits receiver immediately
    _, b_app = await seqr.dispatch(_transfer("S-int", 2, amount=1000, rail="INTERNAL", cp_acc="A-2"))
    assert b_app["decision"] == "APPROVE"
    sess = store.get_session("S-int")
    assert sess is not None
    assert sess.accounts["A-1"] == 9000
    assert sess.accounts["A-2"] == 6000

    # 2. Held INTERNAL transfer reserves sender, does NOT credit receiver yet
    monkeypatch.setattr(
        engine,
        "evaluate_ruleset",
        lambda rs, ev, facts: {
            "decision": "HOLD",
            "reason_codes": ["ACCOUNT_TAKEOVER"],
            "matched_rules": ["R-H"],
            "matched_freeze": False,
        },
    )
    _, b_h1 = await seqr.dispatch(_transfer("S-int", 3, amount=2000, rail="INTERNAL", cp_acc="A-2"))
    assert b_h1["decision"] == "HOLD"
    assert sess.accounts["A-1"] == 7000
    assert sess.accounts["A-2"] == 6000

    # LEGIT verdict captures reservation and credits INTERNAL receiver
    await seqr.dispatch(_verdict("S-int", 4, ref_seq=3, verdict="LEGIT"))
    assert sess.accounts["A-1"] == 7000
    assert sess.accounts["A-2"] == 8000

    # Double verdict (FRAUD after LEGIT) has NO money effect
    await seqr.dispatch(_verdict("S-int", 5, ref_seq=3, verdict="FRAUD"))
    assert sess.accounts["A-1"] == 7000
    assert sess.accounts["A-2"] == 8000

    # 3. Held INTERNAL transfer -> FRAUD releases to sender, receiver not credited
    _, b_h2 = await seqr.dispatch(_transfer("S-int", 6, amount=3000, rail="INTERNAL", cp_acc="A-2"))
    assert b_h2["decision"] == "HOLD"
    assert sess.accounts["A-1"] == 4000
    await seqr.dispatch(_verdict("S-int", 7, ref_seq=6, verdict="FRAUD"))
    assert sess.accounts["A-1"] == 7000
    assert sess.accounts["A-2"] == 8000


@pytest.mark.asyncio
async def test_m6_m7_verdict_on_given_up_future_and_confirmed_fraud(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryStore()
    seqr = Sequencer(store)
    await seqr.dispatch(_start("S-v", cap=5, gap_ms=60, bal1=10000))

    # Drop seq 2, process seq 3 (approved TRANSFER to X-bad)
    await seqr.dispatch(_transfer("S-v", 3, amount=500, cp_acc="X-bad"))
    sess = store.get_session("S-v")
    assert sess is not None
    assert 2 in sess.skipped_seqs

    # Verdict on given-up seq 2 -> no effect
    await seqr.dispatch(_verdict("S-v", 4, ref_seq=2, verdict="FRAUD"))
    assert sess.accounts["A-1"] == 9500
    assert sess.confirmed_fraud_payees == set()

    # Verdict on future seq 99 -> no effect
    await seqr.dispatch(_verdict("S-v", 5, ref_seq=99, verdict="FRAUD"))
    assert sess.accounts["A-1"] == 9500
    assert sess.confirmed_fraud_payees == set()

    # Verdict FRAUD on approved TRANSFER seq 3 -> no money effect, BUT marks X-bad confirmed_fraud (M7)
    await seqr.dispatch(_verdict("S-v", 6, ref_seq=3, verdict="FRAUD"))
    assert sess.accounts["A-1"] == 9500
    assert "X-bad" in sess.confirmed_fraud_payees

    # Verdict LEGIT or repeated verdict does not clear confirmed_fraud
    await seqr.dispatch(_verdict("S-v", 7, ref_seq=3, verdict="LEGIT"))
    assert "X-bad" in sess.confirmed_fraud_payees
