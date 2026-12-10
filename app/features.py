"""Built-in facts and history-based feature computation."""

from __future__ import annotations

from typing import Any

from app.store import SessionState


def extract_required_facts(ruleset: dict[str, Any]) -> list[str]:
    """Return ordered list of non-event.* fact keywords referenced by enabled rules."""
    return []


def compute_facts(
    session: SessionState,
    event: dict[str, Any],
    required_facts: list[str],
) -> dict[str, Any]:
    """Phase 1 stub for built-in facts and f.* features (Phase 6 implements all)."""
    return {}
