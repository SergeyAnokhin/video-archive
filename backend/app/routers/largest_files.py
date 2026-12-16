"""Largest-files listing: the top N videos and photos of the active source by
size, as ordinary file entries (the library grid shows them like a folder's
files). The library may hold tens of thousands of files, so only a prefix is
ever returned."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from sqlalchemy import text

from app.db import get_engine
from app.media import TUNE_PREVIEW_PREFIX, compute_variant_tags, file_row_to_dict, resolve_variant_preview_flags
from app.source_access import get_active_source_or_404
from app.tags import list_top_tags_for_files

router = APIRouter()

_KIND_CLAUSE = {
    "all": "(is_video_supported = 1 OR is_image_supported = 1)",
    "video": "is_video_supported = 1",
    "image": "is_image_supported = 1 AND is_video_supported = 0",
}


@router.get("/largest-files")
def list_largest_files(
    kind: Literal["all", "video", "image"] = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=1000),
):
    """`files` are the `limit` biggest, by size descending (ties by path); `total`
    and `total_size_bytes` cover every matching file, not just the returned ones.
    Temporary tuning-preview clips are left out -- they vanish on their own."""
    engine = get_engine()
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
                SELECT id, directory_id, relative_path, file_name, extension, size_bytes, modified_at,
                       is_video_supported, is_image_supported, has_preview_asset, preview_generated_at,
                       converted_at, tagged_at, width, height, video_codec, duration_seconds
                FROM files
                WHERE {where}
                ORDER BY COALESCE(size_bytes, 0) DESC, relative_path COLLATE NOCASE
                LIMIT :limit
                """
            ),
            {**params, "limit": limit},
        ).all()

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

    return {"total": totals.total, "total_size_bytes": totals.total_size, "files": files}
