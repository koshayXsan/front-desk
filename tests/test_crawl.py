"""The crawler against a small fake website."""
import httpx
import pytest

from server import config, crawl, db, llm
from server.pages import chunk_page, page_text
from server.sections import Section
from tests.test_server import TEST_DB, fake_vector, rows

needs_db = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")
PARKING = Section("parking", ("/parking",))
ROBOTS = "User-agent: *\nCrawl-delay: 12\nDisallow: /parking/private\n"
FILLER = "<p>" + "Students must buy a permit before parking on campus. " * 6 + "</p>"


def html(title, body, links=""):
    return (f"<html><head><title>{title} | CSULB</title></head><body><header>Site menu</header>"
            f"<nav>{links}</nav><main><h1>{title}</h1>{body}{FILLER}</main>"
            f"<footer>Footer junk</footer></body></html>")


class FakeSite:
    def __init__(self):
        self.asked, self.waits = [], []
        self.pages = {
            "/parking": html("Parking", "<p>Start here</p>",
                '<a href="/parking/permits/?utm=1#top">a</a><a href="http://csulb.edu/parking/permits">b</a>'
                '<a href="/parking/private">c</a><a href="/parking/map.pdf">d</a>'
                '<a href="/parking/news/old">e</a><a href="https://evil.com/parking">f</a>'
                '<a href="/library">g</a><a href="/parking/gone">h</a>'),
            "/parking/permits": html("Permits", "<p>Permits cost $250.</p>"),
        }

    def handle(self, request):
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        self.asked.append(path)
        page = self.pages.get(path)
        if isinstance(page, httpx.Response):
            return page
        return httpx.Response(200 if page else 404, html=page or "nope")

    def run(self, **kwargs):
        self.asked.clear()
        client = httpx.Client(transport=httpx.MockTransport(self.handle), follow_redirects=True)
        return crawl.crawl(client, [PARKING], sleep=self.waits.append, **kwargs)


@pytest.fixture
def site():
    return FakeSite()


@pytest.fixture
def database(monkeypatch):
    calls = []

    def embed(items):
        calls.append(len(items))
        return [fake_vector(t) for _, t in items]
    monkeypatch.setattr(llm, "embed_documents", embed)
    with db.connect() as conn:
        conn.execute("DROP TABLE IF EXISTS chunks, documents, questions, page_changes")
        db.create_tables(conn)
    return calls


def test_follows_the_rules(site):
    site.run(dry_run=True)
    # each page once, nothing private, no files, news, other sections or other sites
    assert site.asked == ["/parking", "/parking/permits", "/parking/gone"]
    assert site.waits == [12, 12, 12]


def test_old_years_are_skipped():
    from datetime import date

    from server.sections import skip
    page = "/student-records/fall-{}-major-specific-degree-requirements"
    assert skip(page.format(2025), date(2026, 12, 22))
    assert not skip(page.format(2026), date(2026, 12, 22))
    assert not skip(page.format(2026), date(2027, 3, 1))  # still the same school year
    assert skip(page.format(2026), date(2027, 9, 1))
    assert not skip("/student-records/tuition-and-fees")


@needs_db
def test_saved_pages_that_are_now_skipped_get_removed(site, database):
    site.run()
    old = crawl.SITE + "/student-records/fall-2019-major-specific-degree-requirements"
    crawl.save_page(old, PARKING, "Old", "Old rules. " * 30)
    crawl.remove_skipped()
    assert len(rows("SELECT 1 AS x FROM documents")) == 2


def test_limit(site):
    site.run(dry_run=True, limit=1)
    assert site.asked == ["/parking"]


def test_stops_when_blocked(site):
    site.pages = {p: httpx.Response(403) for p in ["/parking", "/parking/a", "/parking/b"]}
    three = Section("parking", ("/parking", "/parking/a", "/parking/b"))
    client = httpx.Client(transport=httpx.MockTransport(site.handle))
    with pytest.raises(crawl.CrawlStopped):
        crawl.crawl(client, [three], dry_run=True, sleep=site.waits.append)


@needs_db
def test_only_changed_pages_are_updated(site, database):
    assert site.run()["new"] == 2
    done, left = crawl.embed_pending(100)
    assert (done, left) == (2, 0)
    assert site.run()["same"] == 2
    assert crawl.embed_pending(100) == (0, 0)  # nothing sent to Gemini the second time
    assert database == [2]

    site.pages["/parking/permits"] = html("Permits", "<p>Permits cost $275.</p>")
    r = site.run()
    assert (r["changed"], r["same"]) == (1, 1)
    change = rows("SELECT removed, added FROM page_changes")
    assert change == [{"removed": "Permits cost $250.", "added": "Permits cost $275."}]
    text = " ".join(r["text"] for r in rows("SELECT text FROM chunks"))
    assert "$275" in text and "$250" not in text


@needs_db
def test_deleted_pages_are_removed_but_errors_keep_them(site, database):
    site.run()
    good = site.pages["/parking/permits"]
    site.pages["/parking/permits"] = httpx.Response(500)
    site.run()
    assert len(rows("SELECT 1 AS x FROM documents")) == 2
    site.pages["/parking/permits"] = None
    assert site.run()["removed"] == 1
    assert [r["title"] for r in rows("SELECT title FROM documents")] == ["Parking"]
    assert good


@needs_db
def test_changing_model_redoes_embeddings_without_crawling(site, database, monkeypatch):
    site.run()
    crawl.embed_pending(100)
    monkeypatch.setattr(config, "GEMINI_EMBED_MODEL", "newer-model")
    monkeypatch.setattr(config, "LLM_PROVIDER", "gemini")
    assert crawl.embed_pending(100) == (2, 0)


@needs_db
def test_embedding_stops_at_the_limit_and_continues_later(site, database, monkeypatch):
    site.run()
    assert crawl.embed_pending(1) == (1, 1)

    working = llm.embed_documents

    def out_of_quota(items):
        raise llm.DailyLimit("no more today")
    monkeypatch.setattr(llm, "embed_documents", out_of_quota)
    assert crawl.embed_pending(100, sleep=site.waits.append) == (0, 1)
    monkeypatch.setattr(llm, "embed_documents", working)
    assert crawl.embed_pending(100) == (1, 0)


@needs_db
def test_search_falls_back_to_keywords(site, database, monkeypatch):
    from server.search import search
    site.run()
    crawl.embed_pending(1)  # the permits page has no embedding yet
    monkeypatch.setattr(llm, "embed_query", fake_vector)
    with db.connect() as conn:
        assert any("$250" in h["text"] for h in search(conn, "what do permits cost"))

        def out_of_quota(text):
            raise llm.DailyLimit("no more today")
        monkeypatch.setattr(llm, "embed_query", out_of_quota)
        assert any("$250" in h["text"] for h in search(conn, "what do permits cost"))
        assert search(conn, "zzzz") == []


@needs_db
def test_reloading_notes_keeps_crawled_pages(site, database):
    from server.ingest import ingest
    site.run()
    with db.connect() as conn:
        ingest(conn)
        ingest(conn)
    assert rows("SELECT kind, count(*) AS n FROM documents GROUP BY kind ORDER BY kind") == [
        {"kind": "notes", "n": 10}, {"kind": "page", "n": 2}]


def test_page_text():
    title, text = page_text(html("Dates", """
        <h2>Spring</h2><div><button>Fees</button><div>Due <b>Jan 13</b>, 2027.<br>Pay online.</div></div>
        <ul><li>One<ul><li>Inner</li></ul></li><li><p>Two</p></li></ul>
        <table><tr><th>Term</th><th>Price</th></tr><tr><td>Fall</td><td>$1</td></tr></table>
        <p><a href="mailto:park@csulb.edu">Email us</a><!-- hidden --></p><script>bad()</script>"""))
    assert title == "Dates"
    assert text.splitlines()[:9] == ["## Spring", "Fees", "Due Jan 13, 2027. Pay online.", "- One",
        "- Inner", "- Two", "- Term: Fall; Price: $1", "Email us (park@csulb.edu)", text.splitlines()[8]]
    for junk in ("Site menu", "Footer", "bad()", "hidden"):
        assert junk not in text


def test_menu_is_not_saved_when_the_page_is_nearly_empty():
    page = ("<body><div><h2>Campus Life</h2><ul><li>Athletics</li></ul></div>"
            "<main><h1>FAQ</h1><p>Student Housing</p></main></body>")
    assert page_text(page) == ("FAQ", "Student Housing")


def test_staff_lists_are_left_out():
    text = page_text(html("Contact", """<h2>Office</h2><p>Call 562-985-4187</p>
        <h2>Leadership</h2><p>Pat Example Director Pat.Example@csulb.edu</p>
        <p>Sam Sample Manager Sam.Sample@csulb.edu</p><p>Lee Test Buyer Lee.Test@csulb.edu</p>
        <h2>Painters</h2><p>Kim Person Painter</p><p>VACANT Painter</p>
        <h2>Advisor</h2><p>Email Jo Helper at Jo.Helper@csulb.edu</p>"""))[1]
    for name in ("Pat", "Sam Sample", "Lee Test", "Kim", "Leadership", "Painters"):
        assert name not in text
    assert "562-985-4187" in text and "Jo.Helper@csulb.edu" in text  # one contact is useful


def test_same_level_term_headings_become_parents():
    fees = "<h2>Undergraduate Fees</h2><p>Total {}</p><h2>Graduate Fees</h2><p>Total {}</p>"
    text = page_text(html("Tuition", "<h2>Spring 2027:</h2>" + fees.format("$4,376", "$5,000")
                          + "<h2>Fall 2027:</h2>" + fees.format("$4,600", "$5,200")
                          + "<h2>Payment Methods</h2>"))[1]
    chunks = chunk_page("Tuition", text, size=60)
    where = {c.splitlines()[-1]: c.splitlines()[1] for c in chunks}
    assert where["Total $4,376"] == "Spring 2027: > Undergraduate Fees"
    assert where["Total $5,200"] == "Fall 2027: > Graduate Fees"
    assert not any("Fall" in c for c in chunks if "Payment Methods" in c)


def test_chunks_keep_every_line_and_their_headings():
    text = ("## Spring 2027\n### Undergraduate Fees\n"
            + "\n".join(f"- fee {i} " + "x" * 60 for i in range(30))
            + "\n### Graduate Fees\n" + "- grad " + "y" * 500 + "\n## Fall 2026\nOld prices. " + "z" * 400)
    chunks = chunk_page("Tuition", text)
    for c in chunks:
        if "- fee" in c:
            assert c.startswith("Tuition\nSpring 2027 > Undergraduate Fees\n")
        if "- grad" in c:
            assert "Spring 2027 > Graduate Fees" in c
        if "Old prices" in c:
            assert "Spring" not in c
    for i in range(30):
        assert sum(f"- fee {i} " in c for c in chunks) == 1


def test_small_sections_are_joined_and_long_ones_split():
    small = chunk_page("FAQ", "\n".join(f"## Q{i}\nAnswer {i}." for i in range(20)))
    assert len(small) < 5
    assert all(f"Q{i}\nAnswer {i}." in "\n".join(small) for i in range(20))
    assert max(map(len, chunk_page("T", "This is a sentence. " * 200))) < 900
