# Night Watch — Architecture Specification

## 1. Overview & Runtime Model
Night Watch is a single-process, single-worker asynchronous HTTP service built on **Python 3.11+**, **FastAPI**, **Uvicorn**, and **asyncio**, with all session state kept in memory.

- **Endpoints**:
  - `GET /health` -> `200 {"status": "ok"}`
  - `POST /decide` -> Synchronous event evaluation returning HTTP `200`, `400`, `409`, or `422`.
- **Single-Process / Single-Worker**:
  - Because state (`balances`, `holds`, `frozen_accounts`, `confirmed_fraud`, `history`, `seq` ordering, `compiled_rules`) is stored in process memory, deployment MUST run `uvicorn ... --workers 1` on a single always-on instance (no scale-out, no auto-sleep).
- **Time Budget**:
  - Every `POST /decide` call has a strict **8-second** end-to-end SLA (including out-of-order waiting and LLM rule compilation).
- **Session Isolation**:
  - Every `session_id` has an isolated `SessionState`. Nothing carries over between sessions except the stateless, text-hashed rule compilation cache (which maps normalized rule text + ruleset compilation to pure rule ASTs, containing zero customer/event/memo data).

---

## 2. Module Breakdown

| Module | Responsibility |
|---|---|
| `app/api.py` | FastAPI app initialization, lifespan, custom error handlers (disabling default FastAPI 422/500), raw request body reading, `GET /health`, `POST /decide`, response serialization. |
| `app/validation.py` | Manual JSON parsing (`400 MALFORMED_JSON`), envelope & type-specific schema validation (`400 MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`), strict type checking (`bool` is not `int`), timestamp/date validation (`YYYY-MM-DDTHH:MM:SS+06:00`, `YYYY-MM-DD`), stripping unknown extra fields into `cleaned_event` while preserving `raw_payload` for `PAYLOAD_MISMATCH`. |
| `app/store.py` | Global `InMemoryStore` holding `sessions: dict[str, SessionState]`, global rule compilation cache (`sha256(rule.text) -> CompiledRule`), and shared `RuleCompiler` instance. |
| `app/sequencer.py` | Per-session `asyncio.Lock` and `asyncio.Condition` ordering coordinator. Handles duplicate detection & in-flight coalescing (`O5`), `PAYLOAD_MISMATCH` (`E7`), `STALE_SEQ` (`E8`), out-of-order buffering, `gap_timeout_ms` waiting (`O2–O4`), and bounded total wait (< 8 s). |
| `app/compiler.py` | Gemini API client (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional fallback key/model via env vars). Compiles English rules into structured rule ASTs (`when`, `then`, `stop`) using a deterministic prompt containing the full Keyword Table, §1.7 conventions, operator semantics, and varied examples. Supports parallel rule compilation, text-hash caching, retries, strict schema validation, and `422 COMPILATION_FAILED` as last resort. |
| `app/ledger.py` | Per-session bank state & 7-step decision pipeline (`M1–M8`): account balances/reservations, frozen accounts, Dhaka-hour hold capacity tracking, `INTERNAL` transfer credits, `ANALYST_VERDICT` resolution & `confirmed_fraud` tracking, `SESSION_START` / `RULES_UPDATE` application, and event history recording. |
| `app/features.py` | Computes all 8 built-in facts and all 49 `f.*` features over session history (`F1–F6`, `P6`). Enforces Dhaka time (`UTC+06:00`), inclusive `[t-W, t]` windows, floor minutes, type-aware distinct sets, and constructs the `facts` dict containing only `f.*` and built-in facts referenced by enabled rules in the live ruleset. |
| `app/engine.py` | Pure-function rule evaluator (`G1–G11`): priority + codepoint tie-break sorting, `enabled` filtering, condition tree (`all`, `any`, `not`, leaf), strict JSON type operators, Unicode NFC + lowercase `contains_any`, `stop` flag, and a single isolated `combine_matched_rules()` function (`G4`). |

---

## 3. Request Lifecycle (`POST /decide`)

1. **Raw Parse & Structural Validation (`validation.py`)**
   - Read raw request bytes and decode JSON (`400 MALFORMED_JSON` if invalid JSON or root is not a JSON `dict`).
   - Validate envelope (`session_id`, `seq`, `type`, `ts`, `received_at`) and `type` against known 15 event types (`400 MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`).
   - Validate event-specific required fields, enum values, positive integers (`amount`, `seq`, `ref_seq`), non-negative integers, `first_seen` (`YYYY-MM-DD` or `null`), optional `memo` (`string` or `null`), `config` on `SESSION_START`, `rules` on `RULES_UPDATE`.
   - Produce two views:
     - `raw_payload`: the exact parsed JSON dict (for exact `PAYLOAD_MISMATCH` equality checks, including strict type comparison so `1` != `true`).
     - `cleaned_event`: a normalized copy containing only documented fields (unknown extra fields stripped so rules/features never see them).
   - **Rule:** Any `400` from step 1 mutates zero state, is not stored, and does not claim a `seq` turn (`E10`).

2. **Session Lookup & `SESSION_START` Gate (`store.py`, `sequencer.py`)**
   - If `type != "SESSION_START"` and `session_id` does not exist in `store`: return `400 UNKNOWN_SESSION` (`E5`), mutating zero state.
   - If `type != "SESSION_START"` and event is a money event (`M1`): validate `account_id` (and `counterparty.account_id` if `TRANSFER` with `rail == "INTERNAL"`) is in `session.accounts` (`400 UNKNOWN_ACCOUNT`, `E6`), mutating zero state.
   - Note: `SESSION_START` must have `seq == 1` (`400 INVALID_FIELD` if not). If `session_id` already exists when `SESSION_START` arrives at `seq == 1`, it goes through the duplicate / `PAYLOAD_MISMATCH` check cleanly.

3. **Pre-Turn Idempotency, Stale Check & Pre-Compilation (`sequencer.py`, `compiler.py`)**
   - Under `session.lock`:
     - If `seq` already has a **completed** outcome (200 or 422):
       - Compare `raw_payload` with stored `raw_payload` (strict JSON value + type equality).
       - If different -> return `409 PAYLOAD_MISMATCH` (`E7`).
       - If identical -> return exact cached `(status_code, body)` immediately (`O5`, `O6`).
     - If `seq` is currently **in-flight** (arrived earlier, waiting or processing):
       - Compare `raw_payload` with the in-flight entry's `raw_payload`.
       - If different -> return `409 PAYLOAD_MISMATCH`.
       - If identical -> await the shared `asyncio.Future` / `Condition` and return the exact same `(status_code, body)` (`O5`).
     - If `seq < session.next_expected_seq` (and not stored):
       - The night has already moved past `seq` without it -> return `409 STALE_SEQ` (`E8`).
     - Otherwise, register `seq` as **arrived / pending** (`pending[seq]`).
   - **Early Parallel Compilation**:
     - If `type in ("SESSION_START", "RULES_UPDATE")`, start compiling the ruleset via `compiler.py` immediately upon arrival (in parallel with any `seq` wait, and compiling individual rules in parallel via `asyncio.gather`), while only *applying* the compiled ruleset when `seq` reaches its turn (`L1`, `O1`).
     - *Important for `400` safety*: `SESSION_START` creates `SessionState` only if its structural validation succeeded (step 1). If its rule compilation fails with `422 COMPILATION_FAILED`, `Rule Language §1.8` states the session STILL exists with `config` and `accounts` and empty rules (`default` only), and the `422` is stored under `seq=1`!

4. **Ordering & Gap Timer (`sequencer.py`)**
   - `session.next_expected_seq` starts at `1`.
   - When `seq == session.next_expected_seq`, this coroutine owns the turn:
     - Mark `seq` as **processing** (`in_processing.add(seq)`) so no gap timer can ever skip it (`O4`).
     - Release lock while running async I/O (waiting for an already-started compilation task if `SESSION_START`/`RULES_UPDATE`), then re-acquire lock to execute the synchronous pipeline & store result.
     - Advance `session.next_expected_seq` past `seq` (and past any consecutive already-skipped gaps if tracked, though normally `next_expected_seq = seq + 1`), record outcome in `session.outcomes[seq]`, resolve waiting duplicate futures, and `notify_all()` on `session.condition`.
   - When `seq > session.next_expected_seq`:
     - Wait on `session.condition` until `session.next_expected_seq == seq` or the gap at `session.next_expected_seq` times out.
     - Gap timeout handling (`O2`, `C5`):
       - While `session.next_expected_seq < seq`:
         - If `next_expected_seq` has NOT arrived in `pending` and is NOT `in_processing`: wait up to `gap_timeout_ms` (1500 ms) from when `next_expected_seq` became the head gap (capped by the overall request deadline, e.g. remaining budget out of 7.0 s so we never hit the 8 s HTTP timeout!).
         - If `next_expected_seq` arrives or is `in_processing` (`O4`), do NOT skip it; wait for it to finish.
         - If `gap_timeout_ms` elapses and `next_expected_seq` still has not arrived, mark `next_expected_seq` as **given up** (`skipped_seqs.add(next_expected_seq)`), advance `next_expected_seq += 1`, and `notify_all()`.
       - Notice: because a gap timer for `next_expected_seq` starts once the first higher `seq` sees that gap, and multiple consecutive missing `seq`s might exist, detailed consecutive-gap capping will be designed in Phase 3 so total request wait never approaches 8 s (`C5`).

5. **Decision Pipeline & State Update (`ledger.py`, `features.py`, `engine.py`)**
   - Inside `session.lock`, at `seq`'s turn:
   - `SESSION_START`: Initialize accounts, `hold_capacity_per_hour`, `gap_timeout_ms`, active ruleset (or empty rules with `default` on compilation failure -> 422), append to history? (Note: `SESSION_START` is non-money; store ACK or 422).
   - `RULES_UPDATE`: If compilation succeeded, replace `session.active_ruleset` (`G1`). If failed, keep previous ruleset and store/return `422 COMPILATION_FAILED` (`L7`).
   - `ANALYST_VERDICT`: Resolve open hold (`FRAUD` releases sender reservation; `LEGIT` captures and credits `INTERNAL` receiver) and if `verdict == "FRAUD"` on any processed `TRANSFER` in history, mark `counterparty.account_id` in `confirmed_fraud_payees` (`M6`, `M7`). Return standard `ACK`.
   - Other non-money events (`LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `SESSION_END`): append to `session.history`, return standard `ACK` (`P2`).
   - Money events (`M2`):
     1. Money in (`SALARY_CREDIT`, `REMITTANCE_IN`): credit `account_id`, return `APPROVE`, `["NONE"]`, `matched_rules=[]`, `actions=[]`, `facts={}`, `balance_after`, `explanation`.
     2. Frozen `account_id`: `DECLINE`, `["ACCOUNT_FROZEN"]`, `matched_rules=[]`, `actions=[]`, `facts={}`, `balance_after`, `explanation`.
     3. `available_balance < amount`: `DECLINE`, `["INSUFFICIENT_FUNDS"]`, `matched_rules=[]`, `actions=[]`, `facts={}`, `balance_after`, `explanation`.
     4. Rule engine:
        - Collect all `f.*` and built-in fact names referenced by **enabled** rules in `active_ruleset` (`P6`).
        - Compute those facts (`features.py`).
        - Evaluate enabled rules sorted by `(priority, id)` (`engine.py`).
        - Combine matched rules via `combine_matched_rules()` (`G4`).
     5. Hold capacity check: if `decision == "HOLD"` and `hold_count[(dhaka_date, dhaka_hour)] >= hold_capacity_per_hour`: set `decision = "APPROVE"`, `reason_codes = ["HOLD_CAPACITY_EXCEEDED"]` (keep `matched_rules`).
     6. Freeze check: if final `decision == "DECLINE"` and any matched `DECLINE` rule has `freeze == True`: set `actions = [{"type": "FREEZE", "account_id": account_id}]` and mark `account_id` frozen.
     7. Apply money effect (`APPROVE` debits + credits `INTERNAL` receiver; `HOLD` reserves + records open hold + increments Dhaka-hour capacity; `DECLINE` no balance change), set `balance_after`, generate faithful `explanation`, append event to `session.history`, store response under `seq`.

---

## 4. `[DECIDE]` & Ambiguities Logged in Phase 0

1. **`G4` — Combining Multiple Matched Rules (`[DECIDE]`)**:
   - The PDFs confirm multiple rules can match in one evaluation (`Problem Statement §8.2` "From the matched rules... Order matters", `§10.2` step 6 "any matched DECLINE rule has freeze: true", `Rule Language §1.2` `stop: false`).
   - However, neither PDF explicitly defines precedence when matched rules disagree on `decision` or how `reason_codes` are merged.
   - **Adopted Decision (isolated in `engine.combine_matched_rules`)**:
     - `decision`: strictest wins (`DECLINE > HOLD > APPROVE`).
     - `reason_codes`: reasons of all matched rules in evaluation order, deduplicated preserving first occurrence, `"NONE"` stripped, defaulting to `["NONE"]` if empty.
2. **Participant Guidelines (`S4`)**:
   - Referenced in `Problem Statement` (p. 4) and `NIGHT_WATCH_SPEC.md` (`S4`), but not yet present in `docs/`. Needs review once provided.
3. **Compilation of Unknown Keywords (`Rule Language §1.2`, `§1.6 item 5`, `§1.8`)**:
   - `Rule Language` explicitly states a rule may mention something outside the Keyword Table and that reads a missing fact (`G11`). Therefore, the compiler must NOT fail with `422` solely because a phrase refers to an undefined metric; it should map it to a non-table identifier (or `unknown.<slug>`) that evaluates as missing at runtime and is omitted from `facts` (`P6`).
