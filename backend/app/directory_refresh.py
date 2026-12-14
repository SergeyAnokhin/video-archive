"""Single-folder refresh: re-list ONE directory on the source (one `scandir`,
no recursion) and reconcile its `files` rows and its immediate subfolder rows
with what is actually there.

This is what the library runs in the background each time a folder is opened,
so a folder changed from another machine (or another source pointed at the
same share) shows its real file list without a full `rescan` job. The listing
already carries every file's size and mtime, so the whole check is one round
trip on SMB/WebDAV and one `os.scandir` locally; only rows that differ are
written. Everything below the immediate children is left to a normal rescan
(or to that folder's own refresh when it is opened).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass

from sqlalchemy import Engine, text

from app.scan import _now, file_attrs_for_listing, upsert_directory, upsert_file
from app.sources import SourceAccess

# Seconds an interactive refresh may wait for a free SMB connection before it
# gives up (a long convert/rescan holding the lane must not park a request).
SMB_WAIT_TIMEOUT = 2.0


class DirectoryNotFoundError(Exception):
    """No `directories` row for the requested path in this source."""


@dataclass(frozen=True)
class DirectoryRefreshResult:
    # "updated": rows changed; "unchanged": listing matched the DB;
    # "skipped": listing unusable (see `reason`), DB left untouched.
    status: str
    reason: str | None
    # Library items only (supported video/image), the same set the grid shows.
    added: int
    removed: int
    changed: int
    dirs_added: int
    dirs_removed: int
    file_count: int
    total_size_bytes: int
    elapsed_ms: int

    def to_dict(self) -> dict:
        return asdict(self)


def _is_library_item(attrs: dict) -> bool:
    return bool(attrs["is_video_supported"] or attrs["is_image_supported"])


def refresh_directory(
    engine: Engine, source_id: str, access: SourceAccess, rel_dir: str
) -> DirectoryRefreshResult:
    started = time.monotonic()
    rel_dir = rel_dir.strip("/")

    with engine.connect() as conn:
        dir_row = conn.execute(
            text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :rel"),
            {"sid": source_id, "rel": rel_dir},
        ).fetchone()
        if dir_row is None:
            raise DirectoryNotFoundError(rel_dir)
        existing_files = {
            row.relative_path: row
            for row in conn.execute(
                text(
                    "SELECT id, relative_path, size_bytes, modified_at, has_preview_asset, "
                    "is_video_supported, is_image_supported FROM files WHERE directory_id = :did"
                ),
                {"did": dir_row.id},
            ).all()
        }
        existing_subdirs = {
            row.relative_path
            for row in conn.execute(
                text("SELECT relative_path FROM directories WHERE source_id = :sid AND parent_relative_path = :rel"),
                {"sid": source_id, "rel": rel_dir},
            ).all()
        }

    entries = access.scandir(rel_dir, wait_timeout=SMB_WAIT_TIMEOUT)

    def _result(status: str, reason: str | None = None, **counts) -> DirectoryRefreshResult:
        library = [a for a in touched_files.values() if _is_library_item(a)]
        return DirectoryRefreshResult(
            status=status,
            reason=reason,
            added=counts.get("added", 0),
            removed=counts.get("removed", 0),
            changed=counts.get("changed", 0),
            dirs_added=counts.get("dirs_added", 0),
            dirs_removed=counts.get("dirs_removed", 0),
            file_count=len(library),
            total_size_bytes=sum(a["size_bytes"] or 0 for a in library),
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )

    touched_files = file_attrs_for_listing(rel_dir, entries)

    # Backends report an unreadable folder (dropped share, permissions) as an
    # empty listing. Never let that wipe rows: trust an empty listing only
    # when the source confirms the folder exists.
    if not entries and (existing_files or existing_subdirs) and not access.is_dir(rel_dir):
        touched_files = {}
        return _result("skipped", "unreadable")

    touched_subdirs = {
        f"{rel_dir}/{e.name}" if rel_dir else e.name: e.name
        for e in entries
        if e.is_dir and e.name != ".video-archive"
    }

    added = [rel for rel in touched_files if rel not in existing_files]
    removed = [rel for rel in existing_files if rel not in touched_files]
    changed = [
        rel
        for rel, attrs in touched_files.items()
        if rel in existing_files
        and (
            existing_files[rel].size_bytes != attrs["size_bytes"]
            or existing_files[rel].modified_at != attrs["modified_at"]
            or bool(existing_files[rel].has_preview_asset) != attrs["has_preview_asset"]
        )
    ]
    dirs_added = [rel for rel in touched_subdirs if rel not in existing_subdirs]
    dirs_removed = [rel for rel in existing_subdirs if rel not in touched_subdirs]

    counts = {
        "added": sum(1 for rel in added if _is_library_item(touched_files[rel])),
        "removed": sum(
            1
            for rel in removed
            if existing_files[rel].is_video_supported or existing_files[rel].is_image_supported
        ),
        "changed": sum(1 for rel in changed if _is_library_item(touched_files[rel])),
        "dirs_added": len(dirs_added),
        "dirs_removed": len(dirs_removed),
    }

    if not (added or removed or changed or dirs_added or dirs_removed):
        return _result("unchanged")

    now = _now()
    with engine.begin() as conn:
        for rel in added + changed:
            upsert_file(
                conn, source_id, dir_row.id, rel, touched_files[rel], now,
                existing_id=existing_files[rel].id if rel in existing_files else None,
            )
        if removed:
            conn.execute(
                text("DELETE FROM files WHERE id = :id"),
                [{"id": existing_files[rel].id} for rel in removed],
            )
        for rel in dirs_added:
            upsert_directory(conn, source_id, rel, touched_subdirs[rel], rel_dir, False, now)
        for rel in dirs_removed:
            prefix = rel + "/"
            params = {"sid": source_id, "rel": rel, "prefix": prefix, "n": len(prefix)}
            conn.execute(
                text("DELETE FROM files WHERE source_id = :sid AND substr(relative_path, 1, :n) = :prefix"),
                params,
            )
            conn.execute(
                text(
                    "DELETE FROM directories WHERE source_id = :sid "
                    "AND (relative_path = :rel OR substr(relative_path, 1, :n) = :prefix)"
                ),
                params,
            )

    return _result("updated", **counts)
