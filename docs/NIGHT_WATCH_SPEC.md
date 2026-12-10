# NIGHT WATCH: MASTER REQUIREMENT CHECKLIST

Authority: the PDFs in docs/ override this file. If they disagree, follow the PDF and report the difference.
Every item below needs code AND a test. [DECIDE] marks something the two PDFs do not define.

## 0. Constraints
- C1 Deadline 10 Dec 2026, 10:00 PM (UTC+6). No commit or redeploy after it.
- C2 Public HTTPS. Only GET /health and POST /decide. No frontend.
- C3 Up until 12 Dec 10:00 PM. Single instance, single worker, must not sleep or restart (state is in memory).
- C4 GET /health -> 200 {"status":"ok"} (within 90 s of the first call).
- C5 Every /decide answered within 8 s, including held-back events and rule compilation.
- C6 Several nights at once, bursts of about 30 requests.
- C7 No hardcoding of Night 0 values. No secrets in git.

## 1. Request schema
- R1 Envelope on every event: session_id (string), seq (integer, 1..N), type, ts, received_at.
- R2 Timestamps: exactly YYYY-MM-DDTHH:MM:SS+06:00. received_at is never used by any rule or pipeline step.
- R3 Fields per type (all required except memo):
  - ANALYST_VERDICT: ref_seq, verdict (FRAUD|LEGIT)
  - BENEFICIARY_ADD: customer, beneficiary{account_id, bank, name}
  - BILL_PAY: customer, account_id, amount, biller_category
  - CARD_TXN: customer, account_id, amount, card_id, merchant{id, category, country}, entry_mode (ONLINE|POS)
  - DEVICE_CHANGE: customer, old_device_id, new_device_id
  - LOGIN: customer, device_id, geo, success (boolean)
  - MFS_CASHOUT: customer, account_id, amount, agent_id, geo, memo?
  - PASSWORD_RESET: customer, device_id, method (open string)
  - REMITTANCE_IN: customer, account_id, amount, source_country
  - RULES_UPDATE: rules
  - SALARY_CREDIT: customer, account_id, amount, source
  - SESSION_END: none
  - SESSION_START: config
  - SIM_SWAP: customer
  - TRANSFER: customer, account_id, amount, rail (NPSB|BEFTN|RTGS|INTERNAL), device_id, geo, counterparty{account_id, bank, name, first_seen}, memo?
- R4 customer{id, segment (STUDENT|SALARIED|BUSINESS|ELDERLY|EXPAT_FAMILY|GENERAL), age_band (18-25|26-35|36-45|46-59|60+), account_age_days, last_active_days, avg_monthly_out (may be 0), home_geo}
- R5 first_seen: key required; value is YYYY-MM-DD or null.
- R6 config{night_start, night_end, hold_capacity_per_hour, gap_timeout_ms, accounts[{account_id, customer_id, balance}], rules}
- R7 ruleset{version, default{decision, reason}, rules[{id, priority, enabled, text}]}
- R8 amount is a positive integer. memo may be absent or null. Unknown extra fields are ignored (never visible to rules).

## 2. Errors (status + {"error": CODE})
- E1 400 MALFORMED_JSON: invalid JSON or not an object.
- E2 400 MISSING_FIELD: required field absent or null.
- E3 400 INVALID_FIELD: wrong type or impossible value (bool is not an integer).
- E4 400 UNKNOWN_TYPE
- E5 400 UNKNOWN_SESSION: no SESSION_START.
- E6 400 UNKNOWN_ACCOUNT: money event account_id, or INTERNAL counterparty.account_id, not in config.accounts.
- E7 409 PAYLOAD_MISMATCH: known seq, different payload.
- E8 409 STALE_SEQ: night already moved past this seq without it.
- E9 422 COMPILATION_FAILED: last resort only.
- E10 A 400 changes no state, is not stored, does not take its seq's turn.
- E11 Never return a framework default error (no FastAPI 422, avoid 500).

## 3. Ordering and idempotency
- O1 Process each session in seq order. seq=1 is SESSION_START (sent alone), last is SESSION_END.
- O2 An early event is held until earlier ones are processed, or until gap_timeout_ms (1500) passes; then the missing seq is given up.
- O3 Out-of-order waves are staggered at most 100 ms. A late copy of a dropped event comes at least 4 s after it was given up -> STALE_SEQ.
- O4 The gap timer never gives up a seq that has arrived and is being processed.
- O5 Duplicate (same seq, same payload): exactly the first status and body, even if rules changed, including while the original is still pending, and including a 422.
- O6 Duplicates have no side effects and are not in history.
- O7 Sessions are fully isolated.

## 4. Response
- P1 Fields: decision, reason_codes, matched_rules, actions, balance_after, facts, explanation.
- P2 Non-money events, exactly: {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
- P3 balance_after and explanation on every money event. balance_after = available balance of account_id afterwards.
- P4 matched_rules in evaluation order; [] if none or rules not evaluated. Order of reason_codes matters.
- P5 Reason codes from rules: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE. From pipeline only: ACCOUNT_FROZEN, INSUFFICIENT_FUNDS, HOLD_CAPACITY_EXCEEDED.
- P6 facts: every f.* and built-in read by ANY enabled rule of the live ruleset (even if not reached because of a stop), computed for this event, null if missing. No event.* names, no disabled-rule facts. Undefined names omitted. Events that did not reach the engine send {}.

## 5. Money and pipeline
- M1 Money in: SALARY_CREDIT, REMITTANCE_IN. Money out: TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
- M2 Pipeline for a valid new money event, in order:
  1. Money in: credit, APPROVE, ["NONE"], no rules (even if frozen).
  2. Frozen: DECLINE ["ACCOUNT_FROZEN"].
  3. Available balance < amount: DECLINE ["INSUFFICIENT_FUNDS"].
  4. Rule engine.
  5. HOLD with this hour's capacity used up: APPROVE ["HOLD_CAPACITY_EXCEEDED"], matched_rules unchanged.
  6. Final DECLINE and any matched DECLINE rule has freeze: actions [{"type":"FREEZE","account_id":...}], freeze.
  7. Apply money effect, set balance_after, store response under seq.
  Steps 2 and 3: matched_rules [], actions [], stored.
- M3 APPROVE debits; HOLD reserves; DECLINE changes nothing.
- M4 INTERNAL: approved credits receiver immediately; held credits only after LEGIT.
- M5 Hold capacity counts only final HOLDs, per Dhaka clock hour (date + hour) of the event ts; never returns.
- M6 Verdict with open hold: FRAUD releases to sender; LEGIT captures (and credits INTERNAL receiver). Any other case: no money effect.
- M7 FRAUD verdict on any processed TRANSFER, whatever its decision: its payee is confirmed_fraud for all later transfers in this night.
- M8 Freeze lasts the whole night; blocks money out only.

## 6. Rule engine
- G1 Live ruleset = SESSION_START or latest RULES_UPDATE before the event (seq order).
- G2 Order: priority ascending, then id by codepoint. enabled=false is skipped. stop applies only if the rule matched.
- G3 No match: default decision and reason, matched_rules [].
- G4 [DECIDE] Several matches: assume strictest decision wins (DECLINE > HOLD > APPROVE); reason_codes = reasons of all matched rules in evaluation order, de-duplicated, NONE removed, ["NONE"] if empty. Keep this in ONE function.
- G5 all([]) = true, any([]) = false, not = negation. No errors, only true/false.
- G6 Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
- G7 Missing, null or wrong type: leaf false for every operator except is_missing (also neq and not_in).
- G8 Strict types: booleans are not numbers (Python: bool is a subclass of int, handle it). Strings exact, case-sensitive, no trimming.
- G9 in with [] false; not_in with [] true (if fact present). Different-type elements never equal.
- G10 contains_any: NFC + lowercase both sides, substring; [] false; "" matches any present string; non-string fact false.
- G11 Undefined keyword = missing. Never approximate. No extra fraud checks.

## 7. Built-in facts
- account.balance: spendable before this event (money out).
- txn.hour: Dhaka hour of ts (money out).
- txn.geo_is_home: geo == customer.home_geo (money out with geo, else missing).
- txn.amount_pct_of_monthly_avg: floor(amount*100 / max(1, avg_monthly_out)) (money out).
- counterparty.is_new: first_seen is null (TRANSFER only).
- counterparty.first_seen_days: Dhaka calendar days since first_seen; missing if null.
- counterparty.confirmed_fraud: see M7 (TRANSFER only).
- counterparty.mins_since_beneficiary_add: full minutes since this customer's latest BENEFICIARY_ADD of this payee account; missing if never.

## 8. Features: general rules
- F1 History = all valid, non-duplicate, processed events in seq order, whatever the decision (declined, frozen, insufficient included).
- F2 Features see all history, including events before the rule that reads them existed.
- F3 A past event counts only if it equals the current event at the key. Current event has no key value -> missing.
- F4 Window [t-W, t], both ends included. "mins since" = floor.
- F5 "inc" below means the current event also counts if it qualifies; all others exclude it.
- F6 Only these features exist. Check each row against the Keyword Table.

| feature | event types | key | window | value / filter |
|---|---|---|---|---|
| agents_90m | MFS | account | 90 | distinct agent_id, inc |
| bills_20m | BILL | account | 20 | count |
| card_30m | CARD | card | 30 | count |
| card_cnt_5m | CARD | card | 5 | count |
| card_count_10m | CARD | card | 10 | count |
| card_txn_15m | CARD | card | 15 | count |
| card_max_120m | CARD | card | 120 | max amount, inc, missing if none |
| card_max_30m | CARD | card | 30 | max amount, missing if none |
| cash_count_60m | MFS | customer | 60 | count |
| cash_max_45m | MFS | account | 45 | max amount, missing if none |
| cashouts_10m | MFS | account | 10 | count |
| cp_senders_30m | TRANSFER | payee | 30 | distinct account_id, inc |
| senders_15m | TRANSFER | payee | 15 | distinct account_id, inc |
| senders_to_cp_60m | TRANSFER | payee | 60 | distinct account_id, inc |
| payers_60m | TRANSFER | payee | 60 | distinct account_id (NOT inc) |
| cust_amt_60m | TRANSFER, LOGIN | customer | 60 | sum amount |
| dev_big_60m | TRANSFER, MFS | device | 60 | count, amount >= 10000 |
| dev_fail_30m | LOGIN | device | 30 | count, success=false |
| dev_people_60m | LOGIN, TRANSFER | device | 60 | distinct customer.id |
| devices_60m | LOGIN | customer | 60 | distinct device_id |
| failed_25m | LOGIN | customer | 25 | count, success=false |
| failed_logins_{20,30,45,60}m | LOGIN | customer | N | count, success=false |
| out_cnt_60m | OUT | account | 60 | count |
| out_count_{10,15,20,25,30}m | OUT | account | N | count |
| out_sum_{15,30,60,90}m | OUT | account | N | sum amount |
| out_sum_30m_inc | OUT | account | 30 | sum amount, inc |
| out_new_sum_90m | TRANSFER | account | 90 | sum amount, first_seen missing/null |
| small_card_10m | CARD | card | 10 | count, amount <= 100 |
| tr_max_60m | TRANSFER | account | 60 | max amount, missing if none |
| last_memo | TRANSFER | account | all | memo of the latest one; missing if it has none |
| last_out_memo | TRANSFER, MFS | account | all | same |
| last_reset_method | PASSWORD_RESET | customer | all | method of latest |
| new_device | DEVICE_CHANGE | customer | all | new_device_id of latest |
| mins_since_device_change | DEVICE_CHANGE | customer | all | latest |
| mins_since_fail | LOGIN success=false | customer | all | latest |
| mins_since_login | LOGIN success=true | customer | all | latest |
| mins_since_out | OUT | account | all | latest |
| mins_since_reset | PASSWORD_RESET | customer | all | latest |
| mins_since_sim_swap | SIM_SWAP | customer | all | latest |

All names are prefixed "f.". MFS=MFS_CASHOUT, BILL=BILL_PAY, CARD=CARD_TXN, OUT=TRANSFER+MFS+CARD+BILL, payee=counterparty.account_id.
Counts, sums and distinct counts are 0 if none. All mins_since_* and last_* are missing if none.

## 9. Rule compiler (English -> JSON)
- L1 Compile on SESSION_START and RULES_UPDATE. Output: when, then{decision, reason, freeze}, stop. Nesting up to 5 levels.
- L2 Follow Rule Language 1.7 exactly: gte "X or more/at least"; lte "X or less/no more than"; gt "more than"; lt "less than"; neq "is not equal to/something other than"; not "it is not the case that"; is_missing "is missing or null"; typed values ("the number 1", "the string \"7000\""); empty lists and groups; quoted strings kept exactly (case, spacing, Bangla).
- L3 Enum phrases map to exact values ("aged 60 or more" -> "60+").
- L4 freeze true only if said. stop from "don't check any further rules"; continue from "keep checking the rest".
- L5 Keyword table also has event types and event.* fields: include all of them.
- L6 Memo text and event data are never sent to the LLM.
- L7 Success: plain ACK. Failure: 422, takes the seq's turn. Failed SESSION_START: night exists, default decision only. Failed RULES_UPDATE: previous ruleset stays.
- L8 Reliability for 48 h: cache by text hash, retries, timeout, fallback model or second key, quota check.

## 10. Scoring (priority)
Facts 18, Rule engine 14, Concurrency 12, Out-of-order 12, Taka 12, Ledger 10, Idempotency 9, Validation 7, Isolation 6.

## 11. Submission
- S1 Base URL. S2 GitHub repo, public or shared with the organizer account. S3 Explanation video.
- S4 Read Participant Guidelines for any further rule.
