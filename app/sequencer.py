"""Per-session sequence ordering, gap timeout, and idempotency coordinator."""

from __future__ import annotations

from typing import Any

from app.store import InMemoryStore
from app.validation import ValidatedEvent, validate_event


class Sequencer:
    """Coordinates per-session seq ordering and duplicate responses (Phase 3)."""

    def __init__(self, store: InMemoryStore) -> None:
        self.store = store

    async def dispatch(self, raw_payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Validate event and process via Phase 2 stub (Phase 3 adds ordering/idempotency)."""
        session_id = raw_payload.get("session_id")
        session = self.store.get_session(session_id) if isinstance(session_id, str) else None
        session_accounts = set(session.accounts.keys()) if session is not None else None

        validated: ValidatedEvent = validate_event(
            raw_payload,
            session_exists=session is not None,
            session_accounts=session_accounts,
        )
        cleaned = validated.cleaned_event

        if cleaned["type"] == "SESSION_START" and session is None:
            session = self.store.create_session(cleaned["session_id"])
            for acc in cleaned["config"]["accounts"]:
                session.accounts[acc["account_id"]] = acc["balance"]
                session.account_customers[acc["account_id"]] = acc["customer_id"]

        return 200, {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }
