"""`POST /api/directories/refresh`: one-folder sync against the real source
(no recursion), so a folder changed from another machine shows its true file
list when opened."""

from __future__ import annotations

import os

from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app.main import app
from app.scan import scan_source


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    root = tmp_path / "source"
    (root / "cam" / "sub").mkdir(parents=True)
    (root / "cam" / "a.mp4").write_bytes(b"aaaa")
    (root / "cam" / "b.mp4").write_bytes(b"bb")
    (root / "cam" / "notes.txt").write_bytes(b"x")
    (root / "cam" / "sub" / "deep.mp4").write_bytes(b"d")
    return root


def _activate(engine, root):
    import uuid
    from datetime import datetime, timezone

    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, root_path, is_active, created_at, updated_at) "
                "VALUES (:id, 'T', 'local', :root, 1, :now, :now)"
            ),
            {"id": source_id, "root": str(root), "now": now},
        )
    scan_source(engine, source_id, root)
    return source_id


def _names(engine, directory):
    with engine.connect() as conn:
        return {
            r.file_name
            for r in conn.execute(
                text(
                    "SELECT f.file_name FROM files f JOIN directories d ON d.id = f.directory_id "
                    "WHERE d.relative_path = :p"
                ),
                {"p": directory},
            )
        }


def test_unchanged_folder_reports_counts_and_writes_nothing(tmp_path, monkeypatch):
    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        res = client.post("/api/directories/refresh", params={"path": "cam"})
        assert res.status_code == 200
        body = res.json()
    assert body["status"] == "unchanged"
    assert (body["added"], body["removed"], body["changed"]) == (0, 0, 0)
    assert body["file_count"] == 2  # a.mp4, b.mp4 -- notes.txt is not a library item
    assert body["total_size_bytes"] == 6


def test_added_removed_and_changed_files_are_reconciled(tmp_path, monkeypatch):
    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        (root / "cam" / "new.mp4").write_bytes(b"nnn")
        (root / "cam" / "b.mp4").unlink()
        (root / "cam" / "a.mp4").write_bytes(b"aaaaaaaa")
        os.utime(root / "cam" / "a.mp4", (1, 1))

        body = client.post("/api/directories/refresh", params={"path": "cam"}).json()
        assert body["status"] == "updated"
        assert (body["added"], body["removed"], body["changed"]) == (1, 1, 1)
        assert _names(engine, "cam") == {"a.mp4", "new.mp4", "notes.txt"}
        with engine.connect() as conn:
            size = conn.execute(text("SELECT size_bytes FROM files WHERE relative_path = 'cam/a.mp4'")).scalar()
        assert size == 8

        again = client.post("/api/directories/refresh", params={"path": "cam"}).json()
        assert again["status"] == "unchanged"


def test_changed_file_invalidates_cached_probe(tmp_path, monkeypatch):
    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        with engine.begin() as conn:
            conn.execute(text("UPDATE files SET width = 1920, media_probed_at = 'x' WHERE relative_path = 'cam/a.mp4'"))
        (root / "cam" / "a.mp4").write_bytes(b"changed-content")
        client.post("/api/directories/refresh", params={"path": "cam"})
        with engine.connect() as conn:
            row = conn.execute(text("SELECT width, media_probed_at FROM files WHERE relative_path = 'cam/a.mp4'")).one()
    assert row.width is None and row.media_probed_at is None


def test_new_and_removed_subfolders_with_descendants(tmp_path, monkeypatch):
    import shutil

    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        (root / "cam" / "fresh").mkdir()
        shutil.rmtree(root / "cam" / "sub")

        body = client.post("/api/directories/refresh", params={"path": "cam"}).json()
        assert (body["dirs_added"], body["dirs_removed"]) == (1, 1)
        with engine.connect() as conn:
            dirs = {r.relative_path for r in conn.execute(text("SELECT relative_path FROM directories"))}
            deep = conn.execute(text("SELECT COUNT(*) FROM files WHERE relative_path LIKE 'cam/sub/%'")).scalar()
    assert "cam/fresh" in dirs and "cam/sub" not in dirs
    assert deep == 0


def test_removed_subfolder_does_not_touch_similarly_named_sibling(tmp_path, monkeypatch):
    import shutil

    root = _setup(tmp_path, monkeypatch)
    (root / "cam" / "sub_2").mkdir()
    (root / "cam" / "sub_2" / "keep.mp4").write_bytes(b"k")
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        shutil.rmtree(root / "cam" / "sub")
        client.post("/api/directories/refresh", params={"path": "cam"})
        assert _names(engine, "cam/sub_2") == {"keep.mp4"}


def test_unreadable_folder_is_skipped_not_wiped(tmp_path, monkeypatch):
    import shutil

    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        shutil.rmtree(root / "cam")  # backends report a missing/unreadable folder as empty

        body = client.post("/api/directories/refresh", params={"path": "cam"}).json()
        assert body["status"] == "skipped"
        assert _names(engine, "cam") == {"a.mp4", "b.mp4", "notes.txt"}


def test_genuinely_emptied_folder_is_cleared(tmp_path, monkeypatch):
    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        engine = db_module.get_engine()
        _activate(engine, root)
        for f in ("a.mp4", "b.mp4", "notes.txt"):
            (root / "cam" / f).unlink()
        body = client.post("/api/directories/refresh", params={"path": "cam"}).json()
        assert body["status"] == "updated" and body["removed"] == 2
        assert _names(engine, "cam") == set()


def test_unknown_directory_is_404(tmp_path, monkeypatch):
    root = _setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _activate(db_module.get_engine(), root)
        res = client.post("/api/directories/refresh", params={"path": "nope"})
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "directory_not_found"
