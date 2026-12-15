"""Image profile CRUD: saved photo recompression parameter sets.

The photo counterpart of `conversion_profiles.py`. A profile is `max_dimension`
(cap on the longer side, aspect ratio always kept, never upscales; NULL keeps
the size), JPEG `quality` and `progressive`. The output is always JPEG, so no
codec/container fields exist. Used by the image tuning window
(`app/image_tune.py`) and, later, batch conversion.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import text

DEFAULT_QUALITY = 82
DEFAULT_PROGRESSIVE = True
MIN_QUALITY = 1
MAX_QUALITY = 100


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "is_default": bool(row.is_default),
        "max_dimension": row.max_dimension,
        "quality": row.quality,
        "progressive": bool(row.progressive),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def list_profiles(engine) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM image_profiles ORDER BY name COLLATE NOCASE")).all()
    return [_row_to_dict(row) for row in rows]


def get_profile(engine, profile_id: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM image_profiles WHERE id = :id"), {"id": profile_id}).fetchone()
    return _row_to_dict(row) if row else None


def create_profile(engine, data: dict) -> dict:
    profile_id = str(uuid.uuid4())
    now = _now()
    is_default = bool(data.get("is_default", False))

    with engine.begin() as conn:
        if is_default:
            conn.execute(text("UPDATE image_profiles SET is_default = 0"))
        conn.execute(
            text(
                """
                INSERT INTO image_profiles
                    (id, name, is_default, max_dimension, quality, progressive, created_at, updated_at)
                VALUES
                    (:id, :name, :is_default, :max_dimension, :quality, :progressive, :now, :now)
                """
            ),
            {
                "id": profile_id,
                "name": data["name"],
                "is_default": is_default,
                "max_dimension": data.get("max_dimension"),
                "quality": data.get("quality", DEFAULT_QUALITY),
                "progressive": bool(data.get("progressive", DEFAULT_PROGRESSIVE)),
                "now": now,
            },
        )
    return get_profile(engine, profile_id)


def update_profile(engine, profile_id: str, data: dict) -> dict | None:
    existing = get_profile(engine, profile_id)
    if existing is None:
        return None

    merged = {**existing, **data}
    is_default = bool(merged["is_default"])

    with engine.begin() as conn:
        if is_default:
            conn.execute(
                text("UPDATE image_profiles SET is_default = 0 WHERE id != :id"), {"id": profile_id}
            )
        conn.execute(
            text(
                """
                UPDATE image_profiles
                SET name = :name, is_default = :is_default, max_dimension = :max_dimension,
                    quality = :quality, progressive = :progressive, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "id": profile_id,
                "name": merged["name"],
                "is_default": is_default,
                "max_dimension": merged["max_dimension"],
                "quality": merged["quality"],
                "progressive": bool(merged["progressive"]),
                "now": _now(),
            },
        )
    return get_profile(engine, profile_id)


def delete_profile(engine, profile_id: str) -> bool:
    with engine.begin() as conn:
        result = conn.execute(text("DELETE FROM image_profiles WHERE id = :id"), {"id": profile_id})
    return result.rowcount > 0
