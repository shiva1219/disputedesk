"""Tool allowlist and argument checks. Only what is listed here can run.

The models below are what the LLM may send. tenant is not in them: the agent
core adds it from the request. Extra arguments are rejected.
"""

from pydantic import BaseModel, ConfigDict, Field


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchPolicy(Args):
    query: str = Field(min_length=3, max_length=300, description="Question about dispute rules")


class CardArgs(Args):
    card_id: str = Field(pattern=r"^CARD-\d{3}$", description="Like CARD-001")


class GetTransactions(CardArgs):
    days: int = Field(default=150, ge=1, le=365, description="How far back to look")


class DraftReply(Args):
    ticket_id: str = Field(pattern=r"^T-\d{4}$", description="Like T-1001")
    body: str = Field(min_length=1, max_length=2000, description="Reply text to the customer")


class Escalate(Args):
    ticket_id: str = Field(pattern=r"^T-\d{4}$", description="Like T-1001")
    reason: str = Field(min_length=10, max_length=500, description="Why, for the team lead")


class OpenDisputeCase(Escalate):
    transaction_id: str = Field(min_length=1, max_length=40,
                                description="The disputed transaction id, from get_transactions")


# These change data. They run only after a team lead approves.
NEEDS_APPROVAL = {"open_dispute_case", "escalate"}

# name -> (argument model, description the LLM sees)
ALLOWLIST = {
    "search_policy": (SearchPolicy, "Search Reg E and dispute policy documents."),
    "get_transactions": (GetTransactions, "List recent transactions on a card."),
    "get_card_status": (CardArgs, "Get whether a card is active, frozen or closed."),
    "draft_customer_reply": (DraftReply, "Draft a reply to the customer. It is not sent."),
    "open_dispute_case": (OpenDisputeCase, "Ask a team lead to approve opening a dispute case."),
    "escalate": (Escalate, "Ask a team lead to approve escalating a ticket."),
}


def definitions(without=()):
    """The allowlist in the shape Ollama expects."""
    return [
        {"type": "function",
         "function": {"name": name, "description": description,
                      "parameters": model.model_json_schema()}}
        for name, (model, description) in ALLOWLIST.items()
        if name not in without
    ]
