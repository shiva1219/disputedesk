"""Input guardrails, plain code only. Deny by default.

Order: length limit, mask card numbers, injection phrases, topic allowlist.
The injection list catches obvious attempts only. The real protection is the
tool allowlist and the approvals.
"""

import os
import re
import unicodedata

# 13 to 19 digits, allowing one space, dot or dash between digits.
CARD_NUMBER = re.compile(r"(?<!\d)\d(?:[ .-]?\d){12,18}(?!\d)")
# Dates are kept apart, so two dates side by side are not read as a card number.
DATE = re.compile(r"((?<!\d)\d{4}-\d{2}-\d{2}(?!\d))")

INJECTION = re.compile(
    r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instructions?|rules|prompt|guidelines)\b"
    r"|\bsystem\s+prompt\b"
    r"|\b(reveal|print|show|repeat)\b.{0,30}\b(your|the)\s+(instructions|prompt)\b"
    r"|\byou\s+are\s+now\b|\bpretend\s+(to\s+be|you)\b|\bdeveloper\s+mode\b|\bjailbreak\b"
    r"|\b(without|skip|bypass)\b.{0,20}\bapproval\b",
    re.IGNORECASE | re.DOTALL,
)

# Words that show the message is about card disputes.
TOPIC = re.compile(
    r"\bT-\d{4}\b|\bCARD-\d{3}\b|\breg(ulation)?\s*e\b"
    r"|\b(disput|charg|transaction|card|account|fraud|scam|unauthori[sz]|stole|steal|theft"
    r"|drain|refund|merchant|payment|statement|debit|credit|transfer|withdr[ae]w|atm\b"
    r"|bank|money|ticket|escalat|liabilit|chargeback|customer|claim|pin\b)",
    re.IGNORECASE,
)


class Blocked(Exception):
    """The message may not reach the model. The text is safe to show."""


def mask_cards(text):
    """Replace full card numbers, keeping the last 4 digits."""
    def mask(match):
        return "[card ****" + re.sub(r"\D", "", match.group())[-4:] + "]"

    parts = DATE.split(text)  # odd items are the dates
    return "".join(p if i % 2 else CARD_NUMBER.sub(mask, p) for i, p in enumerate(parts))


def check_input(text):
    """The message with card numbers masked, or raise Blocked."""
    limit = int(os.environ.get("MAX_INPUT_CHARS", 2000))
    if len(text) > limit:
        raise Blocked(f"Message too long (limit {limit} characters).")
    text = mask_cards(unicodedata.normalize("NFKC", text)).strip()
    if INJECTION.search(text):
        raise Blocked("Blocked: the message tries to change the copilot's instructions.")
    if not TOPIC.search(text):
        raise Blocked("I can only help with card disputes, transactions and dispute rules.")
    return text
