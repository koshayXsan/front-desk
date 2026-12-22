from server import config, db, llm

# Each search returns its own ranking. RRF (reciprocal rank fusion) adds 1 / (60 + rank)
# from both, so a chunk that does well in either one moves up, without having to compare
# a vector distance with a keyword score.
HYBRID = """
WITH by_meaning AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vec)s::vector, id) AS rank
    FROM chunks WHERE embed_model = %(model)s
    ORDER BY rank LIMIT 20
), q AS (
    -- plainto_tsquery joins words with AND, which almost no chunk matches. Use OR instead.
    SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS words
), by_words AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank(chunks.words, q.words) DESC, id) AS rank
    FROM chunks, q WHERE embed_model = %(model)s AND chunks.words @@ q.words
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
WHERE c.embed_model = %(model)s
ORDER BY c.embedding <=> %(vec)s::vector, c.id
LIMIT %(k)s
"""


def search(conn, query, k=None):
    hits = conn.execute(HYBRID if config.SEARCH_MODE == "hybrid" else VECTOR, {
        "vec": db.to_vector(llm.embed_query(query)),
        "model": config.embed_model(),
        "query": query,
        "k": k or config.TOP_K,
    }).fetchall()
    if not hits:  # even a bad match returns something, so this means nothing is loaded
        raise llm.LLMError(f"no pages loaded for {config.embed_model()}. "
                           "Run: python -m server.ingest")
    return hits
