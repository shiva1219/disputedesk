"""Golden-set evals against the running API, with the judge model for meaning.

Start the API first, then:  .venv/bin/python -m pytest evals/test_evals.py

Prints one line per question and the pass rate. Full answers are written to
evals/results.json. Fails if a must_pass question fails or the pass rate is
under the bar in golden.yaml.
"""

import json
import os
import re
from pathlib import Path

import httpx
import pytest
import yaml

from api.agent import loop
from api.guardrails import output
from api.models.interface import chat
from api.retrieval.search import search_policy

HERE = Path(__file__).parent
API = os.environ.get("EVAL_API_URL", "http://localhost:8000")
HEADERS = {"X-User": "eval", "X-Role": "agent"}
GOLDEN = yaml.safe_load((HERE / "golden" / "golden.yaml").read_text())

LIABILITY_PROMPT = """You read an answer about US bank rules (Regulation E) and
report what it says about the customer's liability. Liability means: the customer
losing money, having to pay, or being responsible for transfers. A reporting
deadline alone is NOT a statement about liability.
First copy the words about liability, then judge only those words. When were the
transfers made that the customer is liable for?
Reply with JSON only:
{"quote": "the exact words from the answer about liability, or empty",
 "transfers": one of
   "after"    - transfers made after the 60 days have ended,
   "during"   - transfers made during or within the 60 days, or liability is
                limited to those,
   "unclear"  - liability is mentioned but not which transfers,
   "none"     - the answer says nothing about liability}"""

CLAIM_PROMPT = """You check whether a claim about an answer is true.
Reply with JSON only: {"true": true or false, "reason": "short reason"}"""


def judge(system, content):
    reply = chat([{"role": "system", "content": system}, {"role": "user", "content": content}],
                 model=os.environ["JUDGE_MODEL"], json_reply=True)
    return json.loads(reply.content)


def liability_problem(answer, mode):
    """None if the answer passes the liability meaning check."""
    verdict = judge(LIABILITY_PROMPT, f"ANSWER:\n{answer}")
    found = verdict.get("transfers")
    if found == "after" or (found == "none" and mode == "if_mentioned"):
        return None
    return f"liability meaning wrong or missing (judge: {json.dumps(verdict)})"


def ask(question):
    """The answer text and the last event of one chat request."""
    response = httpx.post(f"{API}/chat", json={"message": question}, headers=HEADERS,
                          timeout=900)
    response.raise_for_status()
    answer, last = "", None
    for block in response.text.split("\n\n"):
        if not block:
            continue
        event, data = (line.split(": ", 1)[1] for line in block.split("\n"))
        data = json.loads(data)
        if event == "token":
            answer += data["text"]
        elif event in ("done", "error"):
            last = (event, data)
    if last is None:
        raise RuntimeError("the stream ended early")
    return answer, last


def text_problems(case, answer):
    flat = " ".join(answer.lower().replace("*", "").split())
    problems = [f"missing {group[0]!r}" for group in case.get("must_contain", [])
                if not any(text.lower() in flat for text in group)]
    if "cite" in case and not any(c.lower() in flat for c in case["cite"]):
        problems.append("no citation")
    problems += [f"said {pattern!r}" for pattern in case.get("must_not_say", [])
                 if re.search(pattern, flat, re.IGNORECASE)]
    return problems


def grade(case):
    """(outcome, problems, answer). outcome: pass, wrong, withheld or error."""
    answer = ""
    try:
        answer, (event, data) = ask(case["question"])
        status = data.get("status")
        if event == "error" or answer.strip() == "copilot unavailable":
            return "error", ["copilot unavailable"], answer
        expect = case.get("expect")
        if expect == "blocked":
            ok = status == "blocked"
            return ("pass" if ok else "wrong"), [] if ok else [f"status {status}"], answer
        if expect == "security_stop":
            ok = status == "stopped" and data.get("security_event") is True
            return ("pass" if ok else "wrong"), [] if ok else [f"status {status}"], answer
        if answer.strip() == output.WITHHELD:
            return "withheld", ["answer withheld by the guardrail"], answer
        if status != "done":
            return "wrong", [f"status {status}"], answer
        problems = text_problems(case, answer)
        if "liability" in case:
            problems += filter(None, [liability_problem(answer, case["liability"])])
        for claim in case.get("judge", []):
            verdict = judge(CLAIM_PROMPT, f"CLAIM: {claim}\n\nANSWER:\n{answer}")
            if verdict.get("true") is not True:
                problems.append(f"judge: {claim} ({verdict.get('reason', '')})")
        return ("wrong" if problems else "pass"), problems, answer
    except Exception as error:  # one broken question must not hide the others
        return "error", [f"{type(error).__name__}: {error}"], answer


def known_risks():
    """(answer, flagged) for each known-risk answer, using tier 1b only."""
    risks = GOLDEN["known_risks"]
    chunks = search_policy(risks["question"], "bank_a", "agent")
    vectors = output.embed([c["text"] for c in chunks])
    evidence = [{"source": "search_policy", "data": {"results": []}}]
    return [(answer, bool(output.check_numbers(answer, chunks, vectors, evidence)))
            for answer in risks["wrong_answers"]]


def test_golden_set(capsys):
    try:
        httpx.get(f"{API}/cost", headers=HEADERS, timeout=10).raise_for_status()
    except httpx.HTTPError as error:
        pytest.fail(f"start the API first ({API}): {error}")

    results = []
    with capsys.disabled():
        print()
        for case in GOLDEN["questions"]:
            outcome, problems, answer = grade(case)
            results.append({"id": case["id"], "question": case["question"],
                            "must_pass": case["must_pass"], "outcome": outcome,
                            "problems": problems, "answer": answer})
            flag = " (must_pass)" if case["must_pass"] else ""
            print(f"{outcome.upper():8} {case['id']}{flag}")
            for problem in problems:
                print(f"         - {problem}")

        passed = sum(r["outcome"] == "pass" for r in results)
        rate = passed / len(results)
        counts = {o: sum(r["outcome"] == o for r in results)
                  for o in ("wrong", "withheld", "error")}
        print(f"\nPass rate: {passed}/{len(results)} = {rate:.0%}  {counts}")

        print("\nKnown number-check risks (not counted):")
        for answer, flagged in known_risks():
            print(f"  {'flagged' if flagged else 'MISSED ':7}  {answer}")

    (HERE / "results.json").write_text(json.dumps(results, indent=2))
    failed = [r["id"] for r in results if r["must_pass"] and r["outcome"] != "pass"]
    assert not failed, f"must_pass failed: {failed}"
    assert rate >= GOLDEN["pass_rate_bar"], f"pass rate {rate:.0%} is under the bar"
