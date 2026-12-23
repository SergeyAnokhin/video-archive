"""The worker's `-c copy` rewrite (task kind `remux`, the `embed_metadata` job):
adds the conversion marker and tags to a file's metadata without touching its
video/audio bytes. Same command and the same output checks as the backend's own
local run (`app/remux.py`); same task lifecycle as an encode (hidden temp
output, the backend then commits or discards it).
"""

from __future__ import annotations

import time
from typing import Callable

from app import conversion, conversion_marker, remux
from app.jobs.copy_progress import format_size
from app.remote_worker.encoder import (
    EncodeFailed,
    EncodeJob,
    EncodeSkipped,
    check_source,
    conversion_command_text,
    keep_source_date,
)


def run_remux(
    job: EncodeJob,
    *,
    log: Callable[[str, str], None],
    on_progress: Callable[[float], None],
    should_stop: Callable[[], bool],
) -> dict:
    """Same result shape as `run_encode`. Raises `EncodeFailed` /
    `EncodeSkipped` (`already_marked`); the temp output never outlives a raise."""

    def discard_output() -> None:
        try:
            job.output.unlink(missing_ok=True)
        except OSError:
            pass

    source_size = check_source(job)
    source_info = conversion.probe_media(job.source)
    if source_info is None or not source_info.get("has_video_stream"):
        raise EncodeFailed("ffprobe could not read the source file as a video.", "unprobeable")
    marker = conversion_marker.read_marker(source_info)
    if marker is not None:
        raise EncodeSkipped(
            f"Already marked ({conversion_marker.describe(marker)}).",
            code="already_marked",
            result={"source_probe": source_info},
        )

    context = job.remux or {}
    args = remux.build_command(
        job.source, job.output,
        [
            *conversion_marker.metadata_args(context.get("marker_text"), context.get("tags_value")),
            *conversion.source_date_args(source_info),
        ],
    )
    log("info", f"Source: {format_size(source_size)}")
    log("info", f"ffmpeg command: {conversion_command_text(args)}")
    t0 = time.monotonic()
    ok, error = conversion.run_ffmpeg(
        args, timeout=job.timeout_seconds, duration=source_info.get("duration"), on_progress=on_progress,
        should_stop=should_stop,
    )
    if not ok:
        discard_output()
        code = "cancelled" if error == "Cancelled." else "encode_failed"
        raise EncodeFailed(f"ffmpeg failed after {time.monotonic() - t0:.2f}s: {error}", code)
    log("info", f"Remuxed in {time.monotonic() - t0:.2f}s")

    output_info = conversion.probe_media(job.output)
    output_size = job.output.stat().st_size if job.output.is_file() else 0
    problem = remux.check_output(source_info, source_size, output_info, output_size, format_size)
    if problem:
        discard_output()
        raise EncodeFailed(f"Validation failed: {problem}", "validation_failed")
    log("info", f"Validated output ({format_size(source_size)} -> {format_size(output_size)})")
    keep_source_date(job, log)

    return {
        "duration": source_info.get("duration"),
        "source_size": source_size,
        "output_size": output_size,
        "source_probe": source_info,
        "output_probe": output_info,
    }
