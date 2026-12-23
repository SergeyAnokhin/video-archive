"""Duplicates screen backend (`app/duplicates.py`, `app/jobs/duplicates.py`,
`routers/duplicates.py`). Videos are fake files plus hand-made GIF previews
(no ffmpeg): the method only ever looks at the preview GIF, the size and the
duration column."""

from __future__ import annotations

import errno
import io
import os
import random

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import text

from app import duplicates, preview_render, trash
from app.jobs import service
from app.jobs.duplicates import run_duplicates_job
from app.scan import scan_source
from app.sources import get_source_access


def pattern(seed: int, size: tuple[int, int]) -> Image.Image:
    """A structured picture: the same seed gives the same layout at any size."""
    rng = random.Random(seed)
    image = Image.new("RGB", size, (rng.randrange(256),) * 3)
    draw = ImageDraw.Draw(image)
    for _ in range(14):
        x0, y0 = rng.random() * 0.8, rng.random() * 0.8
        x1, y1 = x0 + 0.05 + rng.random() * 0.3, y0 + 0.05 + rng.random() * 0.3
        color = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        draw.rectangle([x0 * size[0], y0 * size[1], x1 * size[0], y1 * size[1]], fill=color)
    return image


def save_image(root, rel: str, seed: int, size=(320, 240)) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    pattern(seed, size).save(path, quality=92) if rel.endswith(".jpg") else pattern(seed, size).save(path)


def gif_bytes(seeds: list[int], size=(160, 120)) -> bytes:
    frames = [pattern(seed, size).convert("P", palette=Image.ADAPTIVE, colors=64) for seed in seeds]
    buffer = io.BytesIO()
    frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:], duration=300, loop=0)
    return buffer.getvalue()


def add_video(source, rel: str, *, seeds: list[int], payload: bytes | None = None) -> None:
    """A fake `.mp4` with a GIF preview on disk (see `register_videos()`)."""
    root = source["root"]
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload if payload is not None else f"video:{rel}".encode())
    gif = (root / ".video-archive" / "previews" / rel).with_suffix(".gif")
    gif.parent.mkdir(parents=True, exist_ok=True)
    gif.write_bytes(gif_bytes(seeds))


def register_videos(engine, source, durations: dict[str, float | None]) -> None:
    """Scans, then marks the videos as previewed and probed (a scan resets
    both), so the job never needs ffprobe on fake files."""
    scan_source(engine, source["id"], source["root"])
    with engine.begin() as conn:
        for rel, duration in durations.items():
            conn.execute(
                text(
                    "UPDATE files SET has_preview_asset = 1, preview_generated_at = 't1', duration_seconds = :d, "
                    "media_probed_at = 'now', width = 1920, height = 1080 WHERE relative_path = :rel"
                ),
                {"d": duration, "rel": rel},
            )


def file_id(engine, rel: str) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT id FROM files WHERE relative_path = :p"), {"p": rel}).fetchone().id


def run_job(engine, **params) -> tuple[str, str]:
    job = service.create_job(engine, "duplicates", "source", None, {"path": "", "kinds": ["video", "image"], **params})
    service.start_job(engine, job["id"])
    return run_duplicates_job(engine, job)


def stored_pairs(engine) -> dict[frozenset[str], tuple[float, int]]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT file_a_id, file_b_id, distance, exact FROM duplicate_pairs")).all()
    return {frozenset((r.file_a_id, r.file_b_id)): (r.distance, r.exact) for r in rows}


# --- hashing ---------------------------------------------------------------


def test_resized_copy_scores_high_and_unrelated_low():
    def sig(image):
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return duplicates.signature_from_image(buffer.getvalue())

    big, _ = sig(pattern(1, (640, 480)))[0], None
    small = sig(pattern(1, (160, 120)))[0]
    other = sig(pattern(2, (640, 480)))[0]

    def distance(a, b):
        x, y = bytes.fromhex(a[0]), bytes.fromhex(b[0])
        return sum(bin(p ^ q).count("1") for p, q in zip(x, y))

    assert duplicates.similarity_percent(distance(big, small)) >= 90
    assert duplicates.similarity_percent(distance(big, other)) < 80


def test_signature_from_image_reports_upright_size_and_rejects_garbage():
    buffer = io.BytesIO()
    pattern(1, (300, 200)).save(buffer, format="JPEG")
    hashes, size = duplicates.signature_from_image(buffer.getvalue())
    assert len(hashes) == 1 and len(hashes[0]) == 64
    assert size == (300, 200)
    assert duplicates.signature_from_image(b"not an image") is None
    assert duplicates.signature_from_gif(b"not a gif") is None


def test_signature_from_gif_samples_at_most_the_frame_cap():
    hashes = duplicates.signature_from_gif(gif_bytes(list(range(30))))
    assert len(hashes) == duplicates.ANIMATED_MAX_FRAMES


def test_signature_from_mp4_matches_the_same_animation_as_a_gif(tmp_path):
    gif_path, mp4_path = tmp_path / "a.gif", tmp_path / "a.mp4"
    gif_path.write_bytes(gif_bytes(list(range(12)), size=(320, 240)))
    preview_render.convert_gif_to_mp4(gif_path, mp4_path)

    from_gif = duplicates.signature_from_gif(gif_path.read_bytes())
    from_mp4 = duplicates.signature_from_mp4(mp4_path.read_bytes())

    assert len(from_mp4) == duplicates.ANIMATED_MAX_FRAMES
    distances = [(int(a, 16) ^ int(b, 16)).bit_count() for a, b in zip(from_gif, from_mp4)]
    assert duplicates.similarity_percent(sum(distances) / len(distances)) >= 90
    assert duplicates.signature_from_mp4(b"not a video") is None


# --- the job ---------------------------------------------------------------


def test_job_pairs_resized_images_but_not_unrelated_ones(engine, source):
    save_image(source["root"], "a/photo.jpg", 1, (640, 480))
    save_image(source["root"], "b/photo_small.jpg", 1, (200, 150))
    save_image(source["root"], "b/other.jpg", 7, (640, 480))
    scan_source(engine, source["id"], source["root"])

    status, summary = run_job(engine)

    assert status == "completed", summary
    pairs = stored_pairs(engine)
    assert frozenset((file_id(engine, "a/photo.jpg"), file_id(engine, "b/photo_small.jpg"))) in pairs
    assert all(file_id(engine, "b/other.jpg") not in key for key in pairs)
    # The resolution is recorded for the screen as a side effect.
    with engine.connect() as conn:
        row = conn.execute(text("SELECT width, height FROM files WHERE relative_path = 'b/photo_small.jpg'")).fetchone()
    assert (row.width, row.height) == (200, 150)


def test_byte_identical_files_are_exact_even_without_a_usable_signature(engine, source):
    payload = b"\x00\x01 same bytes " * 1000
    for rel in ("one/v.mp4", "two/v.mp4"):
        (source["root"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (source["root"] / rel).write_bytes(payload)  # no previews at all
    scan_source(engine, source["id"], source["root"])

    run_job(engine)

    pairs = stored_pairs(engine)
    assert pairs == {frozenset((file_id(engine, "one/v.mp4"), file_id(engine, "two/v.mp4"))): (0.0, 1)}
    listed = duplicates.list_results(engine)
    assert listed["pairs"][0]["exact"] is True and listed["pairs"][0]["similarity"] == 100
    assert listed["run"]["skipped_without_signature"] == 2


def test_same_size_different_content_is_not_exact(engine, source):
    (source["root"] / "p").mkdir()
    (source["root"] / "p" / "a.mp4").write_bytes(b"A" * 5000)
    (source["root"] / "p" / "b.mp4").write_bytes(b"B" * 5000)
    scan_source(engine, source["id"], source["root"])
    run_job(engine)
    assert stored_pairs(engine) == {}


def test_videos_need_a_similar_duration(engine, source):
    for name in "abc":
        add_video(source, f"{name}.mp4", seeds=[1, 2, 3, 4])
    # b is +2% (same video); c has the same frames but another length.
    register_videos(engine, source, {"a.mp4": 100.0, "b.mp4": 102.0, "c.mp4": 130.0})

    run_job(engine)

    pairs = stored_pairs(engine)
    a, b, c = (file_id(engine, f"{n}.mp4") for n in "abc")
    assert frozenset((a, b)) in pairs
    assert frozenset((a, c)) not in pairs and frozenset((b, c)) not in pairs


def test_unknown_duration_does_not_block_a_pair(engine, source):
    add_video(source, "a.mp4", seeds=[1, 2, 3])
    add_video(source, "b.mp4", seeds=[1, 2, 3])
    register_videos(engine, source, {"a.mp4": None, "b.mp4": 50.0})

    run_job(engine)

    assert len(stored_pairs(engine)) == 1


def test_videos_and_images_are_never_paired(engine, source):
    add_video(source, "clip.mp4", seeds=[1])
    save_image(source["root"], "still.jpg", 1, (160, 120))
    register_videos(engine, source, {"clip.mp4": 5.0})

    run_job(engine)

    assert stored_pairs(engine) == {}


def test_scope_keeps_pairs_with_at_least_one_side_inside(engine, source):
    save_image(source["root"], "inbox/new.jpg", 1, (320, 240))
    save_image(source["root"], "archive/old.jpg", 1, (640, 480))
    save_image(source["root"], "elsewhere/x.jpg", 5, (320, 240))
    save_image(source["root"], "elsewhere/y.jpg", 5, (640, 480))
    scan_source(engine, source["id"], source["root"])

    run_job(engine, path="inbox")

    pairs = stored_pairs(engine)
    assert frozenset((file_id(engine, "inbox/new.jpg"), file_id(engine, "archive/old.jpg"))) in pairs
    assert frozenset((file_id(engine, "elsewhere/x.jpg"), file_id(engine, "elsewhere/y.jpg"))) not in pairs


def test_test_mode_artifacts_are_ignored(engine, source):
    save_image(source["root"], "a.jpg", 1)
    save_image(source["root"], "a.original.jpg", 1)
    save_image(source["root"], "a.variant-640px.jpg", 1)
    scan_source(engine, source["id"], source["root"])

    run_job(engine)

    assert stored_pairs(engine) == {}


def test_second_run_reuses_cached_signatures(engine, source, monkeypatch):
    save_image(source["root"], "a.jpg", 1, (320, 240))
    save_image(source["root"], "b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])
    run_job(engine)

    def boom(_data):
        raise AssertionError("signature should have been cached")

    monkeypatch.setattr(duplicates, "signature_from_image", boom)
    status, _ = run_job(engine)

    assert status == "completed"
    assert len(stored_pairs(engine)) == 1


def test_changed_file_is_rehashed(engine, source):
    save_image(source["root"], "a.jpg", 1, (320, 240))
    save_image(source["root"], "b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])
    run_job(engine)
    assert len(stored_pairs(engine)) == 1

    save_image(source["root"], "b.jpg", 9, (800, 600))  # replaced with something else
    scan_source(engine, source["id"], source["root"])
    run_job(engine)

    assert stored_pairs(engine) == {}


def test_cancel_stops_before_storing(engine, source):
    save_image(source["root"], "a.jpg", 1)
    save_image(source["root"], "b.jpg", 1)
    scan_source(engine, source["id"], source["root"])
    job = service.create_job(engine, "duplicates", "source", None, {"path": "", "kinds": ["image"]})
    service.start_job(engine, job["id"])
    service.request_cancel(job["id"])

    status, _ = run_duplicates_job(engine, job)

    assert status == "cancelled"
    assert duplicates.list_results(engine) == {"run": None, "pairs": []}


# --- resuming ---------------------------------------------------------------


def test_second_run_reuses_cached_exact_copy_hashes(engine, source, monkeypatch):
    payload = b"\x00\x01 same bytes " * 1000
    for rel in ("one/v.mp4", "two/v.mp4"):
        (source["root"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (source["root"] / rel).write_bytes(payload)
    scan_source(engine, source["id"], source["root"])
    run_job(engine)

    def boom(*_args):
        raise AssertionError("the exact-copy hash should have been cached")

    monkeypatch.setattr(duplicates, "quick_hash", boom)
    status, _ = run_job(engine)

    assert status == "completed"
    assert list(stored_pairs(engine).values()) == [(0.0, 1)]


def test_changed_file_gets_its_exact_copy_hash_recomputed(engine, source):
    for rel in ("one/v.mp4", "two/v.mp4"):
        (source["root"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (source["root"] / rel).write_bytes(b"A" * 5000)
    scan_source(engine, source["id"], source["root"])
    run_job(engine)
    assert len(stored_pairs(engine)) == 1

    changed = source["root"] / "two/v.mp4"
    changed.write_bytes(b"B" * 5000)  # same size, other content
    os.utime(changed, (1_700_000_000, 1_700_000_000))
    scan_source(engine, source["id"], source["root"])
    run_job(engine)

    assert stored_pairs(engine) == {}


def test_pause_then_resume_completes_the_same_job(engine, source):
    save_image(source["root"], "a.jpg", 1, (320, 240))
    save_image(source["root"], "b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])
    job = service.create_job(engine, "duplicates", "source", None, {"path": "", "kinds": ["image"]})
    service.start_job(engine, job["id"])
    service.request_pause(job["id"])

    status, _ = run_duplicates_job(engine, job)

    assert status == "paused"
    assert duplicates.list_results(engine) == {"run": None, "pairs": []}
    service.clear_pause_request(job["id"])
    status, _ = run_duplicates_job(engine, job)  # what resume + the worker do
    assert status == "completed"
    assert len(stored_pairs(engine)) == 1


def test_unreachable_source_fails_the_job_and_keeps_the_previous_result(engine, source, monkeypatch):
    save_image(source["root"], "a.jpg", 1, (320, 240))
    save_image(source["root"], "b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])
    run_job(engine)
    assert len(stored_pairs(engine)) == 1
    for index in range(14):
        save_image(source["root"], f"new/{index}.jpg", 100 + index, (320, 240))
    scan_source(engine, source["id"], source["root"])

    class DroppedShare:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return getattr(self._real, name)

        def read_bytes(self, _rel_path):
            raise OSError(errno.EIO, "network name no longer available")

    monkeypatch.setattr(
        "app.jobs.duplicates.get_source_access", lambda src: DroppedShare(get_source_access(src))
    )

    with pytest.raises(RuntimeError, match="stopped responding"):
        run_job(engine)

    assert len(stored_pairs(engine)) == 1  # the earlier result was not replaced by a holey one


def test_a_missing_file_does_not_count_as_a_dropped_source(engine, source):
    for index in range(14):
        save_image(source["root"], f"p/{index}.jpg", 200 + index, (160, 120))
    scan_source(engine, source["id"], source["root"])
    for index in range(14):
        (source["root"] / f"p/{index}.jpg").unlink()  # vanished after the scan

    status, _ = run_job(engine)

    assert status == "completed"


def test_backend_restart_requeues_a_running_search_once(engine, source):
    job = service.create_job(engine, "duplicates", "source", None, {"path": "", "kinds": ["image"]})
    service.start_job(engine, job["id"])

    service.reap_orphaned_jobs(engine)
    requeued = service.get_job(engine, job["id"])
    assert requeued["status"] == "queued" and not requeued["interrupted"]

    service.start_job(engine, job["id"])  # the worker picks it up and the backend dies again
    service.reap_orphaned_jobs(engine)
    failed = service.get_job(engine, job["id"])
    assert failed["status"] == "failed" and failed["interrupted"]


def test_backend_restart_still_fails_other_running_jobs(engine, source):
    job = service.create_job(engine, "rescan", "source", None, {})
    service.start_job(engine, job["id"])

    service.reap_orphaned_jobs(engine)

    assert service.get_job(engine, job["id"])["status"] == "failed"


# --- results and API --------------------------------------------------------


def test_results_flag_favorite_folders_and_hide_dismissed_pairs(engine, source):
    save_image(source["root"], "fav/sub/a.jpg", 1, (320, 240))
    save_image(source["root"], "other/b.jpg", 1, (640, 480))
    save_image(source["root"], "other/c.jpg", 1, (500, 375))
    scan_source(engine, source["id"], source["root"])
    with engine.begin() as conn:
        conn.execute(text("UPDATE directories SET is_favorite = 1 WHERE relative_path = 'fav'"))
    run_job(engine)

    listed = duplicates.list_results(engine)
    assert len(listed["pairs"]) == 3
    sides = {side["relative_path"]: side for pair in listed["pairs"] for side in (pair["a"], pair["b"])}
    assert sides["fav/sub/a.jpg"]["in_favorite"] is True
    assert sides["other/b.jpg"]["in_favorite"] is False
    assert sides["other/b.jpg"]["kind"] == "image"

    first = listed["pairs"][0]
    duplicates.dismiss_pair(engine, first["b"]["id"], first["a"]["id"])  # either order
    assert len(duplicates.list_results(engine)["pairs"]) == 2


def test_trashing_a_file_removes_its_pairs(engine, source):
    save_image(source["root"], "a.jpg", 1, (320, 240))
    save_image(source["root"], "b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])
    run_job(engine)
    assert len(duplicates.list_results(engine)["pairs"]) == 1

    trash.trash_file(engine, file_id(engine, "a.jpg"))

    assert stored_pairs(engine) == {}


def test_results_belong_to_the_active_source_only(engine, source):
    save_image(source["root"], "a.jpg", 1, (320, 240))
    save_image(source["root"], "b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])
    run_job(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE duplicate_run SET source_id = 'another-source'"))
    assert duplicates.list_results(engine) == {"run": None, "pairs": []}


def test_endpoints(engine, source):
    from app.main import app

    save_image(source["root"], "d/a.jpg", 1, (320, 240))
    save_image(source["root"], "d/b.jpg", 1, (640, 480))
    scan_source(engine, source["id"], source["root"])

    with TestClient(app) as client:
        assert client.get("/api/duplicates").json() == {"run": None, "pairs": []}
        assert client.post("/api/jobs/duplicates", json={"path": "missing"}).status_code == 404
        assert client.post("/api/jobs/duplicates", json={"kinds": []}).status_code == 422

        started = client.post("/api/jobs/duplicates", json={"path": "d", "kinds": ["image"]})
        assert started.status_code == 200
        job = started.json()
        assert job["job_type"] == "duplicates" and job["scope_ref"] == "d"

        # Asking again while that search is still queued joins it.
        again = client.post("/api/jobs/duplicates", json={"path": "", "kinds": ["video"]})
        assert again.json()["id"] == job["id"]

        run_duplicates_job(engine, {**job, "parameters": {"path": "d", "kinds": ["image"]}})
        body = client.get("/api/duplicates").json()
        assert body["run"]["scope_path"] == "d"
        assert len(body["pairs"]) == 1
        pair = body["pairs"][0]
        # A near-identical resize may hash to distance 0, but 100% is reserved for exact copies.
        assert 90 <= pair["similarity"] <= 99 and pair["exact"] is False

        dismissed = client.post(
            "/api/duplicates/dismiss", json={"file_a_id": pair["a"]["id"], "file_b_id": pair["b"]["id"]}
        )
        assert dismissed.status_code == 200
        assert client.get("/api/duplicates").json()["pairs"] == []


@pytest.mark.parametrize("percent,distance", [(100, 0), (50, 128), (0, 256)])
def test_similarity_percent_scale(percent, distance):
    assert duplicates.similarity_percent(distance) == percent
