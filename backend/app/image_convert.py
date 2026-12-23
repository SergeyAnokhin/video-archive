"""Photo recompression: decode once, re-encode as JPEG at any number of
(max_dimension, quality) settings, and safely replace a library photo.

Everything here is Pillow-only (no ffmpeg). The aspect ratio is always kept:
`max_dimension` caps the *longer* side and never upscales (same convention as
video `max_dimension`). EXIF orientation is baked into the pixels, the ICC
profile and remaining EXIF are carried over. Used by the tuning window
(`app/image_tune.py` renders the comparison variants) and by
`POST /api/image-tune/apply` (`replace_file()` below).
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy import text

from app.media import sibling_relative_path

JPEG_EXTENSIONS = frozenset({"jpg", "jpeg"})


class ImageConvertError(Exception):
    """A user-facing failure; `code` is the API error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PreparedImage:
    """A decoded, orientation-corrected, JPEG-compatible image plus the
    metadata worth carrying into every re-encode."""

    image: Image.Image
    exif: bytes | None
    icc_profile: bytes | None

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height


def _flatten_to_jpeg_mode(image: Image.Image) -> Image.Image:
    """JPEG has no alpha: composite transparent pixels onto white. Grayscale
    stays grayscale (smaller); everything else (CMYK, palette, 16-bit...)
    becomes RGB."""
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    if has_alpha:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode in ("L", "RGB"):
        return image
    if image.mode == "I;16":
        # Plain convert("RGB") of a 16-bit image clips instead of scaling.
        return image.point(lambda value: value / 256).convert("L")
    return image.convert("RGB")


def prepare_image(path: Path) -> PreparedImage:
    try:
        with Image.open(path) as opened:
            if getattr(opened, "is_animated", False) and getattr(opened, "n_frames", 1) > 1:
                raise ImageConvertError(
                    "animated_image", "Animated images cannot be recompressed (only a still frame would survive)."
                )
            icc_profile = opened.info.get("icc_profile")
            transposed = ImageOps.exif_transpose(opened)
            exif = transposed.getexif()
            exif_bytes = exif.tobytes() if len(exif) else None
            image = _flatten_to_jpeg_mode(transposed)
            image.load()
    except ImageConvertError:
        raise
    except Exception as exc:  # noqa: BLE001 - any decode failure is the same user-facing outcome
        raise ImageConvertError("image_decode_failed", f"Could not read the image: {exc}") from exc
    return PreparedImage(image=image, exif=exif_bytes, icc_profile=icc_profile)


def target_size(width: int, height: int, max_dimension: int | None) -> tuple[int, int]:
    """Aspect-preserving size under a longer-side cap; never upscales."""
    longer = max(width, height)
    if not max_dimension or longer <= max_dimension:
        return width, height
    scale = max_dimension / longer
    return max(1, round(width * scale)), max(1, round(height * scale))


def encode_jpeg(
    prepared: PreparedImage, dest: Path, *, max_dimension: int | None, quality: int, progressive: bool = True
) -> dict:
    """Writes `dest` as JPEG and returns `{width, height, size_bytes}`."""
    width, height = target_size(prepared.width, prepared.height, max_dimension)
    image = prepared.image
    if (width, height) != (prepared.width, prepared.height):
        image = image.resize((width, height), Image.Resampling.LANCZOS)
    save_args: dict = {"format": "JPEG", "quality": quality, "optimize": True, "progressive": progressive}
    if prepared.exif:
        save_args["exif"] = prepared.exif
    if prepared.icc_profile:
        save_args["icc_profile"] = prepared.icc_profile
    try:
        image.save(dest, **save_args)
    except Exception as exc:  # noqa: BLE001
        raise ImageConvertError("image_encode_failed", f"Could not encode JPEG: {exc}") from exc
    return {"width": width, "height": height, "size_bytes": dest.stat().st_size}


def replace_file(engine, access, file_row, *, max_dimension: int | None, quality: int, progressive: bool,
                 min_size_reduction_percent: float) -> dict:
    """Safe replace of one library photo with its JPEG re-encode.

    Encode into a local scratch file first; the original is touched only after
    that succeeded *and* the result is smaller by at least
    `min_size_reduction_percent` (otherwise `not_smaller`, source untouched).
    A `.png`/`.webp`/... source ends up as `<stem>.jpg` (old file removed, same
    `files` row so tags/favorites follow); a `.jpg`/`.jpeg` source keeps its
    name. Returns the updated `files` row fields."""
    rel = file_row.relative_path
    if not access.exists(rel):
        raise ImageConvertError("file_missing_on_source", "The photo no longer exists on the source.")

    extension = file_row.extension.lower()
    final_rel = rel if extension in JPEG_EXTENSIONS else sibling_relative_path(rel, f"{Path(rel).stem}.jpg")
    if final_rel != rel and access.exists(final_rel):
        raise ImageConvertError(
            "destination_exists", f"{Path(final_rel).name} already exists next to this photo."
        )

    with tempfile.TemporaryDirectory(prefix="va-image-convert-") as scratch, access.local_copy(rel) as source_path:
        source_size = source_path.stat().st_size
        prepared = prepare_image(source_path)
        temp_path = Path(scratch) / "out.jpg"
        result = encode_jpeg(prepared, temp_path, max_dimension=max_dimension, quality=quality, progressive=progressive)

        limit = source_size * (1 - min_size_reduction_percent / 100)
        if result["size_bytes"] >= source_size or result["size_bytes"] > limit:
            raise ImageConvertError(
                "not_smaller",
                f"The result ({result['size_bytes']} B) is not smaller than the original ({source_size} B) "
                f"by the required {min_size_reduction_percent:g}%; the original was left untouched.",
            )
        access.commit_new_file(temp_path, final_rel, modified_at=access.stat_rel(rel).modified_at)
        if final_rel != rel:
            access.remote_remove(rel)

    stat = access.stat_rel(final_rel)
    now = datetime.now(timezone.utc).isoformat()
    final_name = Path(final_rel).name
    final_extension = Path(final_rel).suffix.lstrip(".").lower()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET relative_path = :rel, file_name = :name, extension = :ext, size_bytes = :size,
                    modified_at = :modified_at, width = :width, height = :height,
                    last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "rel": final_rel,
                "name": final_name,
                "ext": final_extension,
                "size": stat.size,
                "modified_at": stat.modified_at,
                "width": result["width"],
                "height": result["height"],
                "now": now,
                "id": file_row.id,
            },
        )
        # The perceptual hash described the old pixels; it is recomputed lazily.
        conn.execute(text("DELETE FROM file_similarity_signatures WHERE file_id = :id"), {"id": file_row.id})
    return {
        "relative_path": final_rel,
        "file_name": final_name,
        "size_bytes": stat.size,
        "source_size_bytes": source_size,
        "width": result["width"],
        "height": result["height"],
    }
