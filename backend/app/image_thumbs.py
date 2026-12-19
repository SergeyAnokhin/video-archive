"""On-the-fly grid thumbnails for standalone images (`GET /files/{id}/thumb.jpg`).

Video grid previews are pre-rendered collages, but a standalone image used to
be shown by streaming its whole original into every grid tile -- megabytes per
tile, slow over SMB. Here the original is read once, downscaled to a small
JPEG and stored in the local `preview_cache` (never next to the user's files),
so every later request is a small local read.
"""

from __future__ import annotations

import io

from fastapi import HTTPException, Response
from PIL import Image, ImageOps

from app import preview_cache, source_io_settings
from app.media import preview_cache_headers
from app.sources import get_source_access
from app.sources.errors import INTERACTIVE_WAIT_SECONDS, http_error_for_source_failure

# Long side in pixels: enough for the biggest grid tile on a high-DPI screen.
THUMB_MAX_SIDE = 480
THUMB_JPEG_QUALITY = 82


def make_thumbnail(data: bytes, max_side: int = THUMB_MAX_SIDE) -> bytes:
    """Downscaled JPEG of the image in `data` (never upscaled). First frame of
    animations; transparency is flattened onto black like the grid's tile
    background. Raises `OSError`/`ValueError` when `data` is not a decodable image."""
    with Image.open(io.BytesIO(data)) as image:
        # JPEG can be decoded at a reduced scale: far less CPU for big photos.
        image.draft("RGB", (max_side, max_side))
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (0, 0, 0))
            flat.paste(rgba, mask=rgba.getchannel("A"))
            image = flat
        else:
            image = image.convert("RGB")
        image.thumbnail((max_side, max_side), Image.LANCZOS)
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=THUMB_JPEG_QUALITY, optimize=True)
        return out.getvalue()


def serve_image_thumbnail(engine, source_row, *, version: str | None, refresh: str | None) -> Response:
    """Local cache (always on for thumbnails, sized by the preview-cache
    settings) -> source read + downscale -> fill cache. `version` identifies
    the image's content (its modified time and size); an unversioned request
    is generated but not cached. Unreadable source -> retryable 503 / 404; an
    undecodable file -> 422 (the grid then falls back to the original)."""
    headers = preview_cache_headers(version)
    settings = source_io_settings.get_settings(engine) if version else None
    max_bytes = settings["preview_cache_max_mb"] * 1024 * 1024 if settings else 0
    max_age = settings["preview_cache_max_age_days"] if settings else 0
    key = (
        preview_cache.make_key(source_row.id, source_row.relative_path, f"thumb:{THUMB_MAX_SIDE}:{version}", refresh)
        if version
        else ""
    )
    if key:
        cached = preview_cache.get(key, max_age)
        if cached is not None:
            return Response(content=cached, media_type="image/jpeg", headers=headers)

    try:
        access = get_source_access(source_row)
        original = access.read_bytes(source_row.relative_path, wait_timeout=INTERACTIVE_WAIT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - classified (and re-raised as HTTP) below
        raise http_error_for_source_failure(exc, "File not found.") from exc

    try:
        thumb = make_thumbnail(original)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(status_code=422, detail="Cannot build a thumbnail for this image.") from exc

    if key:
        preview_cache.put(key, thumb, max_bytes, max_age)
    return Response(content=thumb, media_type="image/jpeg", headers=headers)
