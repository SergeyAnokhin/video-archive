"""Backup creation, retention, and restore tests (Stage 8, Specification §19,
Backup Format). Exercises `app/backup.py` directly (core logic) plus the
`backup`/`restore`/`cleanup`/`optimize_db`/`migrate_legacy_previews` job
handlers, against both `local` and `smb` sources (`fake_smb`).
"""

from __future__ import annotations

import json
import uuid
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

import app.db as db_module
from app import (
    backup,
    backup_settings,
    conversion,
    conversion_profiles,
    interface_settings,
    machine_id,
    performance_settings,
    provider_entries,
)
from app import secrets_store as secrets_store_module
from app import tags as tags_service
from app.jobs import service
from app.jobs.backup import queue_automatic_backup, run_backup_job
from app.jobs.cleanup import run_cleanup_job
from app.jobs.migrate_legacy_previews import _flat_gif_relative_path, run_migrate_legacy_previews_job
from app.jobs.optimize_db import run_optimize_db_job
from app.jobs.restore import run_restore_job
from app.media import folder_gif_relative_path, folder_mp4_relative_path, preview_gif_relative_path, preview_mp4_relative_path
from app.sources import get_source_access

from .conftest import make_files


def _source_row(engine, source_id: str):
    with engine.connect() as conn:
        return conn.execute(text("SELECT * FROM sources WHERE id = :id"), {"id": source_id}).fetchone()


def _seed_library(engine, source_id: str) -> tuple[str, str]:
    """Populate one directory + one file + a tag assignment for `source_id`."""
    now = datetime.now(timezone.utc).isoformat()
    dir_id = str(uuid.uuid4())
    file_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO directories (id, source_id, relative_path, name, parent_relative_path, "
                "has_folder_preview, last_scanned_at, created_at, updated_at) "
                "VALUES (:id, :sid, 'clips', 'clips', NULL, 0, :now, :now, :now)"
            ),
            {"id": dir_id, "sid": source_id, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, has_preview_asset, "
                "created_at, updated_at) "
                "VALUES (:id, :sid, :did, 'clips/clip_0000.mp4', 'clip_0000.mp4', 'mp4', 1, :now, :now, 1, 0, "
                ":now, :now)"
            ),
            {"id": file_id, "sid": source_id, "did": dir_id, "now": now},
        )
    tag = tags_service.create_tag(engine, {"display_name": "sunset"})
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO file_tags (id, file_id, tag_id, score, provider_name, model_name, assigned_at) "
                "VALUES (:id, :fid, :tid, 90, 'openrouter', 'test-model', :now)"
            ),
            {"id": str(uuid.uuid4()), "fid": file_id, "tid": tag["id"], "now": now},
        )
    return dir_id, file_id


def test_create_backup_writes_zip_with_manifest_and_data(engine, source):
    _seed_library(engine, source["id"])
    row = _source_row(engine, source["id"])
    access = get_source_access(row)

    result = backup.create_backup(engine, access, row)

    zip_path = source["root"] / ".video-archive" / "backups" / result["filename"]
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        import json

        manifest = json.loads(zf.read("manifest.json"))
        data = json.loads(zf.read("data.json"))

    assert manifest["backup_id"] == result["backup_id"]
    assert manifest["includes_secrets"] is False
    assert len(data["directories"]) == 1
    assert len(data["files"]) == 1
    assert len(data["file_tags"]) == 1


def test_create_backup_over_smb_creates_backups_directory(engine, smb_source):
    # Regression: the very first backup on an SMB source has no
    # `.video-archive/backups/` folder yet -- `create_backup` must succeed
    # rather than fail on the missing remote directory (app/sources/smb_backend.py).
    _seed_library(engine, smb_source["id"])
    row = _source_row(engine, smb_source["id"])
    access = get_source_access(row)

    result = backup.create_backup(engine, access, row)

    assert smb_source["fs"].exists(f".video-archive/backups/{result['filename']}")


def test_list_backups_empty_before_any_backup(engine, source):
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    assert backup.list_backups(access) == []


def test_retention_removes_oldest_backups(engine, source):
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup_settings.update_settings(engine, {"retention_count": 2})

    for _ in range(3):
        backup.create_backup(engine, access, row)

    assert len(backup.list_backups(access)) == 2


def test_delete_backup(engine, source):
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]

    assert backup.delete_backup(access, backup_id) is True
    assert backup.list_backups(access) == []
    assert backup.delete_backup(access, backup_id) is False


def test_restore_backup_recreates_wiped_library_under_new_source_id(engine, source):
    _seed_library(engine, source["id"])
    old_row = _source_row(engine, source["id"])
    access = get_source_access(old_row)
    backup.create_backup(engine, access, old_row)
    backup_id = backup.list_backups(access)[0]["id"]

    # Simulate a destructive source switch (Specification §5.2): wipe the old
    # source's rows and connect a *new* source row pointing at the same disk.
    new_source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM file_tags"))
        conn.execute(text("DELETE FROM files"))
        conn.execute(text("DELETE FROM directories"))
        conn.execute(text("DELETE FROM sources"))
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, root_path, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test', 'local', :root, 1, :now, :now)"
            ),
            {"id": new_source_id, "root": str(source["root"]), "now": now},
        )
    new_row = _source_row(engine, new_source_id)
    new_access = get_source_access(new_row)

    result = backup.restore_backup(engine, new_access, new_row, backup_id)

    assert result["counts"]["files"] == 1
    assert result["counts"]["directories"] == 1
    with engine.connect() as conn:
        file_row = conn.execute(
            text("SELECT * FROM files WHERE source_id = :sid"), {"sid": new_source_id}
        ).fetchone()
        dir_row = conn.execute(
            text("SELECT * FROM directories WHERE source_id = :sid"), {"sid": new_source_id}
        ).fetchone()
        tag_rows = conn.execute(
            text("SELECT * FROM file_tags WHERE file_id = :fid"), {"fid": file_row.id}
        ).all()
    assert file_row.relative_path == "clips/clip_0000.mp4"
    assert dir_row.relative_path == "clips"
    assert len(tag_rows) == 1


def test_restore_backup_rejects_newer_schema_version(engine, source, monkeypatch):
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]

    monkeypatch.setattr(db_module, "SCHEMA_VERSION", db_module.SCHEMA_VERSION - 1)

    with pytest.raises(backup.RestoreError):
        backup.restore_backup(engine, access, row, backup_id)


def test_restore_backup_missing_package_raises(engine, source):
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    with pytest.raises(backup.RestoreError):
        backup.restore_backup(engine, access, row, "does-not-exist")


def test_backup_include_secrets_roundtrip(engine, source):
    secrets_store_module.set_entry_api_key("entry-1", "sk-test-123")
    row = _source_row(engine, source["id"])
    access = get_source_access(row)

    backup.create_backup(engine, access, row, include_secrets=True)
    entries = backup.list_backups(access)
    assert entries[0]["includes_secrets"] is True
    backup_id = entries[0]["id"]

    secrets_store_module.SECRETS_PATH.write_text("")
    assert secrets_store_module.has_entry_api_key("entry-1") is False

    backup.restore_backup(engine, access, row, backup_id)
    assert secrets_store_module.has_entry_api_key("entry-1") is True


def test_backup_and_restore_provider_entries(engine, source):
    provider_entries.create_entry(
        engine,
        {"provider_type": "gemini", "display_name": "My Gemini", "enabled": True, "vision_model": "gemini-2.5-flash"},
    )
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM provider_entries"))
    assert provider_entries.list_entries(engine) == []

    backup.restore_backup(engine, access, row, backup_id)
    restored = provider_entries.list_entries(engine)
    assert len(restored) == 1
    assert restored[0]["display_name"] == "My Gemini"
    assert restored[0]["provider_type"] == "gemini"


def test_restore_does_not_duplicate_a_model_held_under_another_id(engine, source):
    """A backup from another machine has the same models under other ids."""
    provider_entries.create_entry(engine, {"provider_type": "gemini", "vision_model": "gemini-2.5-flash"})
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]

    # This machine knows the same model under a different entry id.
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM provider_entries"))
    local = provider_entries.create_entry(engine, {"provider_type": "gemini", "vision_model": "gemini-2.5-flash"})

    backup.restore_backup(engine, access, row, backup_id)

    assert [e["id"] for e in provider_entries.list_entries(engine)] == [local["id"]]


def test_backup_roundtrips_portable_and_same_machine_settings(engine, source):
    now = datetime.now(timezone.utc).isoformat()
    interface_settings.get_settings(engine)  # singleton rows are created lazily
    performance_settings.get_settings(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE interface_settings SET language = 'ru' WHERE id = 1"))
        conn.execute(text("UPDATE performance_settings SET updated_at = 'marker' WHERE id = 1"))
        conn.execute(
            text("INSERT INTO model_ratings (provider_type, model_name, stars, updated_at) VALUES ('gemini', 'm', 4, :n)"),
            {"n": now},
        )
        conn.execute(
            text(
                "INSERT INTO image_profiles (id, name, is_default, quality, progressive, created_at, updated_at) "
                "VALUES ('ip1', 'photo', 0, 80, 1, :n, :n)"
            ),
            {"n": now},
        )
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]

    with access.local_copy(f"{backup.BACKUP_DIR}/{backup_id}.zip") as local_zip:
        with zipfile.ZipFile(local_zip) as zf:
            packaged = json.loads(zf.read(backup.DATA_NAME))
    assert packaged["performance_settings"] and packaged["conversion_settings"] is not None
    assert backup.list_backups(access)[0]["machine_match"] is True

    with engine.begin() as conn:
        conn.execute(text("UPDATE interface_settings SET language = 'en' WHERE id = 1"))
        conn.execute(text("DELETE FROM model_ratings"))
        conn.execute(text("DELETE FROM image_profiles"))
        conn.execute(text("UPDATE performance_settings SET updated_at = 'local' WHERE id = 1"))

    backup.restore_backup(engine, access, row, backup_id)

    with engine.connect() as conn:
        assert conn.execute(text("SELECT language FROM interface_settings WHERE id = 1")).scalar() == "ru"
        assert conn.execute(text("SELECT stars FROM model_ratings")).scalar() == 4
        assert conn.execute(text("SELECT name FROM image_profiles")).scalar() == "photo"
        assert conn.execute(text("SELECT updated_at FROM performance_settings WHERE id = 1")).scalar() == "marker"


def _backup_with_machine_state(engine, source):
    """Backup holding a machine-specific marker and an `nvenc` profile, then
    local state changed to different values."""
    performance_settings.get_settings(engine)
    profile = conversion_profiles.create_profile(
        engine,
        {"name": "P", "video_codec": "h265", "container": "mp4", "crf": 30, "drop_audio": True,
         "hardware_accel": "nvenc"},
    )
    with engine.begin() as conn:
        conn.execute(text("UPDATE performance_settings SET updated_at = 'server' WHERE id = 1"))
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]
    with engine.begin() as conn:
        conn.execute(text("UPDATE performance_settings SET updated_at = 'local' WHERE id = 1"))
        conn.execute(text("UPDATE conversion_profiles SET hardware_accel = 'off' WHERE id = :id"), {"id": profile["id"]})
    return row, access, backup_id, profile["id"]


def _state(engine, profile_id):
    with engine.connect() as conn:
        return (
            conn.execute(text("SELECT updated_at FROM performance_settings WHERE id = 1")).scalar(),
            conn.execute(
                text("SELECT hardware_accel FROM conversion_profiles WHERE id = :id"), {"id": profile_id}
            ).scalar(),
        )


def test_restore_from_other_machine_skips_machine_specific_settings(engine, source, tmp_path, monkeypatch):
    row, access, backup_id, profile_id = _backup_with_machine_state(engine, source)
    monkeypatch.setattr(machine_id, "MACHINE_ID_PATH", tmp_path / "other_machine_id")

    assert backup.list_backups(access)[0]["machine_match"] is False
    result = backup.restore_backup(engine, access, row, backup_id)

    assert "performance_settings" in result["skipped_machine_tables"]
    assert _state(engine, profile_id) == ("local", "off")


def test_restore_from_other_machine_can_force_machine_specific_settings(engine, source, tmp_path, monkeypatch):
    row, access, backup_id, profile_id = _backup_with_machine_state(engine, source)
    monkeypatch.setattr(machine_id, "MACHINE_ID_PATH", tmp_path / "other_machine_id")

    result = backup.restore_backup(engine, access, row, backup_id, include_machine_settings=True)

    assert result["skipped_machine_tables"] == []
    assert _state(engine, profile_id) == ("server", "nvenc")


def test_restore_on_same_machine_can_skip_machine_specific_settings(engine, source):
    row, access, backup_id, profile_id = _backup_with_machine_state(engine, source)

    backup.restore_backup(engine, access, row, backup_id, include_machine_settings=False)

    assert _state(engine, profile_id) == ("local", "off")


def test_restore_backup_with_include_global_false_skips_global_tables(engine, source):
    """`include_global=False` (used by the source-switch flow,
    `app/source_switch.py`) must restore only this source's own scoped data
    and leave every global settings/entity table untouched, even though the
    backup package still contains that global data -- app-wide settings are
    shared across every saved source and must never change as a side effect
    of switching (user request)."""
    _seed_library(engine, source["id"])
    provider_entries.create_entry(
        engine,
        {"provider_type": "gemini", "display_name": "My Gemini", "enabled": True, "vision_model": "gemini-2.5-flash"},
    )
    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup.create_backup(engine, access, row)
    backup_id = backup.list_backups(access)[0]["id"]

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM file_tags"))
        conn.execute(text("DELETE FROM files"))
        conn.execute(text("DELETE FROM directories"))
        conn.execute(text("DELETE FROM provider_entries"))

    result = backup.restore_backup(engine, access, row, backup_id, include_global=False)

    assert result["counts"]["files"] == 1
    with engine.connect() as conn:
        files_left = conn.execute(
            text("SELECT COUNT(*) FROM files WHERE source_id = :sid"), {"sid": source["id"]}
        ).scalar()
    assert files_left == 1
    assert provider_entries.list_entries(engine) == []


def test_create_and_restore_backup_over_smb(engine, smb_source):
    source_id = smb_source["id"]
    _seed_library(engine, source_id)
    row = _source_row(engine, source_id)
    access = get_source_access(row)

    backup.create_backup(engine, access, row)
    entries = backup.list_backups(access)
    assert len(entries) == 1

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM file_tags"))
        conn.execute(text("DELETE FROM files"))
        conn.execute(text("DELETE FROM directories"))

    result = backup.restore_backup(engine, access, row, entries[0]["id"])
    assert result["counts"]["files"] == 1
    assert result["counts"]["directories"] == 1


def test_backup_and_restore_job_handlers(engine, source):
    _seed_library(engine, source["id"])

    backup_job = service.create_job(engine, "backup", "maintenance", None, {"include_secrets": False})
    status, _message = run_backup_job(engine, backup_job)
    assert status == "completed"

    row = _source_row(engine, source["id"])
    access = get_source_access(row)
    backup_id = backup.list_backups(access)[0]["id"]

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM file_tags"))
        conn.execute(text("DELETE FROM files"))
        conn.execute(text("DELETE FROM directories"))

    restore_job = service.create_job(engine, "restore", "maintenance", backup_id, {"backup_id": backup_id})
    status, _message = run_restore_job(engine, restore_job)
    assert status == "completed"

    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM files WHERE source_id = :sid"), {"sid": source["id"]}
        ).scalar()
    assert count == 1


def _age_last_backup(engine, source_id: str, days: float) -> None:
    then = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with engine.begin() as conn:
        conn.execute(text("UPDATE sources SET last_backup_at = :then WHERE id = :id"), {"then": then, "id": source_id})
        conn.execute(text("UPDATE jobs SET created_at = :then"), {"then": then})


def test_automatic_backup_runs_once_per_interval(engine, source):
    assert queue_automatic_backup(engine) is None  # nothing scanned yet
    _seed_library(engine, source["id"])

    job_id = queue_automatic_backup(engine)
    assert job_id is not None
    assert queue_automatic_backup(engine) is None  # already queued

    status, _message = run_backup_job(engine, service.get_job(engine, job_id))
    service.finish_job(engine, job_id, status, "")
    assert len(backup.list_backups(get_source_access(_source_row(engine, source["id"])))) == 1

    _age_last_backup(engine, source["id"], 6.9)
    assert queue_automatic_backup(engine) is None
    _age_last_backup(engine, source["id"], 7.1)
    assert queue_automatic_backup(engine) is not None


def test_automatic_backup_can_be_turned_off(engine, source):
    _seed_library(engine, source["id"])
    backup_settings.update_settings(engine, {"auto_backup_interval_days": 0})
    assert queue_automatic_backup(engine) is None


def test_failed_automatic_backup_is_not_retried_right_away(engine, source):
    _seed_library(engine, source["id"])
    job_id = queue_automatic_backup(engine)
    service.start_job(engine, job_id)
    service.finish_job(engine, job_id, "failed", "source offline")
    assert queue_automatic_backup(engine) is None

    earlier = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET created_at = :then"), {"then": earlier})
    assert queue_automatic_backup(engine) is not None


def test_restore_job_reports_failure_for_unknown_backup(engine, source):
    job = service.create_job(engine, "restore", "maintenance", "nope", {"backup_id": "nope"})
    status, message = run_restore_job(engine, job)
    assert status == "failed"
    assert "not found" in message.lower()


def test_cleanup_job_removes_stale_records(engine, source):
    _seed_library(engine, source["id"])  # rows only -- nothing written to disk

    job = service.create_job(engine, "cleanup", "maintenance", None, {})
    status, _message = run_cleanup_job(engine, job)
    assert status == "completed"

    with engine.connect() as conn:
        files_left = conn.execute(
            text("SELECT COUNT(*) FROM files WHERE source_id = :sid"), {"sid": source["id"]}
        ).scalar()
        dirs_left = conn.execute(
            text("SELECT COUNT(*) FROM directories WHERE source_id = :sid"), {"sid": source["id"]}
        ).scalar()
        tags_left = conn.execute(text("SELECT COUNT(*) FROM file_tags")).scalar()
    assert files_left == 0
    assert dirs_left == 0
    assert tags_left == 0


def test_cleanup_job_keeps_records_that_still_exist(engine, source):
    make_files(source["root"], 1)  # clips/clip_0000.mp4
    _seed_library(engine, source["id"])

    job = service.create_job(engine, "cleanup", "maintenance", None, {})
    status, _message = run_cleanup_job(engine, job)
    assert status == "completed"

    with engine.connect() as conn:
        files_left = conn.execute(
            text("SELECT COUNT(*) FROM files WHERE source_id = :sid"), {"sid": source["id"]}
        ).scalar()
    assert files_left == 1


def test_optimize_db_job_runs(engine):
    job = service.create_job(engine, "optimize_db", "maintenance", None, {})
    status, _message = run_optimize_db_job(engine, job)
    assert status == "completed"


def _write_gif(path) -> None:
    from PIL import Image

    # An odd size: H.264 cannot store it as is.
    frames = [Image.new("RGB", (161, 91), color) for color in ("red", "lime", "blue")]
    path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=[400, 200, 400], loop=0)


def test_migrate_legacy_previews_job_converts_gifs_to_mp4(engine, source):
    _dir_id, file_id = _seed_library(engine, source["id"])
    gifs = [
        source["root"] / preview_gif_relative_path("clips/clip_0000.mp4"),
        source["root"] / folder_gif_relative_path("clips"),
    ]
    for gif in gifs:
        _write_gif(gif)

    job = service.create_job(engine, "migrate_legacy_previews", "maintenance", None, {})
    status, message = run_migrate_legacy_previews_job(engine, job)

    assert status == "completed"
    assert "Converted 2 GIF" in message
    assert not any(gif.exists() for gif in gifs)
    assert (source["root"] / folder_mp4_relative_path("clips")).exists()
    info = conversion.probe_media(source["root"] / preview_mp4_relative_path("clips/clip_0000.mp4"))
    assert (info["video_codec_name"], info["width"], info["height"]) == ("h264", 160, 90)
    assert info["duration"] == pytest.approx(1.0, abs=0.1)

    completed = [item for item in service.get_job_items(engine, job["id"]) if item["status"] == "completed"]
    assert {item["file_id"] for item in completed} == {file_id, None}


def test_migrate_legacy_previews_job_picks_up_the_flat_layout(engine, source):
    _seed_library(engine, source["id"])
    flat_gif = source["root"] / _flat_gif_relative_path("clips/clip_0000.mp4")
    _write_gif(flat_gif)

    job = service.create_job(engine, "migrate_legacy_previews", "maintenance", None, {})
    status, _message = run_migrate_legacy_previews_job(engine, job)

    assert status == "completed"
    assert not flat_gif.exists()
    assert (source["root"] / preview_mp4_relative_path("clips/clip_0000.mp4")).exists()


def test_migrate_legacy_previews_job_skips_when_nothing_to_migrate(engine, source):
    _seed_library(engine, source["id"])

    job = service.create_job(engine, "migrate_legacy_previews", "maintenance", None, {})
    status, message = run_migrate_legacy_previews_job(engine, job)

    assert status == "completed"
    assert "Converted 0 GIF" in message


def test_migrate_legacy_previews_job_keeps_an_unreadable_gif(engine, source):
    _seed_library(engine, source["id"])
    gif = source["root"] / preview_gif_relative_path("clips/clip_0000.mp4")
    gif.parent.mkdir(parents=True, exist_ok=True)
    gif.write_bytes(b"not a gif")

    job = service.create_job(engine, "migrate_legacy_previews", "maintenance", None, {})
    status, message = run_migrate_legacy_previews_job(engine, job)

    assert status == "failed"
    assert "1 failed" in message
    assert gif.read_bytes() == b"not a gif"
    assert not (source["root"] / preview_mp4_relative_path("clips/clip_0000.mp4")).exists()


def test_migrate_legacy_previews_job_never_overwrites_an_existing_mp4(engine, source):
    _seed_library(engine, source["id"])
    _write_gif(source["root"] / _flat_gif_relative_path("clips/clip_0000.mp4"))
    mp4 = source["root"] / preview_mp4_relative_path("clips/clip_0000.mp4")
    mp4.parent.mkdir(parents=True, exist_ok=True)
    mp4.write_bytes(b"already regenerated bytes")

    job = service.create_job(engine, "migrate_legacy_previews", "maintenance", None, {})
    status, message = run_migrate_legacy_previews_job(engine, job)

    assert status == "completed"
    assert "Converted 0 GIF" in message
    assert mp4.read_bytes() == b"already regenerated bytes"
