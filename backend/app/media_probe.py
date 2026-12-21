"""Shared single-file ffprobe/mp4-probe-and-cache helper (migration 37
columns: width/height/video_codec/format_name/bit_rate/duration_seconds/
media_probed_at on `files`).

Used both by the lazy `GET /files/{file_id}/media-info` endpoint
(`app/routers/files.py`) and by a `rescan_with_media_info` job's bulk pass
(`app/jobs/rescan.py`), so the two never drift into probing or caching a
file's technical data differently. `refresh_from_source()` backs the info
panel's manual refresh (`POST /files/{file_id}/refresh`);
`mark_converted_if_inferred()` is shared by it and `jobs/rescan.py`.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from sqlalchemy import text

from app import conversion, conversion_marker, conversion_profiles, mp4_probe

# In-flight probes by (file id, size, mtime): see `probe_and_cache()`.
_inflight: dict[tuple, tuple[threading.Event, dict]] = {}
_inflight_lock = threading.Lock()


def probe_and_cache(
    engine,
    access,
    file_id: str,
    relative_path: str,
    extension: str,
    size_bytes: int,
    modified_at: str,
) -> dict | None:
    """One probe attempt: `mp4_probe`'s header-only fast path first (mp4/mov/
    m4v only, no external process, works for SMB sources without a temp
    download), then ffprobe over `access.ranged_input()` (header/index bytes only),
    and only if that fails `local_copy()` + ffprobe (whole-file download). On success,
    persists onto `files`, guarded so a slow probe can't clobber fresher data
    a concurrent request or job already wrote (`media_probed_at IS NULL AND
    size_bytes/modified_at` still matching what this probe was based on).
    Returns the probe dict, or `None` if the file couldn't be probed at all.

    Concurrent calls for the same file version share one probe: the info
    panel (and its retries) used to start a separate whole-file download for
    every request while the first was still running.
    """
    key = (file_id, size_bytes, modified_at)
    with _inflight_lock:
        entry = _inflight.get(key)
        leader = entry is None
        if leader:
            entry = (threading.Event(), {})
            _inflight[key] = entry
    done, box = entry
    if not leader:
        done.wait()
        return box.get("info")

    try:
        info = _probe_and_persist(engine, access, file_id, relative_path, extension, size_bytes, modified_at)
        box["info"] = info
        return info
    finally:
        with _inflight_lock:
            _inflight.pop(key, None)
        done.set()


def _probe_source(access, relative_path: str, extension: str, size_bytes: int) -> dict | None:
    """mp4 header fast path, then ffprobe over a ranged read (only the
    container header/index travels, not the whole file), then -- if that
    could not read it -- ffprobe on a full `local_copy()`."""
    if extension in ("mp4", "mov", "m4v"):
        info = mp4_probe.probe_media(access, relative_path, size_bytes)
        if info is not None:
            return info

    try:
        with access.ranged_input(relative_path) as source:
            info = conversion.probe_media(source)
            if info is not None or not isinstance(source, str):
                return info  # a local/in-place path is already the full file
    except Exception:  # noqa: BLE001 - e.g. the source is unreachable; the full copy below reports it properly
        pass

    with access.local_copy(relative_path) as local_path:
        return conversion.probe_media(local_path)


def probe_header_only(access, relative_path: str, extension: str, size_bytes: int) -> dict | None:
    """The same probe as `_probe_source()` minus its last resort: only the
    container header travels (mp4 header fast path, then ffprobe over a ranged
    read), never a whole-file download. `None` when neither can read it --
    the caller decides whether a full copy is worth it. Used to look for the
    conversion marker before a convert job downloads anything."""
    if extension in ("mp4", "mov", "m4v"):
        info = mp4_probe.probe_media(access, relative_path, size_bytes)
        if info is not None:
            return info
    try:
        with access.ranged_input(relative_path) as source:
            return conversion.probe_media(source)
    except Exception:  # noqa: BLE001 - unreachable source etc.: the caller falls back
        return None


def _probe_and_persist(
    engine, access, file_id: str, relative_path: str, extension: str, size_bytes: int, modified_at: str
) -> dict | None:
    info = _probe_source(access, relative_path, extension, size_bytes)

    if info is not None:
        with engine.begin() as conn:
            persisted = conn.execute(
                text(
                    """
                    UPDATE files
                    SET width = :width, height = :height, video_codec = :video_codec,
                        format_name = :format_name, bit_rate = :bit_rate,
                        duration_seconds = COALESCE(:duration, duration_seconds),
                        media_probed_at = :now, conversion_marker = :marker
                    WHERE id = :id AND media_probed_at IS NULL
                      AND size_bytes = :size_bytes AND modified_at IS :modified_at
                    """
                ),
                {
                    "id": file_id,
                    "width": info.get("width"),
                    "height": info.get("height"),
                    "video_codec": info.get("video_codec_name"),
                    "format_name": info.get("format_name"),
                    "bit_rate": info.get("bit_rate"),
                    "duration": info.get("duration"),
                    "marker": conversion_marker.raw_marker(info),
                    "now": datetime.now(timezone.utc).isoformat(),
                    "size_bytes": size_bytes,
                    "modified_at": modified_at,
                },
            ).rowcount

        # First time this database sees this version of the file: whatever the
        # file itself says (conversion marker, embedded tags -- written by this
        # app on another machine or before a restore) is merged in. Only here,
        # never on later reads, so a tag removed afterwards stays removed.
        if persisted and (conversion_marker.read_marker(info) or conversion_marker.read_embedded_tags(info)):
            conversion_marker.adopt_from_probe(engine, file_id, info)

    return info


def infer_conversion_profile(engine, extension: str, codec_name: str | None) -> dict | None:
    """The conversion profile a file's on-disk state matches: same container
    as its extension and same ffprobe codec name. The default profile wins
    when it matches; otherwise only an unambiguous single match counts."""
    if not codec_name:
        return None
    candidates = [
        profile
        for profile in conversion_profiles.list_profiles(engine)
        if profile["container"].lower() == extension.lower()
        and conversion.ffprobe_codec_name(profile["video_codec"]) == codec_name
    ]
    default = next((profile for profile in candidates if profile["is_default"]), None)
    if default is not None:
        return default
    return candidates[0] if len(candidates) == 1 else None


def mark_converted_if_inferred(engine, file_id: str, extension: str, info: dict | None) -> dict | None:
    """For a file that shrank on disk without a recorded conversion (the
    conversion's own `files` update never landed -- e.g. the backend
    restarted between replacing the file and writing the row): mark it
    converted with the profile its fresh probe matches. Callers decide the
    "shrank and not yet converted" part. Returns the profile, or `None`."""
    if info is None:
        return None
    profile = infer_conversion_profile(engine, extension, info.get("video_codec_name"))
    if profile is None:
        return None
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET converted_at = :now, last_conversion_profile_id = :profile_id
                WHERE id = :id AND converted_at IS NULL
                """
            ),
            {"id": file_id, "profile_id": profile["id"], "now": datetime.now(timezone.utc).isoformat()},
        )
    return profile


def refresh_from_source(
    engine,
    access,
    file_id: str,
    relative_path: str,
    extension: str,
    size_bytes: int,
    converted_at: str | None,
) -> dict | None:
    """Manual "refresh file info" (user report: a file converted on disk kept
    showing its old size/codec forever, because the conversion's own `files`
    update never landed -- e.g. the backend restarted between replacing the
    file and writing the row -- and both refresh buttons only re-read the DB).

    Re-stats the file on the source, stores the new size/mtime, drops the
    cached probe columns, and re-probes. If the file shrank on disk and isn't
    marked converted yet, `mark_converted_if_inferred()` runs on the fresh
    probe. Returns the probe dict, or `None`."""
    stat = access.stat_rel(relative_path)
    shrank = stat.size < (size_bytes or 0)
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET size_bytes = :size, modified_at = :modified_at,
                    width = NULL, height = NULL, video_codec = NULL, format_name = NULL,
                    bit_rate = NULL, duration_seconds = NULL, media_probed_at = NULL,
                    last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {"id": file_id, "size": stat.size, "modified_at": stat.modified_at, "now": now},
        )

    info = probe_and_cache(engine, access, file_id, relative_path, extension, stat.size, stat.modified_at)

    if shrank and converted_at is None:
        mark_converted_if_inferred(engine, file_id, extension, info)

    return info
