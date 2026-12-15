"""Quick AI tagging endpoints (user request): the playback screen's one-tap
"tag this with the default model" button. `POST` starts a background run and
returns at once; the player polls `GET` for progress and clears the "new
tags" dot with `POST .../seen`. See `app/quick_tag.py`.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app import quick_tag as service
from app.db import get_engine

router = APIRouter()

_QUICK_TAG_ERROR_STATUS = {"file_not_found": 404, "no_provider_enabled": 400}


@router.post("/files/{file_id}/quick-tag")
def start_quick_tag(file_id: str):
    try:
        return service.start(get_engine(), file_id)
    except service.QuickTagError as err:
        raise HTTPException(
            status_code=_QUICK_TAG_ERROR_STATUS[err.code],
            detail={"error": {"code": err.code, "message": err.message}},
        )


@router.get("/files/{file_id}/quick-tag")
def get_quick_tag(file_id: str):
    return service.get_state(file_id)


@router.post("/files/{file_id}/quick-tag/seen")
def mark_quick_tag_seen(file_id: str):
    return service.mark_seen(file_id)
