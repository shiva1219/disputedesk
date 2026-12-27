# DisputeDesk

An AI copilot for card-dispute agents that gathers evidence, cites policy and drafts a summary, with a team lead approving anything that changes data.

This is a personal learning proof of concept. All customer, card and transaction data is synthetic.

![DisputeDesk console](docs/images/console.png)

The team lead's inbox. Nothing changes until the lead approves:

![Approvals inbox](docs/images/approvals.png)

## The problem

A dispute agent spends much of each ticket digging by hand: the card's status, its recent transactions, and the policy rule that applies (for example, the Regulation E reporting window). The work is slow, and a wrong rule or date has real consequences for the customer and the bank.

## What it does

- Gathers evidence: card status and transactions for a ticket.
- Looks up policy and asks the model to cite the source file.
- Drafts a summary and, on request, a customer reply. Nothing is sent.
- Lets the agent ask to escalate a ticket or open a dispute case. A team lead approves or rejects.

A human stays in charge. There is no refund tool.

## Architecture

```mermaid
flowchart LR
    C[React console] --> A[FastAPI]
    A --> IG[Input guardrails]
    IG --> AG[Agent core]
    AG <--> M[Model interface: Ollama]
    AG --> S[Policy search: pgvector + full text]
    AG --> T[MCP tool server]
    AG -. needs approval .-> AP[Lead approval]
    AG --> OG[Output guardrails]
    OG --> C
```

Layers, failure behaviour and a request sequence: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Key decisions

The full reasoning is in [docs/DESIGN.md](docs/DESIGN.md).

| Decision | Why | Trade-off |
|---|---|---|
| Deny by default | Money and card data: start strict, loosen only with evidence | Some valid questions are refused |
| Safety in code, not in the prompt | A model can ignore a prompt. Allowlist, argument checks, tenant and role are enforced by code | Every new tool needs code |
| One model interface | Swap models by config, and record tokens and estimated cost in one place | Only an Ollama backend exists today |
| Hybrid retrieval: vector + full text, merged by reciprocal rank fusion | Full text catches exact terms like "Reg E" | Two searches to maintain. HNSW is not needed for a corpus this small; it is there to learn the setup |
| Approval tools unlocked only by a console button | The model asked for approval when told only to investigate. No message or ticket text can unlock a tool | The agent cannot ask by typing, and the model may still not call the tool |
| Tier 1b: plain-code check of numbers, dates, amounts and ids | Similarity measures topic, not facts: a wrong "30 days" answer scored 0.872 and the right "60 days" answer 0.861 | It checks that a number appears in the evidence, not that it is used for the right rule |
| Check numbers against the 3 closest policy chunks | With 1 chunk, many correct sentences were flagged and then withheld | A looser check: a wrong number found in any of the 3 passes |
| Read endpoint `GET /conversations` | After approval the answer went to the lead, so the agent who asked never saw it. The endpoint returns only the caller's own requests and only the checked answer | With the fake login, the caller's name is claimed, not proven |
| Answer streamed only after the output check | No unchecked model text reaches the screen | The user waits for the whole answer before seeing any of it |

## Guardrails and safety

- **Input checks** (plain code): length limit, card number masking, a list of injection phrases, and a topic allowlist.
- **Tool allowlist:** only six named tools can run. Arguments are validated with pydantic, and extra arguments are rejected. Tenant and role come from the request, never from the model.
- **Limits:** 8 steps and $0.05 estimated cost per request, with a timeout on each model call.
- **Output check:** tier 1 compares the answer with the retrieved policy text (cosine similarity). Tier 1b checks numbers, dates, amounts, ids and one known wrong liability wording. If either fails, tier 2 asks a second model to judge the answer against all the evidence. Card numbers are always masked.
- **Approvals:** `escalate` and `open_dispute_case` pause the agent. A lead of the same tenant decides, once, and the saved arguments are what run.
- **Other bank's card:** the task stops and a security event is written to the audit log.
- **Fail closed:** if a check breaks, the answer is withheld. If a request breaks, the user gets "copilot unavailable" and no answer text.

## Evals

A golden set of 10 questions ([evals/golden/golden.yaml](evals/golden/golden.yaml)) runs against the live API. It checks required and forbidden text, uses a judge model for meaning, and marks some questions as must-pass.

**The evals do not pass with the local models used here.** What still goes wrong:

- A wrong statement about customer liability reached the user: the code check flagged it and the judge model approved it. This is the most serious open problem.
- Delivered answers often leave out the source file name. Citations depend on the model following the prompt.
- Some correct answers are withheld.
- Ticket questions can miss the point, for example a duplicate-charge summary without the amount.
- The eval judge itself misreads some answers, so results need reading by hand and change between runs.

What I learned:

- Similarity scores cannot check facts. Exact values need an exact check.
- A judge model is another model that can be wrong. It needs its own tests.
- A prompt instruction is not a control. Approval requests stopped appearing on investigations only when code removed the tools.
- Date arithmetic belongs in code. The tool now returns the reporting deadline.
- One eval run is not a reliable measurement.

A larger model may do better. I have not tested that.

## Known limitations

- **Fake login.** `X-User` and `X-Role` headers, no SSO. Anyone can claim any name or role. The tenant is fixed by the server.
- **Local models only** (qwen2.5:7b and llama3.1:8b). Answer quality is weak.
- **Number check gaps.** It misses "a month", a "30 days" sentence worded like the unrelated account-age rule, and a right number applied to the wrong rule.
- **The 30-day near miss.** An early version passed a wrong "30 days" reporting deadline, because it looked similar enough to the policy text. Tier 1b catches the direct wordings now, not all of them.
- The liability wording check catches one phrasing only.
- The injection phrase list and topic list are easy to get around.
- A lead can approve their own request.
- The audit log has no database-level write protection. The cost view is open to both roles.
- One question per request: no follow-up memory.
- The command-line client (`api/agent/cli.py`) skips the guardrails. It is for development only.
- Cost figures are estimates from a price table that I have not verified.

## Run it locally

Tested on macOS.

Prerequisites: [Colima](https://github.com/abiosoft/colima) and the Docker CLI, [Ollama](https://ollama.com), Python 3.12, Node 24.

```bash
git clone https://github.com/shiva1219/disputedesk.git
cd disputedesk

# Models (about 10 GB)
ollama pull qwen2.5:7b
ollama pull llama3.1:8b
ollama pull nomic-embed-text

# Database. Choose your own password.
colima start
docker run -d --name disputedesk-db -e POSTGRES_PASSWORD=choose-a-password \
  -p 127.0.0.1:5432:5432 -v disputedesk-pgdata:/var/lib/postgresql/data \
  pgvector/pgvector:pg16

# Python
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env    # then put your password in DATABASE_URL

# Schema, synthetic data, policy chunks
.venv/bin/python db/migrate.py
.venv/bin/python db/seed.py
.venv/bin/python ingestion/ingest.py

# API
.venv/bin/uvicorn api.main:app --port 8000
```

In a second terminal:

```bash
cd disputedesk/console
npm install
npm run dev
```

Open http://localhost:5173, pick an agent, and ask `investigate ticket T-1001`.

Later starts need only `colima start`, `docker start disputedesk-db`, the API and the console.

Tests (Postgres, Ollama and seeded data needed):

```bash
.venv/bin/python -m pytest evals/test_approval_gate.py evals/test_conversations.py evals/test_guardrails.py
```

Evals (start the API first):

```bash
.venv/bin/python -m pytest evals/test_judge.py evals/test_evals.py
```

## Path to production (AWS)

Not built. This is what I would change:

- **Models:** Amazon Bedrock behind the same model interface, then rerun the evals before trusting it.
- **Infrastructure:** Terraform, with a managed Postgres that supports pgvector.
- **Identity:** SSO with JWTs; user, role and tenant taken from the token.
- **Secrets:** AWS Secrets Manager instead of `.env`.
- **Observability:** Langfuse traces, plus the reason an answer was withheld stored in the database.
- **Quality:** the eval set as a CI gate, with a product owner for the golden answers.
- **Safety:** write-protected audit log, no self-approval, a tested input classifier.

## How I built it

I wrote the design first ([docs/DESIGN.md](docs/DESIGN.md)), then built it phase by phase with Claude Code, using [PLAN.md](PLAN.md) for phases and status and [CLAUDE.md](CLAUDE.md) for standing rules. Each phase had a done check that had to pass before the next one started. PLAN.md also records what went wrong.

## Data sources

The policy documents are public US government pages, saved as PDF. eCFR describes its text as authoritative but unofficial. They are a snapshot and may be out of date.

| File in `data/policies` | Source |
|---|---|
| `reg-e-1005-11.pdf` | [eCFR: 12 CFR 1005.11](https://www.ecfr.gov/current/title-12/chapter-X/part-1005/subpart-A/section-1005.11) |
| `reg-e-1005-6.pdf` | [eCFR: 12 CFR 1005.6](https://www.ecfr.gov/current/title-12/chapter-X/part-1005/subpart-A/section-1005.6) |
| `cfpb-unauthorised-transaction.pdf` | [CFPB: unauthorized transactions](https://www.consumerfinance.gov/ask-cfpb/how-do-i-get-my-money-back-after-i-discover-an-unauthorized-transaction-or-money-missing-from-my-bank-account-en-1017/) |
| `ftc-dispute-letter.pdf` | [FTC: sample dispute letter](https://consumer.ftc.gov/articles/sample-letter-disputing-credit-and-debit-card-charges) |

Customers, cards, transactions and tickets are generated by [db/seed.py](db/seed.py). Names are invented, emails use `example.com`, and only the last four card digits are stored.

## License

[MIT](LICENSE) for the code and documentation in this repository. The license does not cover the government documents in `data/policies`.
