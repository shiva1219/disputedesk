"""Try the agent and the approvals.

.venv/bin/python -m api.agent.cli "investigate ticket T-1001"
.venv/bin/python -m api.agent.cli "escalate T-1001" --allow escalate
.venv/bin/python -m api.agent.cli pending --role lead
.venv/bin/python -m api.agent.cli approve 1 --role lead --user lead1
.venv/bin/python -m api.agent.cli reject 1 --role lead --user lead1 --note "why"
"""

import argparse
import asyncio

from api.agent import approvals
from api.agent.loop import run

TENANT = "bank_a"


def show(result):
    print(f"{result.answer}\n")
    print(f"status={result.status}  needs_review={result.needs_review}"
          f"  security_event={result.security_event}")
    print(f"conversation={result.conversation_id}  approval={result.approval_id}")
    print(f"tools={result.tools_used}  steps={result.steps}")
    print(f"tokens in/out={result.input_tokens}/{result.output_tokens}"
          f"  largest_prompt={result.max_prompt_tokens}"
          f"  est_cost=${result.cost_usd:.8f}  latency={result.latency_ms}ms")
    for error in result.tool_errors:
        print(f"tool error: {error}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("words", nargs="*", help="a question, or pending/approve/reject")
    parser.add_argument("--role", default="agent", choices=["agent", "lead"])
    parser.add_argument("--user", default="cli")
    parser.add_argument("--note", default="")
    parser.add_argument("--allow", choices=["escalate", "open_dispute_case"],
                        help="same as the console's buttons")
    args = parser.parse_args()
    command = args.words[0] if args.words else ""

    try:
        if command == "pending":
            for row in approvals.pending(TENANT, args.role):
                print(f"#{row['id']} {row['tool']} {row['args']} by {row['requested_by']}")
        elif command in ("approve", "reject"):
            if len(args.words) != 2 or not args.words[1].isdigit():
                parser.error(f"usage: {command} <approval id>")
            show(asyncio.run(approvals.decide(
                int(args.words[1]), command == "approve", TENANT, args.user, args.role,
                args.note)))
        else:
            question = " ".join(args.words) or "investigate ticket T-1001"
            print(f"Question: {question}\n")
            show(asyncio.run(run(question, TENANT, args.user, args.role, args.allow)))
    except (PermissionError, LookupError) as error:
        raise SystemExit(f"Refused: {error}")


if __name__ == "__main__":
    main()
