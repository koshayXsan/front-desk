CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
    id        bigserial PRIMARY KEY,
    source    text UNIQUE NOT NULL,
    title     text NOT NULL,
    url       text NOT NULL,
    retrieved text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS chunks (
    id          bigserial PRIMARY KEY,
    document_id bigint NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    position    int NOT NULL,
    text        text NOT NULL,
    embed_model text NOT NULL,  -- vectors from different models can't be compared
    embedding   vector(768) NOT NULL,
    words       tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);

CREATE INDEX IF NOT EXISTS chunks_words ON chunks USING gin (words);

CREATE TABLE IF NOT EXISTS questions (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asked_at     timestamptz NOT NULL DEFAULT now(),
    visitor      text NOT NULL,   -- hash that changes daily, never the IP itself
    question     text NOT NULL,
    search_query text NOT NULL DEFAULT '',
    answer       text NOT NULL DEFAULT '',
    status       text NOT NULL,   -- pending, answered, not_found, off_topic, small_talk, about_bot, unclear, error
    sources      text[] NOT NULL DEFAULT '{}',
    model        text NOT NULL DEFAULT '',
    latency_ms   int,
    feedback     smallint CHECK (feedback IN (-1, 1))
);

CREATE INDEX IF NOT EXISTS questions_asked_at ON questions (asked_at);

-- Added for the crawler. kind is 'notes' (docs/*.txt) or 'page' (crawled from csulb.edu).
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS kind         text NOT NULL DEFAULT 'notes',
    ADD COLUMN IF NOT EXISTS section      text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS content      text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS content_hash text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS checked_at   timestamptz,
    ADD COLUMN IF NOT EXISTS changed_at   timestamptz;

CREATE TABLE IF NOT EXISTS page_changes (
    id         bigserial PRIMARY KEY,
    changed_at timestamptz NOT NULL DEFAULT now(),
    url        text NOT NULL,
    title      text NOT NULL,
    removed    text NOT NULL,
    added      text NOT NULL
);

-- Crawled pages are saved first and get their embedding later, when the Gemini limit allows.
-- Until then they can still be found by keyword.
ALTER TABLE chunks ALTER COLUMN embedding DROP NOT NULL;

-- Added for the admin page and Power Automate alerts.
ALTER TABLE questions
    ADD COLUMN IF NOT EXISTS handled    boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS alerted_at timestamptz;
