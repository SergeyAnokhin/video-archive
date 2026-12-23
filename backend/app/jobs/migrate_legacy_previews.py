"""`migrate_legacy_previews` job execution -- brings animated previews made by
older versions to the current format without touching the videos themselves:

- a GIF (of a file or of a folder) is converted to the MP4 that
  `app/jobs/preview.py` writes now, and removed once the MP4 is stored;
- a GIF still in the original flat `ANIMATED_PREVIEW_DIR` layout is picked up
  from there, so the MP4 lands in the current one, which mirrors the video's
  own folder hierarchy.

Driven off the `files`/`directories` tables' authoritative `relative_path`
rather than parsing the flat filename back apart, since `__` (its separator)
isn't guaranteed unambiguous against real folder/file names.
"""

from __future__ import annotations

import tempfile
from pathlib import Path, PurePosixPath

from sqlalchemy import text

from app import preview_render
from app.jobs import service
from app.media import (
    ANIMATED_PREVIEW_DIR,
    animated_preview_relative_paths,
    folder_gif_relative_path,
    folder_mp4_relative_path,
)
from app.sources import SourceAccess, get_source_access


def _flat_gif_relative_path(rel_path: str) -> str:
    encoded = PurePosixPath(rel_path).with_suffix(".gif").as_posix().replace("/", "__")
    return f"{ANIMATED_PREVIEW_DIR}/{encoded}"


def _convert(access: SourceAccess, gif_rel: str, mp4_rel: str) -> None:
    with access.local_copy(gif_rel) as local_gif, tempfile.TemporaryDirectory(prefix="va_preview_out_") as stage_dir:
        local_mp4 = Path(stage_dir) / "preview.mp4"
        preview_render.convert_gif_to_mp4(local_gif, local_mp4)
        access.commit_new_file(local_mp4, mp4_rel)
    access.remote_remove(gif_rel)


def run_migrate_legacy_previews_job(engine, job: dict) -> tuple[str, str]:
    with engine.connect() as conn:
        source_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
        if source_row is None:
            raise RuntimeError("No active source is configured.")
        file_rows = conn.execute(
            text(
                "SELECT id, relative_path FROM files WHERE source_id = :sid AND is_video_supported = 1 "
                "ORDER BY relative_path"
            ),
            {"sid": source_row.id},
        ).all()
        directory_rows = conn.execute(
            text("SELECT relative_path FROM directories WHERE source_id = :sid ORDER BY relative_path"),
            {"sid": source_row.id},
        ).all()
    access = get_source_access(source_row)

    # (name for the log, file id, MP4 to make, GIFs to make it from)
    previews: list[tuple[str, str | None, str, tuple[str, ...]]] = []
    for row in file_rows:
        mp4_rel, gif_rel = animated_preview_relative_paths(row.relative_path)
        previews.append((row.relative_path, row.id, mp4_rel, (gif_rel, _flat_gif_relative_path(row.relative_path))))
    for row in directory_rows:
        path = row.relative_path
        previews.append((path or "(root)", None, folder_mp4_relative_path(path), (folder_gif_relative_path(path),)))

    total = len(previews)
    service.set_job_total_items(engine, job["id"], total)

    converted = 0
    skipped = 0
    failed = 0
    for name, file_id, mp4_rel, gif_rels in previews:
        stop = service.check_stop_requested(job["id"])
        if stop:
            verb = "Cancelled" if stop == "cancel" else "Paused"
            status = "cancelled" if stop == "cancel" else "paused"
            message = f"{verb} after {converted + skipped + failed} of {total} preview(s), {converted} converted."
            service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", message)
            return status, message

        item_id = service.create_job_item(
            engine, job["id"], item_key=name, file_id=file_id, step_name="migrate_preview"
        )
        service.start_job_item(engine, item_id)
        try:
            gif_rel = next((rel for rel in gif_rels if access.exists(rel)), None)
            if gif_rel is not None and not access.exists(mp4_rel):
                _convert(access, gif_rel, mp4_rel)
                service.complete_job_item(engine, item_id, file_id=file_id, message="Converted to MP4.")
                service.log_event(
                    engine, job["id"], file_id, "debug", "job_item_completed", f"Converted the GIF preview of {name}"
                )
                converted += 1
            else:
                service.skip_job_item(engine, item_id, "No GIF preview to convert.")
                skipped += 1
        except Exception as exc:  # noqa: BLE001 - one preview's failure must not abort the job
            failed += 1
            service.fail_job_item(engine, item_id, message=str(exc))
            service.log_event(
                engine, job["id"], file_id, "error", "job_item_failed",
                f"Failed to convert the GIF preview of {name}: {exc}",
            )

    summary = f"Converted {converted} GIF preview(s) to MP4"
    if skipped:
        summary += f", {skipped} skipped"
    if failed:
        summary += f", {failed} failed"
    summary += "."

    status = "failed" if failed and converted == 0 else "completed"
    return status, summary
