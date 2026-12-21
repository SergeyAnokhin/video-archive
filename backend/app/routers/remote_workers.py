"""Remote encode workers: saved list + connection check (Settings ->
Performance -> Remote workers). Tokens are accepted on create/update and never
returned -- only `has_token` and the last four characters."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import remote_workers as service
from app.db import get_engine

router = APIRouter()


def _error(code: str, message: str) -> dict:
    # The frontend's ApiError reads `detail.error.message`.
    return {"error": {"code": code, "message": message}}


class WorkerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=300)
    token: str = Field(min_length=1, max_length=300)
    enabled: bool = True


class WorkerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    url: str | None = Field(default=None, min_length=1, max_length=300)
    token: str | None = Field(default=None, max_length=300)
    enabled: bool | None = None


class CheckRequest(BaseModel):
    url: str
    token: str


@router.get("/remote-workers")
def list_remote_workers():
    return service.list_workers(get_engine())


@router.post("/remote-workers")
def create_remote_worker(body: WorkerCreate):
    try:
        return service.create_worker(get_engine(), **body.model_dump())
    except service.InvalidWorker as exc:
        raise HTTPException(status_code=400, detail=_error("invalid_worker", str(exc))) from exc


# Literal paths before the `/{worker_id}` routes (see architecture.md).
@router.post("/remote-workers/check")
def check_unsaved_worker(body: CheckRequest):
    """Test an address + token before saving it."""
    return service.check_connection(get_engine(), body.url, body.token)


@router.put("/remote-workers/{worker_id}")
def update_remote_worker(worker_id: str, body: WorkerUpdate):
    try:
        updated = service.update_worker(get_engine(), worker_id, **body.model_dump())
    except service.InvalidWorker as exc:
        raise HTTPException(status_code=400, detail=_error("invalid_worker", str(exc))) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=_error("not_found", "Worker not found."))
    return updated


@router.delete("/remote-workers/{worker_id}")
def delete_remote_worker(worker_id: str):
    if not service.delete_worker(get_engine(), worker_id):
        raise HTTPException(status_code=404, detail=_error("not_found", "Worker not found."))
    return {"deleted": True}


@router.post("/remote-workers/{worker_id}/check")
def check_saved_worker(worker_id: str):
    worker = service.get_worker(get_engine(), worker_id)
    if worker is None:
        raise HTTPException(status_code=404, detail=_error("not_found", "Worker not found."))
    result = service.check_connection(get_engine(), worker["url"], service.get_token(worker_id) or "")
    # A manual check is also fresh information for the dispatcher.
    service.forget_health(worker_id)
    return result
