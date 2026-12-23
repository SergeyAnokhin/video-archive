"""`discover_filesystem()` classification tests (Data Model): video vs.
standalone image vs. a video's own `.jpg` preview collage (never an
independent row), and the interaction between the two (post-V1, user
request -- images are first-class library items too).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text

from app.media import folder_gif_relative_path, folder_mp4_relative_path
from app.scan import discover_filesystem, upsert_directory, upsert_file
from app.sources import SourceAccess
from app.sources.local_backend import LocalBackend


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _discover(root):
    access = SourceAccess(LocalBackend(root), "local")
    return discover_filesystem(access)


def test_standalone_image_is_classified_as_image_not_video(tmp_path):
    (tmp_path / "photo.jpg").write_bytes(b"fake-jpeg")

    _dirs, files = _discover(tmp_path)

    assert files["photo.jpg"]["is_image_supported"] is True
    assert files["photo.jpg"]["is_video_supported"] is False


def test_image_matching_video_stem_is_absorbed_as_collage_not_a_row(tmp_path):
    (tmp_path / "clip.mp4").write_bytes(b"fake-video")
    (tmp_path / "clip.jpg").write_bytes(b"fake-collage")

    _dirs, files = _discover(tmp_path)

    assert set(files) == {"clip.mp4"}
    assert files["clip.mp4"]["is_video_supported"] is True
    assert files["clip.mp4"]["has_preview_asset"] is True


def test_various_image_extensions_are_all_recognized(tmp_path):
    for name in ("a.png", "b.gif", "c.webp", "d.bmp", "e.tiff"):
        (tmp_path / name).write_bytes(b"fake-image")

    _dirs, files = _discover(tmp_path)

    for name in ("a.png", "b.gif", "c.webp", "d.bmp", "e.tiff"):
        assert files[name]["is_image_supported"] is True
        assert files[name]["is_video_supported"] is False


def test_unsupported_file_is_neither_video_nor_image(tmp_path):
    (tmp_path / "notes.txt").write_bytes(b"hello")

    _dirs, files = _discover(tmp_path)

    assert files["notes.txt"]["is_video_supported"] is False
    assert files["notes.txt"]["is_image_supported"] is False


def _make_file_row(engine, source):
    """Inserts a file row with every migration-37 cache column populated,
    as if a prior probe (GET media-info, or a convert/preview job) already
    ran. Returns (file_id, attrs) where `attrs` is the `upsert_file()`-shaped
    dict matching the row's current on-disk stat."""
    attrs = {
        "file_name": "clip.mp4",
        "extension": "mp4",
        "size_bytes": 1000,
        "modified_at": "2026-01-01T00:00:00+00:00",
        "is_video_supported": True,
        "is_image_supported": False,
        "has_preview_asset": False,
    }
    with engine.begin() as conn:
        dir_id = upsert_directory(conn, source["id"], "", "Root", None, False, _now())
        file_id = upsert_file(conn, source["id"], dir_id, "clip.mp4", attrs, _now())
        conn.execute(
            text(
                "UPDATE files SET width = 1920, height = 1080, video_codec = 'hevc', "
                "format_name = 'mov,mp4,m4a,3gp,3g2,mj2', bit_rate = 5000000, "
                "duration_seconds = 12.5, media_probed_at = :now WHERE id = :id"
            ),
            {"now": _now(), "id": file_id},
        )
    return file_id, dir_id, attrs


def test_upsert_file_keeps_cached_media_info_when_unchanged(engine, source):
    """A routine rescan that finds the same size/mtime must not touch the
    cached technical-data columns -- this is the common, no-op path and must
    stay free (no ffprobe, not even a column write)."""
    file_id, dir_id, attrs = _make_file_row(engine, source)

    with engine.begin() as conn:
        upsert_file(conn, source["id"], dir_id, "clip.mp4", attrs, _now(), existing_id=file_id)
        row = conn.execute(
            text("SELECT width, height, video_codec, duration_seconds, media_probed_at FROM files WHERE id = :id"),
            {"id": file_id},
        ).fetchone()

    assert row.width == 1920
    assert row.height == 1080
    assert row.video_codec == "hevc"
    assert row.duration_seconds == 12.5
    assert row.media_probed_at is not None


def test_upsert_file_clears_cached_media_info_when_file_changed(engine, source):
    """A rescan that detects a different size (the file was replaced on
    disk outside the app) must invalidate every cached technical-data
    column, so the next media-info request re-probes instead of showing
    stale data for the new bytes."""
    file_id, dir_id, attrs = _make_file_row(engine, source)

    changed_attrs = {**attrs, "size_bytes": 2000}
    with engine.begin() as conn:
        upsert_file(conn, source["id"], dir_id, "clip.mp4", changed_attrs, _now(), existing_id=file_id)
        row = conn.execute(
            text(
                "SELECT width, height, video_codec, format_name, bit_rate, "
                "duration_seconds, media_probed_at FROM files WHERE id = :id"
            ),
            {"id": file_id},
        ).fetchone()

    assert row.width is None
    assert row.height is None
    assert row.video_codec is None
    assert row.format_name is None
    assert row.bit_rate is None
    assert row.duration_seconds is None
    assert row.media_probed_at is None


# --- folder-preview detection ------------------------------------------------


def _write_folder_preview(root, directory_rel, path_for=folder_mp4_relative_path):
    preview = root / path_for(directory_rel)
    preview.parent.mkdir(parents=True, exist_ok=True)
    preview.write_bytes(b"preview")


def test_discover_detects_folder_previews_in_technical_folder(tmp_path):
    """A folder's preview (MP4, or an older GIF) lives under `.video-archive/previews/<dir>/`, which the
    main walk never enters -- a scan/rescan must still see it, or the DB flag
    is reset and the UI loses the thumbnail (user report: previews generated
    on another backend instance vanished locally)."""
    for rel in ("a", "a/b", "c"):
        (tmp_path / rel).mkdir(parents=True, exist_ok=True)
    _write_folder_preview(tmp_path, "", folder_gif_relative_path)
    _write_folder_preview(tmp_path, "a/b")

    dirs, _files = _discover(tmp_path)

    assert {rel: flag for rel, (_n, _p, flag) in dirs.items()} == {
        "": True, "a": False, "a/b": True, "c": False,
    }


def test_discover_folder_previews_respects_subtree(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "c").mkdir()
    _write_folder_preview(tmp_path, "a/b")
    _write_folder_preview(tmp_path, "c")

    access = SourceAccess(LocalBackend(tmp_path), "local")
    dirs, _files = discover_filesystem(access, "a")

    assert {rel: flag for rel, (_n, _p, flag) in dirs.items()} == {"a": False, "a/b": True}


# --- folder-walk progress (`on_dir`) -------------------------------------------


def _progress_walk(root, subtree=""):
    access = SourceAccess(LocalBackend(root), "local")
    seen = []
    result = discover_filesystem(access, subtree, on_dir=seen.append)
    return result, seen


def test_discover_progress_is_monotonic_and_ends_at_one(tmp_path):
    for top in ("a", "b", "c"):
        (tmp_path / top / "x" / "y").mkdir(parents=True)
        (tmp_path / top / "x" / "y" / "clip.mp4").write_bytes(b"0")
    (tmp_path / "b" / "other").mkdir()

    _result, seen = _progress_walk(tmp_path)

    fractions = [p.fraction for p in seen]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0
    assert all(f < 1.0 for f in fractions[:-1])
    assert seen[-1].dirs_scanned == 3 + 3 + 3 + 1 + 1  # root, a/b/c, x per top, y per top, b/other
    assert seen[-1].files_found == 3


def test_discover_progress_reports_top_level_branches(tmp_path):
    for top in ("a", "b", "c"):
        (tmp_path / top).mkdir()
        (tmp_path / top / "clip.mp4").write_bytes(b"0")

    _result, seen = _progress_walk(tmp_path)

    assert seen[0].top_index == 0 and seen[0].top_total == 3  # the root itself
    branches = [(p.top_index, p.top_name) for p in seen[1:]]
    assert sorted(i for i, _ in branches) == [1, 2, 3]
    assert {n for _, n in branches} == {"a", "b", "c"}
    assert all(p.top_total == 3 for p in seen)


def test_discover_progress_under_a_subtree_root(tmp_path):
    (tmp_path / "root" / "one").mkdir(parents=True)
    (tmp_path / "root" / "two").mkdir()
    (tmp_path / "root" / "one" / "clip.mp4").write_bytes(b"0")

    _result, seen = _progress_walk(tmp_path, "root")

    assert seen[-1].fraction == 1.0
    assert seen[0].top_total == 2
    assert {p.top_name for p in seen[1:]} == {"one", "two"}


def test_discover_without_callback_returns_same_result(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "clip.mp4").write_bytes(b"0")

    with_cb, _seen = _progress_walk(tmp_path)
    without_cb = _discover(tmp_path)

    assert with_cb == without_cb


def test_discover_callback_exception_aborts_walk(tmp_path):
    import pytest

    for top in ("a", "b"):
        (tmp_path / top).mkdir()
    access = SourceAccess(LocalBackend(tmp_path), "local")
    calls = []

    def _stop(progress):
        calls.append(progress)
        raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        discover_filesystem(access, on_dir=_stop)
    assert len(calls) == 1
