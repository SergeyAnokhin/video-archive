"""In-memory task table of the worker.

A task is one encode: `queued -> running -> done | failed | skipped |
cancelled`; a `done` task holds a finished temp output that the backend then
`commit`s (atomic rename onto its final name) or `discard`s. Tasks live only
in memory; what a restart loses is at worst an orphaned hidden temp file.

Two safety nets keep a vanished backend from leaving the laptop busy or its
share littered: a queued/running task nobody has polled for
`idle_timeout_seconds` is cancelled, and a finished output nobody committed
within `keep_output_seconds` is deleted.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.remote_worker.encoder import EncodeFailed, EncodeJob, EncodeSkipped, run_encode
from app.remote_worker.remuxer import run_remux

logger = logging.getLogger("video_archive.worker")

_TERMINAL = {"failed", "skipped", "cancelled", "committed", "discarded"}


class TaskNotFound(KeyError):
    pass


class TaskStateError(RuntimeError):
    pass


class Task:
    def __init__(self, job: EncodeJob):
        self.id = uuid.uuid4().hex
        self.job = job
        self.state = "queued"
        self.percent = 0.0
        self.logs: list[dict] = []
        self.result: dict | None = None
        self.error: str | None = None
        self.error_code: str | None = None
        self.cancel_event = threading.Event()
        self.created_at = time.monotonic()
        self.last_poll = self.created_at
        self.finished_at: float | None = None
        self.idle_timeout_seconds: float | None = None  # None = the manager's default
        self.finished_event = threading.Event()  # set on any terminal state; wakes long polls
        self.lock = threading.Lock()
        self.label = f"{self.id[:6]} {job.source.name}"

    def log(self, level: str, message: str) -> None:
        # The same lines the backend mirrors into its job log, also shown on this
        # machine's console so the worker's operator can follow along.
        logger.log(logging.WARNING if level in ("warning", "error") else logging.INFO, "[%s] %s", self.label, message)
        with self.lock:
            self.logs.append({"n": len(self.logs), "level": level, "message": message})

    def finish(self, state: str) -> None:
        with self.lock:
            self.state = state
            self.finished_at = time.monotonic()
        self.finished_event.set()


class TaskManager:
    def __init__(self, *, max_tasks: int = 2, idle_timeout_seconds: float = 120.0, keep_output_seconds: float = 3600.0):
        self.max_tasks = max_tasks
        self.idle_timeout_seconds = idle_timeout_seconds
        self.keep_output_seconds = keep_output_seconds
        self._executor = ThreadPoolExecutor(max_workers=max_tasks, thread_name_prefix="encode")
        self._tasks: dict[str, Task] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reaper: threading.Thread | None = None

    # -- lifecycle --

    def start_reaper(self, interval_seconds: float = 15.0) -> None:
        if self._reaper is not None:
            return

        def loop() -> None:
            while not self._stop.wait(interval_seconds):
                try:
                    self.reap()
                except Exception:  # noqa: BLE001 - the reaper must never die
                    logger.exception("Task reaper failed")

        self._reaper = threading.Thread(target=loop, name="task-reaper", daemon=True)
        self._reaper.start()

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel_event.set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    # -- operations --

    def submit(self, job: EncodeJob, idle_timeout_seconds: float | None = None) -> Task:
        task = Task(job)
        task.idle_timeout_seconds = idle_timeout_seconds
        with self._lock:
            self._tasks[task.id] = task
        self._executor.submit(self._run, task)
        return task

    def _get(self, task_id: str) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise TaskNotFound(task_id)
        return task

    def snapshot(self, task_id: str, since: int = 0, wait: float = 0.0) -> dict:
        """`wait` > 0 holds the answer until the task reaches a final state or
        the time is up (long poll): the backend can ask rarely and still learn
        of completion at once."""
        task = self._get(task_id)
        task.last_poll = time.monotonic()
        if wait > 0 and not task.finished_event.is_set():
            task.finished_event.wait(wait)
            task.last_poll = time.monotonic()
        with task.lock:
            lines = [entry for entry in task.logs if entry["n"] >= since]
            return {
                "task_id": task.id,
                "state": task.state,
                "percent": round(task.percent, 1),
                "log": lines,
                "next_since": len(task.logs),
                "result": task.result,
                "error": task.error,
                "error_code": task.error_code,
            }

    def cancel(self, task_id: str) -> str:
        task = self._get(task_id)
        task.cancel_event.set()
        with task.lock:
            if task.state == "queued":
                task.state = "cancelled"
                task.error = "Cancelled."
                task.error_code = "cancelled"
                task.finished_at = time.monotonic()
                task.finished_event.set()
            return task.state

    def commit(self, task_id: str, target: Path) -> None:
        task = self._get(task_id)
        with task.lock:
            if task.state != "done":
                raise TaskStateError(f"Task is '{task.state}', only a finished ('done') task can be committed.")
            output = task.job.output
        if not output.is_file():
            raise TaskStateError("The encoded output file is gone.")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(output, target)
        task.log("info", f"Committed to {target.name}")
        task.finish("committed")

    def discard(self, task_id: str) -> None:
        task = self._get(task_id)
        with task.lock:
            state = task.state
        if state in ("committed",):
            return
        task.cancel_event.set()
        if state in ("done", "queued", "running"):
            self._delete_output(task)
        if state == "done":
            task.finish("discarded")

    def counts(self) -> dict:
        with self._lock:
            states = [task.state for task in self._tasks.values()]
        return {"running": states.count("running"), "queued": states.count("queued")}

    def reap(self) -> None:
        now = time.monotonic()
        with self._lock:
            tasks = list(self._tasks.values())
        for task in tasks:
            idle = now - task.last_poll
            idle_limit = task.idle_timeout_seconds or self.idle_timeout_seconds
            if task.state in ("queued", "running") and idle > idle_limit:
                logger.warning("Task %s: no poll from the backend for %.0fs, cancelling", task.id, idle)
                task.log("warning", f"No poll from the backend for {idle:.0f}s; cancelling.")
                self.cancel(task.id)
            elif task.state == "done" and task.finished_at and now - max(task.finished_at, task.last_poll) > self.keep_output_seconds:
                logger.warning("Task %s: finished output was never committed, deleting it", task.id)
                self._delete_output(task)
                task.finish("discarded")
            elif task.state in _TERMINAL and task.finished_at and now - task.finished_at > self.keep_output_seconds:
                with self._lock:
                    self._tasks.pop(task.id, None)

    # -- internals --

    @staticmethod
    def _delete_output(task: Task) -> None:
        try:
            task.job.output.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not delete %s", task.job.output, exc_info=True)

    def _run(self, task: Task) -> None:
        with task.lock:
            if task.state != "queued":
                return
            task.state = "running"
        task.log("info", "Task started")

        def on_progress(pct: float) -> None:
            task.percent = max(task.percent, pct)

        try:
            result = (run_remux if task.job.kind == "remux" else run_encode)(
                task.job, log=task.log, on_progress=on_progress, should_stop=task.cancel_event.is_set
            )
            if task.cancel_event.is_set():
                self._delete_output(task)
                task.error, task.error_code = "Cancelled.", "cancelled"
                task.finish("cancelled")
                return
            with task.lock:
                task.result = result
                task.percent = 100.0
            task.log("info", "Task finished; waiting for the backend to commit the output")
            task.finish("done")
        except EncodeSkipped as exc:
            task.error, task.error_code, task.result = str(exc), exc.code, exc.result
            task.log("info", f"Skipped: {exc}")
            task.finish("skipped")
        except EncodeFailed as exc:
            task.error, task.error_code = str(exc), exc.code
            self._delete_output(task)
            task.log("warning", f"Task {'cancelled' if exc.code == 'cancelled' else 'failed'}: {exc}")
            task.finish("cancelled" if exc.code == "cancelled" else "failed")
        except Exception as exc:  # noqa: BLE001 - reported to the backend, never raised into the pool
            task.error, task.error_code = f"{type(exc).__name__}: {exc}", "internal"
            self._delete_output(task)
            task.finish("failed")
            logger.exception("Task %s crashed", task.id[:8])
