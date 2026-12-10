"""Bank ledger state, balances, holds, freezes, verdicts, and decision pipeline."""

from __future__ import annotations

from typing import Any

from app.store import SessionState


def process_event_stub(session: SessionState, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Phase 1 stub for ledger processing (Phase 4 implements full pipeline)."""
    return 200, {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
