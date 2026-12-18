"""Personal 1-5 star rating per tagging model (user request) -- the user's
own verdict on top of Tag Lab's measured like/apply stats
(`app/tag_lab_feedback.py`). Keyed by `(provider_type, model_name)` like
`model_pricing`, so it is shared by every provider entry pointing at the
model and is not lost when entries are deleted or re-imported.

Also holds the report of the last model-list import (`save_import_report()`),
a single row the Settings panel shows under the import button.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import text

MIN_STARS = 1
MAX_STARS = 5
# The "bad model" mark (user request): a manual negative verdict, worse than no
# rating at all. Stored as -1 in the same column, so it sorts below unrated (0).
BAD_RATING = -1


def is_valid_stars(value: int) -> bool:
    return value == BAD_RATING or MIN_STARS <= value <= MAX_STARS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_ratings(engine) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT provider_type, model_name, stars FROM model_ratings ORDER BY provider_type, model_name")
        ).all()
    return [{"provider_type": r.provider_type, "model_name": r.model_name, "stars": r.stars} for r in rows]


def get_stars(engine, provider_type: str, model_name: str) -> int | None:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT stars FROM model_ratings WHERE provider_type = :p AND model_name = :m"),
            {"p": provider_type, "m": model_name},
        ).fetchone()
    return row.stars if row else None


def set_stars(engine, provider_type: str, model_name: str, stars: int | None) -> None:
    """`stars=None` clears the rating. Raises ValueError unless 1..5 or `BAD_RATING`."""
    with engine.begin() as conn:
        if stars is None:
            conn.execute(
                text("DELETE FROM model_ratings WHERE provider_type = :p AND model_name = :m"),
                {"p": provider_type, "m": model_name},
            )
            return
        if not is_valid_stars(stars):
            raise ValueError(f"stars must be between {MIN_STARS} and {MAX_STARS}, or {BAD_RATING} (bad model)")
        conn.execute(
            text(
                """
                INSERT INTO model_ratings (provider_type, model_name, stars, updated_at)
                VALUES (:p, :m, :stars, :now)
                ON CONFLICT(provider_type, model_name) DO UPDATE SET stars = :stars, updated_at = :now
                """
            ),
            {"p": provider_type, "m": model_name, "stars": stars, "now": _now()},
        )


def save_import_report(engine, report: dict) -> dict:
    stamped = {"imported_at": _now(), **report}
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO model_import_log (id, imported_at, report_json) VALUES (1, :at, :report)
                ON CONFLICT(id) DO UPDATE SET imported_at = :at, report_json = :report
                """
            ),
            {"at": stamped["imported_at"], "report": json.dumps(stamped)},
        )
    return stamped


def get_import_report(engine) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT report_json FROM model_import_log WHERE id = 1")).fetchone()
    return json.loads(row.report_json) if row else None
