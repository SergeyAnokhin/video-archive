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
    # A test-mode conversion: the preserved original and its small converted copy.
    ("c/trip.original.mkv", 4_000, 1, 0),
    ("c/trip.mp4", 40, 1, 0),
    ("c/trip.other.mp4", 30, 1, 0),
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
    assert _names(res) == ["huge.mp4", "photo-big.jpg", "trip.original.mkv", "tie-a.mp4", "tie-b.mp4", "small.mp4", "photo-small.JPG", "trip.mp4", "trip.other.mp4"]
    assert body["total"] == 9
    assert body["total_size_bytes"] == 9_000 + 5_000 + 4_000 + 300 + 300 + 100 + 50 + 40 + 30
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

    assert _names(videos) == ["huge.mp4", "trip.original.mkv", "tie-a.mp4", "tie-b.mp4", "small.mp4", "trip.mp4", "trip.other.mp4"]
    assert videos.json()["total_size_bytes"] == 13_770
    assert _names(images) == ["photo-big.jpg", "photo-small.JPG"]
    assert bad.status_code == 422


def test_limit_keeps_the_biggest_and_totals_of_the_whole_match(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        _seed(db_module.get_engine(), tmp_path / "source")
        top = client.get("/api/largest-files", params={"limit": 2})

    assert _names(top) == ["huge.mp4", "photo-big.jpg"]
    assert top.json()["total"] == 9
    assert top.json()["kept"] == []


def test_no_active_source_is_404(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        res = client.get("/api/largest-files")

    assert res.status_code == 404


def _ids(client, **params):
    files = client.get("/api/largest-files", params={"limit": 1000}).json()["files"]
    return {f["file_name"]: f["id"] for f in files}


def test_kept_files_come_back_with_their_partner_even_below_the_top(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        _seed(db_module.get_engine(), tmp_path / "source")
        ids = _ids(client)
        # Top 1 is just huge.mp4; ask to keep the preserved original and a plain file.
        res = client.get(
            "/api/largest-files",
            params={"limit": 1, "keep": f"{ids['trip.original.mkv']},{ids['small.mp4']},nonexistent"},
        )

    body = res.json()
    assert _names(res) == ["huge.mp4"]
    kept = {group["head"]: [f["file_name"] for f in group["files"]] for group in body["kept"]}
    # The original brings its converted copy (not the unrelated "trip.other.mp4"); a plain file stands alone.
    assert kept[ids["trip.original.mkv"]] == ["trip.original.mkv", "trip.mp4"]
    assert kept[ids["small.mp4"]] == ["small.mp4"]
    assert len(kept) == 2
    original = body["kept"][0]["files"][0]
    assert original["is_original"] is True and body["kept"][0]["files"][1]["is_original"] is False


def test_kept_converted_file_brings_back_its_original_and_respects_the_kind_filter(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        _seed(db_module.get_engine(), tmp_path / "source")
        ids = _ids(client)
        converted = client.get("/api/largest-files", params={"limit": 1, "keep": ids["trip.mp4"]}).json()
        wrong_kind = client.get(
            "/api/largest-files", params={"kind": "image", "limit": 1, "keep": ids["trip.mp4"]}
        ).json()

    assert [f["file_name"] for f in converted["kept"][0]["files"]] == ["trip.mp4", "trip.original.mkv"]
    assert wrong_kind["kept"] == []
