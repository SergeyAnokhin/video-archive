"""Run one encode on a remote worker (`app/remote_worker/`) from inside a job.

Submits the task, then asks for its state every `worker_poll_seconds` (a long
poll, so completion is noticed at once): new worker log lines are copied
into the job's event log (prefixed with the worker's name, so the log shows
which machine did the work), the encode percentage drives the item's progress
bar, and a cancel/pause request from the job is forwarded to the worker.

Three ways it ends besides success, mapped onto what the caller already
handles for a local encode:

- `RemoteEncodeFailed` -- the worker's encode failed (ffmpeg error, invalid
  output). Same meaning as a local `ConversionError`.
- `RemoteEncodeSkipped` -- valid output but too little saving. Same as
  `ConversionSkipped`. `RemoteAlreadyConverted` -- the source already carries
  the conversion marker (the check a local run does after its download).
- `RemoteUnavailable` -- the worker could not do the work at all (offline,
  vanished mid-run, its root is not this source's folder). The source is
  untouched, so the caller simply encodes locally instead.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from app import performance_settings, remote_workers
from app.jobs import service
from app.remote_workers import WorkerError, WorkerUnreachable



def _timing(engine) -> tuple[float, float]:
    """`(poll interval, lost-after)` in seconds, from Settings -> Performance.
    The interval is how often the job asks for the task's state (the worker
    answers early when the task ends, so completion is never delayed by it);
    lost-after is how long a worker may stay unreachable mid-encode before the
    item is handed back to the local encoder."""
    settings = performance_settings.get_settings(engine)
    return float(settings["worker_poll_seconds"]), float(settings["worker_lost_after_seconds"])


_SOURCE_MISMATCH_CODES = {"source_missing", "source_mismatch"}


class RemoteUnavailable(Exception):
    """Fall back to encoding locally; nothing was changed on the source."""


class RemoteEncodeFailed(Exception):
    pass


class RemoteEncodeSkipped(Exception):
    """Valid output but too little saving. `result` is what the worker reported
    (`reduction_percent`, `source_probe`); `None` from an older worker."""

    def __init__(self, message: str, result: dict | None = None):
        super().__init__(message)
        self.result = result


class RemoteAlreadyConverted(Exception):
    """The source carries the conversion marker; `source_probe` is what the
    worker read, for adopting the marker into the database."""

    def __init__(self, message: str, source_probe: dict | None):
        super().__init__(message)
        self.source_probe = source_probe


@dataclass
class RemoteOutcome:
    lease: remote_workers.Lease
    task_id: str
    output_rel: str
    result: dict  # {duration, source_size, output_size, source_probe, output_probe}

    def commit(self, target_rel: str) -> None:
        """Atomically moves the finished temp output onto `target_rel`."""
        try:
            self.lease.client.commit(self.task_id, target_rel)
        except WorkerError as exc:
            raise RemoteEncodeFailed(f"The worker could not put the output in place: {exc.message}") from exc

    def discard(self) -> None:
        try:
            self.lease.client.discard(self.task_id)
        except WorkerError:
            pass  # the worker deletes an uncommitted output on its own later


def _idle_timeout_seconds(engine) -> int:
    """The worker stops a task nobody asks about; longer than we would wait."""
    poll_interval, lost_after = _timing(engine)
    return int(lost_after + 2 * poll_interval + 30)


def run_remote_encode(
    engine, lease: remote_workers.Lease, job_id: str, file_id: str, item_id: str, *,
    source_rel: str, source_size: int | None, output_rel: str, params: dict,
    clip: tuple[float, float] | None = None, min_size_reduction_percent: float | None = None,
    marker_context: dict | None = None, timeout_seconds: int = 3600, source_id: str | None = None,
    skip_if_marked: bool = False,
) -> RemoteOutcome:
    payload = {
        "kind": "encode",
        "source_rel": source_rel,
        "source_size": source_size,
        "output_rel": output_rel,
        "params": {
            key: params.get(key)
            for key in (
                "video_codec", "container", "crf", "drop_audio", "max_dimension", "extra_encoder_args",
                "hardware_accel", "preset",
            )
        },
        "clip": list(clip) if clip else None,
        "min_size_reduction_percent": min_size_reduction_percent,
        "marker": marker_context,
        "timeout_seconds": timeout_seconds,
        "skip_if_marked": skip_if_marked,
        "idle_timeout_seconds": _idle_timeout_seconds(engine),
    }
    return _run_task(engine, lease, job_id, file_id, item_id, payload, output_rel, source_id)


def run_remote_remux(
    engine, lease: remote_workers.Lease, job_id: str, file_id: str, item_id: str, *,
    source_rel: str, source_size: int | None, output_rel: str, marker_text: str, tags_value: str | None,
    timeout_seconds: int = 3600, source_id: str | None = None,
) -> RemoteOutcome:
    """A `-c copy` rewrite adding the conversion marker and tags (the
    `embed_metadata` job); ends exactly like an encode: a finished temp file the
    caller commits or discards."""
    payload = {
        "kind": "remux",
        "source_rel": source_rel,
        "source_size": source_size,
        "output_rel": output_rel,
        "remux": {"marker_text": marker_text, "tags_value": tags_value},
        "timeout_seconds": timeout_seconds,
        "skip_if_marked": True,
        "idle_timeout_seconds": _idle_timeout_seconds(engine),
    }
    return _run_task(engine, lease, job_id, file_id, item_id, payload, output_rel, source_id)


def _run_task(
    engine, lease: remote_workers.Lease, job_id: str, file_id: str, item_id: str, payload: dict, output_rel: str,
    source_id: str | None,
) -> RemoteOutcome:
    worker = lease.worker
    client = lease.client
    prefix = f"🖥️ [{worker['name']}] "

    def log(level: str, message: str) -> None:
        service.log_event(engine, job_id, file_id, level, "job_item_progress", prefix + message)

    poll_interval, lost_after = _timing(engine)
    try:
        task_id = client.submit(payload)
    except WorkerError as exc:
        if exc.code == "unsupported_kind":
            # An older worker that predates this kind of task: it is fine, just
            # not for this -- not a reason to treat it as offline.
            raise RemoteUnavailable(f"this worker does not support '{payload['kind']}' tasks; update it") from exc
        remote_workers.mark_offline(worker["id"], exc.message)
        raise RemoteUnavailable(f"could not start the task ({exc.message})") from exc
    log("info", f"Task started on {worker['url']}")

    since = 0
    last_ok = time.monotonic()
    last_pct = -1.0
    cancel_sent = False
    try:
        while True:
            stop = service.check_stop_requested(job_id)
            if stop and not cancel_sent:
                cancel_sent = True
                try:
                    client.cancel(task_id)
                except WorkerError:
                    pass
            asked_at = time.monotonic()
            try:
                snap = client.poll(task_id, since, wait=poll_interval)
            except WorkerUnreachable as exc:
                if time.monotonic() - last_ok > lost_after:
                    remote_workers.mark_offline(worker["id"], exc.message)
                    raise RemoteUnavailable(
                        f"no answer for {lost_after:.0f}s, lost contact with the worker ({exc.message})"
                    ) from exc
                time.sleep(min(poll_interval, 5.0))
                continue
            except WorkerError as exc:
                if exc.code == "unknown_task":
                    raise RemoteUnavailable("the worker no longer knows this task (it restarted?)") from exc
                raise RemoteUnavailable(f"the worker refused to report status ({exc.message})") from exc
            last_ok = time.monotonic()

            for line in snap["log"]:
                log(line["level"], line["message"])
            since = snap["next_since"]
            pct = float(snap.get("percent") or 0.0)
            if pct - last_pct >= 0.5:
                last_pct = pct
                service.update_job_item_progress(engine, item_id, pct)

            state = snap["state"]
            if state == "done":
                return RemoteOutcome(lease=lease, task_id=task_id, output_rel=output_rel, result=snap["result"])
            if state == "skipped":
                if snap.get("error_code") == "already_marked":
                    raise RemoteAlreadyConverted(snap.get("error") or "", (snap.get("result") or {}).get("source_probe"))
                raise RemoteEncodeSkipped(snap.get("error") or "Skipped.", snap.get("result"))
            if state == "cancelled":
                raise RemoteEncodeFailed("ffmpeg failed: Cancelled.")
            if state == "failed":
                code = snap.get("error_code")
                message = snap.get("error") or "The worker's encode failed."
                if code in _SOURCE_MISMATCH_CODES:
                    if source_id:
                        remote_workers.mark_source_unusable(worker["id"], source_id)
                    raise RemoteUnavailable(message)
                raise RemoteEncodeFailed(message)
            # The worker normally holds the poll for `poll_interval`; if it
            # answered sooner (older worker, no long poll) keep the cadence.
            time.sleep(max(0.0, poll_interval - (time.monotonic() - asked_at)))
    except BaseException:
        # Whatever ended this early (stop request surfacing as a failure, a
        # fallback to local, a bug): never leave the laptop encoding for nobody.
        if not cancel_sent:
            try:
                client.cancel(task_id)
            except WorkerError:
                pass
        raise
