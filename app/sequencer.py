"""Per-session sequence ordering, gap timeout, and idempotency coordinator (O1-O7, E7, E8)."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from app.compiler import CompilationError, RuleCompiler
from app.store import InMemoryStore, PendingEntry, SessionState
from app.validation import ValidationError, json_equal, validate_event

MAX_TOTAL_GAP_WAIT_S = 5.5

EventProcessor = Callable[
    [SessionState, dict[str, Any], dict[str, Any] | None],
    tuple[int, dict[str, Any]],
]


def _default_processor(
    session: SessionState,
    cleaned_event: dict[str, Any],
    compiled_ruleset: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    """Phase 3 default processor (replaced by full ledger pipeline in Phase 4)."""
    if cleaned_event["type"] in ("SESSION_START", "RULES_UPDATE") and compiled_ruleset is not None:
        session.active_ruleset = compiled_ruleset
    session.history.append(cleaned_event)
    return 200, {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


class Sequencer:
    """Coordinates per-session seq ordering, gap timers, and duplicate responses."""

    def __init__(
        self,
        store: InMemoryStore,
        compiler: RuleCompiler | None = None,
        processor: EventProcessor | None = None,
    ) -> None:
        self.store = store
        self.compiler = compiler or RuleCompiler()
        self.processor = processor or _default_processor

    async def dispatch(self, raw_payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Validate, order, deduplicate, and process a single event."""
        request_arrival = time.monotonic()
        session_id = raw_payload.get("session_id")
        session = self.store.get_session(session_id) if isinstance(session_id, str) else None
        session_accounts = set(session.accounts.keys()) if session is not None else None

        validated = validate_event(
            raw_payload,
            session_exists=session is not None,
            session_accounts=session_accounts,
        )
        cleaned = validated.cleaned_event
        seq: int = cleaned["seq"]
        event_type: str = cleaned["type"]

        if event_type == "SESSION_START" and session is None:
            session = self.store.create_session(cleaned["session_id"])
            cfg = cleaned["config"]
            session.gap_timeout_ms = cfg["gap_timeout_ms"]
            session.hold_capacity_per_hour = cfg["hold_capacity_per_hour"]
            for acc in cfg["accounts"]:
                session.accounts[acc["account_id"]] = acc["balance"]
                session.account_customers[acc["account_id"]] = acc["customer_id"]

        assert session is not None
        assert session.condition is not None

        compile_task: asyncio.Task[dict[str, Any]] | None = None
        if event_type == "SESSION_START":
            compile_task = asyncio.create_task(self.compiler.compile_ruleset(cleaned["config"]["rules"]))
        elif event_type == "RULES_UPDATE":
            compile_task = asyncio.create_task(self.compiler.compile_ruleset(cleaned["rules"]))

        loop = asyncio.get_running_loop()
        future_to_wait: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with session.condition:
            if seq in session.outcomes:
                if compile_task is not None:
                    compile_task.cancel()
                stored_raw, status_code, body = session.outcomes[seq]
                if not json_equal(raw_payload, stored_raw):
                    raise ValidationError(409, "PAYLOAD_MISMATCH")
                return status_code, body

            if seq in session.pending:
                if compile_task is not None:
                    compile_task.cancel()
                entry = session.pending[seq]
                if not json_equal(raw_payload, entry.raw_payload):
                    raise ValidationError(409, "PAYLOAD_MISMATCH")
                future_to_wait = entry.future
            elif seq < session.next_expected_seq or seq in session.skipped_seqs:
                if compile_task is not None:
                    compile_task.cancel()
                raise ValidationError(409, "STALE_SEQ")
            else:
                my_future: asyncio.Future[tuple[int, dict[str, Any]]] = loop.create_future()
                session.pending[seq] = PendingEntry(raw_payload=raw_payload, future=my_future)
                session.condition.notify_all()

        if future_to_wait is not None:
            return await asyncio.shield(future_to_wait)

        try:
            return await self._wait_and_execute(
                session=session,
                seq=seq,
                raw_payload=raw_payload,
                cleaned=cleaned,
                compile_task=compile_task,
                request_arrival=request_arrival,
            )
        except Exception as exc:
            async with session.condition:
                entry = session.pending.pop(seq, None)
                session.in_processing.discard(seq)
                if entry is not None and not entry.future.done():
                    entry.future.set_exception(exc)
                session.condition.notify_all()
            raise

    async def _wait_and_execute(
        self,
        *,
        session: SessionState,
        seq: int,
        raw_payload: dict[str, Any],
        cleaned: dict[str, Any],
        compile_task: asyncio.Task[dict[str, Any]] | None,
        request_arrival: float,
    ) -> tuple[int, dict[str, Any]]:
        assert session.condition is not None
        gap_timeout_s = session.gap_timeout_ms / 1000.0
        request_deadline = request_arrival + MAX_TOTAL_GAP_WAIT_S

        async with session.condition:
            while session.next_expected_seq < seq:
                head = session.next_expected_seq
                if head in session.pending or head in session.in_processing:
                    # Head seq has arrived or is actively executing (O4): never skip it.
                    await session.condition.wait()
                    continue

                now = time.monotonic()
                if head not in session.gap_started_at:
                    session.gap_started_at[head] = now

                gap_deadline = session.gap_started_at[head] + gap_timeout_s
                effective_deadline = min(gap_deadline, request_deadline)
                remaining = effective_deadline - now

                if remaining <= 0:
                    session.skipped_seqs.add(head)
                    session.gap_started_at.pop(head, None)
                    session.next_expected_seq = head + 1
                    session.condition.notify_all()
                    continue

                try:
                    await asyncio.wait_for(session.condition.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    pass

            # It is now our seq's turn (O1). Mark in_processing so O4 protects us.
            session.in_processing.add(seq)
            session.gap_started_at.pop(seq, None)

        compiled_ruleset: dict[str, Any] | None = None
        compilation_failed = False
        if compile_task is not None:
            try:
                compiled_ruleset = await compile_task
            except CompilationError:
                compilation_failed = True

        async with session.condition:
            if compilation_failed:
                status_code = 422
                body: dict[str, Any] = {"error": "COMPILATION_FAILED"}
                if cleaned["type"] == "SESSION_START" and session.active_ruleset is None:
                    session.active_ruleset = {
                        "version": cleaned["config"]["rules"]["version"],
                        "default": cleaned["config"]["rules"]["default"],
                        "rules": [],
                    }
            else:
                status_code, body = self.processor(session, cleaned, compiled_ruleset)

            session.outcomes[seq] = (raw_payload, status_code, body)
            entry = session.pending.pop(seq, None)
            session.in_processing.discard(seq)
            session.next_expected_seq = seq + 1
            if entry is not None and not entry.future.done():
                entry.future.set_result((status_code, body))
            session.condition.notify_all()
            return status_code, body
