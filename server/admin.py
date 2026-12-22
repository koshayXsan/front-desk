"""Private page at /admin: what people ask, what went wrong, what changed on csulb.edu."""
import secrets
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from server import config, db

PAGE = Path(__file__).parent / "static" / "admin.html"
FILTERS = {
    "todo": "(status IN ('not_found', 'error') OR feedback = -1) AND NOT handled",
    "unanswered": "status = 'not_found'",
    "wrong": "feedback = -1",
    "all": "true",
}


def check_password(login: Annotated[HTTPBasicCredentials, Depends(HTTPBasic())]):
    # No password set, or a short one, means the page is off. Never open by accident.
    if len(config.ADMIN_PASSWORD) < 12:
        raise HTTPException(404)
    if not secrets.compare_digest(login.password.encode(), config.ADMIN_PASSWORD.encode()):
        raise HTTPException(401, "Wrong password.", {"WWW-Authenticate": "Basic"})


router = APIRouter(dependencies=[Depends(check_password)], include_in_schema=False)
PRIVATE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "X-Frame-Options": "DENY"}


@router.get("/admin")
def page():
    return FileResponse(PAGE, headers=PRIVATE)


@router.get("/api/admin/overview")
def overview():
    with db.connect() as conn:
        week = conn.execute(
            "SELECT count(*) AS asked, count(*) FILTER (WHERE status = 'not_found') AS unanswered, "
            "count(*) FILTER (WHERE feedback = -1) AS wrong, "
            "count(*) FILTER (WHERE feedback = 1) AS right, "
            "count(*) FILTER (WHERE status = 'error') AS errors, "
            "round((percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) / 1000)::numeric, 1)"
            "::float AS seconds "
            "FROM questions WHERE asked_at > now() - interval '7 days'").fetchone()
        pages = conn.execute(
            "SELECT count(*) AS pages, max(checked_at) AS checked, "
            "(SELECT count(*) FROM chunks) AS chunks, "
            "(SELECT count(*) FROM chunks WHERE embedding IS NULL) AS waiting "
            "FROM documents WHERE kind = 'page'").fetchone()
        changes = conn.execute("SELECT changed_at, url, title, removed, added FROM page_changes "
                               "ORDER BY changed_at DESC LIMIT 20").fetchall()
        todo = conn.execute(f"SELECT count(*) AS n FROM questions WHERE {FILTERS['todo']}")
        return {"week": week, "todo": todo.fetchone()["n"], "pages": pages, "changes": changes}


@router.get("/api/admin/questions")
def questions(show: Literal["todo", "unanswered", "wrong", "all"] = "todo"):
    with db.connect() as conn:
        return conn.execute(
            "SELECT id, asked_at, question, search_query, answer, status, sources, feedback, "
            f"handled, alerted_at FROM questions WHERE {FILTERS[show]} "
            "ORDER BY asked_at DESC LIMIT 100").fetchall()


class Handled(BaseModel):
    id: UUID
    handled: bool


@router.post("/api/admin/handled", status_code=204)
def set_handled(body: Handled):
    with db.connect() as conn:
        conn.execute("UPDATE questions SET handled = %s WHERE id = %s", (body.handled, body.id))
