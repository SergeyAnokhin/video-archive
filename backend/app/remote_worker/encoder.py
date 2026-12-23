"""The worker's encode: probe -> ffmpeg (with the software retry) -> validate ->
size check, with no database and no job machinery.

Mirrors `app/jobs/convert.py::_encode_and_validate` step for step (same
ffmpeg command builder, same hardware gating and one-shot software retry, same
validation and minimum-size-reduction rule) so a file encoded here is
indistinguishable from one encoded by the backend itself. Messages go through
`log`, progress through `on_progress`; the caller (`tasks.py`) owns threading.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app import conversion, conversion_marker, hardware_accel, hardware_decode
from app.jobs.copy_progress import format_size


class EncodeFailed(Exception):
    """The encode did not produce a valid output; `code` is machine-readable."""

    def __init__(self, message: str, code: str = "encode_failed"):
        super().__init__(message)
        self.code = code


class EncodeSkipped(Exception):
    """Nothing to keep, source untouched, temp output already deleted: either
    the output saved too little (`code="skipped"`, with `reduction_percent` and
    the source's probe in `result` so the backend can record the attempt) or the source already
    carries the conversion marker (`code="already_marked"`, with its probe in
    `result` so the backend can adopt the marker into its database)."""

    def __init__(self, message: str, code: str = "skipped", result: dict | None = None):
        super().__init__(message)
        self.code = code
        self.result = result


@dataclass
class EncodeJob:
    source: Path
    output: Path
    params: dict
    expected_source_size: int | None = None
    clip: tuple[float, float] | None = None
    min_size_reduction_percent: float | None = None
    marker: dict | None = None  # {"profile_name": str, "tags_value": str | None}
    timeout_seconds: int = 3600
    # Stop right after probing when the source already carries the conversion
    # marker (a second lossy encode visibly degrades quality).
    skip_if_marked: bool = False
    # `kind="remux"` (the `embed_metadata` job): a `-c copy` rewrite that adds
    # the marker and tags, `{"marker_text": str, "tags_value": str | None}`.
    kind: str = "encode"
    remux: dict | None = None


def check_source(job: EncodeJob) -> int:
    """The source's size, after proving it exists under this worker's root and
    is the file the backend means (same size)."""
    if not job.source.is_file():
        raise EncodeFailed(f"Source file not found under this worker's root: {job.source.name}", "source_missing")
    source_size = job.source.stat().st_size
    if job.expected_source_size is not None and job.expected_source_size != source_size:
        raise EncodeFailed(
            f"Source size differs ({format_size(source_size)} here, backend expects "
            f"{format_size(job.expected_source_size)}): the worker's root is not the same folder as the "
            "backend's source.",
            "source_mismatch",
        )
    return source_size


def _resolution(info: dict | None) -> str:
    if not info or not info.get("width") or not info.get("height"):
        return "unknown resolution"
    return f"{info['width']}x{info['height']}"


def keep_source_date(job: EncodeJob, log: Callable[[str, str], None]) -> None:
    """Gives the output the source's own file date (it travels with the rename
    into place), so an archive sorted by date stays in order."""
    try:
        source = job.source.stat()
        os.utime(job.output, ns=(source.st_atime_ns, source.st_mtime_ns))
    except OSError as exc:
        log("warning", f"⚠️ Could not keep the source's file date: {exc}")


def _marker_args(job: EncodeJob, effective_hw: str, source_info: dict) -> list[str] | None:
    if not job.marker:
        return None
    encoder = conversion.resolve_encoder(job.params["video_codec"], effective_hw)
    marker = conversion_marker.build_marker(job.marker["profile_name"], job.params, encoder=encoder)
    return [
        *conversion_marker.metadata_args(marker, job.marker.get("tags_value")),
        *conversion.source_date_args(source_info),
    ]


def run_encode(
    job: EncodeJob,
    *,
    log: Callable[[str, str], None],
    on_progress: Callable[[float], None],
    should_stop: Callable[[], bool],
) -> dict:
    """Returns `{duration, source_size, output_size, source_probe,
    output_probe}` (the shape `_encode_and_validate` returns). Raises
    `EncodeFailed` / `EncodeSkipped`; the temp output never outlives a raise."""
    params = job.params

    def discard_output() -> None:
        try:
            job.output.unlink(missing_ok=True)
        except OSError:
            pass

    source_size = check_source(job)

    t0 = time.monotonic()
    source_info = conversion.probe_media(job.source)
    if source_info is None:
        raise EncodeFailed("ffprobe could not read the source file.", "unprobeable")
    if job.skip_if_marked and conversion_marker.read_marker(source_info) is not None:
        marker = conversion_marker.read_marker(source_info)
        raise EncodeSkipped(
            f"Already converted (marker inside the file: {conversion_marker.describe(marker)}).",
            code="already_marked",
            result={"source_probe": source_info},
        )
    max_dim = conversion.effective_max_dimension(source_info, params["max_dimension"])

    clip_start, clip_duration = job.clip if job.clip else (None, None)
    clip_length: float | None = None
    if job.clip:
        source_duration = source_info.get("duration")
        if source_duration is not None and clip_start >= source_duration:
            raise EncodeFailed(f"Clip start {clip_start:g}s is past the end of the source ({source_duration:.1f}s).")
        clip_length = clip_duration if source_duration is None else min(clip_duration, source_duration - clip_start)

    requested_hw = params["hardware_accel"]
    effective_hw = requested_hw
    if requested_hw and requested_hw != "off":
        if not conversion.has_hw_mapping(params["video_codec"], requested_hw):
            log("warning", f"⚠️ No {requested_hw} encoder for codec {params['video_codec']}; using software encoder (CPU).")
            effective_hw = "off"
        elif not getattr(hardware_accel.check_hardware_accel(), requested_hw, False):
            log(
                "warning",
                f"⚠️ The profile asks for {requested_hw.upper()} hardware encoding, but it is not available on "
                "this host; using software encoder (CPU) instead.",
            )
            effective_hw = "off"

    source_pix_fmt = source_info.get("pix_fmt")
    decode_backend = hardware_decode.decode_backend_for(source_pix_fmt)
    decode_backend_used = decode_backend is not None

    def build(hw: str, decode_hw: bool) -> list[str]:
        return conversion.build_ffmpeg_command(
            job.source,
            job.output,
            video_codec=params["video_codec"],
            crf=params["crf"],
            drop_audio=params["drop_audio"],
            max_dimension=max_dim,
            extra_encoder_args=params["extra_encoder_args"],
            hardware_accel=hw,
            decode_hw=decode_hw,
            source_pix_fmt=source_pix_fmt,
            preset=params["preset"],
            clip_start=clip_start,
            clip_duration=clip_duration,
            metadata_args=_marker_args(job, hw, source_info),
        )

    args = build(effective_hw, True)
    log("info", f"Probed source in {time.monotonic() - t0:.2f}s")
    log("info", f"Source: {_resolution(source_info)}, {format_size(source_size)}")
    log("info", f"ffmpeg command: {conversion_command_text(args)}")

    if effective_hw != "off" or decode_backend_used:
        parts = []
        if effective_hw != "off":
            parts.append(f"encode={effective_hw.upper()}")
        if decode_backend_used:
            parts.append(f"decode={decode_backend.upper()}")
        log("info", f"🚀 Hardware acceleration active ({', '.join(parts)})")

    last_decile = {"value": 0}

    def progress(pct: float) -> None:
        decile = min(int(pct // 10), 10)
        while last_decile["value"] < decile:
            last_decile["value"] += 1
            log("info", f"Encoding progress: {last_decile['value'] * 10}%")
        on_progress(pct)

    t0 = time.monotonic()
    log("info", f"Encoding with ffmpeg (codec={params['video_codec']}, crf={params['crf']})")
    duration = clip_length if job.clip else source_info.get("duration")
    crash = {"value": False}

    def guard_decode_crash(returncode: int | None) -> None:
        if decode_backend_used and conversion.is_crash_exit_code(returncode):
            crash["value"] = True
            hardware_decode.mark_runtime_broken()

    ok, error = conversion.run_ffmpeg(
        args, timeout=job.timeout_seconds, duration=duration, on_progress=progress, should_stop=should_stop,
        on_exit_code=guard_decode_crash,
    )
    if not ok and error != "Cancelled." and (effective_hw != "off" or decode_backend_used):
        reason = (
            f"{effective_hw} hardware encode failed ({error})"
            if effective_hw != "off"
            else f"hardware decode failed ({error})"
        )
        note = " Hardware decode crashed ffmpeg -- disabled for the rest of this run." if crash["value"] else ""
        log("warning", f"⚠️ {reason}; retrying this file with the software encoder.{note}")
        discard_output()
        args = build("off", False)
        log("info", f"ffmpeg command (software fallback): {conversion_command_text(args)}")
        ok, error = conversion.run_ffmpeg(
            args, timeout=job.timeout_seconds, duration=duration, on_progress=progress, should_stop=should_stop
        )
    if not ok:
        discard_output()
        code = "cancelled" if error == "Cancelled." else "encode_failed"
        raise EncodeFailed(f"ffmpeg failed after {time.monotonic() - t0:.2f}s: {error}", code)
    log("info", f"Encoded in {time.monotonic() - t0:.2f}s")

    t0 = time.monotonic()
    if not job.clip and conversion.video_duration(source_info) is None:
        log(
            "warning",
            "⚠️ The source does not report its length, so the output could not be checked for completeness.",
        )
    valid, reason = conversion.validate_converted_output(
        job.output, video_codec=params["video_codec"], container=params["container"],
        source_info=None if job.clip else source_info,
    )
    if not valid:
        discard_output()
        raise EncodeFailed(f"Validation failed: {reason}", "validation_failed")
    log("info", f"Validated output in {time.monotonic() - t0:.2f}s")

    output_size = job.output.stat().st_size
    output_info = conversion.probe_media(job.output)
    if job.marker and conversion_marker.read_marker(output_info) is None:
        log("warning", "⚠️ The conversion marker did not end up in the output's metadata.")
    change = (output_size - source_size) / source_size * 100 if source_size else 0.0
    log(
        "info",
        f"Result: {_resolution(output_info)}, {format_size(source_size)} -> {format_size(output_size)} ({change:+.1f}%)",
    )
    if job.min_size_reduction_percent is not None:
        reduction = (source_size - output_size) / source_size * 100 if source_size else 0.0
        if reduction < job.min_size_reduction_percent:
            discard_output()
            message = (
                f"Converted output only reduced size by {reduction:.1f}% "
                f"(needs at least {job.min_size_reduction_percent}%); keeping the original. "
                f"({format_size(output_size)} vs {format_size(source_size)})"
            )
            log("warning", message)
            raise EncodeSkipped(
                message,
                result={"reduction_percent": reduction, "source_probe": source_info},
            )

    keep_source_date(job, log)
    return {
        "duration": duration,
        "source_size": source_size,
        "output_size": output_size,
        "source_probe": source_info,
        "output_probe": output_info,
    }


def conversion_command_text(args: list[str]) -> str:
    """The command as a copy-pasteable line for this machine's shell (same
    quoting rule as the backend's own `_format_command_for_log`)."""
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
