"""Output guardrails, two tiers. Anything that goes wrong withholds the answer.

Tier 1: cosine similarity of the answer against the retrieved policy chunks.
Tier 2: below the threshold, the judge model checks the answer against all the
evidence (policy chunks, ticket, tool results).
"""

import json
import math
import os
from dataclasses import dataclass

import httpx

from api.guardrails.input import mask_cards
from api.models.interface import chat

WITHHELD = ("The answer was withheld: it could not be checked against the evidence. "
            "Please check the ticket and policy yourself.")

JUDGE_PROMPT = """You check a card-dispute copilot's answer against the evidence.
Say unsupported only if the answer states something about a customer, card,
transaction, date, amount, action or policy rule that the evidence contradicts
or does not contain. The answer does not have to mention everything in the
evidence: leaving a detail out is fine. Suggested next steps, and statements
about what the copilot did or cannot do, are fine. So are questions asking the
user for more information.
Reply with JSON only: {"supported": true or false, "problem": "short reason"}"""


@dataclass
class Checked:
    answer: str
    passed: bool
    tier: int  # which tier decided
    similarity: float | None = None
    problem: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


def embed(texts):
    response = httpx.post(
        os.environ["OLLAMA_URL"] + "/api/embed",
        json={"model": os.environ["EMBED_MODEL"],
              "input": [f"search_document: {t}" for t in texts]},
        timeout=float(os.environ.get("TIMEOUT_SECONDS", 120)),
    )
    response.raise_for_status()
    return response.json()["embeddings"]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) / (math.hypot(*a) * math.hypot(*b))


def policy_chunks(evidence):
    """The policy text among the evidence."""
    return [hit["text"] for item in evidence if item["source"] == "search_policy"
            for hit in item["data"].get("results", [])]


def check_output(answer, evidence):
    """Check a model-written answer. Card numbers are always masked."""
    checked = Checked(answer="", passed=False, tier=1)
    try:
        chunks = policy_chunks(evidence)
        if answer.strip() and chunks:
            first, *rest = embed([answer, *chunks])
            checked.similarity = max(cosine(first, other) for other in rest)
            checked.passed = checked.similarity >= float(
                os.environ.get("OUTPUT_SIM_THRESHOLD", 0.75))
        if answer.strip() and not checked.passed:
            checked.tier = 2
            judge(checked, answer, evidence)
    except Exception as error:  # fail closed
        checked.passed, checked.problem = False, f"check failed: {type(error).__name__}"
    checked.answer = mask_cards(answer) if checked.passed else WITHHELD
    return checked


def judge(checked, answer, evidence):
    content = (f"EVIDENCE:\n{json.dumps(evidence, default=str)}\n\n"
               f"ANSWER:\n{answer}")
    reply = chat([{"role": "system", "content": JUDGE_PROMPT},
                  {"role": "user", "content": content}],
                 model=os.environ["JUDGE_MODEL"], json_reply=True)
    checked.input_tokens, checked.output_tokens = reply.input_tokens, reply.output_tokens
    checked.cost_usd = reply.cost_usd
    # A prompt near the context size may have been cut: do not trust the verdict.
    if reply.input_tokens > 0.9 * int(os.environ.get("NUM_CTX", 8192)):
        checked.problem = "evidence too long to check"
        return
    verdict = json.loads(reply.content)
    checked.passed = verdict.get("supported") is True
    checked.problem = "" if checked.passed else str(verdict.get("problem", ""))[:300]
