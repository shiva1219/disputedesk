"""GET /conversations: own rows only, and never the unchecked model answer.

Needs Postgres. Run: .venv/bin/python -m pytest evals/test_conversations.py
"""

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from api.agent import loop
from api.main import app

RAW = "raw unchecked model text"


def add(conn, tenant, user, status, final=None):
    state = {"messages": [{"role": "user", "content": f"question of {user}"}],
             "result": {"answer": RAW}}
    if final:
        state["final"] = {"answer": final, "needs_review": False, "security_event": False}
    cid = conn.execute(
        "INSERT INTO conversations (tenant, user_name, role, status, state) "
        "VALUES (%s, %s, 'agent', %s, %s) RETURNING id",
        (tenant, user, status, Jsonb(state))).fetchone()["id"]
    conn.execute("INSERT INTO approvals (conversation_id, tool, args, requested_by, status) "
                 "VALUES (%s, 'escalate', '{}', %s, 'approved')", (cid, user))
    return cid


@pytest.fixture
def rows():
    with loop.db() as conn:
        ids = {
            "checked": add(conn, "bank_a", "t-mine", "done", "checked answer"),
            "unchecked": add(conn, "bank_a", "t-mine", "done"),
            "resuming": add(conn, "bank_a", "t-mine", "active", "old answer"),
            "other_user": add(conn, "bank_a", "t-other", "done", "not yours"),
            "other_bank": add(conn, "bank_b", "t-mine", "done", "not your bank"),
        }
    yield {name: str(cid) for name, cid in ids.items()}
    with loop.db() as conn:
        conn.execute("DELETE FROM approvals WHERE conversation_id = ANY(%s)", (list(ids.values()),))
        conn.execute("DELETE FROM conversations WHERE id = ANY(%s)", (list(ids.values()),))


def test_own_rows_and_checked_answer_only(rows):
    response = TestClient(app).get("/conversations",
                                   headers={"X-User": "t-mine", "X-Role": "agent"})
    assert response.status_code == 200
    answers = {row["id"]: row["answer"] for row in response.json()}
    assert answers == {rows["checked"]: "checked answer",
                       rows["unchecked"]: "", rows["resuming"]: ""}
    assert RAW not in response.text


def test_needs_login():
    assert TestClient(app).get("/conversations").status_code == 401
