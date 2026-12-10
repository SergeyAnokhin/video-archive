"""Tuning-preview sessions: the short comparison clips of the tuning window.

The "preview fragments" mode of the tuning dialog encodes a few seconds of a
file once per parameter set (`jobs/tune_preview.py`) into
`tune-preview_<stem>.<suffix>.s<start>-d<dur>.mp4` next to the original, so the
window can play them side by side. The clips are scratch data: they are
removed when the window closes (`close_session()`), and whatever survives a
crash, a restart or a killed tab is reported as *leftovers* until the user
deletes it (`list_leftovers()` / `delete_leftovers()`).

A session lives in memory only. It is alive while the window keeps pinging it
(`touch()`, every minute) -- a session nobody has pinged for `SESSION_TTL`
counts as abandoned, and a backend restart forgets every session, so their
clips become leftovers.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy import bindparam, text

from app import file_ops
from app.jobs import service
from app.sources import get_source_access

SESSION_TTL_SECONDS = 600.0

_LIKE_PREFIX = "tune-preview\\_%"


@dataclass
class _Session:
    file_id: str
    last_seen: float
    clip_paths: set[str] = field(default_factory=set)
    job_ids: set[str] = field(default_factory=set)
    closed: bool = False


_sessions: dict[str, _Session] = {}
_lock = threading.Lock()


def _is_alive(session: _Session, now: float) -> bool:
    return not session.closed and now - session.last_seen < SESSION_TTL_SECONDS


def create_session(file_id: str) -> str:
    session_id = str(uuid.uuid4())
    with _lock:
        _sessions[session_id] = _Session(file_id=file_id, last_seen=time.monotonic())
    return session_id


def session_exists(session_id: str) -> bool:
    with _lock:
        session = _sessions.get(session_id)
        return session is not None and not session.closed


def session_file_id(session_id: str) -> str | None:
    with _lock:
        session = _sessions.get(session_id)
        return session.file_id if session is not None and not session.closed else None


def touch(session_id: str) -> bool:
    """Heartbeat. False for an unknown/closed session."""
    with _lock:
        session = _sessions.get(session_id)
        if session is None or session.closed:
            return False
        session.last_seen = time.monotonic()
        return True


def is_closed(session_id: str) -> bool:
    with _lock:
        session = _sessions.get(session_id)
        return session is None or session.closed


def register_job(session_id: str, job_id: str) -> None:
    with _lock:
        session = _sessions.get(session_id)
        if session is not None:
            session.job_ids.add(job_id)


def register_clip_path(session_id: str, rel_path: str) -> None:
    """Called *before* the clip is committed, so it never shows up as a
    leftover in the gap between landing on the source and being recorded."""
    with _lock:
        session = _sessions.get(session_id)
        if session is not None:
            session.clip_paths.add(rel_path)


def clip_paths(session_id: str) -> list[str]:
    with _lock:
        session = _sessions.get(session_id)
        return sorted(session.clip_paths) if session is not None else []


def _active_source_rows(engine, paths: list[str]):
    if not paths:
        return []
    with engine.connect() as conn:
        return conn.execute(
            text(
                """
                SELECT f.id, f.relative_path, f.file_name, f.size_bytes
                FROM files f JOIN sources s ON s.id = f.source_id
                WHERE s.is_active = 1 AND f.relative_path IN :paths
                """
            ).bindparams(bindparam("paths", expanding=True)),
            {"paths": paths},
        ).fetchall()


def session_clips(engine, session_id: str) -> list[dict]:
    """The session's clips that exist as `files` rows, for the player tiles."""
    rows = _active_source_rows(engine, clip_paths(session_id))
    return [
        {
            "file_id": row.id,
            "relative_path": row.relative_path,
            "file_name": row.file_name,
            "size_bytes": row.size_bytes,
        }
        for row in rows
    ]


def _remove_clip(engine, rel_path: str) -> bool:
    """Deletes one clip (file + DB row). True on success or when it was
    already gone."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT f.id FROM files f JOIN sources s ON s.id = f.source_id
                WHERE s.is_active = 1 AND f.relative_path = :rel
                """
            ),
            {"rel": rel_path},
        ).fetchone()
    try:
        if row is not None:
            file_ops.delete_file(engine, row.id)
            return True
        # No row (the job was stopped between commit and upsert): remove the
        # bare file if it landed.
        with engine.connect() as conn:
            source = conn.execute(text("SELECT * FROM sources WHERE is_active = 1")).fetchone()
        if source is None:
            return True
        access = get_source_access(source)
        if access.exists(rel_path):
            access.remote_remove(rel_path)
        return True
    except Exception:  # noqa: BLE001 - one undeletable clip must not stop the rest; it stays a leftover
        return False


def remove_clip_if_closed(engine, session_id: str, rel_path: str) -> bool:
    """Called by the job right after it committed a clip: if the window was
    closed meanwhile, the clip is removed again at once. True when removed."""
    if not is_closed(session_id):
        return False
    _remove_clip(engine, rel_path)
    return True


def close_session(engine, session_id: str) -> dict | None:
    """Cancels the session's jobs and deletes its clips. `None` for an unknown
    session (already closed, or the backend restarted -- the leftovers
    endpoint will find whatever is still on disk)."""
    with _lock:
        session = _sessions.get(session_id)
        if session is None:
            return None
        session.closed = True
        job_ids = list(session.job_ids)
        paths = sorted(session.clip_paths)

    for job_id in job_ids:
        try:
            service.cancel_job(engine, job_id)
        except service.JobConflictError:
            pass  # already finished

    deleted = 0
    failed = 0
    for rel_path in paths:
        if _remove_clip(engine, rel_path):
            deleted += 1
        else:
            failed += 1
    if failed == 0:
        with _lock:
            _sessions.pop(session_id, None)
    return {"deleted": deleted, "failed": failed}


def _live_paths() -> set[str]:
    now = time.monotonic()
    with _lock:
        paths: set[str] = set()
        for session in _sessions.values():
            if _is_alive(session, now):
                paths |= session.clip_paths
        return paths


def _leftover_rows(engine) -> list:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT f.id, f.relative_path, f.file_name, f.size_bytes
                FROM files f JOIN sources s ON s.id = f.source_id
                WHERE s.is_active = 1 AND f.file_name LIKE :prefix ESCAPE '\\'
                ORDER BY f.relative_path
                """
            ),
            {"prefix": _LIKE_PREFIX},
        ).fetchall()
    live = _live_paths()
    return [row for row in rows if row.relative_path not in live]


def list_leftovers(engine) -> dict:
    rows = _leftover_rows(engine)
    return {
        "count": len(rows),
        "total_bytes": sum(row.size_bytes or 0 for row in rows),
        "sample": [row.relative_path for row in rows[:10]],
    }


def delete_leftovers(engine) -> dict:
    deleted = 0
    failed = 0
    for row in _leftover_rows(engine):
        if _remove_clip(engine, row.relative_path):
            deleted += 1
        else:
            failed += 1
    return {"deleted": deleted, "failed": failed}
