"""Create the database schema. Run: .venv/bin/python db/migrate.py"""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def main():
    load_dotenv(ROOT / ".env")
    schema = (ROOT / "db" / "schema.sql").read_text()

    # The connection block is one transaction: all of the schema or none of it.
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
        conn.execute(schema)
        tables = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        ).fetchall()
        indexes = conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' ORDER BY 1"
        ).fetchall()

    print("Tables:", ", ".join(row[0] for row in tables))
    print("Indexes:", ", ".join(row[0] for row in indexes))


if __name__ == "__main__":
    main()
