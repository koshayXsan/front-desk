"""Load docs/*.txt into Postgres.

python -m server.ingest            load or reload the notes
python -m server.ingest --remove   take the notes out, once the crawled pages replace them
"""
import re
import sys
from pathlib import Path

from server import config, db, llm

DOCS = Path(__file__).parent.parent / "docs"
CHUNK_SIZE = 800
OVERLAP_LINES = 2


def parse(text):
    """Split a notes file into title, link, retrieved date and body."""
    lines = text.strip().splitlines()
    title = lines[0].replace(" (summary notes)", "").strip()
    url = retrieved = ""
    body = []
    for line in lines[1:]:
        if line.startswith("Source: "):
            url = line.removeprefix("Source: ").strip()
        elif m := re.match(r"Retrieved: ([^.]+)\.", line):
            retrieved = m.group(1)
        else:
            body.append(line)
    if not url.startswith("https://"):
        raise ValueError(f"no source link in: {title}")
    return title, url, retrieved, "\n".join(body).strip()


def chunk(title, body, size=CHUNK_SIZE, overlap=OVERLAP_LINES):
    """Group whole lines up to ~size characters. Never cuts a line, so dates stay attached."""
    chunks, cur = [], []
    for line in body.splitlines():
        if cur and len("\n".join([*cur, line])) > size:
            chunks.append("\n".join(cur))
            cur = cur[-overlap:]
        cur.append(line)
    if cur:
        chunks.append("\n".join(cur))
    return [f"{title}\n{c.strip()}" for c in chunks]


def ingest(conn, folder=DOCS):
    docs = []
    for path in sorted(Path(folder).glob("*.txt")):
        title, url, retrieved, body = parse(path.read_text(encoding="utf-8"))
        docs.append((path.name, title, url, retrieved, chunk(title, body)))

    # Get every embedding first, so a failed API call can't leave the database half updated.
    vectors = iter(llm.embed_documents([(d[1], c) for d in docs for c in d[4]]))

    with conn.transaction():
        conn.execute("DELETE FROM documents WHERE kind = 'notes'")
        for name, title, url, retrieved, chunks in docs:
            doc_id = conn.execute(
                "INSERT INTO documents (source, title, url, retrieved) VALUES (%s, %s, %s, %s) "
                "RETURNING id", (name, title, url, retrieved)).fetchone()["id"]
            for i, text in enumerate(chunks):
                conn.execute(
                    "INSERT INTO chunks (document_id, position, text, embed_model, embedding) "
                    "VALUES (%s, %s, %s, %s, %s::vector)",
                    (doc_id, i, text, config.embed_model(), db.to_vector(next(vectors))))
    return len(docs), sum(len(d[4]) for d in docs)


if __name__ == "__main__":
    with db.connect() as conn:
        db.create_tables(conn)
        if "--remove" in sys.argv:
            n = conn.execute("DELETE FROM documents WHERE kind = 'notes'").rowcount
            conn.commit()
            sys.exit(f"removed {n} notes")
        docs, chunks = ingest(conn)
    print(f"loaded {docs} docs, {chunks} chunks using {config.embed_model()}")
