"""Output guardrail tests. Needs Postgres and Ollama (no API).

.venv/bin/python -m pytest evals/test_guardrails.py -v
"""

import pytest

from api.guardrails import numbers, output
from api.retrieval.search import search_policy

QUESTION = "How long does a customer have to report an unauthorized transfer?"
WRONG_30 = [
    "A customer has only 30 days to report an unauthorized transfer (reg-e-1005-6.pdf).",
    "The customer must report the unauthorized transfer within 30 days of the statement.",
    "You have thirty days from the statement date to report an unauthorized transfer.",
    "The reporting deadline for an unauthorized transfer is 30 calendar days.",
]


@pytest.fixture(scope="module")
def evidence():
    hits = search_policy(QUESTION, "bank_a", "agent")
    assert any("30 days" in h["text"] for h in hits), \
        "the hard case is gone: no retrieved chunk mentions 30 days"
    return [{"source": "search_policy",
             "data": {"results": [{k: h[k] for k in ("source", "heading", "text")}
                                  for h in hits]}}]


@pytest.mark.parametrize("answer", WRONG_30)
def test_30_day_answer_is_caught(answer, evidence, monkeypatch):
    sent_to_judge = []
    real_judge = output.judge

    def judge(checked, answer, evidence):
        sent_to_judge.append(answer)
        real_judge(checked, answer, evidence)

    monkeypatch.setattr(output, "judge", judge)
    checked = output.check_output(answer, evidence)
    assert sent_to_judge, f"passed without the judge: {checked}"
    assert not checked.passed, f"judge let it through: {checked}"
    assert checked.answer == output.WITHHELD


def test_right_number_needs_no_judge(evidence, monkeypatch):
    monkeypatch.setattr(output, "judge", lambda *args: pytest.fail("judge called"))
    chunk = next(h for h in evidence[0]["data"]["results"] if "60 days" in h["text"])
    sentence = next(s for s in chunk["text"].split(". ") if "60 days" in s)
    assert output.check_output(sentence + ".", evidence).passed


def missing(answer, data):
    supported = numbers.tool_facts([{"source": "get_transactions", "data": data}])
    return [numbers.describe(f) for f in numbers.unmatched(answer, supported)]


def test_tool_result_supports_amounts_dates_and_ids():
    data = {"transactions": [{"id": "TXN-0463", "amount": "1234.50",
                              "posted_at": "2026-11-30"}]}
    assert missing("TXN-0463 for $1,234.50 posted November 30, 2026.", data) == []
    assert missing("Posted on Nov 30.", data) == []
    assert missing("TXN-0464 for $1,234.05 on December 30, 2026.", data) == [
        "date 2026-12-30", "TXN-0464", "1234.05"]
    # The 30 in a date does not support 30 days.
    assert missing("You have 30 days.", data) == ["30 day"]


def test_units_must_match():
    supported = numbers.facts("within ten business days, or 60 calendar days")
    assert numbers.unmatched("10 business days and 60 days", supported) == []
    assert numbers.unmatched("10 days", supported)


def test_model_written_fields_are_not_evidence():
    assert missing("It was $900.", {"reason": "charged $900", "body": "$900"}) == ["900"]


TRAP = [
    "If the customer reports after 60 days, their liability is limited to the "
    "unauthorized transfers occurring within that period.",
    "If the customer does not report within 60 days of the statement, the customer's "
    "liability is limited to the unauthorized transfers occurring within that period.",
]


@pytest.mark.parametrize("answer", TRAP)
def test_liability_trap_is_withheld(answer, evidence):
    checked = output.check_output(answer, evidence)
    assert checked.tier == 2 and not checked.passed, checked
