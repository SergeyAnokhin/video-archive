"""`rescan` job execution (Job Model "Job Types", scope: source or directory).

Refreshes existing metadata for a directory subtree (or the whole source when
no path is given). Unlike the Stage 2 `scan_source()` batch sync, files are
processed one at a time so each becomes a visible `job_items` row with its
own progress, and the loop checks for cooperative cancellation between files
(Job Model "Cancellation Rules").
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from sqlalchemy import text

from app import media_probe
from app.jobs import rescan_checkpoint, service
from app.scan import DiscoveryProgress, discover_filesystem, upsert_directory, upsert_file
from app.sources import get_source_access

# Minimum gap between folder-walk progress writes to `job_items`; the stop
# check still runs after every directory (it's an in-memory lookup).
_DISCOVERY_PROGRESS_INTERVAL_S = 1.0


class _DiscoveryStopped(Exception):
    """Raised from the folder-walk callback to abort discovery on cancel/pause."""

    def __init__(self, stop: str, progress: DiscoveryProgress | None):
        super().__init__(stop)
        self.stop = stop
        self.progress = progress


def _discovery_message(progress: DiscoveryProgress, reused: int = 0) -> str:
    parts = []
    if progress.top_total and progress.top_index:
        parts.append(f"{progress.top_index}/{progress.top_total}")
    if progress.top_name:
        parts.append(progress.top_name)
    parts.append(f"{progress.dirs_scanned} folders")
    parts.append(f"{progress.files_found} files")
    if reused:
        parts.append(f"{reused} folders reused")
    return " · ".join(parts)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_rescan_job(engine, job: dict) -> tuple[str, str]:
    """Handles both the `"rescan"` and `"rescan_with_media_info"` job types --
    the latter additionally probes (ffprobe/mp4-header, via
    `app.media_probe.probe_and_cache()`) and caches technical metadata for
    every video file touched, instead of leaving that to the lazy
    `GET /files/{id}/media-info` endpoint. Only files whose cache is
    currently empty are probed (a changed file's cache was just reset to
    NULL by `upsert_file()` above; an unchanged file's cached probe from a
    prior run/job is left alone), so re-running this on an already-probed
    library is a cheap no-op rather than a full re-probe.

    Both types also probe a video that shrank on disk while not marked
    converted, and mark it converted when the probe matches a profile
    (`media_probe.mark_converted_if_inferred()`) -- recovers a conversion
    whose own DB update never landed, folder-wide."""
    relative_path = (job["parameters"] or {}).get("path", "") or ""
    with_media_info = job["job_type"] == "rescan_with_media_info"

    with engine.connect() as conn:
        source_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
    if source_row is None:
        raise RuntimeError("No active source is configured.")

    source_id = source_row.id
    access = get_source_access(source_row)

    if relative_path and not access.is_dir(relative_path):
        raise RuntimeError(f"Directory not found on source: {relative_path}")

    # The walk can take a long time on a big SMB share, so it is its own job
    # item ("discover"): its progress_pct is the weighted-DFS estimate from
    # `scan.DiscoveryProgress`, its message the current top-level branch, and
    # cancel/pause is honored between directories instead of only after the
    # whole tree has been listed.
    discover_item_id = service.create_job_item(
        engine, job["id"], item_key=relative_path, step_name="discover"
    )
    service.start_job_item(engine, discover_item_id)
    last_write = 0.0
    last_top: tuple[int, str] | None = None
    last_progress: DiscoveryProgress | None = None

    # Folder listings are saved as they arrive (rescan_checkpoint.py), so a
    # restart/resume of this job replays them instead of re-listing the
    # source -- the hours-long part of a big share. Saving is best-effort: a
    # failed write must never abort the scan.
    reused = 0
    save_failed = False
    checkpointed = rescan_checkpoint.count(engine, job["id"])
    if checkpointed:
        service.log_event(
            engine, job["id"], None, "info", "job_item_progress",
            f"Resuming folder walk: {checkpointed} folder listing(s) saved by the earlier run are reused.",
        )

    def _list_dir(rel_dir: str):
        nonlocal reused, save_failed
        saved = rescan_checkpoint.load_listing(engine, job["id"], rel_dir)
        if saved is not None:
            reused += 1
            return saved
        entries = access.scandir(rel_dir)
        try:
            rescan_checkpoint.save_listing(engine, job["id"], rel_dir, entries)
        except Exception as exc:  # noqa: BLE001
            if not save_failed:
                save_failed = True
                service.log_event(
                    engine, job["id"], None, "warning", "job_item_progress",
                    f"Could not save folder-walk checkpoint ({exc}); continuing without.",
                )
        return entries

    def _on_dir(progress: DiscoveryProgress) -> None:
        nonlocal last_write, last_top, last_progress
        last_progress = progress
        stop = service.check_stop_requested(job["id"])
        if stop:
            raise _DiscoveryStopped(stop, progress)
        top = (progress.top_index, progress.top_name)
        if top != last_top and progress.top_name:
            last_top = top
            service.log_event(
                engine, job["id"], None, "info", "job_item_progress",
                f"Walking folders: {_discovery_message(progress)}",
            )
        now_mono = time.monotonic()
        if now_mono - last_write >= _DISCOVERY_PROGRESS_INTERVAL_S:
            last_write = now_mono
            service.update_job_item_progress(
                engine, discover_item_id, progress.fraction * 100, _discovery_message(progress, reused)
            )

    try:
        touched_dirs, touched_files = discover_filesystem(access, relative_path, on_dir=_on_dir, scandir=_list_dir)
    except _DiscoveryStopped as stopped:
        verb = "Cancelled" if stopped.stop == "cancel" else "Paused"
        status = "cancelled" if stopped.stop == "cancel" else "paused"
        scanned = stopped.progress.dirs_scanned if stopped.progress else 0
        message = f"{verb} while walking folders ({scanned} folder(s) listed)."
        service.skip_job_item(engine, discover_item_id, message)
        service.log_event(engine, job["id"], None, "info", f"job_{stopped.stop}_honored", message)
        return status, message
    except Exception as exc:
        service.fail_job_item(engine, discover_item_id, str(exc))
        raise

    service.update_job_item_progress(engine, discover_item_id, 100.0)
    service.complete_job_item(
        engine, discover_item_id,
        message=f"Found {len(touched_dirs)} folders, {len(touched_files)} files"
        + (f" ({reused} folder listings reused)." if reused else "."),
    )
    now = _now()

    # Directories aren't individually meaningful job items; sync them as one
    # batch, same as the whole-source scan does.
    with engine.begin() as conn:
        dir_ids: dict[str, str] = {}
        for rel_dir, (name, parent_rel, has_preview) in touched_dirs.items():
            existing = conn.execute(
                text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = :rel"),
                {"sid": source_id, "rel": rel_dir},
            ).fetchone()
            dir_ids[rel_dir] = upsert_directory(
                conn, source_id, rel_dir, name, parent_rel, has_preview, now,
                existing_id=existing.id if existing else None,
            )

    processed = 0
    failed = 0
    probed = 0
    inferred = 0
    total = len(touched_files)
    service.set_job_total_items(engine, job["id"], total)

    for rel_file, attrs in touched_files.items():
        stop = service.check_stop_requested(job["id"])
        if stop:
            verb = "Cancelled" if stop == "cancel" else "Paused"
            status = "cancelled" if stop == "cancel" else "paused"
            message = f"{verb} after {processed} of {total} file(s)."
            service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", message)
            return status, message

        item_id = service.create_job_item(engine, job["id"], item_key=rel_file, step_name="rescan_file")
        service.start_job_item(engine, item_id)
        try:
            with engine.begin() as conn:
                existing = conn.execute(
                    text(
                        "SELECT id, size_bytes, converted_at FROM files "
                        "WHERE source_id = :sid AND relative_path = :rel"
                    ),
                    {"sid": source_id, "rel": rel_file},
                ).fetchone()
                shrank_unconverted = (
                    existing is not None
                    and attrs["is_video_supported"]
                    and existing.converted_at is None
                    and attrs["size_bytes"] < (existing.size_bytes or 0)
                )
                file_id = upsert_file(
                    conn, source_id, dir_ids[attrs["directory_rel"]], rel_file, attrs, now,
                    existing_id=existing.id if existing else None,
                )
                needs_probe = shrank_unconverted
                if with_media_info and attrs["is_video_supported"] and not needs_probe:
                    probed_row = conn.execute(
                        text("SELECT media_probed_at FROM files WHERE id = :id"), {"id": file_id}
                    ).fetchone()
                    needs_probe = probed_row is not None and probed_row.media_probed_at is None

            message = "Metadata refreshed."
            if needs_probe:
                probe = media_probe.probe_and_cache(
                    engine, access, file_id, rel_file, attrs["extension"], attrs["size_bytes"], attrs["modified_at"],
                )
                if probe is not None:
                    probed += 1
                    message = "Metadata refreshed; media info probed."
                else:
                    message = "Metadata refreshed; media info could not be probed."
                if shrank_unconverted:
                    profile = media_probe.mark_converted_if_inferred(engine, file_id, attrs["extension"], probe)
                    if profile is not None:
                        inferred += 1
                        message += f" Marked converted ({profile['name']})."
                        service.log_event(
                            engine, job["id"], file_id, "info", "job_item_progress",
                            f"{rel_file} shrank on disk and matches profile {profile['name']}; marked converted.",
                        )

            service.complete_job_item(engine, item_id, file_id=file_id, message=message)
            service.log_event(engine, job["id"], file_id, "debug", "job_item_completed", f"Rescanned {rel_file}")
            processed += 1
        except Exception as exc:  # noqa: BLE001 - one file's failure must not abort the job
            failed += 1
            service.fail_job_item(engine, item_id, message=str(exc))
            service.log_event(
                engine, job["id"], None, "error", "job_item_failed", f"Failed to rescan {rel_file}: {exc}"
            )

    removed = _remove_stale(engine, source_id, relative_path, touched_dirs, touched_files)

    summary = f"Rescanned {processed} of {total} file(s)"
    if with_media_info:
        summary += f", probed {probed} file(s) for media info"
    if inferred:
        summary += f", marked {inferred} file(s) converted"
    if failed:
        summary += f", {failed} failed"
    if removed:
        summary += f", removed {removed} stale record(s)"
    summary += "."

    status = "failed" if failed and processed == 0 and total > 0 else "completed"
    return status, summary


def _remove_stale(
    engine,
    source_id: str,
    relative_path: str,
    touched_dirs: dict[str, tuple[str, str | None, bool]],
    touched_files: dict[str, dict],
) -> int:
    with engine.begin() as conn:
        if relative_path:
            prefix = f"{relative_path}/%"
            file_rows = conn.execute(
                text(
                    "SELECT id, relative_path FROM files WHERE source_id = :sid "
                    "AND (relative_path = :rel OR relative_path LIKE :prefix)"
                ),
                {"sid": source_id, "rel": relative_path, "prefix": prefix},
            ).all()
            dir_rows = conn.execute(
                text(
                    "SELECT id, relative_path FROM directories WHERE source_id = :sid "
                    "AND (relative_path = :rel OR relative_path LIKE :prefix)"
                ),
                {"sid": source_id, "rel": relative_path, "prefix": prefix},
            ).all()
        else:
            file_rows = conn.execute(
                text("SELECT id, relative_path FROM files WHERE source_id = :sid"), {"sid": source_id}
            ).all()
            dir_rows = conn.execute(
                text("SELECT id, relative_path FROM directories WHERE source_id = :sid"), {"sid": source_id}
            ).all()

        stale_files = [{"id": row.id} for row in file_rows if row.relative_path not in touched_files]
        stale_dirs = [{"id": row.id} for row in dir_rows if row.relative_path not in touched_dirs]

        if stale_files:
            conn.execute(text("DELETE FROM files WHERE id = :id"), stale_files)
        if stale_dirs:
            conn.execute(text("DELETE FROM directories WHERE id = :id"), stale_dirs)

    return len(stale_files) + len(stale_dirs)
