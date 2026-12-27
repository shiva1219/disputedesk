# CLAUDE.md — DisputeDesk POC

## Start of every session
1. Read docs/DESIGN.md (design and decisions with reasons).
2. Read PLAN.md (phases and status).
3. Pick the first phase that is TODO or PARTIAL. Work on that phase only.
   Phase 0 is manual: run its done check, show me the result, and mark
   it DONE in PLAN.md when I say OK. If something is missing, tell me
   what to do.
4. Before writing code, tell me in a few lines what you'll build and why.
   Wait for my OK.

## Rules
- Do not use the superpowers brainstorming skill in this project.
  DESIGN.md is final. The "tell me in a few lines, wait for OK" step
  above is enough.
- Follow DESIGN.md. If you think a decision is wrong, say so and why,
  but don't change it without my OK.
- Keep it simple. POC, not production. No LangChain, no ORM, no extra
  frameworks unless I agree. Plain SQL with psycopg.
- Python: always use the venv (.venv/bin/python, .venv/bin/pip).
  Never use plain python3 — on this Mac it is Apple's 3.9, too old.
  If .venv doesn't exist yet, create it with python3.12 -m venv .venv.
- Local only: Postgres in Docker (container disputedesk-db, port 5432,
  password from .env), Ollama on localhost:11434 with qwen2.5:7b,
  nomic-embed-text and llama3.1:8b (judge), Node 24.
- If Postgres or Ollama won't connect, stop and tell me. I'll run
  colima start / docker start disputedesk-db / check Ollama. Never try
  to install Postgres or Ollama yourself.
- Nomic prefixes: "search_document: " for chunks, "search_query: " for
  questions. Always.
- Output guardrail tier 2 uses the judge model (llama3.1:8b).
- Eval harness calls the API with X-User: eval and X-Role: agent.
- Synthetic data only. Never add real customer data. Never commit .env.
- Safety lives in code, not prompts: allowlist, pydantic checks,
  tenant/role from the request, needs_review set by code.

## End of every phase
1. Run the phase's done check and show me the real output.
2. If anything fails, fix it and run the check again. Don't move on.
3. Commit with a clear message.
4. Update PLAN.md: status, what you built, why you chose it, anything
   half-done or tricky.
5. Finish with this message, filled in:

   ✅ PHASE <n> COMPLETE — <name>
   Done check: PASSED (<one line on what was tested>)
   Committed: <commit message>
   PLAN.md updated: yes
   Next: Phase <n+1> — <name>
   Safe to close this session and start a new one.

- Never write that message if the done check didn't pass.
- If usage is running low: stop at a working point, commit, mark the
  phase PARTIAL with what's left, and finish with
  "⚠️ PHASE <n> PARTIAL" and what's left, instead of the message above.

## How to talk to me
Short, simple English. Big picture first. Flag anything not confirmed
instead of guessing.
