"""Gemini API English-to-JSON rule compiler (L1-L8)."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from typing import Any

import httpx

VALID_OPS = frozenset(
    {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
)
VALID_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
VALID_REASONS = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)

SYSTEM_PROMPT = """You are a precise compiler for Night Watch fraud rules.
Convert ONE English fraud rule into ONE JSON object matching this exact schema:
{
  "when": <condition>,
  "then": { "decision": "APPROVE" | "HOLD" | "DECLINE", "reason": <reason>, "freeze": boolean },
  "stop": boolean
}

Condition forms:
- {"fact": "<keyword>", "op": "<op>", "value": <value>}
- {"all": [<condition>, ...]}
- {"any": [<condition>, ...]}
- {"not": <condition>}

Operators:
- "eq", "neq": exact equality/inequality (value has same JSON type as fact; strings case-sensitive, no trimming).
- "gt", "gte", "lt", "lte": integer comparison ("more than"->gt, "X or more"/"at least X"->gte, "less than"->lt, "X or less"/"no more than X"->lte).
- "in", "not_in": value is JSON array ("is one of"->in, "is none of"->not_in).
- "contains_any": value is array of strings ("contains any of these, ignoring case").
- "is_missing": value is null ("is missing or null").

Outcome words:
- decision: "approve"->APPROVE, "hold"->HOLD, "decline"->DECLINE.
- reason: "account takeover"->ACCOUNT_TAKEOVER, "mule activity"->MULE_ACTIVITY, "social engineering scam"->SOCIAL_ENGINEERING_SCAM, "card testing"->CARD_TESTING, "dormant reactivation"->DORMANT_REACTIVATION, "no fraud reason"->NONE.
- freeze: true ONLY if "freeze the account" is explicitly said (and only on DECLINE), else false.
- stop: true for "don't check any further rules" / "once that matches, don't check any further rules"; false for "keep checking the rest".

Conventions (§1.7):
- Numbers are exact integers (never approximated).
- Quoted open text ("Cash", "GROCERY", Bangla text) is kept verbatim.
- Enum plain words map to exact codes:
  - segment: STUDENT, SALARIED, BUSINESS, ELDERLY ("elderly customers"), EXPAT_FAMILY, GENERAL
  - age_band: "18-25", "26-35", "36-45", "46-59", "60+" ("aged 60 or more")
  - rail: NPSB, BEFTN, RTGS ("sent by RTGS"), INTERNAL
  - entry_mode: ONLINE, POS
  - verdict: FRAUD, LEGIT
- Typed value mismatches like "the number 1" -> 1, "the string \\"7000\\"" -> "7000".
- Empty lists: "one of an empty list of values" -> {"fact": ..., "op": "in", "value": []}.
- Empty groups: "all of an empty list of conditions" -> {"all": []}.
- If a rule mentions a metric/window NOT in the Keyword Table below, use "unknown.<snake_case_name>" (NEVER substitute a different window or feature!).

KEYWORD TABLE:
Event types (for event.type):
- LOGIN (login), DEVICE_CHANGE (device change), SIM_SWAP (SIM swap), PASSWORD_RESET (password reset), BENEFICIARY_ADD (beneficiary add), TRANSFER (transfer), MFS_CASHOUT (MFS cash-out), CARD_TXN (card payment), BILL_PAY (bill payment), SALARY_CREDIT (salary credit), REMITTANCE_IN (incoming remittance), ANALYST_VERDICT (analyst verdict).

Event fields (event.<path>):
- event.type, event.amount, event.account_id, event.customer.id, event.customer.segment, event.customer.age_band, event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id, event.rail, event.memo, event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode, event.biller_category, event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict.

Built-in facts:
- account.balance: spendable balance from account_id just before this event (money-out only).
- txn.hour: Dhaka hour 0-23 when event happened (money-out only).
- txn.geo_is_home: whether geo equals customer.home_geo (money-out with geo).
- txn.amount_pct_of_monthly_avg: floor(amount * 100 / max(1, avg_monthly_out)) (money-out only).
- counterparty.is_new: transfer to a payee customer has never paid before (first_seen is null).
- counterparty.first_seen_days: calendar days in Dhaka since customer first paid this payee.
- counterparty.confirmed_fraud: analysts confirmed this payee as fraudster (FRAUD verdict on earlier transfer).
- counterparty.mins_since_beneficiary_add: full minutes since customer last added this payee as beneficiary.

Features (watch keys and inclusive vs exclusive carefully!):
- f.agents_90m: distinct event.agent_id among MFS_CASHOUT of same account_id in 90m (current event ALSO counts).
- f.bills_20m: count of earlier BILL_PAY of same account_id in 20m (current excluded).
- f.card_30m: count of earlier CARD_TXN of same card_id in 30m (current excluded).
- f.card_cnt_5m: count of earlier CARD_TXN of same card_id in 5m (current excluded).
- f.card_count_10m: count of earlier CARD_TXN of same card_id in 10m (current excluded).
- f.card_txn_15m: count of earlier CARD_TXN of same card_id in 15m (current excluded).
- f.card_max_120m: max event.amount among CARD_TXN of same card_id in 120m (current ALSO counts).
- f.card_max_30m: max event.amount among earlier CARD_TXN of same card_id in 30m (current excluded).
- f.cash_count_60m: count of earlier MFS_CASHOUT of same customer.id in 60m (current excluded).
- f.cash_max_45m: max event.amount among earlier MFS_CASHOUT of same account_id in 45m (current excluded).
- f.cashouts_10m: count of earlier MFS_CASHOUT of same account_id in 10m (current excluded).
- f.cp_senders_30m: distinct event.account_id among TRANSFER to same counterparty.account_id in 30m (current ALSO counts).
- f.senders_15m: distinct event.account_id among TRANSFER to same counterparty.account_id in 15m (current ALSO counts).
- f.senders_to_cp_60m: distinct event.account_id among TRANSFER to same counterparty.account_id in 60m (current ALSO counts).
- f.payers_60m: distinct event.account_id among earlier TRANSFER to same counterparty.account_id in 60m (current EXCLUDED).
- f.cust_amt_60m: sum of event.amount over earlier TRANSFER or LOGIN of same customer.id in 60m (current excluded).
- f.dev_big_60m: count of earlier TRANSFER or MFS_CASHOUT of same device_id with amount >= 10000 in 60m (current excluded).
- f.dev_fail_30m: count of earlier failed LOGIN of same device_id in 30m (current excluded).
- f.dev_people_60m: distinct event.customer.id among earlier LOGIN or TRANSFER of same device_id in 60m (current excluded).
- f.devices_60m: distinct event.device_id among earlier LOGIN of same customer.id in 60m (current excluded).
- f.failed_25m: count of earlier failed LOGIN of same customer.id in 25m (current excluded).
- f.failed_logins_20m / f.failed_logins_30m / f.failed_logins_45m / f.failed_logins_60m: count of earlier failed LOGIN of same customer.id in 20/30/45/60m (current excluded).
- f.last_memo: event.memo of latest earlier TRANSFER of same account_id.
- f.last_out_memo: event.memo of latest earlier TRANSFER or MFS_CASHOUT of same account_id.
- f.last_reset_method: event.method of latest earlier PASSWORD_RESET of same customer.id.
- f.new_device: event.new_device_id of latest earlier DEVICE_CHANGE of same customer.id.
- f.mins_since_device_change: whole minutes since latest earlier DEVICE_CHANGE of same customer.id.
- f.mins_since_fail: whole minutes since latest earlier failed LOGIN of same customer.id.
- f.mins_since_login: whole minutes since latest earlier successful LOGIN of same customer.id.
- f.mins_since_out: whole minutes since latest earlier outgoing payment (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id.
- f.mins_since_reset: whole minutes since latest earlier PASSWORD_RESET of same customer.id.
- f.mins_since_sim_swap: whole minutes since latest earlier SIM_SWAP of same customer.id.
- f.out_cnt_60m: count of earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in 60m (current excluded).
- f.out_count_10m / f.out_count_15m / f.out_count_20m / f.out_count_25m / f.out_count_30m: count of earlier outgoing payments of same account_id in 10/15/20/25/30m (current excluded).
- f.out_new_sum_90m: sum of event.amount over earlier TRANSFER of same account_id with missing/null first_seen in 90m (current excluded).
- f.out_sum_30m_inc: sum of event.amount over outgoing payments of same account_id in 30m (current ALSO counts).
- f.out_sum_15m / f.out_sum_30m / f.out_sum_60m / f.out_sum_90m: sum of event.amount over earlier outgoing payments of same account_id in 15/30/60/90m (current excluded).
- f.small_card_10m: count of earlier CARD_TXN of same card_id with amount <= 100 in 10m (current excluded).
- f.tr_max_60m: max event.amount among earlier TRANSFER of same account_id in 60m (current excluded).

EXAMPLES:
1) "If it's a card payment and the card has had 3 or more earlier card payments in the 5 minutes before this one, hold it for the analysts as card testing, and keep checking the rest."
-> {"when":{"all":[{"fact":"event.type","op":"eq","value":"CARD_TXN"},{"fact":"f.card_cnt_5m","op":"gte","value":3}]},"then":{"decision":"HOLD","reason":"CARD_TESTING","freeze":false},"stop":false}

2) "Decline it as a social engineering scam and freeze the account if the customer is aged 60 or more and the memo contains any of these, ignoring case: \"Cash\", \"জরুরি\", and it is not the case that whether the payee is new equals the number 1. Once that matches, don't check any further rules."
-> {"when":{"all":[{"fact":"event.customer.age_band","op":"eq","value":"60+"},{"fact":"event.memo","op":"contains_any","value":["Cash","জরুরি"]},{"not":{"fact":"counterparty.is_new","op":"eq","value":1}}]},"then":{"decision":"DECLINE","reason":"SOCIAL_ENGINEERING_SCAM","freeze":true},"stop":true}

3) "If the payee's first payment date is missing or null and the transfer rail is none of these: \"NPSB\", approve it with no fraud reason, and keep checking the rest."
-> {"when":{"all":[{"fact":"event.counterparty.first_seen","op":"is_missing","value":null},{"fact":"event.rail","op":"not_in","value":["NPSB"]}]},"then":{"decision":"APPROVE","reason":"NONE","freeze":false},"stop":false}

Return ONLY valid JSON with no markdown fences or extra text."""


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled into valid rule ASTs."""


def _validate_condition(cond: Any, depth: int = 0) -> None:
    if depth > 6 or not isinstance(cond, dict):
        raise CompilationError("Invalid condition node or nesting depth")
    if "all" in cond:
        if len(cond) != 1 or not isinstance(cond["all"], list):
            raise CompilationError("Invalid 'all' node")
        for child in cond["all"]:
            _validate_condition(child, depth + 1)
    elif "any" in cond:
        if len(cond) != 1 or not isinstance(cond["any"], list):
            raise CompilationError("Invalid 'any' node")
        for child in cond["any"]:
            _validate_condition(child, depth + 1)
    elif "not" in cond:
        if len(cond) != 1:
            raise CompilationError("Invalid 'not' node")
        _validate_condition(cond["not"], depth + 1)
    elif "fact" in cond and "op" in cond:
        fact = cond["fact"]
        op = cond["op"]
        if not isinstance(fact, str) or not fact or op not in VALID_OPS:
            raise CompilationError(f"Invalid leaf fact/op: {fact}, {op}")
        # Value types are NOT enforced here. The desk may deliberately compare against a
        # differently-typed value ("more than the string \"7000\""); Rule Language §1.4 says
        # such a leaf is simply false at runtime, which engine.eval_leaf already does.
        # Rejecting it would 422 the whole ruleset instead.
        if "value" in cond:
            cond["value"] = _normalize_numbers(cond["value"])
    else:
        raise CompilationError("Unknown condition form")


def _normalize_numbers(val: Any) -> Any:
    """Every ruleset number is whole (§1.4): turn LLM-emitted 50000.0 into 50000."""
    if type(val) is float and val.is_integer():
        return int(val)
    if isinstance(val, list):
        return [_normalize_numbers(v) for v in val]
    return val


def validate_compiled_ast(raw_ast: Any) -> dict[str, Any]:
    """Strictly validate LLM output AST against Rule Language schema."""
    if not isinstance(raw_ast, dict):
        raise CompilationError("Compiled rule must be a JSON object")
    when = raw_ast.get("when")
    _validate_condition(when)

    then = raw_ast.get("then")
    if not isinstance(then, dict):
        raise CompilationError("Missing 'then' object")
    decision = then.get("decision")
    reason = then.get("reason")
    freeze = then.get("freeze", False)
    if decision not in VALID_DECISIONS or reason not in VALID_REASONS:
        raise CompilationError("Invalid decision or reason")
    if type(freeze) is not bool:
        raise CompilationError("freeze must be boolean")
    if decision != "DECLINE":
        freeze = False

    stop = raw_ast.get("stop")
    if type(stop) is not bool:
        raise CompilationError("stop must be boolean")

    return {
        "when": when,
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def _strip_json_fences(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


class RuleCompiler:
    """Compiles spoken English rules via Gemini API configured from env vars."""

    def __init__(
        self,
        cache: dict[str, dict[str, Any]] | None = None,
        timeout_s: float = 3.2,
        total_budget_s: float = 5.8,
    ) -> None:
        self._cache = cache if cache is not None else {}
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self.timeout_s = timeout_s
        self.total_budget_s = total_budget_s

    @property
    def api_key(self) -> str:
        return os.getenv("GEMINI_API_KEY", "")

    @property
    def model(self) -> str:
        return os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    @property
    def fallback_api_key(self) -> str:
        return os.getenv("GEMINI_FALLBACK_API_KEY", "")

    @property
    def fallback_model(self) -> str:
        return os.getenv("GEMINI_FALLBACK_MODEL", "")

    async def _call_gemini(self, api_key: str, model: str, rule_text: str) -> dict[str, Any]:
        model = model.strip().removeprefix("models/")
        if not api_key or not model:
            raise CompilationError("Missing Gemini API key or model")
        # Key goes in a header, never the URL, so it cannot leak into proxy/access logs.
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": rule_text}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            resp = await client.post(url, json=payload, headers={"x-goog-api-key": api_key})
        if resp.status_code != 200:
            raise CompilationError(f"Gemini HTTP {resp.status_code}")

        data = resp.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            # Thinking models may prepend thought parts; keep only the answer text.
            raw_text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            parsed = json.loads(_strip_json_fences(raw_text))
        except Exception as exc:  # noqa: BLE001
            raise CompilationError("Invalid JSON from Gemini") from exc
        return validate_compiled_ast(parsed)

    async def _compile_single_text(self, rule_text: str) -> dict[str, Any]:
        attempts: list[tuple[str, str]] = [
            (self.api_key, self.model),
            (self.api_key, self.model),
        ]
        fb_key = self.fallback_api_key or self.api_key
        fb_model = self.fallback_model or self.model
        if self.fallback_api_key or self.fallback_model:
            attempts.append((fb_key, fb_model))

        # One wall-clock budget for all attempts: compiling counts toward the 8 s request
        # limit (Rule Language §1.8), and httpx timeouts are per phase, not per request.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.total_budget_s
        last_err: Exception | None = None
        for idx, (key, model) in enumerate(attempts):
            remaining = deadline - loop.time()
            if remaining <= 0.3:
                break
            try:
                return await asyncio.wait_for(self._call_gemini(key, model, rule_text), timeout=remaining)
            except Exception as exc:  # noqa: BLE001  (TimeoutError included)
                last_err = exc
                if idx < len(attempts) - 1 and deadline - loop.time() > 0.5:
                    await asyncio.sleep(0.15)
        raise CompilationError(f"Failed after {len(attempts)} attempts: {last_err!r}")

    async def compile_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        """Compile one rule dict, using text-hash cache and in-flight coalescing."""
        text = rule["text"]
        cache_key = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()

        cached = self._cache.get(cache_key)
        if cached is None:
            task = self._inflight.get(cache_key)
            if task is None:
                task = asyncio.create_task(self._compile_single_text(text))
                self._inflight[cache_key] = task

                def _settle(t: asyncio.Task[dict[str, Any]], key: str = cache_key) -> None:
                    self._inflight.pop(key, None)
                    if not t.cancelled() and t.exception() is None:
                        self._cache[key] = t.result()

                task.add_done_callback(_settle)
            # shield: the task is shared by every request compiling the same text (across
            # nights too). Cancelling one waiter must never cancel it for the others.
            cached = await asyncio.shield(task)

        ast = copy.deepcopy(cached)
        return {
            "id": rule["id"],
            "priority": rule["priority"],
            "enabled": rule["enabled"],
            "when": ast["when"],
            "then": ast["then"],
            "stop": ast["stop"],
        }

    async def compile_ruleset(self, ruleset: dict[str, Any]) -> dict[str, Any]:
        """Compile all rules in a ruleset in parallel."""
        raw_rules = ruleset.get("rules", [])
        compiled_rules = await asyncio.gather(*(self.compile_rule(r) for r in raw_rules))
        return {
            "version": ruleset["version"],
            "default": copy.deepcopy(ruleset["default"]),
            "rules": list(compiled_rules),
        }
