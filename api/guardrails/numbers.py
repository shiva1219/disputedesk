"""Tier 1b: every number, duration, amount, date and id in an answer must be in
the evidence.

Plain code, no model. A fact is compared by type, so "30 days" is not supported
by a date such as 2026-11-30, or by "30 business days".
"""

import json
import re
from datetime import date
from decimal import Decimal

MONTHS = ("January February March April May June July August September October "
          "November December").split()
MONTH = "|".join(f"{m}|{m[:3]}" for m in MONTHS) + "|Sept"
DATE_PATTERNS = [  # each gives year (may be missing), month, day
    re.compile(r"(?<!\d)(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})(?!\d)"),
    re.compile(r"(?<![\d/])(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{4})(?!\d)"),
    re.compile(rf"\b(?P<m>{MONTH})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?!\d)"
               r"(?:,?\s+(?P<y>\d{4}))?"),
    re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m>{MONTH})\b\.?"
               r"(?:,?\s+(?P<y>\d{4}))?"),
]

WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty-five": 45,
         "forty": 40, "sixty": 60, "ninety": 90}
UNIT = r"(?:(?:business|calendar|working)[\s-]+)?(?:day|week|month|year)s?\b"
NUMBER_WORD = re.compile(rf"\b(?:{'|'.join(WORDS)})\b|\bone\b(?=[\s-]+{UNIT})", re.IGNORECASE)

ID = re.compile(r"\b[A-Z]{1,5}-\d+\b")
NUMBER = re.compile(rf"(?<![\d.])(?P<n>\d[\d,]*(?:\.\d+)?)(?:[\s-]*(?P<unit>{UNIT}))?",
                    re.IGNORECASE)
FILE_NAME = re.compile(r"\S+\.pdf\b", re.IGNORECASE)
LIST_MARKER = re.compile(r"(?m)^\s*(?:[*#]+\s*)?\d{1,2}[.)]\s")

# Tool result fields the model wrote itself. They are not evidence.
MODEL_WRITTEN = {"reason", "body", "error"}


def facts(text):
    """The set of typed facts in a text: (kind, value, extra)."""
    text = LIST_MARKER.sub(" ", FILE_NAME.sub(" ", text))
    found = set()

    def take_date(match):
        month = match["m"]
        month = int(month) if month.isdigit() else \
            [m[:3] for m in MONTHS].index(month[:3]) + 1
        year = int(match["y"]) if match["y"] else None
        found.add(("date", (month, int(match["d"])), year))
        return " "

    for pattern in DATE_PATTERNS:
        text = pattern.sub(take_date, text)

    def take_id(match):
        found.add(("id", match.group(), None))
        return " "

    text = ID.sub(take_id, text)
    text = NUMBER_WORD.sub(lambda m: str(WORDS.get(m.group().lower(), 1)), text)
    for match in NUMBER.finditer(text):
        value = Decimal(match["n"].replace(",", ""))
        unit = match["unit"]
        if unit:  # "Business  Days" -> "business day"; calendar days are just days
            unit = " ".join(re.split(r"[\s-]+", unit.lower())).rstrip("s")
            unit = unit.replace("calendar ", "").replace("working", "business")
        found.add(("number", value, unit))
    return found


def supports(fact, evidence):
    kind, value, extra = fact
    for other_kind, other_value, other_extra in evidence:
        if (other_kind, other_value) != (kind, value):
            continue
        # A date without a year, or a number without a unit, matches any.
        if extra is None or extra == other_extra:
            return True
    return False


def clean(data):
    if isinstance(data, dict):
        return {k: clean(v) for k, v in data.items() if k not in MODEL_WRITTEN}
    if isinstance(data, list):
        return [clean(v) for v in data]
    return data


def tool_facts(evidence):
    """Facts from the ticket and tool results (not from policy chunks)."""
    found = set()
    for item in evidence:
        if item["source"] != "search_policy":
            found |= facts(json.dumps(clean(item["data"]), default=date.isoformat))
    return found


def sentences_with_facts(answer):
    answer = LIST_MARKER.sub("", answer)
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", answer) if facts(s)]


def unmatched(sentence, supported):
    """The facts in a sentence that the supporting facts do not contain."""
    return sorted((f for f in facts(sentence) if not supports(f, supported)), key=str)


def describe(fact):
    kind, value, extra = fact
    if kind == "date":
        return f"date {extra or '????'}-{value[0]:02}-{value[1]:02}"
    return f"{value} {extra}" if extra else str(value)
