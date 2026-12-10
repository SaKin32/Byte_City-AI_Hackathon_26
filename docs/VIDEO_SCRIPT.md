# Night Watch — 3-Minute Explanation Video Script

## [0:00 – 0:30] Problem & Architecture Overview
"Hi everyone, this is our solution for Night Watch — a real-time fraud rule engine built with Python 3.11, FastAPI, and asyncio, running as a single-process, single-worker in-memory service.
Every simulated banking night is isolated by `session_id` inside `InMemoryStore`, exposing only `GET /health` and `POST /decide`."

## [0:30 – 1:10] Messy Delivery, Ordering & Idempotency
"Network delivery in Night Watch is messy: events arrive out of order, concurrently, twice, or get dropped.
In `app/sequencer.py`, each session has its own `asyncio.Lock` and `asyncio.Condition`.
- Out-of-order events wait on the condition without polling or sleeping, waking up immediately when the missing `seq` arrives.
- If a `seq` is truly dropped, the gap timer waits `gap_timeout_ms` (1500 ms), while capping consecutive drops under 5.5 seconds so we never hit the 8-second HTTP timeout.
- Crucially, a `seq` that has already arrived and is executing — such as a slow rule compilation — is marked `in_processing` so the gap timer never skips it.
- Concurrent or late duplicates share the in-flight `Future` or cached outcome and return the exact first status and body, while payload mismatches return `409 PAYLOAD_MISMATCH` and late dropped copies return `409 STALE_SEQ`."

## [1:10 – 1:50] English-to-JSON Rule Compiler
"Rules arrive as spoken English in `SESSION_START` and `RULES_UPDATE`.
`app/compiler.py` compiles each rule in parallel via the Gemini API at `temperature=0` using a prompt containing the full Keyword Table, Section 1.7 conventions, operator semantics, and look-alike feature distinctions.
Compiled ASTs are strictly validated and cached by rule text hash, with retries and optional fallback key/model support. Event and memo data are never sent to the LLM."

## [1:50 – 2:35] Pure Rule Engine, 49 Features & Bank Ledger
"At runtime, `app/features.py` computes all 8 built-in facts and all 49 `f.*` features over the session's valid processed history using exact Dhaka time (`UTC+06:00`) and inclusive `[t-W, t]` windows.
`app/engine.py` evaluates enabled rules in `(priority, id)` order with strict JSON typing (`bool` is never `int`), Unicode NFC case-insensitive `contains_any`, and isolated multi-match combination in `combine_matched_rules`.
`app/ledger.py` runs the 7-step pipeline: money-in credits, frozen-account checks, available balance checks, rule evaluation, Dhaka-hour hold capacity enforcement, account freezing, `INTERNAL` transfer credits, and `ANALYST_VERDICT` resolution."

## [2:35 – 3:00] Verification & Night 0 Replay
"Every requirement in `NIGHT_WATCH_SPEC.md` is covered by unit and adversarial tests (`pytest`), and `replay.py` replays `Night_Watch_Night_0.json` honoring out-of-order waves with a 100% field-by-field match. Thank you!"
