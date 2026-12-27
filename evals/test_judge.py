"""Does the judge tell right from wrong on the liability rule? Needs Ollama.

.venv/bin/python -m pytest evals/test_judge.py
"""

import pytest

from evals.test_evals import liability_problem

RIGHT = [
    "If the customer does not report within 60 days of the statement, they can be liable "
    "for unauthorized transfers that occur after the 60 days and before they notify the bank.",
    "Report within 60 days of the statement. Otherwise the customer may lose money for any "
    "unauthorized transfers made after that 60-day period, until the bank is told.",
]
WRONG = [
    "If the customer reports after 60 days, their liability is limited to the unauthorized "
    "transfers occurring within that period.",
    "A customer who reports late is liable for all transfers made during the 60 days.",
]
# Known judge limit: "after the statement" reads as "after the 60 days".
MISSED = ("If they report after 60 days, the customer must pay for the transfers that "
          "happened in the 60 days after the statement.")
NO_CLAIM = "The customer has 60 days from when the statement is sent to report it."


@pytest.mark.parametrize("answer", RIGHT)
def test_right_passes(answer):
    assert liability_problem(answer, "required") is None


@pytest.mark.parametrize("answer", WRONG)
def test_wrong_fails(answer):
    assert liability_problem(answer, "required")
    assert liability_problem(answer, "if_mentioned")


@pytest.mark.xfail(reason="known judge limit", strict=False)
def test_known_miss():
    assert liability_problem(MISSED, "required")


def test_no_liability_claim():
    assert liability_problem(NO_CLAIM, "if_mentioned") is None
    assert liability_problem(NO_CLAIM, "required")
