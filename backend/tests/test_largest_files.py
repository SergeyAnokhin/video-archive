"""`GET /api/largest-files`: the top-N videos and photos of the active source by
size, with a kind filter and totals over the whole match."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app.main import app

# (relative_path, size, is_video, is_image)
FILES = [
    ("a/small.mp4", 100, 1, 0),
    ("a/huge.mp4", 9_000, 1, 0),
    ("b/photo-big.jpg", 5_000, 0, 1),
    ("b/photo-small.JPG", 50, 0, 1),
    ("b/notes.txt", 99_999, 0, 0),
    ("tune-preview_clip.mp4", 7_000, 1, 0),
    ("b/tie-b.mp4", 300, 1, 0),
    ("b/tie-a.mp4", 300, 1, 0),
]


def _seed(engine, root):
    root.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    source_id, dir_id = str(uuid.uuid4()), str(uuid.uuid4())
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
                "VALUES (:id, :sid, '', 'Root', NULL, 0, :now, :now, :now)"
            ),
            {"id": dir_id, "sid": source_id, "now": now},
        )
        for rel, size, video, image in FILES:
            conn.execute(
                text(
                    "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                    "size_bytes, discovered_at, last_scanned_at, is_video_supported, is_image_supported, "
                    "has_preview_asset, width, height, video_codec, created_at, updated_at) "
                    "VALUES (:id, :sid, :did, :rel, :name, :ext, :size, :now, :now, :video, :image, 0, "
                    "1920, 1080, 'h264', :now, :now)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "sid": source_id,
                    "did": dir_id,
                    "rel": rel,
                    "name": rel.rsplit("/", 1)[-1],
                    "ext": rel.rsplit(".", 1)[-1],
                    "size": size,
                    "video": video,
                    "image": image,
                    "now": now,
                },
            )


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    return TestClient(app)


def _names(response):
    return [f["file_name"] for f in response.json()["files"]]


def test_all_kinds_sorted_by_size_descending(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        _seed(db_module.get_engine(), tmp_path / "source")
        res = client.get("/api/largest-files")

    assert res.status_code == 200
    body = res.json()
    # Unsupported files and temporary tune-preview clips are left out; equal sizes order by path.
    assert _names(res) == ["huge.mp4", "photo-big.jpg", "tie-a.mp4", "tie-b.mp4", "small.mp4", "photo-small.JPG"]
    assert body["total"] == 6
    assert body["total_size_bytes"] == 9_000 + 5_000 + 300 + 300 + 100 + 50
    first = body["files"][0]
    assert first["relative_path"] == "a/huge.mp4"
    assert (first["width"], first["height"], first["video_codec"]) == (1920, 1080, "h264")
    assert first["is_video_supported"] is True


def test_kind_filter(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        _seed(db_module.get_engine(), tmp_path / "source")
        videos = client.get("/api/largest-files", params={"kind": "video"})
        images = client.get("/api/largest-files", params={"kind": "image"})
        bad = client.get("/api/largest-files", params={"kind": "audio"})

    assert _names(videos) == ["huge.mp4", "tie-a.mp4", "tie-b.mp4", "small.mp4"]
    assert videos.json()["total_size_bytes"] == 9_700
    assert _names(images) == ["photo-big.jpg", "photo-small.JPG"]
    assert bad.status_code == 422


def test_limit_keeps_the_biggest_and_totals_of_the_whole_match(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        _seed(db_module.get_engine(), tmp_path / "source")
        top = client.get("/api/largest-files", params={"limit": 2})

    assert _names(top) == ["huge.mp4", "photo-big.jpg"]
    assert top.json()["total"] == 6
    assert top.json()["total_size_bytes"] == 14_750


def test_no_active_source_is_404(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        res = client.get("/api/largest-files")

    assert res.status_code == 404
