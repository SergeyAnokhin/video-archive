"""The source's own trash: every delete of a library file lands here instead
of erasing it (so the UI never has to ask "are you sure?").

A trashed file is *moved* (a rename on the source, no copy) into
`.video-archive/trash/<trash id>/` -- the technical folder the scanner never
walks -- together with its preview assets (collage `.jpg`, animated MP4/GIF), so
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
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from typing import Literal

from sqlalchemy import text

from app import conversion, directory_ops, directory_refresh
from app.file_ops import (
    TRASH_ID_TIME_FORMAT,
    FileOperationError,
    delete_file,
    delete_file_rows,
    move_to_trash,
    new_trash_id,
    write_trash_meta,
)
from app.media import (
    TRASH_COLLAGE_NAME,
    TRASH_DIR,
    TRASH_GIF_NAME,
    TRASH_META_NAME,
    TRASH_MP4_NAME,
    animated_preview_relative_paths,
)
from app.sources import get_source_access

RETENTION_DAYS = 30

# What `restore_file()` does when the original place (or the file that replaced
# the trashed one in a conversion) is taken: "ask" rejects with
# `destination_collision` so the caller can show both files and ask; "replace"
# trashes what is there (it stays recoverable) and restores in its place;
# "keep_both" restores under a free `<stem>_<N>.<ext>` name.
OnConflict = Literal["ask", "replace", "keep_both"]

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
        # "converted": the original of a conversion, whose converted file sits
        # at `replaced_by_relative_path` (None for an ordinary deleted file).
        "reason": meta.get("reason"),
        "replaced_by_relative_path": meta.get("replaced_by_relative_path"),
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


def stash_converted_original(
    access, *, relative_path: str, size_bytes: int | None, replaced_by_relative_path: str
) -> str:
    """Moves the original of a finished conversion into the trash (the video
    only: its previews keep their place, the converted file has the same
    stem) so the result can be undone for `RETENTION_DAYS`. Call it right
    before the converted file takes its place; on any failure no trash entry is
    left behind and the original stays where it is. Returns the trash id."""
    trash_id = new_trash_id()
    try:
        move_to_trash(
            access, relative_path=relative_path, size_bytes=size_bytes, with_previews=False, trash_id=trash_id,
            extra_meta={"reason": "converted", "replaced_by_relative_path": replaced_by_relative_path},
        )
    except BaseException:
        trash_rel = f"{TRASH_DIR}/{trash_id}/{PurePosixPath(relative_path).name}"
        try:
            if access.exists(trash_rel) and not access.exists(relative_path):
                access.remote_rename(trash_rel, relative_path)
        finally:
            _erase_trash_folder(access, f"{TRASH_DIR}/{trash_id}")
        raise
    return trash_id


def undo_stash(access, trash_id: str, relative_path: str) -> bool:
    """Puts a stashed original back (the converted file could not be written).
    False when something already sits at `relative_path`: the original then
    stays in the trash, still restorable by hand."""
    trash_dir = f"{TRASH_DIR}/{trash_id}"
    trash_rel = f"{trash_dir}/{PurePosixPath(relative_path).name}"
    if access.exists(relative_path) or not access.exists(trash_rel):
        return False
    access.remote_rename(trash_rel, relative_path)
    _erase_trash_folder(access, trash_dir)
    return True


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
    """The best still a trashed entry has: its collage, else its GIF, else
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


def _size_or_none(access, rel_path: str) -> int | None:
    try:
        return access.stat_rel(rel_path).size
    except Exception:  # noqa: BLE001
        return None


def _library_row_id(engine, source_id: str, rel_path: str) -> str | None:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT id FROM files WHERE source_id = :sid AND relative_path = :path"),
            {"sid": source_id, "path": rel_path},
        ).fetchone()
    return row.id if row is not None else None


def _free_restore_name(access, rel_path: str) -> str:
    """`clip.mp4` -> the first free `clip_1.mp4`, `clip_2.mp4`, ... next to it."""
    path = PurePosixPath(rel_path)
    index = 1
    while True:
        candidate = str(path.with_name(f"{path.stem}_{index}{path.suffix}"))
        if not access.exists(candidate) and not access.exists(str(PurePosixPath(candidate).with_suffix(".jpg"))):
            return candidate
        index += 1


def _trash_existing(engine, source_id: str, access, paths: list[str], restored_stem: str) -> list[dict]:
    """Moves the files in `paths` to the trash (recoverable like any delete),
    drops their library rows, and returns the tags of the first one that had a
    row, so the restored file can inherit them. A file with the restored
    file's stem leaves its previews in place: they fit the restored one too."""
    tags: list[dict] = []
    for path in paths:
        keeps_previews = PurePosixPath(path).stem == restored_stem
        with engine.begin() as conn:
            row = conn.execute(
                text("SELECT id FROM files WHERE source_id = :sid AND relative_path = :path"),
                {"sid": source_id, "path": path},
            ).fetchone()
            if row is not None and not tags:
                tags = [
                    dict(tag._mapping)
                    for tag in conn.execute(
                        text(
                            "SELECT tag_id, score, provider_name, model_name, assigned_at "
                            "FROM file_tags WHERE file_id = :id"
                        ),
                        {"id": row.id},
                    )
                ]
            move_to_trash(
                access, relative_path=path, size_bytes=_size_or_none(access, path),
                with_previews=not keeps_previews, extra_meta={"reason": "replaced_by_restore"},
            )
            if row is not None:
                delete_file_rows(conn, row.id)
    return tags


def restore_file(engine, trash_id: str, on_conflict: OnConflict = "ask") -> dict:
    """Puts a trashed file (and its previews) back where it came from,
    recreating missing folders, and re-reads that folder so the library shows
    it again.

    A conflict is a file already at the original place, or -- for the original
    of a conversion -- the converted file that replaced it (even when that has
    another extension). `on_conflict` decides (see `OnConflict`); the default
    raises `destination_collision` naming the file in the way. With "replace"
    the restored file inherits the tags of the file it replaced."""
    source, access = _active_access(engine)
    if access is None:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")
    meta = _require_entry(access, trash_id)

    target = meta["original_relative_path"]
    trash_dir = f"{TRASH_DIR}/{trash_id}"
    trash_rel = _file_path(trash_id, meta)
    if not access.exists(trash_rel):
        # Removed from the trash outside the app: drop what is left of the entry.
        _erase_trash_folder(access, trash_dir)
        raise FileOperationError("trash_entry_not_found", "The trashed file is no longer on the source.")

    replaced_by = meta.get("replaced_by_relative_path")
    clashing = [path for path in dict.fromkeys([replaced_by, target]) if path and access.exists(path)]
    dest = target
    carried_tags: list[dict] = []
    if clashing:
        if on_conflict == "ask":
            raise FileOperationError(
                "destination_collision",
                "A file with this name already exists at the original location.",
                {
                    "existing_file_id": _library_row_id(engine, source.id, clashing[0]),
                    "existing_relative_path": clashing[0],
                    "existing_size_bytes": _size_or_none(access, clashing[0]),
                },
            )
        if on_conflict == "keep_both":
            if access.exists(target):
                dest = _free_restore_name(access, target)
        else:
            carried_tags = _trash_existing(
                engine, source.id, access, clashing, restored_stem=PurePosixPath(target).stem
            )

    parent = str(PurePosixPath(dest).parent)
    parent = "" if parent == "." else parent
    walked = ""
    for segment in [part for part in parent.split("/") if part]:
        directory_ops.ensure_directory(engine, walked, segment)
        walked = f"{walked}/{segment}" if walked else segment

    access.remote_rename(trash_rel, dest)

    # Previews go back too, unless something already sits in their place.
    collage = f"{trash_dir}/{TRASH_COLLAGE_NAME}"
    collage_target = str(PurePosixPath(dest).with_suffix(".jpg"))
    if access.exists(collage) and not access.exists(collage_target):
        access.remote_rename(collage, collage_target)
    animated_targets = animated_preview_relative_paths(dest)
    if not any(access.exists(target) for target in animated_targets):
        for name, animated_target in zip((TRASH_MP4_NAME, TRASH_GIF_NAME), animated_targets):
            if access.exists(f"{trash_dir}/{name}"):
                access.ensure_dir(str(PurePosixPath(animated_target).parent))
                access.remote_rename(f"{trash_dir}/{name}", animated_target)

    _erase_trash_folder(access, trash_dir)
    directory_refresh.refresh_directory(engine, source.id, access, parent)
    if carried_tags:
        _give_tags(engine, source.id, dest, carried_tags)
    return {"restored": True, "relative_path": dest}


def _give_tags(engine, source_id: str, rel_path: str, tags: list[dict]) -> None:
    new_id = _library_row_id(engine, source_id, rel_path)
    if new_id is None:
        return
    with engine.begin() as conn:
        for tag in tags:
            conn.execute(
                text(
                    "INSERT INTO file_tags (id, file_id, tag_id, score, provider_name, model_name, assigned_at) "
                    "VALUES (:id, :file_id, :tag_id, :score, :provider_name, :model_name, :assigned_at)"
                ),
                {"id": str(uuid.uuid4()), "file_id": new_id, **tag},
            )


def media_info(engine, trash_id: str) -> dict:
    """Size and technical data of a trashed file, for the restore comparison.
    Probed in place / over a ranged read, never downloaded whole."""
    _, access = _active_access(engine)
    if access is None:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")
    meta = _require_entry(access, trash_id)
    rel = _file_path(trash_id, meta)
    info = None
    try:
        with access.ranged_input(rel) as source:
            info = conversion.probe_media(source)
    except Exception:  # noqa: BLE001 - the comparison still shows the size
        info = None
    info = info or {}
    return {
        "size_bytes": _size_or_none(access, rel),
        "width": info.get("width"),
        "height": info.get("height"),
        "video_codec": info.get("video_codec_name"),
        "bit_rate": info.get("bit_rate"),
        "duration": info.get("duration"),
    }


def stream_target(engine, trash_id: str):
    """`(access, relative path in the trash, file name)` for streaming a trashed file."""
    _, access = _active_access(engine)
    if access is None:
        raise FileOperationError("trash_entry_not_found", f"Trash entry not found: {trash_id}")
    meta = _require_entry(access, trash_id)
    return access, _file_path(trash_id, meta), meta["file_name"]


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
