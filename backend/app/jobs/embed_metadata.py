"""`embed_metadata` job: write the conversion marker (and the file's tags) into
files the database already knows as converted but whose own metadata carries
nothing (converted before the marker existed, or by an older version).

Each file is copied locally, remuxed with `-c copy` -- the video and audio
bytes are untouched, so quality cannot change -- into a temp file, validated
(same codec, same duration, comparable size, marker readable), and only then
swapped in for the original, exactly like a conversion's safe replace. A file
that already carries a marker is not rewritten; its marker/tags are merged
into the database instead, so the job doubles as "sync this database from the
files". The marker's `stamped=1` says its parameters were reconstructed from
the database's profile record, not observed during the encode.

Scope: the whole source or one directory subtree (`params.path`).
"""

from __future__ import annotations

import time
from pathlib import Path, PurePosixPath

from sqlalchemy import text

from app import (
    conversion,
    conversion_marker,
    conversion_profiles,
    conversion_settings,
    media_probe,
    performance_settings,
    remote_workers,
    remux,
)
from app.jobs import convert_remote, remote_encode, service
from app.jobs.convert import (
    ConversionError,
    ConversionSkipped,
    _effective_params,
    _format_command_for_log,
    _now,
    _resolve_output_directory,
    _temp_output_path,
)
from app.jobs.copy_progress import format_size, make_copy_progress_reporter
from app.media import is_test_artifact, sibling_relative_path
from app.sources import SourceAccess, get_source_access

def _marker_params(profile: dict | None, info: dict) -> dict:
    """Parameters to record for a file converted before markers existed. The
    profile's settings are only trusted when its codec still matches the file
    -- a profile edited since would otherwise describe an encode that never
    happened."""
    actual_codec = info.get("video_codec_name")
    if profile is not None and conversion.ffprobe_codec_name(profile["video_codec"]) == actual_codec:
        return _effective_params(profile, None)
    return {"video_codec": actual_codec}


def _marker_texts(engine, row, source_info: dict) -> tuple[str, str | None]:
    """`(marker, tags value)` to write into `row`'s file."""
    profile = (
        conversion_profiles.get_profile(engine, row.last_conversion_profile_id)
        if row.last_conversion_profile_id
        else None
    )
    marker_text = conversion_marker.build_marker(
        profile["name"] if profile else None, _marker_params(profile, source_info), stamped=True
    )
    return marker_text, conversion_marker.collect_tags_value(engine, row.id)


def _record_rewritten(engine, access: SourceAccess, row, bit_rate: int | None, marker_text: str) -> None:
    """The file was swapped on the source: store its new size/mtime and marker."""
    stat = access.stat_rel(row.relative_path)
    now = _now()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET size_bytes = :size, modified_at = :modified_at, media_probed_at = :now,
                    bit_rate = COALESCE(:bit_rate, bit_rate), conversion_marker = :marker,
                    last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "id": row.id, "size": stat.size, "modified_at": stat.modified_at, "now": now, "bit_rate": bit_rate,
                "marker": marker_text,
            },
        )


def rewrite_on_worker(
    engine, job_id: str, item_id: str, access: SourceAccess, row, header_info: dict, execution: str,
    adopt_marked, marker: tuple[str, str | None] | None = None,
) -> str | None:
    """The remux done by a remote worker, which reads and writes the shared
    storage itself -- no download here, no upload. `None` = do it locally
    (no usable worker, or it could not); the source is untouched then.
    `marker` = `(marker, tags value)` to write instead of the reconstructed
    "converted earlier" one (used for an ignored conversion)."""
    if execution == "local":
        return None
    lease, problems = remote_workers.acquire(engine, row.source_id)
    if lease is None:
        if execution == "remote":
            raise ConversionError(
                "This job is set to run on a remote worker only, but none is usable"
                + (f" ({'; '.join(problems)})." if problems else " (none is enabled).")
            )
        if problems:
            service.log_event(
                engine, job_id, row.id, "warning", "job_item_progress",
                f"⚠️ Remote worker not used ({'; '.join(problems)}); doing it on this backend.",
            )
        return None

    worker = lease.worker
    rel = row.relative_path
    temp_rel = sibling_relative_path(rel, convert_remote.temp_name(PurePosixPath(rel).stem, row.extension))

    def log(level: str, message: str) -> None:
        service.log_event(engine, job_id, row.id, level, "job_item_progress", message)

    try:
        log("info", f"🖥️ Marking on remote worker '{worker['name']}' ({worker['url']})")
        marker_text, tags_value = marker or _marker_texts(engine, row, header_info)
        try:
            outcome = remote_encode.run_remote_remux(
                engine, lease, job_id, row.id, item_id,
                source_rel=rel, source_size=access.stat_rel(rel).size, output_rel=temp_rel,
                marker_text=marker_text, tags_value=tags_value,
                timeout_seconds=conversion_settings.get_settings(engine)["ffmpeg_timeout_seconds"],
                source_id=row.source_id,
            )
        except remote_encode.RemoteUnavailable as exc:
            if execution == "remote":
                raise ConversionError(
                    f"Remote worker '{worker['name']}' unavailable ({exc}); this job is set to run on a worker only."
                ) from exc
            log("warning", f"⚠️ Remote worker '{worker['name']}' unavailable ({exc}); doing it on this backend instead.")
            return None
        except remote_encode.RemoteAlreadyConverted as exc:
            adopt_marked(exc.source_probe)  # adopts the marker and raises ConversionSkipped
            raise ConversionSkipped(str(exc)) from exc
        except remote_encode.RemoteEncodeSkipped as exc:
            raise ConversionSkipped(str(exc)) from exc
        except remote_encode.RemoteEncodeFailed as exc:
            raise ConversionError(str(exc)) from exc

        if not convert_remote.wait_until_visible(access, temp_rel, outcome.result["output_size"]):
            outcome.discard()
            remote_workers.mark_source_unusable(worker["id"], row.source_id)
            raise ConversionError(
                f"The worker '{worker['name']}' finished, but its output is not visible in this source "
                "(its root is probably a different folder). The original was not touched."
            )
        try:
            outcome.commit(rel)
        except remote_encode.RemoteEncodeFailed as exc:
            outcome.discard()
            raise ConversionError(str(exc)) from exc
        log(
            "info",
            f"Replaced file ({format_size(outcome.result['source_size'])} -> "
            f"{format_size(outcome.result['output_size'])})",
        )
    finally:
        lease.release()

    _record_rewritten(engine, access, row, (outcome.result.get("output_probe") or {}).get("bit_rate"), marker_text)
    return "Marker written (remote worker)."


def rewrite_local(
    engine, job_id: str, access: SourceAccess, row, source_path: Path | str, source_info: dict | None,
    marker_text: str, tags_value: str | None, direct_write_enabled: bool,
) -> None:
    """Remux the local copy `source_path` with the marker (`-c copy`: the
    streams are untouched), validate the result and swap it in for the
    original on the source -- the same safe replace as a conversion."""

    def progress(message: str) -> None:
        service.log_event(engine, job_id, row.id, "info", "job_item_progress", message)

    source_size = Path(source_path).stat().st_size
    with _resolve_output_directory(access, source_path, direct_write_enabled) as (directory, allow_direct):
        temp_path = _temp_output_path(directory, Path(row.file_name).stem, row.extension)
        args = remux.build_command(
            source_path, temp_path,
            [*conversion_marker.metadata_args(marker_text, tags_value), *conversion.source_date_args(source_info)],
        )
        progress(f"ffmpeg command: {_format_command_for_log(args)}")
        t0 = time.monotonic()
        timeout = conversion_settings.get_settings(engine)["ffmpeg_timeout_seconds"]
        ok, error = conversion.run_ffmpeg(
            args, timeout=timeout, duration=(source_info or {}).get("duration"),
            should_stop=lambda: service.check_stop_requested(job_id) is not None,
        )
        if not ok:
            temp_path.unlink(missing_ok=True)
            raise ConversionError(f"ffmpeg failed: {error}")
        progress(f"Remuxed in {time.monotonic() - t0:.2f}s")

        output_info = conversion.probe_media(temp_path)
        output_size = temp_path.stat().st_size if temp_path.is_file() else 0
        problem = remux.check_output(source_info or {}, source_size, output_info, output_size, format_size)
        if problem:
            temp_path.unlink(missing_ok=True)
            raise ConversionError(f"Validation failed: {problem}")

        access.commit_new_file(
            temp_path, row.relative_path, allow_direct=allow_direct,
            modified_at=access.stat_rel(row.relative_path).modified_at,
        )
        progress(f"Replaced file ({format_size(source_size)} -> {format_size(output_size)})")

    _record_rewritten(engine, access, row, (output_info or {}).get("bit_rate"), marker_text)


def _embed_one_file(
    engine, job_id: str, item_id: str, access: SourceAccess, row, direct_write_enabled: bool,
    execution: str = "auto",
) -> str:
    """Returns a short outcome message; raises `ConversionSkipped` when the
    file needs no rewrite and `ConversionError` when it cannot be done."""

    def progress(message: str) -> None:
        service.log_event(engine, job_id, row.id, "info", "job_item_progress", message)

    if not access.exists(row.relative_path):
        raise ConversionError("File no longer exists on the source.")

    def adopt_marked(info: dict | None) -> None:
        marker = conversion_marker.read_marker(info)
        if marker is None:
            return
        result = conversion_marker.adopt_from_probe(engine, row.id, info)
        raise ConversionSkipped(
            f"Already marked ({conversion_marker.describe(marker)}); "
            f"database updated ({result['tags_added']} tag(s) merged), file left untouched."
        )

    # Container header first: a file that is already marked is recognised
    # without downloading it (only an unmarked file has to travel).
    header_info = media_probe.probe_header_only(
        access, row.relative_path, row.extension, access.stat_rel(row.relative_path).size
    )
    adopt_marked(header_info)

    # An unmarked file: a remote worker (Settings -> Performance) rewrites it in
    # place on the shared storage when one is online; otherwise it is done here.
    if header_info is not None and header_info.get("has_video_stream"):
        remote_message = rewrite_on_worker(engine, job_id, item_id, access, row, header_info, execution, adopt_marked)
        if remote_message is not None:
            return remote_message

    on_copy_progress = make_copy_progress_reporter(progress)
    with access.local_copy(row.relative_path, on_copy_progress=on_copy_progress) as source_path:
        source_info = conversion.probe_media(source_path)
        if source_info is None or not source_info.get("has_video_stream"):
            raise ConversionError("Not recognized as a video by ffprobe.")

        # Safety net for a header the quick probe could not read.
        adopt_marked(source_info)

        marker_text, tags_value = _marker_texts(engine, row, source_info)
        rewrite_local(
            engine, job_id, access, row, source_path, source_info, marker_text, tags_value, direct_write_enabled
        )
    return "Marker written."


def _process_file(
    engine, job_id: str, access: SourceAccess, row, direct_write_enabled: bool, execution: str = "auto"
) -> str:
    item_id = service.create_job_item(
        engine, job_id, file_id=row.id, item_key=row.relative_path, step_name="embed_metadata_file"
    )
    service.start_job_item(engine, item_id)
    service.log_event(engine, job_id, row.id, "info", "job_item_started", f"Embedding metadata: {row.relative_path}")
    try:
        message = _embed_one_file(engine, job_id, item_id, access, row, direct_write_enabled, execution)
        service.complete_job_item(engine, item_id, output_ref=row.relative_path, message=message)
        service.log_event(engine, job_id, row.id, "info", "job_item_completed", f"Marked {row.relative_path}")
        return "completed"
    except ConversionSkipped as exc:
        service.skip_job_item(engine, item_id, message=str(exc))
        service.log_event(engine, job_id, row.id, "info", "job_item_skipped", f"{row.relative_path}: {exc}")
        return "skipped"
    except Exception as exc:  # noqa: BLE001 - one file's failure must not abort the job
        service.fail_job_item(engine, item_id, message=str(exc))
        service.log_event(engine, job_id, row.id, "error", "job_item_failed", f"Failed {row.relative_path}: {exc}")
        return "failed"


def run_embed_metadata_job(engine, job: dict) -> tuple[str, str]:
    params = job["parameters"] or {}
    relative_path = params.get("path", "") or ""
    execution = params.get("execution", "auto")
    worker_count = max(1, performance_settings.get_settings(engine)["convert_workers"])
    direct_write_enabled = conversion_settings.get_settings(engine)["direct_write_enabled"]

    with engine.connect() as conn:
        source_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
        if source_row is None:
            raise RuntimeError("No active source is configured.")
        clauses = ["source_id = :sid", "is_video_supported = 1", "converted_at IS NOT NULL"]
        binds: dict = {"sid": source_row.id}
        if relative_path:
            clauses.append("(relative_path = :rel OR relative_path LIKE :prefix)")
            binds["rel"] = relative_path
            binds["prefix"] = f"{relative_path}/%"
        rows = conn.execute(
            text(f"SELECT * FROM files WHERE {' AND '.join(clauses)} ORDER BY relative_path"), binds
        ).all()
    candidates = [row for row in rows if not is_test_artifact(row.file_name)]

    service.log_event(
        engine, job["id"], None, "info", "job_parameters",
        f"Parameters: directory='{relative_path or '(whole source)'}', workers={worker_count}, "
        f"direct_write={'on' if direct_write_enabled else 'off'}, {len(candidates)} converted file(s)",
    )
    remote_summary = remote_workers.describe_for_log(engine)
    if remote_summary:
        service.log_event(engine, job["id"], None, "info", "job_parameters", f"🖥️ Remote workers: {remote_summary}")
    total = len(candidates)
    service.set_job_total_items(engine, job["id"], total)
    access = get_source_access(source_row)

    iterator = iter(candidates)
    results, stop = service.run_sliding_window(
        job["id"],
        worker_count,
        lambda: next(iterator, None),
        lambda row: _process_file(engine, job["id"], access, row, direct_write_enabled, execution),
    )

    done = results.count("completed")
    skipped = results.count("skipped")
    failed = results.count("failed")
    if stop:
        verb = "Cancelled" if stop == "cancel" else "Paused"
        message = f"{verb} after {done} of {total} file(s)."
        service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", message)
        return ("cancelled" if stop == "cancel" else "paused"), message

    summary = f"Marked {done} of {total} converted file(s)"
    if skipped:
        summary += f", {skipped} already marked"
    if failed:
        summary += f", {failed} failed"
    summary += "."
    return ("failed" if failed and done == 0 and not skipped else "completed"), summary
