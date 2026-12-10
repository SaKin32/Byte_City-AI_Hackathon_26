"""Request parsing, strict schema validation, and payload cleaning (R1-R8, E1-E11)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

VALID_EVENT_TYPES = frozenset(
    {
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
    }
)

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})
RULE_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
RULE_REASONS = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)


@dataclass(slots=True)
class ValidationError(Exception):
    """Structured API error returning exact HTTP status and {"error": code}."""

    status_code: int
    error_code: str


@dataclass(slots=True)
class ValidatedEvent:
    """Holds both exact raw payload (for duplicate/mismatch checks) and cleaned copy."""

    raw_payload: dict[str, Any]
    cleaned_event: dict[str, Any]


def json_equal(a: Any, b: Any) -> bool:
    """Strict JSON value + type equality (booleans never equal ints)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(json_equal(x, y) for x, y in zip(a, b))
    return a == b


def parse_raw_body(raw_bytes: bytes) -> dict[str, Any]:
    """Parse raw request body as a JSON object (E1)."""
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(400, "MALFORMED_JSON") from exc
    if not isinstance(parsed, dict):
        raise ValidationError(400, "MALFORMED_JSON")
    return parsed


def _require_present(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str, *, allow_empty: bool = False) -> str:
    val = _require_present(obj, key)
    if not isinstance(val, str):
        raise ValidationError(400, "INVALID_FIELD")
    if not allow_empty and val == "":
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_enum(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> str:
    val = _require_str(obj, key)
    if val not in allowed:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_int(obj: dict[str, Any], key: str, *, min_val: int | None = None) -> int:
    val = _require_present(obj, key)
    if type(val) is not int:
        raise ValidationError(400, "INVALID_FIELD")
    if min_val is not None and val < min_val:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    val = _require_present(obj, key)
    if type(val) is not bool:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_present(obj, key)
    if not isinstance(val, dict):
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_timestamp(obj: dict[str, Any], key: str) -> str:
    val = _require_str(obj, key)
    if not TIMESTAMP_RE.fullmatch(val):  # match() + "$" would accept a trailing "\n"
        raise ValidationError(400, "INVALID_FIELD")
    try:
        datetime.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc
    return val


def _require_date_or_null(obj: dict[str, Any], key: str) -> str | None:
    if key not in obj:
        raise ValidationError(400, "MISSING_FIELD")
    val = obj[key]
    if val is None:
        return None
    if not isinstance(val, str) or not DATE_RE.fullmatch(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        date.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc
    return val


def _validate_optional_memo(obj: dict[str, Any]) -> str | None:
    if "memo" not in obj or obj["memo"] is None:
        return None
    val = obj["memo"]
    if not isinstance(val, str):
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _validate_customer(raw_customer: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _require_str(raw_customer, "id"),
        "segment": _require_enum(raw_customer, "segment", SEGMENTS),
        "age_band": _require_enum(raw_customer, "age_band", AGE_BANDS),
        "account_age_days": _require_int(raw_customer, "account_age_days", min_val=0),
        "last_active_days": _require_int(raw_customer, "last_active_days", min_val=0),
        "avg_monthly_out": _require_int(raw_customer, "avg_monthly_out", min_val=0),
        "home_geo": _require_str(raw_customer, "home_geo"),
    }


def _validate_counterparty(raw_cp: dict[str, Any]) -> dict[str, Any]:
    return {
        "account_id": _require_str(raw_cp, "account_id"),
        "bank": _require_str(raw_cp, "bank"),
        "name": _require_str(raw_cp, "name"),
        "first_seen": _require_date_or_null(raw_cp, "first_seen"),
    }


def _validate_beneficiary(raw_ben: dict[str, Any]) -> dict[str, Any]:
    return {
        "account_id": _require_str(raw_ben, "account_id"),
        "bank": _require_str(raw_ben, "bank"),
        "name": _require_str(raw_ben, "name"),
    }


def _validate_merchant(raw_merchant: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _require_str(raw_merchant, "id"),
        "category": _require_str(raw_merchant, "category"),
        "country": _require_str(raw_merchant, "country"),
    }


def _validate_ruleset(raw_rules: dict[str, Any]) -> dict[str, Any]:
    version = _require_str(raw_rules, "version")
    default_obj = _require_dict(raw_rules, "default")
    default_decision = _require_enum(default_obj, "decision", RULE_DECISIONS)
    default_reason = _require_enum(default_obj, "reason", RULE_REASONS)

    rules_list = _require_present(raw_rules, "rules")
    if not isinstance(rules_list, list):
        raise ValidationError(400, "INVALID_FIELD")

    cleaned_rules: list[dict[str, Any]] = []
    for item in rules_list:
        if not isinstance(item, dict):
            raise ValidationError(400, "INVALID_FIELD")
        cleaned_rules.append(
            {
                "id": _require_str(item, "id"),
                "priority": _require_int(item, "priority"),
                "enabled": _require_bool(item, "enabled"),
                "text": _require_str(item, "text"),
            }
        )

    return {
        "version": version,
        "default": {"decision": default_decision, "reason": default_reason},
        "rules": cleaned_rules,
    }


def _validate_config(raw_config: dict[str, Any]) -> dict[str, Any]:
    night_start = _require_timestamp(raw_config, "night_start")
    night_end = _require_timestamp(raw_config, "night_end")
    hold_capacity = _require_int(raw_config, "hold_capacity_per_hour", min_val=0)
    gap_timeout = _require_int(raw_config, "gap_timeout_ms", min_val=0)

    raw_accounts = _require_present(raw_config, "accounts")
    if not isinstance(raw_accounts, list):
        raise ValidationError(400, "INVALID_FIELD")

    cleaned_accounts: list[dict[str, Any]] = []
    for acc in raw_accounts:
        if not isinstance(acc, dict):
            raise ValidationError(400, "INVALID_FIELD")
        cleaned_accounts.append(
            {
                "account_id": _require_str(acc, "account_id"),
                "customer_id": _require_str(acc, "customer_id"),
                "balance": _require_int(acc, "balance", min_val=0),
            }
        )

    rules = _validate_ruleset(_require_dict(raw_config, "rules"))
    return {
        "night_start": night_start,
        "night_end": night_end,
        "hold_capacity_per_hour": hold_capacity,
        "gap_timeout_ms": gap_timeout,
        "accounts": cleaned_accounts,
        "rules": rules,
    }


def validate_event(
    raw_payload: dict[str, Any],
    *,
    session_exists: bool,
    session_accounts: set[str] | None = None,
) -> ValidatedEvent:
    """Validate envelope, session existence, type-specific fields, and accounts."""
    session_id = _require_str(raw_payload, "session_id")
    seq = _require_int(raw_payload, "seq", min_val=1)
    event_type = _require_str(raw_payload, "type")
    if event_type not in VALID_EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")

    ts = _require_timestamp(raw_payload, "ts")
    received_at = _require_timestamp(raw_payload, "received_at")

    if event_type != "SESSION_START" and not session_exists:
        raise ValidationError(400, "UNKNOWN_SESSION")

    cleaned: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "type": event_type,
        "ts": ts,
        "received_at": received_at,
    }

    if event_type == "SESSION_START":
        if seq != 1:
            raise ValidationError(400, "INVALID_FIELD")
        cleaned["config"] = _validate_config(_require_dict(raw_payload, "config"))
    elif event_type == "SESSION_END":
        pass
    elif event_type == "RULES_UPDATE":
        cleaned["rules"] = _validate_ruleset(_require_dict(raw_payload, "rules"))
    elif event_type == "ANALYST_VERDICT":
        cleaned["ref_seq"] = _require_int(raw_payload, "ref_seq", min_val=1)
        cleaned["verdict"] = _require_enum(raw_payload, "verdict", VERDICTS)
    elif event_type == "SIM_SWAP":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
    elif event_type == "DEVICE_CHANGE":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["old_device_id"] = _require_str(raw_payload, "old_device_id")
        cleaned["new_device_id"] = _require_str(raw_payload, "new_device_id")
    elif event_type == "PASSWORD_RESET":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["device_id"] = _require_str(raw_payload, "device_id")
        cleaned["method"] = _require_str(raw_payload, "method")
    elif event_type == "LOGIN":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["device_id"] = _require_str(raw_payload, "device_id")
        cleaned["geo"] = _require_str(raw_payload, "geo")
        cleaned["success"] = _require_bool(raw_payload, "success")
    elif event_type == "BENEFICIARY_ADD":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["beneficiary"] = _validate_beneficiary(_require_dict(raw_payload, "beneficiary"))
    elif event_type == "SALARY_CREDIT":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["account_id"] = _require_str(raw_payload, "account_id")
        cleaned["amount"] = _require_int(raw_payload, "amount", min_val=1)
        cleaned["source"] = _require_str(raw_payload, "source")
    elif event_type == "REMITTANCE_IN":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["account_id"] = _require_str(raw_payload, "account_id")
        cleaned["amount"] = _require_int(raw_payload, "amount", min_val=1)
        cleaned["source_country"] = _require_str(raw_payload, "source_country")
    elif event_type == "BILL_PAY":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["account_id"] = _require_str(raw_payload, "account_id")
        cleaned["amount"] = _require_int(raw_payload, "amount", min_val=1)
        cleaned["biller_category"] = _require_str(raw_payload, "biller_category")
    elif event_type == "CARD_TXN":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["account_id"] = _require_str(raw_payload, "account_id")
        cleaned["amount"] = _require_int(raw_payload, "amount", min_val=1)
        cleaned["card_id"] = _require_str(raw_payload, "card_id")
        cleaned["merchant"] = _validate_merchant(_require_dict(raw_payload, "merchant"))
        cleaned["entry_mode"] = _require_enum(raw_payload, "entry_mode", ENTRY_MODES)
    elif event_type == "MFS_CASHOUT":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["account_id"] = _require_str(raw_payload, "account_id")
        cleaned["amount"] = _require_int(raw_payload, "amount", min_val=1)
        cleaned["agent_id"] = _require_str(raw_payload, "agent_id")
        cleaned["geo"] = _require_str(raw_payload, "geo")
        memo = _validate_optional_memo(raw_payload)
        if memo is not None:
            cleaned["memo"] = memo
    elif event_type == "TRANSFER":
        cleaned["customer"] = _validate_customer(_require_dict(raw_payload, "customer"))
        cleaned["account_id"] = _require_str(raw_payload, "account_id")
        cleaned["amount"] = _require_int(raw_payload, "amount", min_val=1)
        cleaned["rail"] = _require_enum(raw_payload, "rail", RAILS)
        cleaned["device_id"] = _require_str(raw_payload, "device_id")
        cleaned["geo"] = _require_str(raw_payload, "geo")
        cleaned["counterparty"] = _validate_counterparty(_require_dict(raw_payload, "counterparty"))
        memo = _validate_optional_memo(raw_payload)
        if memo is not None:
            cleaned["memo"] = memo

    if event_type in MONEY_TYPES and session_accounts is not None:
        if cleaned["account_id"] not in session_accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
        if event_type == "TRANSFER" and cleaned["rail"] == "INTERNAL":
            if cleaned["counterparty"]["account_id"] not in session_accounts:
                raise ValidationError(400, "UNKNOWN_ACCOUNT")

    return ValidatedEvent(raw_payload=raw_payload, cleaned_event=cleaned)
