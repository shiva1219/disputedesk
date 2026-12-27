"""Try the agent: .venv/bin/python -m api.agent.cli "investigate ticket T-1001" """

import asyncio
import sys

from api.agent.loop import run


def main():
    question = " ".join(sys.argv[1:]) or "investigate ticket T-1001"
    result = asyncio.run(run(question, tenant="bank_a", user="cli", role="agent"))
    print(f"Question: {question}\n\n{result.answer}\n")
    print(f"status={result.status}  needs_review={result.needs_review}"
          f"  security_event={result.security_event}")
    print(f"tools={result.tools_used}  steps={result.steps}")
    print(f"tokens in/out={result.input_tokens}/{result.output_tokens}"
          f"  largest_prompt={result.max_prompt_tokens}"
          f"  est_cost=${result.cost_usd:.8f}  latency={result.latency_ms}ms")
    for error in result.tool_errors:
        print(f"tool error: {error}")


if __name__ == "__main__":
    main()
