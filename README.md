# Night Watch — Real-Time Fraud Rule Engine (`Byte_City-AI_Hackathon_26`)

Night Watch is a single-process, single-worker asynchronous HTTP service built with **Python 3.11+**, **FastAPI**, **Uvicorn**, and **asyncio** that enforces dynamic natural-English fraud rules, per-session sequence ordering, and real-time bank ledger mechanics.

---

## Architecture

All session state is stored strictly in memory (`InMemoryStore`), completely isolated per `session_id`:

- **`app/api.py`**: Exposes only `GET /health` (`200 {"status": "ok"}`) and `POST /decide`. Overrides default FastAPI 422/500 handlers so every error returns `{"error": "<CODE>"}`.
- **`app/validation.py`**: Manual raw JSON parsing (`400 MALFORMED_JSON`), strict envelope & schema validation for all 15 event types (`400 MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`), strict `bool` vs `int` checks, and separation of `raw_payload` (for duplicate/mismatch checks) from `cleaned_event` (unknown extra fields stripped).
- **`app/sequencer.py`**: Per-session `asyncio.Lock` and `asyncio.Condition` coordinator. Orders events by `seq`, wakes immediately on arrival without polling/sleeping, protects arrived/in-processing `seq`s from the gap timer, caps consecutive gap waits under the 8-second SLA (`MAX_TOTAL_GAP_WAIT_S = 5.5s`), coalesces concurrent duplicates (`Future`), and enforces `409 PAYLOAD_MISMATCH` / `409 STALE_SEQ`.
- **`app/compiler.py`**: Gemini API English-to-JSON rule compiler (`GEMINI_API_KEY`, `GEMINI_MODEL`, optional fallback key/model from env vars). Uses `temperature=0`, JSON output, full Keyword Table + `§1.7` conventions + look-alike feature guidance in the system prompt, strict AST validation, parallel rule compilation, text-hash caching, and retries/fallback (`422 COMPILATION_FAILED` as last resort). Never sends event or memo data to the LLM.
- **`app/ledger.py`**: Per-session bank state and 7-step decision pipeline (money-in credit even on frozen accounts, frozen check, available balance check, rule evaluation, Dhaka-hour hold capacity check, `FREEZE` action, balance debit/reserve/`INTERNAL` credit, and `ANALYST_VERDICT` resolution + `confirmed_fraud` tracking).
- **`app/features.py`**: Computes all 8 built-in facts and all 49 `f.*` features over session history with inclusive `[t-W, t]` Dhaka-time windows, floor minutes, and type-aware distinct counting.
- **`app/engine.py`**: Pure-function rule evaluator supporting `(priority, id)` code-point ordering, `enabled`/`stop`, `all`/`any`/`not`, all 10 operators (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`), Unicode NFC + lowercase matching, and strict JSON types.
- **`app/store.py`**: In-memory `SessionState` and global stateless rule-text AST cache.

---

## Key Design Decisions & Assumptions

1. **Combining Multiple Matched Rules (`G4 [DECIDE]`)**:
   - Isolated in `app/engine.py::combine_matched_rules()`.
   - `decision`: strictest wins (`DECLINE > HOLD > APPROVE`).
   - `reason_codes`: reasons from all matched rules in evaluation order, deduplicated preserving first occurrence, `"NONE"` removed, defaulting to `["NONE"]` if empty.
2. **Consecutive Gap Timeout Budget**:
   - Single missing `seq` waits `gap_timeout_ms` (`1500 ms`). Multiple consecutive missing `seq`s share per-request budget capped at `5.5 s` so `POST /decide` never breaches the `8 s` HTTP timeout.
3. **Unknown Rule Keywords**:
   - Per `Rule Language §1.2` and `§1.6 item 5`, rules mentioning metrics outside the Keyword Table compile to non-table identifiers and evaluate as missing (`null`) at runtime rather than failing with `422`.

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

Run the local server & replay Night 0:
```bash
uvicorn app.api:app --host 0.0.0.0 --port 8000 --workers 1
python replay.py http://127.0.0.1:8000 --unique-session
```

---

## Production Deployment (Always-On HTTPS, Single Instance, Single Worker)

1. Build and run `Dockerfile` (already configured with `--workers 1`):
   ```bash
   docker build -t night-watch .
   docker run -d --name night-watch --restart always -p 8000:8000 --env-file .env night-watch
   ```
2. Host on an always-on HTTPS platform (Render Starter, Railway, Fly.io with `min_machines_running=1` & `scale count 1`, or a VPS behind Caddy/Nginx).
3. Configure environment variables: `GEMINI_API_KEY`, `GEMINI_MODEL`, and optional `GEMINI_FALLBACK_API_KEY` / `GEMINI_FALLBACK_MODEL`.
4. Verify `GET https://<your-domain>/health` returns `200 {"status":"ok"}` and run `python replay.py https://<your-domain>`.
5. **Important:** Disable auto-deploy / do not commit or restart after 10:00 PM BST on 10 Dec 2026 so in-memory state stays intact for the 48-hour evaluation window.
