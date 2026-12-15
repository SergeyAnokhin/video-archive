"""The source's own trash: every delete of a library file lands here instead
of erasing it (so the UI never has to ask "are you sure?").

A trashed file is *moved* (a rename on the source, no copy) into
`.video-archive/trash/<trash id>/` -- the technical folder the scanner never
walks -- together with its preview assets (collage `.jpg`, animated GIF), so
a restore brings the previews back too. Its `files` row, tags and similarity
data are dropped like in any delete, so a restored file is re-read from the
source and comes back without tags. `trashed_files` indexes what sits in the
trash, scoped by `source_id`, so a source switch never loses it. Entries older
than `RETENTION_DAYS` are erased by `purge_expired()` (run from the job
worker's periodic sweep, for the active source).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from sqlalchemy import text

from app import directory_ops, directory_refresh
from app.file_ops import FileOperationError, delete_file
from app.media import TRASH_COLLAGE_NAME, TRASH_GIF_NAME, preview_gif_relative_path
from app.sources import get_source_access

RETENTION_DAYS = 30


def _active_source(conn):
    return conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()


def trash_file(engine, file_id: str) -> dict:
    """Moves a library file to the trash and returns its entry (see
    `list_trashed()` for the shape)."""
    return _entry_to_dict(delete_file(engine, file_id))


def _entry_to_dict(entry) -> dict:
    get = entry.get if isinstance(entry, dict) else lambda key: getattr(entry, key)
    return {
        "id": get("id"),
        "original_relative_path": get("original_relative_path"),
        "file_name": get("file_name"),
        "size_bytes": get("size_bytes"),
        "is_video": bool(get("is_video")),
        "trashed_at": get("trashed_at"),
    }


def list_trashed(engine) -> list[dict]:
    """Newest first, for the active source."""
    with engine.connect() as conn:
        source = _active_source(conn)
        if source is None:
            return []
        rows = conn.execute(
            text("SELECT * FROM trashed_files WHERE source_id = :sid ORDER BY trashed_at DESC"),
            {"sid": source.id},
        ).all()
    return [_entry_to_dict(row) for row in rows]


def _trashed_entry(conn, source_id: str, trash_id: str):
    return conn.execute(
        text("SELECT * FROM trashed_files WHERE id = :id AND source_id = :sid"),
        {"id": trash_id, "sid": source_id},
    ).fetchone()


def restore_file(engine, trash_id: str) -> dict:
    """Puts a trashed file (and its previews) back where it came from,
    recreating missing folders, and re-reads that folder so the library shows
    it again. A file of the same name already at the original place is a
    `destination_collision`."""
    with engine.connect() as conn:
        source = _active_source(conn)
        entry = _trashed_entry(conn, source.id, trash_id) if source is not None else None
    if entry is None:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")

    access = get_source_access(source)
    target = entry.original_relative_path
    if access.exists(target):
        raise FileOperationError(
            "destination_collision", "A file with this name already exists at the original location."
        )
    if not access.exists(entry.trash_relative_path):
        # Removed from the trash outside the app: drop the stale index entry.
        _forget(engine, trash_id)
        raise FileOperationError("trash_entry_not_found", "The trashed file is no longer on the source.")

    parent = str(PurePosixPath(target).parent)
    parent = "" if parent == "." else parent
    walked = ""
    for segment in [part for part in parent.split("/") if part]:
        directory_ops.ensure_directory(engine, walked, segment)
        walked = f"{walked}/{segment}" if walked else segment

    trash_dir = str(PurePosixPath(entry.trash_relative_path).parent)
    access.remote_rename(entry.trash_relative_path, target)

    # Previews go back too, unless something already sits in their place.
    collage = f"{trash_dir}/{TRASH_COLLAGE_NAME}"
    collage_target = str(PurePosixPath(target).with_suffix(".jpg"))
    if access.exists(collage) and not access.exists(collage_target):
        access.remote_rename(collage, collage_target)
    gif = f"{trash_dir}/{TRASH_GIF_NAME}"
    gif_target = preview_gif_relative_path(target)
    if access.exists(gif) and not access.exists(gif_target):
        access.ensure_dir(str(PurePosixPath(gif_target).parent))
        access.remote_rename(gif, gif_target)

    _erase_trash_folder(access, trash_dir)
    _forget(engine, trash_id)
    directory_refresh.refresh_directory(engine, source.id, access, parent)
    return {"restored": True, "relative_path": target}


def _erase_trash_folder(access, trash_dir: str) -> None:
    """Removes whatever is left in an entry's folder, then the folder."""
    try:
        for child in access.scandir(trash_dir):
            access.remote_remove(f"{trash_dir}/{child.name}")
        access.remote_rmdir(trash_dir)
    except Exception:  # noqa: BLE001 - a leftover folder is harmless
        pass


def _forget(engine, trash_id: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM trashed_files WHERE id = :id"), {"id": trash_id})


def _purge_entries(engine, source, entries) -> int:
    access = get_source_access(source)
    for entry in entries:
        _erase_trash_folder(access, str(PurePosixPath(entry.trash_relative_path).parent))
        _forget(engine, entry.id)
    return len(entries)


def purge(engine, trash_id: str | None = None) -> int:
    """Permanently deletes one trashed file, or (`trash_id=None`) everything in
    the active source's trash. Returns how many entries were removed."""
    with engine.connect() as conn:
        source = _active_source(conn)
        if source is None:
            return 0
        if trash_id is None:
            entries = conn.execute(
                text("SELECT * FROM trashed_files WHERE source_id = :sid"), {"sid": source.id}
            ).all()
        else:
            found = _trashed_entry(conn, source.id, trash_id)
            entries = [found] if found is not None else []
    if trash_id is not None and not entries:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")
    return _purge_entries(engine, source, entries)


def purge_expired(engine, retention_days: int = RETENTION_DAYS) -> int:
    """Erases the active source's entries trashed more than `retention_days`
    ago. Cheap when nothing is due (one query)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    with engine.connect() as conn:
        source = _active_source(conn)
        if source is None:
            return 0
        entries = conn.execute(
            text("SELECT * FROM trashed_files WHERE source_id = :sid AND trashed_at < :cutoff"),
            {"sid": source.id, "cutoff": cutoff},
        ).all()
    return _purge_entries(engine, source, entries) if entries else 0
