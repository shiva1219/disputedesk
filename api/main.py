"""The API: chat with streaming (server-sent events), approvals, the caller's
own conversations, cost.

Start: .venv/bin/uvicorn api.main:app --port 8000

What is streamed: progress while the agent works, then the answer in pieces.
The answer is sent only after the output guardrail has checked it, so no raw
model text reaches the client.
"""

import asyncio
import json
import logging
import os
import re
import time
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from api.agent import approvals, loop
from api.auth import User, current_user, require_lead
from api.guardrails.input import Blocked, check_input, mask_cards
from api.guardrails.output import check_output

log = logging.getLogger("uvicorn.error")

app = FastAPI(title="DisputeDesk")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.environ.get("CONSOLE_ORIGIN", "http://localhost:5173")],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-User", "X-Role"],
)

running = set()  # keeps agent tasks alive if the client goes away


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20000)
    # Set only by the console's buttons. Unlocks that one approval tool.
    allow: Literal["escalate", "open_dispute_case"] | None = None


class Decision(BaseModel):
    note: str = Field(default="", max_length=500)


def log_request(user, started, result=None, checked=None, needs_review=False):
    """One request_log row. A resumed loop logs only what this request added."""
    result = result or loop.Result()
    before = result.earlier
    cost = result.cost_usd - before.get("cost_usd", 0)
    tokens_in = result.input_tokens - before.get("input_tokens", 0)
    tokens_out = result.output_tokens - before.get("output_tokens", 0)
    if checked:  # the judge's tokens count too
        cost += checked.cost_usd
        tokens_in += checked.input_tokens
        tokens_out += checked.output_tokens
    with loop.db() as conn:
        conn.execute(
            "INSERT INTO request_log (tenant, user_name, conversation_id, model, "
            "input_tokens, output_tokens, est_cost_usd, latency_ms, tools_used, "
            "needs_review) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (user.tenant, user.name, result.conversation_id, result.model,
             tokens_in, tokens_out, cost, round((time.monotonic() - started) * 1000),
             result.tools_used[before.get("tools_used", 0):],
             needs_review or result.needs_review),
        )


async def guard(result):
    """Check a model answer. Text written by code is only masked."""
    if result.status != "done":
        result.answer = mask_cards(result.answer)
        return None
    checked = await asyncio.to_thread(check_output, result.answer, result.evidence)
    result.answer = checked.answer
    if not checked.passed:
        result.needs_review = True
        log.warning("answer withheld (tier %s, similarity %s, unmatched %s): %s",
                    checked.tier, checked.similarity, checked.unmatched, checked.problem)
    return checked


def summary(result, checked):
    return {
        "status": result.status,
        "needs_review": result.needs_review,
        "security_event": result.security_event,
        "conversation_id": result.conversation_id,
        "approval_id": result.approval_id,
        "tools_used": result.tools_used,
        "tool_errors": [mask_cards(e) for e in result.tool_errors],
        "guardrail": checked and {"passed": checked.passed, "tier": checked.tier,
                                  "similarity": checked.similarity},
    }


def save_checked_answer(result):
    """Keep the checked answer for GET /conversations. The saved loop state also
    holds the raw model answer, which must never be sent to a client."""
    final = {"answer": result.answer, "needs_review": result.needs_review,
             "security_event": result.security_event}
    with loop.db() as conn:
        conn.execute(
            "UPDATE conversations SET state = jsonb_set(state, '{final}', %s) "
            "WHERE id = %s AND status = %s",
            (Jsonb(final), result.conversation_id, result.status))


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def answer(message, allow, user, queue):
    """Run one chat request and put its events on the queue. None ends it."""
    started = time.monotonic()
    result = checked = None
    try:
        try:
            question = check_input(message)
        except Blocked as blocked:
            log_request(user, started, needs_review=True)
            queue.put_nowait(("token", {"text": str(blocked)}))
            queue.put_nowait(("done", {"status": "blocked"}))
            return
        loop.progress.set(lambda kind, data: queue.put_nowait((kind, data)))
        result = await loop.run(question, user.tenant, user.name, user.role, allow)
        queue.put_nowait(("progress", {"text": "checking the answer"}))
        checked = await guard(result)
        log_request(user, started, result, checked)
        for piece in re.findall(r"\s*\S+\s*", result.answer):
            queue.put_nowait(("token", {"text": piece}))
        queue.put_nowait(("done", summary(result, checked)))
    except Exception:  # fail closed: no answer text on any error
        log.exception("chat request failed")
        queue.put_nowait(("error", {"text": "copilot unavailable"}))
        try:
            log_request(user, started, result, checked, needs_review=True)
        except Exception:
            log.exception("could not write request_log")
    finally:
        queue.put_nowait(None)


@app.post("/chat")
async def chat(body: ChatRequest, user: User = Depends(current_user)):
    queue = asyncio.Queue()
    task = asyncio.create_task(answer(body.message, body.allow, user, queue))
    running.add(task)
    task.add_done_callback(running.discard)

    async def events():
        while (item := await queue.get()) is not None:
            yield sse(*item)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.get("/approvals")
def list_approvals(user: User = Depends(current_user)):
    require_lead(user)
    rows = approvals.pending(user.tenant, user.role)
    for row in rows:  # the model writes these arguments
        row["args"] = {k: mask_cards(str(v)) for k, v in row["args"].items()}
    return rows


async def decide(approval_id, approve, body, user):
    require_lead(user)
    started = time.monotonic()
    try:
        result = await approvals.decide(approval_id, approve, user.tenant, user.name,
                                        user.role, mask_cards(body.note))
    except LookupError as error:
        raise HTTPException(404, str(error))
    checked = await guard(result)
    save_checked_answer(result)
    log_request(user, started, result, checked)
    return {"answer": result.answer, **summary(result, checked)}


@app.post("/approvals/{approval_id}/approve")
async def approve(approval_id: int, body: Decision = Decision(),
                  user: User = Depends(current_user)):
    return await decide(approval_id, True, body, user)


@app.post("/approvals/{approval_id}/reject")
async def reject(approval_id: int, body: Decision = Decision(),
                 user: User = Depends(current_user)):
    return await decide(approval_id, False, body, user)


@app.get("/conversations")
def list_conversations(user: User = Depends(current_user)):
    """The caller's own requests that needed approval, newest first.

    The answer is empty until a resumed loop has passed the output check.
    """
    with loop.db() as conn:
        rows = conn.execute(
            "SELECT c.id, c.status, c.updated_at, c.state->'messages' AS messages, "
            "c.state->'final' AS final, a.id AS approval_id, a.tool, "
            "a.status AS decision, a.decided_by "
            "FROM conversations c JOIN LATERAL (SELECT * FROM approvals "
            "WHERE conversation_id = c.id ORDER BY id DESC LIMIT 1) a ON true "
            "WHERE c.tenant = %s AND c.user_name = %s "
            "ORDER BY c.updated_at DESC LIMIT 20",
            (user.tenant, user.name)).fetchall()
    for row in rows:
        messages, final = row.pop("messages") or [], row.pop("final")
        if row["status"] == "active" or not final:  # not decided, or not checked yet
            final = {"answer": "", "needs_review": False, "security_event": False}
        row["question"] = next((m["content"] for m in messages if m["role"] == "user"), "")
        row.update(final)
    return rows


@app.get("/cost")
def cost(user: User = Depends(current_user)):
    """Totals and the latest requests for the caller's tenant."""
    with loop.db() as conn:
        total = conn.execute(
            "SELECT count(*) AS requests, coalesce(sum(input_tokens), 0) AS input_tokens, "
            "coalesce(sum(output_tokens), 0) AS output_tokens, "
            "coalesce(sum(est_cost_usd), 0)::float AS est_cost_usd "
            "FROM request_log WHERE tenant = %s", (user.tenant,)).fetchone()
        rows = conn.execute(
            "SELECT id, created_at, user_name, model, input_tokens, output_tokens, "
            "est_cost_usd::float AS est_cost_usd, latency_ms, tools_used, needs_review "
            "FROM request_log WHERE tenant = %s ORDER BY id DESC LIMIT 50",
            (user.tenant,)).fetchall()
    return {"total": total, "requests": rows}
