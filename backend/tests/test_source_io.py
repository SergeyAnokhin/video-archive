"""Source-access reliability tests (user request 2026-12-10): previews on a
saturated/unstable SMB share. Covers the failure handling (no false 404, no
connection reset for a missing file, bounded queueing), the opt-in SMB
connection pool and the opt-in local preview cache + their settings."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import config, preview_cache, source_io_settings
from app.main import app
from app.media import preview_gif_relative_path
from app.sources import smb_backend
from app.sources.errors import SourceBusyError, is_definitive_error, is_not_found
from app.sources.smb_backend import SMBBackend

from .test_files_router import _insert_directory, _insert_file


@pytest.fixture(autouse=True)
def _reset_pool():
    yield
    smb_backend.set_pool_size(1)
    smb_backend.force_release_lock()


@pytest.fixture()
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PREVIEW_CACHE_DIR", tmp_path / "pcache")
    monkeypatch.setattr(preview_cache, "_total_bytes", None)
    return tmp_path / "pcache"


def _backend(fake_smb) -> SMBBackend:
    return SMBBackend(fake_smb.host, 445, fake_smb.share, "u", "p")


# --- settings --------------------------------------------------------------


def test_settings_default_off_round_trip_and_clamp(engine):
    s = source_io_settings.get_settings(engine)
    assert s["smb_pool_size"] == 1
    assert s["preview_cache_enabled"] is False

    s = source_io_settings.update_settings(
        engine, {"smb_pool_size": 99, "preview_cache_enabled": True, "preview_cache_max_mb": 1}
    )
    assert s["smb_pool_size"] == source_io_settings.MAX_SMB_POOL_SIZE
    assert s["preview_cache_enabled"] is True
    assert s["preview_cache_max_mb"] == source_io_settings.MIN_PREVIEW_CACHE_MAX_MB


def test_settings_http_put_applies_pool_size(engine, cache_dir):
    with TestClient(app) as client:
        body = client.get("/api/source-io-settings").json()
        assert body["smb_pool_size"] == 1 and body["cache_stats"] == {"entries": 0, "bytes": 0}
        body["smb_pool_size"] = 3
        assert client.put("/api/source-io-settings", json=body).status_code == 200
        assert smb_backend.get_lock_status()["pool_size"] == 3
        assert client.put("/api/source-io-settings", json={**body, "smb_pool_size": 0}).status_code == 422


# --- error classification --------------------------------------------------


def test_error_classification():
    assert is_not_found(FileNotFoundError())
    assert is_not_found(OSError(2, "gone"))
    assert not is_not_found(ConnectionError("reset"))
    assert is_definitive_error(PermissionError())
    assert not is_definitive_error(ConnectionError("reset"))
    assert not is_definitive_error(TimeoutError())


def test_missing_file_does_not_reset_shared_connection(fake_smb, monkeypatch):
    backend = _backend(fake_smb)
    resets: list[int] = []
    monkeypatch.setattr("smbclient.reset_connection_cache", lambda *a, **k: resets.append(1))
    with pytest.raises(FileNotFoundError):
        backend.read_bytes("nope.gif")
    assert resets == []


def test_connection_error_still_resets_and_retries_once(fake_smb, monkeypatch):
    fake_smb.seed("a.gif", b"x")
    backend = _backend(fake_smb)
    resets: list[int] = []
    monkeypatch.setattr("smbclient.reset_connection_cache", lambda *a, **k: resets.append(1))
    fake_smb.fail_next.append(ConnectionError("dropped"))
    assert backend.read_bytes("a.gif") == b"x"
    assert resets == [1]


# --- bounded queueing + pool ----------------------------------------------


def _hold_lock(release: threading.Event, started: threading.Event):
    def run():
        with smb_backend._locked("long download"):
            started.set()
            release.wait(10)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert started.wait(5)
    return t


def test_interactive_read_gives_up_instead_of_queueing_forever(fake_smb):
    fake_smb.seed("a.gif", b"x")
    backend = _backend(fake_smb)
    release, started = threading.Event(), threading.Event()
    t = _hold_lock(release, started)
    try:
        t0 = time.monotonic()
        with pytest.raises(SourceBusyError):
            backend.read_bytes("a.gif", wait_timeout=0.2)
        assert time.monotonic() - t0 < 3
    finally:
        release.set()
        t.join(5)
    assert backend.read_bytes("a.gif", wait_timeout=0.2) == b"x"


def test_pool_runs_reads_on_a_free_lane_while_lane_zero_is_busy(fake_smb):
    fake_smb.seed("a.gif", b"x")
    backend = _backend(fake_smb)
    smb_backend.set_pool_size(2)
    release, started = threading.Event(), threading.Event()
    t = _hold_lock(release, started)
    try:
        assert backend.read_bytes("a.gif", wait_timeout=1.0) == b"x"
        status = smb_backend.get_lock_status()
        assert status["held"] is True and status["pool_size"] == 2
    finally:
        release.set()
        t.join(5)
    assert smb_backend.get_lock_status()["busy_lanes"] == 0


def test_pool_size_one_never_uses_extra_lanes(fake_smb):
    fake_smb.seed("a.gif", b"x")
    backend = _backend(fake_smb)
    release, started = threading.Event(), threading.Event()
    t = _hold_lock(release, started)
    try:
        with pytest.raises(SourceBusyError):
            backend.read_bytes("a.gif", wait_timeout=0.2)
    finally:
        release.set()
        t.join(5)


# --- preview endpoints -----------------------------------------------------


def _smb_gif_file(engine, smb_source, content=b"gif-bytes"):
    root_id = _insert_directory(engine, smb_source["id"], "", None)
    file_id = _insert_file(engine, smb_source["id"], root_id, "clip.mp4", "clip.mp4")
    smb_source["fs"].seed("clip.mp4", b"v")
    smb_source["fs"].seed(preview_gif_relative_path("clip.mp4"), content)
    return file_id


def test_preview_gif_missing_is_404_but_transient_failure_is_503(engine, smb_source):
    root_id = _insert_directory(engine, smb_source["id"], "", None)
    file_id = _insert_file(engine, smb_source["id"], root_id, "clip.mp4", "clip.mp4")
    with TestClient(app) as client:
        assert client.get(f"/api/files/{file_id}/preview.gif").status_code == 404

        smb_source["fs"].seed(preview_gif_relative_path("clip.mp4"), b"g")
        smb_source["fs"].fail_next.append(RuntimeError("boom"))
        res = client.get(f"/api/files/{file_id}/preview.gif")
        assert res.status_code == 503
        assert res.headers["Retry-After"] == "2"
        assert client.get(f"/api/files/{file_id}/preview.gif").status_code == 200


def test_preview_cache_off_by_default_always_reads_source(engine, smb_source, cache_dir):
    file_id = _smb_gif_file(engine, smb_source)
    with TestClient(app) as client:
        assert client.get(f"/api/files/{file_id}/preview.gif?v=1").content == b"gif-bytes"
    assert preview_cache.stats()["entries"] == 0


def test_preview_cache_serves_second_request_without_the_source(engine, smb_source, cache_dir):
    source_io_settings.update_settings(engine, {"preview_cache_enabled": True})
    file_id = _smb_gif_file(engine, smb_source)
    gif_rel = preview_gif_relative_path("clip.mp4")
    with TestClient(app) as client:
        assert client.get(f"/api/files/{file_id}/preview.gif?v=1").content == b"gif-bytes"
        del smb_source["fs"].files[gif_rel]  # source gone: only the cache can answer
        assert client.get(f"/api/files/{file_id}/preview.gif?v=1").content == b"gif-bytes"
        # A new version (regenerated preview) or a manual refresh token misses.
        assert client.get(f"/api/files/{file_id}/preview.gif?v=2").status_code == 404
        assert client.get(f"/api/files/{file_id}/preview.gif?v=1&r=abc").status_code == 404
        # Unversioned URLs are regenerated in place: never cached.
        assert client.get(f"/api/files/{file_id}/preview.gif").status_code == 404

        assert client.get("/api/source-io-settings").json()["cache_stats"]["entries"] == 1
        assert client.delete("/api/source-io-settings/preview-cache").json() == {"deleted_entries": 1}
        assert client.get(f"/api/files/{file_id}/preview.gif?v=1").status_code == 404


def test_preview_cache_evicts_oldest_beyond_size_limit(cache_dir):
    blob = b"x" * 400
    for i in range(5):
        preview_cache.put(f"{i:02d}" + "a" * 62, blob, max_bytes=1000, max_age_days=0)
        time.sleep(0.02)
    stats = preview_cache.stats()
    assert stats["bytes"] <= 1000 and stats["entries"] < 5
    assert preview_cache.get("04" + "a" * 62, 0) == blob  # newest survives
    assert preview_cache.get("00" + "a" * 62, 0) is None  # oldest evicted
