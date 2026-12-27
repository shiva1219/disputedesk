"""Team-lead decisions on paused tool calls, then resume the loop.

Only a lead of the same tenant can decide, and each request is decided once.
The tool runs with the arguments saved in the approvals row.
"""

from psycopg.types.json import Jsonb

from api.agent import loop


def require_lead(role):
    if role != "lead":
        raise PermissionError("only a team lead can see or decide approvals")


def pending(tenant, role):
    require_lead(role)
    with loop.db() as conn:
        return conn.execute(
            "SELECT a.id, a.tool, a.args, a.requested_by, a.created_at "
            "FROM approvals a JOIN conversations c ON c.id = a.conversation_id "
            "WHERE c.tenant = %s AND a.status = 'pending' ORDER BY a.id",
            (tenant,),
        ).fetchall()


def audit(conn, event, tenant, user, conversation_id, detail):
    conn.execute(
        "INSERT INTO audit_log (event, tenant, user_name, conversation_id, detail) "
        "VALUES (%s, %s, %s, %s, %s)",
        (event, tenant, user, conversation_id, Jsonb(detail)),
    )


def claim(approval_id, approve, tenant, user, note):
    """Record the decision and audit it, in one transaction."""
    decision = "approved" if approve else "rejected"
    with loop.db() as conn:
        # "status = 'pending'" makes a second decision match no row.
        row = conn.execute(
            "UPDATE approvals a SET status = %s, decided_by = %s, decided_at = now() "
            "FROM conversations c WHERE a.id = %s AND a.status = 'pending' "
            "AND c.id = a.conversation_id AND c.tenant = %s AND c.status = 'waiting_approval' "
            "RETURNING a.tool, a.args, c.id AS conversation_id, c.user_name, c.role, c.state",
            (decision, user, approval_id, tenant),
        ).fetchone()
        if row is None:
            raise LookupError(f"no pending approval #{approval_id}")
        conn.execute("UPDATE conversations SET status = 'active', updated_at = now() "
                     "WHERE id = %s", (row["conversation_id"],))
        audit(conn, f"approval_{decision}", tenant, user, row["conversation_id"],
              {"approval_id": approval_id, "tool": row["tool"], "args": row["args"],
               "note": note})
    return row


async def decide(approval_id, approve, tenant, user, role, note=""):
    require_lead(role)
    row = claim(approval_id, approve, tenant, user, note)
    state, name = row["state"], row["tool"]
    result = loop.Result(**state["result"])
    result.status, result.answer, result.approval_id = "done", "", None
    # The paused tool is already in tools_used; keep it in this request's part.
    result.earlier = {"input_tokens": result.input_tokens, "cost_usd": result.cost_usd,
                      "output_tokens": result.output_tokens,
                      "tools_used": len(result.tools_used) - 1}
    messages, calls = state["messages"], state["calls"]
    requester, requester_role = row["user_name"], row["role"]

    async with loop.tool_server(result) as mcp:
        stopped = False
        if approve:
            try:
                loop.check_request(name, row["args"], tenant)  # facts may have changed
                output = await loop.run_tool(name, row["args"], tenant, requester_role, mcp,
                                             approved=True)
                event = "tool_executed"
            except loop.OtherTenant as error:
                loop.stop_for_security(result, tenant, requester, error, name)
                stopped = True
            except Exception as error:
                output = loop.tool_failed(result, name, error)
                event = "tool_failed"
            if not stopped:
                with loop.db() as conn:
                    audit(conn, event, tenant, user, row["conversation_id"],
                          {"approval_id": approval_id, "tool": name, "result": output})
        else:
            output = {"status": "rejected by the team lead. Nothing was changed. "
                                "Do not ask again.", "note": note}

        if not stopped:
            loop.add_tool_message(result, messages, name, output)
            stopped = await loop.run_calls(result, messages, calls[1:], tenant, requester,
                                           requester_role, mcp)
        if not stopped:
            await loop.steps(result, messages, tenant, requester, requester_role, mcp)

    if result.status != "waiting_approval":  # pause() already saved that case
        with loop.db() as conn:
            loop.save(conn, result, messages)
    return result
