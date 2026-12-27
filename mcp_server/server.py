"""DisputeOps MCP server (stdio). Tools for the agent core.

open_dispute_case and escalate change data. The agent core calls them only after
a team lead approved. The agent core starts this as a subprocess. It passes tenant itself; the model
never sees that argument. Card lookups return the card's tenant so the agent
core can stop the task if the card belongs to another bank.
"""

import os
from datetime import date, timedelta
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from psycopg.rows import dict_row

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

MAX_ROWS = 40
REPORT_DAYS = 60  # Reg E: days from the statement to report

server = MCPServer("DisputeOps", log_level="WARNING")


def query(sql, params):
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                         row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


def report_window(statement_date, today):
    """The 60-day deadline, worked out here so the model does no date math."""
    if statement_date is None:
        return {"report_by": None,
                "report_window": "open (not on a statement yet, so no deadline has passed)"}
    report_by = statement_date + timedelta(days=REPORT_DAYS)
    return {"report_by": report_by.isoformat(),
            "report_window": "open" if today <= report_by else "closed"}


def find_card(card_id):
    rows = query("SELECT id, tenant, bank, last4, status FROM cards WHERE id = %s",
                 (card_id,))
    if not rows:
        raise ToolError(f"no card {card_id}")
    return rows[0]


@server.tool()
def get_card_status(card_id: str, tenant: str) -> dict:
    """Card status (active, frozen, closed)."""
    return {"card": find_card(card_id)}


@server.tool()
def get_transactions(card_id: str, days: int, tenant: str) -> dict:
    """Newest transactions on a card from the last `days` days."""
    card = find_card(card_id)
    if card["tenant"] != tenant:
        # Send back the card only, so the agent core can see whose it is.
        return {"card": card, "transactions": []}
    rows = query(
        "SELECT id, tenant, posted_at, merchant, amount, currency, statement_date "
        "FROM transactions WHERE card_id = %s AND posted_at >= %s "
        "ORDER BY posted_at DESC LIMIT %s",
        (card_id, date.today() - timedelta(days=days), MAX_ROWS + 1),
    )
    for row in rows:
        row["posted_at"] = row["posted_at"].date().isoformat()
        row["amount"] = str(row["amount"])
        row.update(report_window(row["statement_date"], date.today()))
        row["statement_date"] = row["statement_date"] and row["statement_date"].isoformat()
    return {"card": card, "transactions": rows[:MAX_ROWS],
            "more_not_shown": len(rows) > MAX_ROWS}


@server.tool()
def draft_customer_reply(ticket_id: str, body: str, tenant: str) -> dict:
    """Mark a reply as a draft for the human agent. Nothing is sent or saved."""
    if not query("SELECT 1 FROM cases WHERE id = %s AND tenant = %s",
                 (ticket_id, tenant)):
        raise ToolError(f"no ticket {ticket_id}")
    return {"status": "DRAFT - not sent", "ticket_id": ticket_id, "body": body}


def find_open_ticket(conn, ticket_id, tenant):
    """Lock the ticket row, so two approvals cannot act on it at once."""
    ticket = conn.execute(
        "SELECT c.id, c.status, c.customer_id, c.card_id FROM cases c "
        "JOIN cards k ON k.id = c.card_id AND k.tenant = c.tenant "
        "WHERE c.id = %s AND c.tenant = %s AND c.kind = 'ticket' FOR UPDATE OF c",
        (ticket_id, tenant),
    ).fetchone()
    if ticket is None:
        raise ToolError(f"no ticket {ticket_id}")
    if ticket["status"] == "closed":
        raise ToolError(f"ticket {ticket_id} is closed")
    return ticket


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                           row_factory=dict_row)


@server.tool()
def open_dispute_case(ticket_id: str, transaction_id: str, reason: str, tenant: str) -> dict:
    """Open a dispute case for one transaction on the ticket's card."""
    with connect() as conn:
        ticket = find_open_ticket(conn, ticket_id, tenant)
        if not conn.execute(
                "SELECT 1 FROM transactions WHERE id = %s AND card_id = %s AND tenant = %s",
                (transaction_id, ticket["card_id"], tenant)).fetchone():
            raise ToolError(f"no transaction {transaction_id} on the card of {ticket_id}")
        case_id = f"D-{transaction_id}"
        created = conn.execute(
            "INSERT INTO cases (id, tenant, customer_id, card_id, transaction_id, kind, "
            "description) VALUES (%s, %s, %s, %s, %s, 'dispute', %s) "
            "ON CONFLICT (id) DO NOTHING RETURNING id",
            (case_id, tenant, ticket["customer_id"], ticket["card_id"], transaction_id, reason),
        ).fetchone()
        if created is None:
            raise ToolError(f"a dispute case for {transaction_id} already exists")
    return {"status": "dispute case opened", "case_id": case_id, "ticket_id": ticket_id}


@server.tool()
def escalate(ticket_id: str, reason: str, tenant: str) -> dict:
    """Mark a ticket as escalated."""
    with connect() as conn:
        if find_open_ticket(conn, ticket_id, tenant)["status"] == "escalated":
            raise ToolError(f"ticket {ticket_id} is already escalated")
        conn.execute("UPDATE cases SET status = 'escalated' WHERE id = %s AND tenant = %s",
                     (ticket_id, tenant))
    return {"status": "ticket escalated", "ticket_id": ticket_id, "reason": reason}


if __name__ == "__main__":
    server.run("stdio")
