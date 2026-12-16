"""Global tagging settings singleton (Settings §5, Specification §12.2).

Holds the tagging job's non-vocabulary configuration: how many frames to
sample per video, whether to combine them into one collage image before
sending to the provider (default behavior per Specification §12.2), the
pixel resolution each image is sent at, and how many top-scoring tags to
keep. There is no manual "default provider" choice here anymore -- the tag
job picks the active provider by trying enabled `app/provider_entries.py`
entries in priority order (see `app/jobs/tag.py`). The tag vocabulary
itself lives in `app/tags.py`; provider credentials/enablement live in
`app/provider_entries.py` + `app/secrets_store.py`.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text

DEFAULT_SAMPLE_FRAME_COUNT = 9
DEFAULT_COMBINE_INTO_COLLAGE = True
DEFAULT_TOP_TAG_COUNT = 10
DEFAULT_MIN_TAG_SCORE = 0
DEFAULT_IMAGE_RESOLUTION = 360
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def passes_min_score(score: int, min_score: int) -> bool:
    """Whether a model's score keeps a tag: positive, and at or above the
    user's minimum (`min_tag_score`, 0 = no minimum). Used together with
    `top_tag_count` by every place that turns scores into assigned tags."""
    return score > 0 and score >= min_score


def _row_to_dict(row) -> dict:
    return {
        "sample_frame_count": row.sample_frame_count,
        "combine_into_collage": bool(row.combine_into_collage),
        "top_tag_count": row.top_tag_count,
        "min_tag_score": row.min_tag_score,
        "image_resolution": row.image_resolution,
        "request_timeout_seconds": row.request_timeout_seconds,
        # Provider entry the playback screen's one-tap AI tagging uses;
        # None = the first enabled entry (see `app/quick_tag.py`).
        "quick_tag_provider_entry_id": row.quick_tag_provider_entry_id,
        "updated_at": row.updated_at,
    }


def get_settings(engine) -> dict:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM tagging_settings WHERE id = 1")).fetchone()
    return _row_to_dict(row)


def update_settings(engine, data: dict) -> dict:
    now = _now()
    # A per-install id (provider entries are never exported/imported), so an
    # update that doesn't mention it -- e.g. a settings import -- keeps it.
    quick_entry_id = (
        data["quick_tag_provider_entry_id"]
        if "quick_tag_provider_entry_id" in data
        else get_settings(engine)["quick_tag_provider_entry_id"]
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE tagging_settings
                SET sample_frame_count = :frame_count,
                    combine_into_collage = :combine,
                    top_tag_count = :top_count,
                    min_tag_score = :min_score,
                    image_resolution = :resolution,
                    request_timeout_seconds = :timeout,
                    quick_tag_provider_entry_id = :quick_entry_id,
                    updated_at = :now
                WHERE id = 1
                """
            ),
            {
                "quick_entry_id": quick_entry_id or None,
                "frame_count": data.get("sample_frame_count", DEFAULT_SAMPLE_FRAME_COUNT),
                "combine": bool(data.get("combine_into_collage", DEFAULT_COMBINE_INTO_COLLAGE)),
                "top_count": data.get("top_tag_count", DEFAULT_TOP_TAG_COUNT),
                "min_score": max(0, min(100, int(data.get("min_tag_score", DEFAULT_MIN_TAG_SCORE)))),
                "resolution": data.get("image_resolution", DEFAULT_IMAGE_RESOLUTION),
                "timeout": data.get("request_timeout_seconds", DEFAULT_REQUEST_TIMEOUT_SECONDS),
                "now": now,
            },
        )
    return get_settings(engine)


def seed_default_settings(conn) -> None:
    """Idempotently insert the singleton settings row. Called once from
    `init_db()` right after migration 6 creates the table."""
    conn.execute(
        text(
            """
            INSERT OR IGNORE INTO tagging_settings
                (id, sample_frame_count, combine_into_collage, top_tag_count, image_resolution,
                 request_timeout_seconds, updated_at)
            VALUES (1, :frame_count, :combine, :top_count, :resolution, :timeout, :now)
            """
        ),
        {
            "frame_count": DEFAULT_SAMPLE_FRAME_COUNT,
            "combine": DEFAULT_COMBINE_INTO_COLLAGE,
            "top_count": DEFAULT_TOP_TAG_COUNT,
            "resolution": DEFAULT_IMAGE_RESOLUTION,
            "timeout": DEFAULT_REQUEST_TIMEOUT_SECONDS,
            "now": _now(),
        },
    )
