"""Image profile endpoints: CRUD over `app/image_profiles.py`."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import image_profiles as service
from app.db import get_engine

router = APIRouter()


class ImageProfileRequest(BaseModel):
    name: str = Field(min_length=1)
    is_default: bool = False
    max_dimension: int | None = Field(default=None, ge=16, le=20000)
    quality: int = Field(default=service.DEFAULT_QUALITY, ge=service.MIN_QUALITY, le=service.MAX_QUALITY)
    progressive: bool = service.DEFAULT_PROGRESSIVE


def _not_found_error(profile_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "error": {
                "code": "image_profile_not_found",
                "message": f"Image profile not found: {profile_id}",
            }
        },
    )


@router.get("/image-profiles")
def list_image_profiles():
    return {"profiles": service.list_profiles(get_engine())}


@router.post("/image-profiles")
def create_image_profile(body: ImageProfileRequest):
    return service.create_profile(get_engine(), body.model_dump())


@router.put("/image-profiles/{profile_id}")
def update_image_profile(profile_id: str, body: ImageProfileRequest):
    profile = service.update_profile(get_engine(), profile_id, body.model_dump())
    if profile is None:
        raise _not_found_error(profile_id)
    return profile


@router.delete("/image-profiles/{profile_id}")
def delete_image_profile(profile_id: str):
    if not service.delete_profile(get_engine(), profile_id):
        raise _not_found_error(profile_id)
    return {"deleted": True}
