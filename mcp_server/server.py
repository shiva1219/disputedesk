"""DisputeOps MCP server (stdio). Read-only tools for the agent core.

The agent core starts this as a subprocess. It passes tenant itself; the model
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

server = MCPServer("DisputeOps", log_level="WARNING")


def query(sql, params):
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                         row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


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


if __name__ == "__main__":
    server.run("stdio")
