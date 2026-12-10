"""`tune_preview` job: encodes one short fragment of a file per parameter set,
for the tuning window's side-by-side comparison (see `app/tune_preview.py`).

Unlike the variant sweep (`jobs/convert.py`) the outputs are throw-away:
`tune-preview_<stem>.<suffix>.s<start>-d<dur>.mp4` next to the original, always
mp4 and without audio (the comparison is visual and the players are muted), no
parameter tags, deleted when the window closes. The source is never touched.

All job items are created up front, in variant order, so the window can map
tile *i* to item *i* of `GET /api/jobs/{id}/items` (ordered by insertion) and
show per-tile progress from the first poll.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import text

from app import conversion, conversion_profiles, conversion_settings, performance_settings, tune_preview
from app.jobs import service
from app.jobs.convert import (
    _effective_params,
    _encode_and_validate,
    _resolve_output_directory,
    _temp_output_path,
    _upsert_output_file_row,
)
from app.media import sibling_relative_path, tune_preview_clip_name
from app.sources import SourceAccess, get_source_access

_CONTAINER = "mp4"


def _clip_params(profile: dict, overrides: dict) -> dict:
    params = _effective_params(profile, overrides)
    params["container"] = _CONTAINER
    params["drop_audio"] = True
    return params


def _produce_clip(
    engine, job_id: str, session_id: str, item_id: str, access: SourceAccess, old_path: Path, row,
    profile: dict, overrides: dict, suffix: str, start: float, duration: float, direct_write_enabled: bool,
) -> str:
    """Returns the clip's relative path."""
    params = _clip_params(profile, overrides)
    clip_name = tune_preview_clip_name(old_path.stem, suffix, start, duration)
    clip_rel = sibling_relative_path(row.relative_path, clip_name)

    with _resolve_output_directory(access, old_path, direct_write_enabled) as (directory, allow_direct):
        temp_path = _temp_output_path(directory, old_path.stem, _CONTAINER)
        try:
            result = _encode_and_validate(
                engine, job_id, row.id, item_id, old_path, temp_path, params, clip=(start, duration)
            )
            if tune_preview.is_closed(session_id) or service.check_stop_requested(job_id):
                # The window was closed while this clip was encoding: it must
                # never land on the source.
                if temp_path.exists():
                    temp_path.unlink()
                raise RuntimeError("Cancelled: the tuning window was closed.")

            # Recorded before the commit so the clip is never an unowned
            # leftover, even for the instant between landing and its DB row.
            tune_preview.register_clip_path(session_id, clip_rel)
            access.commit_new_file(temp_path, clip_rel, allow_direct=allow_direct)
        except BaseException:
            if temp_path.exists():
                temp_path.unlink()
            raise

    stat = access.stat_rel(clip_rel)
    _upsert_output_file_row(
        engine, row, clip_rel, clip_name, _CONTAINER, stat, False, result["duration"], result["output_probe"]
    )
    # Closed while the commit/insert ran: take the clip straight back out.
    tune_preview.remove_clip_if_closed(engine, session_id, clip_rel)
    return clip_rel


def run_tune_preview_job(engine, job: dict) -> tuple[str, str]:
    params = job["parameters"] or {}
    session_id = params.get("session_id", "")
    variants: list[dict] = params.get("variants") or []
    start = float(params.get("start_seconds", 10))
    duration = float(params.get("duration_seconds", 10))

    profile = conversion_profiles.get_profile(engine, params.get("profile_id", ""))
    if profile is None:
        raise RuntimeError("Conversion profile not found.")

    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM files WHERE id = :id"), {"id": params.get("file_id")}).fetchone()
        source_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
    if row is None:
        raise RuntimeError("File not found.")
    if source_row is None:
        raise RuntimeError("No active source is configured.")

    access = get_source_access(source_row)
    if not access.exists(row.relative_path):
        raise RuntimeError("Source file no longer exists on the source.")

    worker_count = max(1, performance_settings.get_settings(engine)["convert_workers"])
    direct_write_enabled = conversion_settings.get_settings(engine)["direct_write_enabled"]
    total = len(variants)
    service.set_job_total_items(engine, job["id"], total)
    service.log_event(
        engine, job["id"], row.id, "info", "job_item_progress",
        f"Tuning preview: {total} clip(s) of {duration:g}s from {start:g}s of {row.relative_path}",
    )

    suffixes = [conversion.encode_variant_suffix(profile, overrides) for overrides in variants]
    item_ids = [
        service.create_job_item(engine, job["id"], file_id=row.id, item_key=suffix, step_name="tune_preview")
        for suffix in suffixes
    ]

    def _one(index: int) -> bool:
        item_id = item_ids[index]
        suffix = suffixes[index]
        service.start_job_item(engine, item_id)
        service.log_event(engine, job["id"], row.id, "info", "job_item_started", f"Encoding preview clip {suffix}")
        try:
            clip_rel = _produce_clip(
                engine, job["id"], session_id, item_id, access, old_path, row, profile, variants[index],
                suffix, start, duration, direct_write_enabled,
            )
            service.complete_job_item(engine, item_id, output_ref=clip_rel, message="Clip produced.")
            return True
        except Exception as exc:  # noqa: BLE001 - one clip's failure must not abort the others
            service.fail_job_item(engine, item_id, message=str(exc))
            service.log_event(engine, job["id"], row.id, "error", "job_item_failed", f"Clip {suffix} failed: {exc}")
            return False

    processed = 0
    failed = 0
    with access.local_copy(row.relative_path) as old_path:
        index = 0
        while index < total:
            stop = service.check_stop_requested(job["id"])
            if stop or tune_preview.is_closed(session_id):
                message = f"Cancelled after {processed} of {total} clip(s)."
                service.log_event(engine, job["id"], None, "info", "job_cancel_honored", message)
                return "cancelled", message
            chunk = list(range(index, min(index + worker_count, total)))
            with ThreadPoolExecutor(max_workers=len(chunk)) as executor:
                for ok in executor.map(_one, chunk):
                    if ok:
                        processed += 1
                    else:
                        failed += 1
            index += worker_count

    summary = f"Produced {processed} of {total} preview clip(s)"
    if failed:
        summary += f", {failed} failed"
    return ("failed" if failed and processed == 0 else "completed"), summary + "."
