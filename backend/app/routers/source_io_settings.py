"""Source-access settings endpoint (user request 2026-12-10): SMB connection
pool size and the local preview cache. See `app/source_io_settings.py`."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import preview_cache, source_io_settings as service
from app.db import get_engine
from app.sources import smb_backend

router = APIRouter()


class SourceIoSettingsRequest(BaseModel):
    smb_pool_size: int = Field(default=service.DEFAULT_SMB_POOL_SIZE, ge=service.MIN_SMB_POOL_SIZE, le=service.MAX_SMB_POOL_SIZE)
    preview_cache_enabled: bool = service.DEFAULT_PREVIEW_CACHE_ENABLED
    preview_cache_max_mb: int = Field(
        default=service.DEFAULT_PREVIEW_CACHE_MAX_MB,
        ge=service.MIN_PREVIEW_CACHE_MAX_MB,
        le=service.MAX_PREVIEW_CACHE_MAX_MB,
    )
    preview_cache_max_age_days: int = Field(
        default=service.DEFAULT_PREVIEW_CACHE_MAX_AGE_DAYS,
        ge=service.MIN_PREVIEW_CACHE_MAX_AGE_DAYS,
        le=service.MAX_PREVIEW_CACHE_MAX_AGE_DAYS,
    )


def _with_cache_stats(settings: dict) -> dict:
    return {**settings, "cache_dir": str(preview_cache.cache_dir()), "cache_stats": preview_cache.stats()}


@router.get("/source-io-settings")
def get_source_io_settings():
    return _with_cache_stats(service.get_settings(get_engine()))


@router.put("/source-io-settings")
def update_source_io_settings(body: SourceIoSettingsRequest):
    engine = get_engine()
    settings = service.update_settings(engine, body.model_dump())
    smb_backend.set_pool_size(settings["smb_pool_size"])
    return _with_cache_stats(settings)


@router.delete("/source-io-settings/preview-cache")
def clear_preview_cache():
    return {"deleted_entries": preview_cache.clear()}
