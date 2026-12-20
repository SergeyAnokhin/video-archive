"""Backup and restore endpoints (API §14, Specification §19, Backup Format).

Creating and restoring a backup both run as jobs (`backup`/`restore` job
types, `scope_type: "maintenance"`) since they touch the source's technical
folder and, for SMB, involve a network round-trip (Job Model "Job Types").
Listing and deleting a backup package are fast metadata-only operations and
stay synchronous, same as conversion-profile CRUD.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from app import backup
from app.db import get_engine
from app.jobs import service
from app.source_access import get_active_source_or_404
from app.sources import get_source_access

router = APIRouter()


def _backup_not_found_error(backup_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"error": {"code": "backup_not_found", "message": f"Backup not found: {backup_id}"}},
    )


@router.get("/backups")
def list_backups():
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
    access = get_source_access(source)
    return {"backups": backup.list_backups(access)}


class CreateBackupRequest(BaseModel):
    include_secrets: bool = False


@router.post("/backups")
def create_backup(body: CreateBackupRequest):
    engine = get_engine()
    with engine.connect() as conn:
        get_active_source_or_404(conn)

    return service.create_job(
        engine,
        job_type="backup",
        scope_type="maintenance",
        scope_ref=None,
        parameters={"include_secrets": body.include_secrets},
    )


class RestoreBackupRequest(BaseModel):
    backup_id: str
    # None: restore machine-specific settings only if the backup came from this
    # system; True: restore them anyway; False: never.
    include_machine_settings: bool | None = None


@router.post("/backups/restore")
def restore_backup(body: RestoreBackupRequest):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
    access = get_source_access(source)
    if not any(b["id"] == body.backup_id for b in backup.list_backups(access)):
        raise _backup_not_found_error(body.backup_id)

    return service.create_job(
        engine,
        job_type="restore",
        scope_type="maintenance",
        scope_ref=body.backup_id,
        parameters={"backup_id": body.backup_id, "include_machine_settings": body.include_machine_settings},
    )


@router.get("/backups/{backup_id}/download")
def download_backup(backup_id: str):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
    access = get_source_access(source)
    data = backup.read_backup_bytes(access, backup_id)
    if data is None:
        raise _backup_not_found_error(backup_id)
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{backup_id}.zip"'},
    )


# Backups hold library metadata and settings only (no media), so they stay far
# below this; the cap just stops an accidental huge upload from filling memory.
MAX_UPLOAD_BYTES = 256 * 1024 * 1024


@router.post("/backups/upload")
async def upload_backup(request: Request):
    """Add a backup zip from the user's own disk. The raw zip is the request
    body (no multipart form, so no extra dependency)."""
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
    access = get_source_access(source)

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"error": {"code": "backup_too_large", "message": "Backup file is too large."}},
        )
    data = await request.body()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"error": {"code": "backup_too_large", "message": "Backup file is too large."}},
        )
    try:
        return await run_in_threadpool(backup.import_backup, access, data)
    except backup.BackupImportError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "backup_invalid", "message": str(exc)}},
        ) from exc
    except backup.BackupExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail={"error": {"code": "backup_exists", "message": "This backup is already in the list."}},
        ) from exc


@router.delete("/backups/{backup_id}")
def delete_backup(backup_id: str):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
    access = get_source_access(source)
    if not backup.delete_backup(access, backup_id):
        raise _backup_not_found_error(backup_id)
    return {"deleted": True}
