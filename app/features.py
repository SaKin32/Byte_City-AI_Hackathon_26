"""Built-in facts and history-based feature computation (Section 7, F1-F6, P6)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable

from app.store import SessionState
from app.validation import MONEY_OUT_TYPES

OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})

BUILTIN_FACTS = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)


def _ts_dt(ts_str: str) -> datetime:
    return datetime.fromisoformat(ts_str)


def _ts_sec(ts_str: str) -> int:
    return int(datetime.fromisoformat(ts_str).timestamp())


def _key_account(ev: dict[str, Any]) -> Any:
    return ev.get("account_id")


def _key_customer(ev: dict[str, Any]) -> Any:
    cust = ev.get("customer")
    return cust.get("id") if isinstance(cust, dict) else None


def _key_card(ev: dict[str, Any]) -> Any:
    return ev.get("card_id")


def _key_device(ev: dict[str, Any]) -> Any:
    return ev.get("device_id")


def _key_payee(ev: dict[str, Any]) -> Any:
    cp = ev.get("counterparty")
    return cp.get("account_id") if isinstance(cp, dict) else None


KEY_EXTRACTORS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "account": _key_account,
    "customer": _key_customer,
    "card": _key_card,
    "device": _key_device,
    "payee": _key_payee,
}


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    event_types: frozenset[str]
    key: str
    window_min: int | None  # None means all earlier events in history
    agg: str  # count | sum_amount | max_amount | distinct | last_field | mins_since
    include_current: bool = False
    event_filter: Callable[[dict[str, Any]], bool] | None = None
    value_getter: Callable[[dict[str, Any]], Any] | None = None


def _build_feature_specs() -> dict[str, FeatureSpec]:
    specs: dict[str, FeatureSpec] = {
        "f.agents_90m": FeatureSpec(
            frozenset({"MFS_CASHOUT"}),
            "account",
            90,
            "distinct",
            include_current=True,
            value_getter=lambda e: e.get("agent_id"),
        ),
        "f.bills_20m": FeatureSpec(frozenset({"BILL_PAY"}), "account", 20, "count"),
        "f.card_30m": FeatureSpec(frozenset({"CARD_TXN"}), "card", 30, "count"),
        "f.card_cnt_5m": FeatureSpec(frozenset({"CARD_TXN"}), "card", 5, "count"),
        "f.card_count_10m": FeatureSpec(frozenset({"CARD_TXN"}), "card", 10, "count"),
        "f.card_txn_15m": FeatureSpec(frozenset({"CARD_TXN"}), "card", 15, "count"),
        "f.card_max_120m": FeatureSpec(
            frozenset({"CARD_TXN"}), "card", 120, "max_amount", include_current=True
        ),
        "f.card_max_30m": FeatureSpec(frozenset({"CARD_TXN"}), "card", 30, "max_amount"),
        "f.cash_count_60m": FeatureSpec(frozenset({"MFS_CASHOUT"}), "customer", 60, "count"),
        "f.cash_max_45m": FeatureSpec(frozenset({"MFS_CASHOUT"}), "account", 45, "max_amount"),
        "f.cashouts_10m": FeatureSpec(frozenset({"MFS_CASHOUT"}), "account", 10, "count"),
        "f.cp_senders_30m": FeatureSpec(
            frozenset({"TRANSFER"}),
            "payee",
            30,
            "distinct",
            include_current=True,
            value_getter=lambda e: e.get("account_id"),
        ),
        "f.senders_15m": FeatureSpec(
            frozenset({"TRANSFER"}),
            "payee",
            15,
            "distinct",
            include_current=True,
            value_getter=lambda e: e.get("account_id"),
        ),
        "f.senders_to_cp_60m": FeatureSpec(
            frozenset({"TRANSFER"}),
            "payee",
            60,
            "distinct",
            include_current=True,
            value_getter=lambda e: e.get("account_id"),
        ),
        "f.payers_60m": FeatureSpec(
            frozenset({"TRANSFER"}),
            "payee",
            60,
            "distinct",
            include_current=False,
            value_getter=lambda e: e.get("account_id"),
        ),
        "f.cust_amt_60m": FeatureSpec(
            frozenset({"TRANSFER", "LOGIN"}), "customer", 60, "sum_amount"
        ),
        "f.dev_big_60m": FeatureSpec(
            frozenset({"TRANSFER", "MFS_CASHOUT"}),
            "device",
            60,
            "count",
            event_filter=lambda e: type(e.get("amount")) is int and e["amount"] >= 10000,
        ),
        "f.dev_fail_30m": FeatureSpec(
            frozenset({"LOGIN"}),
            "device",
            30,
            "count",
            event_filter=lambda e: e.get("success") is False,
        ),
        "f.dev_people_60m": FeatureSpec(
            frozenset({"LOGIN", "TRANSFER"}),
            "device",
            60,
            "distinct",
            value_getter=_key_customer,
        ),
        "f.devices_60m": FeatureSpec(
            frozenset({"LOGIN"}),
            "customer",
            60,
            "distinct",
            value_getter=lambda e: e.get("device_id"),
        ),
        "f.failed_25m": FeatureSpec(
            frozenset({"LOGIN"}),
            "customer",
            25,
            "count",
            event_filter=lambda e: e.get("success") is False,
        ),
        "f.last_memo": FeatureSpec(
            frozenset({"TRANSFER"}),
            "account",
            None,
            "last_field",
            value_getter=lambda e: e.get("memo"),
        ),
        "f.last_out_memo": FeatureSpec(
            frozenset({"TRANSFER", "MFS_CASHOUT"}),
            "account",
            None,
            "last_field",
            value_getter=lambda e: e.get("memo"),
        ),
        "f.last_reset_method": FeatureSpec(
            frozenset({"PASSWORD_RESET"}),
            "customer",
            None,
            "last_field",
            value_getter=lambda e: e.get("method"),
        ),
        "f.new_device": FeatureSpec(
            frozenset({"DEVICE_CHANGE"}),
            "customer",
            None,
            "last_field",
            value_getter=lambda e: e.get("new_device_id"),
        ),
        "f.mins_since_device_change": FeatureSpec(
            frozenset({"DEVICE_CHANGE"}), "customer", None, "mins_since"
        ),
        "f.mins_since_fail": FeatureSpec(
            frozenset({"LOGIN"}),
            "customer",
            None,
            "mins_since",
            event_filter=lambda e: e.get("success") is False,
        ),
        "f.mins_since_login": FeatureSpec(
            frozenset({"LOGIN"}),
            "customer",
            None,
            "mins_since",
            event_filter=lambda e: e.get("success") is True,
        ),
        "f.mins_since_out": FeatureSpec(OUT_TYPES, "account", None, "mins_since"),
        "f.mins_since_reset": FeatureSpec(
            frozenset({"PASSWORD_RESET"}), "customer", None, "mins_since"
        ),
        "f.mins_since_sim_swap": FeatureSpec(
            frozenset({"SIM_SWAP"}), "customer", None, "mins_since"
        ),
        "f.out_cnt_60m": FeatureSpec(OUT_TYPES, "account", 60, "count"),
        "f.out_new_sum_90m": FeatureSpec(
            frozenset({"TRANSFER"}),
            "account",
            90,
            "sum_amount",
            event_filter=lambda e: (
                isinstance(e.get("counterparty"), dict)
                and e["counterparty"].get("first_seen") is None
            ),
        ),
        "f.out_sum_30m_inc": FeatureSpec(
            OUT_TYPES, "account", 30, "sum_amount", include_current=True
        ),
        "f.small_card_10m": FeatureSpec(
            frozenset({"CARD_TXN"}),
            "card",
            10,
            "count",
            event_filter=lambda e: type(e.get("amount")) is int and e["amount"] <= 100,
        ),
        "f.tr_max_60m": FeatureSpec(frozenset({"TRANSFER"}), "account", 60, "max_amount"),
    }

    for n in (20, 30, 45, 60):
        specs[f"f.failed_logins_{n}m"] = FeatureSpec(
            frozenset({"LOGIN"}),
            "customer",
            n,
            "count",
            event_filter=lambda e: e.get("success") is False,
        )

    for n in (10, 15, 20, 25, 30):
        specs[f"f.out_count_{n}m"] = FeatureSpec(OUT_TYPES, "account", n, "count")

    for n in (15, 30, 60, 90):
        specs[f"f.out_sum_{n}m"] = FeatureSpec(OUT_TYPES, "account", n, "sum_amount")

    return specs


FEATURE_SPECS: dict[str, FeatureSpec] = _build_feature_specs()
KNOWN_COMPUTED_FACTS = BUILTIN_FACTS | frozenset(FEATURE_SPECS.keys())


def _walk_condition_facts(cond: dict[str, Any], out: list[str], seen: set[str]) -> None:
    if "all" in cond:
        for child in cond["all"]:
            _walk_condition_facts(child, out, seen)
    elif "any" in cond:
        for child in cond["any"]:
            _walk_condition_facts(child, out, seen)
    elif "not" in cond:
        _walk_condition_facts(cond["not"], out, seen)
    elif "fact" in cond:
        name = cond["fact"]
        if isinstance(name, str) and name in KNOWN_COMPUTED_FACTS and name not in seen:
            seen.add(name)
            out.append(name)


def extract_required_facts(ruleset: dict[str, Any]) -> list[str]:
    """Return ordered list of known built-in & feature keywords read by enabled rules (P6)."""
    out: list[str] = []
    seen: set[str] = set()
    for rule in ruleset.get("rules", []):
        if rule.get("enabled", True):
            when = rule.get("when")
            if isinstance(when, dict):
                _walk_condition_facts(when, out, seen)
    return out


def compute_builtin(session: SessionState, event: dict[str, Any], name: str) -> Any:
    """Compute one built-in fact for the current event; return None if missing."""
    ev_type = event.get("type")
    is_money_out = ev_type in MONEY_OUT_TYPES

    if name == "account.balance":
        if not is_money_out:
            return None
        acc_id = event.get("account_id")
        return session.accounts.get(acc_id) if isinstance(acc_id, str) else None

    if name == "txn.hour":
        if not is_money_out:
            return None
        return _ts_dt(event["ts"]).hour

    if name == "txn.geo_is_home":
        if not is_money_out or "geo" not in event or event["geo"] is None:
            return None
        home_geo = event.get("customer", {}).get("home_geo")
        if home_geo is None:
            return None
        return event["geo"] == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        if not is_money_out:
            return None
        amount = event["amount"]
        avg_out = event["customer"]["avg_monthly_out"]
        return (amount * 100) // max(1, avg_out)

    if name == "counterparty.is_new":
        if ev_type != "TRANSFER":
            return None
        return event["counterparty"]["first_seen"] is None

    if name == "counterparty.first_seen_days":
        if ev_type != "TRANSFER":
            return None
        fs = event["counterparty"]["first_seen"]
        if fs is None:
            return None
        cur_date = _ts_dt(event["ts"]).date()
        return (cur_date - date.fromisoformat(fs)).days

    if name == "counterparty.confirmed_fraud":
        if ev_type != "TRANSFER":
            return None
        return event["counterparty"]["account_id"] in session.confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if ev_type != "TRANSFER":
            return None
        cust_id = event["customer"]["id"]
        cp_acc = event["counterparty"]["account_id"]
        t_cur = _ts_sec(event["ts"])
        latest_ts: int | None = None
        for past in reversed(session.history):
            if (
                past.get("type") == "BENEFICIARY_ADD"
                and _key_customer(past) == cust_id
                and past.get("beneficiary", {}).get("account_id") == cp_acc
            ):
                latest_ts = _ts_sec(past["ts"])
                break
        if latest_ts is None:
            return None
        return (t_cur - latest_ts) // 60

    return None


def compute_feature(session: SessionState, event: dict[str, Any], name: str) -> Any:
    """Compute one f.* feature over session history; return None if missing."""
    spec = FEATURE_SPECS.get(name)
    if spec is None:
        return None

    cur_key = KEY_EXTRACTORS[spec.key](event)
    if cur_key is None:
        return None

    t_cur = _ts_sec(event["ts"])
    t_min = t_cur - spec.window_min * 60 if spec.window_min is not None else None

    candidates = list(session.history)
    if spec.include_current:
        candidates.append(event)

    qualifying: list[dict[str, Any]] = []
    for ev in candidates:
        if ev.get("type") not in spec.event_types:
            continue
        ev_key = KEY_EXTRACTORS[spec.key](ev)
        if ev_key is None or type(ev_key) is not type(cur_key) or ev_key != cur_key:
            continue
        if t_min is not None:
            t_ev = _ts_sec(ev["ts"])
            if not (t_min <= t_ev <= t_cur):
                continue
        if spec.event_filter is not None and not spec.event_filter(ev):
            continue
        qualifying.append(ev)

    if spec.agg == "count":
        return len(qualifying)

    if spec.agg == "sum_amount":
        return sum(ev["amount"] for ev in qualifying if type(ev.get("amount")) is int)

    if spec.agg == "max_amount":
        amounts = [ev["amount"] for ev in qualifying if type(ev.get("amount")) is int]
        return max(amounts) if amounts else None

    if spec.agg == "distinct":
        assert spec.value_getter is not None
        seen: set[tuple[type, Any]] = set()
        for ev in qualifying:
            val = spec.value_getter(ev)
            if val is not None:
                seen.add((type(val), val))
        return len(seen)

    if spec.agg == "last_field":
        assert spec.value_getter is not None
        if not qualifying:
            return None
        return spec.value_getter(qualifying[-1])

    if spec.agg == "mins_since":
        if not qualifying:
            return None
        return (t_cur - _ts_sec(qualifying[-1]["ts"])) // 60

    return None


def compute_facts(
    session: SessionState,
    event: dict[str, Any],
    required_facts: list[str],
) -> dict[str, Any]:
    """Compute all required built-in facts and f.* features for the event."""
    result: dict[str, Any] = {}
    for name in required_facts:
        if name in BUILTIN_FACTS:
            result[name] = compute_builtin(session, event, name)
        elif name in FEATURE_SPECS:
            result[name] = compute_feature(session, event, name)
    return result
