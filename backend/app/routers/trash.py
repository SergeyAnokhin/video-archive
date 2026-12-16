"""The source's own trash (see `app/trash.py`): list, preview, restore, delete for good.
Files get in through the ordinary `DELETE /api/files/{id}`."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response

from app import trash
from app.db import get_engine
from app.file_ops import FileOperationError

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


@router.post("/trash/{trash_id}/restore")
def restore_trashed(trash_id: str):
    try:
        return trash.restore_file(get_engine(), trash_id)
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
