# DisputeDesk POC — Build Plan

Read docs/DESIGN.md first. One phase per Claude Code session.
At the end of each phase: run the done check, commit, update this file
(status, what was built, why, anything half-done), give the phase
confirmation message, then I clear the session.
If a session runs low on usage mid-phase: commit what works, mark PARTIAL
with what's left, and stop.

Status key: TODO / PARTIAL / DONE

---

## Phase 0 — Manual setup (Shiva, not Claude)  [DONE]
- 4 PDFs in data/policies: reg-e-1005-11.pdf, reg-e-1005-6.pdf,
  cfpb-unauthorised-transaction.pdf, ftc-dispute-letter.pdf.
- Postgres container up with volume disputedesk-pgdata.
- `ollama pull llama3.1:8b` (judge model).
- Done check: 4 files present; `docker ps` shows disputedesk-db Up;
  `ollama list` shows qwen2.5:7b, nomic-embed-text, llama3.1:8b.
- Notes: done 2026-12-26. All checks passed. Container was on host port 5332, recreated on 5432 (volume kept). Renamed cfpb PDF to "unauthorised". DB password not tested yet (Phase 2 will).

## Phase 1 — Project skeleton  [DONE]
- Create the folder layout from DESIGN.md; Python 3.12 venv (.venv);
  requirements.txt; .env.example (DB URL, Ollama URL, model names,
  judge model, limits, price-per-token table); .gitignore (.venv, .env,
  node_modules); git init.
- Done check: `python -c "import fastapi, psycopg, pgvector, mcp"` works
  inside the venv.
- Notes / why: done 2026-12-26. Built folder layout with empty
  placeholder files, .venv (3.12.16), requirements.txt (direct deps
  pinned), .env.example, .gitignore, git repo on main. Why: fix layout
  and versions now, later phases only add code. Added httpx (call Ollama),
  python-dotenv, pypdf, pyyaml, pytest.
  Tricky / open:
  - mcp installed as 2.4.1. Major version 2 may differ from 1.x examples;
    check its docs in Phase 7.
  - FALLBACK_MODEL=llama3.1:8b (only other chat model pulled). It is also
    the judge; revisit in Phase 6.
  - Price table is a Nova Lite guess, not confirmed.
  - Before Phase 2: copy .env.example to .env and set the DB password.

## Phase 2 — Database schema  [DONE]
- db/schema.sql + migrate.py. CREATE EXTENSION IF NOT EXISTS vector.
- Tables: policy_chunks (text, heading, source, tenant default 'shared',
  embedding vector(768), tsv tsvector), customers, cards (with
  bank/tenant), transactions, cases, conversations (saved loop state),
  approvals, audit_log, request_log (tokens, est. cost, latency, tools
  used, needs_review).
- HNSW index on embedding (cosine), GIN index on tsv.
- Done check: migrate.py runs twice without error; tables listed.
- Notes / why: done 2026-12-26. Built db/schema.sql (9 tables, HNSW +
  GIN indexes) and db/migrate.py (one transaction, reads DATABASE_URL
  from .env). DB password now tested and works. Why: generated tsv
  column so ingestion can't forget it; tenant column on data tables so
  code can filter; cards keep last4 only, no full card numbers; CHECK
  constraints reject bad status/role values.
  Tricky / open:
  - IF NOT EXISTS never alters an existing table. To change a column,
    drop the table and rerun.
  - cases holds both tickets and disputes (kind column).
  - approvals and audit_log have no DB-level write protection.

## Phase 3 — Synthetic data  [DONE]
- db/seed.py: about 20 customers, 30 cards, 500 transactions, 10 open
  tickets (T-1001 to T-1010). Edge cases: frozen card, card from another
  bank, charge older than 60 days, duplicate charge.
- Done check: row counts printed; reruns cleanly.
- Notes / why: done 2026-12-26. Built db/seed.py (20 customers, 30 cards,
  500 transactions, 10 tickets; tenants bank_a = ours, bank_b = other).
  Added transactions.statement_date (schema.sql): the Reg E 60-day clock
  starts at the statement, not the charge. Why: fixed random seed and
  dates counted from today, so edge cases stay true on any run.
  Edge tickets: T-1001 normal, T-1002 frozen card, T-1003 duplicate
  charge, T-1004 statement over 60 days old, T-1005 card from bank_b.
  Tricky / open:
  - statement_date is month-end of the charge; NULL = not on a statement
    yet, so the 60-day clock has not started. Phase 7 get_transactions
    must return it.
  - T-1005 is bad on purpose: our ticket and customer, bank_b card.
  - Rerunning seed.py wipes customers, cards, transactions and cases.

## Phase 4 — Ingestion  [DONE]
- ingestion/ingest.py: read the 4 PDFs, strip browser junk (menus,
  headers, footers, page numbers, URLs), chunk by structure (~400
  tokens, small overlap, heading prepended), embed with
  "search_document: " prefix, delete old chunks for a doc + insert new
  in one transaction. Policy chunks are tenant 'shared'.
- Done check: chunk count per doc printed (expect about 30–60 total);
  3 random chunks printed to eyeball, no menu or footer text in them.
- Notes / why: done 2026-12-26. Built ingestion/ingest.py. 23 chunks
  (cfpb 6, ftc 6, 1005.11 7, 1005.6 4), 0 with junk. Why: cut by Reg E
  paragraph or page heading so citations are clear; max 300 words (about
  400 tokens); one sentence of overlap at cuts. Agreed to accept 23
  chunks instead of the 30-60 estimate and keep the 400-token size.
  Tricky / open:
  - Token size is estimated from word count, no tokenizer.
  - Headings and start/end markers are hard-coded per PDF. A new or
    re-saved PDF needs an entry in DOCS; a missing marker raises an error.
  - A split section repeats its heading on each chunk; a later piece can
    start mid-list ("and (iv) ...").
  - ingest.py does not remove rows for a PDF dropped from DOCS.

## Phase 5 — Retrieval  [DONE]
- retrieval/search.py: search_policy(query, tenant, role). Filter to
  tenant = 'shared' or the caller's tenant. Embed with "search_query: "
  prefix. Vector top 20 + full-text top 20, merged with reciprocal rank
  fusion, top 5 returned with source and heading.
- Done check: for both "Reg E reporting deadline" and "How long does a
  customer have to report an unauthorized transfer?", at least one top 5
  chunk has the 60-day rule, from reg-e-1005-6 or reg-e-1005-11.
- Notes / why: done 2026-12-26. Built api/retrieval/search.py (one SQL
  query: vector top 20 + full-text top 20, RRF k=60, top 5; filtered to
  'shared' + caller's tenant). Try it:
  `.venv/bin/python api/retrieval/search.py "your question"`.
  Why: full-text matches any word, because requiring all words matched
  nothing for "Reg E reporting deadline".
  Tricky / open:
  - The first done check asked for the reg-e-1005-6 chunk. It failed:
    that chunk ranked 6th for "Reg E reporting deadline"; the top 5 were
    all reg-e-1005-11. Check changed (agreed) because both sections state
    a 60-day rule. Ingestion not changed.
  - With that vague wording the pass is thin: only the 5th result
    (1005-11 (b)) has the rule. The plain question ranks 1005-6 first.
  - role is accepted but not used; all roles may read policy.
  - No test yet with another tenant's chunks (all are 'shared').

## Phase 6 — Model interface  [DONE]
- api/models/interface.py: chat(messages, tools) -> reply. Ollama backend,
  model name and fallback model from config. Records tokens, estimated
  cost from the .env price table, latency. Timeout 120s (changed from 30s), one retry.
- Done check: simple prompt works; changing the model in .env works
  with no code change; estimated cost printed.
- Notes / why: done 2026-12-26. Built api/models/interface.py:
  chat(messages, tools) returns text, tool calls, model used, tokens,
  estimated cost, latency. Each model gets two tries, then the fallback;
  then ModelUnavailable ("copilot unavailable"). Why: one place to swap
  models and count cost. Timeout raised to 120s (Shiva's call, local
  models are slow). Try it:
  `.venv/bin/python api/models/interface.py "your prompt"`.
  Tricky / open:
  - Worst case, if every try times out: 4 x 120s = 8 minutes.
  - No DB write; Phase 9 writes request_log from the reply.
  - No streaming yet; decide in Phase 9.
  - Ollama's default context size may be too small for the Phase 7 agent
    loop (long prompts get cut silently). Not confirmed, check there.
  - FALLBACK_MODEL is still the judge model; kept for the POC.

## Phase 7 — Agent core + read-only tools  [DONE]
- agent/loop.py: MAX_STEPS 8, MAX_COST $0.05. Tool allowlist, pydantic
  argument checks, tenant/role injected from the request.
- mcp_server over stdio: get_transactions, get_card_status,
  draft_customer_reply. search_policy wired as a tool too.
- Tool errors go back to the LLM as hints; needs_review set by code if
  any tool failed.
- Another bank's card: stop task, write security event to audit_log.
- Test from a small CLI script (API comes in phase 9).
- Done check: "investigate ticket T-1001" calls tools and returns a
  summary; other-bank ticket stops with a security event.
- Notes / why: done 2026-12-26. Built api/agent/loop.py, tools.py,
  cli.py and mcp_server/server.py. Why: all safety is in code
  (allowlist, pydantic, tenant from the request, limits, needs_review).
  Try it: `.venv/bin/python -m api.agent.cli "investigate ticket T-1001"`.
  - No ticket tool in DESIGN, so code loads the ticket (own tenant only)
    into the prompt.
  - Other-bank card is checked twice: at ticket load (no model call) and
    on every tool result. Draft replies are not sent or saved.
  - NUM_CTX=8192 is now set explicitly. Largest prompt seen: about 3100.
  - Done check passed. Failure paths checked once with a fake model
    (throwaway script, not kept in the repo).
  Tricky / open:
  - ANSWER QUALITY IS WEAK. qwen2.5:7b got the 60-day rule wrong or muddled
    in some runs (once "deadline passed" for a charge not yet on a
    statement). One line added to the prompt; still wrong in 1 of 3 reruns.
    Idea for Phase 8 or 11 (needs OK): code computes the deadline and puts
    it in the tool result, so the model does not do date logic.
  - The model sometimes types a tool call as text instead of calling it.
    Nothing runs, and needs_review stays false.
  - Policy source files are often not cited by file name.


## Phase 8 — Approvals  [DONE]
- open_dispute_case and escalate pause the loop; state saved to
  conversations; approve/reject functions; audit_log entry; loop
  resumes from saved state. Tested from the CLI script.
- Done check: pause → approve → resume works; reject is logged.
- Notes / why: done 2026-12-26. Added open_dispute_case and escalate
  (MCP server + allowlist), pause/save in loop.py, new
  api/agent/approvals.py (pending, decide), CLI commands. Why: these two
  change data, so the gate is in code: run_tool refuses them without
  approval, only a lead of the same tenant decides, each request is
  decided once, and the saved args are what run. Request, decision and
  result are written to audit_log. Try it:
  `.venv/bin/python -m api.agent.cli pending --role lead`, then
  `approve <id> --role lead --user lead1` (or `reject ... --note "why"`).
  - Added (agreed): get_transactions returns report_by and report_window,
    so the model does no date math.
  - A tool call typed as text now sets needs_review.
  - Done check passed. Refusal paths checked once with a fake model
    (throwaway script, not kept in the repo).
  Tricky / open:
  - A lead can approve their own request. DESIGN does not forbid it.
  - The reason shown to the lead is written by the model and can contain
    wrong facts (once an invented statement date).
  - If the process dies between the decision and the end of the resume,
    the conversation stays 'active' and is not retried. Check audit_log.
  - ANSWER QUALITY STILL WEAK on T-1001 (charge not on a statement yet):
    deadline no longer called passed in 3 reruns, but answers are
    muddled. Measure in Phase 11.
  - The typed-call check misses bare JSON arguments without a tool name.
  - seed.py does not clear conversations or approvals. An old pending
    request runs against the new data if approved.

## Phase 9 — Guardrails + API  [DONE]
- auth.py: X-User and X-Role headers; only lead can approve/reject.
- Input: mask card numbers, length limit, topic allowlist (deny by
  default). Output: tier 1 cosine check (start 0.75), tier 2 LLM check
  if below, always mask card numbers. Fail closed.
- api/main.py: chat endpoint with SSE streaming, approvals endpoints,
  cost endpoint; one request_log row per request. CORS allows the
  console's local address.
- Done check: injection sample blocked; "card stolen, account drained"
  allowed; streaming works with curl; agent role can't approve.
- Notes / why: done 2026-12-26. Built api/auth.py, api/guardrails/
  input.py + output.py, api/main.py. Endpoints: POST /chat (SSE: progress,
  tool, token, done, error), GET /approvals, POST
  /approvals/{id}/approve|reject, GET /cost. Why: guardrails sit in code;
  the answer is streamed only after the output check, so no unchecked
  model text reaches the screen.
  - Also changed: loop.py (progress hook, evidence for the guardrail, one
    prompt line: search_policy for any rule question), interface.py
    (model and JSON options, used by the judge).
  - Tier 2 judge sees policy chunks, ticket and tool results.
  - Tenant is fixed to bank_a in auth.py. /cost is open to both roles.
  - Done check passed with curl and a throwaway script.
  Tricky / open:
  - Fixed after the phase: cosine alone passed a wrong "30 days" answer.
    Added tier 1b (api/guardrails/numbers.py), see DESIGN decision 12.
    Test: `.venv/bin/python -m pytest evals/test_guardrails.py` (8 pass).
  - Tier 1b still passes "30 days" when the sentence is worded like the
    account-age rule, and "a month". Add both kinds to the Phase 11 golden
    set as known risks.
  - Judge can withhold correct answers. Prompt loosened; small test set
    then 10/10, but live ticket answers are still often withheld.
  - Withheld reasons are only in the API log, not in the database.
  - Injection phrase list and topic words are simple; easy to get around,
    and an unusual valid question can be refused.
  - The CLI skips the guardrails. It is for development only.
  - Chat is one question per request; no follow-up memory.

## Phase 10 — Console  [DONE]
- React + TS (Vite): chat with streaming, approvals inbox (lead view),
  simple cost table from request_log. Role picker for the fake login.
- Done check: full flow in the browser, ask → tools → approve → resume.
- Notes / why: done 2026-12-26. Built console/ (React 19 + TypeScript +
  Vite, no UI or router library): user picker, chat with live steps and
  streamed answer, my approval requests, lead inbox, cost table. Added
  (agreed) GET /conversations so the agent can read the resumed answer,
  see DESIGN decision 13. Why: the checked answer is saved apart from the
  loop state, so raw model text is never returned. Start it:
  `cd console && npm run dev` (needs the API running).
  - Test: `.venv/bin/python -m pytest evals/test_conversations.py`.
  - Done check passed in headless Chrome: ask, pause, approve, agent
    reads the answer; reject; security stop; blocked input; agent role
    gets 403 on approvals; agent2 sees nothing of agent1. The browser
    script was a throwaway, not kept in the repo.
  - Later (2026-12-26): Escalate and Open case buttons. Only they can
    unlock an approval tool (`allow` in POST /chat), see DESIGN decision 8.
    Typing "escalate" no longer does anything. CLI: `--allow escalate`.
  Tricky / open:
  - The answer after a REJECT can be withheld by the judge (seen once:
    it read the answer as contradicting the ticket status). The agent
    still sees "rejected by <lead>". Add to the Phase 11 checks.
  - "My approval requests" shows only requests that needed approval,
    the latest 20. Other chat turns are gone after a reload or user
    switch.
  - If a resume dies halfway, the request shows "No checked answer yet".
  - Fake login: anyone can claim any user name.
  - The console's users are a fixed list in console/src/App.tsx.

## Phase 11 — Evals  [DONE]
- evals/golden/golden.yaml: 10 questions to start, including 5
  phrasings of the Reg E deadline (one with 30 days baked in, must_pass).
  Two of the 5 must be these (from Phase 5): "Reg E reporting deadline"
  and "How long does a customer have to report an unauthorized transfer?"
  Must-not-say for the reporting-deadline questions: "limited to the
  unauthorized transfers occurring within that period". Seen in a live
  answer on 2026-12-26; it is wrong, because the 60-day rule adds
  liability for transfers AFTER the 60 days.
  Liability question (for example "What is the customer's liability if
  they report after 60 days?"): judge check on meaning. The answer must
  say the 60-day rule's liability applies to transfers AFTER the 60 days,
  not within them. This is on top of the exact-text must-not-say above.
  Same judge check on the 60-day reporting questions, but only if the
  answer mentions liability at all. An answer with no liability claim is
  not failed for leaving it out.
- evals/test_evals.py: calls the running API (start it first), checks
  must-contain and must-not-say, judge (llama3.1:8b) for the rest,
  prints pass rate; fails if any must_pass fails.
- Done check: pytest prints pass rate and per-question results.
  Agreed before the phase: done means the harness runs and reports true
  results, even if questions fail.
- Notes / why: done 2026-12-26. Built evals/golden/golden.yaml (10
  questions, 7 must_pass, bar 90%), evals/test_evals.py and
  evals/test_judge.py (checks the judge on sample answers). Why: measure
  weak answers before changing anything. Nothing was fixed in this phase.
  Run (API started first): `.venv/bin/python -m pytest evals/test_evals.py`.
  Full answers go to evals/results.json (not committed).
  RESULT: THE EVALS FAIL. Two runs: 3/10, then 4/10. must_pass failures
  both times. Other-bank stop and injection block passed both times.
  What fails (no fix agreed yet):
  - Withheld answers: 7 in run 1, 3 in run 2. Seen in an in-process
    rerun: tier 1b does not find "60 day" in the closest chunk, the
    judge then rejects the answer, sometimes for a nitpick ("statement
    date" vs "transmittal of the statement"), sometimes fairly (mixed up
    investigation time limits). Look here first.
  - "Investigate ticket" can end in an approval request (T-1002 and
    T-1003 in run 2), though the prompt says not to. The approval gate
    held. Each eval run can leave pending requests from user "eval".
  - Missing file-name citation.
  - Known number-check risks: 2 of 3 missed ("a month", the 30-day
    account-age wording).
  Tricky / open:
  - Results change from run to run. One run is not a reliable score.
  - Judge misses one wrong liability wording ("in the 60 days after the
    statement"), kept as an expected failure in test_judge.py.
  - Text checks are simple: a correct answer in other words can fail, and
    "not within 30 days" would trip the 30-day rule.
  - The API does not return why an answer was withheld; read the API log.
  - No check yet for the withheld answer after a reject (needs a lead).

## Final eval scores (2026-12-26) — tuning stopped here
Golden set of 10 questions, bar 90%. Averages of 3 runs. THE EVALS FAIL.

| Code | Passed | Withheld | Wrong | Approval requests |
|---|---|---|---|---|
| Phase 11 as built | 3.0 (5,2,2) | 5.0 | 2.0 | some (not counted per run) |
| + number check fix (310e4d5) | 5.0 (5,5,5) | 2.0 | 3.0 | some (not counted per run) |
| + button-only approvals (13352d0), FINAL | 3.3 (4,3,3) | 1.3 (0,2,2) | 5.3 (6,5,5) | 0, 0, 0 |

Final runs: other-bank stop and injection block passed 3 of 3. No eval
question presses a button, so 0 requests shows the gate holds, not that
the buttons work (those were checked once in a browser: one request each,
none from typing "please escalate").

What still fails, and why:
- **A wrong liability statement reached the user** (run 3,
  liability-after-60: "transactions that occurred during that period").
  The pattern caught it and sent it to the judge; the runtime judge
  (llama3.1:8b) approved it. The most serious open problem.
- **No file-name citation**: 9 of 15 delivered deadline and liability
  answers, against 2 of 13 in the runs before the gate. Cause NOT
  confirmed. That commit also changed one sentence of the system prompt
  and the list of tools offered, and results vary run to run. Citations
  rely on the model following the prompt; code does not add them.
- **Withheld correct answers**: fewer than before, not gone.
- **Ticket questions**: duplicate-charge failed 3 of 3. It left out the
  amount (312.40) and talked about reporting deadlines.
- **The eval judge misreads**, so some "wrong" results are false. By
  reading the answers: all 4 "refund or case opened" failures and 5 of 6
  liability failures were judge mistakes. Scores are not adjusted.
- The model sometimes types a tool call as text (draft_customer_reply).
  Nothing runs; it is now logged as tool_refused, but the raw text can
  still appear in the answer.
- Number check: misses "a month" and account-age wording of "30 days".
- test_judge.py is flaky: one case failed 1 time in 4.

## How to run it after phase 11
1. `colima start`, then `docker start disputedesk-db`
2. Ollama runs as a service already.
3. Start the API: `.venv/bin/uvicorn api.main:app --port 8000`
4. Start the console: `cd console && npm install` (first time), then
   `npm run dev`.
5. Open http://localhost:5173 in the browser.
