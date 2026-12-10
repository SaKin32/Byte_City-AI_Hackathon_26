"""Per-session sequence ordering, gap timeout, and idempotency coordinator."""

from __future__ import annotations

from typing import Any

from app.store import InMemoryStore


class Sequencer:
    """Coordinates per-session seq ordering and duplicate responses (Phase 3)."""

    def __init__(self, store: InMemoryStore) -> None:
        self.store = store

    async def dispatch(self, raw_payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Phase 1 stub returning standard ACK."""
        return 200, {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }
