"""Folder-walk phase of the rescan job: its own `discover` job item carrying
the weighted-DFS progress, and cancel/pause honored while walking (no ffmpeg
needed, unlike test_rescan_job.py)."""

from __future__ import annotations

from sqlalchemy import text

from app.jobs import service
from app.jobs.rescan import run_rescan_job


def _items(engine, job_id):
    return service.get_job_items(engine, job_id)


def _make_tree(root):
    for top in ("a", "b"):
        (root / top).mkdir()
        (root / top / "clip.mp4").write_bytes(b"0")


def test_rescan_creates_completed_discover_item(engine, source):
    _make_tree(source["root"])
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})

    status, _summary = run_rescan_job(engine, job)

    assert status == "completed"
    items = _items(engine, job["id"])
    discover = [i for i in items if i["step_name"] == "discover"]
    assert len(discover) == 1
    assert discover[0]["status"] == "completed"
    assert discover[0]["progress_pct"] == 100.0
    assert "3 folders" in discover[0]["message"] and "2 files" in discover[0]["message"]
    assert len([i for i in items if i["step_name"] == "rescan_file"]) == 2


def test_cancel_during_folder_walk_is_honored(engine, source):
    _make_tree(source["root"])
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.request_cancel(job["id"])

    status, message = run_rescan_job(engine, job)

    assert status == "cancelled"
    assert "walking folders" in message
    items = _items(engine, job["id"])
    assert [i["step_name"] for i in items] == ["discover"]
    assert items[0]["status"] == "skipped"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM files")).scalar() == 0
    service.clear_cancel_request(job["id"])


def test_pause_during_folder_walk_is_honored(engine, source):
    _make_tree(source["root"])
    job = service.create_job(engine, "rescan", "source", None, {"path": ""})
    service.request_pause(job["id"])

    status, message = run_rescan_job(engine, job)

    assert status == "paused"
    assert "Paused while walking folders" in message
    service.clear_pause_request(job["id"])
