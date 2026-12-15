"""Largest-files screen endpoint: the active source's videos and photos, biggest
first, with a kind filter and paging (the library may hold tens of thousands
of files, so the screen only ever asks for a prefix)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from sqlalchemy import text

from app.db import get_engine
from app.media import TUNE_PREVIEW_PREFIX, file_row_to_dict
from app.source_access import get_active_source_or_404

router = APIRouter()

_KIND_CLAUSE = {
    "all": "(is_video_supported = 1 OR is_image_supported = 1)",
    "video": "is_video_supported = 1",
    "image": "is_image_supported = 1 AND is_video_supported = 0",
}


@router.get("/largest-files")
def list_largest_files(
    kind: Literal["all", "video", "image"] = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
):
    """`files` are ordered by size descending (ties by path); `total` and
    `total_size_bytes` cover every matching file, not just the returned page.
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
                LIMIT :limit OFFSET :offset
                """
            ),
            {**params, "limit": limit, "offset": offset},
        ).all()

    return {
        "total": totals.total,
        "total_size_bytes": totals.total_size,
        "files": [
            file_row_to_dict(
                row,
                relative_path=row.relative_path,
                width=row.width,
                height=row.height,
                video_codec=row.video_codec,
                duration_seconds=row.duration_seconds,
            )
            for row in rows
        ],
    }
