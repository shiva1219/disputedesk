"""Load synthetic data. Run: .venv/bin/python db/seed.py

Wipes and reloads customers, cards, transactions and cases. All data is fake.
The random seed is fixed and dates count back from today, so the edge cases
stay true whenever it runs.
"""

import os
import random
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

OURS, OTHER = "bank_a", "bank_b"
BANKS = {OURS: "First Harbor Bank", OTHER: "Cedar Trust Bank"}

NUM_CUSTOMERS = 20  # the last 4 belong to the other bank
NUM_CARDS = 30
NUM_TRANSACTIONS = 500
HISTORY_DAYS = 150

NAMES = [
    "Ava Brooks", "Ben Carter", "Chloe Diaz", "Dev Patel", "Elena Flores",
    "Farid Haddad", "Grace Kim", "Hugo Larsen", "Isla Moreno", "Jamal Reed",
    "Kira Novak", "Liam Ortiz", "Mina Sato", "Noah Weber", "Olga Petrova",
    "Priya Rao", "Quinn Walsh", "Rosa Silva", "Sam Okafor", "Tara Singh",
]
MERCHANTS = [
    "Corner Grocery", "Metro Fuel", "Bluebird Cafe", "Northside Pharmacy",
    "StreamBox", "QuickRide", "Home Depot Supply", "Pixel Games",
    "Lakeview Hotel", "Sunrise Bakery", "City Transit", "Gadget Barn",
]

# ticket id, card number, days ago, merchant, amount, description
TICKETS = [
    ("T-1001", 1, 12, "Gadget Barn", "249.99",
     "Customer does not recognise this charge."),
    ("T-1002", 2, 8, "Pixel Games", "89.50",
     "Card was lost. Customer reports a charge they did not make."),
    ("T-1003", 3, 15, "Lakeview Hotel", "312.40",
     "Customer says they were charged twice for one stay."),
    ("T-1004", 4, 130, "StreamBox", "59.99",
     "Customer disputes an old charge they only noticed now."),
    ("T-1005", 5, 6, "QuickRide", "44.10",
     "Customer says they did not take this ride."),
    ("T-1006", 6, 20, "Metro Fuel", "97.25",
     "Customer says the amount is higher than the receipt."),
    ("T-1007", 7, 9, "Home Depot Supply", "418.00",
     "Card stolen. Customer says the account was drained."),
    ("T-1008", 8, 25, "Bluebird Cafe", "36.80",
     "Customer says they paid cash, but the card was also charged."),
    ("T-1009", 9, 33, "Gadget Barn", "529.00",
     "Ordered item never arrived."),
    ("T-1010", 10, 18, "Northside Pharmacy", "72.15",
     "Customer does not recognise the merchant."),
]
FROZEN_CARD = 2
DUPLICATE_TICKET = "T-1003"
OTHER_BANK_CARD = 5  # on a bank_a ticket, but the card belongs to bank_b


def month_end(day):
    next_month = day.replace(day=28) + timedelta(days=4)
    return next_month - timedelta(days=next_month.day)


def statement_date(posted_at):
    """Monthly statements, issued on the last day of the month."""
    day = month_end(posted_at.date())
    return day if day < date.today() else None


def build():
    rng = random.Random(42)
    midnight = datetime.combine(date.today(), time(), tzinfo=timezone.utc)

    def posted(days_ago):
        return midnight - timedelta(days=days_ago) + timedelta(
            minutes=rng.randrange(8 * 60, 22 * 60))

    customers = []
    for n, name in enumerate(NAMES[:NUM_CUSTOMERS], start=1):
        tenant = OURS if n <= NUM_CUSTOMERS - 4 else OTHER
        email = name.lower().replace(" ", ".") + "@example.com"
        customers.append((f"CUST-{n:03}", tenant, name, email))

    cards = {}
    for n in range(1, NUM_CARDS + 1):
        customer_id, tenant = customers[(n - 1) % NUM_CUSTOMERS][:2]
        if n == OTHER_BANK_CARD:
            tenant = OTHER
        status = "frozen" if n == FROZEN_CARD else "active"
        last4 = f"{rng.randrange(10000):04}"
        cards[n] = (f"CARD-{n:03}", customer_id, tenant, BANKS[tenant],
                    last4, status)

    # [card number, posted_at, merchant, amount, ticket id or None]
    rows = []
    for ticket, card, days_ago, merchant, amount, _ in TICKETS:
        when = posted(days_ago)
        rows.append([card, when, merchant, Decimal(amount), ticket])
        if ticket == DUPLICATE_TICKET:
            rows.append([card, when + timedelta(minutes=2), merchant,
                         Decimal(amount), None])
    while len(rows) < NUM_TRANSACTIONS:
        rows.append([rng.randrange(1, NUM_CARDS + 1),
                     posted(rng.randrange(1, HISTORY_DAYS)),
                     rng.choice(MERCHANTS),
                     Decimal(rng.randrange(300, 20000)) / 100,
                     None])
    rows.sort(key=lambda r: r[1])

    transactions, cases = [], {}
    for n, (card, when, merchant, amount, ticket) in enumerate(rows, start=1):
        txn_id = f"TXN-{n:04}"
        card_id, customer_id, tenant = cards[card][:3]
        transactions.append((txn_id, card_id, tenant, when, merchant, amount,
                             statement_date(when)))
        if ticket:
            description = next(t[5] for t in TICKETS if t[0] == ticket)
            # Tickets are all in our queue, whoever owns the card.
            cases[ticket] = (ticket, OURS, customer_id, card_id, txn_id,
                             "ticket", description)

    return customers, list(cards.values()), transactions, sorted(cases.values())


def insert(cur, table, columns, rows):
    marks = ", ".join(["%s"] * len(columns.split(",")))
    cur.executemany(f"INSERT INTO {table} ({columns}) VALUES ({marks})", rows)


def main():
    load_dotenv(ROOT / ".env")
    customers, cards, transactions, cases = build()

    # One transaction: a failed run leaves the old data in place.
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
        cur = conn.cursor()
        cur.execute("TRUNCATE cases, transactions, cards, customers")
        insert(cur, "customers", "id, tenant, name, email", customers)
        insert(cur, "cards", "id, customer_id, tenant, bank, last4, status",
               cards)
        insert(cur, "transactions",
               "id, card_id, tenant, posted_at, merchant, amount, "
               "statement_date", transactions)
        insert(cur, "cases",
               "id, tenant, customer_id, card_id, transaction_id, kind, "
               "description", cases)

        for table in ("customers", "cards", "transactions", "cases"):
            count = cur.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"{table}: {count}")


if __name__ == "__main__":
    main()
