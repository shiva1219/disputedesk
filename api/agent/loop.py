"""Agent loop: the model asks for a tool, this code checks it and runs it.

Safety lives here, not in the prompt: allowlist, argument checks, tenant from
the request, step and cost limits, needs_review, and the other-bank stop.
"""

import asyncio
import json
import os
import re
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import date

import psycopg
from mcp import Client, StdioServerParameters
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from api.agent import tools
from api.models.interface import ROOT, ModelUnavailable, chat
from api.retrieval.search import search_policy

SYSTEM_PROMPT = """You are a copilot for a card-dispute agent. Today is {today}.
Gather facts with tools before you answer. For a ticket: look at the card's
status and transactions, then search policy. Never guess facts or rules. Cite
the policy source file for every rule you state. You cannot open cases,
escalate, refund or send anything. Finish with a short summary and a suggested
next step for the human agent.
The 60-day reporting window starts at the statement date, not the charge date.
An empty statement_date means the charge is not on a statement yet, so the
window has not started."""

SECURITY_STOP = ("Task stopped: this involves a card that does not belong to your "
                 "bank. A security event was logged.")


@dataclass
class Result:
    answer: str = ""
    status: str = "done"  # or "stopped"
    needs_review: bool = False
    security_event: bool = False
    tools_used: list = field(default_factory=list)
    tool_errors: list = field(default_factory=list)
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    max_prompt_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0


class OtherTenant(Exception):
    def __init__(self, card_id, card_tenant):
        super().__init__(card_id)
        self.card_id, self.card_tenant = card_id, card_tenant


def db():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                           row_factory=dict_row)


def load_ticket(ticket_id, tenant):
    """The ticket, if it is in this tenant's queue. No transaction details."""
    with db() as conn:
        return conn.execute(
            "SELECT c.id, c.status, c.description, c.customer_id, u.name AS customer_name, "
            "c.card_id, c.transaction_id, k.tenant AS card_tenant "
            "FROM cases c JOIN customers u ON u.id = c.customer_id "
            "JOIN cards k ON k.id = c.card_id "
            "WHERE c.id = %s AND c.tenant = %s",
            (ticket_id, tenant),
        ).fetchone()


def log_security_event(tenant, user, detail):
    with db() as conn:
        conn.execute(
            "INSERT INTO audit_log (event, tenant, user_name, detail) "
            "VALUES ('security_event', %s, %s, %s)",
            (tenant, user, Jsonb(detail)),
        )


def check_tenant(data, tenant):
    """Stop if a tool returned another bank's card or rows."""
    card = data.get("card")
    if card is None:
        return
    for item in [card, *data.get("transactions", [])]:
        if item.get("tenant") != tenant:
            raise OtherTenant(card.get("id"), item.get("tenant"))


async def run_tool(name, raw_args, tenant, role, mcp):
    """Check and run one tool call. Raises on anything wrong."""
    if name not in tools.ALLOWLIST:
        raise ValueError(f"tool '{name}' is not allowed")
    args = tools.ALLOWLIST[name][0].model_validate(raw_args).model_dump()

    if name == "search_policy":
        hits = await asyncio.to_thread(search_policy, args["query"], tenant, role)
        return {"results": [{k: h[k] for k in ("source", "heading", "text")} for h in hits]}

    if mcp is None:
        raise RuntimeError("the DisputeOps tool server is not running")
    reply = await mcp.call_tool(name, {**args, "tenant": tenant},
                                read_timeout_seconds=float(os.environ.get("TIMEOUT_SECONDS", 120)))
    text = "".join(getattr(part, "text", "") for part in reply.content)
    if reply.is_error:
        raise RuntimeError(text)
    data = json.loads(text)
    check_tenant(data, tenant)
    return data


def stop_for_security(result, tenant, user, error, where):
    log_security_event(tenant, user, {"card_id": error.card_id,
                                      "card_tenant": error.card_tenant, "where": where})
    result.answer = SECURITY_STOP
    result.status = "stopped"
    result.security_event = result.needs_review = True
    return result


async def run(question, tenant, user, role):
    """Answer one question. tenant, user and role come from the request."""
    result = Result()
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(today=date.today())}]

    # Tickets named in the question are loaded by code, not by the model.
    for ticket_id in dict.fromkeys(re.findall(r"\bT-\d{4}\b", question.upper())):
        ticket = load_ticket(ticket_id, tenant)
        if ticket is None:
            messages.append({"role": "system", "content": f"No ticket {ticket_id} in your queue."})
            continue
        if ticket.pop("card_tenant") != tenant:
            error = OtherTenant(ticket["card_id"], "other")
            return stop_for_security(result, tenant, user, error, ticket_id)
        messages.append({"role": "system", "content": "Ticket: " + json.dumps(ticket)})
    messages.append({"role": "user", "content": question})

    async with AsyncExitStack() as stack:
        try:
            mcp = await stack.enter_async_context(Client(StdioServerParameters(
                command=sys.executable, args=["-m", "mcp_server.server"], cwd=str(ROOT))))
        except Exception as error:
            mcp = None
            result.tool_errors.append(f"tool server: {error}")
            result.needs_review = True
        await steps(result, messages, tenant, user, role, mcp)
    return result


async def steps(result, messages, tenant, user, role, mcp):
    max_steps = int(os.environ["MAX_STEPS"])
    max_cost = float(os.environ["MAX_COST_USD"])
    num_ctx = int(os.environ.get("NUM_CTX", 8192))

    while result.steps < max_steps and result.cost_usd < max_cost:
        try:
            reply = await asyncio.to_thread(chat, messages, tools.definitions())
        except ModelUnavailable:
            result.answer = "copilot unavailable"
            result.status, result.needs_review = "stopped", True
            return

        result.steps += 1
        result.input_tokens += reply.input_tokens
        result.output_tokens += reply.output_tokens
        result.max_prompt_tokens = max(result.max_prompt_tokens, reply.input_tokens)
        result.cost_usd += reply.cost_usd
        result.latency_ms += reply.latency_ms
        # Close to the context size means the prompt may have been cut.
        if reply.input_tokens > 0.9 * num_ctx:
            result.needs_review = True

        if not reply.tool_calls:
            result.answer = reply.content
            if not reply.content.strip():
                result.needs_review = True
            return

        messages.append({"role": "assistant", "content": reply.content,
                         "tool_calls": reply.tool_calls})
        for call in reply.tool_calls:
            name = call["function"]["name"]
            args = call["function"].get("arguments") or {}
            result.tools_used.append(name)
            try:
                output = await run_tool(name, args, tenant, role, mcp)
            except OtherTenant as error:
                stop_for_security(result, tenant, user, error, name)
                return
            except Exception as error:  # any tool failure becomes a hint
                if isinstance(error, ValidationError):
                    error = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                                      for e in error.errors())
                output = {"error": f"{name} failed: {error}. Fix the call or say you "
                                   "could not check this."}
                result.tool_errors.append(f"{name}: {error}")
                result.needs_review = True
            messages.append({"role": "tool", "tool_name": name,
                             "content": json.dumps(output, default=str)})

    result.answer = "Stopped: step or cost limit reached before an answer."
    result.status, result.needs_review = "stopped", True
