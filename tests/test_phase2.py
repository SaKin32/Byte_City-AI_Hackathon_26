"""Phase 2 tests covering R1-R8 and E1-E11."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from app.api import app, store
from app.validation import ValidationError, json_equal, validate_event

TS = "2026-12-10T22:10:00+06:00"
R_TS = "2026-12-10T22:10:02+06:00"


def _customer() -> dict[str, Any]:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": 0,
        "home_geo": "Dhaka",
    }


def _ruleset() -> dict[str, Any]:
    return {
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R1", "priority": 10, "enabled": True, "text": "Always approve."}],
    }


def _make_event(event_type: str, seq: int = 2, session_id: str = "S-1") -> dict[str, Any]:
    base: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "type": event_type,
        "ts": TS,
        "received_at": R_TS,
    }
    if event_type == "SESSION_START":
        base["seq"] = 1
        base["config"] = {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 3,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
            ],
            "rules": _ruleset(),
        }
    elif event_type == "SESSION_END":
        pass
    elif event_type == "RULES_UPDATE":
        base["rules"] = _ruleset()
    elif event_type == "ANALYST_VERDICT":
        base["ref_seq"] = 1
        base["verdict"] = "FRAUD"
    elif event_type == "BENEFICIARY_ADD":
        base["customer"] = _customer()
        base["beneficiary"] = {"account_id": "X-1", "bank": "Sonali", "name": "Karim"}
    elif event_type == "BILL_PAY":
        base["customer"] = _customer()
        base["account_id"] = "A-1"
        base["amount"] = 500
        base["biller_category"] = "ELECTRICITY"
    elif event_type == "CARD_TXN":
        base["customer"] = _customer()
        base["account_id"] = "A-1"
        base["amount"] = 1200
        base["card_id"] = "CARD-1"
        base["merchant"] = {"id": "M-1", "category": "GROCERY", "country": "BD"}
        base["entry_mode"] = "POS"
    elif event_type == "DEVICE_CHANGE":
        base["customer"] = _customer()
        base["old_device_id"] = "D-1"
        base["new_device_id"] = "D-2"
    elif event_type == "LOGIN":
        base["customer"] = _customer()
        base["device_id"] = "D-1"
        base["geo"] = "Dhaka"
        base["success"] = True
    elif event_type == "MFS_CASHOUT":
        base["customer"] = _customer()
        base["account_id"] = "A-1"
        base["amount"] = 1000
        base["agent_id"] = "AG-1"
        base["geo"] = "Dhaka"
        base["memo"] = "cash"
    elif event_type == "PASSWORD_RESET":
        base["customer"] = _customer()
        base["device_id"] = "D-1"
        base["method"] = "SMS_OTP"
    elif event_type == "REMITTANCE_IN":
        base["customer"] = _customer()
        base["account_id"] = "A-1"
        base["amount"] = 20000
        base["source_country"] = "UAE"
    elif event_type == "SALARY_CREDIT":
        base["customer"] = _customer()
        base["account_id"] = "A-1"
        base["amount"] = 40000
        base["source"] = "ACME"
    elif event_type == "SIM_SWAP":
        base["customer"] = _customer()
    elif event_type == "TRANSFER":
        base["customer"] = _customer()
        base["account_id"] = "A-1"
        base["amount"] = 2500
        base["rail"] = "NPSB"
        base["device_id"] = "D-1"
        base["geo"] = "Dhaka"
        base["counterparty"] = {
            "account_id": "X-9",
            "bank": "DBBL",
            "name": "Rahim",
            "first_seen": "2026-01-15",
        }
        base["memo"] = "gift"
    return base


ALL_EVENT_TYPES = [
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
]


def _collect_field_paths(event: dict[str, Any]) -> list[tuple[str, ...]]:
    """Collect every leaf/object field path for missing/null/wrong-type testing."""
    paths: list[tuple[str, ...]] = []

    def walk(obj: Any, prefix: tuple[str, ...]) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                p = (*prefix, k)
                paths.append(p)
                if isinstance(v, dict):
                    walk(v, p)
                elif isinstance(v, list) and v and isinstance(v[0], dict):
                    walk(v[0], (*p, "0"))

    walk(event, ())
    return paths


def _get_parent_and_key(root: dict[str, Any], path: tuple[str, ...]) -> tuple[Any, str | int]:
    cur: Any = root
    for part in path[:-1]:
        cur = cur[int(part)] if part.isdigit() else cur[part]
    last = path[-1]
    return cur, int(last) if last.isdigit() else last


def _wrong_type_for(val: Any) -> Any:
    if isinstance(val, bool):
        return 1
    if isinstance(val, int):
        return True  # bool must fail int check (E3)
    if isinstance(val, str):
        return 12345
    if isinstance(val, dict):
        return ["not", "a", "dict"]
    if isinstance(val, list):
        return {"not": "a list"}
    return 999


@pytest.fixture(autouse=True)
def reset_store() -> None:
    store.reset()


@pytest.mark.parametrize("event_type", ALL_EVENT_TYPES)
def test_r1_r3_every_field_missing_null_wrong_type(event_type: str) -> None:
    sample = _make_event(event_type)
    # Valid baseline passes
    validated = validate_event(
        sample,
        session_exists=(event_type != "SESSION_START"),
        session_accounts={"A-1", "A-2"},
    )
    assert validated.cleaned_event["type"] == event_type

    for path in _collect_field_paths(sample):
        joined = ".".join(path)
        parent, key = _get_parent_and_key(sample, path)
        orig = parent[key]

        # 1. Missing field
        missing_ev = copy.deepcopy(sample)
        p_m, k_m = _get_parent_and_key(missing_ev, path)
        del p_m[k_m]
        if joined == "memo":
            res = validate_event(missing_ev, session_exists=True, session_accounts={"A-1", "A-2"})
            assert "memo" not in res.cleaned_event
        else:
            with pytest.raises(ValidationError) as exc_info:
                validate_event(
                    missing_ev,
                    session_exists=(event_type != "SESSION_START"),
                    session_accounts={"A-1", "A-2"},
                )
            assert exc_info.value.status_code == 400
            assert exc_info.value.error_code == "MISSING_FIELD", f"{event_type} {joined}"

        # 2. Null field
        null_ev = copy.deepcopy(sample)
        p_n, k_n = _get_parent_and_key(null_ev, path)
        p_n[k_n] = None
        if joined in ("memo", "counterparty.first_seen"):
            res = validate_event(null_ev, session_exists=True, session_accounts={"A-1", "A-2"})
            if joined == "counterparty.first_seen":
                assert res.cleaned_event["counterparty"]["first_seen"] is None
        else:
            with pytest.raises(ValidationError) as exc_info:
                validate_event(
                    null_ev,
                    session_exists=(event_type != "SESSION_START"),
                    session_accounts={"A-1", "A-2"},
                )
            assert exc_info.value.status_code == 400
            assert exc_info.value.error_code == "MISSING_FIELD", f"{event_type} {joined}"

        # 3. Wrong type
        wrong_ev = copy.deepcopy(sample)
        p_w, k_w = _get_parent_and_key(wrong_ev, path)
        p_w[k_w] = _wrong_type_for(orig)
        with pytest.raises(ValidationError) as exc_info:
            validate_event(
                wrong_ev,
                session_exists=(event_type != "SESSION_START"),
                session_accounts={"A-1", "A-2"},
            )
        assert exc_info.value.status_code == 400
        if joined == "type":
            assert exc_info.value.error_code == "INVALID_FIELD"
        else:
            assert exc_info.value.error_code == "INVALID_FIELD", f"{event_type} {joined}"


@pytest.mark.asyncio
async def test_e1_malformed_json_and_e11_no_framework_422() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for bad_body in [b"{bad", b"[]", b"123", b'"hello"', b"null", b"true", b""]:
            resp = await client.post("/decide", content=bad_body)
            assert resp.status_code == 400
            assert resp.json() == {"error": "MALFORMED_JSON"}


@pytest.mark.asyncio
async def test_e4_unknown_type_and_e5_unknown_session() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad_type = _make_event("LOGIN")
        bad_type["type"] = "WIRE_TRANSFER"
        r1 = await client.post("/decide", json=bad_type)
        assert r1.status_code == 400
        assert r1.json() == {"error": "UNKNOWN_TYPE"}

        r2 = await client.post("/decide", json=_make_event("LOGIN", session_id="S-missing"))
        assert r2.status_code == 400
        assert r2.json() == {"error": "UNKNOWN_SESSION"}


@pytest.mark.asyncio
async def test_e6_unknown_account_and_internal_transfer_and_e10_no_state_change() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Bad SESSION_START (E10: must not create session)
        bad_start = _make_event("SESSION_START")
        bad_start["config"]["accounts"][0]["balance"] = -1
        r_bad_start = await client.post("/decide", json=bad_start)
        assert r_bad_start.status_code == 400
        assert r_bad_start.json() == {"error": "INVALID_FIELD"}
        assert store.get_session("S-1") is None

        # Valid SESSION_START
        start_ev = _make_event("SESSION_START")
        start_ev["config"]["rules"]["rules"] = []
        r_start = await client.post("/decide", json=start_ev)
        assert r_start.status_code == 200

        # Unknown sender account
        ev_bad_acc = _make_event("BILL_PAY")
        ev_bad_acc["account_id"] = "A-999"
        r_acc = await client.post("/decide", json=ev_bad_acc)
        assert r_acc.status_code == 400
        assert r_acc.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Unknown INTERNAL counterparty account
        ev_bad_internal = _make_event("TRANSFER")
        ev_bad_internal["rail"] = "INTERNAL"
        ev_bad_internal["counterparty"]["account_id"] = "X-999"
        r_int = await client.post("/decide", json=ev_bad_internal)
        assert r_int.status_code == 400
        assert r_int.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Valid INTERNAL transfer to A-2
        ev_good_internal = _make_event("TRANSFER")
        ev_good_internal["rail"] = "INTERNAL"
        ev_good_internal["counterparty"]["account_id"] = "A-2"
        r_ok = await client.post("/decide", json=ev_good_internal)
        assert r_ok.status_code == 200


def test_r2_r4_r5_r8_raw_vs_cleaned_and_json_equal() -> None:
    ev = _make_event("TRANSFER")
    ev["extra_unknown_field"] = {"hack": 1}
    ev["customer"]["extra_cust"] = "ignore-me"
    ev["memo"] = ""

    validated = validate_event(ev, session_exists=True, session_accounts={"A-1"})
    assert "extra_unknown_field" in validated.raw_payload
    assert "extra_unknown_field" not in validated.cleaned_event
    assert "extra_cust" not in validated.cleaned_event["customer"]
    assert validated.cleaned_event["memo"] == ""

    # R2 invalid timestamps
    for bad_ts in ["2026-12-10T22:10:00Z", "2026-13-10T22:10:00+06:00", "2026-12-10 22:10:00+06:00"]:
        bad = _make_event("SIM_SWAP")
        bad["ts"] = bad_ts
        with pytest.raises(ValidationError) as exc:
            validate_event(bad, session_exists=True)
        assert exc.value.error_code == "INVALID_FIELD"

    # R5 invalid date
    bad_date = _make_event("TRANSFER")
    bad_date["counterparty"]["first_seen"] = "2026-02-30"
    with pytest.raises(ValidationError) as exc2:
        validate_event(bad_date, session_exists=True, session_accounts={"A-1"})
    assert exc2.value.error_code == "INVALID_FIELD"

    # R8 non-positive amount
    bad_amt = _make_event("BILL_PAY")
    bad_amt["amount"] = 0
    with pytest.raises(ValidationError) as exc3:
        validate_event(bad_amt, session_exists=True, session_accounts={"A-1"})
    assert exc3.value.error_code == "INVALID_FIELD"

    # E2/E7 strict json_equal: 1 != True
    assert json_equal({"a": 1}, {"a": 1})
    assert not json_equal({"a": 1}, {"a": True})
    assert not json_equal({"a": 0}, {"a": False})


def test_e7_e8_e9_error_shapes() -> None:
    for status, code in [(409, "PAYLOAD_MISMATCH"), (409, "STALE_SEQ"), (422, "COMPILATION_FAILED")]:
        err = ValidationError(status, code)
        assert err.status_code == status
        assert err.error_code == code
