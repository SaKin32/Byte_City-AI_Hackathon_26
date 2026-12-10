# Night Watch — Real-Time Fraud Rule Engine (`Byte_City-AI_Hackathon_26`)

**Night Watch** is a single-process, single-worker asynchronous HTTP service built with **Python 3.11+**, **FastAPI**, **Uvicorn**, and **asyncio**. It enforces dynamic natural-English fraud rules (compiled via Gemini), per-session sequence ordering, sliding Dhaka-time behavioral features, and real-time bank ledger mechanics under an 8-second SLA.

---

## Core Architecture

All session state is stored strictly in memory (`InMemoryStore`), completely isolated per `session_id`:

| Module | Responsibility |
| :--- | :--- |
| `app/api.py` | Exposes **only** `GET /health` (`200 {"status": "ok"}`) and `POST /decide`. Overrides FastAPI default 422/500 handlers so every error returns `{"error": "<CODE>"}`. |
| `app/validation.py` | Manual raw JSON parsing (`400 MALFORMED_JSON`), strict schema validation across all 15 event types (`MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`), strict `bool` vs `int` checks, and separation of `raw_payload` vs `cleaned_event`. |
| `app/sequencer.py` | Per-session `asyncio.Lock` + `asyncio.Condition` coordinator. Orders events by `seq`, wakes immediately without polling, protects arrived/in-flight `seq`s from the gap timer, caps consecutive gap waits (`MAX_TOTAL_GAP_WAIT_S = 5.5s` under the `8s` SLA), coalesces concurrent duplicates, and enforces `409 PAYLOAD_MISMATCH` / `409 STALE_SEQ`. |
| `app/compiler.py` | Gemini API English-to-JSON rule compiler (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional fallback key/model). Uses `temperature=0`, JSON output, Keyword Table + `§1.7` conventions in system prompt, strict AST validation, parallel compilation, text-hash caching, and retries/fallback (`422 COMPILATION_FAILED`). Never sends event or memo data to the LLM. |
| `app/ledger.py` | Per-session bank state and 7-step decision pipeline: money-in credit (even on frozen accounts), frozen check, available balance check, rule evaluation, Dhaka-hour hold capacity check, `FREEZE` action, balance debit/reserve/`INTERNAL` credit, and `ANALYST_VERDICT` resolution + `confirmed_fraud` tracking. |
| `app/features.py` | Computes all 8 built-in facts and all 49 `f.*` features over session history with inclusive `[t - W, t]` Dhaka-time windows (`UTC+06:00`), floor minutes, and type-aware distinct counting. |
| `app/engine.py` | Pure-function rule evaluator supporting `(priority, id)` code-point ordering, `enabled`/`stop`, `all`/`any`/`not`, all 10 operators (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`), Unicode NFC + lowercase matching, and strict JSON types. |
| `app/store.py` | In-memory `SessionState` and global stateless rule-text AST cache. |
| `ui/` *(Optional Companion)* | Standalone Command Center UI (`ui/index.html` + `ui/server.py`) that runs separately on port `8080` and proxies to `/health` & `/decide` without modifying `app/api.py`. |

---

## Specification Compliance Summary

- **Constraints (`C1–C7`):** Single-process, single-worker (`--workers 1`), exposes strictly `/health` and `/decide`, zero hardcoded Night 0 literals or secrets in `app/`.
- **Validation & Errors (`E1–E11`, `R1–R8`):** Strict envelope/field checks; malformed JSON returns `400 {"error": "MALFORMED_JSON"}`; unknown types/sessions/accounts return structured `400` codes without mutating state.
- **Sequencing (`O1–O7`):** Out-of-order requests wait on `asyncio.Condition` and wake immediately; concurrent duplicates coalesce; conflicting payloads return `409 PAYLOAD_MISMATCH`; late expired sequences return `409 STALE_SEQ`.
- **Ledger & Holds (`P1–P3`, `M1–M8`):** Exact BDT ledger accounting, `INTERNAL` reserve transfers on `HOLD`, hourly hold capacity enforced in `Asia/Dhaka`, and `ANALYST_VERDICT` resolution.
- **Rules & Features (`G1–G11`, `F1–F6`):** Deterministic rule ordering, strictest-decision combination (`DECLINE > HOLD > APPROVE`), reason deduplication, and full 49-feature + 8-fact coverage.
- **LLM Compiler (`L1–L8`):** Parallel compilation, cache reuse, primary/fallback key+model rotation on `429`/errors, and zero PII/event leakage.

---

## API Contract

| Endpoint | Method | Response |
| :--- | :---: | :--- |
| `/health` | `GET` | `200 {"status": "ok"}` |
| `/decide` | `POST` | `200` decision payload (`ACK` / `APPROVE` / `HOLD` / `DECLINE`), or `400` / `409` / `422` / `500` `{"error": "<CODE>"}` |

---

## Key Design Decisions & Assumptions

1. **Combining Multiple Matched Rules (`G4 [DECIDE]`):**
   - Isolated in `app/engine.py::combine_matched_rules()`.
   - `decision`: strictest wins (`DECLINE > HOLD > APPROVE`).
   - `reason_codes`: collected in evaluation order, deduplicated preserving first occurrence, `"NONE"` stripped, defaulting to `["NONE"]` if empty.
2. **Consecutive Gap Timeout Budget:**
   - Single missing `seq` waits `gap_timeout_ms` (`1500 ms`). Consecutive missing `seq`s share a per-request budget capped at `5.5 s` so `POST /decide` never breaches the `8 s` HTTP timeout.
3. **Unknown Rule Keywords:**
   - Per `Rule Language §1.2` and `§1.6 item 5`, metrics outside the Keyword Table compile to non-table identifiers and evaluate as missing (`null`) at runtime rather than failing with `422`.

---

## Local Setup & Testing

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Add your GEMINI_API_KEY and GEMINI_MODEL
```

Run the full test suite:
```bash
pytest -v
```

Run the Night Watch engine & replay Night 0:
```bash
uvicorn app.api:app --host 127.0.0.1 --port 8000 --workers 1
python replay.py http://127.0.0.1:8000 --unique-session
```

*(Optional)* Launch or open the standalone **Night Watch Command Center UI**:
- **Live Hosted UI (Vercel):** https://night-watch-command-center.vercel.app (enter your Render/HTTPS engine URL in the **Engine** bar to test `/health`, `/decide`, and `Replay Night 0`)
- **Local UI Server:**
```bash
uvicorn ui.server:ui_app --host 127.0.0.1 --port 8080
# Open http://127.0.0.1:8080 in your browser
```

---

## Production Deployment (Always-On HTTPS, Single Worker)

1. Build and run `Dockerfile` (pre-configured with `--workers 1`):
   ```bash
   docker build -t night-watch .
   docker run -d --name night-watch --restart always -p 8000:8000 --env-file .env night-watch
   ```
2. Deploy on an always-on HTTPS platform (Render Starter, Railway, Fly.io with `min_machines_running=1` & `scale count 1`, or a VPS behind Caddy/Nginx).
3. Configure environment variables: `GEMINI_API_KEY`, `GEMINI_MODEL`, and optional `GEMINI_FALLBACK_API_KEY` / `GEMINI_FALLBACK_MODEL`.
4. Verify `GET https://<your-domain>/health` returns `200 {"status":"ok"}` and run `python replay.py https://<your-domain>`.
5. **Important:** Disable auto-deploy and do not restart after **10:00 PM BST on 10 Dec 2026** so in-memory session state stays intact throughout the 48-hour evaluation window.
