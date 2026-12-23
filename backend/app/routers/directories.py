"""Immediate folder contents endpoint (API §3, §9, UI Screens §1)."""

from __future__ import annotations

from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text

from app import date_split, directory_ops, directory_refresh, orphan_previews, preview_cache
from app.db import get_engine
from app.media import (
    compute_variant_tags,
    file_row_to_dict,
    folder_gif_relative_path,
    folder_mp4_relative_path,
    resolve_variant_preview_flags,
)
from app.source_access import get_active_source_or_404
from app.sources import get_source_access
from app.sources.errors import SourceBusyError
from app.status import compute_directory_status
from app.tags import list_top_tags_for_files, top_tags_for_directory_subtree

router = APIRouter()

# HTTP status per app/directory_ops.py error code.
_DIR_OP_STATUS = {
    "directory_not_found": 404,
    "invalid_name": 400,
    "destination_collision": 409,
    "directory_not_empty": 400,
}


def _dir_op_http_error(err: directory_ops.DirectoryOperationError) -> HTTPException:
    return HTTPException(
        status_code=_DIR_OP_STATUS[err.code],
        detail={"error": {"code": err.code, "message": err.message}},
    )


@router.get("/directories/children")
def get_directory_children(
    path: str = Query(default=""),
    include_status: bool = Query(default=False),
    include_top_tags: bool = Query(default=False),
):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)

        directory_row = conn.execute(
            text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :path"),
            {"sid": source.id, "path": path},
        ).fetchone()
        if directory_row is None:
            raise HTTPException(
                status_code=404,
                detail={"error": {"code": "directory_not_found", "message": f"Directory not found: {path}"}},
            )

        subdir_rows = conn.execute(
            text(
                "SELECT d.relative_path, d.name, d.has_folder_preview, d.folder_preview_generated_at, d.is_favorite, "
                "EXISTS(SELECT 1 FROM directories c WHERE c.source_id = d.source_id "
                "AND c.parent_relative_path = d.relative_path) AS has_subdirectories "
                "FROM directories d "
                "WHERE d.source_id = :sid AND d.parent_relative_path = :path "
                "ORDER BY d.name COLLATE NOCASE"
            ),
            {"sid": source.id, "path": path},
        ).all()

        directories = []
        for row in subdir_rows:
            entry = {
                "path": row.relative_path,
                "name": row.name,
                "is_favorite": bool(row.is_favorite),
                "has_subdirectories": bool(row.has_subdirectories),
                "has_folder_preview": bool(row.has_folder_preview),
                "folder_preview_generated_at": row.folder_preview_generated_at,
            }
            if include_status:
                entry["status"] = compute_directory_status(conn, source.id, row.relative_path)
            if include_top_tags:
                entry["top_tags"] = top_tags_for_directory_subtree(conn, source.id, row.relative_path)
            directories.append(entry)

        file_rows = conn.execute(
            text(
                """
                SELECT id, relative_path, file_name, extension, size_bytes, modified_at, is_video_supported,
                       is_image_supported, has_preview_asset, preview_generated_at, converted_at, tagged_at,
                       duration_seconds
                FROM files
                WHERE directory_id = :dir_id AND (is_video_supported = 1 OR is_image_supported = 1)
                ORDER BY file_name COLLATE NOCASE
                """
            ),
            {"dir_id": directory_row.id},
        ).all()
        files = [file_row_to_dict(row, duration_seconds=row.duration_seconds) for row in file_rows]
        variant_tags = compute_variant_tags([(row.id, row.relative_path) for row in file_rows])
        ai_tags = list_top_tags_for_files(engine, [row.id for row in file_rows])
        preview_flags = resolve_variant_preview_flags(
            [(row.id, directory_row.id, row.file_name, row.has_preview_asset) for row in file_rows]
        )
        for entry in files:
            entry["variant_tags"] = variant_tags.get(entry["id"], [])
            entry["ai_tags"] = ai_tags.get(entry["id"], [])
            entry["has_preview_asset"] = preview_flags.get(entry["id"], entry["has_preview_asset"])

    return {"path": path, "directories": directories, "files": files}


@router.post("/directories/refresh")
def refresh_directory(path: str = Query(default="")):
    """Quick single-folder sync against the source (one listing, no
    recursion) -- the library calls it in the background whenever a folder is
    opened. Writes only rows that differ; see `app/directory_refresh.py`.
    503 when the source is busy or unreachable; the cached listing stays valid."""
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
    try:
        result = directory_refresh.refresh_directory(engine, source.id, get_source_access(source), path)
    except directory_refresh.DirectoryNotFoundError:
        raise _directory_not_found_error(path)
    except SourceBusyError:
        raise HTTPException(
            status_code=503,
            detail={"error": {"code": "source_busy", "message": "The source is busy; try again shortly."}},
        )
    return result.to_dict()


@router.get("/directories/search")
def search_directories(
    q: str = Query(min_length=1),
    limit: int = Query(default=20, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    """Directory-name substring search (scoped library search, user request):
    matches folders whose own name contains `q`, across the whole source."""
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        rows = conn.execute(
            text(
                "SELECT relative_path, name, has_folder_preview, folder_preview_generated_at, is_favorite FROM directories "
                "WHERE source_id = :sid AND relative_path != '' AND instr(casefold(name), :q) > 0 "
                "ORDER BY relative_path COLLATE NOCASE LIMIT :limit OFFSET :offset"
            ),
            {"sid": source.id, "q": q.strip().casefold(), "limit": limit, "offset": offset},
        ).all()

    return {
        "directories": [
            {
                "path": row.relative_path,
                "name": row.name,
                "is_favorite": bool(row.is_favorite),
                "has_folder_preview": bool(row.has_folder_preview),
                "folder_preview_generated_at": row.folder_preview_generated_at,
            }
            for row in rows
        ]
    }


class CreateDirectoryRequest(BaseModel):
    parent_path: str = ""
    name: str


@router.post("/directories")
def create_directory(body: CreateDirectoryRequest):
    try:
        row = directory_ops.create_directory(get_engine(), body.parent_path, body.name)
    except directory_ops.DirectoryOperationError as err:
        raise _dir_op_http_error(err)
    return {"path": row.relative_path, "name": row.name}


@router.delete("/directories")
def delete_directory(path: str = Query(default="")):
    try:
        directory_ops.delete_directory(get_engine(), path)
    except directory_ops.DirectoryOperationError as err:
        raise _dir_op_http_error(err)
    return {"deleted": True}


class SetFavoriteDirectoryRequest(BaseModel):
    path: str
    favorite: bool


@router.put("/directories/favorite")
def set_favorite_directory(body: SetFavoriteDirectoryRequest):
    try:
        row = directory_ops.set_favorite(get_engine(), body.path, body.favorite)
    except directory_ops.DirectoryOperationError as err:
        raise _dir_op_http_error(err)
    return {"path": row.relative_path, "name": row.name, "is_favorite": bool(row.is_favorite)}


@router.get("/directories/favorites")
def get_favorite_directories():
    return {"favorites": directory_ops.list_favorites(get_engine())}


def _directory_not_found_error(path: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"error": {"code": "directory_not_found", "message": f"Directory not found: {path}"}},
    )


def _get_directory_or_404(conn, source_id: str, path: str):
    row = conn.execute(
        text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :path"),
        {"sid": source_id, "path": path},
    ).fetchone()
    if row is None:
        raise _directory_not_found_error(path)
    return row


@router.get("/directories/orphaned-previews")
def get_orphaned_previews(path: str = Query(default="")):
    """Dry-run for the "delete orphaned previews" action (user request):
    counts and samples `.jpg` collages in this directory that no known video
    row references, without deleting anything."""
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        directory_row = _get_directory_or_404(conn, source.id, path)

    access = get_source_access(source)
    orphans = orphan_previews.find_orphaned_previews(engine, access, directory_row.id, path)
    return {
        "count": len(orphans),
        "sample": [PurePosixPath(rel_path).name for rel_path in orphans[:10]],
    }


@router.get("/directories/date-split-preview")
def get_date_split_preview(path: str = Query(default="")):
    """Dry-run for "split by date": how many of this directory's own files
    have a date (from the name, else the modification time), the period they
    cover, and the splitting depths worth offering. Nothing is moved."""
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        directory_row = _get_directory_or_404(conn, source.id, path)
        rows = date_split.list_split_candidates(conn, directory_row.id)
    return date_split.analyze([(row.file_name, row.modified_at) for row in rows])


class DeleteOrphanedPreviewsRequest(BaseModel):
    path: str = ""


@router.post("/directories/orphaned-previews/delete")
def delete_orphaned_previews(body: DeleteOrphanedPreviewsRequest):
    """Recomputes the orphan list server-side (rather than trusting a
    client-supplied file list from an earlier dry-run) and deletes each one
    -- see `orphan_previews.delete_orphaned_previews()` for the on-disk +
    DB-row cleanup this delegates to."""
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        directory_row = _get_directory_or_404(conn, source.id, body.path)

    access = get_source_access(source)
    deleted_count = orphan_previews.delete_orphaned_previews(engine, access, directory_row.id, body.path)

    return {"deleted_count": deleted_count}


def _serve_folder_preview(
    rel_path: str, media_type: str, v: str | None, r: str | None, range_header: str | None = None
):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)

    return preview_cache.serve_preview_asset(
        engine,
        source,
        rel_path=rel_path,
        media_type=media_type,
        version=v,
        refresh=r,
        not_found_message="No folder preview in this format for this directory.",
        range_header=range_header,
    )


@router.get("/directories/preview.mp4")
def get_directory_preview_mp4(
    request: Request,
    path: str = Query(default=""), v: str | None = Query(default=None), r: str | None = Query(default=None),
):
    # Lives in the source's own technical folder (`app/media.py`'s
    # `folder_mp4_relative_path`).
    return _serve_folder_preview(folder_mp4_relative_path(path), "video/mp4", v, r, request.headers.get("range"))


@router.get("/directories/preview.gif")
def get_directory_preview_gif(
    path: str = Query(default=""), v: str | None = Query(default=None), r: str | None = Query(default=None)
):
    """A preview made while animated previews were GIFs (see the file one)."""
    return _serve_folder_preview(folder_gif_relative_path(path), "image/gif", v, r)
