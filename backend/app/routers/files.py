"""File listing and detail endpoints (API §3, §9)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from math import gcd
from pathlib import PurePosixPath

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app import conversion_marker, file_ops, image_thumbs, media_probe, preview_cache, quick_tag, similarity
from app.conversion_profiles import get_profile
from app.db import get_engine
from app.media import (
    ORIGINAL_MARKER,
    VARIANT_MARKER,
    compute_variant_tags,
    file_row_to_dict,
    preview_gif_relative_path,
    preview_mp4_relative_path,
    resolve_variant_preview_flags,
    variant_base_stem,
)
from app.source_access import get_active_source_or_404
from app.sources import get_source_access
from app.tags import (
    assign_file_tag,
    assign_user_defined_tag,
    bulk_update_file_tags,
    get_tag,
    get_or_create_tag,
    list_top_tags_for_files,
    remove_file_tag,
    resolve_tag_color,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# HTTP status per app/file_ops.py error code.
_FILE_OP_STATUS = {
    "file_not_found": 404,
    "directory_not_found": 404,
    "same_location": 400,
    "destination_collision": 409,
}


def _file_op_http_error(err: file_ops.FileOperationError) -> HTTPException:
    return HTTPException(
        status_code=_FILE_OP_STATUS[err.code],
        detail={"error": {"code": err.code, "message": err.message, **err.details}},
    )


def _file_not_found_error(file_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"error": {"code": "file_not_found", "message": f"File not found: {file_id}"}},
    )


@router.get("/files")
def list_files(
    directory: str = Query(default=""),
    recursive: bool = Query(default=False),
    video_only: bool = Query(default=False),
    search: str | None = Query(default=None),
    tags: str | None = Query(default=None, description="Comma-separated tag keys; matches any of them"),
    tag_search: str | None = Query(default=None, description="Substring match against tag keys; matches any tag containing it"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)

        clauses = ["source_id = :sid"]
        params: dict = {"sid": source.id, "limit": limit, "offset": offset}

        if directory:
            if recursive:
                clauses.append("relative_path LIKE :prefix")
                params["prefix"] = f"{directory}/%"
            else:
                dir_row = conn.execute(
                    text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :path"),
                    {"sid": source.id, "path": directory},
                ).fetchone()
                if dir_row is None:
                    raise HTTPException(
                        status_code=404,
                        detail={
                            "error": {
                                "code": "directory_not_found",
                                "message": f"Directory not found: {directory}",
                            }
                        },
                    )
                clauses.append("directory_id = :dir_id")
                params["dir_id"] = dir_row.id

        # Default listing is scoped to actual library content (video or
        # image) so it never surfaces arbitrary scanned-but-unsupported
        # files; `video_only` narrows further to video alone (used by
        # `recentlyViewed.ts`'s video-only preview-style sampling).
        clauses.append("(is_video_supported = 1 OR is_image_supported = 1)")
        if video_only:
            clauses.append("is_video_supported = 1")

        if search:
            clauses.append("instr(casefold(file_name), :search) > 0")
            params["search"] = search.casefold()

        if tag_search and tag_search.strip():
            clauses.append(
                "id IN (SELECT ft.file_id FROM file_tags ft JOIN tag_catalog tc ON tc.id = ft.tag_id "
                "WHERE tc.tag_key LIKE :tag_search)"
            )
            params["tag_search"] = f"%{tag_search.strip().lower()}%"

        if tags:
            tag_keys = [key.strip().lower() for key in tags.split(",") if key.strip()]
            if tag_keys:
                placeholders = ", ".join(f":tag_{i}" for i in range(len(tag_keys)))
                clauses.append(
                    "id IN (SELECT ft.file_id FROM file_tags ft JOIN tag_catalog tc ON tc.id = ft.tag_id "
                    f"WHERE tc.tag_key IN ({placeholders}))"
                )
                for i, key in enumerate(tag_keys):
                    params[f"tag_{i}"] = key

        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            text(
                f"""
                SELECT id, directory_id, relative_path, file_name, extension, size_bytes, modified_at,
                       is_video_supported, is_image_supported, has_preview_asset, preview_generated_at,
                       converted_at, tagged_at
                FROM files
                WHERE {where_sql}
                ORDER BY relative_path COLLATE NOCASE
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        ).all()

    files = [file_row_to_dict(row, relative_path=row.relative_path) for row in rows]
    variant_tags = compute_variant_tags([(row.id, row.relative_path) for row in rows])
    ai_tags = list_top_tags_for_files(engine, [row.id for row in rows])
    preview_flags = resolve_variant_preview_flags(
        [(row.id, row.directory_id, row.file_name, row.has_preview_asset) for row in rows]
    )
    for entry in files:
        entry["variant_tags"] = variant_tags.get(entry["id"], [])
        entry["ai_tags"] = ai_tags.get(entry["id"], [])
        entry["has_preview_asset"] = preview_flags.get(entry["id"], entry["has_preview_asset"])

    return {"files": files}


@router.get("/files/{file_id}")
def get_file(file_id: str):
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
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

    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "file_not_found", "message": f"File not found: {file_id}"}},
        )

    return {
        "id": row.id,
        "relative_path": row.relative_path,
        "directory_path": row.directory_path,
        "file_name": row.file_name,
        "extension": row.extension,
        "size_bytes": row.size_bytes,
        "modified_at": row.modified_at,
        "discovered_at": row.discovered_at,
        "last_scanned_at": row.last_scanned_at,
        "is_video_supported": bool(row.is_video_supported),
        "is_image_supported": bool(row.is_image_supported),
        "converted_at": row.converted_at,
        "has_preview_asset": bool(row.has_preview_asset),
        "preview_generated_at": row.preview_generated_at,
        "tagged_at": row.tagged_at,
        "is_variant": VARIANT_MARKER in row.file_name,
        "is_original": ORIGINAL_MARKER in row.file_name,
    }


def _aspect_ratio(width: int | None, height: int | None) -> str | None:
    if not width or not height:
        return None
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


@router.get("/files/{file_id}/media-info")
def get_file_media_info(file_id: str):
    """Technical info (codec/resolution/bitrate/etc.) for the file info
    panel, read-through cached on `files` (migration 37): `width, height,
    video_codec, format_name, bit_rate, duration_seconds` plus a
    `media_probed_at` sentinel. `media_probed_at IS NOT NULL` means a prior
    probe (from this endpoint, a `convert` job, or a `preview` job -- see
    `app/jobs/convert.py`, `app/jobs/preview.py`) already populated these
    columns, so the response is built straight from the DB with no ffprobe
    call and no `local_copy()` (a bonus for SMB sources: no temp download
    either). Cleared by `scan.upsert_file()` whenever a rescan detects the
    file's `size_bytes`/`modified_at` changed on disk, so an externally
    replaced file gets re-probed instead of showing stale data forever.

    On a cache miss, probes a `local_copy()` rather than `direct_path()`:
    ffprobe is an external OS process, so for an SMB source a raw UNC
    `direct_path()` string is only reachable through the app's own in-process
    `smbclient` session, not by an external process using the OS's own SMB
    stack -- ffprobe would fail immediately and this endpoint would silently
    return every field empty (bug report: file info panel showed size but
    nothing else for a file whose preview had already been generated via
    `local_copy()`, which does work).

    One bounded retry after a short delay (user report: same "size shows,
    nothing else does" symptom right after converting a file) -- a file
    that was just written (test-mode replace renames the original then
    uploads the new encode to the freed name/relative_path) can briefly be
    unreadable by a fresh probe: an SMB server hasn't caught up with a
    just-committed write, or antivirus is still scanning a newly created
    file, both externally-timed and not something a single probe attempt can
    tell apart from "genuinely unprobeable". `probe_failed` in the response
    lets the frontend show an explicit retry affordance instead of quietly
    rendering blank fields that look identical to "this file has no video
    stream". A successful probe is persisted (guarded by `media_probed_at IS
    NULL AND size_bytes/modified_at` still matching, so a slow retry can't
    clobber fresher data a concurrent request or job already wrote)."""
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT f.relative_path, f.last_conversion_profile_id, f.conversion_marker,
                       f.extension, f.size_bytes, f.modified_at,
                       f.width, f.height, f.video_codec, f.format_name,
                       f.bit_rate, f.duration_seconds, f.media_probed_at,
                       s.*
                FROM files f
                JOIN sources s ON s.id = f.source_id
                WHERE f.id = :id AND s.is_active = 1
                """
            ),
            {"id": file_id},
        ).fetchone()
        if row is None:
            raise _file_not_found_error(file_id)
        profile = get_profile(engine, row.last_conversion_profile_id) if row.last_conversion_profile_id else None

    if row.media_probed_at is not None:
        return {
            "width": row.width,
            "height": row.height,
            "aspect_ratio": _aspect_ratio(row.width, row.height),
            "video_codec": row.video_codec,
            "format_name": row.format_name,
            "duration": row.duration_seconds,
            "bit_rate": row.bit_rate,
            "conversion_profile": profile,
            "conversion_marker": conversion_marker.to_api(row.conversion_marker),
            "probe_failed": False,
        }

    access = get_source_access(row)

    # `media_probe.probe_and_cache()` tries the cross-platform mp4-header fast
    # path first, then falls back to local_copy()+ffprobe -- logged before
    # starting since the fallback can take seconds to minutes on a large file
    # over a slow link, so a request blocking the UI is visible in the
    # console/log file while still in flight, not just once it's done.
    logger.info("media-info: probing %s", row.relative_path)
    info = media_probe.probe_and_cache(
        engine, access, file_id, row.relative_path, row.extension, row.size_bytes, row.modified_at
    )
    if info is None:
        time.sleep(0.4)
        logger.info("media-info: retrying probe for %s", row.relative_path)
        info = media_probe.probe_and_cache(
            engine, access, file_id, row.relative_path, row.extension, row.size_bytes, row.modified_at
        )

    return _probe_media_info_response(info, profile)


def _probe_media_info_response(info: dict | None, profile: dict | None) -> dict:
    aspect_ratio = _aspect_ratio(info.get("width") if info else None, info.get("height") if info else None)

    return {
        "width": info.get("width") if info else None,
        "height": info.get("height") if info else None,
        "aspect_ratio": aspect_ratio,
        "video_codec": info.get("video_codec_name") if info else None,
        "format_name": info.get("format_name") if info else None,
        "duration": info.get("duration") if info else None,
        "bit_rate": info.get("bit_rate") if info else None,
        "conversion_profile": profile,
        "conversion_marker": conversion_marker.to_api(conversion_marker.raw_marker(info)),
        "probe_failed": info is None,
    }


@router.post("/files/{file_id}/refresh")
def refresh_file(file_id: str):
    """The info panel's "refresh file info" button: unlike `GET
    .../media-info` (cache-first), always re-reads the file from the source
    -- size/mtime, a fresh probe, and conversion status inferred from the
    result (see `media_probe.refresh_from_source()`). Returns the updated
    file fields plus the same media-info shape as `GET .../media-info`."""
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT f.relative_path, f.extension, f.size_bytes, f.converted_at,
                       s.*
                FROM files f
                JOIN sources s ON s.id = f.source_id
                WHERE f.id = :id AND s.is_active = 1
                """
            ),
            {"id": file_id},
        ).fetchone()
    if row is None:
        raise _file_not_found_error(file_id)

    access = get_source_access(row)
    if not access.exists(row.relative_path):
        raise HTTPException(
            status_code=404,
            detail={
                "error": {
                    "code": "file_missing_on_source",
                    "message": f"File no longer exists on the source: {row.relative_path}",
                }
            },
        )

    logger.info("refresh: re-reading %s", row.relative_path)
    info = media_probe.refresh_from_source(
        engine, access, file_id, row.relative_path, row.extension, row.size_bytes, row.converted_at
    )

    with engine.connect() as conn:
        updated = conn.execute(
            text(
                "SELECT size_bytes, modified_at, converted_at, last_conversion_profile_id FROM files WHERE id = :id"
            ),
            {"id": file_id},
        ).fetchone()
    profile = get_profile(engine, updated.last_conversion_profile_id) if updated.last_conversion_profile_id else None

    return {
        "file": {
            "size_bytes": updated.size_bytes,
            "modified_at": updated.modified_at,
            "converted_at": updated.converted_at,
        },
        "media_info": _probe_media_info_response(info, profile),
    }


def _preview_lookup(conn, file_id: str):
    row = conn.execute(
        text(
            """
            SELECT f.relative_path, f.file_name, f.directory_id, f.has_preview_asset,
                   f.preview_generated_at, s.*
            FROM files f
            JOIN sources s ON s.id = f.source_id
            WHERE f.id = :id AND s.is_active = 1
            """
        ),
        {"id": file_id},
    ).fetchone()
    if row is None:
        return None
    return row


def _preview_source_row(conn, row):
    """The row whose on-disk preview assets should back `row`'s preview:
    itself normally, or its original sibling for a variant-sweep output,
    which never gets its own preview generated (Specification §8.3) — the
    variant is visually near-identical to the original it was tuned from, so
    reusing that preview beats showing a broken thumbnail (user request)."""
    base_stem = variant_base_stem(row.file_name)
    if base_stem is None:
        return row
    original = conn.execute(
        text(
            """
            SELECT relative_path, file_name FROM files
            WHERE directory_id = :dir_id AND file_name LIKE :prefix
              AND file_name NOT LIKE '%.variant-%'
            ORDER BY file_name
            LIMIT 1
            """
        ),
        {"dir_id": row.directory_id, "prefix": f"{base_stem}.%"},
    ).fetchone()
    return original if original is not None else row


@router.get("/files/{file_id}/preview")
def get_file_preview_metadata(file_id: str):
    with get_engine().connect() as conn:
        row = _preview_lookup(conn, file_id)
        if row is None:
            raise _file_not_found_error(file_id)
        source_row = _preview_source_row(conn, row)
    access = get_source_access(row)
    collage_rel = str(PurePosixPath(source_row.relative_path).with_suffix(".jpg"))
    return {
        "has_preview_asset": bool(row.has_preview_asset) and access.exists(collage_rel),
        "preview_generated_at": row.preview_generated_at,
    }


@router.get("/files/{file_id}/preview.jpg")
def get_file_preview_image(file_id: str, v: str | None = Query(default=None), r: str | None = Query(default=None)):
    with get_engine().connect() as conn:
        row = _preview_lookup(conn, file_id)
        if row is None:
            raise _file_not_found_error(file_id)
        source_row = _preview_source_row(conn, row)

    collage_rel = str(PurePosixPath(source_row.relative_path).with_suffix(".jpg"))
    # No separate `exists()` first: on SMB that is a second queued round trip,
    # and it conflated "connection hiccup" with "file missing" (-> false 404).
    return preview_cache.serve_preview_asset(
        get_engine(),
        row,
        rel_path=collage_rel,
        media_type="image/jpeg",
        version=v,
        refresh=r,
        not_found_message="No preview asset for this file.",
    )


@router.get("/files/{file_id}/thumb.jpg")
def get_image_thumbnail(file_id: str, v: str | None = Query(default=None), r: str | None = Query(default=None)):
    """Small JPEG of a standalone image for grid tiles (instead of streaming
    the whole original into each tile). Built on first request, then served
    from the local preview cache; `v` should change with the image's content."""
    with get_engine().connect() as conn:
        row = _preview_lookup(conn, file_id)
        if row is None:
            raise _file_not_found_error(file_id)
    return image_thumbs.serve_image_thumbnail(get_engine(), row, version=v, refresh=r)


def _serve_animated_preview(
    file_id: str, path_for: Callable[[str], str], media_type: str, v: str | None, r: str | None,
    range_header: str | None = None,
):
    with get_engine().connect() as conn:
        row = _preview_lookup(conn, file_id)
        if row is None:
            raise _file_not_found_error(file_id)
        source_row = _preview_source_row(conn, row)

    return preview_cache.serve_preview_asset(
        get_engine(),
        row,
        rel_path=path_for(source_row.relative_path),
        media_type=media_type,
        version=v,
        refresh=r,
        not_found_message="No animated preview in this format for this file.",
        range_header=range_header,
    )


@router.get("/files/{file_id}/preview.mp4")
def get_file_preview_mp4(
    file_id: str, request: Request, v: str | None = Query(default=None), r: str | None = Query(default=None)
):
    """Animated companion to the JPEG collage (user request), shown on library
    tiles. Lives in the source's own technical folder (`app/media.py`'s
    `preview_mp4_relative_path`)."""
    return _serve_animated_preview(
        file_id, preview_mp4_relative_path, "video/mp4", v, r, request.headers.get("range")
    )


@router.get("/files/{file_id}/preview.gif")
def get_file_preview_gif(file_id: str, v: str | None = Query(default=None), r: str | None = Query(default=None)):
    """The same for a preview made while animated previews were GIFs; the
    frontend asks for it when there is no MP4."""
    return _serve_animated_preview(file_id, preview_gif_relative_path, "image/gif", v, r)


@router.get("/files/{file_id}/similar")
def get_similar_files(file_id: str):
    """Approximate near-duplicate lookup (Specification §13): optional and
    secondary, so an empty list (no signature yet, or nothing within the
    distance threshold) is a normal, non-error response. A standalone image
    never runs through the preview job that computes a video's signature as
    a side effect (post-V1, user request -- "similar images"), so its
    signature is computed lazily here on first request if missing."""
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT f.source_id, f.relative_path, f.is_image_supported, s.*
                FROM files f JOIN sources s ON s.id = f.source_id
                WHERE f.id = :id AND s.is_active = 1
                """
            ),
            {"id": file_id},
        ).fetchone()
        if row is None:
            raise _file_not_found_error(file_id)
        has_signature = (
            conn.execute(
                text("SELECT 1 FROM file_similarity_signatures WHERE file_id = :id"), {"id": file_id}
            ).fetchone()
            is not None
        )

    if not has_signature and row.is_image_supported:
        try:
            access = get_source_access(row)
            with access.local_copy(row.relative_path) as image_path:
                signature = similarity.compute_image_signature(image_path)
            if signature is not None:
                similarity.store_signature(engine, file_id, signature)
        except Exception:  # noqa: BLE001 - best-effort only, see docstring
            pass

    with engine.connect() as conn:
        results = similarity.find_similar(engine, row.source_id, file_id)
    return {"similar": results}


@router.get("/files/{file_id}/tags")
def get_file_tags(file_id: str):
    with get_engine().connect() as conn:
        file_row = conn.execute(text("SELECT id FROM files WHERE id = :id"), {"id": file_id}).fetchone()
        if file_row is None:
            raise _file_not_found_error(file_id)
        rows = conn.execute(
            text(
                """
                SELECT tc.id AS tag_id, tc.display_name, tc.color, ft.score, ft.provider_name, ft.model_name,
                       ft.assigned_at, tc.is_user_defined, tc.is_ai_vocabulary
                FROM file_tags ft
                JOIN tag_catalog tc ON tc.id = ft.tag_id
                WHERE ft.file_id = :file_id AND ft.score > 0
                ORDER BY ft.score DESC
                """
            ),
            {"file_id": file_id},
        ).all()

    return {
        "tags": [
            {
                "tag_id": row.tag_id,
                "display_name": row.display_name,
                "color": resolve_tag_color(row.tag_id, row.color),
                "score": row.score,
                "provider_name": row.provider_name,
                "model_name": row.model_name,
                "assigned_at": row.assigned_at,
                "is_user_defined": bool(row.is_user_defined),
                "is_ai_vocabulary": bool(row.is_ai_vocabulary),
            }
            for row in rows
        ]
    }


class AssignTagRequest(BaseModel):
    tag_id: str | None = None
    display_name: str | None = None


@router.post("/files/{file_id}/tags")
def add_file_tag(file_id: str, body: AssignTagRequest):
    """Manually assign a tag to a file (user request -- editable tags in
    `FileInfoPanel`): either an existing vocabulary entry by `tag_id`, or a
    typed `display_name` that's matched against the existing vocabulary
    (case/whitespace-insensitive) or created as a new entry if no match
    exists. See `tags.assign_file_tag()` for the full-confidence/`manual`
    provider convention this uses."""
    engine = get_engine()
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM files WHERE id = :id"), {"id": file_id}).fetchone()
    if exists is None:
        raise _file_not_found_error(file_id)

    if body.tag_id:
        tag_id = body.tag_id
    elif body.display_name and body.display_name.strip():
        tag_id = get_or_create_tag(engine, body.display_name)["id"]
    else:
        raise HTTPException(
            status_code=422,
            detail={"error": {"code": "tag_required", "message": "tag_id or display_name is required."}},
        )

    assign_file_tag(engine, file_id, tag_id)
    quick_tag.note_tags_changed(engine, file_id)
    return {"assigned": True}


@router.post("/files/{file_id}/tags/user-defined")
def add_user_defined_file_tag(file_id: str, body: AssignTagRequest):
    """Dedicated picker endpoint (user request) for the user-defined tag
    pool, distinct from `POST /files/{id}/tags`'s free-text add: an existing
    `tag_id` is attached as-is, a typed `display_name` creates (or promotes)
    a genuine user-defined tag rather than an ad-hoc one -- see
    `tags.assign_user_defined_tag()`."""
    engine = get_engine()
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM files WHERE id = :id"), {"id": file_id}).fetchone()
    if exists is None:
        raise _file_not_found_error(file_id)

    if body.tag_id:
        assigned = assign_user_defined_tag(engine, file_id, tag_id=body.tag_id)
        if assigned is None:
            raise HTTPException(
                status_code=404,
                detail={"error": {"code": "tag_not_found", "message": f"Tag not found: {body.tag_id}"}},
            )
    elif body.display_name and body.display_name.strip():
        assign_user_defined_tag(engine, file_id, display_name=body.display_name)
    else:
        raise HTTPException(
            status_code=422,
            detail={"error": {"code": "tag_required", "message": "tag_id or display_name is required."}},
        )
    quick_tag.note_tags_changed(engine, file_id)
    return {"assigned": True}


class BulkTagsRequest(BaseModel):
    file_ids: list[str] = Field(min_length=1, max_length=5000)
    # Existing tags to attach, plus typed names (matched to the vocabulary or
    # created as ad-hoc tags -- like `POST /files/{id}/tags`, never joining
    # the AI vocabulary).
    add_tag_ids: list[str] = []
    add_names: list[str] = []
    # Which existing assignments to drop first: "none" = add to what is
    # there; "ai" / "manual" / "both" = replace that kind.
    remove: Literal["none", "ai", "manual", "both"] = "none"
    # The user-defined pool has its own add/replace controls: existing
    # user-defined tags by id, typed names (created/promoted into that pool),
    # and `remove_user_defined` to drop the file's user-defined tags first.
    add_user_tag_ids: list[str] = []
    add_user_names: list[str] = []
    remove_user_defined: bool = False


@router.post("/files/bulk-tags")
def bulk_tags(body: BulkTagsRequest):
    """Add and/or replace tags on many files in one transaction (library
    multi-select)."""
    engine = get_engine()
    tag_ids: list[str] = []
    for tag_id in [*body.add_tag_ids, *body.add_user_tag_ids]:
        if get_tag(engine, tag_id) is None:
            raise HTTPException(
                status_code=404,
                detail={"error": {"code": "tag_not_found", "message": f"Tag not found: {tag_id}"}},
            )
        tag_ids.append(tag_id)
    for name in body.add_names:
        if name.strip():
            tag_ids.append(get_or_create_tag(engine, name)["id"])
    for name in body.add_user_names:
        if name.strip():
            tag_ids.append(get_or_create_tag(engine, name, is_user_defined=True)["id"])
    tag_ids = list(dict.fromkeys(tag_ids))
    if not tag_ids and body.remove == "none" and not body.remove_user_defined:
        raise HTTPException(
            status_code=422,
            detail={"error": {"code": "nothing_to_do", "message": "Pick a tag to add or a kind of tags to remove."}},
        )

    updated = bulk_update_file_tags(engine, body.file_ids, tag_ids, body.remove, body.remove_user_defined)
    for file_id in updated:
        quick_tag.note_tags_changed(engine, file_id)
    return {"updated": len(updated), "skipped": len(body.file_ids) - len(updated)}


@router.delete("/files/{file_id}/tags/{tag_id}")
def delete_file_tag(file_id: str, tag_id: str):
    engine = get_engine()
    if not remove_file_tag(engine, file_id, tag_id):
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "tag_assignment_not_found", "message": "Tag is not assigned to this file."}},
        )
    quick_tag.note_tags_changed(engine, file_id)
    return {"deleted": True}


@router.delete("/files/{file_id}")
def delete_file(file_id: str):
    """Moves the file to the source's trash (`app/trash.py`) -- restorable
    until the trash is emptied or the entry expires."""
    try:
        entry = file_ops.delete_file(get_engine(), file_id)
    except file_ops.FileOperationError as err:
        raise _file_op_http_error(err)
    return {"deleted": True, "trash_id": entry["id"]}


class MoveFileRequest(BaseModel):
    target_directory: str = ""
    # What to do when the destination already has a file of this name: "ask"
    # answers 409 `destination_collision` (carrying `existing_file_id` /
    # `existing_size_bytes`), "replace" overwrites it, "keep_existing" deletes
    # the file being moved instead, "keep_both" moves it in under a free
    # `<name>_<N>` name. See `file_ops.OnConflict`.
    on_conflict: file_ops.OnConflict = "ask"


@router.post("/files/{file_id}/move")
def move_file(file_id: str, body: MoveFileRequest):
    try:
        outcome = file_ops.move_file(get_engine(), file_id, body.target_directory, body.on_conflict)
    except file_ops.FileOperationError as err:
        raise _file_op_http_error(err)

    updated = outcome.row
    if updated is None:  # source discarded; the kept destination file isn't in the library
        return {"source_discarded": True}

    return {
        "source_discarded": outcome.source_discarded,
        "id": updated.id,
        "relative_path": updated.relative_path,
        "directory_path": updated.directory_path,
        "file_name": updated.file_name,
        "extension": updated.extension,
        "size_bytes": updated.size_bytes,
        "modified_at": updated.modified_at,
        "is_video_supported": bool(updated.is_video_supported),
        "is_image_supported": bool(updated.is_image_supported),
        "converted_at": updated.converted_at,
        "has_preview_asset": bool(updated.has_preview_asset),
        "tagged_at": updated.tagged_at,
        "is_variant": VARIANT_MARKER in updated.file_name,
        "is_original": ORIGINAL_MARKER in updated.file_name,
    }
