"""Copy CSULB pages into Postgres and keep them up to date.

python -m server.crawl --dry-run --limit 8   try it: saves text to crawl_pages/, nothing else
python -m server.crawl                       full crawl, about 10 seconds per page
python -m server.crawl --section parking     just one section
python -m server.crawl --embed-only          no crawling, just continue the embeddings

Follows robots.txt, including the 10 second wait it asks for.
"""
import argparse
import difflib
import hashlib
import re
import time
from collections import Counter, deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from server import config, db, llm
from server.pages import chunk_page, page_links, page_text
from server.sections import SECTIONS, skip

SITE = "https://www.csulb.edu"
HOSTS = {"www.csulb.edu", "csulb.edu"}
AGENT = "front-desk-bot/1.0 (student project; +https://github.com/koshayXsan/campus-rag-bot)"
DEFAULT_DELAY = 10
MIN_TEXT = 200


class CrawlStopped(Exception):
    pass


def normalize(link, base=SITE):
    """One standard form per page, or None if it isn't a csulb.edu web page."""
    try:
        u = urlsplit(urljoin(base, link.strip()))
    except ValueError:
        return None
    path = re.sub(r"/{2,}", "/", u.path).rstrip("/")
    if u.scheme not in ("http", "https") or u.hostname not in HOSTS:
        return None
    if "." in path.rsplit("/", 1)[-1]:  # .pdf, .docx, .jpg
        return None
    return SITE + path


def in_section(url, section):
    path = url.removeprefix(SITE)
    return not skip(path) and any(path == p or path.startswith(p + "/")
                                         for p in section.paths)


def load_robots(client):
    r = client.get(f"{SITE}/robots.txt")
    robots = RobotFileParser()
    if r.status_code == 404:
        robots.parse([])
    elif r.status_code == 200:
        robots.parse(r.text.splitlines())
    else:
        raise CrawlStopped(f"could not read robots.txt (status {r.status_code})")
    return robots, max(DEFAULT_DELAY, robots.crawl_delay(AGENT) or 0)


def fetch(client, url, sleep):
    """Returns the response, waiting once if the site says it's busy."""
    r = client.get(url)
    if r.status_code in (429, 503):
        wait = r.headers.get("retry-after", "")
        sleep(min(int(wait) if wait.isdigit() else 60, 300))
        r = client.get(url)
        if r.status_code in (429, 503):
            raise CrawlStopped("the site asked us to slow down twice, so stop for today")
    return r


def embed_pending(budget, sleep=time.sleep, batch=40):
    """Give saved chunks their embedding, up to `budget` of them. Returns (done, still waiting).

    Free Gemini allows about 1,000 a day and the bot needs some for questions, so this stops
    early and picks up where it left off next time.
    """
    waiting = "(embedding IS NULL OR embed_model <> %(model)s)"
    args = {"model": config.embed_model()}
    done = tries = 0
    while done < budget:
        with db.connect() as conn:
            rows = conn.execute(
                f"SELECT c.id, c.text, d.title FROM chunks c JOIN documents d ON "
                f"d.id = c.document_id WHERE d.kind = 'page' AND {waiting} ORDER BY c.id LIMIT %(n)s",
                {**args, "n": min(batch, budget - done)}).fetchall()
        if not rows:
            break
        try:
            vectors = llm.embed_documents([(r["title"], r["text"]) for r in rows])
        except llm.RateLimited as e:
            tries += 1
            if isinstance(e, llm.DailyLimit) or tries >= 5:
                print("Gemini's free limit is used up for today.")
                break
            print("(Gemini limit, waiting 30s)")
            sleep(30)
            continue
        tries = 0
        with db.connect() as conn:
            for r, v in zip(rows, vectors, strict=True):
                conn.execute("UPDATE chunks SET embedding = %s::vector, embed_model = %s "
                             "WHERE id = %s", (db.to_vector(v), config.embed_model(), r["id"]))
        done += len(rows)
        print(f"embedded {done}")
    with db.connect() as conn:
        left = conn.execute(f"SELECT count(*) AS n FROM chunks c JOIN documents d ON "
                            f"d.id = c.document_id WHERE d.kind = 'page' AND {waiting}",
                            args).fetchone()["n"]
    return done, left


def stored_pages(section):
    with db.connect() as conn:
        rows = conn.execute("SELECT source FROM documents WHERE kind = 'page' AND section = %s "
                            "ORDER BY source", (section.name,)).fetchall()
    return [r["source"] for r in rows]


def remove_skipped():
    """Take out saved pages that sections.py now says to skip."""
    with db.connect() as conn:
        urls = [r["source"] for r in conn.execute(
            "SELECT source FROM documents WHERE kind = 'page'").fetchall()]
        old = [u for u in urls if skip(u.removeprefix(SITE))]
        conn.execute("DELETE FROM documents WHERE source = ANY(%s)", (old,))
    if old:
        print(f"removed {len(old)} pages that are now skipped")


def remove_page(url):
    with db.connect() as conn:
        return conn.execute("DELETE FROM documents WHERE source = %s AND kind = 'page'",
                            (url,)).rowcount


def save_page(url, section, title, text):
    """Returns new, changed, same or duplicate. Embeddings are added later by embed_pending."""
    digest = hashlib.sha256(f"{title}\n{text}".encode()).hexdigest()
    with db.connect() as conn:  # one transaction, so a page is never half updated
        old = conn.execute("SELECT id, content, content_hash FROM documents WHERE source = %s",
                           (url,)).fetchone()
        if old and old["content_hash"] == digest:
            conn.execute("UPDATE documents SET checked_at = now() WHERE id = %s", (old["id"],))
            return "same"
        if conn.execute("SELECT 1 FROM documents WHERE content_hash = %s AND source <> %s",
                        (digest, url)).fetchone():
            return "duplicate"

        doc_id = conn.execute(
            "INSERT INTO documents (source, title, url, kind, section, content, content_hash, "
            "checked_at, changed_at) VALUES (%(url)s, %(title)s, %(url)s, 'page', %(section)s, "
            "%(text)s, %(digest)s, now(), now()) ON CONFLICT (source) DO UPDATE SET "
            "title = excluded.title, section = excluded.section, content = excluded.content, "
            "content_hash = excluded.content_hash, checked_at = now(), changed_at = now() "
            "RETURNING id", {"url": url, "title": title, "section": section.name, "text": text,
                             "digest": digest}).fetchone()["id"]
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
        for i, chunk in enumerate(chunk_page(title, text)):
            conn.execute("INSERT INTO chunks (document_id, position, text, embed_model) "
                         "VALUES (%s, %s, %s, '')", (doc_id, i, chunk))
        if old:
            diff = list(difflib.ndiff(old["content"].splitlines(), text.splitlines()))
            conn.execute("INSERT INTO page_changes (url, title, removed, added) "
                         "VALUES (%s, %s, %s, %s)",
                         (url, title, "\n".join(d[2:] for d in diff if d.startswith("- ")),
                          "\n".join(d[2:] for d in diff if d.startswith("+ "))))
    return "changed" if old else "new"


def crawl(client, sections, limit=None, dry_run=False, out=None, sleep=time.sleep):
    robots, delay = load_robots(client)
    print(f"waiting {delay:g}s between pages, as robots.txt asks")

    queues, seen, counts, results = {}, set(), Counter(), Counter()
    for s in sections:
        start = [SITE + p for p in s.paths] + ([] if dry_run else stored_pages(s))
        queues[s] = deque(dict.fromkeys(start))
        seen.update(start)

    n = blocked = 0
    while any(queues.values()) and (limit is None or n < limit):
        for section, queue in queues.items():  # take turns, so a small test covers every section
            if not queue or (limit is not None and n >= limit):
                continue
            url = queue.popleft()
            if counts[section] >= section.max_pages:
                results["over page limit"] += 1
                continue
            if not robots.can_fetch(AGENT, url):
                results["not allowed by robots.txt"] += 1
                continue

            sleep(delay)
            n += 1
            counts[section] += 1
            status, title = "", ""
            try:
                r = fetch(client, url, sleep)
                final = normalize(str(r.url))
                blocked = blocked + 1 if r.status_code == 403 else 0
                if blocked >= 3:
                    raise CrawlStopped("the site is refusing the crawler (403)")
                if r.status_code in (404, 410):
                    status = "removed" if not dry_run and remove_page(url) else "missing"
                elif r.status_code != 200:
                    status = f"error {r.status_code}"
                elif "html" not in r.headers.get("content-type", ""):
                    status = "not a web page"
                elif final is None or not in_section(final, section):
                    if not dry_run:
                        remove_page(url)
                    status = "redirects elsewhere"
                elif final != url and final in seen:
                    if not dry_run:
                        remove_page(url)
                    status = "duplicate"
                else:
                    seen.add(final)
                    for link in page_links(r.text):
                        found = normalize(link, final)
                        if found and found not in seen and in_section(found, section):
                            seen.add(found)
                            queue.append(found)
                    title, text = page_text(r.text)
                    if len(text) < MIN_TEXT:
                        if not dry_run:
                            remove_page(final)
                        status = "almost no text"
                    else:
                        if out:
                            name = final.removeprefix(SITE).strip("/").replace("/", "__")
                            (out / f"{name}.txt").write_text(f"{title}\n{final}\n\n{text}\n",
                                                             encoding="utf-8")
                        status = ("read" if dry_run
                                  else save_page(final, section, title, text))
            except httpx.HTTPError as e:
                status = f"failed ({type(e).__name__})"
            results[status] += 1
            print(f"[{n}, {sum(map(len, queues.values()))} left] {status:<10} {title or url}")
    return results


def finish(budget):
    try:
        done, left = embed_pending(budget)
    except llm.LLMError as e:
        raise SystemExit(f"Stopped: {e}. Try again with --embed-only.") from e
    print(f"embedded {done} chunks, {left} still waiting")
    if left:
        print("Run this tomorrow to continue: python -m server.crawl --embed-only")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, help="stop after this many pages")
    parser.add_argument("--section", choices=[s.name for s in SECTIONS])
    parser.add_argument("--dry-run", action="store_true",
                        help="only save text to crawl_pages/, don't touch the database or Gemini")
    parser.add_argument("--embed-only", action="store_true",
                        help="don't crawl, just embed pages that are still waiting")
    parser.add_argument("--embed-budget", type=int, default=800,
                        help="most chunks to embed in one run (default 800)")
    args = parser.parse_args()

    out = Path("crawl_pages")
    out.mkdir(exist_ok=True)
    if not args.dry_run:
        with db.connect() as conn:
            db.create_tables(conn)
        remove_skipped()
    if args.embed_only:
        finish(args.embed_budget)
        return
    sections = [s for s in SECTIONS if args.section in (None, s.name)]
    try:
        with httpx.Client(headers={"User-Agent": AGENT}, follow_redirects=True,
                          timeout=30) as client:
            results = crawl(client, sections, args.limit, args.dry_run, out)
    except KeyboardInterrupt:
        print("\nStopped. Finished pages are saved, so you can just run it again.")
        return
    except (CrawlStopped, llm.LLMError, httpx.HTTPError) as e:
        raise SystemExit(f"\nStopped: {e}\nFinished pages are saved.") from e
    print("\ndone: " + ", ".join(f"{v} {k}" for k, v in results.most_common()))
    if not args.dry_run:
        finish(args.embed_budget)


if __name__ == "__main__":
    main()
