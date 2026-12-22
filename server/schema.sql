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
    status       text NOT NULL,   -- pending, answered, not_found, off_topic, small_talk, error
    sources      text[] NOT NULL DEFAULT '{}',
    model        text NOT NULL DEFAULT '',
    latency_ms   int,
    feedback     smallint CHECK (feedback IN (-1, 1))
);

CREATE INDEX IF NOT EXISTS questions_asked_at ON questions (asked_at);
