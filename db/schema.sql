-- DisputeDesk schema. Safe to run again: everything uses IF NOT EXISTS.
-- IF NOT EXISTS does not change an existing table. To change a column,
-- drop the table and rerun (data is synthetic).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS policy_chunks (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source     text NOT NULL,
    heading    text NOT NULL DEFAULT '',
    text       text NOT NULL,
    tenant     text NOT NULL DEFAULT 'shared',
    embedding  vector(768) NOT NULL,
    tsv        tsvector GENERATED ALWAYS AS
               (to_tsvector('english', heading || ' ' || text)) STORED
);

CREATE TABLE IF NOT EXISTS customers (
    id         text PRIMARY KEY,
    tenant     text NOT NULL,
    name       text NOT NULL,
    email      text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Only the last 4 digits are stored. No full card numbers in the database.
CREATE TABLE IF NOT EXISTS cards (
    id          text PRIMARY KEY,
    customer_id text NOT NULL REFERENCES customers (id),
    tenant      text NOT NULL,
    bank        text NOT NULL,
    last4       text NOT NULL CHECK (last4 ~ '^[0-9]{4}$'),
    status      text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'frozen', 'closed'))
);

CREATE TABLE IF NOT EXISTS transactions (
    id        text PRIMARY KEY,
    card_id   text NOT NULL REFERENCES cards (id),
    tenant    text NOT NULL,
    posted_at timestamptz NOT NULL,
    merchant  text NOT NULL,
    amount    numeric(12, 2) NOT NULL,
    currency  text NOT NULL DEFAULT 'USD',
    -- Date of the statement that shows this charge. NULL = not on one yet.
    -- The Reg E 60-day clock starts here, not at posted_at.
    statement_date date
);
-- For databases created before this column existed.
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS statement_date date;

-- A ticket (T-1001 ...) or a dispute case opened from one.
CREATE TABLE IF NOT EXISTS cases (
    id             text PRIMARY KEY,
    tenant         text NOT NULL,
    customer_id    text NOT NULL REFERENCES customers (id),
    card_id        text NOT NULL REFERENCES cards (id),
    transaction_id text REFERENCES transactions (id),
    kind           text NOT NULL CHECK (kind IN ('ticket', 'dispute')),
    status         text NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open', 'escalated', 'closed')),
    description    text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- Saved agent loop, so it can pause for approval and resume.
CREATE TABLE IF NOT EXISTS conversations (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant     text NOT NULL,
    user_name  text NOT NULL,
    role       text NOT NULL CHECK (role IN ('agent', 'lead')),
    status     text NOT NULL DEFAULT 'active'
               CHECK (status IN ('active', 'waiting_approval', 'done', 'stopped')),
    state      jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS approvals (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations (id),
    tool            text NOT NULL,
    args            jsonb NOT NULL,
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
    requested_by    text NOT NULL,
    decided_by      text,
    decided_at      timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at      timestamptz NOT NULL DEFAULT now(),
    event           text NOT NULL,
    tenant          text,
    user_name       text,
    conversation_id uuid REFERENCES conversations (id),
    detail          jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS request_log (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at      timestamptz NOT NULL DEFAULT now(),
    tenant          text,
    user_name       text,
    conversation_id uuid REFERENCES conversations (id),
    model           text,
    input_tokens    integer NOT NULL DEFAULT 0,
    output_tokens   integer NOT NULL DEFAULT 0,
    est_cost_usd    numeric(12, 8) NOT NULL DEFAULT 0,
    latency_ms      integer NOT NULL DEFAULT 0,
    tools_used      text[] NOT NULL DEFAULT '{}',
    needs_review    boolean NOT NULL DEFAULT false
);

CREATE INDEX IF NOT EXISTS policy_chunks_embedding_idx
    ON policy_chunks USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS policy_chunks_tsv_idx
    ON policy_chunks USING gin (tsv);
