"""Single-file move/delete operations (user request; API §3).

Domain logic extracted from `routers/files.py` so the router stays thin
(architecture convention: routers validate + delegate). Both operations also
remove/relocate the file's sibling preview assets (the `<name>.jpg` collage
next to the video and the animation in `.video-archive/previews/`) via
the `app/sources/` layer, so they work for `local` and `smb` sources alike.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Literal, NamedTuple

from sqlalchemy import text

from app.media import (
    SUPPORTED_VIDEO_EXTENSIONS,
    TRASH_COLLAGE_NAME,
    TRASH_DIR,
    TRASH_GIF_NAME,
    TRASH_MP4_NAME,
    TRASH_META_NAME,
    animated_preview_relative_paths,
)
from app.sources import get_source_access


class FileOperationError(Exception):
    """A move/delete cannot proceed. `code` matches the API error code:
    `file_not_found`, `directory_not_found`, `same_location`, or
    `destination_collision` -- the router maps it to an HTTP status. `details`
    is extra machine-readable context the router passes through (a collision
    names the file already sitting at the destination)."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


# What `move_file()` does when the destination already holds a file of that
# name: "ask" rejects with `destination_collision` (the caller shows both files
# and asks), "replace" deletes the destination file and moves in, "keep_existing"
# deletes the file being moved and leaves the destination untouched, and
# "keep_both" moves the file in under a free `<stem>_<N>.<ext>` name (see
# `_free_indexed_name`). The "deleted" file goes to the source's trash, like any
# other delete.
OnConflict = Literal["ask", "replace", "keep_existing", "keep_both"]

# A trailing `_<N>` index on a file stem. Capped at 3 digits so camera-style
# stems (`IMG_0123`, `..._20260304`) aren't mistaken for an index we added.
_INDEX_SUFFIX = re.compile(r"^(?P<base>.+)_(?P<n>\d{1,3})$")


class MoveOutcome(NamedTuple):
    # The `files` row (joined with `directory_path`) now at the destination, or
    # None when the source was discarded in favour of a destination file that
    # has no library row (it exists on disk only).
    row: object | None
    source_discarded: bool


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _file_with_source_lookup(conn, file_id: str):
    # f.id is deliberately excluded from the select list: s.* also carries an
    # `id` column (the source's), and the caller already has file_id in hand
    # (mirrors the same avoidance in routers/files.py's _preview_lookup()).
    return conn.execute(
        text(
            """
            SELECT f.relative_path, f.file_name, f.extension, f.directory_id, f.source_id,
                   f.size_bytes, f.is_video_supported, s.*
            FROM files f
            JOIN sources s ON s.id = f.source_id
            WHERE f.id = :id AND s.is_active = 1
            """
        ),
        {"id": file_id},
    ).fetchone()


def _has_sibling_jpg_collage(extension: str) -> bool:
    """A `.jpg`/`.jpeg` file is its own collage-sibling candidate under
    `with_suffix(".jpg")` (e.g. `photo.jpeg` -> sibling `photo.jpg`, an
    unrelated file, not itself). Only a video (or any non-jpg file) can
    meaningfully have a separate `<stem>.jpg` collage sibling -- skip the
    sibling-cleanup step entirely for a standalone jpg/jpeg image to avoid
    deleting/renaming an unrelated same-stem `.jpg` neighbor."""
    return extension.lower() not in ("jpg", "jpeg")


def delete_file_rows(conn, file_id: str) -> None:
    """Deletes a file's `files`/`file_tags`/`file_similarity_signatures` rows
    plus its `duplicate_pairs`/`duplicate_signatures`
    (job history rows referencing the file are left as-is, same as the
    cleanup job). Callers are responsible for removing the file itself (and
    any sibling preview assets) from the source beforehand -- this only
    touches the database, so it's also reusable for a file whose disk removal
    happened elsewhere (e.g. the orphaned-previews cleanup)."""
    conn.execute(text("DELETE FROM file_tags WHERE file_id = :id"), {"id": file_id})
    conn.execute(text("DELETE FROM file_similarity_signatures WHERE file_id = :id"), {"id": file_id})
    conn.execute(
        text("DELETE FROM duplicate_pairs WHERE file_a_id = :id OR file_b_id = :id"), {"id": file_id}
    )
    conn.execute(text("DELETE FROM duplicate_signatures WHERE file_id = :id"), {"id": file_id})
    conn.execute(text("DELETE FROM duplicate_quick_hashes WHERE file_id = :id"), {"id": file_id})
    conn.execute(text("DELETE FROM files WHERE id = :id"), {"id": file_id})


def _remove_from_source(access, row_rel_path: str, extension: str) -> None:
    """Removes a file plus its preview assets (collage `.jpg`, animation)
    from the source; files that are already gone are skipped."""
    if access.exists(row_rel_path):
        access.remote_remove(row_rel_path)

    if _has_sibling_jpg_collage(extension):
        jpg_rel = str(PurePosixPath(row_rel_path).with_suffix(".jpg"))
        if access.exists(jpg_rel):
            access.remote_remove(jpg_rel)

    for animated_rel in animated_preview_relative_paths(row_rel_path):
        if access.exists(animated_rel):
            access.remote_remove(animated_rel)


TRASH_ID_TIME_FORMAT = "%Y%m%dT%H%M%SZ"


def new_trash_id() -> str:
    """Starts with the UTC timestamp, so the age of an entry is readable from
    its folder name alone (see `trash.purge_expired`)."""
    return f"{datetime.now(timezone.utc).strftime(TRASH_ID_TIME_FORMAT)}-{uuid.uuid4().hex[:8]}"


def write_trash_meta(access, trash_dir: str, meta: dict) -> None:
    with access.stage_output_dir(trash_dir) as stage_dir:
        local = stage_dir / TRASH_META_NAME
        local.write_text(json.dumps(meta), encoding="utf-8")
        access.commit_new_file(local, f"{trash_dir}/{TRASH_META_NAME}")


def move_to_trash(
    access, *, relative_path: str, size_bytes: int | None, with_previews: bool = True, extra_meta: dict | None = None,
    trash_id: str | None = None,
) -> dict:
    """Moves a file -- and its sibling preview assets, so a restore brings the
    previews back -- into the source's own trash (`app/trash.py`) and records
    it in that entry's `__meta.json` (the trash has no database table). Only
    the source is touched; the caller drops the library rows
    (`delete_file_rows()`). A file already gone from the source is simply not
    moved. Returns the trash entry (`trash.list_trashed()` shape).

    `with_previews=False` leaves the collage/animation where they are (a
    converted file keeps the same stem, so they still belong to it);
    `extra_meta` adds fields to the entry (`reason`, `replaced_by_relative_path`)."""
    path = PurePosixPath(relative_path)
    file_name = path.name
    extension = path.suffix.lstrip(".").lower()
    trash_id = trash_id or new_trash_id()
    trash_dir = f"{TRASH_DIR}/{trash_id}"
    trash_rel = f"{trash_dir}/{file_name}"

    # The record goes first: a folder whose move then fails is merely an empty
    # entry, never a trashed file nobody can find.
    entry = {
        "id": trash_id,
        "original_relative_path": relative_path,
        "file_name": file_name,
        "size_bytes": size_bytes,
        "is_video": extension in SUPPORTED_VIDEO_EXTENSIONS,
        "trashed_at": _now(),
        **(extra_meta or {}),
    }
    write_trash_meta(access, trash_dir, {k: v for k, v in entry.items() if k != "id"})
    if access.exists(relative_path):
        access.remote_rename(relative_path, trash_rel)
    if not with_previews:
        return entry
    if _has_sibling_jpg_collage(extension):
        jpg_rel = str(path.with_suffix(".jpg"))
        if access.exists(jpg_rel):
            access.remote_rename(jpg_rel, f"{trash_dir}/{TRASH_COLLAGE_NAME}")
    for animated_rel, name in zip(animated_preview_relative_paths(relative_path), (TRASH_MP4_NAME, TRASH_GIF_NAME)):
        if access.exists(animated_rel):
            access.remote_rename(animated_rel, f"{trash_dir}/{name}")

    return entry


def delete_file(engine, file_id: str) -> dict:
    """The user-facing delete: moves the file (with its preview assets) to the
    source's trash instead of erasing it, then drops its DB rows via
    `delete_file_rows()`. Returns the trash entry."""
    with engine.begin() as conn:
        row = _file_with_source_lookup(conn, file_id)
        if row is None:
            raise FileOperationError("file_not_found", f"File not found: {file_id}")

        entry = move_to_trash(
            get_source_access(row), relative_path=row.relative_path, size_bytes=row.size_bytes,
        )
        delete_file_rows(conn, file_id)
    return entry


def erase_file(engine, file_id: str) -> None:
    """Permanently removes the file plus its sibling preview assets from the
    source, then its DB rows. For app-made temporary files (tuning clips) that
    have no business in the trash."""
    with engine.begin() as conn:
        row = _file_with_source_lookup(conn, file_id)
        if row is None:
            raise FileOperationError("file_not_found", f"File not found: {file_id}")

        _remove_from_source(get_source_access(row), row.relative_path, row.extension)
        delete_file_rows(conn, file_id)


def _destination_row(conn, file_id: str):
    return conn.execute(
        text(
            """
            SELECT f.*, d.relative_path AS directory_path
            FROM files f
            JOIN directories d ON d.id = f.directory_id
            WHERE f.id = :id
            """
        ),
        {"id": file_id},
    ).fetchone()


def _free_indexed_name(conn, access, row, target_directory: str) -> str:
    """The first free `<base>_<N>.<ext>` in the destination for the moved
    file: `clip.mp4` -> `clip_1.mp4`, and a file that already carries an index
    continues it (`clip_1.mp4` -> `clip_2.mp4`, then `_3`, ...). A name is
    taken when a library row or a file on disk (scanned or not) holds it, or
    when its collage `.jpg` / animated preview would collide."""
    stem = PurePosixPath(row.file_name).stem
    suffix = PurePosixPath(row.file_name).suffix
    match = _INDEX_SUFFIX.match(stem)
    base, index = (match["base"], int(match["n"]) + 1) if match else (stem, 1)
    has_collage = _has_sibling_jpg_collage(row.extension)

    while True:
        name = f"{base}_{index}{suffix}"
        rel = f"{target_directory}/{name}" if target_directory else name
        taken = conn.execute(
            text("SELECT 1 FROM files WHERE source_id = :sid AND relative_path = :path"),
            {"sid": row.source_id, "path": rel},
        ).fetchone() is not None
        taken = taken or any(access.exists(path) for path in (rel, *animated_preview_relative_paths(rel)))
        if not taken and has_collage:
            taken = access.exists(str(PurePosixPath(rel).with_suffix(".jpg")))
        if not taken:
            return name
        index += 1


def move_file(engine, file_id: str, target_directory: str, on_conflict: OnConflict = "ask") -> MoveOutcome:
    """Relocates a file to another already-scanned directory in the same
    source (renaming its sibling preview assets alongside) and returns the
    updated `files` row joined with its new directory path.

    A file of the same name already at the destination -- a library row, or a
    file that exists on disk only -- is a conflict, resolved by `on_conflict`
    (see `OnConflict`). The default rejects, which is what bulk callers
    (`split_by_date`) rely on to skip a colliding file."""
    with engine.begin() as conn:
        row = _file_with_source_lookup(conn, file_id)
        if row is None:
            raise FileOperationError("file_not_found", f"File not found: {file_id}")

        target_dir_row = conn.execute(
            text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :path"),
            {"sid": row.source_id, "path": target_directory},
        ).fetchone()
        if target_dir_row is None:
            raise FileOperationError("directory_not_found", f"Directory not found: {target_directory}")

        new_rel = f"{target_directory}/{row.file_name}" if target_directory else row.file_name
        if new_rel == row.relative_path:
            raise FileOperationError("same_location", "File is already in this folder.")

        access = get_source_access(row)

        existing = conn.execute(
            text("SELECT id FROM files WHERE source_id = :sid AND relative_path = :path"),
            {"sid": row.source_id, "path": new_rel},
        ).fetchone()
        # A destination file the library doesn't know about (not scanned yet)
        # still counts: a local `os.replace()` would silently overwrite it.
        if existing is not None or access.exists(new_rel):
            if on_conflict == "ask":
                raise FileOperationError(
                    "destination_collision",
                    "A file with this name already exists in the destination folder.",
                    {
                        "existing_file_id": existing.id if existing is not None else None,
                        "existing_size_bytes": _size_or_none(access, new_rel),
                    },
                )
            if on_conflict == "keep_both":
                new_name = _free_indexed_name(conn, access, row, target_directory)
                new_rel = f"{target_directory}/{new_name}" if target_directory else new_name
            elif on_conflict == "keep_existing":
                move_to_trash(access, relative_path=row.relative_path, size_bytes=row.size_bytes)
                delete_file_rows(conn, file_id)
                kept = _destination_row(conn, existing.id) if existing is not None else None
                return MoveOutcome(kept, True)
            else:
                # "replace": drop the destination file (its assets and rows) first.
                move_to_trash(access, relative_path=new_rel, size_bytes=_size_or_none(access, new_rel))
                if existing is not None:
                    delete_file_rows(conn, existing.id)

        access.remote_rename(row.relative_path, new_rel)

        if _has_sibling_jpg_collage(row.extension):
            old_jpg_rel = str(PurePosixPath(row.relative_path).with_suffix(".jpg"))
            new_jpg_rel = str(PurePosixPath(new_rel).with_suffix(".jpg"))
            if access.exists(old_jpg_rel):
                access.remote_rename(old_jpg_rel, new_jpg_rel)

        for old_animated_rel, new_animated_rel in zip(
            animated_preview_relative_paths(row.relative_path), animated_preview_relative_paths(new_rel)
        ):
            if access.exists(old_animated_rel):
                access.ensure_dir(str(PurePosixPath(new_animated_rel).parent))
                access.remote_rename(old_animated_rel, new_animated_rel)

        conn.execute(
            text(
                """
                UPDATE files
                SET relative_path = :new_rel, file_name = :file_name, directory_id = :dir_id, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "new_rel": new_rel,
                "file_name": PurePosixPath(new_rel).name,
                "dir_id": target_dir_row.id,
                "now": _now(),
                "id": file_id,
            },
        )

        return MoveOutcome(_destination_row(conn, file_id), False)


def _size_or_none(access, rel_path: str) -> int | None:
    try:
        return access.stat_rel(rel_path).size
    except Exception:
        return None
