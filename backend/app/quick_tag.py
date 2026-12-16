"""Quick AI tagging for the playback screen (user request): one tap sends the
current file through a single default provider entry in the background --
no review dialog, no job queue -- and merges whatever the model suggests into
the file's tags, so the viewer can keep watching and come back later to see
(and correct) the result.

It reuses Tag Lab's single-entry run (`tag_lab.run_tag_lab()`: same images,
prompt, timeout and usage accounting), recorded as an `origin='quick'` run in
`tag_lab_runs`. Unlike Tag Lab's apply it only *adds* tags
(`tags.add_scored_tags()`) so hand-picked and user-defined tags survive.

Feedback for judging a model: every later manual add/remove on that file
calls `note_tags_changed()`, which re-records the run's apply outcome --
suggested tags kept / taken out, and vocabulary tags the user had to add
themselves -- through `tag_lab_feedback.record_apply()`, so the numbers
always reflect the file's tags as the user finally left them (within
`FEEDBACK_WINDOW` of the run). User-defined and ad-hoc tags are ignored:
the model never chooses from those pools.

Run state is in memory only (lost on a backend restart; the tags themselves
are persisted): `running`/`done`/`error` per file plus an `unseen` flag that
drives the "new AI tags" dot next to the player's tag button.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import text

from app import provider_entries, tag_lab, tag_lab_feedback, tagging_settings
from app import tags as tags_service

logger = logging.getLogger("app.quick_tag")

# Manual edits after this long no longer move the run's outcome numbers: by
# then the file's tags may have been through a re-tagging job or just been
# curated for other reasons.
FEEDBACK_WINDOW = timedelta(hours=24)

# Network-bound provider calls: a couple at once is plenty for one viewer.
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="quick-tag")
_lock = threading.Lock()
_states: dict[str, dict] = {}


class QuickTagError(Exception):
    """`code`: `file_not_found` or `no_provider_enabled`; the router maps it
    to an HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _idle_state() -> dict:
    return {
        "status": "idle", "unseen": False, "tag_count": 0, "error": None,
        "provider_type": None, "model_name": None,
    }


def get_state(file_id: str) -> dict:
    with _lock:
        return dict(_states.get(file_id) or _idle_state())


def mark_seen(file_id: str) -> dict:
    with _lock:
        state = _states.get(file_id)
        if state is not None:
            state["unseen"] = False
    return get_state(file_id)


def _set_state(file_id: str, **fields) -> None:
    with _lock:
        _states.setdefault(file_id, _idle_state()).update(fields)


def resolve_entry(engine) -> dict:
    """The provider entry quick tagging uses: the one chosen in Settings →
    Tagging if it is still enabled, else the first enabled entry in priority
    order."""
    entries = [entry for entry in provider_entries.list_entries(engine) if entry["enabled"]]
    if not entries:
        raise QuickTagError("no_provider_enabled", "No AI provider is enabled. Configure one in Settings first.")
    chosen_id = tagging_settings.get_settings(engine)["quick_tag_provider_entry_id"]
    return next((entry for entry in entries if entry["id"] == chosen_id), entries[0])


def start(engine, file_id: str) -> dict:
    """Kicks off a background run for `file_id` and returns the state right
    away; a run already in flight for that file is left alone."""
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM files WHERE id = :id"), {"id": file_id}).fetchone()
    if exists is None:
        raise QuickTagError("file_not_found", f"File not found: {file_id}")
    entry = resolve_entry(engine)

    with _lock:
        current = _states.get(file_id)
        if current is not None and current["status"] == "running":
            return dict(current)
        _states[file_id] = {
            **_idle_state(), "status": "running",
            "provider_type": entry["provider_type"], "model_name": entry["vision_model"],
        }
        started = dict(_states[file_id])
    _executor.submit(run_quick_tag, engine, file_id, entry)
    return started


def run_quick_tag(engine, file_id: str, entry: dict) -> None:
    """The background body of `start()`; never raises (failures land in the
    file's state). Public so tests can run it synchronously."""
    try:
        settings = tagging_settings.get_settings(engine)
        limit, min_score = settings["top_tag_count"], settings["min_tag_score"]
        result = tag_lab.run_tag_lab(engine, file_id, entry["id"], origin="quick", suggested_limit=limit)
        chosen = [tag for tag in result["tags"] if tagging_settings.passes_min_score(tag["score"], min_score)][:limit]
        added = tags_service.add_scored_tags(
            engine,
            file_id,
            [
                {
                    "id": tag["tag_id"], "score": tag["score"],
                    "provider_name": result["provider_type"], "model_name": result["model_name"],
                }
                for tag in chosen
            ],
        )
        # Record the starting outcome (everything suggested is kept) before
        # flipping to "done", so a manual edit can never race ahead of it.
        _record_outcome(engine, file_id)
        _set_state(file_id, status="done", unseen=True, tag_count=added, run_id=result["run_id"])
    except tag_lab.TagLabError as err:
        logger.warning("quick tag failed file_id=%s code=%s: %s", file_id, err.code, err.message)
        _set_state(file_id, status="error", unseen=True, error=err.message)
    except Exception as exc:  # noqa: BLE001 - background thread: report, never crash the worker
        logger.exception("quick tag crashed file_id=%s", file_id)
        _set_state(file_id, status="error", unseen=True, error=str(exc) or "Unexpected error")


def _record_outcome(engine, file_id: str) -> None:
    with engine.connect() as conn:
        run = conn.execute(
            text(
                "SELECT id, suggested_tags_json, created_at FROM tag_lab_runs "
                "WHERE file_id = :file_id AND origin = 'quick' ORDER BY created_at DESC LIMIT 1"
            ),
            {"file_id": file_id},
        ).fetchone()
        if run is None:
            return
        if datetime.fromisoformat(run.created_at) < datetime.now(timezone.utc) - FEEDBACK_WINDOW:
            return
        rows = conn.execute(
            text(
                """
                SELECT ft.tag_id, ft.assigned_at, tc.is_ai_vocabulary
                FROM file_tags ft JOIN tag_catalog tc ON tc.id = ft.tag_id
                WHERE ft.file_id = :file_id AND ft.score > 0
                """
            ),
            {"file_id": file_id},
        ).all()

    suggested_ids = {tag["tag_id"] for tag in json.loads(run.suggested_tags_json)}
    applied_ids = set()
    for row in rows:
        if row.tag_id in suggested_ids:
            applied_ids.add(row.tag_id)
        elif row.is_ai_vocabulary and row.assigned_at > run.created_at:
            # A vocabulary tag the user put on after the run: one the model
            # missed. (Ones already on the file beforehand are not its miss.)
            applied_ids.add(row.tag_id)
    tag_lab_feedback.record_apply(engine, run.id, list(applied_ids))


def note_tags_changed(engine, file_id: str) -> None:
    """Hook for every manual tag add/remove on a file: refreshes the outcome
    of its latest quick run, if any. Best-effort -- statistics must never
    fail the edit that triggered them."""
    if get_state(file_id)["status"] == "running":
        return
    try:
        _record_outcome(engine, file_id)
    except Exception:  # noqa: BLE001
        logger.exception("quick tag outcome update failed file_id=%s", file_id)
