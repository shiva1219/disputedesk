"""The one place that talks to the chat model, and the one place cost is worked out.

Try it: .venv/bin/python api/models/interface.py "your prompt"
"""

import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

ATTEMPTS = 2  # first try plus one retry, per model


class ModelUnavailable(Exception):
    """Neither the main model nor the fallback answered."""


@dataclass
class Reply:
    content: str
    tool_calls: list  # as Ollama returns them: [{"function": {"name", "arguments"}}]
    model: str  # the model that answered, so a fallback is visible
    input_tokens: int
    output_tokens: int
    cost_usd: float  # estimate from the price table in .env
    latency_ms: int  # includes retries and fallback


def estimate_cost(input_tokens, output_tokens):
    return (
        input_tokens * float(os.environ["PRICE_INPUT_PER_1M"])
        + output_tokens * float(os.environ["PRICE_OUTPUT_PER_1M"])
    ) / 1_000_000


def chat(messages, tools=None, model=None, json_reply=False):
    """Send messages (and optional tool definitions) to the model.

    Tries LLM_MODEL twice, then FALLBACK_MODEL twice, then raises
    ModelUnavailable. A given model is used alone, with no fallback.
    """
    started = time.monotonic()
    timeout = float(os.environ.get("TIMEOUT_SECONDS", 120))
    errors = []

    models = (model,) if model else (os.environ["LLM_MODEL"], os.environ["FALLBACK_MODEL"])
    for model in models:
        # Set the context size: a small default cuts long prompts silently.
        body = {"model": model, "messages": messages, "stream": False,
                "options": {"num_ctx": int(os.environ.get("NUM_CTX", 8192))}}
        if tools:
            body["tools"] = tools
        if json_reply:
            body["format"] = "json"

        for _ in range(ATTEMPTS):
            try:
                response = httpx.post(
                    os.environ["OLLAMA_URL"] + "/api/chat", json=body, timeout=timeout
                )
                response.raise_for_status()
                data = response.json()
                message = data["message"]
            except (httpx.HTTPError, ValueError, KeyError) as error:
                errors.append(f"{model}: {type(error).__name__}: {error}")
                continue

            input_tokens = data.get("prompt_eval_count", 0)
            output_tokens = data.get("eval_count", 0)
            return Reply(
                content=message.get("content", ""),
                tool_calls=message.get("tool_calls", []),
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=estimate_cost(input_tokens, output_tokens),
                latency_ms=round((time.monotonic() - started) * 1000),
            )

    raise ModelUnavailable("copilot unavailable\n" + "\n".join(errors))


if __name__ == "__main__":
    prompt = " ".join(sys.argv[1:]) or "In one sentence, what is a chargeback?"
    reply = chat([{"role": "user", "content": prompt}])
    print(reply.content)
    print(
        f"\nmodel={reply.model}  input_tokens={reply.input_tokens}"
        f"  output_tokens={reply.output_tokens}"
        f"  est_cost=${reply.cost_usd:.8f}  latency={reply.latency_ms}ms"
    )
