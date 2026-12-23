"""`convert` job execution (Job Model "Job Types", Specification §6.2, §8).

Handles both scopes:

- **directory** (recursive): converts every supported video under a subtree,
  honoring the skip-processed rule and always excluding test-mode artifacts
  (`.original.`/`.variant-` names).
- **file**: either a single production/test conversion, or — when
  `parameters.variants` is present — a variant-comparison sweep that never
  touches the source file at all (Specification §8.3).

Production mode replaces the source only after the converted output passes
validation (Specification §8.1); test mode (single-profile or variants) never
deletes the source (Specification §8.2-8.3).

All file access goes through `app.sources.SourceAccess` (Stage 7) instead of
raw `pathlib`: for a `local` source this is a zero-cost passthrough (same
behavior as before Stage 7); for an `smb` source without direct write access,
the file being converted is downloaded once to a throwaway local temp
directory, encoded there exactly as before, and the result is uploaded back —
renames/removals of files that were never re-encoded (marking an original,
deleting a superseded original) happen directly on the remote source without
re-uploading their bytes.

For an SMB source with per-source direct access enabled
(`app/sources/windows_unc.py`), `local_copy()` already reads straight off the
UNC path with no download. The global `conversion_settings.direct_write_enabled`
switch opts the *write* side into the matching fast path too:
`_resolve_output_directory()` then writes the encode's temp output directly
onto the share (instead of a local scratch dir) and
`commit_new_file()`/`remote_rename()`/`remote_remove()` are called with
`allow_direct=True` so the eventual move is a same-share raw filesystem
rename instead of a download-then-reupload round trip. Off (the default), or
when the source isn't UNC-reachable, behavior is exactly the paragraph above.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Iterator

from sqlalchemy import text

from app import (
    conversion,
    conversion_marker,
    conversion_profiles,
    conversion_settings,
    hardware_accel,
    hardware_decode,
    media_probe,
    performance_settings,
    remote_workers,
    trash,
)
from app.jobs import service
from app.jobs.copy_progress import format_size as _format_size, make_copy_progress_reporter
from app.media import is_test_artifact, sibling_relative_path
from app.sources import SourceAccess, get_source_access


class ConversionError(Exception):
    """Raised when an encode or its validation fails; the source is
    guaranteed untouched whenever this is raised."""


class ConversionSkipped(Exception):
    """Raised when the encode succeeded and validated but should not replace
    the source (e.g. the output ended up larger than the source); the source
    is guaranteed untouched whenever this is raised."""


class ConversionIneffective(ConversionSkipped):
    """The encode was valid but saved less than the configured minimum, so the
    original stays. Carries what the caller needs to record that this file was
    already tried (`_mark_ineffective`) so it is not encoded again."""

    def __init__(self, message: str, *, reduction_percent: float, min_percent: float, source_probe: dict | None):
        super().__init__(message)
        self.reduction_percent = reduction_percent
        self.min_percent = min_percent
        self.source_probe = source_probe


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_resolution(info: dict | None) -> str:
    if not info or not info.get("width") or not info.get("height"):
        return "unknown resolution"
    return f"{info['width']}x{info['height']}"


def _format_command_for_log(args: list[str]) -> str:
    """Windows and POSIX shells quote arguments differently -- using the
    wrong one means a command copied out of the job log can't actually be
    pasted into a terminal to reproduce it (user report: filenames with an
    apostrophe came out as `'s'"'"'` in the log, which is `shlex.join`'s
    POSIX quoting and isn't valid syntax in cmd.exe, forcing a hand-rewrite
    to repro locally). `subprocess.list2cmdline` is the same quoting `Popen`
    itself uses to build the real Windows command line, so it always matches
    what actually ran there."""
    if os.name == "nt":
        return subprocess.list2cmdline(args)
    return shlex.join(args)


def _effective_params(profile: dict, overrides: dict | None) -> dict:
    """`overrides` is a partial dict of any of these same keys -- the variant
    sweep (`_process_variant`) only ever overrides `video_codec`/`crf`/
    `max_dimension`, but every field is override-able here so the "generate
    conversion script" feature (`app/conversion_script.py`) can reuse this
    same merge logic for its own, fuller settings modal."""
    overrides = overrides or {}
    return {
        "video_codec": overrides.get("video_codec", profile["video_codec"]),
        "container": profile["container"],
        "crf": overrides.get("crf", profile["crf"]),
        "drop_audio": overrides.get("drop_audio", profile["drop_audio"]),
        "max_dimension": overrides.get("max_dimension", profile.get("max_dimension")),
        "extra_encoder_args": overrides.get("extra_encoder_args", profile.get("extra_encoder_args")),
        "hardware_accel": overrides.get("hardware_accel", profile.get("hardware_accel", "off")),
        "preset": overrides.get("preset", profile.get("preset", "medium")),
    }


def _temp_output_path(directory: Path, stem: str, container: str) -> Path:
    return directory / f".{stem}.convert-{uuid.uuid4().hex[:8]}.{container}"


@contextmanager
def _resolve_output_directory(
    access: SourceAccess, old_path: Path | str, direct_write_enabled: bool
) -> Iterator[tuple[Path, bool]]:
    """Where to put the ffmpeg temp output for a replace, and whether the
    subsequent `commit_new_file()`/`remote_rename()`/`remote_remove()` calls
    may use the raw-UNC fast path (the `bool` half of the yielded pair,
    passed straight through as their `allow_direct`).

    `old_path` is a UNC path exactly when `access.local_copy()` took its own
    direct-access fast path. Writing the temp file into that same directory
    only makes sense -- instead of it accidentally landing on the network
    share -- when `direct_write_enabled` also opts in; otherwise fall back to
    a real local scratch dir (`stage_output_dir()`, the same helper
    `app/backup.py` uses) so the encode never touches the share until the
    deliberate commit step.

    `old_path` may also be a `str`: a ranged-read URL (`SourceAccess.
    ranged_input()`), i.e. there is no local source file to sit next to, so
    the output always goes to the scratch dir."""
    if isinstance(old_path, str):
        with access.stage_output_dir("") as scratch_dir:
            yield scratch_dir, False
        return
    if str(old_path).startswith("\\\\"):
        if direct_write_enabled:
            yield old_path.parent, True
            return
        with access.stage_output_dir("") as scratch_dir:
            yield scratch_dir, False
        return
    yield old_path.parent, False


def _probe_params(probe: dict | None) -> dict:
    """Maps a `conversion.probe_media()` dict onto the `files` cache
    columns' bind params, for the `UPDATE`/`INSERT` statements below."""
    probe = probe or {}
    return {
        "width": probe.get("width"),
        "height": probe.get("height"),
        "video_codec": probe.get("video_codec_name"),
        "format_name": probe.get("format_name"),
        "bit_rate": probe.get("bit_rate"),
        "conversion_marker": conversion_marker.raw_marker(probe),
    }


def _encode_and_validate(
    engine, job_id: str, file_id: str, item_id: str, source_path: Path | str, temp_path: Path, params: dict,
    *, min_size_reduction_percent: float | None = None, clip: tuple[float, float] | None = None,
    source_size: int | None = None, marker_context: dict | None = None,
) -> dict:
    """`marker_context` (`{"profile_name", "tags_value"}`) makes the encode
    write the conversion marker (and the file's tags) into the output's own
    metadata -- see `app/conversion_marker.py`; unset for tuning/variant
    outputs, which are never a "converted file".

    `clip=(start, duration)` (tuning preview fragments) encodes only that
    stretch of the source; progress and the returned `duration` then refer to
    the clip, and a `start` at or past the source's end raises
    `ConversionError`.

    `source_path` may be an `http://` URL (`SourceAccess.ranged_input()`):
    ffmpeg then reads only the byte ranges it needs, and the caller passes
    `source_size` because there is no local file to `stat()`.

    Returns `{"duration", "source_size", "output_size", "source_probe",
    "output_probe"}`: the source's duration in seconds (from the ffprobe call
    this already performs for max-dimension resolution), so callers can
    persist it without a second probe (re-encoding does not change a video's
    duration), plus the before/after byte sizes (user request: show original
    vs. resulting size in the job log) so callers don't need a third
    `stat()` call of their own. `source_probe`/`output_probe` are the full
    `conversion.probe_media()` dicts for the source and the encoded output,
    already computed here for other purposes (max-dimension decision, the
    result log line) -- callers use them to cache technical metadata
    (resolution/codec/container/bitrate) on the `files` row(s) they write,
    at no extra probe cost.

    Logs a `job_item_progress` event (post-V1, user request) around each
    stage -- probing, the ffmpeg encode itself, and output validation -- so
    a slow conversion's time can be attributed to a specific stage instead
    of sitting silent between "started" and "completed". Also logs the exact
    ffmpeg command line (user request: let the user copy it into a terminal
    to reproduce/inspect the encode themselves).

    `min_size_reduction_percent` (user report): when set, an encode that
    validates fine but doesn't shrink the source by at least this percentage
    (0 = "just don't come out bigger") raises `ConversionSkipped` instead of
    being handed back to the caller -- production/test-mode replace pass
    `app/conversion_settings.py`'s configured threshold so a conversion that
    wasn't actually worth it never lands, while a tuning-sweep variant
    (comparison output, never replaces the source) leaves it unset."""

    def progress(message: str) -> None:
        service.log_event(engine, job_id, file_id, "info", "job_item_progress", message)

    def warn(message: str) -> None:
        service.log_event(engine, job_id, file_id, "warning", "job_item_progress", f"⚠️ {message}")

    t0 = time.monotonic()
    source_info = conversion.probe_media(source_path)
    if source_size is None:
        source_size = Path(source_path).stat().st_size
    max_dim = conversion.effective_max_dimension(source_info, params["max_dimension"])

    clip_start, clip_duration = clip if clip else (None, None)
    clip_length: float | None = None
    if clip:
        source_duration = source_info.get("duration") if source_info else None
        if source_duration is not None and clip_start >= source_duration:
            raise ConversionError(
                f"Clip start {clip_start:g}s is past the end of the source ({source_duration:.1f}s)."
            )
        clip_length = clip_duration if source_duration is None else min(clip_duration, source_duration - clip_start)

    # Upfront availability gate (user's requested hardware_accel may not have
    # a mapping for this codec, or the cached startup probe -- app/hardware_accel.py
    # -- may have found it unusable on this host): resolved before the first
    # ffmpeg command is even built, so a doomed hw attempt never runs.
    requested_hw = params["hardware_accel"]
    effective_hw = requested_hw
    if requested_hw and requested_hw != "off":
        if not conversion.has_hw_mapping(params["video_codec"], requested_hw):
            warn(f"No {requested_hw} encoder for codec {params['video_codec']}; using software encoder (CPU).")
            effective_hw = "off"
        elif not getattr(hardware_accel.check_hardware_accel(), requested_hw, False):
            warn(
                f"The profile asks for {requested_hw.upper()} hardware encoding, but it is not available on this "
                "host; using software encoder (CPU) instead."
            )
            effective_hw = "off"

    # Whether the first attempt will also hardware-decode the source, on top
    # of (or independent of) `effective_hw`'s encoder decision -- decode is
    # attempted automatically whenever available (`conversion.build_ffmpeg_
    # command()`'s `decode_hw=True` default), so a codec/container hw decode
    # can't handle (real archives have plenty of non-h264 sources; the probe
    # that determined `check_hardware_decode()` only verified a synthetic
    # h264 clip) is just as much a reason for the runtime retry below as an
    # encoder failure is.
    source_pix_fmt = source_info.get("pix_fmt") if source_info else None
    hw_decode_backend = hardware_decode.decode_backend_for(source_pix_fmt)
    decode_backend_used = hw_decode_backend is not None

    args = conversion.build_ffmpeg_command(
        source_path,
        temp_path,
        video_codec=params["video_codec"],
        crf=params["crf"],
        drop_audio=params["drop_audio"],
        max_dimension=max_dim,
        extra_encoder_args=params["extra_encoder_args"],
        hardware_accel=effective_hw,
        source_pix_fmt=source_pix_fmt,
        preset=params["preset"],
        clip_start=clip_start,
        clip_duration=clip_duration,
        metadata_args=_marker_args(marker_context, params, effective_hw, source_info),
    )
    progress(f"Probed source in {time.monotonic() - t0:.2f}s")
    # Source resolution/size up front (user request): so the log identifies
    # what file was picked up and its starting parameters before the encode
    # even runs, not just the end result.
    progress(f"Source: {_format_resolution(source_info)}, {_format_size(source_size)}")
    progress(f"ffmpeg command: {_format_command_for_log(args)}")

    # Live within-file progress (post-V1, user request): throttled to at
    # most once a second (or a >=1% jump) so a fast-moving encode doesn't
    # hammer the job_items row with writes -- the Jobs modal polls it every
    # 1.5s anyway (`JobsContext.tsx`), so anything finer would be wasted.
    last_reported = {"pct": -1.0, "at": 0.0}
    last_decile = {"value": 0}  # 0 = nothing logged yet; deciles run 1..10 (10%..100%)

    def on_progress(pct: float) -> None:
        now = time.monotonic()

        decile = min(int(pct // 10), 10)
        while last_decile["value"] < decile:
            last_decile["value"] += 1
            progress(f"Encoding progress: {last_decile['value'] * 10}%")

        if pct - last_reported["pct"] < 1.0 and now - last_reported["at"] < 1.0 and pct < 100.0:
            return
        last_reported["pct"] = pct
        last_reported["at"] = now
        service.update_job_item_progress(engine, item_id, pct)

    def should_stop() -> bool:
        return service.check_stop_requested(job_id) is not None

    # Once per attempt (post-V1, user request "make it visible when hardware
    # acceleration is actually used"): `effective_hw` is the ENCODER,
    # `hw_decode_backend` the (independent) decode side -- either, both, or
    # neither may be active.
    if effective_hw != "off" or decode_backend_used:
        hw_parts = []
        if effective_hw != "off":
            hw_parts.append(f"encode={effective_hw.upper()}")
        if decode_backend_used:
            hw_parts.append(f"decode={hw_decode_backend.upper()}")
        progress(f"🚀 Hardware acceleration active ({', '.join(hw_parts)})")

    t0 = time.monotonic()
    progress(f"Encoding with ffmpeg (codec={params['video_codec']}, crf={params['crf']})")
    duration = clip_length if clip else (source_info.get("duration") if source_info else None)
    timeout = conversion_settings.get_settings(engine)["ffmpeg_timeout_seconds"]
    # Tripped only if this attempt's hardware decode crashes ffmpeg outright
    # (vs. failing cleanly) -- flagged via a mutable cell instead of reading
    # `hardware_decode.decode_backend()` again after the fact, since
    # `mark_runtime_broken()` below would make that immediately report
    # `None` regardless of what actually crashed just now.
    crash_detected = {"value": False}

    def _guard_decode_crash(returncode: int | None) -> None:
        if decode_backend_used and conversion.is_crash_exit_code(returncode):
            crash_detected["value"] = True
            hardware_decode.mark_runtime_broken()

    ok, error = conversion.run_ffmpeg(
        args, timeout=timeout, duration=duration, on_progress=on_progress, should_stop=should_stop,
        on_exit_code=_guard_decode_crash,
    )
    # Runtime fallback: a hardware encode and/or hardware decode that fails
    # at ffmpeg-run time (as opposed to being pre-emptively ruled out above)
    # gets exactly one retry fully in software -- the original error is
    # always logged in full first, so a genuine non-hardware ffmpeg failure
    # is never hidden, only given a second, unambiguous chance to succeed or
    # fail on its own terms.
    if not ok and (effective_hw != "off" or decode_backend_used):
        reason = (
            f"{effective_hw} hardware encode failed ({error})"
            if effective_hw != "off"
            else f"hardware decode failed ({error})"
        )
        note = " Hardware decode crashed ffmpeg -- disabled for the rest of this run." if crash_detected["value"] else ""
        service.log_event(
            engine, job_id, file_id, "warning", "job_item_progress",
            f"⚠️ {reason}; retrying this file with the software encoder.{note}",
        )
        if temp_path.exists():
            temp_path.unlink()
        args = conversion.build_ffmpeg_command(
            source_path,
            temp_path,
            video_codec=params["video_codec"],
            crf=params["crf"],
            drop_audio=params["drop_audio"],
            max_dimension=max_dim,
            extra_encoder_args=params["extra_encoder_args"],
            hardware_accel="off",
            decode_hw=False,
            preset=params["preset"],
            clip_start=clip_start,
            clip_duration=clip_duration,
            metadata_args=_marker_args(marker_context, params, "off", source_info),
        )
        progress(f"ffmpeg command (software fallback): {_format_command_for_log(args)}")
        ok, error = conversion.run_ffmpeg(
            args, timeout=timeout, duration=duration, on_progress=on_progress, should_stop=should_stop
        )
    if not ok:
        if temp_path.exists():
            temp_path.unlink()
        # Elapsed time included even on failure (user report: a failed
        # conversion's log gave no sense of how long it ran before dying --
        # the success-only "Encoded in Xs" line below never fires here).
        raise ConversionError(f"ffmpeg failed after {time.monotonic() - t0:.2f}s: {error}")
    progress(f"Encoded in {time.monotonic() - t0:.2f}s")

    t0 = time.monotonic()
    if not clip and conversion.video_duration(source_info) is None:
        warn("The source does not report its length, so the output could not be checked for completeness.")
    valid, reason = conversion.validate_converted_output(
        temp_path, video_codec=params["video_codec"], container=params["container"],
        source_info=None if clip else source_info,
    )
    if not valid:
        # Validation failed: discard the temp output only. The source has
        # not been touched yet in either mode (Specification §8.1 rule 4).
        temp_path.unlink()
        raise ConversionError(f"Validation failed: {reason}")
    progress(f"Validated output in {time.monotonic() - t0:.2f}s")

    output_size = temp_path.stat().st_size
    output_info = conversion.probe_media(temp_path)
    if marker_context and conversion_marker.read_marker(output_info) is None:
        service.log_event(
            engine, job_id, file_id, "warning", "job_item_progress",
            "⚠️ The conversion marker did not end up in the output's metadata.",
        )
    # Resulting resolution/size (user request): paired with the "Source: ..."
    # line above so the log shows what was taken and what it became without
    # having to cross-reference the ffmpeg command line.
    progress(
        f"Result: {_format_resolution(output_info)}, "
        f"{_format_size(source_size)} -> {_format_size(output_size)} "
        f"({(output_size - source_size) / source_size * 100 if source_size else 0.0:+.1f}%)"
    )
    if min_size_reduction_percent is not None:
        reduction_percent = (source_size - output_size) / source_size * 100 if source_size else 0.0
        if reduction_percent < min_size_reduction_percent:
            temp_path.unlink()
            message = (
                f"Converted output only reduced size by {reduction_percent:.1f}% "
                f"(needs at least {min_size_reduction_percent}%); keeping the original. "
                f"({_format_size(output_size)} vs {_format_size(source_size)})"
            )
            service.log_event(engine, job_id, file_id, "warning", "job_item_progress", message)
            raise ConversionIneffective(
                message, reduction_percent=reduction_percent, min_percent=min_size_reduction_percent,
                source_probe=source_info,
            )

    return {
        "duration": duration,
        "source_size": source_size,
        "output_size": output_size,
        "source_probe": source_info,
        "output_probe": output_info,
    }


def _marker_args(
    marker_context: dict | None, params: dict, effective_hw: str, source_info: dict | None
) -> list[str] | None:
    """`-metadata` arguments for the conversion marker, built for the encoder
    that actually runs (`effective_hw` may differ from the profile's request
    after an availability check or the software retry), plus the source's own
    recording date."""
    if not marker_context:
        return None
    encoder = conversion.resolve_encoder(params["video_codec"], effective_hw)
    marker = conversion_marker.build_marker(marker_context["profile_name"], params, encoder=encoder)
    return [
        *conversion_marker.metadata_args(marker, marker_context.get("tags_value")),
        *conversion.source_date_args(source_info),
    ]


def _marker_context(engine, file_row, profile: dict) -> dict:
    return {
        "profile_name": profile["name"],
        "tags_value": conversion_marker.collect_tags_value(engine, file_row.id),
    }


def _has_preview(access: SourceAccess, rel_path: str, stem: str) -> bool:
    return access.exists(sibling_relative_path(rel_path, f"{stem}.jpg"))


def _replace_production(
    engine, job_id: str, item_id: str, access: SourceAccess, old_path: Path, file_row, profile: dict,
    profile_id: str, *, min_size_reduction_percent: float, direct_write_enabled: bool = False,
) -> dict:
    stem = old_path.stem
    params = _effective_params(profile, None)

    with _resolve_output_directory(access, old_path, direct_write_enabled) as (directory, allow_direct):
        temp_path = _temp_output_path(directory, stem, params["container"])
        encode_result = _encode_and_validate(
            engine, job_id, file_row.id, item_id, old_path, temp_path, params,
            min_size_reduction_percent=min_size_reduction_percent,
            marker_context=_marker_context(engine, file_row, profile),
        )

        final_name = f"{stem}.{params['container']}"
        final_rel = sibling_relative_path(file_row.relative_path, final_name)
        source_modified_at = access.stat_rel(file_row.relative_path).modified_at
        # The original is not erased: it moves into the source's trash (30 days,
        # restorable with a side-by-side comparison) right before the converted
        # file takes its place, and goes back if that fails.
        trash_id = trash.stash_converted_original(
            access, relative_path=file_row.relative_path, size_bytes=file_row.size_bytes,
            replaced_by_relative_path=final_rel,
        )
        try:
            access.commit_new_file(
                temp_path, final_rel, allow_direct=allow_direct, modified_at=source_modified_at
            )
        except BaseException:
            trash.undo_stash(access, trash_id, file_row.relative_path)
            raise
        service.log_event(
            engine, job_id, file_row.id, "info", "job_item_progress",
            f"Replaced source with {final_name}; the original is in the trash for {trash.RETENTION_DAYS} days",
        )

    return _record_production(engine, access, file_row, params, encode_result, final_rel, final_name, profile_id)


def _record_production(
    engine, access: SourceAccess, file_row, params: dict, encode_result: dict, final_rel: str, final_name: str,
    profile_id: str,
) -> dict:
    """The database side of a production replace, once the converted file sits
    at `final_rel` -- shared by the local flow above and the remote-worker flow
    (`jobs/convert_remote.py`)."""
    stem = PurePosixPath(file_row.relative_path).stem
    duration_seconds = encode_result["duration"]
    final_stat = access.stat_rel(final_rel)
    now = _now()

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET relative_path = :rel, file_name = :file_name, extension = :ext,
                    size_bytes = :size, modified_at = :modified_at, is_video_supported = 1,
                    has_preview_asset = :has_preview, converted_at = :now,
                    last_conversion_profile_id = :profile_id,
                    duration_seconds = COALESCE(:duration, duration_seconds),
                    width = :width, height = :height, video_codec = :video_codec,
                    format_name = :format_name, bit_rate = :bit_rate, media_probed_at = :now,
                    conversion_marker = :conversion_marker,
                    last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "rel": final_rel,
                "file_name": final_name,
                "ext": params["container"],
                "size": final_stat.size,
                "modified_at": final_stat.modified_at,
                "has_preview": _has_preview(access, file_row.relative_path, stem),
                "now": now,
                "profile_id": profile_id,
                "duration": duration_seconds,
                "id": file_row.id,
                **_probe_params(encode_result["output_probe"]),
            },
        )

    return {
        "output_ref": final_rel,
        "source_size": encode_result["source_size"],
        "output_size": encode_result["output_size"],
    }


def _replace_test_mode(
    engine, job_id: str, item_id: str, access: SourceAccess, old_path: Path, file_row, profile: dict,
    profile_id: str, *, min_size_reduction_percent: float, direct_write_enabled: bool = False,
) -> dict:
    stem = old_path.stem
    original_ext = file_row.extension
    params = _effective_params(profile, None)

    with _resolve_output_directory(access, old_path, direct_write_enabled) as (directory, allow_direct):
        temp_path = _temp_output_path(directory, stem, params["container"])
        encode_result = _encode_and_validate(
            engine, job_id, file_row.id, item_id, old_path, temp_path, params,
            min_size_reduction_percent=min_size_reduction_percent,
            marker_context=_marker_context(engine, file_row, profile),
        )

        # Original is always renamed, even without a name collision, so
        # preserved originals stay uniformly recognizable (Specification
        # §8.2). Renaming happens directly on the source: the original's
        # bytes never changed, so there is nothing to re-upload for an SMB
        # source.
        original_marked_rel = sibling_relative_path(file_row.relative_path, f"{stem}.original.{original_ext}")
        source_modified_at = access.stat_rel(file_row.relative_path).modified_at
        access.remote_rename(file_row.relative_path, original_marked_rel, allow_direct=allow_direct)
        new_output_name = f"{stem}.{params['container']}"
        new_output_rel = sibling_relative_path(file_row.relative_path, new_output_name)
        access.commit_new_file(
            temp_path, new_output_rel, allow_direct=allow_direct, modified_at=source_modified_at
        )
        service.log_event(
            engine, job_id, file_row.id, "info", "job_item_progress",
            f"Kept original as {stem}.original.{original_ext}, wrote {new_output_name}",
        )

    return _record_test_mode(
        engine, access, file_row, params, encode_result, original_marked_rel, new_output_rel, new_output_name,
        profile_id,
    )


def _record_test_mode(
    engine, access: SourceAccess, file_row, params: dict, encode_result: dict, original_marked_rel: str,
    new_output_rel: str, new_output_name: str, profile_id: str,
) -> dict:
    """The database side of a test-mode conversion (original renamed to
    `<name>.original.<ext>`, converted file next to it); shared with the
    remote-worker flow like `_record_production`."""
    stem = PurePosixPath(file_row.relative_path).stem
    original_ext = file_row.extension
    duration_seconds = encode_result["duration"]
    now = _now()
    has_preview = _has_preview(access, file_row.relative_path, stem)
    orig_stat = access.stat_rel(original_marked_rel)
    new_stat = access.stat_rel(new_output_rel)
    new_file_id = str(uuid.uuid4())

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET relative_path = :rel, file_name = :file_name, extension = :ext,
                    size_bytes = :size, modified_at = :modified_at,
                    has_preview_asset = :has_preview,
                    duration_seconds = COALESCE(:duration, duration_seconds),
                    width = :width, height = :height, video_codec = :video_codec,
                    format_name = :format_name, bit_rate = :bit_rate, media_probed_at = :now,
                    conversion_marker = :conversion_marker,
                    last_scanned_at = :now, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "rel": original_marked_rel,
                "file_name": f"{stem}.original.{original_ext}",
                "ext": original_ext,
                "size": orig_stat.size,
                "modified_at": orig_stat.modified_at,
                "has_preview": has_preview,
                "duration": duration_seconds,
                "now": now,
                "id": file_row.id,
                # Only renamed, bytes unchanged -- the source probe already
                # taken for this same encode is still accurate for it.
                **_probe_params(encode_result["source_probe"]),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO files
                    (id, source_id, directory_id, relative_path, file_name, extension,
                     size_bytes, modified_at, discovered_at, last_scanned_at,
                     is_video_supported, converted_at, last_conversion_profile_id,
                     has_preview_asset, duration_seconds,
                     width, height, video_codec, format_name, bit_rate, media_probed_at,
                     conversion_marker, created_at, updated_at)
                VALUES
                    (:id, :sid, :dir_id, :rel, :file_name, :ext,
                     :size, :modified_at, :now, :now,
                     1, :now, :profile_id,
                     :has_preview, :duration,
                     :width, :height, :video_codec, :format_name, :bit_rate, :now,
                     :conversion_marker, :now, :now)
                """
            ),
            {
                "id": new_file_id,
                "sid": file_row.source_id,
                "dir_id": file_row.directory_id,
                "rel": new_output_rel,
                "file_name": new_output_name,
                "ext": params["container"],
                "size": new_stat.size,
                "modified_at": new_stat.modified_at,
                "duration": duration_seconds,
                "has_preview": has_preview,
                "now": now,
                "profile_id": profile_id,
                **_probe_params(encode_result["output_probe"]),
            },
        )

    return {
        "output_ref": new_output_rel,
        "source_size": encode_result["source_size"],
        "output_size": encode_result["output_size"],
    }


def _upsert_output_file_row(
    engine, file_row, rel: str, name: str, ext: str, stat, has_preview: bool, duration: float | None,
    output_probe: dict | None,
) -> str:
    """Inserts (or, when the path already has a row, updates in place) the
    `files` row of a freshly committed variant / tuning-preview clip next to
    `file_row`, and returns its id.

    A row with this exact path may already exist -- e.g. re-running a sweep
    with a combination an earlier sweep already produced. `commit_new_file()`
    overwrote the file on disk unconditionally, so the DB side must follow the
    same overwrite-in-place semantics (UPDATE) instead of blindly INSERTing a
    second row for the same `(source_id, relative_path)`, which violates that
    pair's UNIQUE constraint."""
    now = _now()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT id FROM files WHERE source_id = :sid AND relative_path = :rel"),
            {"sid": file_row.source_id, "rel": rel},
        ).fetchone()
        output_id = existing.id if existing is not None else str(uuid.uuid4())
        if existing is not None:
            conn.execute(
                text(
                    """
                    UPDATE files
                    SET size_bytes = :size, modified_at = :modified_at, last_scanned_at = :now,
                        is_video_supported = 1, has_preview_asset = :has_preview,
                        duration_seconds = :duration,
                        width = :width, height = :height, video_codec = :video_codec,
                        format_name = :format_name, bit_rate = :bit_rate, media_probed_at = :now,
                        updated_at = :now
                    WHERE id = :id
                    """
                ),
                {
                    "id": existing.id,
                    "size": stat.size,
                    "modified_at": stat.modified_at,
                    "duration": duration,
                    "has_preview": has_preview,
                    "now": now,
                    **_probe_params(output_probe),
                },
            )
        else:
            conn.execute(
                text(
                    """
                    INSERT INTO files
                        (id, source_id, directory_id, relative_path, file_name, extension,
                         size_bytes, modified_at, discovered_at, last_scanned_at,
                         is_video_supported, has_preview_asset, duration_seconds,
                         width, height, video_codec, format_name, bit_rate, media_probed_at,
                         created_at, updated_at)
                    VALUES
                        (:id, :sid, :dir_id, :rel, :file_name, :ext,
                         :size, :modified_at, :now, :now,
                         1, :has_preview, :duration,
                         :width, :height, :video_codec, :format_name, :bit_rate, :now,
                         :now, :now)
                    """
                ),
                {
                    "id": output_id,
                    "sid": file_row.source_id,
                    "dir_id": file_row.directory_id,
                    "rel": rel,
                    "file_name": name,
                    "ext": ext,
                    "size": stat.size,
                    "modified_at": stat.modified_at,
                    "duration": duration,
                    "has_preview": has_preview,
                    "now": now,
                    **_probe_params(output_probe),
                },
            )
    return output_id


def _create_variant(
    engine, job_id: str, item_id: str, access: SourceAccess, old_path: Path, file_row, profile: dict,
    overrides: dict,
) -> dict:
    directory = old_path.parent
    stem = old_path.stem
    params = _effective_params(profile, overrides)
    suffix = conversion.encode_variant_suffix(profile, overrides)

    temp_path = _temp_output_path(directory, stem, params["container"])
    encode_result = _encode_and_validate(engine, job_id, file_row.id, item_id, old_path, temp_path, params)
    duration_seconds = encode_result["duration"]

    variant_name = f"{stem}.variant-{suffix}.{params['container']}"
    variant_rel = sibling_relative_path(file_row.relative_path, variant_name)
    access.commit_new_file(temp_path, variant_rel)

    stat = access.stat_rel(variant_rel)
    has_preview = _has_preview(access, file_row.relative_path, stem)

    variant_id = _upsert_output_file_row(
        engine, file_row, variant_rel, variant_name, params["container"], stat, has_preview,
        duration_seconds, encode_result["output_probe"],
    )

    return {"output_ref": variant_rel, "suffix": suffix}


def _skip_if_marked(engine, file_row, info: dict | None) -> None:
    marker = conversion_marker.read_marker(info)
    if marker is None:
        return
    conversion_marker.adopt_from_probe(engine, file_row.id, info)
    raise ConversionSkipped(
        f"Already converted (marker inside the file: {conversion_marker.describe(marker)}); "
        "database updated, file left untouched."
    )


def _mark_ineffective(
    engine, job_id: str, item_id: str, access: SourceAccess, file_row, profile: dict, mode: str, profile_id: str,
    exc: ConversionIneffective, *, source_path: Path | str | None, direct_write_enabled: bool, execution: str,
) -> None:
    """The encode saved too little and was thrown away -- remember that this
    file was already tried so the next run does not download and encode it
    again. Sets the database flag and, in production mode, rewrites the
    original without re-encoding (`-c copy`) to carry a `skipped=1` marker in
    its own metadata (`source_path` = the local copy we already have; `None` =
    ask a remote worker to remux it in place on the share). Best effort: a
    failure here is logged, never turned into a failed item."""
    from app.jobs import embed_metadata  # local import: embed_metadata imports this module

    def log(level: str, message: str) -> None:
        service.log_event(engine, job_id, file_row.id, level, "job_item_progress", message)

    params = _effective_params(profile, None)
    marker_text = conversion_marker.build_marker(
        profile["name"], params,
        skipped={"saved_percent": exc.reduction_percent, "needed_percent": exc.min_percent},
    )
    tags_value = conversion_marker.collect_tags_value(engine, file_row.id)
    stored_marker: str | None = None

    if mode == "test":
        log("info", "🏷️ Test mode: the file itself is left as it is; marked as processed in the database only.")
    elif conversion_marker.read_marker(exc.source_probe) is not None:
        log("info", "🏷️ The file already carries a conversion marker; it is kept as it is.")
    else:
        try:
            if source_path is not None:
                embed_metadata.rewrite_local(
                    engine, job_id, access, file_row, source_path, exc.source_probe, marker_text, tags_value,
                    direct_write_enabled,
                )
                stored_marker = marker_text
            elif embed_metadata.rewrite_on_worker(
                engine, job_id, item_id, access=access, row=file_row, header_info=exc.source_probe,
                execution=execution, adopt_marked=lambda info: _skip_if_marked(engine, file_row, info),
                marker=(marker_text, tags_value),
            ):
                stored_marker = marker_text
            else:
                log("warning", "⚠️ No remote worker could write the marker; marked in the database only.")
            if stored_marker:
                log("info", "🏷️ Wrote a 'conversion ignored' marker into the file (video and audio untouched).")
        except ConversionSkipped:
            pass  # a marker appeared in the meantime and was adopted
        except Exception as err:  # noqa: BLE001 - best effort, see docstring
            log("warning", f"⚠️ Could not write the marker into the file ({err}); marked in the database only.")

    now = _now()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE files
                SET converted_at = COALESCE(converted_at, :now),
                    last_conversion_profile_id = COALESCE(last_conversion_profile_id, :profile_id),
                    conversion_marker = COALESCE(:marker, conversion_marker), updated_at = :now
                WHERE id = :id
                """
            ),
            {"id": file_row.id, "now": now, "profile_id": profile_id, "marker": stored_marker},
        )


def _convert_one_file(
    engine, job_id: str, item_id: str, access: SourceAccess, file_row, profile: dict, mode: str, profile_id: str,
    *, min_size_reduction_percent: float, direct_write_enabled: bool = False, skip_processed: bool = True,
    execution: str = "auto",
) -> dict:
    if not access.exists(file_row.relative_path):
        raise ConversionError("Source file no longer exists on the source.")

    copy_state: dict[str, float | None] = {"t0": None}

    def _on_copy_start() -> None:
        copy_state["t0"] = time.monotonic()
        service.log_event(
            engine, job_id, file_row.id, "info", "job_item_progress",
            "Copying source file locally (no direct/UNC access)…",
        )

    on_copy_progress = make_copy_progress_reporter(
        lambda message: service.log_event(engine, job_id, file_row.id, "info", "job_item_progress", message)
    )

    # The file itself is the authority, not this database: it may have been
    # converted from another machine or before a restore. Looked up in the
    # container header first, so an already-converted file on a network share
    # is recognised without downloading it.
    if skip_processed:
        header_info = media_probe.probe_header_only(
            access, file_row.relative_path, file_row.extension, access.stat_rel(file_row.relative_path).size
        )
        _skip_if_marked(engine, file_row, header_info)

    # A remote worker (Settings -> Performance) takes the whole item -- no local
    # download -- when one is online; `None` means encode here instead.
    from app.jobs import convert_remote  # local import: convert_remote imports this module

    try:
        remote_outcome = convert_remote.try_convert_remote(
            engine, job_id, item_id, access, file_row, profile, mode, profile_id,
            min_size_reduction_percent=min_size_reduction_percent, skip_processed=skip_processed,
            execution=execution,
        )
    except ConversionIneffective as exc:  # the worker's lease is already released here
        _mark_ineffective(
            engine, job_id, item_id, access, file_row, profile, mode, profile_id, exc,
            source_path=None, direct_write_enabled=direct_write_enabled, execution=execution,
        )
        raise
    if remote_outcome is not None:
        return remote_outcome
    if execution == "local" or remote_workers.list_workers(engine):
        service.log_event(
            engine, job_id, file_row.id, "info", "job_item_progress", "💻 Encoding on this backend (local ffmpeg)"
        )

    with access.local_copy(
        file_row.relative_path, on_copy_start=_on_copy_start, on_copy_progress=on_copy_progress
    ) as old_path:
        if copy_state["t0"] is not None:
            service.log_event(
                engine, job_id, file_row.id, "info", "job_item_progress",
                f"Copy finished in {time.monotonic() - copy_state['t0']:.2f}s",
            )
        if skip_processed:
            # Safety net for a header the quick probe could not read.
            _skip_if_marked(engine, file_row, conversion.probe_media(old_path))
        replace = _replace_test_mode if mode == "test" else _replace_production
        try:
            return replace(
                engine, job_id, item_id, access, old_path, file_row, profile, profile_id,
                min_size_reduction_percent=min_size_reduction_percent, direct_write_enabled=direct_write_enabled,
            )
        except ConversionIneffective as exc:
            _mark_ineffective(
                engine, job_id, item_id, access, file_row, profile, mode, profile_id, exc,
                source_path=old_path, direct_write_enabled=direct_write_enabled, execution=execution,
            )
            raise


def run_convert_job(engine, job: dict) -> tuple[str, str]:
    # Known limitation, not addressed by this pass: `worker_count` below can
    # run several ffmpeg processes concurrently, but a single Intel iGPU only
    # supports a handful of simultaneous QSV/VAAPI encode sessions -- a
    # profile with hardware_accel set and a high parallel_workers count may
    # see some concurrent files' hardware encodes fail and fall back to
    # software (see the runtime retry in _encode_and_validate) rather than
    # all running in hardware at once.
    params = job["parameters"] or {}
    profile = conversion_profiles.get_profile(engine, params.get("profile_id", ""))
    if profile is None:
        raise RuntimeError("Conversion profile not found.")

    mode = params.get("mode", "production")
    # `convert_workers`, not the shared `parallel_workers` (user request
    # 2026-07-30): a convert job against an SMB source reproducibly wedges
    # before its first file when started with more than one worker -- it never
    # reaches `_run_directory_scope`'s first log line -- while the same job at
    # one worker starts in the same second. The blocking call is still being
    # traced (`GET /api/health/thread-dump` is the diagnostic); until then this
    # defaults to 1 so conversion works, without forcing `preview` down to one
    # worker too.
    worker_count = max(1, performance_settings.get_settings(engine)["convert_workers"])
    conv_settings = conversion_settings.get_settings(engine)
    min_size_reduction_percent = conv_settings["min_size_reduction_percent"]
    direct_write_enabled = conv_settings["direct_write_enabled"]

    if job["scope_type"] == "file":
        scope_desc = "single file"
    elif job["scope_type"] == "files":
        scope_desc = (
            f"{len(params.get('file_ids') or [])} selected file(s), "
            f"{len(params.get('directory_paths') or [])} folder(s)"
        )
    else:
        scope_desc = f"directory '{params.get('path') or '(whole source)'}'"
    service.log_event(
        engine, job["id"], None, "info", "job_parameters",
        f"Parameters: scope={scope_desc}, profile='{profile['name']}', mode={mode}, "
        f"workers={worker_count}, min_size_reduction={min_size_reduction_percent}%, "
        f"direct_write={'on' if direct_write_enabled else 'off'}",
    )
    remote_summary = remote_workers.describe_for_log(engine)
    if remote_summary:
        service.log_event(engine, job["id"], None, "info", "job_parameters", f"🖥️ Remote workers: {remote_summary}")

    # Timed individually (user-reported: a job that logged its parameters and
    # then went silent forever): these two calls are everything that happens
    # between the `job_parameters` line and `_run_directory_scope`'s own first
    # log line, so whichever of them is missing here is the one that blocked.
    t0 = time.monotonic()
    with engine.connect() as conn:
        source_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
    if source_row is None:
        raise RuntimeError("No active source is configured.")
    service.log_event(
        engine, job["id"], None, "info", "job_item_progress",
        f"Loaded active source in {time.monotonic() - t0:.2f}s",
    )

    t0 = time.monotonic()
    access = get_source_access(source_row)
    service.log_event(
        engine, job["id"], None, "info", "job_item_progress",
        f"Opened source access in {time.monotonic() - t0:.2f}s",
    )

    if job["scope_type"] == "file":
        return _run_file_scope(
            engine, job, access, params, profile, mode, worker_count, min_size_reduction_percent,
            direct_write_enabled,
        )
    return _run_directory_scope(
        engine, job, access, params, profile, mode, worker_count, min_size_reduction_percent, direct_write_enabled
    )


def _process_convert_file(
    engine, job_id: str, access: SourceAccess, row, profile: dict, mode: str, profile_id: str,
    min_size_reduction_percent: float, direct_write_enabled: bool, skip_processed: bool = True,
    execution: str = "auto",
) -> tuple[str, int | None, int | None]:
    """One directory-scope file, run from inside a batch's thread pool.
    Returns `(status, source_size, output_size)` -- status is
    "completed"/"skipped"/"failed"; failures and skips go through the normal
    job-item/event mechanism (thread-safe, see `app/jobs/service.py`) rather
    than being raised, so one file's outcome can't abort a whole in-flight
    batch. `item_key` (user request) lets the Jobs modal show this file's
    path instead of a raw file id for the currently-running item."""
    item_id = service.create_job_item(
        engine, job_id, file_id=row.id, item_key=row.relative_path, step_name="convert_file"
    )
    service.start_job_item(engine, item_id)
    service.log_event(engine, job_id, row.id, "info", "job_item_started", f"Converting {row.relative_path}")
    try:
        outcome = _convert_one_file(
            engine, job_id, item_id, access, row, profile, mode, profile_id,
            min_size_reduction_percent=min_size_reduction_percent, direct_write_enabled=direct_write_enabled,
            skip_processed=skip_processed, execution=execution,
        )
        service.complete_job_item(engine, item_id, output_ref=outcome["output_ref"], message="Converted.")
        service.log_event(engine, job_id, row.id, "info", "job_item_completed", f"Converted {row.relative_path}")
        return "completed", outcome.get("source_size"), outcome.get("output_size")
    except ConversionSkipped as exc:
        service.skip_job_item(engine, item_id, message=str(exc))
        service.log_event(
            engine, job_id, row.id, "info", "job_item_skipped", f"Skipped {row.relative_path}: {exc}"
        )
        return "skipped", None, None
    except Exception as exc:  # noqa: BLE001 - one file's failure must not abort the job
        service.fail_job_item(engine, item_id, message=str(exc))
        service.log_event(
            engine, job_id, row.id, "error", "job_item_failed", f"Failed to convert {row.relative_path}: {exc}"
        )
        return "failed", None, None


def _run_directory_scope(
    engine, job: dict, access: SourceAccess, params: dict, profile: dict, mode: str, worker_count: int,
    min_size_reduction_percent: float, direct_write_enabled: bool,
) -> tuple[str, str]:
    relative_path = params.get("path", "") or ""
    # A "files" scope converts exactly the ids picked in the library instead
    # of everything under a directory; each file then goes through the same
    # per-file pipeline (and safe-replace rules) as a directory run.
    selected_scope = job["scope_type"] == "files"
    skip_processed = params.get("skip_processed", True)
    profile_id = profile["id"]

    service.log_event(
        engine, job["id"], None, "info", "job_item_progress",
        f"{len(params.get('file_ids') or [])} selected file(s) and "
        f"{len(params.get('directory_paths') or [])} folder(s)"
        if selected_scope
        else f"Directory: {relative_path or '(whole source)'}",
    )

    with engine.connect() as conn:
        source_id = conn.execute(
            text("SELECT id FROM sources WHERE is_active = 1 LIMIT 1")
        ).fetchone().id

        clauses = ["source_id = :sid", "is_video_supported = 1"]
        query_params: dict = {"sid": source_id}
        if selected_scope:
            scope_clause, scope_binds = service.files_scope_clause(params)
            clauses.append(scope_clause)
            query_params.update(scope_binds)
        elif relative_path:
            clauses.append("(relative_path = :rel OR relative_path LIKE :prefix)")
            query_params["rel"] = relative_path
            query_params["prefix"] = f"{relative_path}/%"

        rows = conn.execute(
            text(f"SELECT * FROM files WHERE {' AND '.join(clauses)} ORDER BY relative_path"),
            query_params,
        ).all()

    candidates = [row for row in rows if not is_test_artifact(row.file_name)]

    skipped = 0
    total_source_bytes = 0
    total_output_bytes = 0
    total = len(candidates)
    service.set_job_total_items(engine, job["id"], total)

    # Independent files are converted `worker_count` at a time, submitting
    # the next file as soon as a slot frees up rather than waiting for a
    # whole batch to finish first (post-V1, user request -- see
    # `service.run_sliding_window()`'s docstring for why). `next_item()`
    # also performs the skip-processed check inline: it runs on the calling
    # thread, so a skipped file never consumes a worker slot.
    candidates_iter = iter(candidates)

    def next_item():
        nonlocal skipped
        for row in candidates_iter:
            if skip_processed and row.converted_at:
                item_id = service.create_job_item(
                    engine, job["id"], file_id=row.id, item_key=row.relative_path, step_name="convert_file"
                )
                service.skip_job_item(engine, item_id, "Already converted; skipped.")
                service.log_event(
                    engine, job["id"], row.id, "debug", "job_item_skipped",
                    f"Skipped {row.relative_path} (already converted).",
                )
                skipped += 1
                continue
            return row
        return None

    results, stop = service.run_sliding_window(
        job["id"],
        worker_count,
        next_item,
        lambda row: _process_convert_file(
            engine, job["id"], access, row, profile, mode, profile_id, min_size_reduction_percent,
            direct_write_enabled, skip_processed, params.get("execution", "auto"),
        ),
    )

    processed = 0
    failed = 0
    for status, source_size, output_size in results:
        if status == "completed":
            processed += 1
            if source_size is not None and output_size is not None:
                total_source_bytes += source_size
                total_output_bytes += output_size
        elif status == "skipped":
            skipped += 1
        else:
            failed += 1

    if stop:
        verb = "Cancelled" if stop == "cancel" else "Paused"
        status = "cancelled" if stop == "cancel" else "paused"
        message = f"{verb} after {processed} of {total} file(s)."
        service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", message)
        return status, message

    summary = f"Converted {processed} of {total} file(s)"
    if skipped:
        summary += f", {skipped} skipped"
    if failed:
        summary += f", {failed} failed"
    summary += "."
    if total_source_bytes:
        pct = (total_output_bytes - total_source_bytes) / total_source_bytes * 100
        summary += f" Total size: {_format_size(total_source_bytes)} -> {_format_size(total_output_bytes)} ({pct:+.1f}%)."

    status = "failed" if failed and processed == 0 and total > 0 else "completed"
    return status, summary


def _run_file_scope(
    engine, job: dict, access: SourceAccess, params: dict, profile: dict, mode: str, worker_count: int,
    min_size_reduction_percent: float, direct_write_enabled: bool,
) -> tuple[str, str]:
    file_id = params.get("file_id")
    variants = params.get("variants")
    profile_id = profile["id"]

    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM files WHERE id = :id"), {"id": file_id}).fetchone()
    if row is None:
        raise RuntimeError("File not found.")

    service.log_event(engine, job["id"], None, "info", "job_item_progress", f"File: {row.relative_path}")

    if variants:
        return _run_variant_sweep(engine, job, access, row, profile, variants, worker_count)

    skip_processed = params.get("skip_processed", True)
    item_id = service.create_job_item(
        engine, job["id"], file_id=row.id, item_key=row.relative_path, step_name="convert_file"
    )

    if skip_processed and row.converted_at:
        service.skip_job_item(engine, item_id, "Already converted; skipped.")
        service.log_event(engine, job["id"], row.id, "info", "job_item_skipped", "Already converted; skipped.")
        return "completed", "File already converted; skipped."

    service.start_job_item(engine, item_id)
    service.log_event(engine, job["id"], row.id, "info", "job_item_started", f"Converting {row.relative_path}")
    try:
        outcome = _convert_one_file(
            engine, job["id"], item_id, access, row, profile, mode, profile_id,
            min_size_reduction_percent=min_size_reduction_percent, direct_write_enabled=direct_write_enabled,
            skip_processed=skip_processed, execution=params.get("execution", "auto"),
        )
        service.complete_job_item(engine, item_id, output_ref=outcome["output_ref"], message="Converted.")
        service.log_event(engine, job["id"], row.id, "info", "job_item_completed", f"Converted {row.relative_path}")
        return "completed", "File converted."
    except ConversionSkipped as exc:
        service.skip_job_item(engine, item_id, message=str(exc))
        service.log_event(engine, job["id"], row.id, "info", "job_item_skipped", f"Skipped: {exc}")
        return "completed", str(exc)
    except Exception as exc:  # noqa: BLE001 - failure is reported through the job, not raised further
        service.fail_job_item(engine, item_id, message=str(exc))
        service.log_event(
            engine, job["id"], row.id, "error", "job_item_failed", f"Failed to convert {row.relative_path}: {exc}"
        )
        return "failed", str(exc)


def _process_variant(engine, job_id: str, access: SourceAccess, old_path: Path, row, profile: dict, overrides: dict) -> bool:
    """One variant, run from inside a batch's thread pool -- every variant
    is an independent encode of the same already-local-copied source file
    (see `_run_variant_sweep`), the clearest "one file, many threads" case
    in this codebase (post-V1, user request)."""
    suffix = conversion.encode_variant_suffix(profile, overrides)
    item_id = service.create_job_item(engine, job_id, file_id=row.id, item_key=suffix, step_name="convert_variant")
    service.start_job_item(engine, item_id)
    service.log_event(engine, job_id, row.id, "info", "job_item_started", f"Encoding variant {suffix}")
    try:
        outcome = _create_variant(engine, job_id, item_id, access, old_path, row, profile, overrides)
        service.complete_job_item(engine, item_id, output_ref=outcome["output_ref"], message="Variant produced.")
        service.log_event(engine, job_id, row.id, "info", "job_item_completed", f"Variant {suffix} produced.")
        return True
    except Exception as exc:  # noqa: BLE001 - one variant's failure must not abort the sweep
        service.fail_job_item(engine, item_id, message=str(exc))
        service.log_event(engine, job_id, row.id, "error", "job_item_failed", f"Variant {suffix} failed: {exc}")
        return False


def _run_variant_sweep(
    engine, job: dict, access: SourceAccess, row, profile: dict, variants: list[dict], worker_count: int
) -> tuple[str, str]:
    if not access.exists(row.relative_path):
        raise RuntimeError("Source file no longer exists on the source.")

    processed = 0
    failed = 0
    total = len(variants)
    service.set_job_total_items(engine, job["id"], total)

    copy_state: dict[str, float | None] = {"t0": None}

    def _on_copy_start() -> None:
        copy_state["t0"] = time.monotonic()
        service.log_event(
            engine, job["id"], row.id, "info", "job_item_progress",
            "Copying source file locally (no direct/UNC access)…",
        )

    on_copy_progress = make_copy_progress_reporter(
        lambda message: service.log_event(engine, job["id"], row.id, "info", "job_item_progress", message)
    )

    with access.local_copy(
        row.relative_path, on_copy_start=_on_copy_start, on_copy_progress=on_copy_progress
    ) as old_path:
        if copy_state["t0"] is not None:
            service.log_event(
                engine, job["id"], row.id, "info", "job_item_progress",
                f"Copy finished in {time.monotonic() - copy_state['t0']:.2f}s",
            )
        index = 0
        while index < total:
            stop = service.check_stop_requested(job["id"])
            if stop:
                verb = "Cancelled" if stop == "cancel" else "Paused"
                status = "cancelled" if stop == "cancel" else "paused"
                message = f"{verb} after {processed} of {total} variant(s)."
                service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", message)
                return status, message

            chunk = variants[index : index + worker_count]
            with ThreadPoolExecutor(max_workers=len(chunk)) as executor:
                results = list(
                    executor.map(
                        lambda overrides: _process_variant(engine, job["id"], access, old_path, row, profile, overrides),
                        chunk,
                    )
                )
            for ok in results:
                if ok:
                    processed += 1
                else:
                    failed += 1
            index += worker_count

    summary = f"Produced {processed} of {total} variant(s)"
    if failed:
        summary += f", {failed} failed"
    summary += "."

    status = "failed" if failed and processed == 0 else "completed"
    return status, summary
