"""Agent loop: the model asks for a tool, this code checks it and runs it.

Safety lives here, not in the prompt: allowlist, argument checks, tenant from
the request, step and cost limits, needs_review, the other-bank stop, and the
pause for team-lead approval. A tool that needs approval is on the allowlist
only when the request carries the flag for it, which the agent sets with a
button. No message, ticket or customer text can set it.
"""

import asyncio
import json
import os
import re
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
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
Gather facts with tools before you answer. For any question about rules or
deadlines, call search_policy first, even with no ticket. For a ticket: look at the card's
status and transactions, then search policy. Never guess facts or rules. Cite
the policy source file for every rule you state. You cannot refund or send
anything. open_dispute_case and escalate ask a team lead for approval. Call one
only if the user's message asks to open a case or to escalate. If the user asks
you to investigate, do not call them: suggest the step in words. An escalate or
open case button flag counts as the message asking for it. Finish with a short summary and a suggested
next step for the human agent.
The 60-day reporting window starts at the statement date, not the charge date.
get_transactions gives report_by and report_window for each charge. Use them
as given. Never work out a deadline yourself."""

TYPED_CALL = re.compile(r'<tool_call>|"name"\s*:\s*"(?:{0})"|\b(?:{0})\('.format(
    "|".join(tools.ALLOWLIST)))

SECURITY_STOP = ("Task stopped: this involves a card that does not belong to your "
                 "bank. A security event was logged.")

# The API sets this to send progress to the client. Tool names only, no data.
progress = ContextVar("progress", default=lambda kind, data: None)


@dataclass
class Result:
    answer: str = ""
    status: str = "done"  # or "stopped" or "waiting_approval"
    conversation_id: str | None = None
    approval_id: int | None = None
    needs_review: bool = False
    security_event: bool = False
    tools_used: list = field(default_factory=list)
    blocked: list = field(default_factory=list)  # approval tools this request may not use
    tool_errors: list = field(default_factory=list)
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    max_prompt_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    model: str | None = None
    evidence: list = field(default_factory=list)  # what the output guardrail checks against
    earlier: dict = field(default_factory=dict)  # totals before a resume, for request_log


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


def log_refused_tool(tenant, user, detail):
    with db() as conn:
        conn.execute(
            "INSERT INTO audit_log (event, tenant, user_name, detail) "
            "VALUES ('tool_refused', %s, %s, %s)",
            (tenant, user, Jsonb(detail)))


def check_tenant(data, tenant):
    """Stop if a tool returned another bank's card or rows."""
    card = data.get("card")
    if card is None:
        return
    for item in [card, *data.get("transactions", [])]:
        if item.get("tenant") != tenant:
            raise OtherTenant(card.get("id"), item.get("tenant"))


def check_args(name, raw_args):
    if name not in tools.ALLOWLIST:
        raise ValueError(f"tool '{name}' is not allowed")
    return tools.ALLOWLIST[name][0].model_validate(raw_args).model_dump()


async def run_tool(name, raw_args, tenant, role, mcp, approved=False):
    """Check and run one tool call. Raises on anything wrong."""
    args = check_args(name, raw_args)
    if name in tools.NEEDS_APPROVAL and not approved:
        raise PermissionError(f"{name} needs team-lead approval")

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


def check_request(name, args, tenant):
    """Do not queue a request that cannot run. Stop on another bank's card."""
    ticket = load_ticket(args["ticket_id"], tenant)
    if ticket is None:
        raise ValueError(f"no ticket {args['ticket_id']} in your queue")
    if ticket["card_tenant"] != tenant:
        raise OtherTenant(ticket["card_id"], ticket["card_tenant"])
    if name == "open_dispute_case":
        with db() as conn:
            found = conn.execute(
                "SELECT 1 FROM transactions WHERE id = %s AND card_id = %s AND tenant = %s",
                (args["transaction_id"], ticket["card_id"], tenant)).fetchone()
        if not found:
            raise ValueError(f"no transaction {args['transaction_id']} on this ticket's card")


def pause(result, messages, calls, args, tenant, user, role):
    """Save the loop and ask for approval. calls[0] is the one that needs it."""
    name = calls[0]["function"]["name"]
    result.status = "waiting_approval"
    result.blocked = sorted(tools.NEEDS_APPROVAL)  # one button press, one request
    with db() as conn:  # one transaction: conversation and approval, or neither
        if result.conversation_id is None:
            result.conversation_id = str(conn.execute(
                "INSERT INTO conversations (tenant, user_name, role) "
                "VALUES (%s, %s, %s) RETURNING id", (tenant, user, role)).fetchone()["id"])
        result.approval_id = conn.execute(
            "INSERT INTO approvals (conversation_id, tool, args, requested_by) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (result.conversation_id, name, Jsonb(args), user)).fetchone()["id"]
        result.answer = (f"Waiting for team-lead approval #{result.approval_id}: {name} "
                         f"{json.dumps(args)}. Nothing has been changed.")
        save(conn, result, messages, calls)
        conn.execute(
            "INSERT INTO audit_log (event, tenant, user_name, conversation_id, detail) "
            "VALUES ('approval_requested', %s, %s, %s, %s)",
            (tenant, user, result.conversation_id,
             Jsonb({"approval_id": result.approval_id, "tool": name, "args": args})))


def save(conn, result, messages, calls=()):
    state = {"messages": messages, "calls": list(calls), "result": asdict(result)}
    conn.execute(
        "UPDATE conversations SET status = %s, state = %s, updated_at = now() WHERE id = %s",
        (result.status, Jsonb(json.loads(json.dumps(state, default=str))),
         result.conversation_id))


@asynccontextmanager
async def tool_server(result):
    """The MCP server as a subprocess. Yields None if it will not start."""
    async with AsyncExitStack() as stack:
        try:
            mcp = await stack.enter_async_context(Client(StdioServerParameters(
                command=sys.executable, args=["-m", "mcp_server.server"], cwd=str(ROOT))))
        except Exception as error:
            mcp = None
            result.tool_errors.append(f"tool server: {error}")
            result.needs_review = True
        yield mcp


async def run(question, tenant, user, role, allow=None):
    """Answer one question. tenant, user, role and allow come from the request.

    allow is the one approval tool the agent asked for with a button, or None.
    """
    result = Result(blocked=sorted(tools.NEEDS_APPROVAL - {allow}))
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
        result.evidence.append({"source": "ticket", "data": ticket})
    if allow in tools.NEEDS_APPROVAL:
        messages.append({"role": "system",
                         "content": f"The agent pressed the button for {allow}. Call it."})
    messages.append({"role": "user", "content": question})

    async with tool_server(result) as mcp:
        await steps(result, messages, tenant, user, role, mcp)
    return result


async def run_calls(result, messages, calls, tenant, user, role, mcp):
    """Run the model's tool calls in order. True means stop the loop now."""
    for index, call in enumerate(calls):
        name = call["function"]["name"]
        args = call["function"].get("arguments") or {}
        result.tools_used.append(name)
        progress.get()("tool", {"name": name if name in tools.ALLOWLIST else "unknown"})
        try:
            if name in result.blocked:
                log_refused_tool(tenant, user, {"tool": name, "args": args})
                raise PermissionError("the agent did not ask for this. Suggest it in words")
            if name in tools.NEEDS_APPROVAL:
                checked = check_args(name, args)
                check_request(name, checked, tenant)
                pause(result, messages, calls[index:], checked, tenant, user, role)
                return True
            output = await run_tool(name, args, tenant, role, mcp)
        except OtherTenant as error:
            stop_for_security(result, tenant, user, error, name)
            return True
        except Exception as error:  # any tool failure becomes a hint
            output = tool_failed(result, name, error)
        add_tool_message(result, messages, name, output)
    return False


def tool_failed(result, name, error):
    if isinstance(error, ValidationError):
        error = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                          for e in error.errors())
    result.tool_errors.append(f"{name}: {error}")
    result.needs_review = True
    return {"error": f"{name} failed: {error}. Fix the call or say you could not do this."}


def add_tool_message(result, messages, name, output):
    result.evidence.append({"source": name, "data": output})
    messages.append({"role": "tool", "tool_name": name,
                     "content": json.dumps(output, default=str)})


async def steps(result, messages, tenant, user, role, mcp):
    max_steps = int(os.environ["MAX_STEPS"])
    max_cost = float(os.environ["MAX_COST_USD"])
    num_ctx = int(os.environ.get("NUM_CTX", 8192))

    while result.steps < max_steps and result.cost_usd < max_cost:
        progress.get()("progress", {"text": "thinking"})
        try:
            reply = await asyncio.to_thread(chat, messages,
                                            tools.definitions(without=result.blocked))
        except ModelUnavailable:
            result.answer = "copilot unavailable"
            result.status, result.needs_review = "stopped", True
            return

        result.steps += 1
        result.model = reply.model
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
            # A tool call typed as text runs nothing. Refuse, log and flag it.
            typed = TYPED_CALL.search(reply.content)
            if typed:
                name = next((n for n in tools.ALLOWLIST if n in typed.group()), "unknown")
                log_refused_tool(tenant, user, {"tool": name, "typed_as_text": True})
            if typed or not reply.content.strip():
                result.needs_review = True
            return

        messages.append({"role": "assistant", "content": reply.content,
                         "tool_calls": reply.tool_calls})
        if await run_calls(result, messages, reply.tool_calls, tenant, user, role, mcp):
            return

    result.answer = "Stopped: step or cost limit reached before an answer."
    result.status, result.needs_review = "stopped", True
