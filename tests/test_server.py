"""Tests for the new version. The AI model is faked, so no keys are needed.

Database tests need TEST_DATABASE_URL to point at an empty Postgres with pgvector.
They wipe its tables, so never use the real database.
"""
import hashlib
import os
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from server import chat, config, db, llm, main
from server.ingest import DOCS, chunk, ingest, parse

TEST_DB = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")


def fake_vector(text):
    """Bag of words, so texts that share words end up close together."""
    v = [0.0] * config.EMBED_DIM
    for w in re.findall(r"[a-z]{3,}", text.lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % config.EMBED_DIM] += 1
    v[0] += 0.01
    return v


@pytest.fixture
def fake_llm(monkeypatch):
    """Records every prompt. Set fake.reply or fake.error to control what comes back."""
    class Fake:
        def __init__(self):
            self.reply = {"status": "answered", "answer": "Feb 3.", "sources": [1]}
            self.rewrite = {"kind": "question",
                            "question": "what is the withdrawal limit for undergraduates"}
            self.error = None
            self.prompts = []

        def generate(self, system, prompt, schema):
            self.prompts.append(prompt)
            if self.error:
                raise self.error
            if schema is chat.REWRITE_SCHEMA:
                return self.rewrite
            return self.reply

    fake = Fake()
    monkeypatch.setattr(llm, "generate_json", fake.generate)
    monkeypatch.setattr(llm, "embed_query", fake_vector)
    monkeypatch.setattr(llm, "embed_documents", lambda items: [fake_vector(t) for _, t in items])
    return fake


@pytest.fixture
def client(fake_llm, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DB)
    with db.connect() as conn:
        conn.execute("DROP TABLE IF EXISTS chunks, documents, questions, page_changes")
        db.create_tables(conn)
        ingest(conn)
    return TestClient(main.app)


def rows(sql):
    with db.connect() as conn:
        return conn.execute(sql).fetchall()


def test_every_doc_has_a_title_and_link():
    for path in DOCS.glob("*.txt"):
        title, url, retrieved, body = parse(path.read_text(encoding="utf-8"))
        assert title and retrieved and body
        assert url.startswith("https://www.csulb.edu/")
        assert "Source:" not in body


def test_chunks_keep_lines_whole():
    body = "\n".join(f"line {i} " + "x" * 50 for i in range(40))
    chunks = chunk("Title", body)
    assert len(chunks) > 1
    for c in chunks:
        assert c.startswith("Title\n")
        assert set(c.splitlines()[1:]) <= set(body.splitlines())


def test_redact():
    text = chat.redact("I'm 012345678, me@csulb.edu, call 562-985-5471")
    assert "012345678" not in text and "@" not in text
    assert "562-985-5471" in text


@needs_db
def test_answer_uses_real_links(client, fake_llm):
    fake_llm.reply = {"status": "answered", "answer": "Feb 3.", "sources": [1, 1, 99]}
    r = client.post("/api/chat", json={"question": "last day to drop a class"}).json()
    assert r["answer"] == "Feb 3."
    assert len(r["sources"]) == 1  # no repeats, and made-up number 99 is ignored
    assert r["sources"][0]["url"].startswith("https://www.csulb.edu/")
    assert rows("SELECT status FROM questions") == [{"status": "answered"}]


@needs_db
@pytest.mark.parametrize("mode", ["hybrid", "vector"])
def test_search_finds_the_right_doc(client, monkeypatch, mode):
    from server.search import search
    monkeypatch.setattr(config, "SEARCH_MODE", mode)
    with db.connect() as conn:
        hits = search(conn, "waitlist position time conflict")
    assert hits[0]["source"] == "waitlisting.txt"
    assert len(hits) == config.TOP_K


@needs_db
def test_search_survives_odd_input(client):
    from server.search import search
    with db.connect() as conn:
        for q in ["???", "the", "a & b | !c", "'); DROP TABLE chunks; --"]:
            assert search(conn, q)


@needs_db
@pytest.mark.parametrize("status,text", [("not_found", chat.NOT_FOUND),
                                         ("off_topic", chat.OFF_TOPIC)])
def test_refusals_are_fixed_text(client, fake_llm, status, text):
    fake_llm.reply = {"status": status, "answer": "I made this up", "sources": [1]}
    r = client.post("/api/chat", json={"question": "best pizza"}).json()
    assert (r["answer"], r["sources"]) == (text, [])


@needs_db
def test_follow_up_is_rewritten(client, fake_llm):
    r = client.post("/api/chat", json={"question": "what about undergrads", "history": [
        {"role": "user", "content": "how many units can i withdraw from"},
        {"role": "assistant", "content": "It depends."}]})
    assert r.status_code == 200
    assert "withdrawal limit for undergraduates" in fake_llm.prompts[-1]
    assert rows("SELECT question FROM questions") == [{"question": "what about undergrads"}]


HISTORY = [{"role": "user", "content": "does a W hurt my gpa"},
           {"role": "assistant", "content": "No."}]


@needs_db
@pytest.mark.parametrize("msg,text", [("hey", chat.HELLO), ("Thanks!", chat.THANKS)])
def test_greeting_does_not_repeat_the_last_answer(client, fake_llm, msg, text):
    r = client.post("/api/chat", json={"question": msg, "history": HISTORY}).json()
    assert (r["answer"], r["status"], r["sources"]) == (text, "small_talk", [])
    assert fake_llm.prompts == []  # answered without calling the model


@needs_db
def test_small_talk_spotted_by_the_model(client, fake_llm):
    fake_llm.rewrite = {"kind": "small_talk", "question": ""}
    r = client.post("/api/chat", json={"question": "haha nice one", "history": HISTORY}).json()
    assert (r["answer"], r["status"]) == (chat.HELLO_AGAIN, "small_talk")
    fake_llm.rewrite = {"kind": "about_bot", "question": ""}
    r = client.post("/api/chat", json={"question": "what are u doing", "history": HISTORY}).json()
    assert r["answer"] == chat.ABOUT


@needs_db
def test_recent_shows_the_rewritten_question(client):
    from server.recent import recent
    client.post("/api/chat", json={"question": "what about undergrads", "history": HISTORY})
    with db.connect() as conn:
        row = recent(conn)[0]
    assert row["question"] == "what about undergrads"
    assert "withdrawal limit" in row["search_query"]


@needs_db
def test_no_search_results(client, fake_llm, monkeypatch):
    def out_of_quota(text):
        raise llm.DailyLimit("no more today")
    monkeypatch.setattr(llm, "embed_query", out_of_quota)
    fake_llm.reply = {"status": "small_talk", "answer": "", "sources": []}
    assert client.post("/api/chat", json={"question": "woha yoo"}).json()["answer"] == chat.HELLO
    # with nothing to read, an "answer" can only be made up
    fake_llm.reply = {"status": "answered", "answer": "Made up.", "sources": [1]}
    r = client.post("/api/chat", json={"question": "zzzz qqqq"}).json()
    assert (r["answer"], r["sources"]) == (chat.UNCLEAR, [])
    fake_llm.reply = {"status": "not_found", "answer": "", "sources": []}
    assert client.post("/api/chat", json={"question": "oyyoyy"}).json()["status"] == "unclear"


@needs_db
def test_daily_limit(client, monkeypatch):
    monkeypatch.setattr(config, "DAILY_LIMIT_PER_VISITOR", 2)
    codes = [client.post("/api/chat", json={"question": "drop a class"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


@needs_db
def test_model_failure_is_logged_and_hidden(client, fake_llm):
    fake_llm.error = llm.LLMError("secret detail")
    r = client.post("/api/chat", json={"question": "drop a class"})
    assert r.status_code == 503 and "secret" not in r.text
    assert rows("SELECT status, answer FROM questions") == [
        {"status": "error", "answer": "secret detail"}]  # only on the admin page


@needs_db
def test_switching_models_without_reloading_is_an_error(client, monkeypatch):
    monkeypatch.setattr(config, "GEMINI_EMBED_MODEL", "some-other-model")
    monkeypatch.setattr(config, "LLM_PROVIDER", "gemini")
    r = client.post("/api/chat", json={"question": "last day to drop"})
    assert r.status_code == 503


@needs_db
def test_feedback(client):
    qid = client.post("/api/chat", json={"question": "drop a class"}).json()["id"]
    assert client.post("/api/feedback", json={"id": qid, "value": -1}).status_code == 204
    assert rows("SELECT feedback FROM questions") == [{"feedback": -1}]
    assert client.post("/api/feedback", json={"id": qid, "value": 5}).status_code == 422
    unknown = "00000000-0000-0000-0000-000000000000"
    assert client.post("/api/feedback", json={"id": unknown, "value": 1}).status_code == 404


@needs_db
def test_student_id_is_never_saved(client, fake_llm):
    client.post("/api/chat", json={"question": "my id is 012345678, do i have a hold"})
    assert "012345678" not in rows("SELECT question FROM questions")[0]["question"]
    assert "012345678" not in fake_llm.prompts[-1]


@needs_db
def test_failed_ingest_keeps_old_data(client, monkeypatch):
    def broken(items):
        raise llm.RateLimited("limit")
    monkeypatch.setattr(llm, "embed_documents", broken)
    with pytest.raises(llm.RateLimited), db.connect() as conn:
        ingest(conn)
    assert rows("SELECT count(*) AS n FROM documents") == [{"n": 10}]


def test_long_questions_are_rejected():
    r = TestClient(main.app).post("/api/chat", json={"question": "x" * 501})
    assert r.status_code == 422


@needs_db
@pytest.mark.parametrize("msg", ["no", "I don\u2019t have a question", "nvm"])
def test_no_is_left_alone(client, fake_llm, msg):
    r = client.post("/api/chat", json={"question": msg, "history": HISTORY}).json()
    assert r["answer"] == chat.NO_WORRIES
    assert fake_llm.prompts == []


@needs_db
def test_asking_about_a_failed_reply(client, fake_llm):
    fake_llm.rewrite = {"kind": "bot_error", "question": ""}
    r = client.post("/api/chat", json={"question": "error?", "history": HISTORY}).json()
    assert (r["answer"], r["status"], r["sources"]) == (chat.MY_FAULT, "small_talk", [])


@needs_db
def test_vague_message_gets_a_question_back(client, fake_llm):
    fake_llm.reply = {"status": "unclear", "answer": "Financial aid or parking?", "sources": [1]}
    r = client.post("/api/chat", json={"question": "error?"}).json()
    assert (r["answer"], r["status"], r["sources"]) == ("Financial aid or parking?", "unclear", [])


def gemini_error(code, message=""):
    from google.genai import errors
    return errors.APIError(code, {"error": {"code": code, "message": message}})


def flaky(*results):
    """A fake Gemini call that raises or returns each result in turn."""
    left = list(results)

    def call(model):
        call.models.append(model)
        result = left.pop(0)
        if isinstance(result, Exception):
            raise result
        return result
    call.left, call.models = left, []
    return call


def test_short_gemini_failures_are_retried(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    assert llm._gemini_call(flaky(gemini_error(503), httpx.ConnectError("x"), "ok"), "main") == "ok"
    slow = [error("too slow") for error in llm.NETWORK_ERRORS]
    assert llm._gemini_call(flaky(*slow, "ok"), "main") == "ok"
    with pytest.raises(llm.LLMError):
        llm._gemini_call(flaky(*[gemini_error(503)] * 3), "main")


@pytest.mark.parametrize("code,message,error", [
    (400, "", llm.LLMError), (429, "", llm.RateLimited), (429, "PerDay", llm.DailyLimit)])
def test_other_gemini_errors_are_not_retried(code, message, error):
    call = flaky(gemini_error(code, message), "should not get here")
    with pytest.raises(error):
        llm._gemini_call(call, "main")
    assert len(call.left) == 1


def test_broken_json_is_asked_for_again(monkeypatch):
    call = flaky(llm.BadJSON("cut off"), {"status": "answered"})
    monkeypatch.setattr(llm, "_generate_json", lambda *args: call("main"))
    assert llm.generate_json("", "", {}) == {"status": "answered"}


def test_catches_the_errors_google_really_raises():
    """If Google's library changes its network package again, this fails before the site does."""
    from google.genai import _api_client
    package = getattr(_api_client, "httpx2", None) or _api_client.httpx
    assert issubclass(package.ReadTimeout, llm.NETWORK_ERRORS)


@needs_db
def test_failed_embedding_still_gets_an_answer(client, monkeypatch):
    def broken(text):
        raise llm.LLMError("could not reach Gemini")
    monkeypatch.setattr(llm, "embed_query", broken)
    r = client.post("/api/chat", json={"question": "last day to drop a class"})
    assert (r.status_code, r.json()["status"]) == (200, "answered")


@pytest.mark.parametrize("problem", [gemini_error(503), gemini_error(429), gemini_error(429, "PerDay")])
def test_backup_model_steps_in(monkeypatch, problem):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    call = flaky(problem, "ok")
    assert llm._gemini_call(call, "main", backup="backup") == "ok"
    assert call.models == ["main", "backup"]


def test_broken_backup_goes_back_to_the_main_model(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    call = flaky(gemini_error(503), gemini_error(404), "ok")
    assert llm._gemini_call(call, "main", backup="backup") == "ok"
    assert call.models == ["main", "backup", "main"]


@pytest.mark.parametrize("failed", [chat.FAILED, chat.MY_FAULT])
def test_repeating_a_question_after_a_failure_is_a_retry(fake_llm, failed):
    asked = {"role": "user", "content": "okay so what happens then"}
    history = [*HISTORY, asked, {"role": "assistant", "content": failed}]
    chat.standalone_question("Okay so what happens then", history)
    assert failed not in fake_llm.prompts[-1] and "does a W hurt my gpa" in fake_llm.prompts[-1]
    # with nothing before it, there's nothing to fill in
    assert chat.standalone_question(asked["content"], history[2:]) == ("question", asked["content"])


def test_page_and_server_use_the_same_failed_message():
    assert f'"{chat.FAILED}"' in main.PAGE.read_text(encoding="utf-8")


@pytest.mark.parametrize("msg,small", [
    ("how are you", True), ("and how are u this fine day", True), ("Hey, how're you doing today?", True),
    ("how are you calculating my gpa", False), ("how are u supposed to drop a class", False)])
def test_how_are_you(msg, small):
    assert (chat.small_talk(msg) == chat.IM_GOOD) is small


def test_stuck_model_is_not_waited_on_for_long(monkeypatch):
    seen = {}

    class Models:
        def generate_content(self, **kwargs):
            seen.update(kwargs)
            return type("Reply", (), {"text": "{}"})
    monkeypatch.setattr(config, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm, "gemini", lambda: type("Client", (), {"models": Models()}))
    llm.generate_json("", "", {"type": "object"})
    assert seen["config"].http_options.timeout == llm.ANSWER_TIMEOUT_MS
