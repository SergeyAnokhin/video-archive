"""`POST /api/files/bulk-tags`: add to / replace the tags of many files at once
(library multi-select). Replace is split by origin -- AI-scored vs manual."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app.main import app
from app.tags import assign_file_tag, get_or_create_tag


def _setup(engine, root, count=2):
    root.mkdir(parents=True, exist_ok=True)
    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    file_ids = []
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, root_path, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test', 'local', :root, 1, :now, :now)"
            ),
            {"id": source_id, "root": str(root), "now": now},
        )
        dir_id = str(uuid.uuid4())
        conn.execute(
            text(
                "INSERT INTO directories (id, source_id, relative_path, name, parent_relative_path, "
                "has_folder_preview, last_scanned_at, created_at, updated_at) "
                "VALUES (:id, :sid, '', 'Test', NULL, 0, :now, :now, :now)"
            ),
            {"id": dir_id, "sid": source_id, "now": now},
        )
        for i in range(count):
            file_id = str(uuid.uuid4())
            file_ids.append(file_id)
            conn.execute(
                text(
                    "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                    "size_bytes, discovered_at, last_scanned_at, is_video_supported, created_at, updated_at) "
                    "VALUES (:fid, :sid, :did, :name, :name, 'mp4', 1, :now, :now, 1, :now, :now)"
                ),
                {"fid": file_id, "sid": source_id, "did": dir_id, "name": f"clip_{i}.mp4", "now": now},
            )
    return file_ids


def _add_ai_tag(engine, file_id, tag_id):
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO file_tags (id, file_id, tag_id, score, provider_name, model_name, assigned_at) "
                "VALUES (:id, :f, :t, 80, 'openrouter', 'm', :now)"
            ),
            {"id": str(uuid.uuid4()), "f": file_id, "t": tag_id, "now": datetime.now(timezone.utc).isoformat()},
        )


def _tags_by_provider(engine, file_id):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tc.display_name, ft.provider_name FROM file_tags ft "
                "JOIN tag_catalog tc ON tc.id = ft.tag_id WHERE ft.file_id = :f"
            ),
            {"f": file_id},
        ).all()
    return sorted((r.display_name, r.provider_name) for r in rows)


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    return TestClient(app)


def test_add_keeps_existing_tags_and_accepts_ids_and_typed_names(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        f1, f2 = _setup(engine, tmp_path / "src")
        old = get_or_create_tag(engine, "old")["id"]
        beach = get_or_create_tag(engine, "beach")["id"]
        assign_file_tag(engine, f1, old)

        r = client.post(
            "/api/files/bulk-tags",
            json={"file_ids": [f1, f2, "missing"], "add_tag_ids": [beach], "add_names": ["Fresh Tag"]},
        )
        assert r.status_code == 200
        assert r.json() == {"updated": 2, "skipped": 1}
        assert _tags_by_provider(engine, f1) == [
            ("Fresh Tag", "manual"), ("beach", "manual"), ("old", "manual"),
        ]
        assert _tags_by_provider(engine, f2) == [("Fresh Tag", "manual"), ("beach", "manual")]


def test_replace_ai_leaves_manual_tags(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        (f1,) = _setup(engine, tmp_path / "src", count=1)
        manual = get_or_create_tag(engine, "mine")["id"]
        ai = get_or_create_tag(engine, "robot", is_ai_vocabulary=True)["id"]
        assign_file_tag(engine, f1, manual)
        _add_ai_tag(engine, f1, ai)

        r = client.post("/api/files/bulk-tags", json={"file_ids": [f1], "add_names": ["new"], "remove": "ai"})
        assert r.status_code == 200
        assert _tags_by_provider(engine, f1) == [("mine", "manual"), ("new", "manual")]


def test_replace_manual_leaves_ai_and_both_clears_everything(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        (f1,) = _setup(engine, tmp_path / "src", count=1)
        manual = get_or_create_tag(engine, "mine")["id"]
        ai = get_or_create_tag(engine, "robot", is_ai_vocabulary=True)["id"]
        assign_file_tag(engine, f1, manual)
        _add_ai_tag(engine, f1, ai)

        client.post("/api/files/bulk-tags", json={"file_ids": [f1], "remove": "manual"})
        assert _tags_by_provider(engine, f1) == [("robot", "openrouter")]

        client.post("/api/files/bulk-tags", json={"file_ids": [f1], "remove": "both"})
        assert _tags_by_provider(engine, f1) == []


def test_rejects_empty_operation_and_unknown_tag(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        (f1,) = _setup(engine, tmp_path / "src", count=1)
        r = client.post("/api/files/bulk-tags", json={"file_ids": [f1]})
        assert r.status_code == 422
        r = client.post("/api/files/bulk-tags", json={"file_ids": [f1], "add_tag_ids": ["nope"]})
        assert r.status_code == 404
        r = client.post("/api/files/bulk-tags", json={"file_ids": []})
        assert r.status_code == 422


def test_user_defined_tags_have_their_own_add_and_replace(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        (f1,) = _setup(engine, tmp_path / "src", count=1)
        typed = get_or_create_tag(engine, "typed")["id"]
        old_mine = get_or_create_tag(engine, "old mine", is_user_defined=True)["id"]
        assign_file_tag(engine, f1, typed)
        assign_file_tag(engine, f1, old_mine)

        # Add: an existing user-defined tag by id plus a new name created in
        # that pool; nothing already there is touched.
        r = client.post(
            "/api/files/bulk-tags",
            json={"file_ids": [f1], "add_user_tag_ids": [old_mine], "add_user_names": ["Rewatch"]},
        )
        assert r.status_code == 200
        assert _tags_by_provider(engine, f1) == [("Rewatch", "manual"), ("old mine", "manual"), ("typed", "manual")]
        with engine.connect() as conn:
            assert conn.execute(text("SELECT is_user_defined FROM tag_catalog WHERE display_name = 'Rewatch'")).scalar() == 1

        # Replace the user-defined ones only: typed tags survive, even though
        # the replace-"manual" switch (`remove`) is off.
        r = client.post(
            "/api/files/bulk-tags",
            json={"file_ids": [f1], "remove_user_defined": True, "add_user_names": ["Fresh"]},
        )
        assert r.status_code == 200
        assert _tags_by_provider(engine, f1) == [("Fresh", "manual"), ("typed", "manual")]

        # Replacing typed ("manual") tags leaves the user-defined pool alone.
        client.post("/api/files/bulk-tags", json={"file_ids": [f1], "remove": "manual"})
        assert _tags_by_provider(engine, f1) == [("Fresh", "manual")]

        # Removing only the user-defined pool is a valid operation by itself.
        r = client.post("/api/files/bulk-tags", json={"file_ids": [f1], "remove_user_defined": True})
        assert r.status_code == 200
        assert _tags_by_provider(engine, f1) == []
