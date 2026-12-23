"""The remote encode worker service (`app/remote_worker/`): path safety, the
address/token gate, and a real encode driven through its HTTP API."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import hardware_decode
from app.remote_worker.paths import PathRejected, require_temp_output_name, resolve_under_root
from app.remote_worker.security import is_allowed_address, parse_networks, token_matches
from app.remote_worker.server import WorkerConfig, create_app

from .conftest import (
    SHOT_AT,
    SHOT_AT_TIMESTAMP,
    make_10bit_video,
    make_dated_video,
    make_truncated_video,
    make_video,
)

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg/ffprobe not on PATH"
)

TOKEN = "s3cret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PARAMS = {
    "video_codec": "h264", "container": "mp4", "crf": 30, "drop_audio": True, "max_dimension": None,
    "extra_encoder_args": None, "hardware_accel": "off", "preset": "ultrafast",
}


# --- paths -----------------------------------------------------------------


def test_resolve_under_root_joins_relative_posix_paths(tmp_path):
    assert resolve_under_root(tmp_path, "cam/2026/clip.mp4") == tmp_path / "cam" / "2026" / "clip.mp4"


@pytest.mark.parametrize(
    "bad",
    ["", "/etc/passwd", "../outside.mp4", "a/../../b.mp4", "a//b.mp4", "./a.mp4", "a\\b.mp4", "C:/x.mp4", "a/b\x00.mp4"],
)
def test_resolve_under_root_rejects_anything_not_a_plain_relative_path(tmp_path, bad):
    with pytest.raises(PathRejected):
        resolve_under_root(tmp_path, bad)


def test_encode_output_must_be_a_hidden_convert_temp_name():
    require_temp_output_name("cam/.clip.convert-1a2b3c4d.mp4")
    for bad in ["cam/clip.mp4", "cam/.clip.mp4", "cam/clip.convert-1a2b3c4d.mp4", "cam/.clip.convert-xyz.mp4"]:
        with pytest.raises(PathRejected):
            require_temp_output_name(bad)


# --- security --------------------------------------------------------------


def test_default_allow_list_is_private_networks_only():
    assert is_allowed_address("192.168.1.20", None)
    assert is_allowed_address("10.42.0.7", None)
    assert is_allowed_address("::ffff:192.168.1.20", None)
    assert is_allowed_address("100.101.102.103", None)  # Tailscale / CGNAT
    assert not is_allowed_address("8.8.8.8", None)
    assert not is_allowed_address("2001:4860:4860::8888", None)
    assert not is_allowed_address(None, None)
    assert not is_allowed_address("not-an-ip", None)


def test_explicit_allow_list_replaces_the_default():
    networks = parse_networks(["10.0.0.5", "172.20.0.0/16"])
    assert is_allowed_address("10.0.0.5", networks)
    assert is_allowed_address("172.20.3.4", networks)
    assert not is_allowed_address("192.168.1.20", networks)


def test_token_must_be_a_matching_bearer():
    assert token_matches("abc", "Bearer abc")
    assert token_matches("abc", "bearer abc")
    assert not token_matches("abc", "Bearer abd")
    assert not token_matches("abc", "abc")
    assert not token_matches("abc", None)
    assert not token_matches("", "Bearer ")


def _client(config: WorkerConfig, client_address=("testclient", 50000)) -> TestClient:
    return TestClient(create_app(config), client=client_address)


def test_requests_from_a_disallowed_address_or_without_the_token_are_refused(tmp_path):
    config = WorkerConfig(root=tmp_path, token=TOKEN)
    outside = _client(config, ("8.8.8.8", 1234))
    assert outside.get("/v1/info", headers=AUTH).status_code == 403

    inside = _client(config, ("192.168.1.20", 1234))
    assert inside.get("/v1/info").status_code == 401
    assert inside.get("/v1/info", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert inside.get("/v1/info", headers=AUTH).status_code == 200


def test_info_reports_identity_and_root_status(tmp_path):
    client = _client(WorkerConfig(root=tmp_path, token=TOKEN, name="laptop", allow_any_address=True))
    info = client.get("/v1/info", headers=AUTH).json()
    assert info["service"] == "video-archive-worker"
    assert info["name"] == "laptop"
    assert info["root_ok"] is True

    gone = _client(WorkerConfig(root=tmp_path / "missing", token=TOKEN, allow_any_address=True))
    assert gone.get("/v1/info", headers=AUTH).json()["root_ok"] is False


def test_verify_compares_existence_and_size(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "clip.mp4").write_bytes(b"12345")
    client = _client(WorkerConfig(root=tmp_path, token=TOKEN, allow_any_address=True))

    ok = client.post("/v1/verify", headers=AUTH, json={"rel_path": "a/clip.mp4", "size": 5}).json()
    assert ok == {"exists": True, "size": 5, "size_matches": True}
    differs = client.post("/v1/verify", headers=AUTH, json={"rel_path": "a/clip.mp4", "size": 9}).json()
    assert differs["exists"] is True and differs["size_matches"] is False
    missing = client.post("/v1/verify", headers=AUTH, json={"rel_path": "a/none.mp4", "size": 5}).json()
    assert missing["exists"] is False
    assert client.post("/v1/verify", headers=AUTH, json={"rel_path": "../x", "size": 1}).status_code == 400


# --- encode through the API ----------------------------------------------------


def _task_body(**overrides) -> dict:
    body = {
        "kind": "encode",
        "source_rel": "clips/clip.mp4",
        "source_size": None,
        "output_rel": "clips/.clip.convert-0a1b2c3d.mp4",
        "params": PARAMS,
        "min_size_reduction_percent": None,
        "marker": {"profile_name": "Test", "tags_value": None},
    }
    body.update(overrides)
    return body


def _wait(client: TestClient, task_id: str, *, until=("done", "failed", "skipped", "cancelled")) -> dict:
    deadline = time.monotonic() + 60
    snap: dict = {}
    while time.monotonic() < deadline:
        snap = client.get(f"/v1/tasks/{task_id}", headers=AUTH).json()
        if snap["state"] in until:
            return snap
        time.sleep(0.05)
    raise AssertionError(f"task did not finish: {snap}")


@pytest.fixture()
def worker(tmp_path):
    root = tmp_path / "share"
    make_video(root / "clips" / "clip.mp4", size="320x240", duration=1.0)
    client = _client(WorkerConfig(root=root, token=TOKEN, name="laptop", allow_any_address=True))
    return client, root


@needs_ffmpeg
def test_encode_task_writes_a_temp_output_then_commit_moves_it_into_place(worker):
    client, root = worker
    created = client.post("/v1/tasks", headers=AUTH, json=_task_body())
    assert created.status_code == 200
    snap = _wait(client, created.json()["task_id"])

    assert snap["state"] == "done"
    assert snap["percent"] == 100.0
    assert snap["result"]["output_size"] == (root / "clips" / ".clip.convert-0a1b2c3d.mp4").stat().st_size
    assert snap["result"]["output_probe"]["video_codec_name"] == "h264"
    assert any("ffmpeg command" in line["message"] for line in snap["log"])

    done = client.post(f"/v1/tasks/{snap['task_id']}/commit", headers=AUTH, json={"target_rel": "clips/clip.mp4"})
    assert done.status_code == 200
    assert not (root / "clips" / ".clip.convert-0a1b2c3d.mp4").exists()
    assert (root / "clips" / "clip.mp4").stat().st_size == snap["result"]["output_size"]


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["encode", "remux"])
def test_the_output_keeps_the_recording_date(worker, kind):
    client, root = worker
    make_dated_video(root / "clips" / "clip.mp4")
    remux = {"marker_text": "v=1;profile=P", "tags_value": None} if kind == "remux" else None
    created = client.post("/v1/tasks", headers=AUTH, json=_task_body(kind=kind, remux=remux))
    snap = _wait(client, created.json()["task_id"])

    assert snap["state"] == "done", snap
    assert snap["result"]["output_probe"]["tags"]["creation_time"] == SHOT_AT
    client.post(f"/v1/tasks/{snap['task_id']}/commit", headers=AUTH, json={"target_rel": "clips/clip.mp4"})
    assert (root / "clips" / "clip.mp4").stat().st_mtime == SHOT_AT_TIMESTAMP


@needs_ffmpeg
def test_a_cut_off_source_fails_and_removes_the_output(worker):
    client, root = worker
    make_truncated_video(root / "clips" / "clip.mp4")
    created = client.post("/v1/tasks", headers=AUTH, json=_task_body())
    snap = _wait(client, created.json()["task_id"])

    assert snap["state"] == "failed" and snap["error_code"] == "validation_failed"
    assert "shorter than the source" in snap["error"]
    assert not list((root / "clips").glob(".clip.convert-*"))


@needs_ffmpeg
def test_a_10bit_source_is_hw_decoded_on_the_first_attempt(worker):
    if not hardware_decode.check_hardware_decode().any_available:
        pytest.skip("No hardware decode backend available on this host")
    client, root = worker
    make_10bit_video(root / "clips" / "clip.mp4")
    created = client.post("/v1/tasks", headers=AUTH, json=_task_body())
    snap = _wait(client, created.json()["task_id"])

    assert snap["state"] == "done", snap
    messages = [line["message"] for line in snap["log"]]
    assert any("Hardware acceleration active" in message for message in messages)
    assert not any("retrying this file" in message for message in messages)


@needs_ffmpeg
def test_log_lines_are_delivered_once_via_since(worker):
    client, _ = worker
    task_id = client.post("/v1/tasks", headers=AUTH, json=_task_body()).json()["task_id"]
    first = _wait(client, task_id)
    again = client.get(f"/v1/tasks/{task_id}", params={"since": first["next_since"]}, headers=AUTH).json()
    assert first["log"] and again["log"] == []


@needs_ffmpeg
def test_discard_deletes_the_finished_output(worker):
    client, root = worker
    task_id = client.post("/v1/tasks", headers=AUTH, json=_task_body()).json()["task_id"]
    _wait(client, task_id)
    client.post(f"/v1/tasks/{task_id}/discard", headers=AUTH)
    assert not (root / "clips" / ".clip.convert-0a1b2c3d.mp4").exists()
    assert client.post(f"/v1/tasks/{task_id}/commit", headers=AUTH, json={"target_rel": "clips/x.mp4"}).status_code == 409


@needs_ffmpeg
def test_source_size_mismatch_refuses_to_encode_the_wrong_file(worker):
    client, root = worker
    task_id = client.post("/v1/tasks", headers=AUTH, json=_task_body(source_size=1)).json()["task_id"]
    snap = _wait(client, task_id)
    assert snap["state"] == "failed"
    assert snap["error_code"] == "source_mismatch"
    assert not list((root / "clips").glob(".clip.convert-*"))


@needs_ffmpeg
def test_insufficient_saving_skips_and_removes_the_output(worker):
    client, root = worker
    body = _task_body(min_size_reduction_percent=99.9)
    snap = _wait(client, client.post("/v1/tasks", headers=AUTH, json=body).json()["task_id"])
    assert snap["state"] == "skipped"
    assert snap["error_code"] == "skipped"
    assert not list((root / "clips").glob(".clip.convert-*"))


@needs_ffmpeg
def test_an_already_marked_source_is_skipped_before_encoding(worker):
    client, root = worker
    first = _wait(client, client.post("/v1/tasks", headers=AUTH, json=_task_body()).json()["task_id"])
    client.post(f"/v1/tasks/{first['task_id']}/commit", headers=AUTH, json={"target_rel": "clips/clip.mp4"})

    body = _task_body(output_rel="clips/.clip.convert-ffffffff.mp4", skip_if_marked=True)
    snap = _wait(client, client.post("/v1/tasks", headers=AUTH, json=body).json()["task_id"])
    assert snap["state"] == "skipped"
    assert snap["error_code"] == "already_marked"
    assert snap["result"]["source_probe"]["tags"]


def test_task_rejects_unsafe_paths_and_output_names(tmp_path):
    client = _client(WorkerConfig(root=tmp_path, token=TOKEN, allow_any_address=True))
    assert client.post("/v1/tasks", headers=AUTH, json=_task_body(source_rel="../x.mp4")).status_code == 400
    assert client.post("/v1/tasks", headers=AUTH, json=_task_body(output_rel="clips/clip.mp4")).status_code == 400


def test_unknown_task_is_404(tmp_path):
    client = _client(WorkerConfig(root=tmp_path, token=TOKEN, allow_any_address=True))
    assert client.get("/v1/tasks/nope", headers=AUTH).status_code == 404


# --- long poll, idle timeout, console log -------------------------------------------------


@needs_ffmpeg
def test_long_poll_returns_as_soon_as_the_task_ends(worker):
    client, _ = worker
    task_id = client.post("/v1/tasks", headers=AUTH, json=_task_body()).json()["task_id"]
    started = time.monotonic()
    snap = client.get(f"/v1/tasks/{task_id}", params={"wait": 30}, headers=AUTH).json()
    # Held until the (short) encode finished, nowhere near the 30 s limit.
    assert snap["state"] in ("done", "failed", "skipped")
    assert time.monotonic() - started < 20


def test_long_poll_gives_up_after_the_wait_when_the_task_is_still_running(tmp_path):
    from app.remote_worker.encoder import EncodeJob
    from app.remote_worker.tasks import Task, TaskManager

    manager = TaskManager(max_tasks=1)
    try:
        task = Task(EncodeJob(source=tmp_path / "a.mp4", output=tmp_path / ".a.convert-00000000.mp4", params={}))
        task.state = "running"
        manager._tasks[task.id] = task
        started = time.monotonic()
        snap = manager.snapshot(task.id, 0, wait=0.3)
        assert snap["state"] == "running"
        assert 0.25 < time.monotonic() - started < 3
    finally:
        manager.shutdown()


def test_an_unpolled_task_is_cancelled_after_its_own_idle_timeout(tmp_path):
    from app.remote_worker.encoder import EncodeJob
    from app.remote_worker.tasks import Task, TaskManager

    manager = TaskManager(max_tasks=1, idle_timeout_seconds=3600)
    try:
        task = Task(EncodeJob(source=tmp_path / "a.mp4", output=tmp_path / ".a.convert-00000000.mp4", params={}))
        task.idle_timeout_seconds = 0.01
        manager._tasks[task.id] = task
        time.sleep(0.05)
        manager.reap()
        assert task.state == "cancelled"
    finally:
        manager.shutdown()


@needs_ffmpeg
def test_the_worker_prints_the_same_progress_lines_to_its_own_console(worker, caplog):
    import logging

    client, _ = worker
    with caplog.at_level(logging.INFO, logger="video_archive.worker"):
        task_id = client.post("/v1/tasks", headers=AUTH, json=_task_body()).json()["task_id"]
        _wait(client, task_id)
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "clip.mp4" in text and "Encoding progress: 100%" in text and "ffmpeg command" in text
