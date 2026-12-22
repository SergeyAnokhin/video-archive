"""The source's own trash (see `app/trash.py`): list, preview, restore, delete for good.
Files get in through the ordinary `DELETE /api/files/{id}`."""

from __future__ import annotations

import mimetypes
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app import trash
from app.db import get_engine
from app.file_ops import FileOperationError
from app.routers.playback import _parse_range
from app.sources.errors import INTERACTIVE_WAIT_SECONDS

router = APIRouter()

_STATUS = {
    "file_not_found": 404,
    "trash_entry_not_found": 404,
    "destination_collision": 409,
}


def _http_error(err: FileOperationError) -> HTTPException:
    return HTTPException(
        status_code=_STATUS.get(err.code, 400),
        detail={"error": {"code": err.code, "message": err.message, **err.details}},
    )


@router.get("/trash")
def list_trash():
    return {"items": trash.list_trashed(get_engine()), "retention_days": trash.RETENTION_DAYS}


@router.get("/trash/{trash_id}/preview")
def trash_preview(trash_id: str):
    try:
        found = trash.preview(get_engine(), trash_id)
    except FileOperationError as err:
        raise _http_error(err)
    if found is None:
        raise HTTPException(status_code=404, detail={"error": {"code": "no_preview", "message": "No preview."}})
    content, media_type = found
    return Response(content=content, media_type=media_type)


@router.get("/trash/{trash_id}/media-info")
def trash_media_info(trash_id: str):
    try:
        return trash.media_info(get_engine(), trash_id)
    except FileOperationError as err:
        raise _http_error(err)


@router.get("/trash/{trash_id}/stream")
def trash_stream(trash_id: str, request: Request):
    """Range-capable stream of a trashed file, so the restore comparison can play it."""
    try:
        access, rel, file_name = trash.stream_target(get_engine(), trash_id)
        size = access.size_of(rel)
    except FileOperationError as err:
        raise _http_error(err)
    except Exception as exc:  # noqa: BLE001 - the file vanished from the source
        raise HTTPException(
            status_code=404, detail={"error": {"code": "trash_entry_not_found", "message": str(exc)}}
        ) from exc
    start, end, is_partial = _parse_range(request.headers.get("range"), size)
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1)}
    if is_partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        access.open_range(rel, start, end, wait_timeout=INTERACTIVE_WAIT_SECONDS),
        status_code=206 if is_partial else 200,
        media_type=mimetypes.guess_type(file_name)[0] or "application/octet-stream",
        headers=headers,
    )


class RestoreRequest(BaseModel):
    on_conflict: Literal["ask", "replace", "keep_both"] = "ask"


@router.post("/trash/{trash_id}/restore")
def restore_trashed(trash_id: str, body: RestoreRequest | None = None):
    try:
        return trash.restore_file(get_engine(), trash_id, (body or RestoreRequest()).on_conflict)
    except FileOperationError as err:
        raise _http_error(err)


@router.delete("/trash/{trash_id}")
def purge_trashed(trash_id: str):
    try:
        trash.purge(get_engine(), trash_id)
    except FileOperationError as err:
        raise _http_error(err)
    return {"deleted": True}


@router.delete("/trash")
def empty_trash():
    return {"deleted": trash.purge(get_engine())}
