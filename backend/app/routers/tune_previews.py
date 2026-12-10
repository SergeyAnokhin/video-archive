"""Tuning-preview sessions and leftover clips (`app/tune_preview.py`): the
bookkeeping around the tuning window's "preview fragments" mode. The encoding
itself is the `tune_preview` job (`POST /api/jobs/tune-preview`)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app import tune_preview
from app.db import get_engine
from app.source_access import get_active_source_or_404

router = APIRouter()


def _session_not_found(session_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "error": {"code": "tune_session_not_found", "message": f"Tuning session not found: {session_id}"}
        },
    )


class CreateSessionRequest(BaseModel):
    file_id: str


@router.post("/tune-previews/sessions")
def create_session(body: CreateSessionRequest):
    engine = get_engine()
    with engine.connect() as conn:
        get_active_source_or_404(conn)
        row = conn.execute(text("SELECT id FROM files WHERE id = :id"), {"id": body.file_id}).fetchone()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "file_not_found", "message": f"File not found: {body.file_id}"}},
        )
    return {"session_id": tune_preview.create_session(body.file_id)}


@router.get("/tune-previews/sessions/{session_id}")
def get_session(session_id: str):
    """The session's clips so far; also the window's heartbeat."""
    if not tune_preview.touch(session_id):
        raise _session_not_found(session_id)
    return {"clips": tune_preview.session_clips(get_engine(), session_id)}


@router.delete("/tune-previews/sessions/{session_id}")
def close_session(session_id: str):
    """Cancels the session's jobs and deletes its clips. An unknown session is
    not an error (the window may be closing after a backend restart): anything
    left on disk is reported by `GET /tune-previews/leftovers`."""
    result = tune_preview.close_session(get_engine(), session_id)
    return result or {"deleted": 0, "failed": 0}


@router.get("/tune-previews/leftovers")
def get_leftovers():
    return tune_preview.list_leftovers(get_engine())


@router.post("/tune-previews/leftovers/delete")
def delete_leftovers():
    return tune_preview.delete_leftovers(get_engine())
