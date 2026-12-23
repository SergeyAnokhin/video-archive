"""Job queue tests: state machine, cancellation, restart/delete, retention,
pause/resume, and the CPU/network concurrency-lane split (post-V1 user
request).

This is the logic that had zero regression coverage after Stage 3 (job
infrastructure) landed - only exercised manually during development. Runs
against the isolated `engine`/`source` fixtures from conftest.py.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.jobs import service
from app.jobs import worker as worker_module
from app.jobs.worker import JobWorker

from .conftest import make_files


def test_create_and_cancel_queued_job(engine, source):
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    assert job["status"] == "queued"

    cancelled = service.cancel_job(engine, job["id"])
    assert cancelled["status"] == "cancelled"
    assert "before starting" in cancelled["summary_message"]


def test_cancel_finished_job_is_conflict(engine, source):
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.start_job(engine, job["id"])
    service.finish_job(engine, job["id"], "completed", "done")

    with pytest.raises(service.JobConflictError) as exc_info:
        service.cancel_job(engine, job["id"])
    assert exc_info.value.code == "job_not_cancellable"


def test_restart_only_allowed_for_failed_or_cancelled(engine, source):
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.start_job(engine, job["id"])

    with pytest.raises(service.JobConflictError) as exc_info:
        service.restart_job(engine, job["id"])
    assert exc_info.value.code == "job_not_restartable"

    service.finish_job(engine, job["id"], "failed", "boom")
    restarted = service.restart_job(engine, job["id"])
    assert restarted["status"] == "queued"
    assert restarted["job_type"] == "rescan"
    assert restarted["id"] != job["id"]


def test_reap_orphaned_jobs_fails_stuck_running_jobs_and_makes_them_restartable(engine, source):
    """User request: a job left `running` by a backend process that
    stopped/crashed mid-job (no worker thread left to ever finish it) should
    become visibly stuck-and-actionable, not silently stuck forever --
    `reap_orphaned_jobs` (called once at startup, before the worker starts)
    fails it, which puts it in the same restartable state as any other
    failed job."""
    stuck = service.create_job(engine, "convert", "source", None, {"path": ""})
    service.start_job(engine, stuck["id"])
    queued = service.create_job(engine, "rescan", "source", None, {"path": ""})
    completed = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.start_job(engine, completed["id"])
    service.finish_job(engine, completed["id"], "completed", "done")

    reaped = service.reap_orphaned_jobs(engine)

    assert reaped == 1
    stuck_after = service.get_job(engine, stuck["id"])
    assert stuck_after["status"] == "failed"
    assert "restarted" in stuck_after["summary_message"]
    # Structured flag (not string-matching summary_message) so the frontend
    # can tell this apart from an ordinary failure, e.g. an ffmpeg error.
    assert stuck_after["interrupted"] is True
    # Untouched: still queued, and the earlier real completion stays completed.
    assert service.get_job(engine, queued["id"])["status"] == "queued"
    completed_after = service.get_job(engine, completed["id"])
    assert completed_after["status"] == "completed"
    assert completed_after["interrupted"] is False

    restarted = service.restart_job(engine, stuck["id"])
    assert restarted["status"] == "queued"
    assert restarted["job_type"] == "convert"


def test_delete_requires_finished_status(engine, source):
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    with pytest.raises(service.JobConflictError) as exc_info:
        service.delete_job(engine, job["id"])
    assert exc_info.value.code == "job_not_deletable"

    service.cancel_job(engine, job["id"])  # queued -> cancelled
    assert service.delete_job(engine, job["id"]) is True
    assert service.get_job(engine, job["id"]) is None


def test_set_job_total_items(engine, source):
    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    assert job["total_items"] is None

    service.set_job_total_items(engine, job["id"], 43)
    assert service.get_job(engine, job["id"])["total_items"] == 43


def test_get_job_and_list_jobs_report_failed_item_count(engine, source):
    """User-requested visibility into how many items errored during a job
    (surfaced in the Jobs modal), backed by a live count over `job_items`
    rather than a separately maintained counter."""
    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    assert job["failed_item_count"] == 0

    ok_item = service.create_job_item(engine, job["id"], step_name="preview_file")
    service.complete_job_item(engine, ok_item)
    bad_item = service.create_job_item(engine, job["id"], step_name="preview_file")
    service.fail_job_item(engine, bad_item, message="boom")
    other_bad_item = service.create_job_item(engine, job["id"], step_name="preview_file")
    service.fail_job_item(engine, other_bad_item, message="boom again")

    assert service.get_job(engine, job["id"])["failed_item_count"] == 2

    listed = {row["id"]: row for row in service.list_jobs(engine)}
    assert listed[job["id"]]["failed_item_count"] == 2


def test_retention_sweep_removes_old_finished_jobs(engine, source):
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.start_job(engine, job["id"])
    service.finish_job(engine, job["id"], "completed", "done")

    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET finished_at = :t WHERE id = :id"), {"t": old, "id": job["id"]})

    removed = service.run_retention_sweep(engine, older_than_hours=24)
    assert removed == 1
    assert service.get_job(engine, job["id"]) is None

    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) AS c FROM app_events WHERE job_id = :id"), {"id": job["id"]}
        ).fetchone().c
    assert count == 0


def test_rescan_job_runs_to_completion_via_worker(engine, source):
    make_files(source["root"], count=25)

    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    worker = JobWorker()
    worker.start()
    try:
        current = _wait_for_finish(engine, job["id"])
    finally:
        worker.stop()

    assert current["status"] == "completed"
    items = service.get_job_items(engine, job["id"])
    # One "discover" item for the folder walk, then one per file.
    assert [i["step_name"] for i in items].count("discover") == 1
    file_items = [i for i in items if i["step_name"] == "rescan_file"]
    assert len(file_items) == 25
    assert all(item["status"] == "completed" for item in items)


def test_cancelling_a_running_job_stops_it_partway(engine, source, monkeypatch):
    make_files(source["root"], count=500)

    # Slow item processing down for this test only (production code is
    # untouched) so the cancellation window is reliably observable instead
    # of racing a worker thread that can process thousands of items/sec on
    # fast local SQLite/WAL storage.
    original_create_item = service.create_job_item

    def slow_create_job_item(*args, **kwargs):
        time.sleep(0.002)
        return original_create_item(*args, **kwargs)

    monkeypatch.setattr(service, "create_job_item", slow_create_job_item)

    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    worker = JobWorker()
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if len(service.get_job_items(engine, job["id"])) >= 20:
                break
            time.sleep(0.01)
        else:
            raise AssertionError("job never made visible progress")

        service.cancel_job(engine, job["id"])
        current = _wait_for_finish(engine, job["id"])
    finally:
        worker.stop()

    assert current["status"] == "cancelled"
    items = service.get_job_items(engine, job["id"])
    assert 0 < len(items) < 500

    with engine.connect() as conn:
        event_types = [
            row.event_type
            for row in conn.execute(
                text("SELECT event_type FROM app_events WHERE job_id = :id ORDER BY rowid"),
                {"id": job["id"]},
            ).all()
        ]
    assert event_types[:2] == ["job_queued", "job_started"]
    assert "job_cancel_requested" in event_types
    assert "job_cancel_honored" in event_types
    assert event_types[-1] == "job_cancelled"


def test_force_cancel_frees_the_lane_from_an_unresponsive_job(engine, source, monkeypatch):
    """Models a handler stuck in an unbounded blocking call (e.g. a network
    read or subprocess call with no timeout) that never reaches its own
    `check_stop_requested()` checkpoint -- cooperative cancellation alone can
    wait on it forever (user-reported: a `preview` job stuck mid-file, Pause/
    Cancel logged but never honored). A first cancel can only request; a
    second cancel (user request -- "click cancel again") must force the job
    to `cancelled` immediately, and the lane must free up for the next queued
    job of the same type rather than staying wedged behind the stuck one."""
    stuck_started = threading.Event()
    release_stuck = threading.Event()

    stuck_job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    next_job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    def _stuck_handler(engine_, job):
        if job["id"] == stuck_job["id"]:
            stuck_started.set()
            release_stuck.wait(timeout=30)
            return "completed", "should not be observed -- job was force-cancelled"
        return "completed", "ok"

    monkeypatch.setitem(worker_module._HANDLERS, "rescan", _stuck_handler)

    worker = JobWorker()
    worker.start()
    try:
        assert stuck_started.wait(timeout=5), "handler never started"

        first = service.cancel_job(engine, stuck_job["id"])
        assert first["status"] == "running"
        time.sleep(0.2)
        assert service.get_job(engine, stuck_job["id"])["status"] == "running"

        second = service.cancel_job(engine, stuck_job["id"])
        assert second["status"] == "cancelled"

        # The lane must not wait for the still-blocked handler thread.
        finished_next = _wait_for_finish(engine, next_job["id"], timeout=5)
        assert finished_next["status"] == "completed"

        with engine.connect() as conn:
            event_types = [
                row.event_type
                for row in conn.execute(
                    text("SELECT event_type FROM app_events WHERE job_id = :id ORDER BY rowid"),
                    {"id": stuck_job["id"]},
                ).all()
            ]
        assert "job_force_cancelled" in event_types
        assert "job_cancelled" in event_types
        # The lane notices the out-of-band force-finish on its next poll
        # (up to `_ABANDON_CHECK_SECONDS` later) and logs that it abandoned
        # the still-running handler thread rather than waiting on it.
        assert "job_force_abandoned" in event_types
    finally:
        release_stuck.set()
        worker.stop()


def test_force_cancel_stops_the_abandoned_handler_at_its_next_checkpoint(engine, source, monkeypatch):
    """Force-cancel can't interrupt the item the handler is already on (there
    is no safe way to kill a thread), but the abandoned thread must not work
    through the *rest* of its list: the lane clears the cancel registry when
    it gives up on the thread, which used to leave the thread with no stop
    signal at all. For `convert` that meant a job the UI reported as cancelled
    kept replacing source files -- field-observed ~16 minutes past the cancel.
    """
    first_item_started = threading.Event()
    release_first_item = threading.Event()
    items_processed: list[int] = []

    stuck_job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    def _multi_item_handler(engine_, job):
        for index in range(5):
            if service.check_stop_requested(job["id"]):
                return "cancelled", "stopped at checkpoint"
            items_processed.append(index)
            if index == 0:
                first_item_started.set()
                release_first_item.wait(timeout=30)
        return "completed", "ok"

    monkeypatch.setitem(worker_module._HANDLERS, "rescan", _multi_item_handler)

    worker = JobWorker()
    worker.start()
    try:
        assert first_item_started.wait(timeout=5), "handler never started"

        service.cancel_job(engine, stuck_job["id"])
        assert service.cancel_job(engine, stuck_job["id"])["status"] == "cancelled"
        assert _wait_for_event(engine, stuck_job["id"], "job_force_abandoned", timeout=5)

        # Only now let the in-flight item finish: the thread is already
        # abandoned, and its next checkpoint must stop it.
        release_first_item.set()
        time.sleep(0.5)
        assert items_processed == [0]
    finally:
        release_first_item.set()
        worker.stop()


def _wait_for_event(engine, job_id: str, event_type: str, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM app_events WHERE job_id = :id AND event_type = :type LIMIT 1"),
                {"id": job_id, "type": event_type},
            ).first()
        if found is not None:
            return True
        time.sleep(0.05)
    return False


def _wait_for_finish(engine, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = service.get_job(engine, job_id)
        if current["status"] in service.FINISHED_STATUSES:
            return current
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")


def _wait_for_status(engine, job_id: str, status: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = service.get_job(engine, job_id)
        if current["status"] == status:
            return current
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not reach status {status!r} within {timeout}s")


def test_pause_and_resume_queued_job(engine, source):
    job = service.create_job(engine, "preview", "source", None, {"path": ""})

    paused = service.pause_job(engine, job["id"])
    assert paused["status"] == "paused"
    assert "before starting" in paused["summary_message"]

    resumed = service.resume_job(engine, job["id"])
    assert resumed["status"] == "queued"


def test_cancelling_a_paused_job_finishes_it_directly(engine, source):
    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.pause_job(engine, job["id"])
    assert service.get_job(engine, job["id"])["status"] == "paused"

    cancelled = service.cancel_job(engine, job["id"])
    assert cancelled["status"] == "cancelled"
    assert "while paused" in cancelled["summary_message"]


def test_pause_finished_job_is_conflict(engine, source):
    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.start_job(engine, job["id"])
    service.finish_job(engine, job["id"], "completed", "done")

    with pytest.raises(service.JobConflictError) as exc_info:
        service.pause_job(engine, job["id"])
    assert exc_info.value.code == "job_not_pausable"


def test_pause_rejects_job_types_without_a_per_item_loop(engine, source):
    job = service.create_job(engine, "optimize_db", "maintenance", None, {})

    with pytest.raises(service.JobConflictError) as exc_info:
        service.pause_job(engine, job["id"])
    assert exc_info.value.code == "job_not_pausable"


def test_resume_non_paused_job_is_conflict(engine, source):
    job = service.create_job(engine, "preview", "source", None, {"path": ""})

    with pytest.raises(service.JobConflictError) as exc_info:
        service.resume_job(engine, job["id"])
    assert exc_info.value.code == "job_not_resumable"


def test_pausing_a_running_job_stops_it_partway_and_resume_finishes_it(engine, source, monkeypatch):
    make_files(source["root"], count=500)

    # Same slow-down trick as test_cancelling_a_running_job_stops_it_partway,
    # so pausing has a reliable window to land mid-job instead of racing a
    # worker thread that can blow through 500 trivial rescan items almost
    # instantly on local SQLite/WAL storage.
    original_create_item = service.create_job_item

    def slow_create_job_item(*args, **kwargs):
        time.sleep(0.002)
        return original_create_item(*args, **kwargs)

    monkeypatch.setattr(service, "create_job_item", slow_create_job_item)

    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    worker = JobWorker()
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if len(service.get_job_items(engine, job["id"])) >= 20:
                break
            time.sleep(0.01)
        else:
            raise AssertionError("job never made visible progress")

        service.pause_job(engine, job["id"])
        _wait_for_status(engine, job["id"], "paused")
        items_at_pause = len(service.get_job_items(engine, job["id"]))
        assert 0 < items_at_pause < 500

        service.resume_job(engine, job["id"])
        current = _wait_for_finish(engine, job["id"])
    finally:
        worker.stop()

    assert current["status"] == "completed"
    # Resuming re-invokes the handler (it re-derives its candidate list, same
    # as `restart_job` would for a fresh job) rather than continuing mid-list,
    # so the post-resume pass alone creates a full 500 job items.
    assert len(service.get_job_items(engine, job["id"])) >= 500

    with engine.connect() as conn:
        event_types = [
            row.event_type
            for row in conn.execute(
                text("SELECT event_type FROM app_events WHERE job_id = :id ORDER BY rowid"),
                {"id": job["id"]},
            ).all()
        ]
    assert "job_pause_requested" in event_types
    assert "job_pause_honored" in event_types
    assert "job_resumed" in event_types
    assert event_types[-1] == "job_completed"


def test_cpu_network_and_interactive_job_types_are_partitioned(engine, source):
    assert worker_module._NETWORK_JOB_TYPES == {"tag"}
    assert worker_module._INTERACTIVE_JOB_TYPES == {"tune_preview"}
    assert "tag" not in worker_module._CPU_JOB_TYPES
    assert "tune_preview" not in worker_module._CPU_JOB_TYPES
    assert (
        worker_module._CPU_JOB_TYPES | worker_module._NETWORK_JOB_TYPES | worker_module._INTERACTIVE_JOB_TYPES
        == frozenset(worker_module._HANDLERS)
    )


def test_claim_next_queued_job_respects_job_types_filter(engine, source):
    tag_job = service.create_job(engine, "tag", "source", None, {"path": ""})
    rescan_job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    claimed = service.claim_next_queued_job(engine, job_types=worker_module._NETWORK_JOB_TYPES)
    assert claimed["id"] == tag_job["id"]

    claimed = service.claim_next_queued_job(engine, job_types=worker_module._CPU_JOB_TYPES)
    assert claimed["id"] == rescan_job["id"]


def test_claim_next_queued_job_is_atomic_under_concurrent_callers(engine, source):
    """Two threads racing `claim_next_queued_job` for the same job_type set
    must never both get the same job -- regression test for the
    plain-SELECT-then-separate-write race (a bare `SELECT` could let two
    callers both read the same 'queued' row before either had written to
    it, e.g. two lanes or a stray second backend process sharing the same
    database)."""
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    results: list[dict | None] = []
    barrier = threading.Barrier(2)

    def _claim() -> None:
        barrier.wait(timeout=5)
        results.append(service.claim_next_queued_job(engine, job_types=worker_module._CPU_JOB_TYPES))

    threads = [threading.Thread(target=_claim) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    claimed = [r for r in results if r is not None]
    assert len(claimed) == 1
    assert claimed[0]["id"] == job["id"]

    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM jobs WHERE id = :id AND status = 'running'"), {"id": job["id"]}
        ).scalar()
    assert count == 1


def test_cpu_and_network_jobs_run_concurrently(engine, source, monkeypatch):
    """Proves the two lanes genuinely run at the same time rather than one
    after another: each fake handler blocks on a 2-party barrier, so if the
    worker only ever ran one job at a time, the first handler would block
    forever waiting for a second job that never gets picked up -- the
    barrier's timeout would fire and the job would come back `failed`
    instead of `completed`."""
    barrier = threading.Barrier(2, timeout=5)

    def fake_convert(engine, job):
        barrier.wait()
        return "completed", "fake convert done"

    def fake_tag(engine, job):
        barrier.wait()
        return "completed", "fake tag done"

    monkeypatch.setitem(worker_module._HANDLERS, "convert", fake_convert)
    monkeypatch.setitem(worker_module._HANDLERS, "tag", fake_tag)

    convert_job = service.create_job(engine, "convert", "source", None, {})
    tag_job = service.create_job(engine, "tag", "source", None, {})

    worker = JobWorker()
    worker.start()
    try:
        convert_result = _wait_for_finish(engine, convert_job["id"])
        tag_result = _wait_for_finish(engine, tag_job["id"])
    finally:
        worker.stop()

    assert convert_result["status"] == "completed"
    assert tag_result["status"] == "completed"


def test_worker_looks_into_the_trash_once_not_on_every_sweep(engine, source, monkeypatch):
    calls = {"sweep": 0, "trash": 0, "backup": 0}

    def count(name):
        return lambda _engine: calls.__setitem__(name, calls[name] + 1)

    monkeypatch.setattr(worker_module, "_POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(worker_module, "_RETENTION_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(worker_module, "_AUTO_BACKUP_CHECK_SECONDS", 0.0)
    monkeypatch.setattr(service, "run_retention_sweep", count("sweep"))
    monkeypatch.setattr(worker_module.trash, "purge_expired", count("trash"))
    monkeypatch.setattr(worker_module, "queue_automatic_backup", count("backup"))

    worker = JobWorker()
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and min(calls["sweep"], calls["backup"]) < 3:
            time.sleep(0.01)
    finally:
        worker.stop()

    assert calls["sweep"] >= 3 and calls["backup"] >= 3
    assert calls["trash"] == 1
