"""The source's own trash: every delete of a library file lands here instead
of erasing it (so the UI never has to ask "are you sure?").

A trashed file is *moved* (a rename on the source, no copy) into
`.video-archive/trash/<trash id>/` -- the technical folder the scanner never
walks -- together with its preview assets (collage `.jpg`, animated GIF), so
a restore brings the previews back too. Its `files` row, tags and similarity
data are dropped like in any delete, so a restored file is re-read from the
source and comes back without tags.

The trash lives on the source only, not in the database: each entry folder
holds a small `__meta.json` (original path, size, trashed-at), and the list is
read from disk on demand. So it follows the disk between machines, is never
part of a backup, and needs no bookkeeping on a source switch. A trash id
starts with its UTC timestamp, so `purge_expired()` (run from the job worker's
periodic sweep, for the active source) needs only one directory listing.
`trashed_files` is a legacy index of older installs: its rows are turned into
`__meta.json` files the first time the trash is read, then deleted.
"""

from __future__ import annotations

import json
import mimetypes
import re
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from sqlalchemy import text

from app import directory_ops, directory_refresh
from app.file_ops import TRASH_ID_TIME_FORMAT, FileOperationError, delete_file, write_trash_meta
from app.media import (
    TRASH_COLLAGE_NAME,
    TRASH_DIR,
    TRASH_GIF_NAME,
    TRASH_META_NAME,
    preview_gif_relative_path,
)
from app.sources import get_source_access

RETENTION_DAYS = 30

_ID_PATTERN = re.compile(r"[0-9A-Za-z-]+")


def _read_meta(access, trash_id: str) -> dict | None:
    try:
        return json.loads(access.read_bytes(f"{TRASH_DIR}/{trash_id}/{TRASH_META_NAME}"))
    except Exception:  # noqa: BLE001 - a missing/garbled entry is simply not listed
        return None


def _entry(trash_id: str, meta: dict) -> dict:
    return {
        "id": trash_id,
        "original_relative_path": meta["original_relative_path"],
        "file_name": meta["file_name"],
        "size_bytes": meta.get("size_bytes"),
        "is_video": bool(meta.get("is_video")),
        "trashed_at": meta["trashed_at"],
    }


def _active_source(conn):
    return conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()


def _adopt_legacy_rows(engine, source, access) -> None:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT * FROM trashed_files WHERE source_id = :sid"), {"sid": source.id}
        ).all()
    if not rows:
        return
    for row in rows:
        trash_dir = str(PurePosixPath(row.trash_relative_path).parent)
        if access.exists(trash_dir):
            write_trash_meta(
                access,
                trash_dir,
                {
                    "original_relative_path": row.original_relative_path,
                    "file_name": row.file_name,
                    "size_bytes": row.size_bytes,
                    "is_video": bool(row.is_video),
                    "trashed_at": row.trashed_at,
                },
            )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM trashed_files WHERE source_id = :sid"), {"sid": source.id})


def _active_access(engine):
    """`(source, access)` of the active source, or `(None, None)`."""
    with engine.connect() as conn:
        source = _active_source(conn)
    if source is None:
        return None, None
    access = get_source_access(source)
    _adopt_legacy_rows(engine, source, access)
    return source, access


def _trash_ids(access) -> list[str]:
    return [e.name for e in access.scandir(TRASH_DIR) if e.is_dir]


def trash_file(engine, file_id: str) -> dict:
    """Moves a library file to the trash and returns its entry (see
    `list_trashed()` for the shape)."""
    return delete_file(engine, file_id)


def list_trashed(engine) -> list[dict]:
    """Newest first, for the active source."""
    _, access = _active_access(engine)
    if access is None:
        return []
    entries = []
    for trash_id in _trash_ids(access):
        meta = _read_meta(access, trash_id)
        if meta is not None:
            entries.append(_entry(trash_id, meta))
    entries.sort(key=lambda entry: entry["trashed_at"], reverse=True)
    return entries


def _require_entry(access, trash_id: str) -> dict:
    meta = _read_meta(access, trash_id) if _ID_PATTERN.fullmatch(trash_id) else None
    if meta is None:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")
    return meta


def _file_path(trash_id: str, meta: dict) -> str:
    return f"{TRASH_DIR}/{trash_id}/{meta['file_name']}"


def preview(engine, trash_id: str) -> tuple[bytes, str] | None:
    """The best thumbnail a trashed entry has: its collage, else its GIF, else
    the file itself when it is a (reasonably small) image. `None` for none."""
    _, access = _active_access(engine)
    if access is None:
        return None
    meta = _require_entry(access, trash_id)
    folder = f"{TRASH_DIR}/{trash_id}"
    for name, media_type in ((TRASH_COLLAGE_NAME, "image/jpeg"), (TRASH_GIF_NAME, "image/gif")):
        if access.exists(f"{folder}/{name}"):
            return access.read_bytes(f"{folder}/{name}"), media_type
    media_type = mimetypes.guess_type(meta["file_name"])[0] or ""
    path = _file_path(trash_id, meta)
    if media_type.startswith("image/") and access.exists(path) and access.size_of(path) <= 20 * 1024 * 1024:
        return access.read_bytes(path), media_type
    return None


def restore_file(engine, trash_id: str) -> dict:
    """Puts a trashed file (and its previews) back where it came from,
    recreating missing folders, and re-reads that folder so the library shows
    it again. A file of the same name already at the original place is a
    `destination_collision`."""
    source, access = _active_access(engine)
    if access is None:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")
    meta = _require_entry(access, trash_id)

    target = meta["original_relative_path"]
    trash_dir = f"{TRASH_DIR}/{trash_id}"
    trash_rel = _file_path(trash_id, meta)
    if access.exists(target):
        raise FileOperationError(
            "destination_collision", "A file with this name already exists at the original location."
        )
    if not access.exists(trash_rel):
        # Removed from the trash outside the app: drop what is left of the entry.
        _erase_trash_folder(access, trash_dir)
        raise FileOperationError("trash_entry_not_found", "The trashed file is no longer on the source.")

    parent = str(PurePosixPath(target).parent)
    parent = "" if parent == "." else parent
    walked = ""
    for segment in [part for part in parent.split("/") if part]:
        directory_ops.ensure_directory(engine, walked, segment)
        walked = f"{walked}/{segment}" if walked else segment

    access.remote_rename(trash_rel, target)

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


def purge(engine, trash_id: str | None = None) -> int:
    """Permanently deletes one trashed file, or (`trash_id=None`) everything in
    the active source's trash. Returns how many entries were removed."""
    _, access = _active_access(engine)
    if access is None:
        return 0
    if trash_id is not None:
        _require_entry(access, trash_id)
        ids = [trash_id]
    else:
        ids = _trash_ids(access)
    for entry_id in ids:
        _erase_trash_folder(access, f"{TRASH_DIR}/{entry_id}")
    return len(ids)


def _trashed_at(access, trash_id: str) -> datetime | None:
    try:
        return datetime.strptime(trash_id[:16], TRASH_ID_TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    meta = _read_meta(access, trash_id)  # an adopted legacy entry (plain uuid id)
    return datetime.fromisoformat(meta["trashed_at"]) if meta is not None else None


def purge_expired(engine, retention_days: int = RETENTION_DAYS) -> int:
    """Erases the active source's entries trashed more than `retention_days`
    ago. One directory listing when nothing is due."""
    _, access = _active_access(engine)
    if access is None:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    removed = 0
    for trash_id in _trash_ids(access):
        trashed_at = _trashed_at(access, trash_id)
        if trashed_at is not None and trashed_at < cutoff:
            _erase_trash_folder(access, f"{TRASH_DIR}/{trash_id}")
            removed += 1
    return removed
