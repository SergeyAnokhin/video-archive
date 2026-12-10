"""Rescan folder-walk checkpoints: listings are saved as the walk proceeds, a
restarted or resumed job replays them instead of re-listing the source, and
they disappear with the job (or once it completes)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.jobs import rescan_checkpoint, service
from app.jobs.rescan import run_rescan_job
from app.sources.entries import Entry, EntryStat
from app.sources.local_backend import LocalBackend


def _make_tree(root):
    # 7 non-empty folders: root, a/b/c and a/x, b/x, c/x.
    for top in ("a", "b", "c"):
        (root / top / "x").mkdir(parents=True)
        (root / top / "x" / "clip.mp4").write_bytes(b"0")


def _saved_dirs(engine, job_id):
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT dir_rel FROM rescan_checkpoint_dirs WHERE job_id = :id"), {"id": job_id}
        ).all()
    return {r.dir_rel for r in rows}


def _count_scandir(monkeypatch, fail_on_call: int | None = None):
    calls: list[str] = []
    original = LocalBackend.scandir

    def wrapper(self, rel_dir):
        if rel_dir.startswith(".video-archive"):
            # The folder-preview lookup walks the mirrored preview tree; that
            # is not a listing of the source's own folders.
            return original(self, rel_dir)
        calls.append(rel_dir)
        if fail_on_call is not None and len(calls) == fail_on_call:
            raise RuntimeError("network down")
        return original(self, rel_dir)

    monkeypatch.setattr(LocalBackend, "scandir", wrapper)
    return calls


def _discover_message(engine, job_id):
    items = [i for i in service.get_job_items(engine, job_id) if i["step_name"] == "discover"]
    return items[-1]["message"]


def test_listing_roundtrip(engine):
    entries = [
        Entry(name="sub", is_dir=True, stat=None),
        Entry(name="a.mp4", is_dir=False, stat=EntryStat(size=12, modified_at="2024-05-12T10:00:00+00:00")),
    ]
    rescan_checkpoint.save_listing(engine, "job1", "x/y", entries)

    assert rescan_checkpoint.load_listing(engine, "job1", "x/y") == entries
    assert rescan_checkpoint.load_listing(engine, "job1", "other") is None
    assert rescan_checkpoint.load_listing(engine, "job2", "x/y") is None


def test_empty_listing_is_not_saved(engine):
    rescan_checkpoint.save_listing(engine, "job1", "unreadable", [])
    assert rescan_checkpoint.count(engine, "job1") == 0


def test_restarted_job_reuses_the_listings_of_the_interrupted_one(engine, source, monkeypatch):
    _make_tree(source["root"])
    first = service.create_job(engine, "rescan", "source", None, {"path": ""})

    _count_scandir(monkeypatch, fail_on_call=4)  # the connection dies on the 4th folder
    with pytest.raises(RuntimeError):
        run_rescan_job(engine, first)
    service.finish_job(engine, first["id"], "failed", "Interrupted.", interrupted=True)
    assert rescan_checkpoint.count(engine, first["id"]) == 3

    second = service.restart_job(engine, first["id"])
    assert rescan_checkpoint.count(engine, first["id"]) == 0  # handed over
    assert rescan_checkpoint.count(engine, second["id"]) == 3

    calls = _count_scandir(monkeypatch)
    status, _summary = run_rescan_job(engine, second)

    assert status == "completed"
    assert len(calls) == 4  # only the 7 - 3 folders the first run never listed
    assert "3 folder listings reused" in _discover_message(engine, second["id"])
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM files")).scalar() == 3
        assert conn.execute(text("SELECT COUNT(*) FROM directories")).scalar() == 7


def test_resume_after_pause_reuses_listings(engine, source, monkeypatch):
    _make_tree(source["root"])
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.request_pause(job["id"])

    status, _message = run_rescan_job(engine, job)
    assert status == "paused"
    assert rescan_checkpoint.count(engine, job["id"]) == 1  # the folder listed before the pause landed

    service.clear_pause_request(job["id"])
    calls = _count_scandir(monkeypatch)
    status, _summary = run_rescan_job(engine, job)

    assert status == "completed"
    assert len(calls) == 6
    assert "1 folder listings reused" in _discover_message(engine, job["id"])


def test_empty_folders_are_listed_again_on_resume(engine, source, monkeypatch):
    (source["root"] / "empty").mkdir()
    (source["root"] / "full").mkdir()
    (source["root"] / "full" / "clip.mp4").write_bytes(b"0")
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    run_rescan_job(engine, job)

    assert _saved_dirs(engine, job["id"]) == {"", "full"}


def test_checkpoints_are_removed_when_the_job_completes(engine, source):
    _make_tree(source["root"])
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    run_rescan_job(engine, job)
    assert rescan_checkpoint.count(engine, job["id"]) == 7

    service.finish_job(engine, job["id"], "completed", "done")

    assert rescan_checkpoint.count(engine, job["id"]) == 0


def test_cancelled_job_keeps_checkpoints_until_it_is_deleted(engine, source):
    _make_tree(source["root"])
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.request_cancel(job["id"])
    run_rescan_job(engine, job)
    service.clear_cancel_request(job["id"])
    service.finish_job(engine, job["id"], "cancelled", "Cancelled.")
    assert rescan_checkpoint.count(engine, job["id"]) == 1

    assert service.delete_job(engine, job["id"]) is True

    assert rescan_checkpoint.count(engine, job["id"]) == 0


def test_bulk_delete_retention_and_source_switch_clear_checkpoints(engine):
    from app import source_switch

    entry = [Entry("f.mp4", False, EntryStat(1, "2024-01-01T00:00:00+00:00"))]
    bulk = service.create_job(engine, "rescan", "source", None, {"path": ""})
    swept = service.create_job(engine, "rescan", "source", None, {"path": ""})
    for job in (bulk, swept):
        rescan_checkpoint.save_listing(engine, job["id"], "a", entry)
        service.finish_job(engine, job["id"], "failed", "Interrupted.", interrupted=True)

    # Negative window: everything finished counts as older than it.
    assert service.run_retention_sweep(engine, older_than_hours=-1) == 2
    assert rescan_checkpoint.count(engine, bulk["id"]) == 0
    assert rescan_checkpoint.count(engine, swept["id"]) == 0

    third = service.create_job(engine, "rescan", "source", None, {"path": ""})
    rescan_checkpoint.save_listing(engine, third["id"], "a", entry)
    service.finish_job(engine, third["id"], "failed", "Interrupted.")
    assert service.delete_finished_jobs(engine) == 1
    assert rescan_checkpoint.count(engine, third["id"]) == 0

    assert "DELETE FROM rescan_checkpoint_dirs" in source_switch._SCOPED_DELETE_STATEMENTS


def test_retention_sweep_purges_orphaned_checkpoints_only(engine):
    entry = [Entry("f.mp4", False, EntryStat(1, "2024-01-01T00:00:00+00:00"))]
    running = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.start_job(engine, running["id"])
    failed = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.finish_job(engine, failed["id"], "failed", "Interrupted.", interrupted=True)
    completed = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.finish_job(engine, completed["id"], "completed", "done")
    for job_id in (running["id"], failed["id"], completed["id"], "job-that-no-longer-exists"):
        rescan_checkpoint.save_listing(engine, job_id, "a", entry)  # completed's was cleared; this re-adds a stray

    service.run_retention_sweep(engine)

    assert rescan_checkpoint.count(engine, running["id"]) == 1  # still being worked on
    assert rescan_checkpoint.count(engine, failed["id"]) == 1  # restartable
    assert rescan_checkpoint.count(engine, completed["id"]) == 0  # finished: useless
    assert rescan_checkpoint.count(engine, "job-that-no-longer-exists") == 0  # job is gone


def test_worker_start_purges_orphaned_checkpoints(engine):
    import time

    from app.jobs.worker import JobWorker

    rescan_checkpoint.save_listing(
        engine, "lost-job", "a", [Entry("f.mp4", False, EntryStat(1, "2024-01-01T00:00:00+00:00"))]
    )
    worker = JobWorker()
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and rescan_checkpoint.count(engine, "lost-job"):
            time.sleep(0.05)
    finally:
        worker.stop()

    assert rescan_checkpoint.count(engine, "lost-job") == 0
