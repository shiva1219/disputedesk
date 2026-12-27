# Architecture (local version)

Everything runs on one machine. Design reasons are in [DESIGN.md](DESIGN.md).

## Flow

```mermaid
flowchart TB
    UI[React console] -->|POST /chat with user and role| API[FastAPI]
    API --> IG[Input guardrails]
    IG --> AG[Agent core]
    AG <-->|messages and tool calls| MI[Model interface]
    MI --> OL[(Ollama)]
    AG -->|search_policy| HS[Hybrid retrieval]
    HS --> VS[pgvector search]
    HS --> FT[Full text search]
    VS --> RRF[Reciprocal rank fusion]
    FT --> RRF
    AG -->|stdio| MCP[MCP tool server]
    MCP --> DB[(Postgres)]
    RRF --> AG
    AG -->|answer| OG[Output guardrails]
    OG --> API
    API -->|server-sent events| UI
    AG -->|approval needed| AP[Approval flow]
    AP -->|lead decides| AG
    AG --> AL[(Audit log)]
    AP --> AL
```

## Layers

**React console** (`console/`). Chat with live progress, the agent's own approval requests, the lead's inbox and a cost table. It has no safety role: the API enforces every rule. If it breaks, the data and the checks are unaffected. If the connection drops during a request, the server still finishes and logs it.

**FastAPI** (`api/main.py`, `api/auth.py`). Reads user and role from headers, sets the tenant itself, runs the guardrails around the agent, streams events and writes one `request_log` row per request. The login is fake. If a chat request raises an error, the client gets "copilot unavailable" and no answer text.

**Input guardrails** (`api/guardrails/input.py`). Length limit, card number masking, injection phrases, topic allowlist. A blocked message never reaches the model. These are simple patterns and can be got around; the tool allowlist and approvals are the real protection.

**Agent core** (`api/agent/loop.py`, `api/agent/tools.py`). Loads any ticket named in the question, then lets the model call tools in a loop. Code checks each call against the allowlist and its argument schema, adds the tenant, and enforces the step and cost limits. A failed tool call returns to the model as a hint and marks the answer for review. A card from another bank stops the task and logs a security event.

**Model interface** (`api/models/interface.py`). The one place that calls the chat model and estimates cost. Each call is tried twice, then twice on the fallback model, then the user gets "copilot unavailable". The fallback is also the judge model here. If every try times out, this can take several minutes.

**MCP tools** (`mcp_server/server.py`). Card status, transactions, reply draft, open dispute case and escalate, run as a subprocess over stdio. The reporting deadline is computed here, not by the model. If the server does not start, its tools fail and the answer is marked for review. `search_policy` is not part of this server; the agent core calls it directly.

**Hybrid retrieval** (`api/retrieval/search.py`). One SQL query takes the top 20 chunks by vector distance and the top 20 by full text, merges them with reciprocal rank fusion and returns 5, limited to shared and own-tenant chunks. If embedding or the query fails, it is a failed tool call. Weak retrieval does not raise an error; it shows up as a weak or withheld answer.

**Output guardrails** (`api/guardrails/output.py`, `numbers.py`). Tier 1: similarity to the retrieved chunks. Tier 1b, when tier 1 passes: numbers, dates, amounts, ids and one liability wording. Tier 2, when either fails or no policy was retrieved: a judge model reads the answer and the evidence. Any error withholds the answer. The checks can still pass a wrong answer.

**Approval flow** (`api/agent/approvals.py`). `escalate` and `open_dispute_case` are offered to the model only when the request carries the button flag. A call saves the loop to Postgres. A lead of the same tenant approves or rejects once, the ticket is checked again, and the loop resumes. If the process dies during the resume, the conversation stays active and is not retried.

**Audit log** (`audit_log` table). Security events, refused tool calls, approval requests, decisions and tool results. If it cannot be written, the step that writes it fails; the request and decision rows are written in the same transaction as the change they record. Tool execution and its audit row are separate transactions. Nothing in the database stops someone from editing the log.

## One request, with approval

The agent presses **Escalate**, so `escalate` is allowed for this request only.

```mermaid
sequenceDiagram
    actor Agent
    actor Lead
    participant API as FastAPI
    participant Core as Agent core
    participant Model as Ollama
    participant Tools as Tools and search
    participant DB as Postgres

    Agent->>API: POST /chat (question, allow=escalate)
    API->>API: input guardrails
    API->>Core: run(question, tenant, user, role)
    Core->>DB: load ticket
    loop until the model asks to escalate
        Core->>Model: messages and allowed tools
        Model-->>Core: tool call
        Core->>Tools: check and run
        Tools-->>Core: result
    end
    Core->>DB: save loop, approval request, audit entry
    Core-->>API: waiting for approval
    API-->>Agent: waiting for approval (nothing changed)

    Note over Core,DB: paused, state is in Postgres

    Lead->>API: POST /approvals/{id}/approve
    API->>Core: decide
    Core->>DB: record decision and audit entry
    Core->>Tools: escalate with the saved arguments
    Tools->>DB: update ticket
    Core->>Model: tool result
    Model-->>Core: answer
    Core-->>API: answer and evidence
    API->>API: output guardrails
    API->>DB: save checked answer, request log
    API-->>Lead: checked answer
    Agent->>API: GET /conversations
    API-->>Agent: decision and checked answer
```

A request that needs no approval skips the pause: the answer goes through the output guardrails and is streamed to the agent. On a reject, the tool does not run; the model is told the request was rejected and answers from that.
