"""Remote workers on the backend side: the saved list, the connection check,
worker selection, and `convert` items running through a worker end to end
(the worker is the real `app/remote_worker` app driven in-process)."""

from __future__ import annotations

import shutil

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app import conversion, conversion_profiles, conversion_settings, remote_workers
from app.jobs import convert, remote_encode, service
from app.main import app as backend_app
from app.remote_worker.server import WorkerConfig, create_app
from app.remote_workers import WorkerClient
from app.scan import scan_source

from .conftest import make_video

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg/ffprobe not on PATH"
)

TOKEN = "tok-123"
URL = "http://laptop:8765"


def _install_worker(monkeypatch, root, *, token=TOKEN, root_override=None) -> TestClient:
    """A real worker app serving `root`, reachable through any WorkerClient."""
    worker_app = create_app(WorkerConfig(root=root_override or root, token=token, name="laptop", allow_any_address=True))
    test_client = TestClient(worker_app)
    monkeypatch.setattr(
        remote_workers, "_default_client_factory", lambda url, tok: WorkerClient(url, tok, client=test_client)
    )
    monkeypatch.setattr(remote_encode, "_timing", lambda engine: (0.2, 45.0))
    return test_client


# --- saved list -----------------------------------------------------------------


def test_create_list_update_delete_round_trip(engine):
    created = remote_workers.create_worker(engine, name=" Laptop ", url="192.168.1.50:8765/", token="abcd1234")
    assert created["name"] == "Laptop"
    assert created["url"] == "http://192.168.1.50:8765"
    assert created["enabled"] is True
    assert created["has_token"] is True and created["token_suffix"] == "1234"
    assert "token" not in created

    updated = remote_workers.update_worker(engine, created["id"], enabled=False, token="newtoken9")
    assert updated["enabled"] is False and updated["token_suffix"] == "oken9"[-4:]
    assert remote_workers.get_token(created["id"]) == "newtoken9"

    assert [w["id"] for w in remote_workers.list_workers(engine)] == [created["id"]]
    assert remote_workers.delete_worker(engine, created["id"]) is True
    assert remote_workers.list_workers(engine) == []
    assert remote_workers.get_token(created["id"]) is None


def test_invalid_input_is_rejected(engine):
    with pytest.raises(remote_workers.InvalidWorker):
        remote_workers.create_worker(engine, name="x", url="ftp://host", token="t")
    with pytest.raises(remote_workers.InvalidWorker):
        remote_workers.create_worker(engine, name="", url="http://h:1", token="t")
    with pytest.raises(remote_workers.InvalidWorker):
        remote_workers.create_worker(engine, name="x", url="http://h:1", token=" ")


def test_token_never_enters_the_database_or_secrets_file(engine, tmp_path):
    from app import secrets_store

    remote_workers.create_worker(engine, name="L", url=URL, token="supersecretvalue")
    with engine.connect() as conn:
        dumped = str([tuple(row) for row in conn.execute(text("SELECT * FROM remote_workers"))])
    assert "supersecretvalue" not in dumped
    assert not secrets_store.SECRETS_PATH.exists() or "supersecretvalue" not in secrets_store.SECRETS_PATH.read_text()
    assert "supersecretvalue" in remote_workers.TOKENS_PATH.read_text()


def test_workers_are_never_part_of_a_backup_or_settings_export():
    from app import app_settings, backup

    names = {*backup._GLOBAL_MULTI_TABLES, *backup._MACHINE_SPECIFIC_TABLES}
    assert "remote_workers" not in names
    assert "remote_workers" not in app_settings._SETTINGS_MODULES


def test_router_never_returns_the_token(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "router.db")
    monkeypatch.setattr(db_module, "_engine", None)
    with TestClient(backend_app) as client:
        created = client.post("/api/remote-workers", json={"name": "L", "url": URL, "token": "hunter2hunter2"})
        assert created.status_code == 200
        body = created.json()
        assert body["has_token"] is True and "hunter2hunter2" not in created.text
        assert "hunter2hunter2" not in client.get("/api/remote-workers").text
        assert client.post("/api/remote-workers", json={"name": "L", "url": "ftp://x", "token": "t"}).status_code == 400
        assert client.delete(f"/api/remote-workers/{body['id']}").status_code == 200
        assert client.delete(f"/api/remote-workers/{body['id']}").status_code == 404


# --- connection check -------------------------------------------------------------


def test_check_reports_unreachable_unauthorized_and_online(engine, source, monkeypatch):
    # Nothing is listening at this address.
    assert remote_workers.check_connection(engine, "http://127.0.0.1:9", TOKEN)["state"] == "unreachable"

    test_client = _install_worker(monkeypatch, source["root"])
    wrong = remote_workers.check_connection(engine, URL, "wrong", client=test_client)
    assert wrong["state"] == "unauthorized"

    ok = remote_workers.check_connection(engine, URL, TOKEN, client=test_client)
    assert ok["state"] == "online"
    assert ok["info"]["name"] == "laptop"
    assert ok["root"]["state"] == "unchecked"  # no scanned files yet


def test_check_compares_the_workers_root_with_the_active_source(engine, source, tmp_path, monkeypatch):
    (source["root"] / "clips").mkdir()
    (source["root"] / "clips" / "a.mp4").write_bytes(b"0123456789")
    scan_source(engine, source["id"], source["root"])

    same = _install_worker(monkeypatch, source["root"])
    assert remote_workers.check_connection(engine, URL, TOKEN, client=same)["root"]["state"] == "ok"

    other_root = tmp_path / "other"
    (other_root / "clips").mkdir(parents=True)
    other = _install_worker(monkeypatch, other_root)
    assert remote_workers.check_connection(engine, URL, TOKEN, client=other)["root"]["state"] == "missing"

    (other_root / "clips" / "a.mp4").write_bytes(b"different size")
    assert remote_workers.check_connection(engine, URL, TOKEN, client=other)["root"]["state"] == "mismatch"


# --- selection ------------------------------------------------------------------------


def test_acquire_skips_disabled_and_offline_workers(engine, source, monkeypatch):
    assert remote_workers.acquire(engine)[0] is None  # nothing configured

    _install_worker(monkeypatch, source["root"])
    worker = remote_workers.create_worker(engine, name="laptop", url=URL, token=TOKEN, enabled=False)
    assert remote_workers.acquire(engine)[0] is None

    remote_workers.update_worker(engine, worker["id"], enabled=True)
    lease, problems = remote_workers.acquire(engine)
    assert lease is not None and problems == []
    lease.release()

    remote_workers.update_worker(engine, worker["id"], token="wrongtoken")
    lease, problems = remote_workers.acquire(engine)
    assert lease is None and "laptop" in problems[0]


def test_acquire_prefers_the_less_busy_worker(engine, source, monkeypatch):
    _install_worker(monkeypatch, source["root"])
    first = remote_workers.create_worker(engine, name="one", url=URL, token=TOKEN)
    second = remote_workers.create_worker(engine, name="two", url=URL, token=TOKEN)
    # The same token works for both because both ids resolve to the one fake worker.
    for worker in (first, second):
        remote_workers.update_worker(engine, worker["id"], token=TOKEN)

    one, _ = remote_workers.acquire(engine)
    two, _ = remote_workers.acquire(engine)
    assert {one.worker["name"], two.worker["name"]} == {"one", "two"}
    one.release()
    two.release()


# --- convert items through a worker ------------------------------------------------------


def _prepare(engine, source, monkeypatch, **profile_overrides):
    conversion_settings.update_settings(engine, {"min_size_reduction_percent": 0})
    _install_worker(monkeypatch, source["root"])
    remote_workers.create_worker(engine, name="laptop", url=URL, token=TOKEN)
    profile = conversion_profiles.create_profile(
        engine,
        {"name": "P", "video_codec": "h265", "container": "mp4", "crf": 30, "drop_audio": True,
         "max_dimension": None, **profile_overrides},
    )
    return profile


def _run_file_job(engine, file_id, profile_id, mode="production", **extra) -> dict:
    job = service.create_job(
        engine, "convert", "file", file_id, {"file_id": file_id, "profile_id": profile_id, "mode": mode, **extra}
    )
    service.start_job(engine, job["id"])
    status, message = convert.run_convert_job(engine, job)
    service.finish_job(engine, job["id"], status, message)
    return service.get_job(engine, job["id"])


def _file(engine, rel):
    with engine.connect() as conn:
        return conn.execute(text("SELECT * FROM files WHERE relative_path = :r"), {"r": rel}).fetchone()


def _messages(engine, job_id) -> str:
    with engine.connect() as conn:
        return "\n".join(r.message for r in conn.execute(text("SELECT message FROM app_events WHERE job_id = :j ORDER BY id"), {"j": job_id}))


def _no_local_encode(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("the local encoder must not run when a worker handles the file")

    monkeypatch.setattr(convert, "_encode_and_validate", boom)


@needs_ffmpeg
def test_production_convert_runs_on_the_worker_and_replaces_the_original(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    _no_local_encode(monkeypatch)
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"])

    assert job["status"] == "completed", job
    assert not (source["root"] / "clips" / "movie.avi").exists()
    converted = source["root"] / "clips" / "movie.mp4"
    assert conversion.probe_media(converted)["video_codec_name"] == "hevc"
    assert not list((source["root"] / "clips").glob(".movie.convert-*"))
    updated = _file(engine, "clips/movie.mp4")
    assert updated.id == row.id and updated.converted_at is not None
    assert updated.size_bytes == converted.stat().st_size
    log = _messages(engine, job["id"])
    assert "Encoding on remote worker 'laptop'" in log
    assert "[laptop]" in log and "ffmpeg command" in log
    # The marker is written by the worker exactly as a local conversion would.
    from app import conversion_marker

    assert conversion_marker.read_marker(conversion.probe_media(converted))["profile"] == "P"


@needs_ffmpeg
def test_test_mode_keeps_the_original_next_to_the_worker_output(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    _no_local_encode(monkeypatch)
    row = _file(engine, "clips/clip.mp4")

    job = _run_file_job(engine, row.id, profile["id"], mode="test")

    assert job["status"] == "completed", job
    assert (source["root"] / "clips" / "clip.original.mp4").exists()
    assert conversion.probe_media(source["root"] / "clips" / "clip.mp4")["video_codec_name"] == "hevc"
    assert _file(engine, "clips/clip.original.mp4").id == row.id
    assert _file(engine, "clips/clip.mp4").converted_at is not None


@needs_ffmpeg
def test_too_small_a_saving_keeps_the_streams_and_marks_the_file_via_the_worker(engine, source, monkeypatch):
    from app import conversion_marker

    make_video(source["root"] / "clips" / "clip.mp4", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    conversion_settings.update_settings(engine, {"min_size_reduction_percent": 90})
    path = source["root"] / "clips" / "clip.mp4"
    before = conversion.probe_media(path)
    row = _file(engine, "clips/clip.mp4")

    job = _run_file_job(engine, row.id, profile["id"])

    assert job["status"] == "completed"
    assert not list((source["root"] / "clips").glob(".clip.convert-*"))
    after = conversion.probe_media(path)
    assert after["video_codec_name"] == before["video_codec_name"]  # not re-encoded
    marker = conversion_marker.read_marker(after)
    assert marker["skipped"] == "1" and marker["profile"] == "P"
    # Recorded, so the next run does not try this file again.
    updated = _file(engine, "clips/clip.mp4")
    assert updated.converted_at is not None
    assert conversion_marker.parse_marker(updated.conversion_marker)["skipped"] == "1"
    assert "Marking on remote worker 'laptop'" in _messages(engine, job["id"])


@needs_ffmpeg
def test_an_offline_worker_falls_back_to_local_encoding(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    remote_workers.update_worker(engine, remote_workers.list_workers(engine)[0]["id"], token="wrong")
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"])

    assert job["status"] == "completed", job
    assert (source["root"] / "clips" / "movie.mp4").exists()
    log = _messages(engine, job["id"])
    assert "Remote worker not used" in log and "laptop" in log
    assert "Encoding on this backend" in log


@needs_ffmpeg
def test_a_worker_with_the_wrong_root_is_not_trusted_and_the_item_runs_locally(engine, source, tmp_path, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    wrong_root = tmp_path / "elsewhere"
    wrong_root.mkdir()
    _install_worker(monkeypatch, wrong_root)
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"])

    assert job["status"] == "completed", job
    assert (source["root"] / "clips" / "movie.mp4").exists()
    assert "unavailable" in _messages(engine, job["id"])
    # The mismatch is remembered: the next item does not even try that worker.
    lease, problems = remote_workers.acquire(engine, row.source_id)
    assert lease is None and "not this source's folder" in problems[0]


@needs_ffmpeg
def test_a_failed_worker_encode_fails_the_item_and_leaves_the_original(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    _no_local_encode(monkeypatch)
    # An encoder ffmpeg does not know makes the worker's ffmpeg exit non-zero.
    monkeypatch.setattr(conversion, "resolve_encoder", lambda *a, **k: "no_such_encoder")
    original = (source["root"] / "clips" / "movie.avi").read_bytes()
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"])

    assert job["status"] == "failed"
    assert (source["root"] / "clips" / "movie.avi").read_bytes() == original
    assert not list((source["root"] / "clips").glob(".movie.convert-*"))
    assert _file(engine, "clips/movie.avi").converted_at is None


@needs_ffmpeg
def test_an_already_marked_file_is_skipped_by_the_worker_and_adopted(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    row = _file(engine, "clips/movie.avi")
    assert _run_file_job(engine, row.id, profile["id"])["status"] == "completed"

    # Simulate a database that lost the "converted" flag (e.g. restored backup).
    with engine.begin() as conn:
        conn.execute(text("UPDATE files SET converted_at = NULL, last_conversion_profile_id = NULL"))
    converted_bytes = (source["root"] / "clips" / "movie.mp4").read_bytes()
    row = _file(engine, "clips/movie.mp4")

    job = _run_file_job(engine, row.id, profile["id"])

    assert job["status"] == "completed"
    assert (source["root"] / "clips" / "movie.mp4").read_bytes() == converted_bytes
    assert _file(engine, "clips/movie.mp4").converted_at is not None  # adopted from the marker


# --- tuning-preview clips through a worker --------------------------------------------


@needs_ffmpeg
def test_tuning_clips_are_encoded_by_the_worker(engine, source, monkeypatch):
    from app import tune_preview
    from app.jobs.tune_preview import run_tune_preview_job

    make_video(source["root"] / "clips" / "clip.mp4", duration=4.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    _no_local_encode(monkeypatch)
    row = _file(engine, "clips/clip.mp4")
    session = tune_preview.create_session(row.id)
    job = service.create_job(
        engine, "tune_preview", "file", row.id,
        {"session_id": session, "file_id": row.id, "profile_id": profile["id"],
         "variants": [{"crf": 24}, {"crf": 34}], "start_seconds": 1, "duration_seconds": 1},
    )
    tune_preview.register_job(session, job["id"])
    service.start_job(engine, job["id"])
    status, message = run_tune_preview_job(engine, job)
    service.finish_job(engine, job["id"], status, message)

    assert status == "completed", message
    clips = sorted(p.name for p in (source["root"] / "clips").glob("tune-preview_*"))
    assert clips == ["tune-preview_clip.crf24.s1-d1.mp4", "tune-preview_clip.crf34.s1-d1.mp4"]
    assert not list((source["root"] / "clips").glob(".clip.convert-*"))
    assert len(tune_preview.session_clips(engine, session)) == 2
    assert "[laptop]" in _messages(engine, job["id"])
    # The finished items say which worker encoded them (the tuning window shows it next to the clip time).
    done = [i["message"] for i in service.get_job_items(engine, job["id"])]
    assert done == ["Clip produced on worker 'laptop'."] * 2


# --- where an item runs (execution target) ----------------------------------------------


@needs_ffmpeg
def test_execution_local_never_uses_the_worker(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    monkeypatch.setattr(remote_workers, "acquire", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked a worker")))
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"], execution="local")

    assert job["status"] == "completed", job
    assert (source["root"] / "clips" / "movie.mp4").exists()
    assert "Encoding on this backend" in _messages(engine, job["id"])


@needs_ffmpeg
def test_execution_remote_fails_instead_of_falling_back_when_no_worker_is_usable(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    remote_workers.update_worker(engine, remote_workers.list_workers(engine)[0]["id"], token="wrong")
    original = (source["root"] / "clips" / "movie.avi").read_bytes()
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"], execution="remote")

    assert job["status"] == "failed"
    assert (source["root"] / "clips" / "movie.avi").read_bytes() == original
    assert "remote worker only" in _messages(engine, job["id"])


@needs_ffmpeg
def test_execution_remote_runs_on_the_worker(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "movie.avi", size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _prepare(engine, source, monkeypatch)
    _no_local_encode(monkeypatch)
    row = _file(engine, "clips/movie.avi")

    job = _run_file_job(engine, row.id, profile["id"], execution="remote")

    assert job["status"] == "completed", job
    assert (source["root"] / "clips" / "movie.mp4").exists()


def test_worker_timing_comes_from_performance_settings(engine):
    from app import performance_settings

    assert remote_encode._timing(engine) == (5.0, 60.0)
    performance_settings.update_settings(engine, {"worker_poll_seconds": 30, "worker_lost_after_seconds": 120})
    assert remote_encode._timing(engine) == (30.0, 120.0)


# --- embed_metadata through a worker ----------------------------------------------


def _unmarked_converted_file(engine, source, rel="clips/old.mp4") -> object:
    """A video the database calls converted although its own metadata says nothing."""
    make_video(source["root"] / rel, size="320x240", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    row = _file(engine, rel)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE files SET converted_at = '2026-01-01T00:00:00+00:00' WHERE id = :id"), {"id": row.id}
        )
    return _file(engine, rel)


def _run_embed(engine, **extra) -> dict:
    from app.jobs import embed_metadata

    job = service.create_job(engine, "embed_metadata", "source", None, {"path": "", **extra})
    service.start_job(engine, job["id"])
    status, message = embed_metadata.run_embed_metadata_job(engine, job)
    service.finish_job(engine, job["id"], status, message)
    return service.get_job(engine, job["id"])


@needs_ffmpeg
def test_embed_metadata_runs_on_the_worker_without_downloading(engine, source, monkeypatch):
    from app import conversion_marker, tags
    from app.sources import SourceAccess

    row = _unmarked_converted_file(engine, source)
    tags.assign_file_tag(engine, row.id, tags.get_or_create_tag(engine, "Beach")["id"])
    _install_worker(monkeypatch, source["root"])
    remote_workers.create_worker(engine, name="laptop", url=URL, token=TOKEN)

    downloads = []
    real_local_copy = SourceAccess.local_copy

    def spy(self, rel_path, **kwargs):
        if kwargs.get("on_copy_progress") is not None:  # the backend's own download, not an in-place probe
            downloads.append(rel_path)
        return real_local_copy(self, rel_path, **kwargs)

    monkeypatch.setattr(SourceAccess, "local_copy", spy)

    job = _run_embed(engine)

    assert job["status"] == "completed", job
    assert downloads == []
    path = source["root"] / "clips" / "old.mp4"
    info = conversion.probe_media(path)
    assert conversion_marker.read_marker(info)["stamped"] == "1"
    assert [t["name"] for t in conversion_marker.read_embedded_tags(info)] == ["Beach"]
    assert not list((source["root"] / "clips").glob(".old.convert-*"))
    assert _file(engine, "clips/old.mp4").size_bytes == path.stat().st_size
    log = _messages(engine, job["id"])
    assert "Marking on remote worker 'laptop'" in log and "[laptop]" in log


@needs_ffmpeg
def test_embed_metadata_execution_local_never_uses_the_worker(engine, source, monkeypatch):
    from app import conversion_marker

    _unmarked_converted_file(engine, source)
    _install_worker(monkeypatch, source["root"])
    remote_workers.create_worker(engine, name="laptop", url=URL, token=TOKEN)

    job = _run_embed(engine, execution="local")

    assert job["status"] == "completed", job
    assert "remote worker" not in _messages(engine, job["id"]).lower().replace("remote workers:", "")
    assert conversion_marker.read_marker(conversion.probe_media(source["root"] / "clips" / "old.mp4")) is not None


@needs_ffmpeg
def test_embed_metadata_execution_remote_fails_when_no_worker_is_usable(engine, source):
    _unmarked_converted_file(engine, source)

    job = _run_embed(engine, execution="remote")

    item = service.get_job_items(engine, job["id"])[0]
    assert item["status"] == "failed" and "remote worker only" in item["message"]


@needs_ffmpeg
def test_embed_metadata_falls_back_locally_when_the_worker_predates_remux(engine, source, monkeypatch):
    from app import conversion_marker
    from app.remote_worker import server

    _unmarked_converted_file(engine, source)
    monkeypatch.setattr(server, "TASK_KINDS", ("encode",))  # an old worker: only knows encodes
    _install_worker(monkeypatch, source["root"])
    remote_workers.create_worker(engine, name="laptop", url=URL, token=TOKEN)

    job = _run_embed(engine)

    assert job["status"] == "completed", job
    assert "does not support 'remux' tasks" in _messages(engine, job["id"])
    assert conversion_marker.read_marker(conversion.probe_media(source["root"] / "clips" / "old.mp4")) is not None
    # Not treated as offline: it still serves encodes.
    assert remote_workers.acquire(engine, source["id"])[0] is not None


@needs_ffmpeg
def test_worker_remux_task_refuses_an_unrelated_source_size(engine, source, monkeypatch):
    _unmarked_converted_file(engine, source)
    client = _install_worker(monkeypatch, source["root"])

    response = client.post(
        "/v1/tasks",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={
            "kind": "remux", "source_rel": "clips/old.mp4", "source_size": 1,
            "output_rel": "clips/.old.convert-abcd1234.mp4",
            "remux": {"marker_text": "v=1"},
        },
    )
    task_id = response.json()["task_id"]
    for _ in range(50):
        snap = client.get(f"/v1/tasks/{task_id}", headers={"Authorization": f"Bearer {TOKEN}"}, params={"wait": 1}).json()
        if snap["state"] != "running" and snap["state"] != "queued":
            break

    assert snap["state"] == "failed" and snap["error_code"] == "source_mismatch"
