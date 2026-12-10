"""HTTP error types and request parsing/validation (Phase 2 implements full schema)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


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


def parse_raw_body(raw_bytes: bytes) -> dict[str, Any]:
    """Parse raw request body as a JSON object (stub for Phase 1)."""
    import json

    try:
        parsed = json.loads(raw_bytes)
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(400, "MALFORMED_JSON") from exc
    if not isinstance(parsed, dict):
        raise ValidationError(400, "MALFORMED_JSON")
    return parsed
