# DisputeDesk POC — Design Summary

## What it is
An AI copilot for a card-dispute team. A human dispute agent works the ticket;
the AI gathers evidence, answers policy questions with citations, and drafts
replies. Risky actions need team-lead approval. POC only, synthetic data,
runs fully on a personal laptop with free/open-source parts.

Pattern: agentic RAG copilot with human in the loop.

## Stack (local, free)
| Piece | Choice | Notes |
|---|---|---|
| Console | React + TypeScript (Node 24) | Chat, approvals inbox, cost view |
| API | FastAPI, Python 3.12 venv | Streams answers with server-sent events |
| LLM | Ollama, qwen2.5:7b | Stands in for Nova Lite |
| Judge LLM | Ollama, llama3.1:8b | Evals, and tier 2 of the output guardrail; a different model so it doesn't grade itself |
| Embeddings | Ollama, nomic-embed-text (768 dims) | Stands in for Titan V2 |
| Database | Postgres 16 + pgvector, Docker via Colima | Container disputedesk-db, port 5432, volume disputedesk-pgdata |
| Tools | MCP server (DisputeOps), stdio | Agent core starts it as a subprocess |
| Evals | pytest + golden set + LLM judge | Run by hand, no CI for POC |
| Observability | request_log table in Postgres | Langfuse parked for later |

## Folder layout
```
disputedesk/
  CLAUDE.md            standing rules for Claude Code
  PLAN.md              phases and status
  docs/DESIGN.md       this file
  console/             React + TS app
  api/
    main.py            FastAPI app, endpoints, SSE
    auth.py            fake login: user + role header
    guardrails/        input.py, output.py
    agent/             loop.py, tools.py (allowlist, pydantic schemas)
    models/            interface.py (Ollama backend, cost, timeouts)
    retrieval/         search.py (hybrid + RRF)
  mcp_server/          DisputeOps tools, run over stdio
  ingestion/           ingest.py (clean, chunk, embed, load)
  db/                  schema.sql, migrate.py, seed.py
  data/policies/       4 public PDFs (added by hand)
  evals/
    golden/            golden.yaml
    test_evals.py      harness + judge
  .env.example
```

## Request flow
Console → API (auth header) → input guardrails → agent core loop
(LLM ↔ tools: search_policy, MCP tools) → output guardrails → console.

## Key decisions and why
1. **Deny by default.** Regulated money and card data. Start strict, loosen
   only when evals and logs show it is safe.
2. **Model interface layer.** One place to swap models by config (Ollama now,
   Bedrock later), and the single place cost is recorded.
3. **Hybrid retrieval.** Vector search (HNSW) plus Postgres full-text,
   merged with reciprocal rank fusion. Catches exact terms like "Reg E".
   The corpus is small (about 30–60 chunks), so HNSW isn't needed for speed.
   It's kept on purpose, to learn the setup that scales.
4. **Cleaning, chunking and embedding.** The PDFs were saved from browser
   pages, so they carry site menus, headers, footers and page numbers.
   Ingestion strips that junk before chunking. Then chunk by document
   structure, about 400 tokens, small overlap, heading prepended. Same model
   for docs and questions. Nomic needs prefixes: "search_document: " before
   every chunk, "search_query: " before every question.
5. **Agent core owns safety, not the LLM.** Tool allowlist, argument checks
   with pydantic, tenant and role taken from the request, never from the LLM.
6. **Limits and cost.** MAX_STEPS 8, MAX_COST $0.05. Local models cost
   nothing, so cost is estimated from a price-per-token table in .env,
   set to roughly Nova Lite's prices (not confirmed, check before relying
   on it). This keeps the cost habit ready for Bedrock.
7. **Fake login.** X-User and X-Role headers (agent or lead). Only a lead can
   approve or reject. Replace with SSO later.
8. **Approvals.** open_dispute_case and escalate pause the loop. State saved
   to Postgres, lead approves or rejects, decision audit-logged, loop resumes.
   - **Only from a button** (added 2026-12-26). The model asked for approval on
     "investigate ticket" although the prompt said not to. Now both tools are
     off the allowlist unless the request has the flag `allow`, which the
     console's Escalate and Open case buttons send. One press allows one tool
     and one request. No message, ticket or customer text is read to decide.
     A call without the flag, or a tool call typed as text, runs nothing and
     is written to audit_log (tool_refused). Keyword matching was rejected:
     pasted text could unlock a tool. The model still chooses whether to call
     the tool, so a press can end with no request.
9. **Security events.** If a tool returns a card from another bank or tenant,
   stop the task, log a security event in audit_log, tell the agent.
10. **Failure handling.** Timeout 120s for local models, with one retry. Tool down: clear error
    back to the LLM as a hint; agent core sets needs_review. Model down:
    fallback model, else "copilot unavailable". Guardrail failure: fail closed.
11. **Input guardrails.** Plain code first: mask card numbers, length limit,
    domain topic allowlist. Dispute words ("stole", "drained") count as
    normal. Small classifier optional later.
12. **Output guardrails.** Tier 1: cosine similarity of the answer against
    retrieved chunks, threshold starts at 0.75, tuned with evals. Tier 1b:
    a plain-code check of numbers, days, amounts, dates and ids, run when
    tier 1 passes, plus a liability wording check. Tier 2: LLM check when
    any of these fails. Always mask
    full card numbers in plain code.
    - **Why tier 1b** (added 2026-12-26): cosine measures topic, not facts.
      A wrong "30 days" answer scored 0.872 and the right "60 days" 0.861, so
      no threshold can separate them, and the judge never saw the wrong one.
    - **Rule:** each number must be in a tool result or the ticket, or in one
      of the 3 policy chunks closest to its sentence. "Any retrieved chunk" is not
      enough: other rules say "30 days" (account opened less than 30 days),
      and those chunks are retrieved for the reporting-deadline question.
      Compared by type: "30 days" is not "30 business days" or a date.
      Model-written fields (reason, body) are not evidence.
    - A mismatch does not block. It sends the answer to the judge, so a false
      alarm costs time, not an answer.
    - **Not always running tier 2** (threshold above 1): every answer would
      need the judge, which is slow and withholds some correct answers.
    - **Limits:** a number borrowed from a closely worded other rule passes,
      as does a right number on the wrong rule, or "a month".
    - **3 closest chunks, not 1** (changed 2026-12-26). The one closest chunk
      often lacked "60 days" while the next ones had it: 21 of 54 correct
      sentences were flagged, and the judge withheld many correct answers.
      Average of 3 eval runs, before and after: passed 3.0 to 5.0 of 10,
      withheld 5.0 to 2.0, **wrong 2.0 to 3.0**. Part of the rise is that
      answers once withheld are now graded. The check is also looser: a wrong
      number found in any of the 3 chunks skips the judge.
    - **Liability wording check** (added 2026-12-26). "Liable for the
      transfers occurring within that period" is wrong and uses only right
      numbers, so the number check cannot see it. A pattern sends it to the
      judge. **It catches only this one kind of wording.** Other ways to say
      the same wrong thing (such as "in the 60 days after the statement") get
      past it. Meaning has to be handled by the judge, and the judge only sees
      an answer when a code check fails.

13. **Agent reads the resumed answer** (added 2026-12-26). The answer after
    an approval goes back to the lead's request, so the agent who asked never
    saw it. GET /conversations returns the caller's own requests that needed
    approval (same tenant and same user name), with status, decision and
    answer.
    - Only the answer that passed the output guardrail is returned. It is
      saved apart from the loop state, which holds raw model text.
    - With the fake login a user name is only claimed, not proven. SSO
      replaces that later.

## Tools
| Tool | Approval |
|---|---|
| search_policy | No |
| get_transactions | No |
| get_card_status | No |
| draft_customer_reply | No |
| open_dispute_case | Lead approval |
| escalate | Lead approval |

## Data
- Policy corpus, in data/policies:
  - reg-e-1005-11.pdf (procedures for resolving errors)
  - reg-e-1005-6.pdf (liability for unauthorised transfers, 60-day rule)
  - cfpb-unauthorised-transaction.pdf (CFPB plain-English guide)
  - ftc-dispute-letter.pdf (FTC sample dispute letter)
- Synthetic: customers, cards, transactions, cases, including edge cases.

## Evals
- golden.yaml: question, must-contain facts, doc to cite, must-not-say,
  must_pass flag.
- Same question several ways (clean, casual, jargon, buried in a case,
  wrong number baked in).
- Judge is llama3.1:8b, not qwen, so the model isn't grading its own work.
- Pass rate bar about 90%; must_pass questions can never fail.
- Golden set has a product-side owner; any policy change triggers review.

## Out of scope for POC
CI gate, Langfuse, Bedrock, Terraform, cloud deployment, real customer data,
any refund tool.
