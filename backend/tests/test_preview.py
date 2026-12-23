"""Preview generation tests (Specification §9): timeline sampling, grid
layout geometry/validation, collage rendering, and the `preview` job handler
(file scope, directory scope with skip-processed + folder previews,
excluding test-mode artifacts).

Collage rendering tests run real ffmpeg/ffprobe against tiny synthetic
videos from `conftest.make_video()` (skipped automatically if neither is on
PATH), same as `test_conversion.py`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import text

from app import (
    conversion,
    performance_settings,
    preview,
    preview_frames,
    preview_layouts,
    preview_render,
    preview_settings,
)
from app.jobs import preview as preview_job
from app.jobs import service
from app.media import (
    folder_gif_relative_path,
    folder_mp4_relative_path,
    preview_gif_relative_path,
    preview_mp4_relative_path,
)
from app.sampling import sample_interior_timestamps
from app.scan import scan_source

from .conftest import make_image, make_video

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not on PATH",
)


# --- sampling -----------------------------------------------------------


def test_sample_interior_timestamps_avoids_edges():
    timestamps = sample_interior_timestamps(10.0, 3)
    assert len(timestamps) == 3
    assert timestamps == [2.5, 5.0, 7.5]
    assert timestamps[0] > 0
    assert timestamps[-1] < 10.0


def test_sample_interior_timestamps_edge_cases():
    assert sample_interior_timestamps(10.0, 0) == []
    assert sample_interior_timestamps(0, 3) == []


# --- frame extraction -------------------------------------------------------


def test_extract_frame_image_handles_non_ascii_path(tmp_path):
    """`cv2.imread()` silently returns `None` on Windows when the path
    contains non-ASCII characters; regression test for a real-world failure
    where every frame extraction failed for videos under a Cyrillic-named
    folder."""
    video_dir = tmp_path / "Я умею любить"
    video_dir.mkdir()
    video_path = video_dir / "clip.mp4"
    make_video(video_path, duration=2.0, size="320x240")

    image = preview_frames.extract_frame_image(video_path, 1.0)
    assert image is not None
    assert image.shape[:2] == (240, 320)


def test_extract_frame_image_never_uses_hardware_decode(tmp_path, monkeypatch):
    """A hardware session costs more to open than the one frame it decodes."""
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    monkeypatch.setattr(preview_frames, "_decode_hwaccel_backend", lambda: "qsv")
    calls = _capture_ffmpeg_args(monkeypatch)

    image = preview_frames.extract_frame_image(video_path, 1.0)
    assert image is not None and image.shape[:2] == (240, 320)
    assert len(calls) == 1
    assert "-hwaccel" not in calls[0]


def test_extract_clip_frames_falls_back_to_software_when_hw_decode_fails(tmp_path, monkeypatch):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    monkeypatch.setattr(preview_frames, "_decode_hwaccel_backend", lambda: "qsv")

    real_run = subprocess.run
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if "-hwaccel" in args:
            return subprocess.CompletedProcess(args, returncode=1, stdout=b"", stderr=b"simulated hw failure")
        return real_run(args, **kwargs)

    monkeypatch.setattr(preview_frames.subprocess, "run", fake_run)

    frames = preview_frames.extract_clip_frames(video_path, 1.0, 0.5, fps=8.0)
    assert len(frames) >= 2
    assert len(calls) == 2
    assert "-hwaccel" in calls[0]
    assert "-hwaccel" not in calls[1]


@pytest.mark.parametrize("pix_fmt,download", [("yuv420p10le", "p010le"), ("yuv422p10le", None)])
def test_extract_clip_frames_downloads_hw_frames_in_the_sources_bit_depth(tmp_path, monkeypatch, pix_fmt, download):
    monkeypatch.setattr(preview_frames, "_decode_hwaccel_backend", lambda: "qsv")
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, returncode=1, stdout=b"", stderr=b"")

    monkeypatch.setattr(preview_frames.subprocess, "run", fake_run)

    preview_frames.extract_clip_frames(tmp_path / "movie.mp4", 1.0, 0.5, pix_fmt=pix_fmt)
    filters = calls[0][calls[0].index("-vf") + 1]
    if download:
        assert "-hwaccel" in calls[0] and filters.startswith(f"hwdownload,format={download},")
    else:
        assert len(calls) == 1
        assert "-hwaccel" not in calls[0] and "hwdownload" not in filters


def _capture_ffmpeg_args(monkeypatch):
    real_run = subprocess.run
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return real_run(args, **kwargs)

    monkeypatch.setattr(preview_frames.subprocess, "run", fake_run)
    return calls


def test_extract_frame_image_accurate_mode_omits_noaccurate_seek(tmp_path, monkeypatch):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    calls = _capture_ffmpeg_args(monkeypatch)

    image = preview_frames.extract_frame_image(video_path, 1.0)
    assert image is not None
    assert "-noaccurate_seek" not in calls[0]


def test_extract_frame_image_keyframe_mode_adds_noaccurate_seek(tmp_path, monkeypatch):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    calls = _capture_ffmpeg_args(monkeypatch)

    image = preview_frames.extract_frame_image(video_path, 1.0, seek_mode="keyframe")
    assert image is not None
    assert "-noaccurate_seek" in calls[0]


def test_extract_frame_image_max_width_downscales_and_adds_scale_filter(tmp_path, monkeypatch):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=2.0, size="640x480")
    calls = _capture_ffmpeg_args(monkeypatch)

    image = preview_frames.extract_frame_image(video_path, 1.0, max_width=320)
    assert image is not None
    assert image.shape[1] <= 320
    vf_index = calls[0].index("-vf")
    assert "scale=" in calls[0][vf_index + 1]


def test_extract_clip_frames_keyframe_mode_and_max_width(tmp_path, monkeypatch):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="640x480")
    calls = _capture_ffmpeg_args(monkeypatch)

    # `conftest.make_video()`'s synthetic source is a fixed 5fps/single-keyframe
    # encode -- a short window right at that keyframe (e.g. duration=0.5s used
    # elsewhere in this file) can starve ffmpeg's frame-threaded mjpeg encoder
    # of real frames (observed: "Could not open encoder before EOF", a real
    # ffmpeg quirk reproduced only on this degenerate fixture, not on actual
    # footage -- see manual verification against `test-data/VideoArchive`). A
    # longer window avoids it while still exercising `-noaccurate_seek`.
    frames = preview_frames.extract_clip_frames(video_path, 0.5, 1.5, fps=8.0, seek_mode="keyframe", max_width=320)
    assert len(frames) >= 2
    assert all(frame.shape[1] <= 320 for frame in frames)
    # The last call: the first ones may be the hardware-decode probe.
    assert "-noaccurate_seek" in calls[-1]
    vf_index = calls[-1].index("-vf")
    assert "scale=" in calls[-1][vf_index + 1]


def test_redo_duplicate_frames_reextracts_only_the_collapsed_timestamp(monkeypatch):
    # Regression test (user report, chat 2026-08-05): `seek_mode="keyframe"`'s
    # fast `-noaccurate_seek` occasionally resolves two distinct timestamps
    # to the exact same physical frame, which shows up as a repeated tile in
    # the collage. Verified against real footage in test-data/VideoArchive
    # (two sample points ~1.3s apart, straddling a keyframe boundary, came
    # back byte-identical).
    import numpy as np

    frame_a = np.zeros((4, 4, 3), dtype=np.uint8)
    frame_b = np.full((4, 4, 3), 255, dtype=np.uint8)
    images = [frame_a, frame_a.copy(), frame_b]  # index 1 duplicates index 0
    timestamps = [1.0, 2.0, 3.0]

    calls = []

    def fake_extract(video_path, timestamp, *, seek_mode, max_width=None):
        calls.append((timestamp, seek_mode))
        return np.full((4, 4, 3), 9, dtype=np.uint8)

    monkeypatch.setattr(preview_frames, "extract_frame_image", fake_extract)

    result = preview_frames.redo_duplicate_frames(Path("dummy.mp4"), timestamps, images, max_width=1280)

    assert calls == [(2.0, "accurate")]
    assert np.array_equal(result[0], frame_a)
    assert np.array_equal(result[2], frame_b)
    assert np.array_equal(result[1], np.full((4, 4, 3), 9, dtype=np.uint8))


def test_redo_duplicate_frames_keeps_duplicate_when_retry_fails(monkeypatch):
    import numpy as np

    frame_a = np.zeros((4, 4, 3), dtype=np.uint8)
    images = [frame_a, frame_a.copy()]

    monkeypatch.setattr(preview_frames, "extract_frame_image", lambda *a, **k: None)

    result = preview_frames.redo_duplicate_frames(Path("dummy.mp4"), [1.0, 2.0], images, max_width=1280)

    assert np.array_equal(result[1], frame_a)


def test_generate_file_preview_reextracts_keyframe_seek_duplicates(tmp_path, monkeypatch):
    # Integration-level regression test: simulates the real ffmpeg quirk
    # above (rather than relying on it reproducing reliably in CI) by making
    # every "keyframe" mode extraction collapse onto the same frame, then
    # checks `generate_file_preview()`'s collage frames end up diverse again.
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    layout = _layout_from_preset(preview_layouts._BUILTIN_PRESETS[0])
    dest_path = tmp_path / "movie.jpg"

    real_extract = preview_frames.extract_frame_image

    def collapsing_extract(path, timestamp, *, seek_mode="accurate", max_width=None):
        if seek_mode == "keyframe":
            return real_extract(path, 0.01, seek_mode="accurate", max_width=max_width)
        return real_extract(path, timestamp, seek_mode=seek_mode, max_width=max_width)

    monkeypatch.setattr(preview_frames, "extract_frame_image", collapsing_extract)

    _, images = preview.generate_file_preview(
        video_path, dest_path, layout=layout, frame_seek_mode="keyframe"
    )

    distinct = {img.tobytes() for img in images if img is not None}
    assert len(distinct) > 1


# --- layout geometry ------------------------------------------------------


def test_compute_layout_tiles_fills_grid_completely():
    tiles = preview_layouts.compute_layout_tiles(4, 4, [{"row": 0, "col": 0, "span": 2}])
    assert len(tiles) == 13  # 16 cells - 4 absorbed + 1 enlarged tile itself
    covered = set()
    for tile in tiles:
        for r in range(tile["row"], tile["row"] + tile["span"]):
            for c in range(tile["col"], tile["col"] + tile["span"]):
                assert (r, c) not in covered, "cells must not overlap"
                covered.add((r, c))
    assert covered == {(r, c) for r in range(4) for c in range(4)}


def test_compute_layout_tiles_rejects_overlap():
    with pytest.raises(preview_layouts.LayoutValidationError):
        preview_layouts.compute_layout_tiles(
            4, 4, [{"row": 0, "col": 0, "span": 2}, {"row": 1, "col": 1, "span": 2}]
        )


def test_compute_layout_tiles_rejects_out_of_bounds():
    with pytest.raises(preview_layouts.LayoutValidationError):
        preview_layouts.compute_layout_tiles(4, 4, [{"row": 3, "col": 3, "span": 2}])


def test_compute_layout_tiles_rejects_invalid_span():
    with pytest.raises(preview_layouts.LayoutValidationError):
        preview_layouts.compute_layout_tiles(4, 4, [{"row": 0, "col": 0, "span": 4}])


# --- preset CRUD ----------------------------------------------------------


def test_builtin_presets_are_protected(engine):
    presets = preview_layouts.list_presets(engine)
    builtin = next(p for p in presets if p["is_builtin"])

    with pytest.raises(preview_layouts.PresetProtectedError):
        preview_layouts.update_preset(engine, builtin["id"], {**builtin, "name": "Renamed"})
    with pytest.raises(preview_layouts.PresetProtectedError):
        preview_layouts.delete_preset(engine, builtin["id"])


def test_custom_preset_crud(engine):
    created = preview_layouts.create_preset(
        engine,
        {
            "name": "My Layout",
            "grid_rows": 3,
            "grid_cols": 3,
            "timeline_flow": "column",
            "identity_diversity_enabled": False,
            "layout_definition": [{"row": 0, "col": 0, "span": 2}],
        },
    )
    assert created["is_builtin"] is False

    updated = preview_layouts.update_preset(engine, created["id"], {**created, "name": "Renamed", "is_default": True})
    assert updated["name"] == "Renamed"
    assert updated["is_default"] is True

    assert preview_layouts.delete_preset(engine, created["id"]) is True
    assert preview_layouts.get_preset(engine, created["id"]) is None


# --- collage rendering -----------------------------------------------------


def _layout_from_preset(preset: dict) -> dict:
    return {
        "grid_rows": preset["grid_rows"],
        "grid_cols": preset["grid_cols"],
        "layout_definition": preset["layout_definition"],
        "identity_diversity_enabled": preset.get("identity_diversity_enabled", True),
        "timeline_flow": preset.get("timeline_flow", "row"),
        "canvas_width": preset.get("canvas_width", preview_layouts.DEFAULT_CANVAS_WIDTH),
        "canvas_height": preset.get("canvas_height", preview_layouts.DEFAULT_CANVAS_HEIGHT),
    }


def test_generate_file_preview_writes_jpeg_next_to_video(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    # The collage is rendered at exactly the preset's canvas size.
    layout = {**_layout_from_preset(preview_layouts._BUILTIN_PRESETS[0]), "canvas_width": 1200, "canvas_height": 600}
    dest_path = tmp_path / "movie.jpg"
    animated_path = tmp_path / "movie.preview.mp4"
    preview.generate_file_preview(video_path, dest_path, layout=layout, animated_dest_path=animated_path)

    assert dest_path.exists()
    with Image.open(dest_path) as img:
        assert img.format == "JPEG"
        assert img.size == (1200, 600)
    # The animation shares the collage's shape.
    info = conversion.probe_media(animated_path)
    assert abs(info["width"] / info["height"] - 2.0) < 0.02


def test_generate_file_preview_animation_plays_in_a_browser(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    layout = _layout_from_preset(preview_layouts._BUILTIN_PRESETS[0])
    animated_path = tmp_path / "movie.preview.mp4"
    preview.generate_file_preview(
        video_path, tmp_path / "movie.jpg", layout=layout, animated_dest_path=animated_path
    )

    info = conversion.probe_media(animated_path)
    assert info["video_codec_name"] == "h264"
    assert info["width"] == preview_render.ANIMATED_MAX_WIDTH
    # One still per collage tile, each held for the default time.
    tiles = preview.compute_layout_tiles(layout["grid_rows"], layout["grid_cols"], layout["layout_definition"])
    assert info["duration"] == pytest.approx(len(tiles) * preview_render.ANIMATED_DEFAULT_SEGMENT_SECONDS, abs=0.05)
    # The index comes first, so playback starts before the file has loaded.
    data = animated_path.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")


def test_generate_file_preview_honors_custom_animated_width(tmp_path):
    # User request: the size is configurable (Preview Settings), independent
    # of the JPEG collage's own canvas size. H.264 needs an even width.
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    layout = _layout_from_preset(preview_layouts._BUILTIN_PRESETS[0])
    animated_path = tmp_path / "movie.preview.mp4"
    preview.generate_file_preview(
        video_path, tmp_path / "movie.jpg", layout=layout, animated_dest_path=animated_path, animated_max_width=241
    )

    assert conversion.probe_media(animated_path)["width"] == 240


def test_generate_file_preview_rejects_non_video(tmp_path):
    not_a_video = tmp_path / "notes.txt"
    not_a_video.write_text("hello")

    layout = _layout_from_preset(preview_layouts._BUILTIN_PRESETS[0])
    with pytest.raises(preview.PreviewError):
        preview.generate_file_preview(not_a_video, tmp_path / "notes.jpg", layout=layout)


def test_generate_file_preview_degrades_to_blur_ranking_without_models(tmp_path, monkeypatch):
    """Tech Stack's "must work, with reduced frame-selection quality, if a
    model file is missing" guarantee: force every detector to be unavailable
    (as if opencv/onnxruntime were missing or the model download failed) and
    confirm preview generation still succeeds using blur-score ranking alone.
    """
    from app import detection

    monkeypatch.setattr(detection, "get_face_detector", lambda: None)
    monkeypatch.setattr(detection, "get_person_session", lambda: None)
    monkeypatch.setattr(detection, "get_face_recognizer", lambda: None)

    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    layout = _layout_from_preset(preview_layouts._BUILTIN_PRESETS[0])
    dest_path = tmp_path / "movie.jpg"
    preview.generate_file_preview(video_path, dest_path, layout=layout)

    assert dest_path.exists()
    with Image.open(dest_path) as img:
        assert img.format == "JPEG"


def test_pick_representative_frames_single_uses_best_of_three(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    frames = preview.pick_representative_frames(video_path, 1)
    assert len(frames) == 1


def test_pick_representative_frames_multi_spreads_across_interior(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    frames = preview.pick_representative_frames(video_path, 3)
    assert len(frames) == 3


def test_generate_file_preview_passes_frame_seek_mode_through(tmp_path, monkeypatch):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    layout = _layout_from_preset(preview_layouts._BUILTIN_PRESETS[0])
    dest_path = tmp_path / "movie.jpg"

    seen_modes = []
    real_extract = preview_frames.extract_frame_image

    def spy(video_path, timestamp, **kwargs):
        seen_modes.append(kwargs.get("seek_mode"))
        return real_extract(video_path, timestamp, **kwargs)

    monkeypatch.setattr(preview_frames, "extract_frame_image", spy)

    preview.generate_file_preview(
        video_path, dest_path, layout=layout, frame_seek_mode="accurate"
    )

    assert seen_modes
    assert all(mode == "accurate" for mode in seen_modes)


def _solid_frame(color_bgr, size=(120, 160)):
    import numpy as np

    return np.full((*size, 3), color_bgr, dtype=np.uint8)


def _read_frames(path: Path):
    """Decoded by ffmpeg, which (unlike OpenCV) honours the colour matrix
    stated in the file."""
    import numpy as np

    info = conversion.probe_media(path)
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, info["height"], info["width"], 3)


def test_render_animation_crops_frames_to_aspect_ratio_and_keeps_colours(tmp_path):
    dest_path = tmp_path / "folder-preview.mp4"
    preview_render.render_animation([_solid_frame((40, 90, 200))], dest_path, 19.5 / 9)

    frames = _read_frames(dest_path)
    height, width = frames[0].shape[:2]
    assert abs(width / height - 19.5 / 9) < 0.02
    assert abs(frames[0][height // 2, width // 2].astype(int) - [40, 90, 200]).max() <= 6


def test_render_animation_reports_why_ffmpeg_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(preview_render, "ANIMATED_CRF", "nonsense")
    dest_path = tmp_path / "broken.mp4"
    with pytest.raises(RuntimeError, match="nonsense"):
        preview_render.render_animation([_solid_frame((0, 0, 0))] * 5, dest_path, 4 / 3)
    assert not dest_path.exists()


# --- animated preview: clip source mode + crossfade transition ------------


def test_extract_clip_frames_samples_a_burst(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    frames = preview_frames.extract_clip_frames(video_path, 1.0, 0.5, fps=8.0)
    # ~0.5s at 8fps should yield several frames, not just one still.
    assert len(frames) >= 2
    assert all(frame.shape[:2] == (240, 320) for frame in frames)


def test_pick_representative_segments_frame_mode_matches_single_frames(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    segments = preview.pick_representative_segments(video_path, 3, mode="frame")
    assert len(segments) == 3
    assert all(len(segment) == 1 for segment in segments)


def test_pick_representative_segments_clip_mode_returns_bursts(tmp_path):
    video_path = tmp_path / "movie.mp4"
    make_video(video_path, duration=3.0, size="320x240")

    segments = preview.pick_representative_segments(video_path, 2, mode="clip", segment_seconds=0.5)
    assert len(segments) == 2
    assert all(len(segment) >= 1 for segment in segments)


def test_render_animation_segments_hold_for_configured_duration(tmp_path):
    red, blue = _solid_frame((0, 0, 255)), _solid_frame((255, 0, 0))

    dest_path = tmp_path / "clip-preview.mp4"
    preview_render.render_animation(
        [red] * 7 + [blue] * 3, dest_path, 4 / 3, segment_seconds=0.4, segment_sizes=[7, 3]
    )

    # 0.4 s each at 25 fps, however many frames a segment was sampled with.
    is_red = [frame[60, 80, 2] > 128 for frame in _read_frames(dest_path)]
    assert is_red == [True] * 10 + [False] * 10


def test_render_animation_crossfade_inserts_blended_frames(tmp_path):
    images = [_solid_frame((0, 0, 0)), _solid_frame((255, 255, 255))]

    dest_cut = tmp_path / "cut.mp4"
    preview_render.render_animation(images, dest_cut, 4 / 3, segment_seconds=0.4, transition="cut")
    dest_crossfade = tmp_path / "crossfade.mp4"
    preview_render.render_animation(images, dest_crossfade, 4 / 3, segment_seconds=0.4, transition="crossfade")

    cut, crossfade = _read_frames(dest_cut), _read_frames(dest_crossfade)
    assert len(crossfade) == len(cut) + preview_render.CROSSFADE_STEPS
    blended = [int(frame[60, 80, 0]) for frame in crossfade[10:15]]
    assert blended == sorted(blended) and 20 < blended[0] and blended[-1] < 235


# --- preview job: file scope -----------------------------------------------


def test_preview_job_file_scope_marks_file_previewed(engine, source):
    make_video(source["root"] / "clips" / "movie.mp4", duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    with engine.connect() as conn:
        file_row = conn.execute(text("SELECT * FROM files WHERE relative_path = 'clips/movie.mp4'")).fetchone()

    job = service.create_job(engine, "preview", "file", file_row.id, {"file_id": file_row.id})
    service.start_job(engine, job["id"])
    status, _message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    # Collage lands next to the video on the source; the MP4 lands in the
    # source's technical folder alongside it (`app/media.py`).
    assert (source["root"] / "clips" / "movie.jpg").exists()
    assert (source["root"] / preview_mp4_relative_path("clips/movie.mp4")).exists()

    with engine.connect() as conn:
        updated = conn.execute(text("SELECT * FROM files WHERE id = :id"), {"id": file_row.id}).fetchone()
    assert updated.has_preview_asset == 1
    assert updated.preview_generated_at is not None


# --- preview job: directory scope -----------------------------------------


def test_preview_job_directory_scope_recursive_with_folder_previews(engine, source):
    make_video(source["root"] / "clips" / "a.mp4", duration=2.0, size="320x240")
    make_video(source["root"] / "clips" / "nested" / "b.mp4", duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job["id"])
    status, message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert (source["root"] / "clips" / "a.jpg").exists()
    assert (source["root"] / "clips" / "nested" / "b.jpg").exists()
    assert (source["root"] / folder_mp4_relative_path("")).exists()
    assert (source["root"] / folder_mp4_relative_path("clips")).exists()
    assert (source["root"] / folder_mp4_relative_path("clips/nested")).exists()

    with engine.connect() as conn:
        directories = {
            row.relative_path: bool(row.has_folder_preview)
            for row in conn.execute(text("SELECT relative_path, has_folder_preview FROM directories")).all()
        }
    assert directories[""] is True
    assert directories["clips"] is True
    assert directories["clips/nested"] is True


def test_preview_job_directory_scope_generates_folder_preview_for_images_only(engine, source):
    """User report: a folder containing only standalone images (no videos)
    never got a folder preview at all -- candidate selection was
    filtered to `is_video_supported = 1` only."""
    make_image(source["root"] / "photos" / "a.jpg", color=(200, 0, 0))
    make_image(source["root"] / "photos" / "b.jpg", color=(0, 200, 0))
    scan_source(engine, source["id"], source["root"])

    job = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job["id"])
    status, message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert (source["root"] / folder_mp4_relative_path("photos")).exists()

    with engine.connect() as conn:
        has_preview = conn.execute(
            text("SELECT has_folder_preview FROM directories WHERE relative_path = 'photos'")
        ).scalar()
    assert has_preview == 1


def test_preview_job_skip_processed_rule(engine, source):
    video_path = source["root"] / "clips" / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job1 = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.start_job(engine, job1["id"])
    preview_job.run_preview_job(engine, job1)
    collage = source["root"] / "clips" / "movie.jpg"
    first_mtime = collage.stat().st_mtime

    job2 = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job2["id"])
    status, message = preview_job.run_preview_job(engine, job2)

    assert status == "completed"
    assert "1 skipped" in message
    assert collage.stat().st_mtime == first_mtime


@pytest.mark.parametrize("path_for", [preview_mp4_relative_path, preview_gif_relative_path])
def test_preview_job_skip_processed_adopts_untracked_existing_assets(engine, source, path_for):
    """User report: a collage+animation already sitting on the source (e.g. a
    prior run interrupted after writing the files but before recording it in
    the DB) must be adopted -- flag backfilled -- instead of paid for
    again. One made while animated previews were GIFs counts as well."""
    video_path = source["root"] / "clips" / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    collage = source["root"] / "clips" / "movie.jpg"
    collage.write_bytes(b"not a real jpeg, just needs to exist")
    stray_mtime = collage.stat().st_mtime

    animated = source["root"] / path_for("clips/movie.mp4")
    animated.parent.mkdir(parents=True, exist_ok=True)
    animated.write_bytes(b"not a real animation, just needs to exist")

    with engine.connect() as conn:
        file_row = conn.execute(text("SELECT * FROM files WHERE relative_path = 'clips/movie.mp4'")).fetchone()
    assert file_row.has_preview_asset == 0

    job = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job["id"])
    status, message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert "1 skipped" in message
    assert collage.stat().st_mtime == stray_mtime

    with engine.connect() as conn:
        updated = conn.execute(text("SELECT * FROM files WHERE id = :id"), {"id": file_row.id}).fetchone()
    assert updated.has_preview_asset == 1


def test_preview_job_skip_processed_regenerates_when_animation_missing(engine, source):
    """A file with a collage but no animation (e.g. deleted independently of
    the collage) must not be skipped -- `_process_preview_file()` always
    regenerates both assets together, so a file missing either one gets both
    rewritten rather than permanently leaving the animation missing."""
    video_path = source["root"] / "clips" / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    collage = source["root"] / "clips" / "movie.jpg"
    collage.write_bytes(b"not a real jpeg, just needs to exist")
    stray_mtime = collage.stat().st_mtime

    job = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job["id"])
    status, message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert "1 of 1" in message
    assert collage.stat().st_mtime != stray_mtime
    assert (source["root"] / preview_mp4_relative_path("clips/movie.mp4")).exists()


def test_preview_job_replaces_an_old_gif_with_the_mp4(engine, source):
    make_video(source["root"] / "clips" / "movie.mp4", duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])
    old_gifs = [source["root"] / preview_gif_relative_path("clips/movie.mp4"), source["root"] / folder_gif_relative_path("clips")]
    for gif in old_gifs:
        gif.parent.mkdir(parents=True, exist_ok=True)
        gif.write_bytes(b"gif")

    job = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": False})
    service.start_job(engine, job["id"])
    status, _message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert not any(gif.exists() for gif in old_gifs)
    assert (source["root"] / preview_mp4_relative_path("clips/movie.mp4")).exists()
    assert (source["root"] / folder_mp4_relative_path("clips")).exists()


def test_preview_job_skip_processed_leaves_existing_folder_previews_alone(engine, source):
    """User report: re-running a preview job regenerated every folder preview
    even though they already existed (and the DB flag had been reset by a
    rescan). With skip-processed on, an existing one is kept and the flag
    adopted; with it off, it is rewritten."""
    make_video(source["root"] / "clips" / "movie.mp4", duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job1 = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job1["id"])
    preview_job.run_preview_job(engine, job1)
    folder_preview = source["root"] / folder_mp4_relative_path("clips")
    assert folder_preview.exists()
    first_mtime = folder_preview.stat().st_mtime_ns

    # A fresh scan now sees the preview in the technical folder and keeps the flag.
    scan_source(engine, source["id"], source["root"])
    with engine.connect() as conn:
        flag = conn.execute(text("SELECT has_folder_preview FROM directories WHERE relative_path = 'clips'")).scalar()
    assert flag == 1

    # Even if the flag was lost, the existing preview is adopted, not re-rendered.
    with engine.begin() as conn:
        conn.execute(text("UPDATE directories SET has_folder_preview = 0"))
    job2 = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job2["id"])
    status, message = preview_job.run_preview_job(engine, job2)

    assert status == "completed"
    assert "0 folder preview(s) updated" in message
    assert "already present" in message
    assert folder_preview.stat().st_mtime_ns == first_mtime
    with engine.connect() as conn:
        flag = conn.execute(text("SELECT has_folder_preview FROM directories WHERE relative_path = 'clips'")).scalar()
    assert flag == 1

    job3 = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": False})
    service.start_job(engine, job3["id"])
    status, message = preview_job.run_preview_job(engine, job3)

    assert status == "completed"
    assert folder_preview.stat().st_mtime_ns != first_mtime


def test_preview_job_excludes_test_artifacts(engine, source):
    make_video(source["root"] / "clips" / "movie.mp4", duration=2.0, size="320x240")
    make_video(source["root"] / "clips" / "movie.original.mov", duration=2.0, size="320x240")
    make_video(source["root"] / "clips" / "movie.variant-crf28.mp4", duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.start_job(engine, job["id"])
    status, message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert "1 of 1" in message
    assert not (source["root"] / "clips" / "movie.original.jpg").exists()
    assert not (source["root"] / "clips" / "movie.variant-crf28.jpg").exists()


def test_preview_job_items_and_events_identify_file_by_path(engine, source):
    """User-reported: a stuck preview job gave no way to tell which file it
    was on -- `job_items.item_key` was never set (unlike `rescan`) and no
    event fired until a file finished, so a hung file left no trace at all.
    Both the file-scope and directory-scope code paths now set `item_key` to
    the file's relative path and log a `job_item_started` event before doing
    any work, so the Jobs modal's "current item" line and the job log both
    identify the in-progress file immediately, not only on completion."""
    video_path = source["root"] / "clips" / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.start_job(engine, job["id"])
    status, _ = preview_job.run_preview_job(engine, job)
    assert status == "completed"

    items = service.get_job_items(engine, job["id"])
    assert len(items) == 1
    assert items[0]["item_key"] == "clips/movie.mp4"

    with engine.connect() as conn:
        events = [
            (row.event_type, row.message)
            for row in conn.execute(
                text("SELECT event_type, message FROM app_events WHERE job_id = :id ORDER BY rowid"),
                {"id": job["id"]},
            ).all()
        ]
    event_types = [event_type for event_type, _ in events]
    assert event_types.index("job_item_started") < event_types.index("job_item_completed")
    started_message = next(message for event_type, message in events if event_type == "job_item_started")
    assert "clips/movie.mp4" in started_message


def test_preview_job_logs_per_stage_progress_events(engine, source):
    """User request: a slow preview sat silent between "started" and
    "completed" with no way to tell which stage (probing, frame extraction,
    animation rendering, collage rendering) was actually taking the time. Each
    stage now logs its own `job_item_progress` event, in order, between the
    two."""
    video_path = source["root"] / "clips" / "movie.mp4"
    make_video(video_path, duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job = service.create_job(engine, "preview", "source", None, {"path": ""})
    service.start_job(engine, job["id"])
    status, _ = preview_job.run_preview_job(engine, job)
    assert status == "completed"

    with engine.connect() as conn:
        events = [
            (row.event_type, row.message)
            for row in conn.execute(
                text("SELECT event_type, message FROM app_events WHERE job_id = :id ORDER BY rowid"),
                {"id": job["id"]},
            ).all()
        ]
    event_types = [event_type for event_type, _ in events]
    progress_messages = [message for event_type, message in events if event_type == "job_item_progress"]

    assert event_types.index("job_item_started") < event_types.index("job_item_progress") < event_types.index(
        "job_item_completed"
    )
    assert any("Probed" in message for message in progress_messages)
    assert any("collage frame" in message for message in progress_messages)
    assert any("collage" in message.lower() and "Rendered" in message for message in progress_messages)


# --- parallel processing (post-V1, user request) --------------------------


def test_preview_job_directory_scope_generates_all_across_multiple_batches(engine, source):
    """`parallel_workers=2` against 5 candidate files forces the
    directory-scope loop through three flushed batches (2 + 2 + 1) instead
    of one -- every file must still get its collage/animation and be counted
    exactly once regardless of the batch boundaries."""
    performance_settings.update_settings(engine, {"parallel_workers": 2})
    for i in range(5):
        make_video(source["root"] / "clips" / f"clip_{i}.mp4", duration=2.0, size="320x240")
    scan_source(engine, source["id"], source["root"])

    job = service.create_job(engine, "preview", "source", None, {"path": "", "skip_processed": True})
    service.start_job(engine, job["id"])
    status, message = preview_job.run_preview_job(engine, job)

    assert status == "completed"
    assert "Generated previews for 5 of 5 file(s)" in message
    for i in range(5):
        assert (source["root"] / "clips" / f"clip_{i}.jpg").exists()

    with engine.connect() as conn:
        previewed = conn.execute(
            text("SELECT COUNT(*) FROM files WHERE has_preview_asset = 1")
        ).scalar_one()
    assert previewed == 5


def test_preview_settings_singleton_roundtrip(engine):
    defaults = preview_settings.get_settings(engine)
    assert defaults["gif_max_width"] == preview_settings.DEFAULT_GIF_MAX_WIDTH
    assert defaults["animated_source_mode"] == preview_settings.DEFAULT_ANIMATED_SOURCE_MODE
    assert defaults["animated_segment_seconds"] == preview_settings.DEFAULT_ANIMATED_SEGMENT_SECONDS
    assert defaults["animated_transition"] == preview_settings.DEFAULT_ANIMATED_TRANSITION
    assert defaults["frame_seek_mode"] == preview_settings.DEFAULT_FRAME_SEEK_MODE
    assert defaults["collage_timestamp_size"] == preview_settings.DEFAULT_COLLAGE_TIMESTAMP_SIZE

    updated = preview_settings.update_settings(
        engine,
        {
            "collage_timestamp_size": 0,
            "folder_preview_frame_count": 6,
            "gif_max_width": 320,
            "animated_source_mode": "clip",
            "animated_segment_seconds": 0.8,
            "animated_transition": "crossfade",
            "frame_seek_mode": "accurate",
        },
    )
    assert updated["folder_preview_frame_count"] == 6
    assert updated["gif_max_width"] == 320
    assert updated["animated_source_mode"] == "clip"
    assert updated["animated_segment_seconds"] == 0.8
    assert updated["animated_transition"] == "crossfade"
    assert updated["frame_seek_mode"] == "accurate"
    assert updated["collage_timestamp_size"] == 0
    assert preview_settings.get_settings(engine) == updated


def test_format_timestamp_minutes_seconds_and_hours():
    assert preview_render.format_timestamp(0) == "0:00"
    assert preview_render.format_timestamp(75.9) == "1:15"
    assert preview_render.format_timestamp(3725) == "1:02:05"


def _render_collage_for_test(dest, **kwargs):
    import numpy as np

    image = np.full((90, 160, 3), 128, dtype=np.uint8)
    preview_render.render_collage(
        [image], [{"row": 0, "col": 0, "span": 1, "type": "small"}], "", dest,
        width=320, height=180, grid_rows=1, grid_cols=1, **kwargs,
    )
    return Image.open(dest).convert("RGB")


def test_render_collage_draws_timestamp_only_when_size_is_set(tmp_path):
    plain = _render_collage_for_test(tmp_path / "plain.jpg")
    hidden = _render_collage_for_test(tmp_path / "hidden.jpg", timestamps=[75.0], timestamp_size=0)
    labelled = _render_collage_for_test(tmp_path / "labelled.jpg", timestamps=[75.0], timestamp_size=24)

    assert plain.tobytes() == hidden.tobytes()
    assert plain.tobytes() != labelled.tobytes()
    # The label sits in the bottom-left corner and is white-ish there; the opposite corner is untouched.
    assert max(labelled.crop((0, 120, 120, 180)).convert("L").tobytes()) > 230
    assert labelled.crop((200, 0, 320, 60)).tobytes() == plain.crop((200, 0, 320, 60)).tobytes()


def test_migration_51_moves_canvas_size_into_presets(tmp_path):
    """Runs migrations 1-50 on a fresh database, seeds a pre-51 state (global
    "custom" 16:10 ratio, one custom and one built-in preset), then applies
    migration 51: the custom preset keeps the size it rendered at so far
    (2048 wide, height from the old ratio), the built-in gets the new
    4000x1848 default, and the global ratio columns are gone."""
    from sqlalchemy import create_engine

    from app.migrations import MIGRATIONS

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        for version in range(1, 51):
            for statement in MIGRATIONS[version]:
                conn.execute(text(statement))
        conn.execute(
            text(
                "INSERT INTO preview_settings (id, aspect_ratio, aspect_ratio_custom_width, "
                "aspect_ratio_custom_height, updated_at) VALUES (1, 'custom', 16, 10, 'now')"
            )
        )
        for preset_id, is_builtin in (("custom", 0), ("builtin", 1)):
            conn.execute(
                text(
                    "INSERT INTO preview_layout_presets (id, name, grid_rows, grid_cols, layout_definition, "
                    "is_builtin, created_at, updated_at) VALUES (:id, :id, 4, 4, '[]', :builtin, 'now', 'now')"
                ),
                {"id": preset_id, "builtin": is_builtin},
            )

        for statement in MIGRATIONS[51]:
            conn.execute(text(statement))

        sizes = dict(
            (row.id, (row.canvas_width, row.canvas_height))
            for row in conn.execute(text("SELECT id, canvas_width, canvas_height FROM preview_layout_presets"))
        )
        settings_columns = {row.name for row in conn.execute(text("PRAGMA table_info(preview_settings)"))}

    assert sizes == {"custom": (2048, 1280), "builtin": (4000, 1848)}
    assert not {"aspect_ratio", "aspect_ratio_custom_width", "aspect_ratio_custom_height"} & settings_columns


def test_render_collage_overlays_caption_top_left_on_full_height_grid(tmp_path):
    import numpy as np

    tiles = preview_layouts.compute_layout_tiles(2, 2, [])
    grey = [np.full((120, 160, 3), 128, dtype=np.uint8) for _ in tiles]
    dest = tmp_path / "collage.jpg"
    preview_render.render_collage(
        grey, tiles, "caption.mp4", dest, width=800, height=400, grid_rows=2, grid_cols=2
    )

    with Image.open(dest) as img:
        pixels = np.asarray(img.convert("L"))
    # No caption bar: the grid reaches the bottom edge, so a pixel just above
    # the bottom margin is still frame content, not black.
    assert abs(int(pixels[-12, 200]) - 128) < 12
    # The caption lives in the top-left corner, over the first tile: white
    # glyphs with a black outline on mid-grey.
    corner = pixels[:80, :400]
    assert (corner > 235).any() and (corner < 20).sum() > 200
    # ...and nowhere near the opposite (bottom-right) corner.
    assert not (pixels[-80:, -400:] > 235).any()
