"""`split_by_date` job: move a directory's own media files into nested
`year/month/day` subfolders (user request -- keeps huge camera/photo folders
browsable).

The plan is recomputed at run time from the directory's direct video/image
files in the DB (same set `GET /directories/children` lists), so a restart or
resume simply re-derives what is still in place. Each move goes through
`file_ops.move_file()`, which carries the collage `.jpg`, the animated preview and
the DB row (tags and all) along. A name collision at the destination skips
that file and leaves the original untouched.
"""

from __future__ import annotations

from sqlalchemy import text

from app import date_split, directory_ops
from app.file_ops import FileOperationError, move_file
from app.jobs import service


def run_split_by_date_job(engine, job: dict) -> tuple[str, str]:
    params = job["parameters"] or {}
    path = params.get("path", "") or ""
    levels = tuple(params.get("levels") or ())
    if levels not in date_split.VALID_LEVEL_SETS:
        raise RuntimeError(f"Invalid split levels: {list(levels)}")

    with engine.connect() as conn:
        source = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
        if source is None:
            raise RuntimeError("No active source is configured.")
        directory = conn.execute(
            text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :path"),
            {"sid": source.id, "path": path},
        ).fetchone()
        if directory is None:
            raise RuntimeError(f"Directory not found: {path}")
        rows = date_split.list_split_candidates(conn, directory.id)

    plan: list[tuple[object, str]] = []
    undated = 0
    for row in rows:
        day, _source = date_split.file_date(row.file_name, row.modified_at)
        if day is None:
            undated += 1
            continue
        plan.append((row, date_split.target_subpath(day, levels)))

    total = len(plan)
    service.set_job_total_items(engine, job["id"], total)

    ensured: set[str] = set()
    created_folders = 0
    moved = skipped = failed = 0

    for row, subpath in plan:
        stop = service.check_stop_requested(job["id"])
        if stop:
            verb = "Cancelled" if stop == "cancel" else "Paused"
            message = f"{verb} after {moved} of {total} file(s) moved."
            service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", message)
            return ("cancelled" if stop == "cancel" else "paused"), message

        item_id = service.create_job_item(
            engine, job["id"], item_key=row.relative_path, file_id=row.id, step_name="split_file"
        )
        service.start_job_item(engine, item_id)
        try:
            target = path
            for segment in subpath.split("/"):
                target = f"{target}/{segment}" if target else segment
                if target in ensured:
                    continue
                parent = target.rsplit("/", 1)[0] if "/" in target else ""
                _dir_row, created = directory_ops.ensure_directory(engine, parent, segment)
                ensured.add(target)
                created_folders += int(created)
            move_file(engine, row.id, target)
            service.complete_job_item(engine, item_id, file_id=row.id, message=f"Moved to {target}.")
            service.log_event(engine, job["id"], row.id, "debug", "job_item_completed", f"Moved {row.relative_path} to {target}")
            moved += 1
        except FileOperationError as exc:
            if exc.code == "destination_collision":
                skipped += 1
                service.skip_job_item(engine, item_id, exc.message)
            else:
                failed += 1
                service.fail_job_item(engine, item_id, exc.message)
                service.log_event(engine, job["id"], None, "error", "job_item_failed", f"Failed to move {row.relative_path}: {exc.message}")
        except Exception as exc:  # noqa: BLE001 - one file's failure must not abort the job
            failed += 1
            service.fail_job_item(engine, item_id, str(exc))
            service.log_event(engine, job["id"], None, "error", "job_item_failed", f"Failed to move {row.relative_path}: {exc}")

    summary = f"Moved {moved} of {total} file(s) into {created_folders} new folder(s)"
    if skipped:
        summary += f", skipped {skipped} (name already exists at destination)"
    if undated:
        summary += f", left {undated} without a known date"
    if failed:
        summary += f", {failed} failed"
    summary += "."

    status = "failed" if failed and moved == 0 and total > 0 else "completed"
    return status, summary
