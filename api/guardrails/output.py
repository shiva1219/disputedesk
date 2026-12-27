"""Output guardrails. Anything that goes wrong withholds the answer.

Tier 1: cosine similarity of the answer against the retrieved policy chunks.
Tier 1b: if tier 1 passes, every number, amount and date in the answer must be
in a tool result, the ticket, or one of the policy chunks closest to its
sentence. A liability wording check in plain code runs with it.
Tier 2: if any of these fails, the judge model checks the answer against all the
evidence (policy chunks, ticket, tool results).
"""

import json
import logging
import math
import os
import re
from dataclasses import dataclass, field

import httpx

from api.guardrails import numbers
from api.guardrails.input import mask_cards
from api.models.interface import chat

log = logging.getLogger("uvicorn.error")

WITHHELD = ("The answer was withheld: it could not be checked against the evidence. "
            "Please check the ticket and policy yourself.")

# A number is supported by the policy chunks closest to its sentence.
CLOSEST_CHUNKS = 3
# "Liable for transfers within that period" is wrong wording of the 60-day rule
# and carries only right numbers, so the number check cannot see it.
LIABILITY_TRAP = re.compile(
    r"\b(transfers?|transactions?)\s+(that\s+)?(occurr?(ing|ed|s)?|made|happen(ing|ed|s)?)\s+"
    r"(with ?in|during)\s+(that|the|this|those)\b[^.]{0,20}?\b(period|days|window)\b",
    re.IGNORECASE)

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
    unmatched: list = field(default_factory=list)  # tier 1b findings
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
    """The policy chunks among the evidence."""
    return [hit for item in evidence if item["source"] == "search_policy"
            for hit in item["data"].get("results", [])]


def check_numbers(answer, chunks, vectors, evidence):
    """Facts in the answer that the evidence does not contain (tier 1b).

    A chunk supports only the sentences it is among the closest to: the corpus
    has other rules with other numbers (30 days after account opening, for one),
    and those must not support a wrong reporting deadline. Titles of all retrieved chunks
    count, so citations are not flagged.
    """
    always = numbers.tool_facts(evidence)
    for chunk in chunks:
        always |= numbers.facts(f"{chunk.get('source', '')} {chunk.get('heading', '')}")
    sentences = numbers.sentences_with_facts(answer)
    missing = []
    for sentence, vector in zip(sentences, embed(sentences) if sentences else []):
        closest = sorted(range(len(chunks)), key=lambda i: cosine(vector, vectors[i]),
                         reverse=True)[:CLOSEST_CHUNKS]
        supported = always | numbers.facts(" ".join(chunks[i]["text"] for i in closest))
        found = [numbers.describe(f) for f in numbers.unmatched(sentence, supported)]
        if found:
            log.info("tier 1b: %s not in closest chunks %r; sentence: %r", found,
                     [chunks[i].get("heading", "") for i in closest], mask_cards(sentence))
        missing += found
    return missing


def check_output(answer, evidence):
    """Check a model-written answer. Card numbers are always masked."""
    checked = Checked(answer="", passed=False, tier=1)
    try:
        chunks = policy_chunks(evidence)
        if answer.strip() and chunks:
            first, *rest = embed([answer, *(c["text"] for c in chunks)])
            checked.similarity = max(cosine(first, other) for other in rest)
            checked.passed = checked.similarity >= float(
                os.environ.get("OUTPUT_SIM_THRESHOLD", 0.75))
        if checked.passed:
            checked.unmatched = check_numbers(answer, chunks, rest, evidence)
            checked.passed = not checked.unmatched
        if checked.passed and LIABILITY_TRAP.search(" ".join(answer.replace("*", "").split())):
            checked.passed, checked.problem = False, "liability wording"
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
