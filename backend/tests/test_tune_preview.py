"""Tuning-preview clips: the `tune_preview` job, session bookkeeping, leftovers
(`app/tune_preview.py`, `app/jobs/tune_preview.py`) and the HTTP validation of
their endpoints. The job tests run real ffmpeg against a tiny synthetic video."""

from __future__ import annotations

import shutil
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app import conversion, conversion_profiles, performance_settings, tune_preview
from app.jobs import service
from app.jobs.tune_preview import run_tune_preview_job
from app.main import app
from app.media import is_test_artifact, tune_preview_clip_name
from app.scan import scan_source

from .conftest import make_video
from .test_conversion import _file_row, _make_profile

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not on PATH",
)


def _run(engine, session_id, file_row, profile, variants, start=1, duration=1):
    job = service.create_job(
        engine, "tune_preview", "file", file_row.id,
        {
            "session_id": session_id, "file_id": file_row.id, "profile_id": profile["id"],
            "variants": variants, "start_seconds": start, "duration_seconds": duration,
        },
    )
    tune_preview.register_job(session_id, job["id"])
    service.start_job(engine, job["id"])
    status, message = run_tune_preview_job(engine, job)
    service.finish_job(engine, job["id"], status, message)
    return service.get_job(engine, job["id"])


@pytest.fixture()
def prepared(engine, source):
    make_video(source["root"] / "clips" / "clip.mp4", duration=4.0)
    scan_source(engine, source["id"], source["root"])
    profile = _make_profile(engine)
    return {"file": _file_row(engine, "clips/clip.mp4"), "profile": profile, "root": source["root"] / "clips"}


# --- naming / pure helpers ---------------------------------------------------


def test_clip_name_and_artifact_detection():
    name = tune_preview_clip_name("clip", "crf24", 10, 10)
    assert name == "tune-preview_clip.crf24.s10-d10.mp4"
    assert is_test_artifact(name)
    assert not is_test_artifact("my tune-preview_ notes.mp4")


def test_build_command_puts_seek_and_length_before_input(tmp_path):
    args = conversion.build_ffmpeg_command(
        tmp_path / "in.mp4", tmp_path / "out.mp4", video_codec="h264", crf=28, drop_audio=True,
        decode_hw=False, clip_start=10, clip_duration=2.5,
    )
    i = args.index("-i")
    assert args[args.index("-ss") + 1] == "10" and args.index("-ss") < i
    assert args[args.index("-t") + 1] == "2.5" and args.index("-t") < i


# --- job ---------------------------------------------------------------------


@needs_ffmpeg
def test_job_encodes_clips_next_to_source_and_leaves_it_untouched(engine, prepared):
    original = prepared["root"] / "clip.mp4"
    size_before = original.stat().st_size
    session = tune_preview.create_session(prepared["file"].id)

    job = _run(engine, session, prepared["file"], prepared["profile"], [{"crf": 24}, {"crf": 34}])

    assert job["status"] == "completed"
    assert original.stat().st_size == size_before
    names = sorted(p.name for p in prepared["root"].glob("tune-preview_*"))
    assert names == ["tune-preview_clip.crf24.s1-d1.mp4", "tune-preview_clip.crf34.s1-d1.mp4"]
    row = _file_row(engine, "clips/tune-preview_clip.crf24.s1-d1.mp4")
    assert row is not None and 0.5 < row.duration_seconds < 1.5
    # items follow the variant order and point at the clip
    items = service.get_job_items(engine, job["id"])
    assert [i["item_key"] for i in items] == ["crf24", "crf34"]
    assert items[0]["output_ref"] == "clips/tune-preview_clip.crf24.s1-d1.mp4"
    assert len(tune_preview.session_clips(engine, session)) == 2
    # the original is not a converted file and clips carry no parameter tags
    assert _file_row(engine, "clips/clip.mp4").converted_at is None


@needs_ffmpeg
def test_start_past_end_fails_only_that_job_item_set(engine, prepared):
    session = tune_preview.create_session(prepared["file"].id)
    job = _run(engine, session, prepared["file"], prepared["profile"], [{"crf": 24}], start=60)
    assert job["status"] == "failed"
    assert list(prepared["root"].glob("tune-preview_*")) == []
    assert service.get_job_items(engine, job["id"])[0]["status"] == "failed"


@needs_ffmpeg
def test_closed_session_never_commits_clips(engine, prepared):
    session = tune_preview.create_session(prepared["file"].id)
    tune_preview.close_session(engine, session)
    job = _run(engine, session, prepared["file"], prepared["profile"], [{"crf": 24}])
    assert job["status"] == "cancelled"
    assert list(prepared["root"].glob("tune-preview_*")) == []
    assert list(prepared["root"].glob(".*convert-*")) == []


@needs_ffmpeg
def test_close_session_deletes_clips_and_rows(engine, prepared):
    session = tune_preview.create_session(prepared["file"].id)
    _run(engine, session, prepared["file"], prepared["profile"], [{"crf": 24}, {"crf": 30}])

    result = tune_preview.close_session(engine, session)

    assert result == {"deleted": 2, "failed": 0}
    assert list(prepared["root"].glob("tune-preview_*")) == []
    with engine.connect() as conn:
        left = conn.execute(text("SELECT COUNT(*) FROM files WHERE file_name LIKE 'tune-preview%'")).scalar()
    assert left == 0
    assert (prepared["root"] / "clip.mp4").exists()
    assert tune_preview.close_session(engine, session) is None


# --- leftovers ---------------------------------------------------------------


@needs_ffmpeg
def test_leftovers_ignore_live_session_but_report_abandoned_ones(engine, prepared, monkeypatch):
    live = tune_preview.create_session(prepared["file"].id)
    _run(engine, live, prepared["file"], prepared["profile"], [{"crf": 24}])
    assert tune_preview.list_leftovers(engine)["count"] == 0

    # session forgotten (backend restart) -> its clip is a leftover
    tune_preview._sessions.clear()
    leftovers = tune_preview.list_leftovers(engine)
    assert leftovers["count"] == 1
    assert leftovers["total_bytes"] > 0
    assert leftovers["sample"] == ["clips/tune-preview_clip.crf24.s1-d1.mp4"]

    assert tune_preview.delete_leftovers(engine) == {"deleted": 1, "failed": 0}
    assert tune_preview.list_leftovers(engine)["count"] == 0
    assert list(prepared["root"].glob("tune-preview_*")) == []


def test_session_expires_without_heartbeat(engine, monkeypatch):
    sid = tune_preview.create_session("f")
    tune_preview.register_clip_path(sid, "a/tune-preview_x.mp4")
    assert "a/tune-preview_x.mp4" in tune_preview._live_paths()
    monkeypatch.setattr(tune_preview, "SESSION_TTL_SECONDS", 0.0)
    assert tune_preview._live_paths() == set()


# --- HTTP --------------------------------------------------------------------


def test_http_validation_and_session_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    from .test_conversion_router import _insert_source_and_folder

    with TestClient(app) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "src")
        profile = conversion_profiles.create_profile(
            engine, {"name": "P", "video_codec": "h265", "container": "mp4", "crf": 28, "drop_audio": True}
        )

        assert client.post("/api/tune-previews/sessions", json={"file_id": "nope"}).status_code == 404
        sid = client.post("/api/tune-previews/sessions", json={"file_id": file_id}).json()["session_id"]
        assert client.get(f"/api/tune-previews/sessions/{sid}").json() == {"clips": []}
        assert client.get("/api/tune-previews/sessions/unknown").status_code == 404

        body = {"session_id": sid, "file_id": file_id, "profile_id": profile["id"], "variants": [{"crf": 24}]}
        too_many = {**body, "variants": [{"crf": 20 + i} for i in range(9)]}
        assert client.post("/api/jobs/tune-preview", json=too_many).status_code == 422
        assert client.post("/api/jobs/tune-preview", json={**body, "variants": []}).status_code == 422
        assert client.post("/api/jobs/tune-preview", json={**body, "duration_seconds": 0}).status_code == 422
        assert client.post("/api/jobs/tune-preview", json={**body, "start_seconds": -1}).status_code == 422
        assert client.post("/api/jobs/tune-preview", json={**body, "session_id": "x"}).status_code == 404
        assert client.post("/api/jobs/tune-preview", json={**body, "profile_id": "x"}).status_code == 404
        assert client.post("/api/jobs/tune-preview", json={**body, "file_id": "x"}).status_code == 404

        job = client.post("/api/jobs/tune-preview", json=body)
        assert job.status_code == 200 and job.json()["job_type"] == "tune_preview"

        assert client.get("/api/tune-previews/leftovers").json()["count"] == 0
        closed = client.delete(f"/api/tune-previews/sessions/{sid}")
        assert closed.status_code == 200
        assert client.delete(f"/api/tune-previews/sessions/{sid}").json() == {"deleted": 0, "failed": 0}
