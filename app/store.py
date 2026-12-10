"""In-memory session store and global rule compilation cache."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass(slots=True)
class PendingEntry:
    """Tracks an arrived seq waiting for or undergoing turn execution."""

    raw_payload: dict[str, Any]
    future: asyncio.Future[tuple[int, dict[str, Any]]]


@dataclass
class SessionState:
    """Isolated state for a single simulated night (session_id)."""

    session_id: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    condition: asyncio.Condition | None = None
    next_expected_seq: int = 1
    outcomes: dict[int, tuple[dict[str, Any], int, dict[str, Any]]] = field(default_factory=dict)
    pending: dict[int, PendingEntry] = field(default_factory=dict)
    in_processing: set[int] = field(default_factory=set)
    skipped_seqs: set[int] = field(default_factory=set)
    gap_started_at: dict[int, float] = field(default_factory=dict)
    accounts: dict[str, int] = field(default_factory=dict)
    account_customers: dict[str, str] = field(default_factory=dict)
    frozen_accounts: set[str] = field(default_factory=set)
    open_holds: dict[int, dict[str, Any]] = field(default_factory=dict)
    hold_capacity_used: dict[tuple[date, int], int] = field(default_factory=dict)
    hold_capacity_per_hour: int = 0
    gap_timeout_ms: int = 1500
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    history: list[dict[str, Any]] = field(default_factory=list)
    processed_events_by_seq: dict[int, dict[str, Any]] = field(default_factory=dict)
    active_ruleset: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self.condition = asyncio.Condition(self.lock)


class InMemoryStore:
    """Single-process in-memory store across isolated sessions."""

    def __init__(self) -> None:
        self.sessions: dict[str, SessionState] = {}
        self.compiled_rule_cache: dict[str, dict[str, Any]] = {}

    def get_session(self, session_id: str) -> SessionState | None:
        return self.sessions.get(session_id)

    def create_session(self, session_id: str) -> SessionState:
        session = SessionState(session_id=session_id)
        self.sessions[session_id] = session
        return session

    def reset(self) -> None:
        self.sessions.clear()
        self.compiled_rule_cache.clear()
