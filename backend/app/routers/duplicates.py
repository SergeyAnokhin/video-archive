"""Duplicates screen endpoints: start a search job, read its latest result,
dismiss a pair (see `app/duplicates.py`, `app/jobs/duplicates.py`)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app import duplicates
from app.db import get_engine
from app.jobs import service
from app.source_access import get_active_source_or_404

router = APIRouter()


class StartDuplicatesRequest(BaseModel):
    path: str = ""
    kinds: list[Literal["video", "image"]] = Field(default_factory=lambda: ["video", "image"], min_length=1)


@router.post("/jobs/duplicates")
def start_duplicates_job(body: StartDuplicatesRequest):
    engine = get_engine()
    path = body.path.strip("/")
    with engine.connect() as conn:
        source = get_active_source_or_404(conn)
        if path:
            known = conn.execute(
                text("SELECT 1 FROM directories WHERE source_id = :sid AND relative_path = :path"),
                {"sid": source.id, "path": path},
            ).fetchone()
            if known is None:
                raise HTTPException(
                    status_code=404,
                    detail={"error": {"code": "directory_not_found", "message": f"Directory not found: {path}"}},
                )
        # One search at a time (only the latest result is kept): asking again
        # while one is queued, running or paused (a second tab, a double
        # click, the screen opening twice) joins it instead of starting another.
        active = conn.execute(
            text(
                "SELECT id FROM jobs WHERE job_type = 'duplicates' "
                "AND status IN ('queued', 'running', 'paused') ORDER BY created_at DESC LIMIT 1"
            )
        ).fetchone()
    if active is not None:
        return service.get_job(engine, active.id)
    return service.create_job(
        engine,
        job_type="duplicates",
        scope_type="directory" if path else "source",
        scope_ref=path or None,
        parameters={"path": path, "kinds": sorted(set(body.kinds))},
    )


@router.get("/duplicates")
def get_duplicates():
    return duplicates.list_results(get_engine())


class DismissRequest(BaseModel):
    file_a_id: str
    file_b_id: str


@router.post("/duplicates/dismiss")
def dismiss_duplicate(body: DismissRequest):
    duplicates.dismiss_pair(get_engine(), body.file_a_id, body.file_b_id)
    return {"dismissed": True}
