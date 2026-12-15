"""Image tuning sessions: scratch JPEG variants for the photo Tune window.

Unlike video tuning there is no job and nothing is written next to the
original: variants are small and quick to encode, so `run_variants()` renders
them synchronously into a per-session temp directory (outside the source) that
the window reads back through `GET /api/image-tune/{session}/variants/{i}`.
A session is dropped when the window closes or after `SESSION_TTL_SECONDS`
without use; a backend restart forgets them all and wipes the directory.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from app import image_convert

SESSION_TTL_SECONDS = 600
ROOT = Path(tempfile.gettempdir()) / "video-archive-image-tune"

_lock = threading.Lock()
_sessions: dict[str, dict] = {}
_root_cleaned = False


def _ensure_root() -> None:
    """First use per process: whatever a previous run left behind is garbage
    (its sessions died with it)."""
    global _root_cleaned
    if not _root_cleaned:
        shutil.rmtree(ROOT, ignore_errors=True)
        _root_cleaned = True
    ROOT.mkdir(parents=True, exist_ok=True)


def _drop_locked(session_id: str) -> None:
    session = _sessions.pop(session_id, None)
    if session is not None:
        shutil.rmtree(session["dir"], ignore_errors=True)


def _purge_expired_locked() -> None:
    now = time.monotonic()
    for session_id in [sid for sid, s in _sessions.items() if now - s["touched"] > SESSION_TTL_SECONDS]:
        _drop_locked(session_id)


def run_variants(session_id: str | None, source_path: Path, variants: list[dict]) -> dict:
    """Renders `variants` (`{max_dimension, quality, progressive}`) of the
    photo at `source_path`, replacing the session's previous variants (a
    session is created when `session_id` is None/unknown). Returns
    `{session_id, original: {width, height}, variants: [{index, ...}]}`."""
    prepared = image_convert.prepare_image(source_path)
    with _lock:
        _ensure_root()
        _purge_expired_locked()
        if session_id is None or session_id not in _sessions:
            session_id = str(uuid.uuid4())
            session_dir = ROOT / session_id
            session_dir.mkdir(parents=True, exist_ok=True)
            _sessions[session_id] = {"dir": session_dir, "touched": time.monotonic(), "count": 0}
        session = _sessions[session_id]
        session["touched"] = time.monotonic()
        for old in session["dir"].glob("*.jpg"):
            old.unlink(missing_ok=True)

    rendered = []
    for index, variant in enumerate(variants):
        info = image_convert.encode_jpeg(
            prepared,
            session["dir"] / f"{index}.jpg",
            max_dimension=variant.get("max_dimension"),
            quality=variant["quality"],
            progressive=variant.get("progressive", True),
        )
        rendered.append({"index": index, **variant, **info})
    with _lock:
        session["count"] = len(rendered)
    return {
        "session_id": session_id,
        "original": {"width": prepared.width, "height": prepared.height},
        "variants": rendered,
    }


def variant_path(session_id: str, index: int) -> Path | None:
    with _lock:
        session = _sessions.get(session_id)
        if session is None:
            return None
        session["touched"] = time.monotonic()
        path = session["dir"] / f"{index}.jpg"
    return path if path.is_file() else None


def close_session(session_id: str) -> None:
    with _lock:
        _drop_locked(session_id)
