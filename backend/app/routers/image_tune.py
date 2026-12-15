"""Photo tuning endpoints (`app/image_tune.py`, `app/image_convert.py`): render
comparison variants of one photo, read them back, and apply the chosen
parameters to the library file."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from app import conversion_settings, image_convert, image_profiles, image_tune
from app.db import get_engine
from app.source_access import get_active_source_or_404
from app.sources import get_source_access

router = APIRouter()

_ERROR_STATUS = {
    "file_missing_on_source": 404,
    "destination_exists": 409,
    "not_smaller": 409,
    "animated_image": 400,
    "image_decode_failed": 422,
    "image_encode_failed": 500,
}


def _error(code: str, message: str, status: int) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message}})


def _convert_error(err: image_convert.ImageConvertError) -> HTTPException:
    return _error(err.code, err.message, _ERROR_STATUS.get(err.code, 400))


def _get_image_row(file_id: str):
    engine = get_engine()
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        row = conn.execute(
            text(
                "SELECT id, relative_path, file_name, extension, is_image_supported FROM files "
                "WHERE id = :id AND source_id = :sid"
            ),
            {"id": file_id, "sid": source.id},
        ).fetchone()
    if row is None:
        raise _error("file_not_found", f"File not found: {file_id}", 404)
    if not row.is_image_supported:
        raise _error("not_an_image", "Only photos can be tuned here.", 400)
    return source, row


class VariantSpec(BaseModel):
    max_dimension: int | None = Field(default=None, ge=16, le=20000)
    quality: int = Field(ge=image_profiles.MIN_QUALITY, le=image_profiles.MAX_QUALITY)
    progressive: bool = True


class RunVariantsRequest(BaseModel):
    file_id: str
    session_id: str | None = None
    variants: list[VariantSpec] = Field(min_length=1, max_length=8)


@router.post("/image-tune/run")
def run_variants(body: RunVariantsRequest):
    source, row = _get_image_row(body.file_id)
    access = get_source_access(source)
    try:
        with access.local_copy(row.relative_path) as path:
            return image_tune.run_variants(
                body.session_id, path, [variant.model_dump() for variant in body.variants]
            )
    except image_convert.ImageConvertError as err:
        raise _convert_error(err) from err


@router.get("/image-tune/{session_id}/variants/{index}")
def get_variant(session_id: str, index: int):
    path = image_tune.variant_path(session_id, index)
    if path is None:
        raise _error("tune_variant_not_found", "Tuning variant not found (the session may have expired).", 404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.delete("/image-tune/{session_id}")
def close_session(session_id: str):
    image_tune.close_session(session_id)
    return {"deleted": True}


class ApplyRequest(BaseModel):
    file_id: str
    max_dimension: int | None = Field(default=None, ge=16, le=20000)
    quality: int = Field(ge=image_profiles.MIN_QUALITY, le=image_profiles.MAX_QUALITY)
    progressive: bool = True


@router.post("/image-tune/apply")
def apply_to_file(body: ApplyRequest):
    """Safe-replaces the library photo with its JPEG re-encode at the given
    parameters (only if smaller by the global minimum size reduction)."""
    source, row = _get_image_row(body.file_id)
    engine = get_engine()
    min_reduction = conversion_settings.get_settings(engine)["min_size_reduction_percent"]
    try:
        return image_convert.replace_file(
            engine,
            get_source_access(source),
            row,
            max_dimension=body.max_dimension,
            quality=body.quality,
            progressive=body.progressive,
            min_size_reduction_percent=min_reduction,
        )
    except image_convert.ImageConvertError as err:
        raise _convert_error(err) from err
