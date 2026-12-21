"""Performance settings singleton tests (post-V1, user request): how many
files/variants the `convert`/`preview` jobs process concurrently.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

import app.db as db_module
from app import performance_settings
from app.main import app


def test_performance_settings_defaults_and_round_trip(engine):
    settings = performance_settings.get_settings(engine)
    assert settings["parallel_workers"] == performance_settings.DEFAULT_PARALLEL_WORKERS
    assert settings["eta_window_minutes"] == performance_settings.DEFAULT_ETA_WINDOW_MINUTES

    updated = performance_settings.update_settings(
        engine, {"parallel_workers": 8, "eta_window_minutes": 15}
    )
    assert updated["parallel_workers"] == 8
    assert updated["eta_window_minutes"] == 15
    assert performance_settings.get_settings(engine)["parallel_workers"] == 8
    assert performance_settings.get_settings(engine)["eta_window_minutes"] == 15


def test_convert_workers_is_separate_from_parallel_workers(engine):
    """Conversion has its own count defaulting to 1 (user request
    2026-07-30): a convert job with more than one worker wedges before its
    first file on an SMB source, and the shared setting used to force preview
    down to one worker too as the only workaround."""
    settings = performance_settings.get_settings(engine)
    assert settings["convert_workers"] == performance_settings.DEFAULT_CONVERT_WORKERS == 1

    updated = performance_settings.update_settings(engine, {"parallel_workers": 8})
    assert updated["parallel_workers"] == 8
    assert updated["convert_workers"] == 1, "raising the shared count must not raise conversion's"

    updated = performance_settings.update_settings(engine, {"convert_workers": 3})
    assert updated["convert_workers"] == 3
    assert updated["parallel_workers"] == 8


def test_convert_job_reads_convert_workers(engine, source, monkeypatch):
    from app.jobs import convert as convert_module

    performance_settings.update_settings(engine, {"parallel_workers": 8, "convert_workers": 2})
    seen: list[int] = []
    monkeypatch.setattr(
        convert_module,
        "_run_directory_scope",
        lambda *args, **kwargs: (seen.append(args[6]), ("completed", "ok"))[1],
    )

    job = {
        "id": "job-1",
        "scope_type": "directory",
        "parameters": {"path": "", "profile_id": "p"},
    }
    monkeypatch.setattr(
        convert_module.conversion_profiles, "get_profile", lambda *a, **k: {"id": "p", "name": "P"}
    )

    convert_module.run_convert_job(engine, job)

    assert seen == [2], "convert must use convert_workers, not parallel_workers"


def test_performance_settings_clamps_out_of_range_values(engine):
    updated = performance_settings.update_settings(
        engine, {"parallel_workers": 999, "eta_window_minutes": 999}
    )
    assert updated["parallel_workers"] == performance_settings.MAX_PARALLEL_WORKERS
    assert updated["eta_window_minutes"] == performance_settings.MAX_ETA_WINDOW_MINUTES

    updated = performance_settings.update_settings(
        engine, {"parallel_workers": 0, "eta_window_minutes": 0}
    )
    assert updated["parallel_workers"] == performance_settings.MIN_PARALLEL_WORKERS
    assert updated["eta_window_minutes"] == performance_settings.MIN_ETA_WINDOW_MINUTES


def test_performance_settings_over_http(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        r = client.get("/api/performance-settings")
        assert r.status_code == 200
        assert r.json()["parallel_workers"] == performance_settings.DEFAULT_PARALLEL_WORKERS
        assert r.json()["eta_window_minutes"] == performance_settings.DEFAULT_ETA_WINDOW_MINUTES

        r = client.put(
            "/api/performance-settings",
            json={"parallel_workers": 2, "eta_window_minutes": 20},
        )
        assert r.status_code == 200
        assert r.json()["parallel_workers"] == 2
        assert r.json()["eta_window_minutes"] == 20

        after = client.get("/api/performance-settings").json()
        assert after["parallel_workers"] == 2
        assert after["eta_window_minutes"] == 20


def test_worker_polling_settings_default_round_trip_and_clamp(engine):
    settings = performance_settings.get_settings(engine)
    assert settings["worker_poll_seconds"] == performance_settings.DEFAULT_WORKER_POLL_SECONDS
    assert settings["worker_lost_after_seconds"] == performance_settings.DEFAULT_WORKER_LOST_AFTER_SECONDS

    updated = performance_settings.update_settings(engine, {"worker_poll_seconds": 20, "worker_lost_after_seconds": 90})
    assert (updated["worker_poll_seconds"], updated["worker_lost_after_seconds"]) == (20, 90)

    clamped = performance_settings.update_settings(engine, {"worker_poll_seconds": 0, "worker_lost_after_seconds": 99999})
    assert clamped["worker_poll_seconds"] == performance_settings.MIN_WORKER_POLL_SECONDS
    assert clamped["worker_lost_after_seconds"] == performance_settings.MAX_WORKER_LOST_AFTER_SECONDS
