"""`tune_preview` job: encodes one short fragment of a file per parameter set,
for the tuning window's side-by-side comparison (see `app/tune_preview.py`).

Unlike the variant sweep (`jobs/convert.py`) the outputs are throw-away:
`tune-preview_<stem>.<suffix>.s<start>-d<dur>.mp4` next to the original, always
mp4 and without audio (the comparison is visual and the players are muted), no
parameter tags, deleted when the window closes. The source is never touched.

All job items are created up front, in variant order, so the window can map
tile *i* to item *i* of `GET /api/jobs/{id}/items` (ordered by insertion) and
show per-tile progress from the first poll.

The source is read with `SourceAccess.ranged_input()`: for an SMB/WebDAV file
ffmpeg pulls only the byte ranges of the fragment through a loopback HTTP
server instead of the job downloading the whole video first. If that read
fails, the clip is retried once from a full `local_copy()` (downloaded lazily,
shared by every clip).

`reference_clip` prepends one extra item (suffix `ref`, index 0): the same
fragment re-encoded near-lossless to H.264/yuv420p at the source resolution, so
a source the browser cannot play (wmv/avi/mkv...) still has a tile to compare
the variants against.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from sqlalchemy import text

from app import (
    conversion,
    conversion_profiles,
    conversion_settings,
    performance_settings,
    remote_workers,
    tune_preview,
)
from app.jobs import convert_remote, remote_encode, service
from app.jobs.convert import (
    ConversionError,
    _effective_params,
    _encode_and_validate,
    _resolve_output_directory,
    _temp_output_path,
    _upsert_output_file_row,
)
from app.media import sibling_relative_path, tune_preview_clip_name
from app.sources import SourceAccess, get_source_access

_CONTAINER = "mp4"
REFERENCE_SUFFIX = "ref"
# Near-lossless, browser-playable stand-in for an unplayable original. The
# explicit `None`s beat the profile's own max_dimension / encoder args.
REFERENCE_OVERRIDES = {
    "video_codec": "h264",
    "crf": 14,
    "preset": "veryfast",
    "max_dimension": None,
    "hardware_accel": "off",
    "extra_encoder_args": ["-pix_fmt", "yuv420p"],
}


# The finished item's message tells the tuning window where the clip was
# encoded (it shows the time next to this); the frontend parses the worker
# form in `utils/tunePreviewTiming.ts`, so keep the two in step.
CLIP_PRODUCED_LOCALLY = "Clip produced."


def clip_produced_on_worker(worker_name: str) -> str:
    return f"Clip produced on worker '{worker_name}'."


def _clip_params(profile: dict, overrides: dict) -> dict:
    params = _effective_params(profile, overrides)
    params["container"] = _CONTAINER
    params["drop_audio"] = True
    return params


def _produce_clip(
    engine, job_id: str, session_id: str, item_id: str, access: SourceAccess, source: Path | str, row,
    profile: dict, overrides: dict, suffix: str, start: float, duration: float, direct_write_enabled: bool,
) -> str:
    """Returns the clip's relative path. `source` is a local path or a
    ranged-read URL (see the module docstring)."""
    params = _clip_params(profile, overrides)
    stem = PurePosixPath(row.relative_path).stem
    clip_name = tune_preview_clip_name(stem, suffix, start, duration)
    clip_rel = sibling_relative_path(row.relative_path, clip_name)

    with _resolve_output_directory(access, source, direct_write_enabled) as (directory, allow_direct):
        temp_path = _temp_output_path(directory, stem, _CONTAINER)
        try:
            result = _encode_and_validate(
                engine, job_id, row.id, item_id, source, temp_path, params, clip=(start, duration),
                source_size=row.size_bytes if isinstance(source, str) else None,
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


def _produce_clip_remote(
    engine, job_id: str, session_id: str, item_id: str, access: SourceAccess, row, profile: dict, overrides: dict,
    suffix: str, start: float, duration: float, execution: str = "auto",
) -> tuple[str, str] | None:
    """`(clip path, worker name)` for a clip encoded by a remote worker (see
    `jobs/convert_remote.py`), or `None` when no worker is online / it could
    not do it and the caller should encode here. Same landing rules as
    `_produce_clip`: a closed window never gets a clip, the path is registered
    before it is committed."""
    if execution == "local":
        return None
    lease, problems = remote_workers.acquire(engine, row.source_id)
    if lease is None:
        if execution == "remote":
            raise ConversionError(
                "This preview is set to run on a remote worker only, but none is usable"
                + (f" ({'; '.join(problems)})." if problems else " (none is enabled).")
            )
        return None
    worker = lease.worker
    try:
        params = _clip_params(profile, overrides)
        stem = PurePosixPath(row.relative_path).stem
        clip_name = tune_preview_clip_name(stem, suffix, start, duration)
        clip_rel = sibling_relative_path(row.relative_path, clip_name)
        temp_rel = sibling_relative_path(row.relative_path, convert_remote.temp_name(stem, _CONTAINER))
        try:
            outcome = remote_encode.run_remote_encode(
                engine, lease, job_id, row.id, item_id,
                source_rel=row.relative_path, source_size=access.stat_rel(row.relative_path).size,
                output_rel=temp_rel, params=params, clip=(start, duration),
                timeout_seconds=conversion_settings.get_settings(engine)["ffmpeg_timeout_seconds"],
                source_id=row.source_id,
            )
        except remote_encode.RemoteUnavailable as exc:
            if execution == "remote":
                raise ConversionError(f"Remote worker '{worker['name']}' unavailable ({exc}).") from exc
            service.log_event(
                engine, job_id, row.id, "warning", "job_item_progress",
                f"⚠️ Remote worker '{worker['name']}' unavailable ({exc}); encoding this clip on this backend.",
            )
            return None
        except (remote_encode.RemoteEncodeFailed, remote_encode.RemoteEncodeSkipped) as exc:
            raise ConversionError(str(exc)) from exc

        if not convert_remote.wait_until_visible(access, temp_rel, outcome.result["output_size"]):
            outcome.discard()
            remote_workers.mark_source_unusable(worker["id"], row.source_id)
            raise ConversionError(f"The worker '{worker['name']}' finished, but its clip is not visible in this source.")
        if tune_preview.is_closed(session_id) or service.check_stop_requested(job_id):
            outcome.discard()
            raise RuntimeError("Cancelled: the tuning window was closed.")

        tune_preview.register_clip_path(session_id, clip_rel)
        try:
            outcome.commit(clip_rel)
        except remote_encode.RemoteEncodeFailed as exc:
            outcome.discard()
            raise ConversionError(str(exc)) from exc
        _upsert_output_file_row(
            engine, row, clip_rel, clip_name, _CONTAINER, access.stat_rel(clip_rel), False,
            outcome.result["duration"], outcome.result["output_probe"],
        )
        tune_preview.remove_clip_if_closed(engine, session_id, clip_rel)
        return clip_rel, worker["name"]
    finally:
        lease.release()


def _chunks(total: int, worker_count: int, *, has_reference: bool) -> list[list[int]]:
    """Item indexes grouped into batches that encode at the same time. The
    reference ("Original") clip, item 0, always runs alone and first: it
    would otherwise compete for CPU with the first variant and distort the
    encode times the window shows for comparing profiles' speed."""
    start = 0
    batches: list[list[int]] = []
    if has_reference and total > 0:
        batches.append([0])
        start = 1
    for index in range(start, total, worker_count):
        batches.append(list(range(index, min(index + worker_count, total))))
    return batches


class _LazyFullCopy:
    """The whole source downloaded at most once, on first need (the fallback
    when a ranged read fails), and cleaned up with the job's `ExitStack`."""

    def __init__(self, access: SourceAccess, rel_path: str, stack: ExitStack):
        self._access = access
        self._rel_path = rel_path
        self._stack = stack
        self._lock = threading.Lock()
        self._path: Path | None = None

    def get(self) -> Path:
        with self._lock:
            if self._path is None:
                self._path = self._stack.enter_context(self._access.local_copy(self._rel_path))
            return self._path


def run_tune_preview_job(engine, job: dict) -> tuple[str, str]:
    params = job["parameters"] or {}
    session_id = params.get("session_id", "")
    variants: list[dict] = list(params.get("variants") or [])
    if params.get("reference_clip"):
        variants.insert(0, REFERENCE_OVERRIDES)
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

    suffixes = [
        REFERENCE_SUFFIX if overrides is REFERENCE_OVERRIDES else conversion.encode_variant_suffix(profile, overrides)
        for overrides in variants
    ]
    item_ids = [
        service.create_job_item(engine, job["id"], file_id=row.id, item_key=suffix, step_name="tune_preview")
        for suffix in suffixes
    ]

    processed = 0
    failed = 0
    with ExitStack() as stack:
        full_copy = _LazyFullCopy(access, row.relative_path, stack)

        def _log_warning(message: str) -> None:
            service.log_event(engine, job["id"], row.id, "warning", "job_item_progress", f"⚠️ {message}")

        try:
            source: Path | str = stack.enter_context(access.ranged_input(row.relative_path))
        except Exception as exc:  # noqa: BLE001 - ranged reading is an optimisation, never the only way in
            _log_warning(f"Ranged read unavailable ({exc}); downloading the whole file instead.")
            source = full_copy.get()

        def _one(index: int) -> bool:
            item_id = item_ids[index]
            suffix = suffixes[index]
            service.start_job_item(engine, item_id)
            service.log_event(engine, job["id"], row.id, "info", "job_item_started", f"Encoding preview clip {suffix}")

            def _produce(from_source: Path | str) -> str:
                return _produce_clip(
                    engine, job["id"], session_id, item_id, access, from_source, row, profile, variants[index],
                    suffix, start, duration, direct_write_enabled,
                )

            def _produce_here() -> str:
                try:
                    return _produce(source)
                except Exception as exc:  # noqa: BLE001 - retried below when the ranged read is the suspect
                    cancelled = tune_preview.is_closed(session_id) or service.check_stop_requested(job["id"])
                    # A start past the end of the file fails the same way from a full copy: no point downloading it.
                    if not isinstance(source, str) or cancelled or "past the end" in str(exc):
                        raise
                    _log_warning(f"Clip {suffix} failed on the ranged read ({exc}); retrying from a full copy.")
                    return _produce(full_copy.get())

            try:
                # A remote worker takes the clip when one is online; `None` = encode here.
                remote = _produce_clip_remote(
                    engine, job["id"], session_id, item_id, access, row, profile, variants[index], suffix, start,
                    duration, params.get("execution", "auto"),
                )
                if remote is None:
                    clip_rel, message = _produce_here(), CLIP_PRODUCED_LOCALLY
                else:
                    clip_rel, message = remote[0], clip_produced_on_worker(remote[1])
                service.complete_job_item(engine, item_id, output_ref=clip_rel, message=message)
                return True
            except Exception as exc:  # noqa: BLE001 - one clip's failure must not abort the others
                service.fail_job_item(engine, item_id, message=str(exc))
                service.log_event(engine, job["id"], row.id, "error", "job_item_failed", f"Clip {suffix} failed: {exc}")
                return False

        for chunk in _chunks(total, worker_count, has_reference=bool(params.get("reference_clip"))):
            stop = service.check_stop_requested(job["id"])
            if stop or tune_preview.is_closed(session_id):
                message = f"Cancelled after {processed} of {total} clip(s)."
                service.log_event(engine, job["id"], None, "info", "job_cancel_honored", message)
                return "cancelled", message
            with ThreadPoolExecutor(max_workers=len(chunk)) as executor:
                for ok in executor.map(_one, chunk):
                    if ok:
                        processed += 1
                    else:
                        failed += 1

    summary = f"Produced {processed} of {total} preview clip(s)"
    if failed:
        summary += f", {failed} failed"
    return ("failed" if failed and processed == 0 else "completed"), summary + "."
