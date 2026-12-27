"""Load the policy PDFs into policy_chunks. Run: .venv/bin/python ingestion/ingest.py

Steps: read PDF -> strip browser junk -> cut into sections by heading ->
pack into chunks of about 400 tokens -> embed -> replace that doc's rows.
"""

import os
import random
import re
import unicodedata
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv
from pgvector.psycopg import register_vector
from pgvector import Vector
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent

# No tokenizer here: English runs about 1.33 tokens per word.
MAX_WORDS = 300  # about 400 tokens
OVERLAP_WORDS = 40

# Per document: title, where the real content starts and ends, and its headings.
# "end" = None means keep to the last page. Headings are matched across line
# breaks. An unknown layout fails loudly instead of loading junk.
DOCS = {
    "reg-e-1005-11.pdf": {
        "title": "Reg E 12 CFR 1005.11 Procedures for resolving errors",
        "start": "(a) Definition of error",
        "end": None,
    },
    "reg-e-1005-6.pdf": {
        "title": "Reg E 12 CFR 1005.6 Liability of consumer for unauthorized transfers",
        "start": "(a) Conditions for liability",
        "end": None,
    },
    "cfpb-unauthorised-transaction.pdf": {
        "title": "CFPB: Unauthorized transactions on your bank account",
        "start": "Once you notify your bank",
        "end": "Don't see what you're looking for?",
        "headings": [
            "What if I lose my debit card?",
            "What if my security code or PIN to my debit card or bank account is stolen?",
            "What if someone charges my account but I have my physical debit card?",
            "How do banks investigate unauthorized transactions and how long does it "
            "take to get my money back?",
        ],
    },
    "ftc-dispute-letter.pdf": {
        "title": "FTC: Sample letter for disputing credit and debit card charges",
        "start": "There are many reasons",
        "end": "Search Terms:",
        # The page's table of contents repeats the headings. Cut it out.
        "menu": (
            "Contact Your Credit or Debit Card Company",
            "Report Problems",
        ),
        "headings": [
            "Contact Your Credit or Debit Card Company",
            "Send a Dispute Letter to Your Card Company",
            "Consider Contacting the Seller",
            "Sample Letter for Disputing Credit or Debit Card Charges",
            "Report Problems",
        ],
    },
}

# Browser print header ("12/26/26, 6:08 PM Page title"), URL footer with page
# number, and the eCFR amendment citation.
JUNK_LINE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{2}, \d{1,2}:\d{2} [AP]M\b.*|https?://.*|\[\d+ FR .*\])$"
)


def clean(path, doc):
    """PDF -> content only, one line per PDF line."""
    raw = "\n".join(page.extract_text() for page in PdfReader(path).pages)
    # NFKC turns ligatures (ﬁ) into plain letters.
    raw = unicodedata.normalize("NFKC", raw).replace("ʼ", "'").replace("’", "'")
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    text = "\n".join(line for line in lines if line and not JUNK_LINE.match(line))

    text = text[text.index(doc["start"]) :]
    if doc["end"]:
        text = text[: text.index(doc["end"])]
    if "menu" in doc:
        first, last = doc["menu"]
        menu_start = text.index(first)
        menu_end = text.index(last, menu_start) + len(last)
        text = text[:menu_start] + text[menu_end:]
    return text.strip()


def sections(text, doc):
    """Yield (heading, body) pairs."""
    title = doc["title"]
    if "headings" not in doc:  # Reg E: top-level paragraphs (a), (b), ...
        for part in re.split(r"(?m)^(?=\([a-e]\) [A-Z])", text):
            if part.strip():
                # "(c) Time limits ... —" or "(a) Conditions for liability. A ..."
                name = re.split(r"[.—]|\n", part, maxsplit=1)[0].strip()
                yield f"{title} > {name}", part.strip()
        return

    heading, position = title, 0
    for name in doc["headings"]:
        pattern = r"(?m)^" + r"\s+".join(map(re.escape, name.split())) + r"$"
        match = re.compile(pattern).search(text, position)
        if not match:
            raise ValueError(f"heading not found in {title}: {name}")
        if text[position : match.start()].strip():
            yield heading, text[position : match.start()].strip()
        heading, position = f"{title} > {name}", match.end()
    yield heading, text[position:].strip()


def sentences(text):
    return [s for s in re.split(r"(?<=[.?!;:])\s+", text) if s]


def units(body, is_reg):
    """Smallest pieces we try not to cut: a Reg E numbered paragraph, else a sentence."""
    if not is_reg:
        return sentences(" ".join(body.split()))
    result = []
    for part in re.split(r"(?m)^(?=\(\d\) )", body):
        part = " ".join(part.split())
        if len(part.split()) > MAX_WORDS:
            result.extend(sentences(part))
        elif part:
            result.append(part)
    return result


def pack(pieces):
    """Join pieces into chunks of at most MAX_WORDS, repeating a little at each cut."""
    chunks, current, size = [], [], 0
    for piece in pieces:
        words = len(piece.split())
        if current and size + words > MAX_WORDS:
            chunks.append(" ".join(current))
            tail = sentences(current[-1])[-1]
            short = len(tail.split()) <= OVERLAP_WORDS
            current = [tail] if short else []
            size = len(tail.split()) if short else 0
        current.append(piece)
        size += words
    if current:
        chunks.append(" ".join(current))
    return chunks


def chunk_doc(name, doc):
    text = clean(ROOT / "data" / "policies" / name, doc)
    return [
        (heading, chunk)
        for heading, body in sections(text, doc)
        for chunk in pack(units(body, "headings" not in doc))
    ]


def embed(chunks):
    response = httpx.post(
        os.environ["OLLAMA_URL"] + "/api/embed",
        json={
            "model": os.environ["EMBED_MODEL"],
            "input": [f"search_document: {h}\n{t}" for h, t in chunks],
        },
        timeout=120,
    )
    response.raise_for_status()
    return response.json()["embeddings"]


def main():
    load_dotenv(ROOT / ".env")
    loaded = []

    with psycopg.connect(
        os.environ["DATABASE_URL"], connect_timeout=5, autocommit=True
    ) as conn:
        register_vector(conn)
        for name, doc in DOCS.items():
            chunks = chunk_doc(name, doc)
            vectors = embed(chunks)  # before the transaction, it is the slow part
            with conn.transaction():
                conn.execute("DELETE FROM policy_chunks WHERE source = %s", (name,))
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO policy_chunks (source, heading, text, tenant, embedding)"
                        " VALUES (%s, %s, %s, 'shared', %s)",
                        [
                            (name, heading, text, Vector(vector))
                            for (heading, text), vector in zip(chunks, vectors, strict=True)
                        ],
                    )
            loaded.extend((name, heading, text) for heading, text in chunks)

        counts = conn.execute(
            "SELECT source, count(*) FROM policy_chunks GROUP BY source ORDER BY source"
        ).fetchall()

    print("Chunks per doc:")
    for source, count in counts:
        print(f"  {count:3d}  {source}")
    print(f"  {sum(count for _, count in counts):3d}  total")

    print("\n3 random chunks:")
    for source, heading, text in random.sample(loaded, 3):
        print(f"\n--- {source} ({len(text.split())} words)\n{heading}\n{text}")


if __name__ == "__main__":
    main()
