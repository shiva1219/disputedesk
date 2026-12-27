"""Hybrid search over policy_chunks: vector + full-text, merged with RRF.

Try it: .venv/bin/python api/retrieval/search.py "Reg E reporting deadline"
"""

import os
import sys
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv
from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

CANDIDATES = 20  # taken from each search
TOP_K = 5
RRF_K = 60  # the usual constant: keeps rank 1 from swamping everything else

# Each search ranks its own top 20. A chunk scores 1 / (RRF_K + rank) per list
# it appears in, so chunks found by both rise to the top.
# Full-text matches ANY word: plainto_tsquery requires all of them, and a whole
# question would then often match nothing.
SQL = """
WITH q AS (
    SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS words
),
by_vector AS (
    SELECT id, row_number() OVER (ORDER BY distance, id) AS rank
    FROM (
        SELECT id, embedding <=> %(embedding)s AS distance
        FROM policy_chunks
        WHERE tenant IN ('shared', %(tenant)s)
        ORDER BY distance
        LIMIT %(candidates)s
    ) v
),
by_text AS (
    SELECT id, row_number() OVER (ORDER BY score DESC, id) AS rank
    FROM (
        SELECT id, ts_rank_cd(tsv, q.words) AS score
        FROM policy_chunks, q
        WHERE tenant IN ('shared', %(tenant)s) AND tsv @@ q.words
        ORDER BY score DESC, id
        LIMIT %(candidates)s
    ) t
)
SELECT p.id, p.source, p.heading, p.text,
       v.rank AS vector_rank, t.rank AS text_rank,
       coalesce(1.0 / (%(rrf_k)s + v.rank), 0)
         + coalesce(1.0 / (%(rrf_k)s + t.rank), 0) AS score
FROM by_vector v
FULL JOIN by_text t USING (id)
JOIN policy_chunks p USING (id)
ORDER BY score DESC, p.id
LIMIT %(top_k)s
"""


def embed_query(query):
    response = httpx.post(
        os.environ["OLLAMA_URL"] + "/api/embed",
        json={"model": os.environ["EMBED_MODEL"], "input": f"search_query: {query}"},
        timeout=float(os.environ.get("TIMEOUT_SECONDS", 30)),
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]


def search_policy(query, tenant, role):
    """Return the TOP_K best chunks visible to this tenant.

    tenant and role come from the request, never from the LLM. role is not used:
    every role may read policy.
    """
    params = {
        "query": query,
        "embedding": Vector(embed_query(query)),
        "tenant": tenant,
        "candidates": CANDIDATES,
        "rrf_k": RRF_K,
        "top_k": TOP_K,
    }
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
        register_vector(conn)
        return conn.cursor(row_factory=dict_row).execute(SQL, params).fetchall()


if __name__ == "__main__":
    question = " ".join(sys.argv[1:]) or "Reg E reporting deadline"
    print(f"Query: {question}\n")
    for n, hit in enumerate(search_policy(question, "bank_a", "agent"), 1):
        print(
            f"{n}. {hit['source']}  score={hit['score']:.4f}"
            f"  vector_rank={hit['vector_rank']}  text_rank={hit['text_rank']}"
        )
        print(f"   {hit['heading']}")
        print(f"   {hit['text']}\n")
