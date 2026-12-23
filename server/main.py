"""Web app.   uvicorn server.main:app --reload"""
import hashlib
import hmac
import logging
import os
import time
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from server import admin, alerts, chat, config, db, llm

log = logging.getLogger("campus-bot")
app = FastAPI(title="Front Desk", docs_url="/docs", redoc_url=None)
app.include_router(admin.router)
PAGE = Path(__file__).parent / "static" / "index.html"


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=3000)


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=config.MAX_QUESTION_CHARS)
    history: list[Message] = Field(default=[], max_length=10)


class FeedbackIn(BaseModel):
    id: UUID
    value: Literal[-1, 1]


def visitor_hash(request):
    """Count questions per visitor per day without storing anyone's IP."""
    ip = request.client.host if request.client else "unknown"
    if os.getenv("VERCEL"):  # only trust this header when Vercel is the one setting it
        ip = request.headers.get("x-real-ip", ip)
    msg = f"{date.today()}|{ip}".encode()
    return hmac.new(config.HASH_SECRET.encode(), msg, hashlib.sha256).hexdigest()[:24]


def start_question(conn, visitor, question):
    """Check the daily limits, then save the question so it counts even if the model fails."""
    used = conn.execute(
        "SELECT count(*) AS total, count(*) FILTER (WHERE visitor = %s) AS mine "
        "FROM questions WHERE asked_at > now() - interval '1 day'", (visitor,)).fetchone()
    if used["mine"] >= config.DAILY_LIMIT_PER_VISITOR:
        raise HTTPException(429, "You've hit today's question limit. Try again tomorrow.")
    if used["total"] >= config.DAILY_LIMIT_TOTAL:
        raise HTTPException(429, "The bot has hit its limit for today. Try again tomorrow.")
    row = conn.execute(
        "INSERT INTO questions (visitor, question, status, model) "
        "VALUES (%s, %s, 'pending', %s) RETURNING id",
        (visitor, question, config.chat_model())).fetchone()
    conn.commit()
    return row["id"]


@app.exception_handler(psycopg.OperationalError)
async def database_down(request, exc):
    log.error("database error: %s", type(exc).__name__)
    return JSONResponse({"detail": "The bot is having trouble right now. Try again soon."}, 503)


@app.get("/", include_in_schema=False)
def page():
    return FileResponse(PAGE)


@app.get("/health")
def health():
    return {"ok": True, "model": config.chat_model()}


@app.post("/api/chat")
def ask(body: ChatIn, request: Request, later: BackgroundTasks):
    question = chat.redact(body.question.strip())
    if not question:
        raise HTTPException(422, "Type a question first.")
    history = [{"role": m.role, "content": chat.redact(m.content)} for m in body.history]
    start = time.monotonic()

    with db.connect() as conn:
        qid = start_question(conn, visitor_hash(request), question)
        try:
            reply = chat.ask(conn, question, history)
        except llm.LLMError as e:
            log.error("model error: %s", e)
            # The reason shows on /admin. The student only gets a general message.
            conn.execute("UPDATE questions SET status = 'error', answer = %s WHERE id = %s",
                         (str(e), qid))
            conn.commit()
            busy = isinstance(e, llm.RateLimited)
            raise HTTPException(503, "Too many questions at once. Wait a minute and try again."
                                if busy else "The bot couldn't answer just now. Try again.") from e
        conn.execute(
            "UPDATE questions SET search_query = %s, answer = %s, status = %s, sources = %s, "
            "latency_ms = %s WHERE id = %s",
            (reply.query, reply.text, reply.status, [s["url"] for s in reply.sources],
             int((time.monotonic() - start) * 1000), qid))

    if reply.status == "not_found":
        later.add_task(alerts.alert, qid, "not_found")
    return {"id": qid, "answer": reply.text, "status": reply.status, "sources": reply.sources}


@app.post("/api/feedback", status_code=204)
def feedback(body: FeedbackIn, later: BackgroundTasks):
    with db.connect() as conn:
        done = conn.execute("UPDATE questions SET feedback = %s WHERE id = %s",
                            (body.value, body.id)).rowcount
    if not done:
        raise HTTPException(404, "Unknown question.")
    if body.value == -1:
        later.add_task(alerts.alert, body.id, "wrong")
