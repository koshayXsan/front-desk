"""Admin page and Power Automate alerts."""
import httpx
import pytest

from server import alerts, config
from tests.test_server import client, fake_llm, needs_db, rows  # noqa: F401

PASSWORD = "a-long-test-password"
PATHS = ["/admin", "/api/admin/overview", "/api/admin/questions"]


@pytest.fixture
def admin(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ADMIN_PASSWORD", PASSWORD)
    return client


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def post(url, json, timeout):
        calls.append(json)
        return httpx.Response(202, request=httpx.Request("POST", url))
    monkeypatch.setattr(config, "ALERT_WEBHOOK_URL", "https://example.com/secret")
    monkeypatch.setattr(alerts.httpx, "post", post)
    return calls


def ask(c, llm, question, status="not_found"):
    llm.reply = {"status": status, "answer": "An answer.", "sources": [1]}
    return c.post("/api/chat", json={"question": question}).json()["id"]


@needs_db
@pytest.mark.parametrize("path", PATHS)
def test_admin_needs_the_password(admin, monkeypatch, path):
    assert admin.get(path).status_code == 401
    assert admin.get(path, auth=("x", "wrong")).status_code == 401
    assert admin.get(path, auth=("x", PASSWORD)).status_code == 200
    for weak in ("", "short"):  # not set up properly means closed, not open
        monkeypatch.setattr(config, "ADMIN_PASSWORD", weak)
        assert admin.get(path, auth=("x", weak)).status_code == 404


@needs_db
def test_marking_handled_needs_the_password(admin, fake_llm):  # noqa: F811
    qid = ask(admin, fake_llm, "where is the library")
    body = {"id": qid, "handled": True}
    assert admin.post("/api/admin/handled", json=body).status_code == 401
    assert rows("SELECT handled FROM questions") == [{"handled": False}]


@needs_db
def test_todo_list(admin, fake_llm):  # noqa: F811
    login = ("x", PASSWORD)
    missed = ask(admin, fake_llm, "where is the library")
    wrong = ask(admin, fake_llm, "when do classes start", "answered")
    ask(admin, fake_llm, "last day to drop", "answered")
    admin.post("/api/feedback", json={"id": wrong, "value": -1})

    def ids(show):
        return {q["id"] for q in admin.get(f"/api/admin/questions?show={show}", auth=login).json()}
    assert ids("todo") == {missed, wrong}
    assert (ids("unanswered"), ids("wrong"), len(ids("all"))) == ({missed}, {wrong}, 3)

    admin.post("/api/admin/handled", json={"id": missed, "handled": True}, auth=login)
    assert ids("todo") == {wrong}
    d = admin.get("/api/admin/overview", auth=login).json()
    assert (d["todo"], d["week"]["asked"], d["week"]["unanswered"]) == (1, 3, 1)


@needs_db
def test_alerts_are_sent_once(client, fake_llm, sent):  # noqa: F811
    missed = ask(client, fake_llm, "where is the library")
    assert [m["question"] for m in sent] == ["where is the library"]
    client.post("/api/feedback", json={"id": missed, "value": -1})
    assert len(sent) == 1  # staff already know about this one

    good = ask(client, fake_llm, "last day to drop", "answered")
    client.post("/api/feedback", json={"id": good, "value": 1})
    assert len(sent) == 1
    for _ in range(2):
        client.post("/api/feedback", json={"id": good, "value": -1})
    assert len(sent) == 2 and "marked this wrong" in sent[1]["reason"]


@needs_db
def test_broken_webhook_does_not_break_the_bot(client, fake_llm, monkeypatch, caplog):  # noqa: F811
    def post(url, json, timeout):
        raise httpx.ConnectError(f"cannot reach {url}")
    monkeypatch.setattr(config, "ALERT_WEBHOOK_URL", "https://example.com/secret")
    monkeypatch.setattr(alerts.httpx, "post", post)
    assert ask(client, fake_llm, "where is the library")
    assert rows("SELECT alerted_at FROM questions") == [{"alerted_at": None}]
    assert "secret" not in caplog.text


@needs_db
def test_nothing_is_sent_without_a_link(client, fake_llm, sent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ALERT_WEBHOOK_URL", "")
    ask(client, fake_llm, "where is the library")
    assert sent == []


@needs_db
def test_alerts_stop_at_the_daily_limit(client, fake_llm, sent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ALERTS_PER_DAY", 2)
    for i in range(4):
        ask(client, fake_llm, f"where is library number {i}")
    assert len(sent) == 2
