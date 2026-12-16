"""Largest-files listing: the top N videos and photos of the active source by
size, as ordinary file entries (the library grid shows them like a folder's
files). The library may hold tens of thousands of files, so only a prefix is
ever returned -- plus the files the screen asks to `keep`, so a file that was
just converted stays on screen (with its original, in test mode) for checking
even though its new size dropped it out of the top."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, Query
from sqlalchemy import text

from app.db import get_engine
from app.media import (
    ORIGINAL_MARKER,
    TUNE_PREVIEW_PREFIX,
    VARIANT_MARKER,
    compute_variant_tags,
    file_row_to_dict,
    resolve_variant_preview_flags,
)
from app.source_access import get_active_source_or_404
from app.tags import list_top_tags_for_files

router = APIRouter()

_KIND_CLAUSE = {
    "all": "(is_video_supported = 1 OR is_image_supported = 1)",
    "video": "is_video_supported = 1",
    "image": "is_image_supported = 1 AND is_video_supported = 0",
}
_COLUMNS = """id, directory_id, relative_path, file_name, extension, size_bytes, modified_at,
       is_video_supported, is_image_supported, has_preview_asset, preview_generated_at,
       converted_at, tagged_at, width, height, video_codec, duration_seconds"""
MAX_KEEP = 300


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _entries(engine, rows) -> dict[str, dict]:
    """File entries (tags, variant tags and preview flags included) by id."""
    files = [
        file_row_to_dict(
            row,
            relative_path=row.relative_path,
            width=row.width,
            height=row.height,
            video_codec=row.video_codec,
            duration_seconds=row.duration_seconds,
        )
        for row in rows
    ]
    variant_tags = compute_variant_tags([(row.id, row.relative_path) for row in rows])
    ai_tags = list_top_tags_for_files(engine, [row.id for row in rows])
    preview_flags = resolve_variant_preview_flags(
        [(row.id, row.directory_id, row.file_name, row.has_preview_asset) for row in rows]
    )
    for entry in files:
        entry["variant_tags"] = variant_tags.get(entry["id"], [])
        entry["ai_tags"] = ai_tags.get(entry["id"], [])
        entry["has_preview_asset"] = preview_flags.get(entry["id"], entry["has_preview_asset"])
    return {entry["id"]: entry for entry in files}


def _counterparts(conn, source_id: str, row) -> list:
    """The converted/original partner of a file in the same folder: a
    `<stem>.original.<ext>` for a converted file, the file with that stem for a
    preserved original (test-mode conversion keeps both)."""
    name = row.file_name
    if ORIGINAL_MARKER in name:
        base = name.split(ORIGINAL_MARKER)[0]
        pattern = f"{_like_escape(base)}.%"
    else:
        base = PurePosixPath(name).stem
        pattern = f"{_like_escape(base)}{_like_escape(ORIGINAL_MARKER)}%"
    candidates = conn.execute(
        text(
            f"SELECT {_COLUMNS} FROM files WHERE source_id = :sid AND directory_id = :dir "
            "AND id != :id AND file_name LIKE :pattern ESCAPE '\\'"
        ),
        {"sid": source_id, "dir": row.directory_id, "id": row.id, "pattern": pattern},
    ).all()
    found = []
    for candidate in candidates:
        if VARIANT_MARKER in candidate.file_name or candidate.file_name.startswith(TUNE_PREVIEW_PREFIX):
            continue
        if ORIGINAL_MARKER in name:
            is_partner = ORIGINAL_MARKER not in candidate.file_name and PurePosixPath(candidate.file_name).stem == base
        else:
            is_partner = candidate.file_name.split(ORIGINAL_MARKER)[0] == base and ORIGINAL_MARKER in candidate.file_name
        if is_partner:
            found.append(candidate)
    return found


@router.get("/largest-files")
def list_largest_files(
    kind: Literal["all", "video", "image"] = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=1000),
    keep: str | None = Query(default=None, description="Comma-separated file ids to return as well, with their partner"),
):
    """`files` are the `limit` biggest, by size descending (ties by path); `total`
    and `total_size_bytes` cover every matching file, not just the returned ones.
    `kept` holds, per requested id that still exists (and matches `kind`), that
    file followed by its original/converted partner -- independent of the top N.
    Temporary tuning-preview clips are left out -- they vanish on their own."""
    engine = get_engine()
    keep_ids = list(dict.fromkeys(part.strip() for part in (keep or "").split(",") if part.strip()))[:MAX_KEEP]
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        where = f"source_id = :sid AND {_KIND_CLAUSE[kind]} AND file_name NOT LIKE :tune_prefix ESCAPE '\\'"
        params = {"sid": source.id, "tune_prefix": TUNE_PREVIEW_PREFIX.replace("_", "\\_") + "%"}
        totals = conn.execute(
            text(f"SELECT COUNT(*) AS total, COALESCE(SUM(size_bytes), 0) AS total_size FROM files WHERE {where}"),
            params,
        ).one()
        rows = conn.execute(
            text(
                f"""
                SELECT {_COLUMNS}
                FROM files
                WHERE {where}
                ORDER BY COALESCE(size_bytes, 0) DESC, relative_path COLLATE NOCASE
                LIMIT :limit
                """
            ),
            {**params, "limit": limit},
        ).all()

        groups: list[tuple[str, list]] = []
        for file_id in keep_ids:
            head = conn.execute(
                text(f"SELECT {_COLUMNS} FROM files WHERE {where} AND id = :id"), {**params, "id": file_id}
            ).first()
            if head is not None:
                groups.append((file_id, [head, *_counterparts(conn, source.id, head)]))

    entries = _entries(engine, [*rows, *(row for _, members in groups for row in members)])
    return {
        "total": totals.total,
        "total_size_bytes": totals.total_size,
        "files": [entries[row.id] for row in rows],
        "kept": [{"head": head_id, "files": [entries[row.id] for row in members]} for head_id, members in groups],
    }
