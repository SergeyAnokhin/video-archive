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
from pathlib import Path

from sqlalchemy import text

from app import (
    conversion,
    conversion_marker,
    conversion_profiles,
    conversion_settings,
    media_probe,
    performance_settings,
)
from app.jobs import service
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
from app.media import is_test_artifact
from app.sources import SourceAccess, get_source_access

# A remux shifts a few container bytes around, nothing more. Anything outside
# this window means ffmpeg dropped or duplicated a stream: keep the original.
_MIN_SIZE_RATIO = 0.9
_MAX_SIZE_RATIO = 1.1
_DURATION_TOLERANCE_SECONDS = 1.0


def _marker_params(profile: dict | None, info: dict) -> dict:
    """Parameters to record for a file converted before markers existed. The
    profile's settings are only trusted when its codec still matches the file
    -- a profile edited since would otherwise describe an encode that never
    happened."""
    actual_codec = info.get("video_codec_name")
    if profile is not None and conversion.ffprobe_codec_name(profile["video_codec"]) == actual_codec:
        return _effective_params(profile, None)
    return {"video_codec": actual_codec}


def _embed_one_file(
    engine, job_id: str, item_id: str, access: SourceAccess, row, direct_write_enabled: bool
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
    adopt_marked(
        media_probe.probe_header_only(access, row.relative_path, row.extension, access.stat_rel(row.relative_path).size)
    )

    on_copy_progress = make_copy_progress_reporter(progress)
    with access.local_copy(row.relative_path, on_copy_progress=on_copy_progress) as source_path:
        source_info = conversion.probe_media(source_path)
        if source_info is None or not source_info.get("has_video_stream"):
            raise ConversionError("Not recognized as a video by ffprobe.")

        # Safety net for a header the quick probe could not read.
        adopt_marked(source_info)

        profile = (
            conversion_profiles.get_profile(engine, row.last_conversion_profile_id)
            if row.last_conversion_profile_id
            else None
        )
        marker_text = conversion_marker.build_marker(
            profile["name"] if profile else None, _marker_params(profile, source_info), stamped=True
        )
        tags_value = conversion_marker.collect_tags_value(engine, row.id)
        source_size = Path(source_path).stat().st_size

        with _resolve_output_directory(access, source_path, direct_write_enabled) as (directory, allow_direct):
            temp_path = _temp_output_path(directory, Path(row.file_name).stem, row.extension)
            args = [
                conversion.ffmpeg_path() or "ffmpeg", "-y", "-i", str(source_path),
                "-map", "0:v", "-map", "0:a?", "-c", "copy",
                *conversion_marker.metadata_args(marker_text, tags_value),
                *conversion.container_flags(temp_path, True),
                str(temp_path),
            ]
            progress(f"ffmpeg command: {_format_command_for_log(args)}")
            t0 = time.monotonic()
            timeout = conversion_settings.get_settings(engine)["ffmpeg_timeout_seconds"]
            ok, error = conversion.run_ffmpeg(
                args, timeout=timeout, duration=source_info.get("duration"),
                should_stop=lambda: service.check_stop_requested(job_id) is not None,
            )
            if not ok:
                temp_path.unlink(missing_ok=True)
                raise ConversionError(f"ffmpeg failed: {error}")
            progress(f"Remuxed in {time.monotonic() - t0:.2f}s")

            output_info = conversion.probe_media(temp_path)
            problem = _check_output(source_info, source_size, output_info, temp_path)
            if problem:
                temp_path.unlink(missing_ok=True)
                raise ConversionError(f"Validation failed: {problem}")

            output_size = temp_path.stat().st_size
            access.commit_new_file(temp_path, row.relative_path, allow_direct=allow_direct)
            progress(f"Replaced file ({format_size(source_size)} -> {format_size(output_size)})")

    stat = access.stat_rel(row.relative_path)
    now = _now()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET size_bytes = :size, modified_at = :modified_at, media_probed_at = :now,
                    bit_rate = COALESCE(:bit_rate, bit_rate), last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "id": row.id, "size": stat.size, "modified_at": stat.modified_at, "now": now,
                "bit_rate": (output_info or {}).get("bit_rate"),
            },
        )
    return "Marker written."


def _check_output(source_info: dict, source_size: int, output_info: dict | None, temp_path: Path) -> str | None:
    if output_info is None or not output_info.get("has_video_stream"):
        return "output is not a valid video"
    if output_info.get("video_codec_name") != source_info.get("video_codec_name"):
        return "video codec changed"
    source_duration, output_duration = source_info.get("duration"), output_info.get("duration")
    if source_duration and output_duration and abs(source_duration - output_duration) > _DURATION_TOLERANCE_SECONDS:
        return f"duration changed ({source_duration:.1f}s -> {output_duration:.1f}s)"
    output_size = temp_path.stat().st_size
    if source_size and not (_MIN_SIZE_RATIO <= output_size / source_size <= _MAX_SIZE_RATIO):
        return f"size changed too much ({format_size(source_size)} -> {format_size(output_size)})"
    if conversion_marker.read_marker(output_info) is None:
        return "marker is missing from the output"
    return None


def _process_file(engine, job_id: str, access: SourceAccess, row, direct_write_enabled: bool) -> str:
    item_id = service.create_job_item(
        engine, job_id, file_id=row.id, item_key=row.relative_path, step_name="embed_metadata_file"
    )
    service.start_job_item(engine, item_id)
    service.log_event(engine, job_id, row.id, "info", "job_item_started", f"Embedding metadata: {row.relative_path}")
    try:
        message = _embed_one_file(engine, job_id, item_id, access, row, direct_write_enabled)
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
    total = len(candidates)
    service.set_job_total_items(engine, job["id"], total)
    access = get_source_access(source_row)

    iterator = iter(candidates)
    results, stop = service.run_sliding_window(
        job["id"],
        worker_count,
        lambda: next(iterator, None),
        lambda row: _process_file(engine, job["id"], access, row, direct_write_enabled),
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
