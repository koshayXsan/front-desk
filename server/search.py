import logging

from server import config, db, llm

log = logging.getLogger("campus-bot")

# Each search returns its own ranking. RRF (reciprocal rank fusion) adds 1 / (60 + rank)
# from both, so a chunk that does well in either one moves up, without having to compare
# a vector distance with a keyword score.
HYBRID = """
WITH by_meaning AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vec)s::vector, id) AS rank
    FROM chunks WHERE embed_model = %(model)s AND embedding IS NOT NULL
    ORDER BY rank LIMIT 20
), q AS (
    -- plainto_tsquery joins words with AND, which almost no chunk matches. Use OR instead.
    SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS words
), by_words AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank(chunks.words, q.words) DESC, id) AS rank
    FROM chunks, q WHERE chunks.words @@ q.words
    ORDER BY rank LIMIT 20
)
SELECT c.text, d.source, d.title, d.url
FROM chunks c
JOIN documents d ON d.id = c.document_id
LEFT JOIN by_meaning m ON m.id = c.id
LEFT JOIN by_words w ON w.id = c.id
WHERE m.id IS NOT NULL OR w.id IS NOT NULL
ORDER BY coalesce(1.0 / (60 + m.rank), 0) + coalesce(1.0 / (60 + w.rank), 0) DESC, c.id
LIMIT %(k)s
"""

VECTOR = """
SELECT c.text, d.source, d.title, d.url
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE c.embed_model = %(model)s AND c.embedding IS NOT NULL
ORDER BY c.embedding <=> %(vec)s::vector, c.id
LIMIT %(k)s
"""

KEYWORDS = """
WITH q AS (
    SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS words
)
SELECT c.text, d.source, d.title, d.url
FROM chunks c JOIN documents d ON d.id = c.document_id, q
WHERE c.words @@ q.words
ORDER BY ts_rank(c.words, q.words) DESC, c.id
LIMIT %(k)s
"""


def search(conn, query, k=None):
    args = {"model": config.embed_model(), "query": query, "k": k or config.TOP_K}
    if not conn.execute("SELECT 1 FROM chunks WHERE embed_model = %(model)s "
                        "AND embedding IS NOT NULL LIMIT 1", args).fetchone():
        raise llm.LLMError(f"no pages loaded for {config.embed_model()}. "
                           "Run: python -m server.ingest")
    try:
        args["vec"] = db.to_vector(llm.embed_query(query))
    except llm.RateLimited:
        # Worse than searching by meaning too, but better than no answer at all.
        log.warning("embedding limit reached, searching by keyword only")
        # Keyword ranking is rougher, so give the model more to pick from. On the quiz, 10 found
        # the right page for 31 of 33 questions and 6 found it for 30.
        args["k"] = max(args["k"], 10)
        return conn.execute(KEYWORDS, args).fetchall()
    return conn.execute(HYBRID if config.SEARCH_MODE == "hybrid" else VECTOR, args).fetchall()
