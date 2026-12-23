"""HTTP-layer tests for preview layout presets, preview settings, and the
`preview-directory`/`preview-file` job triggers, plus the image-serving
endpoints. Deliberately avoids letting an actual preview job run through the
worker here (that's covered against real ffmpeg in test_preview.py); this
file only checks request validation, job creation, and image serving.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app.main import app
from app.media import (
    folder_gif_relative_path,
    folder_mp4_relative_path,
    preview_gif_relative_path,
    preview_mp4_relative_path,
)


def _insert_source_and_folder(engine, root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "clip_0.mp4").write_bytes(b"0")

    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, root_path, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test', 'local', :root, 1, :now, :now)"
            ),
            {"id": source_id, "root": str(root), "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO directories (id, source_id, relative_path, name, parent_relative_path, "
                "has_folder_preview, last_scanned_at, created_at, updated_at) "
                "VALUES (:id, :sid, '', 'Test', NULL, 0, :now, :now, :now)"
            ),
            {"id": str(uuid.uuid4()), "sid": source_id, "now": now},
        )
        file_id = str(uuid.uuid4())
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, created_at, updated_at) "
                "SELECT :fid, :sid, d.id, 'clip_0.mp4', 'clip_0.mp4', 'mp4', 1, :now, :now, 1, :now, :now "
                "FROM directories d WHERE d.source_id = :sid AND d.relative_path = ''"
            ),
            {"fid": file_id, "sid": source_id, "now": now},
        )
    return source_id, file_id


def test_preview_layout_preset_crud_over_http(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        r = client.get("/api/preview-layouts")
        assert r.status_code == 200
        presets = r.json()["presets"]
        assert len(presets) == 5
        builtin = next(p for p in presets if p["is_builtin"])

        r = client.put(
            f"/api/preview-layouts/{builtin['id']}",
            json={**builtin, "name": "Renamed"},
        )
        assert r.status_code == 409

        r = client.delete(f"/api/preview-layouts/{builtin['id']}")
        assert r.status_code == 409

        r = client.post(
            "/api/preview-layouts",
            json={
                "name": "Mine",
                "grid_rows": 3,
                "grid_cols": 3,
                "layout_definition": [{"row": 0, "col": 0, "span": 2}],
            },
        )
        assert r.status_code == 200
        preset = r.json()
        assert preset["is_builtin"] is False
        assert (preset["canvas_width"], preset["canvas_height"]) == (4000, 1848)
        assert all((p["canvas_width"], p["canvas_height"]) == (4000, 1848) for p in presets)

        r = client.put(f"/api/preview-layouts/{preset['id']}", json={**preset, "canvas_width": 1848, "canvas_height": 4000})
        assert r.status_code == 200
        assert (r.json()["canvas_width"], r.json()["canvas_height"]) == (1848, 4000)

        r = client.put(f"/api/preview-layouts/{preset['id']}", json={**preset, "canvas_width": 100})
        assert r.status_code == 422

        r = client.post(
            "/api/preview-layouts",
            json={
                "name": "Bad",
                "grid_rows": 3,
                "grid_cols": 3,
                "layout_definition": [{"row": 2, "col": 2, "span": 3}],
            },
        )
        assert r.status_code == 400
        assert r.json()["detail"]["error"]["code"] == "invalid_layout"

        r = client.delete(f"/api/preview-layouts/{preset['id']}")
        assert r.status_code == 200

        r = client.delete(f"/api/preview-layouts/{preset['id']}")
        assert r.status_code == 404


def test_preview_layout_live_preview_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        r = client.post(
            "/api/preview-layouts/preview",
            json={"grid_rows": 4, "grid_cols": 4, "layout_definition": [{"row": 0, "col": 0, "span": 2}]},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["frame_count"] == 13
        assert len(body["tiles"]) == 13


def test_preview_settings_get_and_put(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        r = client.get("/api/preview-settings")
        assert r.status_code == 200
        assert r.json()["folder_preview_frame_count"] == 4
        assert r.json()["gif_max_width"] == 640
        assert r.json()["frame_seek_mode"] == "keyframe"

        r = client.put(
            "/api/preview-settings",
            json={"folder_preview_frame_count": 6, "gif_max_width": 320,
                  "frame_seek_mode": "accurate"},
        )
        assert r.status_code == 200
        assert r.json()["folder_preview_frame_count"] == 6
        assert r.json()["gif_max_width"] == 320
        assert r.json()["frame_seek_mode"] == "accurate"

        assert "aspect_ratio" not in r.json()

        r = client.put("/api/preview-settings", json={"frame_seek_mode": "bogus"})
        assert r.status_code == 422

        assert client.get("/api/preview-settings").json()["collage_timestamp_size"] == 28
        r = client.put("/api/preview-settings", json={"collage_timestamp_size": 40})
        assert r.status_code == 200 and r.json()["collage_timestamp_size"] == 40
        assert client.put("/api/preview-settings", json={"collage_timestamp_size": -1}).status_code == 422
        assert client.put("/api/preview-settings", json={"collage_timestamp_size": 9999}).status_code == 422


def test_preview_directory_requires_valid_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        engine = db_module.get_engine()
        _insert_source_and_folder(engine, tmp_path / "source")

        r = client.post("/api/jobs/preview-directory", json={"path": "does-not-exist"})
        assert r.status_code == 404
        assert r.json()["detail"]["error"]["code"] == "directory_not_found"

        r = client.post("/api/jobs/preview-directory", json={"path": "", "layout_preset_id": "missing"})
        assert r.status_code == 404
        assert r.json()["detail"]["error"]["code"] == "preview_layout_preset_not_found"

        r = client.post("/api/jobs/preview-directory", json={"path": ""})
        assert r.status_code == 200
        job = r.json()
        assert job["job_type"] == "preview"
        assert job["status"] == "queued"


def test_preview_file_requires_valid_file(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        r = client.post("/api/jobs/preview-file", json={"file_id": "missing"})
        assert r.status_code == 404
        assert r.json()["detail"]["error"]["code"] == "file_not_found"

        r = client.post("/api/jobs/preview-file", json={"file_id": file_id})
        assert r.status_code == 200
        job = r.json()
        assert job["job_type"] == "preview"
        assert job["scope_type"] == "file"


def test_file_preview_image_serving(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        engine = db_module.get_engine()
        source_root = tmp_path / "source"
        _source_id, file_id = _insert_source_and_folder(engine, source_root)

        r = client.get(f"/api/files/{file_id}/preview.jpg")
        assert r.status_code == 404

        collage_path = source_root / "clip_0.jpg"
        collage_path.write_bytes(b"\xff\xd8\xff\xd9")
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE files SET has_preview_asset = 1, preview_generated_at = 'gen-1' WHERE id = :id"),
                {"id": file_id},
            )

        r = client.get(f"/api/files/{file_id}/preview.jpg")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        # Regenerated in place under the same URL -- must not be served stale.
        assert r.headers["cache-control"] == "no-cache"
        # A versioned URL's bytes never change, so the browser may keep them.
        r = client.get(f"/api/files/{file_id}/preview.jpg", params={"v": "gen-1"})
        assert r.headers["cache-control"] == "private, max-age=31536000, immutable"

        # The listing exposes the generation timestamp the frontend uses as
        # the preview URL's cache-busting version.
        r = client.get("/api/directories/children", params={"path": ""})
        assert [f["preview_generated_at"] for f in r.json()["files"]] == ["gen-1"]

        r = client.get(f"/api/files/{file_id}/preview")
        assert r.status_code == 200
        assert r.json()["has_preview_asset"] is True


FORMATS = {"mp4": "video/mp4", "gif": "image/gif"}


@pytest.mark.parametrize("extension", FORMATS)
def test_file_animated_preview_serving(tmp_path, monkeypatch, extension):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        engine = db_module.get_engine()
        source_root = tmp_path / "source"
        _source_id, file_id = _insert_source_and_folder(engine, source_root)

        r = client.get(f"/api/files/{file_id}/preview.{extension}")
        assert r.status_code == 404

        path_for = {"mp4": preview_mp4_relative_path, "gif": preview_gif_relative_path}[extension]
        animated = source_root / path_for("clip_0.mp4")
        animated.parent.mkdir(parents=True, exist_ok=True)
        animated.write_bytes(b"0123456789")

        r = client.get(f"/api/files/{file_id}/preview.{extension}")
        assert r.status_code == 200
        assert r.headers["content-type"] == FORMATS[extension]
        assert r.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("extension", FORMATS)
def test_directory_preview_serving(tmp_path, monkeypatch, extension):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        engine = db_module.get_engine()
        source_root = tmp_path / "source"
        _source_id, _file_id = _insert_source_and_folder(engine, source_root)

        r = client.get(f"/api/directories/preview.{extension}", params={"path": ""})
        assert r.status_code == 404

        path_for = {"mp4": folder_mp4_relative_path, "gif": folder_gif_relative_path}[extension]
        animated = source_root / path_for("")
        animated.parent.mkdir(parents=True, exist_ok=True)
        animated.write_bytes(b"0123456789")
        r = client.get(f"/api/directories/preview.{extension}", params={"path": ""})
        assert r.status_code == 200
        assert r.headers["content-type"] == FORMATS[extension]
        assert r.headers["cache-control"] == "no-cache"


def test_animated_preview_answers_range_requests(tmp_path, monkeypatch):
    """`<video>` asks for ranges; Safari refuses to play without them."""
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)

    with TestClient(app) as client:
        source_root = tmp_path / "source"
        _source_id, file_id = _insert_source_and_folder(db_module.get_engine(), source_root)
        animated = source_root / preview_mp4_relative_path("clip_0.mp4")
        animated.parent.mkdir(parents=True, exist_ok=True)
        animated.write_bytes(b"0123456789")

        def ask(value):
            return client.get(f"/api/files/{file_id}/preview.mp4", headers={"Range": value})

        for value, body, content_range in (
            ("bytes=0-1", b"01", "bytes 0-1/10"),
            ("bytes=0-", b"0123456789", "bytes 0-9/10"),
            ("bytes=7-99", b"789", "bytes 7-9/10"),
        ):
            r = ask(value)
            assert (r.status_code, r.content, r.headers["content-range"]) == (206, body, content_range)
            assert r.headers["etag"]
        assert ask("bytes=50-").status_code == 200


def _insert_image_file(engine, root, name="pic.png"):
    from PIL import Image

    root.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (1200, 800), (255, 0, 0, 128)).save(root / name)
    source_id, _ = _insert_source_and_folder(engine, root)
    file_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, is_image_supported, created_at, updated_at) "
                "SELECT :fid, :sid, d.id, :name, :name, 'png', 1, :now, :now, 0, 1, :now, :now "
                "FROM directories d WHERE d.source_id = :sid AND d.relative_path = ''"
            ),
            {"fid": file_id, "sid": source_id, "name": name, "now": now},
        )
    return file_id


def test_image_thumbnail_is_small_jpeg_and_cached(tmp_path, monkeypatch):
    import io

    from PIL import Image

    from app import config, preview_cache

    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    monkeypatch.setattr(config, "PREVIEW_CACHE_DIR", tmp_path / "pcache")

    with TestClient(app) as client:
        file_id = _insert_image_file(db_module.get_engine(), tmp_path / "root")

        r = client.get(f"/api/files/{file_id}/thumb.jpg?v=1")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert "immutable" in r.headers["cache-control"]
        assert max(Image.open(io.BytesIO(r.content)).size) == 480
        assert preview_cache.stats()["entries"] == 1

        # Second request is a cache hit even if the original is gone.
        (tmp_path / "root" / "pic.png").unlink()
        assert client.get(f"/api/files/{file_id}/thumb.jpg?v=1").content == r.content



def test_image_thumbnail_undecodable_file_is_422(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    monkeypatch.setattr(config, "PREVIEW_CACHE_DIR", tmp_path / "pcache")

    with TestClient(app) as client:
        file_id = _insert_image_file(db_module.get_engine(), tmp_path / "root")
        (tmp_path / "root" / "pic.png").write_bytes(b"not an image")
        assert client.get(f"/api/files/{file_id}/thumb.jpg?v=2").status_code == 422
