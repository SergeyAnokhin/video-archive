"""Filesystem scan for the active source (Specification §6.1).

Walks the source root (`local` filesystem or an `smb` share, via
`app/sources/access.py`), upserts `directories`/`files` rows, detects preview
assets, and removes rows for files/directories that no longer exist.
`discover_filesystem()` and the `upsert_*` helpers are also reused by the
Stage 3 `rescan` job (`app/jobs/rescan.py`) to refresh a single directory
subtree with per-file job-item granularity instead of one whole-source scan.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine, text

from app.media import (
    ANIMATED_PREVIEW_DIR,
    FOLDER_PREVIEW_FILENAME,
    FOLDER_PREVIEW_GIF_FILENAME,
    SUPPORTED_IMAGE_EXTENSIONS,
    SUPPORTED_VIDEO_EXTENSIONS,
)
from app.sources import SourceAccess
from app.sources.entries import Entry
from app.sources.local_backend import LocalBackend


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extension_of(name: str) -> str:
    return Path(name).suffix.lstrip(".").lower()


def _stem_of(name: str) -> str:
    return Path(name).stem


@dataclass(frozen=True)
class ScanResult:
    directories_count: int
    files_count: int
    video_files_count: int


@dataclass(frozen=True)
class DiscoveryProgress:
    """Snapshot handed to `discover_filesystem`'s `on_dir` callback after each
    directory. `fraction` (0..1) is a weighted-DFS estimate: the walked
    subtree root weighs 1.0, a directory's weight is split evenly among its
    subdirectories, and a directory with no subdirectories adds its weight to
    the finished share -- monotonic, exactly 1.0 once the walk is done, and
    needs no up-front count (which a slow SMB share can't give cheaply).
    `top_index`/`top_total`/`top_name` identify the first-level branch under
    the walked root currently being scanned (`top_index` 0 = files directly in
    the root); branches are numbered in the order the walk first reaches them."""

    dirs_scanned: int
    files_found: int
    fraction: float
    top_index: int
    top_total: int
    top_name: str


def discover_folder_previews(access: SourceAccess, subtree_rel: str = "") -> set[str]:
    """Directories (paths relative to the source root, within `subtree_rel`)
    that already have a folder preview (MP4 or an older GIF) on the source.

    It lives in the mirrored tree under `ANIMATED_PREVIEW_DIR`
    (`media.folder_mp4_relative_path()`), which the main walk never enters, so
    it is found by walking that mirror instead. This is what lets a rescan --
    or a different backend instance pointed at the same source -- adopt
    folder previews generated elsewhere instead of resetting the DB flag."""
    subtree_rel = subtree_rel.strip("/")
    mirror_root = f"{ANIMATED_PREVIEW_DIR}/{subtree_rel}" if subtree_rel else ANIMATED_PREVIEW_DIR
    prefix = f"{ANIMATED_PREVIEW_DIR}/"
    found: set[str] = set()
    for mirror_dir, _parent, entries in access.walk(mirror_root):
        names = {e.name.lower() for e in entries if not e.is_dir}
        if names & {FOLDER_PREVIEW_FILENAME, FOLDER_PREVIEW_GIF_FILENAME}:
            found.add(mirror_dir[len(prefix):] if mirror_dir != ANIMATED_PREVIEW_DIR else "")
    return found


def file_attrs_for_listing(rel_dir: str, entries: list[Entry]) -> dict[str, dict]:
    """The `files` attributes (keyed by path relative to the source root) for
    one directory's listing: video/image classification, a video's own `.jpg`
    collage absorbed (never its own row), `folder-preview.gif` skipped.
    Shared by the recursive walk and the single-folder refresh."""
    filenames = [e.name for e in entries if not e.is_dir]
    lower_names = {name.lower() for name in filenames}
    video_stems_lower = {
        _stem_of(name).lower()
        for name in filenames
        if _extension_of(name) in SUPPORTED_VIDEO_EXTENSIONS
    }

    files: dict[str, dict] = {}
    for entry in entries:
        if entry.is_dir:
            continue
        filename = entry.name
        if filename.lower() == FOLDER_PREVIEW_GIF_FILENAME:
            continue
        ext = _extension_of(filename)
        stem = _stem_of(filename)

        if ext in ("jpg", "jpeg") and stem.lower() in video_stems_lower:
            # Matched video's own preview asset, not an independent item.
            continue

        rel_file = f"{rel_dir}/{filename}" if rel_dir else filename
        is_video = ext in SUPPORTED_VIDEO_EXTENSIONS
        is_image = ext in SUPPORTED_IMAGE_EXTENSIONS
        has_preview = is_video and f"{stem.lower()}.jpg" in lower_names

        files[rel_file] = {
            "directory_rel": rel_dir,
            "file_name": filename,
            "extension": ext,
            "size_bytes": entry.stat.size,
            "modified_at": entry.stat.modified_at,
            "is_video_supported": is_video,
            "is_image_supported": is_image,
            "has_preview_asset": has_preview,
        }
    return files


def discover_filesystem(
    access: SourceAccess,
    subtree_rel: str = "",
    on_dir: Callable[[DiscoveryProgress], None] | None = None,
    scandir: Callable[[str], list[Entry]] | None = None,
) -> tuple[dict[str, tuple[str, str | None, bool]], dict[str, dict]]:
    """Walk `subtree_rel` (the source root by default, or a subtree of it via
    `access`) and return the directories/files found there, keyed by path
    relative to the source root.

    `on_dir`, when given, is called after every directory with a
    `DiscoveryProgress`; an exception it raises aborts the walk (how a
    rescan job honors cancel/pause during discovery). `scandir` replaces the
    source's directory lister (see `SourceAccess.walk`).
    """
    touched_dirs: dict[str, tuple[str, str | None, bool]] = {}
    touched_files: dict[str, dict] = {}

    root = subtree_rel.strip("/")
    weights: dict[str, float] = {root: 1.0}
    finished_weight = 0.0
    top_order: dict[str, int] = {}
    top_total = 0

    for rel_dir, parent_rel, entries in access.walk(subtree_rel, scandir=scandir):
        dir_name = rel_dir.rsplit("/", 1)[-1] if rel_dir else access.root_name()
        # Folder-preview flag is filled in after the walk (see below).
        touched_dirs[rel_dir] = (dir_name, parent_rel, False)
        touched_files.update(file_attrs_for_listing(rel_dir, entries))

        if on_dir is None:
            continue

        # Same child filter as `SourceAccess.walk`.
        subdirs = [e.name for e in entries if e.is_dir and e.name != ".video-archive"]
        weight = weights.pop(rel_dir, 0.0)
        if subdirs:
            share = weight / len(subdirs)
            for name in subdirs:
                weights[f"{rel_dir}/{name}" if rel_dir else name] = share
        else:
            finished_weight += weight
        if rel_dir == root:
            top_total = len(subdirs)

        top_name = ""
        if rel_dir != root:
            below_root = rel_dir[len(root) + 1:] if root else rel_dir
            top_name = below_root.split("/", 1)[0]
            top_order.setdefault(top_name, len(top_order) + 1)
        fraction = 1.0 if not weights else min(finished_weight, 1.0)
        on_dir(
            DiscoveryProgress(
                dirs_scanned=len(touched_dirs),
                files_found=len(touched_files),
                fraction=fraction,
                top_index=top_order.get(top_name, 0),
                top_total=top_total,
                top_name=top_name,
            )
        )

    previewed = discover_folder_previews(access, subtree_rel)
    touched_dirs = {
        rel: (name, parent, rel in previewed) for rel, (name, parent, _flag) in touched_dirs.items()
    }
    return touched_dirs, touched_files


def scan_source(engine: Engine, source_id: str, root_path: Path) -> ScanResult:
    """Scan a `local` source. SMB sources are scanned through
    `scan_source_access()` instead (see `app/routers/source.py`)."""
    root_path = Path(root_path).resolve()
    access = SourceAccess(LocalBackend(root_path), "local")
    return scan_source_access(engine, source_id, access)


def scan_source_access(engine: Engine, source_id: str, access: SourceAccess) -> ScanResult:
    touched_dirs, touched_files = discover_filesystem(access)

    now = _now()
    with engine.begin() as conn:
        dir_ids = _sync_directories(conn, source_id, touched_dirs, now)
        _sync_files(conn, source_id, dir_ids, touched_files, now)
        conn.execute(
            text("UPDATE sources SET last_scan_at = :now, updated_at = :now WHERE id = :id"),
            {"now": now, "id": source_id},
        )

    video_count = sum(1 for attrs in touched_files.values() if attrs["is_video_supported"])
    return ScanResult(
        directories_count=len(touched_dirs),
        files_count=len(touched_files),
        video_files_count=video_count,
    )


def upsert_directory(
    conn,
    source_id: str,
    rel_path: str,
    name: str,
    parent_rel: str | None,
    has_folder_preview: bool,
    now: str,
    existing_id: str | None = None,
) -> str:
    if existing_id:
        conn.execute(
            text(
                """
                UPDATE directories
                SET name = :name, parent_relative_path = :parent_rel,
                    has_folder_preview = :has_preview, last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "name": name,
                "parent_rel": parent_rel,
                "has_preview": has_folder_preview,
                "now": now,
                "id": existing_id,
            },
        )
        return existing_id

    new_id = str(uuid.uuid4())
    conn.execute(
        text(
            """
            INSERT INTO directories
                (id, source_id, relative_path, name, parent_relative_path,
                 has_folder_preview, last_scanned_at, created_at, updated_at)
            VALUES (:id, :sid, :rel, :name, :parent_rel, :has_preview, :now, :now, :now)
            """
        ),
        {
            "id": new_id,
            "sid": source_id,
            "rel": rel_path,
            "name": name,
            "parent_rel": parent_rel,
            "has_preview": has_folder_preview,
            "now": now,
        },
    )
    return new_id


def upsert_file(
    conn,
    source_id: str,
    directory_id: str,
    rel_path: str,
    attrs: dict,
    now: str,
    existing_id: str | None = None,
) -> str:
    """`existing_id`'s UPDATE branch also invalidates the cached
    ffprobe-derived technical-data columns (width/height/video_codec/
    format_name/bit_rate/duration_seconds/media_probed_at -- see migration
    37) whenever this scan's `size_bytes`/`modified_at` don't match what's
    already stored: that means the file's bytes actually changed on disk
    (e.g. replaced outside the app), so any cached probe result is stale and
    must be re-probed on next use. This never reads the file itself, only
    compares the stat data this scan already walked -- rescan stays
    filesystem-metadata-only. When the file is unchanged (the overwhelming
    common case), the `CASE` is a no-op and the cache survives untouched."""
    if existing_id:
        conn.execute(
            text(
                """
                UPDATE files
                SET directory_id = :dir_id, file_name = :file_name, extension = :ext,
                    size_bytes = :size, modified_at = :modified_at,
                    is_video_supported = :is_video, is_image_supported = :is_image,
                    has_preview_asset = :has_preview,
                    last_scanned_at = :now, updated_at = :now,
                    width = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                 THEN width ELSE NULL END,
                    height = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                  THEN height ELSE NULL END,
                    video_codec = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                       THEN video_codec ELSE NULL END,
                    format_name = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                       THEN format_name ELSE NULL END,
                    bit_rate = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                    THEN bit_rate ELSE NULL END,
                    duration_seconds = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                            THEN duration_seconds ELSE NULL END,
                    media_probed_at = CASE WHEN size_bytes = :size AND modified_at IS :modified_at
                                           THEN media_probed_at ELSE NULL END
                WHERE id = :id
                """
            ),
            {
                "dir_id": directory_id,
                "file_name": attrs["file_name"],
                "ext": attrs["extension"],
                "size": attrs["size_bytes"],
                "modified_at": attrs["modified_at"],
                "is_video": attrs["is_video_supported"],
                "is_image": attrs["is_image_supported"],
                "has_preview": attrs["has_preview_asset"],
                "now": now,
                "id": existing_id,
            },
        )
        return existing_id

    new_id = str(uuid.uuid4())
    conn.execute(
        text(
            """
            INSERT INTO files
                (id, source_id, directory_id, relative_path, file_name, extension,
                 size_bytes, modified_at, discovered_at, last_scanned_at,
                 is_video_supported, is_image_supported, has_preview_asset, created_at, updated_at)
            VALUES
                (:id, :sid, :dir_id, :rel, :file_name, :ext,
                 :size, :modified_at, :now, :now,
                 :is_video, :is_image, :has_preview, :now, :now)
            """
        ),
        {
            "id": new_id,
            "sid": source_id,
            "dir_id": directory_id,
            "rel": rel_path,
            "file_name": attrs["file_name"],
            "ext": attrs["extension"],
            "size": attrs["size_bytes"],
            "modified_at": attrs["modified_at"],
            "now": now,
            "is_video": attrs["is_video_supported"],
            "is_image": attrs["is_image_supported"],
            "has_preview": attrs["has_preview_asset"],
        },
    )
    return new_id


def _sync_directories(
    conn,
    source_id: str,
    touched_dirs: dict[str, tuple[str, str | None, bool]],
    now: str,
) -> dict[str, str]:
    existing = conn.execute(
        text("SELECT id, relative_path FROM directories WHERE source_id = :sid"),
        {"sid": source_id},
    ).all()
    existing_ids = {row.relative_path: row.id for row in existing}

    dir_ids: dict[str, str] = {}
    for rel_path, (name, parent_rel, has_folder_preview) in touched_dirs.items():
        dir_ids[rel_path] = upsert_directory(
            conn, source_id, rel_path, name, parent_rel, has_folder_preview, now,
            existing_id=existing_ids.get(rel_path),
        )

    stale = [{"sid": source_id, "rel": rel} for rel in existing_ids if rel not in touched_dirs]
    if stale:
        conn.execute(text("DELETE FROM directories WHERE source_id = :sid AND relative_path = :rel"), stale)

    return dir_ids


def _sync_files(
    conn,
    source_id: str,
    dir_ids: dict[str, str],
    touched_files: dict[str, dict],
    now: str,
) -> None:
    existing = conn.execute(
        text("SELECT id, relative_path FROM files WHERE source_id = :sid"),
        {"sid": source_id},
    ).all()
    existing_ids = {row.relative_path: row.id for row in existing}

    for rel_path, attrs in touched_files.items():
        directory_id = dir_ids[attrs["directory_rel"]]
        upsert_file(
            conn, source_id, directory_id, rel_path, attrs, now,
            existing_id=existing_ids.get(rel_path),
        )

    stale = [{"sid": source_id, "rel": rel} for rel in existing_ids if rel not in touched_files]
    if stale:
        conn.execute(text("DELETE FROM files WHERE source_id = :sid AND relative_path = :rel"), stale)
