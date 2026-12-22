"""One `convert` item encoded on a remote worker (`app/remote_worker/`).

`try_convert_remote()` is called by `convert._convert_one_file` before it
downloads anything. When an online worker is available it replaces the local
copy + ffmpeg + commit with: the worker reads the source straight off the
shared storage, writes a hidden temp file next to it, this backend checks that
file is really there (same size), then has the worker atomically rename it
into place. The safe-replace rules are unchanged: the original is only touched
after the worker validated the output and it cleared the minimum size
reduction; only the bytes never travel through this backend.

Returns `None` when the item should be encoded locally instead (no worker, or
the worker could not do it) -- the source is guaranteed untouched then.
"""

from __future__ import annotations

import time
import uuid
from pathlib import PurePosixPath

from app import conversion_settings, remote_workers, trash
from app.jobs import convert, remote_encode, service
from app.media import sibling_relative_path
from app.sources import SourceAccess

# The output was written by another machine: a network share may take a moment
# to show it to this one (attribute caching), so look for it for a while.
OUTPUT_VISIBLE_TIMEOUT_SECONDS = 30.0
OUTPUT_VISIBLE_POLL_SECONDS = 1.0


def temp_name(stem: str, container: str) -> str:
    return f".{stem}.convert-{uuid.uuid4().hex[:8]}.{container}"


def wait_until_visible(access: SourceAccess, rel_path: str, expected_size: int) -> bool:
    deadline = time.monotonic() + OUTPUT_VISIBLE_TIMEOUT_SECONDS
    while True:
        try:
            if access.stat_rel(rel_path).size == expected_size:
                return True
        except Exception:  # noqa: BLE001 - not there yet (or a transient source error): keep looking
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(OUTPUT_VISIBLE_POLL_SECONDS)


def try_convert_remote(
    engine, job_id: str, item_id: str, access: SourceAccess, file_row, profile: dict, mode: str, profile_id: str,
    *, min_size_reduction_percent: float, skip_processed: bool = True, execution: str = "auto",
) -> dict | None:
    """`execution`: `auto` = a worker when one is usable, else local; `local` =
    never a worker; `remote` = a worker or the item fails (no local fallback)."""
    if execution == "local":
        return None
    lease, problems = remote_workers.acquire(engine, file_row.source_id)
    if lease is None:
        if execution == "remote":
            raise convert.ConversionError(
                "This conversion is set to run on a remote worker only, but none is usable"
                + (f" ({'; '.join(problems)})." if problems else " (none is enabled).")
            )
        if problems:
            service.log_event(
                engine, job_id, file_row.id, "warning", "job_item_progress",
                f"⚠️ Remote worker not used ({'; '.join(problems)}); encoding on this backend.",
            )
        return None

    worker = lease.worker
    rel = file_row.relative_path
    stem = PurePosixPath(rel).stem
    params = convert._effective_params(profile, None)
    temp_rel = sibling_relative_path(rel, temp_name(stem, params["container"]))

    def log(level: str, message: str) -> None:
        service.log_event(engine, job_id, file_row.id, level, "job_item_progress", message)

    try:
        log("info", f"🖥️ Encoding on remote worker '{worker['name']}' ({worker['url']})")
        source_size = access.stat_rel(rel).size
        try:
            outcome = remote_encode.run_remote_encode(
                engine, lease, job_id, file_row.id, item_id,
                source_rel=rel, source_size=source_size, output_rel=temp_rel, params=params,
                min_size_reduction_percent=min_size_reduction_percent,
                marker_context=convert._marker_context(engine, file_row, profile),
                timeout_seconds=conversion_settings.get_settings(engine)["ffmpeg_timeout_seconds"],
                source_id=file_row.source_id, skip_if_marked=skip_processed,
            )
        except remote_encode.RemoteUnavailable as exc:
            if execution == "remote":
                raise convert.ConversionError(
                    f"Remote worker '{worker['name']}' unavailable ({exc}); this conversion is set to run on a worker only."
                ) from exc
            log("warning", f"⚠️ Remote worker '{worker['name']}' unavailable ({exc}); encoding on this backend instead.")
            return None
        except remote_encode.RemoteAlreadyConverted as exc:
            convert._skip_if_marked(engine, file_row, exc.source_probe)  # adopts the marker, raises ConversionSkipped
            raise convert.ConversionSkipped(str(exc)) from exc
        except remote_encode.RemoteEncodeSkipped as exc:
            reported = exc.result or {}
            if reported.get("reduction_percent") is not None and min_size_reduction_percent is not None:
                raise convert.ConversionIneffective(
                    str(exc), reduction_percent=float(reported["reduction_percent"]),
                    min_percent=min_size_reduction_percent, source_probe=reported.get("source_probe"),
                ) from exc
            raise convert.ConversionSkipped(str(exc)) from exc
        except remote_encode.RemoteEncodeFailed as exc:
            raise convert.ConversionError(str(exc)) from exc

        if not wait_until_visible(access, temp_rel, outcome.result["output_size"]):
            outcome.discard()
            remote_workers.mark_source_unusable(worker["id"], file_row.source_id)
            raise convert.ConversionError(
                f"The worker '{worker['name']}' finished, but its output is not visible in this source "
                "(its root is probably a different folder). The original was not touched."
            )

        final_name = f"{stem}.{params['container']}"
        if mode == "test":
            return _commit_test_mode(engine, access, file_row, params, profile_id, outcome, stem, final_name, log)
        return _commit_production(engine, access, file_row, params, profile_id, outcome, final_name, log)
    finally:
        lease.release()


def _commit_production(engine, access, file_row, params, profile_id, outcome, final_name, log) -> dict:
    rel = file_row.relative_path
    final_rel = sibling_relative_path(rel, final_name)
    # The original goes to the trash (restorable) instead of being erased.
    trash_id = trash.stash_converted_original(
        access, relative_path=rel, size_bytes=file_row.size_bytes, replaced_by_relative_path=final_rel
    )
    try:
        outcome.commit(final_rel)
    except BaseException as exc:
        trash.undo_stash(access, trash_id, rel)
        if isinstance(exc, remote_encode.RemoteEncodeFailed):
            outcome.discard()
            raise convert.ConversionError(str(exc)) from exc
        raise
    log("info", f"Replaced source with {final_name}; the original is in the trash for {trash.RETENTION_DAYS} days")
    return convert._record_production(
        engine, access, file_row, params, outcome.result, final_rel, final_name, profile_id
    )


def _commit_test_mode(engine, access, file_row, params, profile_id, outcome, stem, new_output_name, log) -> dict:
    rel = file_row.relative_path
    original_ext = file_row.extension
    original_marked_rel = sibling_relative_path(rel, f"{stem}.original.{original_ext}")
    new_output_rel = sibling_relative_path(rel, new_output_name)
    access.remote_rename(rel, original_marked_rel)
    try:
        outcome.commit(new_output_rel)
    except remote_encode.RemoteEncodeFailed as exc:
        # Put the original back: a test-mode conversion must never leave the
        # folder without it.
        try:
            access.remote_rename(original_marked_rel, rel)
        except Exception:  # noqa: BLE001 - reported below either way
            log("error", f"⚠️ Could not restore {original_marked_rel} to {rel}; rename it back by hand.")
        outcome.discard()
        raise convert.ConversionError(str(exc)) from exc
    log("info", f"Kept original as {stem}.original.{original_ext}, wrote {new_output_name}")
    return convert._record_test_mode(
        engine, access, file_row, params, outcome.result, original_marked_rel, new_output_rel, new_output_name,
        profile_id,
    )
