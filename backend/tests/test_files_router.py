"""`DELETE /api/files/{id}` and `POST /api/files/{id}/move` tests (new file
delete/move capability), plus the `is_variant`/`is_original` marker fields
added to file listing responses.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.media import preview_mp4_relative_path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _insert_directory(engine, source_id: str, relative_path: str, parent: str | None) -> str:
    dir_id = str(uuid.uuid4())
    now = _now()
    name = relative_path.rsplit("/", 1)[-1] if relative_path else "Root"
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO directories (id, source_id, relative_path, name, parent_relative_path, "
                "has_folder_preview, last_scanned_at, created_at, updated_at) "
                "VALUES (:id, :sid, :rel, :name, :parent, 0, :now, :now, :now)"
            ),
            {"id": dir_id, "sid": source_id, "rel": relative_path, "name": name, "parent": parent, "now": now},
        )
    return dir_id


def _insert_file(engine, source_id: str, dir_id: str, relative_path: str, file_name: str) -> str:
    file_id = str(uuid.uuid4())
    now = _now()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, converted_at, "
                "has_preview_asset, created_at, updated_at) "
                "VALUES (:id, :sid, :did, :rel, :name, 'mp4', 1, :now, :now, 1, NULL, 0, :now, :now)"
            ),
            {"id": file_id, "sid": source_id, "did": dir_id, "rel": relative_path, "name": file_name, "now": now},
        )
    return file_id


def _insert_file_with_kind(
    engine, source_id: str, dir_id: str, relative_path: str, file_name: str, *, is_video: int, is_image: int
) -> str:
    file_id = str(uuid.uuid4())
    now = _now()
    ext = file_name.rsplit(".", 1)[-1]
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, is_image_supported, "
                "converted_at, has_preview_asset, created_at, updated_at) "
                "VALUES (:id, :sid, :did, :rel, :name, :ext, 1, :now, :now, :is_video, :is_image, "
                "NULL, 0, :now, :now)"
            ),
            {
                "id": file_id,
                "sid": source_id,
                "did": dir_id,
                "rel": relative_path,
                "name": file_name,
                "ext": ext,
                "is_video": is_video,
                "is_image": is_image,
                "now": now,
            },
        )
    return file_id


def test_list_files_default_listing_includes_images_excludes_junk(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    video_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    image_id = _insert_file_with_kind(
        engine, source["id"], root_id, "photo.jpg", "photo.jpg", is_video=0, is_image=1
    )
    _insert_file_with_kind(engine, source["id"], root_id, "notes.txt", "notes.txt", is_video=0, is_image=0)

    with TestClient(app) as client:
        res = client.get("/api/files", params={"directory": ""})
        assert res.status_code == 200
        ids = {f["id"] for f in res.json()["files"]}
        assert ids == {video_id, image_id}

        res = client.get("/api/files", params={"directory": "", "video_only": "true"})
        assert res.status_code == 200
        assert {f["id"] for f in res.json()["files"]} == {video_id}


def test_delete_standalone_jpeg_does_not_touch_unrelated_jpg_sibling(engine, source):
    """A standalone `.jpeg` image's sibling-collage path (`with_suffix('.jpg')`)
    computes a *different*, unrelated file -- deleting it must not remove an
    unrelated same-stem `.jpg` neighbor (post-V1, edge case found while
    making images first-class library items)."""
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "photo.jpeg").write_bytes(b"jpeg-bytes")
    (source["root"] / "photo.jpg").write_bytes(b"unrelated-jpg-bytes")
    jpeg_id = _insert_file_with_kind(
        engine, source["id"], root_id, "photo.jpeg", "photo.jpeg", is_video=0, is_image=1
    )

    with TestClient(app) as client:
        res = client.delete(f"/api/files/{jpeg_id}")
        assert res.status_code == 200

    assert not (source["root"] / "photo.jpeg").exists()
    assert (source["root"] / "photo.jpg").exists()
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT id FROM files WHERE source_id = :sid AND relative_path = 'photo.jpg'"),
            {"sid": source["id"]},
        ).fetchone()
    # No DB row was ever inserted for the unrelated photo.jpg in this test,
    # so this just re-confirms the on-disk file above was left alone.
    assert row is None


def test_delete_file_moves_it_to_the_trash_and_drops_the_db_row(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    video_path = source["root"] / "clip.mp4"
    video_path.write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.delete(f"/api/files/{file_id}")
        assert res.status_code == 200
        assert res.json()["deleted"] is True
        trashed = list((source["root"] / ".video-archive" / "trash" / res.json()["trash_id"]).iterdir())
        assert [p.read_bytes() for p in trashed if p.name != "__meta.json"] == [b"data"]

        assert not video_path.exists()
        with engine.connect() as conn:
            row = conn.execute(text("SELECT id FROM files WHERE id = :id"), {"id": file_id}).fetchone()
        assert row is None

        assert client.get(f"/api/files/{file_id}").status_code == 404


def test_delete_file_also_removes_preview_assets(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    (source["root"] / "clip.jpg").write_bytes(b"jpg")
    previews_dir = source["root"] / ".video-archive" / "previews"
    previews_dir.mkdir(parents=True)
    for name in ("clip.mp4", "clip.gif"):
        (previews_dir / name).write_bytes(b"animation")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.delete(f"/api/files/{file_id}")
        assert res.status_code == 200

    assert not (source["root"] / "clip.jpg").exists()
    assert not any(previews_dir.glob("clip.*"))


def test_delete_file_not_found(engine, source):
    with TestClient(app) as client:
        res = client.delete(f"/api/files/{uuid.uuid4()}")
    assert res.status_code == 404


def test_media_info_not_found(engine, source):
    with TestClient(app) as client:
        res = client.get(f"/api/files/{uuid.uuid4()}/media-info")
    assert res.status_code == 404


def test_media_info_gracefully_nulls_when_unprobeable(engine, source, monkeypatch):
    # Not a real video (ffprobe will fail or be absent), so codec/resolution
    # fields should come back null rather than erroring.
    from app.routers import files as files_router

    monkeypatch.setattr(files_router.time, "sleep", lambda _seconds: None)
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"not actually a video")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.get(f"/api/files/{file_id}/media-info")
    assert res.status_code == 200
    body = res.json()
    assert body["width"] is None
    assert body["aspect_ratio"] is None
    assert body["conversion_profile"] is None
    assert body["probe_failed"] is True


def test_media_info_retries_once_after_transient_probe_failure(engine, source, monkeypatch):
    """User report: right after converting a file, the info panel showed
    size but not codec/resolution -- a freshly written file can briefly be
    unreadable by ffprobe (SMB server catch-up, antivirus scan). One bounded
    retry (`routers/files.py::get_file_media_info`, via
    `app.media_probe.probe_and_cache()`) should recover from a transient
    failure instead of giving up after a single attempt."""
    from app import media_probe
    from app.routers import files as files_router

    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    calls = {"count": 0}
    real_info = {
        "has_video_stream": True,
        "width": 640,
        "height": 480,
        "video_codec_name": "hevc",
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": 5.0,
        "bit_rate": 100000,
    }

    def fake_probe_media(path):
        calls["count"] += 1
        return None if calls["count"] == 1 else real_info

    monkeypatch.setattr(media_probe.conversion, "probe_media", fake_probe_media)
    monkeypatch.setattr(files_router.time, "sleep", lambda _seconds: None)

    with TestClient(app) as client:
        res = client.get(f"/api/files/{file_id}/media-info")
    assert res.status_code == 200
    body = res.json()
    assert calls["count"] == 2
    assert body["probe_failed"] is False
    assert body["width"] == 640
    assert body["video_codec"] == "hevc"


def test_media_info_includes_conversion_profile_used(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    profile_id = str(uuid.uuid4())
    now = _now()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO conversion_profiles (id, name, is_default, video_codec, container, "
                "max_dimension, crf, drop_audio, created_at, updated_at) "
                "VALUES (:id, 'My Profile', 0, 'h265', 'mp4', 1024, 28, 0, :now, :now)"
            ),
            {"id": profile_id, "now": now},
        )
        conn.execute(
            text("UPDATE files SET last_conversion_profile_id = :pid WHERE id = :id"),
            {"pid": profile_id, "id": file_id},
        )

    with TestClient(app) as client:
        res = client.get(f"/api/files/{file_id}/media-info")
    assert res.status_code == 200
    body = res.json()
    assert body["conversion_profile"]["id"] == profile_id
    assert body["conversion_profile"]["name"] == "My Profile"


def test_media_info_uses_cached_columns_without_probing(engine, source, monkeypatch):
    """Migration 37: once `width`/`height`/etc. and `media_probed_at` are
    populated (by a prior GET, or by the convert/preview jobs), the endpoint
    must serve the response straight from the DB row and never call
    `conversion.probe_media()` again."""
    from app import media_probe

    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE files SET width = 1920, height = 1080, video_codec = 'hevc', "
                "format_name = 'mov,mp4,m4a,3gp,3g2,mj2', bit_rate = 5000000, "
                "duration_seconds = 12.5, media_probed_at = :now WHERE id = :id"
            ),
            {"now": _now(), "id": file_id},
        )

    def fail_if_called(path):
        raise AssertionError("probe_media() should not be called on a cache hit")

    monkeypatch.setattr(media_probe.conversion, "probe_media", fail_if_called)

    with TestClient(app) as client:
        res = client.get(f"/api/files/{file_id}/media-info")
    assert res.status_code == 200
    body = res.json()
    assert body["width"] == 1920
    assert body["height"] == 1080
    assert body["aspect_ratio"] == "16:9"
    assert body["video_codec"] == "hevc"
    assert body["duration"] == 12.5
    assert body["probe_failed"] is False


def test_media_info_persists_probe_result_for_next_request(engine, source, monkeypatch):
    """A cache-miss request that succeeds should populate the cache columns,
    so a second request for the same file becomes a cache hit."""
    from app import media_probe

    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    calls = {"count": 0}
    real_info = {
        "has_video_stream": True,
        "width": 1280,
        "height": 720,
        "video_codec_name": "h264",
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": 3.0,
        "bit_rate": 200000,
    }

    def fake_probe_media(path):
        calls["count"] += 1
        return real_info

    monkeypatch.setattr(media_probe.conversion, "probe_media", fake_probe_media)

    with TestClient(app) as client:
        first = client.get(f"/api/files/{file_id}/media-info")
        assert first.status_code == 200
        assert calls["count"] == 1

        second = client.get(f"/api/files/{file_id}/media-info")
        assert second.status_code == 200
        assert calls["count"] == 1  # not called again -- served from cache
    assert second.json()["width"] == 1280


def _insert_profile(engine, name: str, video_codec: str, *, is_default: bool = False) -> str:
    profile_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO conversion_profiles (id, name, is_default, video_codec, container, "
                "max_dimension, crf, drop_audio, created_at, updated_at) "
                "VALUES (:id, :name, :is_default, :codec, 'mp4', 1024, 28, 0, :now, :now)"
            ),
            {"id": profile_id, "name": name, "is_default": int(is_default), "codec": video_codec, "now": _now()},
        )
    return profile_id


def _hevc_probe(path):
    return {
        "has_video_stream": True,
        "width": 1280,
        "height": 720,
        "video_codec_name": "hevc",
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": 3.0,
        "bit_rate": 100000,
    }


def _stale_cached_file(engine, source) -> str:
    """A file whose DB row still describes its pre-conversion state (big,
    h264, cached probe) while the bytes on disk are the smaller re-encode --
    the conversion's own `files` update never landed."""
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"small")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE files SET size_bytes = 999999, width = 1920, height = 1080, video_codec = 'h264', "
                "format_name = 'mov,mp4,m4a,3gp,3g2,mj2', bit_rate = 9000000, duration_seconds = 3.0, "
                "media_probed_at = :now WHERE id = :id"
            ),
            {"now": _now(), "id": file_id},
        )
    return file_id


def test_refresh_rereads_disk_and_infers_conversion(engine, source, monkeypatch):
    from app import media_probe

    file_id = _stale_cached_file(engine, source)
    _insert_profile(engine, "H264", "h264")
    hevc_id = _insert_profile(engine, "HEVC", "h265", is_default=True)
    monkeypatch.setattr(media_probe.conversion, "probe_media", _hevc_probe)

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/refresh")
        assert res.status_code == 200
        body = res.json()
        assert body["file"]["size_bytes"] == len(b"small")
        assert body["file"]["converted_at"] is not None
        assert body["media_info"]["video_codec"] == "hevc"
        assert body["media_info"]["width"] == 1280
        assert body["media_info"]["conversion_profile"]["id"] == hevc_id

        # The fresh probe is cached for the regular cache-first endpoint too.
        cached = client.get(f"/api/files/{file_id}/media-info").json()
    assert cached["video_codec"] == "hevc"


def test_refresh_does_not_mark_converted_without_matching_profile(engine, source, monkeypatch):
    from app import media_probe

    file_id = _stale_cached_file(engine, source)
    _insert_profile(engine, "H264", "h264", is_default=True)
    monkeypatch.setattr(media_probe.conversion, "probe_media", _hevc_probe)

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/refresh")
    assert res.status_code == 200
    body = res.json()
    assert body["file"]["size_bytes"] == len(b"small")
    assert body["file"]["converted_at"] is None
    assert body["media_info"]["video_codec"] == "hevc"
    assert body["media_info"]["conversion_profile"] is None


def test_refresh_does_not_mark_converted_when_file_did_not_shrink(engine, source, monkeypatch):
    """An untouched original that merely happens to be in a profile's codec
    must not be flagged as converted."""
    from app import media_probe

    file_id = _stale_cached_file(engine, source)
    with engine.begin() as conn:
        conn.execute(text("UPDATE files SET size_bytes = :size WHERE id = :id"), {"size": len(b"small"), "id": file_id})
    _insert_profile(engine, "HEVC", "h265", is_default=True)
    monkeypatch.setattr(media_probe.conversion, "probe_media", _hevc_probe)

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/refresh")
    assert res.status_code == 200
    assert res.json()["file"]["converted_at"] is None


def test_refresh_reports_file_missing_on_source(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    file_id = _insert_file(engine, source["id"], root_id, "gone.mp4", "gone.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/refresh")
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "file_missing_on_source"


def test_move_file_updates_path_and_directory(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/move", json={"target_directory": "dest"})
        assert res.status_code == 200
        body = res.json()
        assert body["relative_path"] == "dest/clip.mp4"
        assert body["directory_path"] == "dest"

        assert not (source["root"] / "clip.mp4").exists()
        assert (source["root"] / "dest" / "clip.mp4").exists()

        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT relative_path, directory_id FROM files WHERE id = :id"), {"id": file_id}
            ).fetchone()
        assert row.relative_path == "dest/clip.mp4"
        assert row.directory_id == dest_id


@pytest.mark.parametrize("extension", ["mp4", "gif"])
def test_move_file_also_moves_preview_assets(engine, source, extension):
    root_id = _insert_directory(engine, source["id"], "", None)
    _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"data")
    (source["root"] / "clip.jpg").write_bytes(b"jpg")
    previews_dir = source["root"] / ".video-archive" / "previews"
    previews_dir.mkdir(parents=True)
    (previews_dir / f"clip.{extension}").write_bytes(b"animation")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/move", json={"target_directory": "dest"})
        assert res.status_code == 200

    assert (source["root"] / "dest" / "clip.jpg").exists()
    assert (previews_dir / "dest" / f"clip.{extension}").exists()


def test_move_file_rejects_destination_collision(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"data")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"existing")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    _insert_file(engine, source["id"], dest_id, "dest/clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/move", json={"target_directory": "dest"})
    assert res.status_code == 409


def test_move_collision_reports_the_existing_file(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"data")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"existing")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    existing_id = _insert_file(engine, source["id"], dest_id, "dest/clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/move", json={"target_directory": "dest"})
    assert res.status_code == 409
    error = res.json()["detail"]["error"]
    assert error["code"] == "destination_collision"
    assert error["existing_file_id"] == existing_id
    assert error["existing_size_bytes"] == len(b"existing")
    assert (source["root"] / "clip.mp4").exists()  # nothing was touched


def test_move_collision_with_unscanned_file_on_disk_is_not_overwritten(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"data")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"not in the library")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/move", json={"target_directory": "dest"})
    assert res.status_code == 409
    assert res.json()["detail"]["error"]["existing_file_id"] is None
    assert (source["root"] / "dest" / "clip.mp4").read_bytes() == b"not in the library"


def test_move_collision_replace_swaps_in_the_moved_file(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"new")
    (source["root"] / "clip.jpg").write_bytes(b"new-jpg")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"old")
    (source["root"] / "dest" / "clip.jpg").write_bytes(b"old-jpg")
    previews_dir = source["root"] / ".video-archive" / "previews"
    (previews_dir / "dest").mkdir(parents=True)
    (previews_dir / "dest" / "clip.gif").write_bytes(b"old-gif")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    existing_id = _insert_file(engine, source["id"], dest_id, "dest/clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "replace"}
        )
    assert res.status_code == 200
    assert res.json()["id"] == file_id
    assert res.json()["source_discarded"] is False

    assert (source["root"] / "dest" / "clip.mp4").read_bytes() == b"new"
    assert (source["root"] / "dest" / "clip.jpg").read_bytes() == b"new-jpg"
    assert not (source["root"] / "clip.mp4").exists()
    assert not (previews_dir / "dest" / "clip.gif").exists()  # the replaced file's stale GIF
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM files WHERE id = :id"), {"id": existing_id}).scalar() == 0
        row = conn.execute(
            text("SELECT relative_path, directory_id FROM files WHERE id = :id"), {"id": file_id}
        ).fetchone()
    assert (row.relative_path, row.directory_id) == ("dest/clip.mp4", dest_id)


def test_move_collision_replace_overwrites_an_unscanned_file(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"new")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"old")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "replace"}
        )
    assert res.status_code == 200
    assert (source["root"] / "dest" / "clip.mp4").read_bytes() == b"new"


def test_move_collision_keep_existing_discards_the_moved_file(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"new")
    (source["root"] / "clip.jpg").write_bytes(b"new-jpg")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"old")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    existing_id = _insert_file(engine, source["id"], dest_id, "dest/clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "keep_existing"}
        )
    assert res.status_code == 200
    assert res.json()["source_discarded"] is True
    assert res.json()["id"] == existing_id

    assert not (source["root"] / "clip.mp4").exists()
    assert not (source["root"] / "clip.jpg").exists()
    assert (source["root"] / "dest" / "clip.mp4").read_bytes() == b"old"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM files WHERE id = :id"), {"id": file_id}).scalar() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM files WHERE id = :id"), {"id": existing_id}).scalar() == 1


def test_move_collision_keep_both_adds_an_index_and_keeps_the_assets(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"new")
    (source["root"] / "clip.jpg").write_bytes(b"new-jpg")
    (source["root"] / "dest" / "clip.mp4").write_bytes(b"old")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    existing_id = _insert_file(engine, source["id"], dest_id, "dest/clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "keep_both"}
        )
    assert res.status_code == 200
    body = res.json()
    assert (body["id"], body["source_discarded"]) == (file_id, False)
    assert (body["file_name"], body["relative_path"]) == ("clip_1.mp4", "dest/clip_1.mp4")

    assert (source["root"] / "dest" / "clip.mp4").read_bytes() == b"old"
    assert (source["root"] / "dest" / "clip_1.mp4").read_bytes() == b"new"
    assert (source["root"] / "dest" / "clip_1.jpg").read_bytes() == b"new-jpg"
    assert not (source["root"] / "clip.mp4").exists()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM files WHERE id = :id"), {"id": existing_id}).scalar() == 1
        row = conn.execute(text("SELECT file_name FROM files WHERE id = :id"), {"id": file_id}).fetchone()
    assert row.file_name == "clip_1.mp4"


def test_move_collision_keep_both_continues_an_existing_index(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    dest_id = _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip_1.jpg").write_bytes(b"new")
    (source["root"] / "dest" / "clip_1.jpg").write_bytes(b"old")
    (source["root"] / "dest" / "clip_3.jpg").write_bytes(b"unscanned")  # on disk only
    file_id = _insert_file(engine, source["id"], root_id, "clip_1.jpg", "clip_1.jpg")
    _insert_file(engine, source["id"], dest_id, "dest/clip_1.jpg", "clip_1.jpg")
    _insert_file(engine, source["id"], dest_id, "dest/clip_2.jpg", "clip_2.jpg")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "keep_both"}
        )
    assert res.status_code == 200
    assert res.json()["file_name"] == "clip_4.jpg"
    assert (source["root"] / "dest" / "clip_4.jpg").read_bytes() == b"new"
    assert (source["root"] / "dest" / "clip_3.jpg").read_bytes() == b"unscanned"


def test_move_collision_keep_both_does_not_mistake_a_camera_number_for_an_index(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "IMG_0123.jpg").write_bytes(b"new")
    (source["root"] / "dest" / "IMG_0123.jpg").write_bytes(b"old")
    file_id = _insert_file(engine, source["id"], root_id, "IMG_0123.jpg", "IMG_0123.jpg")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "keep_both"}
        )
    assert res.json()["file_name"] == "IMG_0123_1.jpg"


def test_move_with_on_conflict_but_no_conflict_just_moves(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    _insert_directory(engine, source["id"], "dest", "")
    (source["root"] / "dest").mkdir()
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(
            f"/api/files/{file_id}/move", json={"target_directory": "dest", "on_conflict": "keep_existing"}
        )
    assert res.status_code == 200
    assert res.json()["source_discarded"] is False
    assert (source["root"] / "dest" / "clip.mp4").exists()


def test_move_file_rejects_unknown_directory(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    file_id = _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")

    with TestClient(app) as client:
        res = client.post(f"/api/files/{file_id}/move", json={"target_directory": "nope"})
    assert res.status_code == 404


def test_variant_preview_falls_back_to_original_asset(engine, source):
    # A variant-sweep output never gets its own preview generated
    # (Specification §8.3), so it must reuse the original's `.jpg`/`.mp4`
    # instead of showing a broken thumbnail.
    root_id = _insert_directory(engine, source["id"], "", None)
    (source["root"] / "clip.mp4").write_bytes(b"data")
    collage_path = source["root"] / "clip.jpg"
    collage_path.write_bytes(b"jpg-bytes")
    animated_path = source["root"] / preview_mp4_relative_path("clip.mp4")
    animated_path.parent.mkdir(parents=True, exist_ok=True)
    animated_path.write_bytes(b"mp4-bytes")
    _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    variant_id = _insert_file(engine, source["id"], root_id, "clip.variant-crf28.mp4", "clip.variant-crf28.mp4")
    with engine.begin() as conn:
        conn.execute(text("UPDATE files SET has_preview_asset = 1 WHERE id = :id"), {"id": variant_id})

    with TestClient(app) as client:
        meta = client.get(f"/api/files/{variant_id}/preview")
        assert meta.status_code == 200
        assert meta.json()["has_preview_asset"] is True

        jpg = client.get(f"/api/files/{variant_id}/preview.jpg")
        assert jpg.status_code == 200
        assert jpg.content == b"jpg-bytes"

        animated = client.get(f"/api/files/{variant_id}/preview.mp4")
        assert animated.status_code == 200
        assert animated.content == b"mp4-bytes"


def _insert_tag_assignment(engine, file_id: str, tag_key: str) -> None:
    now = _now()
    with engine.begin() as conn:
        row = conn.execute(text("SELECT id FROM tag_catalog WHERE tag_key = :key"), {"key": tag_key}).fetchone()
        tag_id = row.id if row else str(uuid.uuid4())
        if row is None:
            conn.execute(
                text(
                    "INSERT INTO tag_catalog (id, tag_key, display_name, is_active, sort_order, created_at, updated_at) "
                    "VALUES (:id, :key, :key, 1, 0, :now, :now)"
                ),
                {"id": tag_id, "key": tag_key, "now": now},
            )
        conn.execute(
            text(
                "INSERT INTO file_tags (id, file_id, tag_id, score, provider_name, model_name, assigned_at) "
                "VALUES (:id, :fid, :tid, 90, 'manual', NULL, :now)"
            ),
            {"id": str(uuid.uuid4()), "fid": file_id, "tid": tag_id, "now": now},
        )


def test_list_files_tag_search_matches_tag_key_substring(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    garden_id = _insert_file(engine, source["id"], root_id, "a.mp4", "a.mp4")
    party_id = _insert_file(engine, source["id"], root_id, "b.mp4", "b.mp4")
    _insert_file(engine, source["id"], root_id, "c.mp4", "c.mp4")
    _insert_tag_assignment(engine, garden_id, "gardening")
    _insert_tag_assignment(engine, party_id, "party")

    with TestClient(app) as client:
        res = client.get("/api/files", params={"tag_search": "garden"})
        assert res.status_code == 200
        assert [f["id"] for f in res.json()["files"]] == [garden_id]

        # substring, not prefix: "arden" still matches "gardening"
        res = client.get("/api/files", params={"tag_search": "arden"})
        assert [f["id"] for f in res.json()["files"]] == [garden_id]

        res = client.get("/api/files", params={"tag_search": "nothing"})
        assert res.json()["files"] == []


def test_list_files_search_ignores_letter_case_in_any_alphabet(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    trip_id = _insert_file(engine, source["id"], root_id, "Отпуск_2019.mp4", "Отпуск_2019.mp4")
    _insert_file(engine, source["id"], root_id, "Дача.mp4", "Дача.mp4")
    beach_id = _insert_file(engine, source["id"], root_id, "Beach.mp4", "Beach.mp4")

    with TestClient(app) as client:
        def search(value):
            return [f["id"] for f in client.get("/api/files", params={"search": value}).json()["files"]]

        assert search("отпуск") == search("ОТПУСК") == [trip_id]
        assert search("beach") == [beach_id]
        # Plain text, not a pattern: "_" is not "any character".
        assert search("Отпуск_") == [trip_id]
        assert search("Дач_") == []


def test_file_listing_flags_variant_and_original_markers(engine, source):
    root_id = _insert_directory(engine, source["id"], "", None)
    _insert_file(engine, source["id"], root_id, "clip.mp4", "clip.mp4")
    _insert_file(engine, source["id"], root_id, "clip.variant-crf28.mp4", "clip.variant-crf28.mp4")
    _insert_file(engine, source["id"], root_id, "clip.original.mp4", "clip.original.mp4")

    with TestClient(app) as client:
        res = client.get("/api/files", params={"directory": ""})
        assert res.status_code == 200
        by_name = {f["file_name"]: f for f in res.json()["files"]}

    assert by_name["clip.mp4"]["is_variant"] is False
    assert by_name["clip.mp4"]["is_original"] is False
    assert by_name["clip.variant-crf28.mp4"]["is_variant"] is True
    assert by_name["clip.original.mp4"]["is_original"] is True
