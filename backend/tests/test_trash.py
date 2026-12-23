"""The source's own trash (`app/trash.py`): move in, list, restore, delete."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import tags as tags_service
from app import trash
from app.file_ops import FileOperationError
from app.scan import scan_source

from .conftest import make_image


def _file_id(engine, rel: str) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT id FROM files WHERE relative_path = :p"), {"p": rel}).fetchone().id


def _seed(engine, source) -> str:
    make_image(source["root"] / "clips" / "a.jpg", color=(10, 20, 30))
    scan_source(engine, source["id"], source["root"])
    return _file_id(engine, "clips/a.jpg")


def test_trash_moves_file_and_drops_rows(engine, source):
    file_id = _seed(engine, source)
    tag = tags_service.create_tag(engine, {"display_name": "Beach"})
    tags_service.assign_file_tag(engine, file_id, tag["id"])
    (source["root"] / "clips" / "a.jpg.bak").write_bytes(b"x")  # unrelated sibling stays

    entry = trash.trash_file(engine, file_id)

    assert not (source["root"] / "clips" / "a.jpg").exists()
    assert (source["root"] / "clips" / "a.jpg.bak").exists()
    trashed = list((source["root"] / ".video-archive" / "trash").glob("*/a.jpg"))
    assert len(trashed) == 1
    assert entry["original_relative_path"] == "clips/a.jpg"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1 FROM files WHERE id = :id"), {"id": file_id}).fetchone() is None
        assert conn.execute(text("SELECT 1 FROM file_tags WHERE file_id = :id"), {"id": file_id}).fetchone() is None
    assert [item["id"] for item in trash.list_trashed(engine)] == [entry["id"]]


def test_trash_unknown_file_is_not_found(engine, source):
    with pytest.raises(FileOperationError) as err:
        trash.trash_file(engine, "nope")
    assert err.value.code == "file_not_found"


def test_trashed_files_are_not_scanned_back_in(engine, source):
    file_id = _seed(engine, source)
    trash.trash_file(engine, file_id)
    scan_source(engine, source["id"], source["root"])
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) AS n FROM files")).fetchone().n == 0


def test_same_name_twice_does_not_collide_in_trash(engine, source):
    first = _seed(engine, source)
    trash.trash_file(engine, first)
    make_image(source["root"] / "clips" / "a.jpg", color=(200, 0, 0))
    scan_source(engine, source["id"], source["root"])
    trash.trash_file(engine, _file_id(engine, "clips/a.jpg"))
    assert len(trash.list_trashed(engine)) == 2


def test_restore_puts_file_back_and_registers_it(engine, source):
    file_id = _seed(engine, source)
    entry = trash.trash_file(engine, file_id)

    result = trash.restore_file(engine, entry["id"])

    assert result["relative_path"] == "clips/a.jpg"
    assert (source["root"] / "clips" / "a.jpg").exists()
    assert trash.list_trashed(engine) == []
    assert not list((source["root"] / ".video-archive" / "trash").glob("*"))  # leftover folder removed
    _file_id(engine, "clips/a.jpg")  # the library row is back


def test_restore_recreates_a_removed_folder(engine, source):
    file_id = _seed(engine, source)
    entry = trash.trash_file(engine, file_id)
    (source["root"] / "clips").rmdir()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM directories WHERE relative_path = 'clips'"))

    trash.restore_file(engine, entry["id"])

    assert (source["root"] / "clips" / "a.jpg").exists()
    _file_id(engine, "clips/a.jpg")


def test_restore_refuses_to_overwrite(engine, source):
    file_id = _seed(engine, source)
    entry = trash.trash_file(engine, file_id)
    make_image(source["root"] / "clips" / "a.jpg", color=(1, 2, 3))

    with pytest.raises(FileOperationError) as err:
        trash.restore_file(engine, entry["id"])

    assert err.value.code == "destination_collision"
    assert len(trash.list_trashed(engine)) == 1  # still in the trash


def test_purge_one_and_all(engine, source):
    first = trash.trash_file(engine, _seed(engine, source))
    make_image(source["root"] / "clips" / "b.jpg", color=(9, 9, 9))
    scan_source(engine, source["id"], source["root"])
    trash.trash_file(engine, _file_id(engine, "clips/b.jpg"))

    assert trash.purge(engine, first["id"]) == 1
    assert len(trash.list_trashed(engine)) == 1
    assert trash.purge(engine) == 1
    assert trash.list_trashed(engine) == []
    assert not list((source["root"] / ".video-archive" / "trash").rglob("*.jpg"))

    with pytest.raises(FileOperationError) as err:
        trash.purge(engine, first["id"])
    assert err.value.code == "trash_entry_not_found"


def test_trash_endpoints(engine, source):
    from app.main import app

    file_id = _seed(engine, source)
    with TestClient(app) as client:
        assert client.delete("/api/files/nope").status_code == 404
        trashed = client.delete(f"/api/files/{file_id}")
        assert trashed.status_code == 200
        trash_id = trashed.json()["trash_id"]

        assert [i["id"] for i in client.get("/api/trash").json()["items"]] == [trash_id]
        assert client.post(f"/api/trash/{trash_id}/restore").status_code == 200
        assert client.post(f"/api/trash/{trash_id}/restore").status_code == 404

        again = client.delete(f"/api/files/{_file_id(engine, 'clips/a.jpg')}").json()["trash_id"]
        assert client.delete(f"/api/trash/{again}").status_code == 200
        assert client.delete("/api/trash").json() == {"deleted": 0}


def _video_with_previews(engine, source, extension: str = "mp4") -> str:
    root = source["root"]
    (root / "cams").mkdir(exist_ok=True)
    (root / "cams" / "v.mp4").write_bytes(b"video-bytes")
    (root / "cams" / "v.jpg").write_bytes(b"collage")
    (root / ".video-archive" / "previews" / "cams").mkdir(parents=True)
    (root / ".video-archive" / "previews" / "cams" / f"v.{extension}").write_bytes(b"animation")
    scan_source(engine, source["id"], root)
    return _file_id(engine, "cams/v.mp4")


@pytest.mark.parametrize("extension", ["mp4", "gif"])
def test_previews_travel_with_the_file_and_come_back(engine, source, extension):
    root = source["root"]
    animated = root / ".video-archive" / "previews" / "cams" / f"v.{extension}"
    entry = trash.trash_file(engine, _video_with_previews(engine, source, extension))

    assert not (root / "cams" / "v.jpg").exists()
    assert not animated.exists()
    folder = root / ".video-archive" / "trash" / entry["id"]
    assert sorted(p.name for p in folder.iterdir()) == ["__collage.jpg", "__meta.json", f"__preview.{extension}", "v.mp4"]

    trash.restore_file(engine, entry["id"])

    assert (root / "cams" / "v.mp4").read_bytes() == b"video-bytes"
    assert (root / "cams" / "v.jpg").read_bytes() == b"collage"
    assert animated.read_bytes() == b"animation"
    with engine.connect() as conn:
        row = conn.execute(text("SELECT has_preview_asset FROM files WHERE relative_path = 'cams/v.mp4'")).fetchone()
    assert row.has_preview_asset == 1


def test_purge_erases_previews_too(engine, source):
    entry = trash.trash_file(engine, _video_with_previews(engine, source))
    trash.purge(engine, entry["id"])
    assert not (source["root"] / ".video-archive" / "trash" / entry["id"]).exists()


def test_expired_entries_are_purged_and_fresh_ones_kept(engine, source):
    old = trash.trash_file(engine, _seed(engine, source))
    make_image(source["root"] / "clips" / "b.jpg", color=(9, 9, 9))
    scan_source(engine, source["id"], source["root"])
    fresh = trash.trash_file(engine, _file_id(engine, "clips/b.jpg"))
    trash_root = source["root"] / ".video-archive" / "trash"
    (trash_root / old["id"]).rename(trash_root / "20200101T000000Z-deadbeef")  # the age lives in the id

    assert trash.purge_expired(engine) == 1
    assert [item["id"] for item in trash.list_trashed(engine)] == [fresh["id"]]
    assert trash.purge_expired(engine) == 0


def test_trash_needs_no_database_rows(engine, source):
    """The trash is read from the disk: a wiped local database (source switch,
    another machine) still lists and restores what sits on the source."""
    entry = trash.trash_file(engine, _seed(engine, source))
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM directories"))

    assert [item["id"] for item in trash.list_trashed(engine)] == [entry["id"]]
    trash.restore_file(engine, entry["id"])
    assert (source["root"] / "clips" / "a.jpg").exists()


def test_legacy_database_rows_are_adopted_onto_the_disk(engine, source):
    root = source["root"]
    folder = root / ".video-archive" / "trash" / "legacy-uuid"
    folder.mkdir(parents=True)
    (folder / "old.mp4").write_bytes(b"v")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO trashed_files (id, source_id, original_relative_path, trash_relative_path, "
                "file_name, size_bytes, is_video, trashed_at) VALUES ('legacy-uuid', :sid, 'cams/old.mp4', "
                "'.video-archive/trash/legacy-uuid/old.mp4', 'old.mp4', 1, 1, '2020-01-01T00:00:00+00:00')"
            ),
            {"sid": source["id"]},
        )

    assert [item["original_relative_path"] for item in trash.list_trashed(engine)] == ["cams/old.mp4"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM trashed_files")).scalar() == 0
    assert trash.purge_expired(engine) == 1  # adopted entries age by their meta


def test_trash_ids_cannot_escape_the_trash_folder(engine, source):
    with pytest.raises(FileOperationError) as err:
        trash.purge(engine, "../..")
    assert err.value.code == "trash_entry_not_found"


def test_trash_preview_endpoint_serves_the_collage(engine, source):
    from app.main import app

    entry = trash.trash_file(engine, _video_with_previews(engine, source))
    with TestClient(app) as client:
        found = client.get(f"/api/trash/{entry['id']}/preview")
        assert (found.status_code, found.content, found.headers["content-type"]) == (200, b"collage", "image/jpeg")
        assert client.get("/api/trash/nope/preview").status_code == 404


def test_move_replace_sends_the_overwritten_file_to_the_trash(engine, source):
    root = source["root"]
    make_image(root / "a" / "x.jpg", color=(1, 1, 1))
    make_image(root / "b" / "x.jpg", color=(200, 200, 200))
    scan_source(engine, source["id"], root)
    moving = _file_id(engine, "a/x.jpg")

    from app import file_ops

    file_ops.move_file(engine, moving, "b", "replace")

    assert [item["original_relative_path"] for item in trash.list_trashed(engine)] == ["b/x.jpg"]
    assert (root / "b" / "x.jpg").exists()
    assert not (root / "a" / "x.jpg").exists()


def test_move_keep_existing_sends_the_moved_file_to_the_trash(engine, source):
    root = source["root"]
    make_image(root / "a" / "x.jpg", color=(1, 1, 1))
    make_image(root / "b" / "x.jpg", color=(200, 200, 200))
    scan_source(engine, source["id"], root)

    from app import file_ops

    file_ops.move_file(engine, _file_id(engine, "a/x.jpg"), "b", "keep_existing")

    assert [item["original_relative_path"] for item in trash.list_trashed(engine)] == ["a/x.jpg"]
    assert (root / "b" / "x.jpg").exists()


# --- restore over an existing file ------------------------------------------


def _trash_a_then_recreate_with_tag(engine, source):
    file_id = _seed(engine, source)
    entry = trash.trash_file(engine, file_id)
    make_image(source["root"] / "clips" / "a.jpg", color=(1, 2, 3))
    scan_source(engine, source["id"], source["root"])
    existing_id = _file_id(engine, "clips/a.jpg")
    tag = tags_service.create_tag(engine, {"display_name": "Beach"})
    tags_service.assign_file_tag(engine, existing_id, tag["id"])
    return entry, existing_id, tag


def test_restore_conflict_names_the_file_in_the_way(engine, source):
    entry, existing_id, _ = _trash_a_then_recreate_with_tag(engine, source)

    with pytest.raises(FileOperationError) as err:
        trash.restore_file(engine, entry["id"])

    assert err.value.code == "destination_collision"
    assert err.value.details["existing_file_id"] == existing_id
    assert err.value.details["existing_relative_path"] == "clips/a.jpg"
    assert err.value.details["existing_size_bytes"] > 0


def test_restore_replace_trashes_the_existing_file_and_keeps_its_tags(engine, source):
    entry, existing_id, tag = _trash_a_then_recreate_with_tag(engine, source)

    result = trash.restore_file(engine, entry["id"], "replace")

    assert result["relative_path"] == "clips/a.jpg"
    restored_id = _file_id(engine, "clips/a.jpg")
    assert restored_id != existing_id
    with engine.connect() as conn:
        tag_ids = [r.tag_id for r in conn.execute(text("SELECT tag_id FROM file_tags WHERE file_id = :id"), {"id": restored_id})]
    assert tag_ids == [tag["id"]]  # the file it replaced passed its tags on
    # What was replaced is still in the trash, restorable.
    items = trash.list_trashed(engine)
    assert len(items) == 1 and items[0]["original_relative_path"] == "clips/a.jpg"
    assert items[0]["reason"] == "replaced_by_restore"


def test_restore_keep_both_uses_a_free_name(engine, source):
    entry, existing_id, _ = _trash_a_then_recreate_with_tag(engine, source)

    result = trash.restore_file(engine, entry["id"], "keep_both")

    assert result["relative_path"] == "clips/a_1.jpg"
    assert (source["root"] / "clips" / "a.jpg").exists() and (source["root"] / "clips" / "a_1.jpg").exists()
    assert _file_id(engine, "clips/a.jpg") == existing_id
    assert trash.list_trashed(engine) == []


def test_original_of_a_conversion_conflicts_with_its_converted_file_even_under_another_name(engine, source):
    # `a.png` was converted to `a.jpg`: the original sits in the trash, the converted file next to where it was.
    make_image(source["root"] / "clips" / "a.png", color=(10, 20, 30))
    make_image(source["root"] / "clips" / "a.jpg", color=(40, 50, 60))
    scan_source(engine, source["id"], source["root"])
    from app.sources import get_source_access

    with engine.connect() as conn:
        src = conn.execute(text("SELECT * FROM sources WHERE id = :id"), {"id": source["id"]}).fetchone()
    access = get_source_access(src)
    trash_id = trash.stash_converted_original(
        access, relative_path="clips/a.png", size_bytes=1, replaced_by_relative_path="clips/a.jpg"
    )
    assert not (source["root"] / "clips" / "a.png").exists()
    # Previews stay put: the converted file has the same stem.
    assert trash.list_trashed(engine)[0]["reason"] == "converted"

    with pytest.raises(FileOperationError) as err:
        trash.restore_file(engine, trash_id)
    assert err.value.code == "destination_collision"
    assert err.value.details["existing_relative_path"] == "clips/a.jpg"

    trash.restore_file(engine, trash_id, "replace")
    assert (source["root"] / "clips" / "a.png").exists()
    assert not (source["root"] / "clips" / "a.jpg").exists()  # the converted file went to the trash
    assert [i["original_relative_path"] for i in trash.list_trashed(engine)] == ["clips/a.jpg"]


def test_undo_stash_puts_the_original_back(engine, source):
    make_image(source["root"] / "clips" / "a.png", color=(10, 20, 30))
    from app.sources import get_source_access

    scan_source(engine, source["id"], source["root"])
    with engine.connect() as conn:
        access = get_source_access(conn.execute(text("SELECT * FROM sources WHERE id = :id"), {"id": source["id"]}).fetchone())
    trash_id = trash.stash_converted_original(
        access, relative_path="clips/a.png", size_bytes=1, replaced_by_relative_path="clips/a.jpg"
    )

    assert trash.undo_stash(access, trash_id, "clips/a.png") is True
    assert (source["root"] / "clips" / "a.png").exists()
    assert trash.list_trashed(engine) == []


def test_trash_stream_and_restore_body_endpoints(engine, source):
    from app.main import app

    file_id = _seed(engine, source)
    with TestClient(app) as client:
        trash_id = client.delete(f"/api/files/{file_id}").json()["trash_id"]
        streamed = client.get(f"/api/trash/{trash_id}/stream", headers={"Range": "bytes=0-9"})
        assert streamed.status_code == 206 and len(streamed.content) == 10
        assert client.get("/api/trash/nope/stream").status_code == 404
        info = client.get(f"/api/trash/{trash_id}/media-info").json()
        assert info["size_bytes"] > 0

        make_image(source["root"] / "clips" / "a.jpg", color=(1, 2, 3))
        collision = client.post(f"/api/trash/{trash_id}/restore")
        assert collision.status_code == 409
        assert collision.json()["detail"]["error"]["existing_relative_path"] == "clips/a.jpg"
        assert client.post(f"/api/trash/{trash_id}/restore", json={"on_conflict": "keep_both"}).status_code == 200
