"""Optional local on-disk cache of preview assets (the per-file animation /
JPEG collage and the per-folder animation) read from a remote source.

Why: on an SMB source every preview a browser asks for is a network round
trip queued behind the single SMB connection (`app/sources/smb_backend.py`).
The assets only change when a preview job regenerates them -- which also
changes `preview_generated_at`, the `?v=` of the URL -- so a copy keyed by
(source, asset path, `v`, manual-refresh token `r`) can never be stale. With
the cache on, the second visit to a folder doesn't touch the network at all.

Off by default (`source_io_settings.preview_cache_enabled`). Files live in
`<state dir>/preview-cache/`, evicted least-recently-used once the total
exceeds the configured size, and dropped after the configured idle days.
Entries are keyed by source id + asset path, so switching sources and back
keeps them. They leave the cache by LRU/idle-age eviction or the Settings
"clear" button. Only *versioned* URLs are cached: an unversioned one is
regenerated in place and must stay uncached.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import Response

from app import config, source_io_settings
from app.media import preview_cache_headers
from app.sources import get_source_access
from app.sources.errors import INTERACTIVE_WAIT_SECONDS, http_error_for_source_failure

# Evict down to this fraction of the limit, so a full cache doesn't re-scan
# on every single write.
_EVICT_TARGET = 0.9
_AGE_PURGE_INTERVAL_SECONDS = 3600

_lock = threading.Lock()
_total_bytes: int | None = None
_last_age_purge = 0.0


def cache_dir() -> Path:
    return config.PREVIEW_CACHE_DIR or config.STATE_DIR / "preview-cache"


def make_key(source_id: str, rel_path: str, version: str, refresh: str | None) -> str:
    raw = f"{source_id}\0{rel_path}\0{version}\0{refresh or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _path_for(key: str) -> Path:
    return cache_dir() / key[:2] / f"{key}.bin"


def _entries() -> list[tuple[float, int, Path]]:
    """(mtime, size, path) for every cached file; leftovers of an interrupted
    write (`.tmp-*`) are swept here too."""
    root = cache_dir()
    out: list[tuple[float, int, Path]] = []
    if not root.is_dir():
        return out
    for sub in root.iterdir():
        if not sub.is_dir():
            continue
        for f in sub.iterdir():
            try:
                st = f.stat()
            except OSError:
                continue
            if f.name.startswith(".tmp-") and time.time() - st.st_mtime > 600:
                f.unlink(missing_ok=True)
                continue
            if f.suffix == ".bin":
                out.append((st.st_mtime, st.st_size, f))
    return out


def _ensure_total(entries: list | None = None) -> int:
    global _total_bytes
    if _total_bytes is None:
        _total_bytes = sum(size for _, size, _ in (entries if entries is not None else _entries()))
    return _total_bytes


def _evict(max_bytes: int, max_age_days: int) -> None:
    """Caller holds `_lock`."""
    global _total_bytes
    entries = sorted(_entries())  # oldest first
    now = time.time()
    keep: list[tuple[float, int, Path]] = []
    for mtime, size, path in entries:
        if max_age_days and now - mtime > max_age_days * 86400:
            path.unlink(missing_ok=True)
        else:
            keep.append((mtime, size, path))
    total = sum(size for _, size, _ in keep)
    target = int(max_bytes * _EVICT_TARGET)
    for _, size, path in keep:
        if total <= target:
            break
        path.unlink(missing_ok=True)
        total -= size
    _total_bytes = total


def get(key: str, max_age_days: int) -> bytes | None:
    path = _path_for(key)
    try:
        st = path.stat()
        if max_age_days and time.time() - st.st_mtime > max_age_days * 86400:
            path.unlink(missing_ok=True)
            return None
        data = path.read_bytes()
        os.utime(path)  # mark as recently used (LRU order)
        return data
    except OSError:
        return None


def put(key: str, data: bytes, max_bytes: int, max_age_days: int) -> None:
    global _total_bytes, _last_age_purge
    if len(data) > max_bytes:
        return
    path = _path_for(key)
    tmp = path.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        with _lock:
            total = _ensure_total()
            try:
                total -= path.stat().st_size  # overwriting an existing entry
            except OSError:
                pass
            os.replace(tmp, path)
            _total_bytes = total + len(data)
            due = max_age_days and time.time() - _last_age_purge > _AGE_PURGE_INTERVAL_SECONDS
            if _total_bytes > max_bytes or due:
                _last_age_purge = time.time()
                _evict(max_bytes, max_age_days)
    except OSError:
        # The cache is an optimization: a full or read-only disk must never
        # fail the request that was about to be served from the source anyway.
        tmp.unlink(missing_ok=True)


def stats() -> dict:
    global _total_bytes
    with _lock:
        entries = _entries()
        _total_bytes = sum(size for _, size, _ in entries)
    return {"entries": len(entries), "bytes": _total_bytes}


def clear() -> int:
    """Deletes every cached file; returns how many there were."""
    global _total_bytes
    with _lock:
        count = len(_entries())
        shutil.rmtree(cache_dir(), ignore_errors=True)
        _total_bytes = 0
    return count


_RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)$")


def asset_response(data: bytes, media_type: str, headers: dict, range_header: str | None) -> Response:
    """`data` as the browser asked for it. `<video>` requests ranges: Safari
    plays nothing without them, and Chrome keeps a partial answer in its cache
    only when it carries an `ETag`."""
    headers = {**headers, "Accept-Ranges": "bytes", "ETag": f'"{hashlib.sha1(data).hexdigest()}"'}
    match = _RANGE_RE.match(range_header or "")
    if match is None or int(match[1]) >= len(data):
        return Response(content=data, media_type=media_type, headers=headers)
    start = int(match[1])
    end = min(int(match[2]) if match[2] else len(data) - 1, len(data) - 1)
    headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
    return Response(content=data[start : end + 1], status_code=206, media_type=media_type, headers=headers)


def serve_preview_asset(
    engine,
    source_row,
    *,
    rel_path: str,
    media_type: str,
    version: str | None,
    refresh: str | None,
    not_found_message: str,
    range_header: str | None = None,
) -> Response:
    """Shared body of the preview endpoints: local cache (if enabled and
    the URL is versioned) -> source read -> fill cache. A missing asset is a
    404; every other failure is a retryable 503 (see `http_error_for_source_failure`)."""
    headers = preview_cache_headers(version)
    settings = source_io_settings.get_settings(engine) if version else None
    # A local source is already a local disk: copying would only waste space.
    use_cache = bool(settings and settings["preview_cache_enabled"]) and source_row.protocol != "local"
    max_bytes = settings["preview_cache_max_mb"] * 1024 * 1024 if settings else 0
    max_age = settings["preview_cache_max_age_days"] if settings else 0

    key = make_key(source_row.id, rel_path, version, refresh) if use_cache else ""
    if use_cache:
        cached = get(key, max_age)
        if cached is not None:
            return asset_response(cached, media_type, headers, range_header)

    # Built only now, after the cache had its chance: a cache hit never touches
    # the source (for SMB, even constructing the backend queues on its lock).
    try:
        access = get_source_access(source_row)
        data = access.read_bytes(rel_path, wait_timeout=INTERACTIVE_WAIT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - classified (and re-raised as HTTP) below
        raise http_error_for_source_failure(exc, not_found_message) from exc

    if use_cache:
        put(key, data, max_bytes, max_age)
    return asset_response(data, media_type, headers, range_header)
