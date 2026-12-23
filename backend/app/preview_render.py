"""Rendering of the two preview artifacts: the JPEG collage
(`render_collage()`) written next to its video, and the small looping MP4
(`render_animation()`) shown on library tiles.

Takes already-extracted frames (`app/preview_frames.py`) and already-assigned
tiles (`app/preview.py`); does no frame selection of its own, and uses ffmpeg
only to encode the MP4.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path

import cv2
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app import conversion

JPEG_QUALITY = 85
MARGIN_PX = 6
GAP_PX = 4
# File-name caption, drawn over the top-left of the grid (chat 2026-10-26):
# white with a black outline so it reads on both light and dark frames. Size
# is 3x Pillow's default font (10px), which was unreadable on a large canvas.
CAPTION_FONT_SIZE_PX = 30
CAPTION_STROKE_PX = 3
CAPTION_PADDING_PX = 12
CAPTION_COLOR = (255, 255, 255)
CAPTION_STROKE_COLOR = (0, 0, 0)

ANIMATED_MAX_WIDTH = 640
# Constant H.264 quality: about a seventh of the size of the 64-color GIF it
# replaced, with no banding or dithering.
ANIMATED_CRF = 26
ANIMATED_FPS = 25
# Default "how long each position is shown" (Preview Settings
# `animated_segment_seconds`, user request): still-frame hold time in
# "frame" mode, sampled-clip length in "clip" mode. Matches the fixed hold
# time the animated preview used before this was configurable.
ANIMATED_DEFAULT_SEGMENT_SECONDS = 0.45
# "clip" source mode: frames-per-second sampled from the short video segment
# at each position, and a hard cap on how many frames one segment can
# contribute (guards against a pathologically long `segment_seconds`).
CLIP_SAMPLE_FPS = 8.0
CLIP_MAX_FRAMES = 24
# Crossfade transition (Preview Settings `animated_transition`, user
# request): a fixed number of alpha-blended frames inserted between
# consecutive segments, each held briefly, instead of a hard cut.
CROSSFADE_STEPS = 5
CROSSFADE_FRAME_SECONDS = 0.04

def _cover_resize(image: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Resize+center-crop to fill the target box without distortion (like
    CSS `object-fit: cover`)."""
    src_w, src_h = image.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w, new_h = max(1, round(src_w * scale)), max(1, round(src_h * scale))
    resized = image.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def format_timestamp(seconds: float) -> str:
    """`m:ss`, or `h:mm:ss` from one hour on (time from the video's start)."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _draw_timestamps(canvas: Image.Image, stamps: list[tuple[str, float, float]], size: int) -> None:
    """White labels with a small blurred drop shadow (so they read on both
    light and dark frames). The shadow is drawn once for all labels into a
    mask, blurred, and composited as black before the white text goes on."""
    font = ImageFont.load_default(size)
    pad = max(4, round(size * 0.4))
    offset = max(1, round(size / 14))
    shadow_mask = Image.new("L", canvas.size, 0)
    shadow_draw = ImageDraw.Draw(shadow_mask)
    for label, left, bottom in stamps:
        position = (round(left) + pad, round(bottom) - pad)
        shadow_draw.text((position[0] + offset, position[1] + offset), label, fill=255, font=font, anchor="ld")
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(max(1.0, size / 14)))
    # Doubling the blurred mask keeps the shadow dense despite the blur.
    shadow_mask = shadow_mask.point(lambda value: min(255, value * 2))
    canvas.paste((0, 0, 0), (0, 0), shadow_mask)

    draw = ImageDraw.Draw(canvas)
    for label, left, bottom in stamps:
        draw.text((round(left) + pad, round(bottom) - pad), label, fill=CAPTION_COLOR, font=font, anchor="ld")


def render_collage(
    images: list,
    tiles: list[dict],
    caption: str,
    dest_path: Path,
    *,
    width: int,
    height: int,
    grid_rows: int,
    grid_cols: int,
    quality: int = JPEG_QUALITY,
    timestamps: list[float] | None = None,
    timestamp_size: int = 0,
) -> None:
    """Compose `images[i]` into `tiles[i]`'s cell on a `width` x `height`
    black canvas (the layout preset's `canvas_width`/`canvas_height`); the grid
    fills the full height and the caption is overlaid on the top-left corner
    (Specification §9.2.1). `tiles`/`images` must be the same length and in
    matching order.

    `timestamps[i]` (seconds from the video's start, same order as `tiles`)
    is labelled in the bottom-left corner of tile *i* when `timestamp_size`
    (font px) is above 0: white text with a soft drop shadow."""
    canvas = Image.new("RGB", (width, height), (0, 0, 0))

    grid_area_width = width - 2 * MARGIN_PX
    grid_area_height = height - 2 * MARGIN_PX
    cell_w = (grid_area_width - (grid_cols - 1) * GAP_PX) / grid_cols
    cell_h = (grid_area_height - (grid_rows - 1) * GAP_PX) / grid_rows
    stamps: list[tuple[str, float, float]] = []  # (label, tile left, tile bottom)

    for index, (tile, image_bgr) in enumerate(zip(tiles, images)):
        x = MARGIN_PX + tile["col"] * (cell_w + GAP_PX)
        y = MARGIN_PX + tile["row"] * (cell_h + GAP_PX)
        w = tile["span"] * cell_w + (tile["span"] - 1) * GAP_PX
        h = tile["span"] * cell_h + (tile["span"] - 1) * GAP_PX

        pil_image = Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB))
        fitted = _cover_resize(pil_image, max(1, round(w)), max(1, round(h)))
        canvas.paste(fitted, (round(x), round(y)))
        if timestamp_size > 0 and timestamps is not None and index < len(timestamps):
            stamps.append((format_timestamp(timestamps[index]), x, y + h))

    if stamps:
        _draw_timestamps(canvas, stamps, timestamp_size)

    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(CAPTION_FONT_SIZE_PX)
    # `anchor="la"` pins the text's left/ascender corner, so the padding is
    # measured to the glyphs' top regardless of the file name's letters.
    draw.text(
        (MARGIN_PX + CAPTION_PADDING_PX, MARGIN_PX + CAPTION_PADDING_PX),
        caption,
        fill=CAPTION_COLOR,
        font=font,
        anchor="la",
        stroke_width=CAPTION_STROKE_PX,
        stroke_fill=CAPTION_STROKE_COLOR,
    )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(dest_path, format="JPEG", quality=quality)


# --- animated preview -------------------------------------------------------


def _write_mp4(input_args: list[str], dest_path: Path, filters: list[str], frames: Iterable[bytes] = ()) -> None:
    """Encodes `input_args` (a file, or raw `frames` piped to stdin) as a small
    muted H.264 loop any browser can play inline."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    args = [
        conversion.ffmpeg_path() or "ffmpeg", "-y", "-loglevel", "error", *input_args,
        # The matrix is stated both to the converter and in the file, so the
        # colours do not depend on what a player assumes for a small picture.
        "-vf", ",".join([*filters, "scale=out_color_matrix=bt709:out_range=tv", "format=yuv420p"]),
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-an", "-c:v", "libx264", "-preset", "medium", "-crf", str(ANIMATED_CRF), "-movflags", "+faststart",
        str(dest_path),
    ]
    process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for frame in frames:
            process.stdin.write(frame)
    except OSError:
        pass  # ffmpeg quit early: its own message below says why
    _, stderr = process.communicate()
    if process.returncode != 0:
        dest_path.unlink(missing_ok=True)
        message = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Could not encode the animated preview: {message[-500:] or process.returncode}")


def render_animation(
    images: list,
    dest_path: Path,
    aspect_ratio: float,
    *,
    max_width: int = ANIMATED_MAX_WIDTH,
    segment_seconds: float = ANIMATED_DEFAULT_SEGMENT_SECONDS,
    transition: str = "cut",
    segment_sizes: list[int] | None = None,
) -> None:
    """Compose frames into a small looping MP4 for library tiles — a lighter,
    lower-fidelity companion to the JPEG collage. Each frame is cover-cropped
    to `aspect_ratio` (user request), same as the collage's tiles, so a
    native-ratio source video never appears letterboxed inside the
    fixed-ratio preview slot. `max_width` comes from `preview_settings.py`'s
    `gif_max_width`.

    `images` is a flat, already-ordered list of frames; `segment_sizes`
    (user request, animated-preview source mode) optionally groups them into
    consecutive "positions" -- e.g. a burst of frames sampled from one short
    clip in "clip" mode -- so each position's frames together fill
    `segment_seconds` regardless of how many frames represent it. When
    omitted, every image is its own one-frame segment ("frame" mode).
    `transition="crossfade"` inserts a few alpha-blended frames between
    consecutive positions instead of a hard cut."""
    # H.264 with 4:2:0 colour needs even sides.
    target_w = max(2, max_width // 2 * 2)
    target_h = max(2, round(target_w / aspect_ratio / 2) * 2)
    fitted_frames = []
    for image_bgr in images:
        if image_bgr is None:
            continue
        pil_image = Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB))
        fitted_frames.append(_cover_resize(pil_image, target_w, target_h))
    if not fitted_frames:
        return

    if segment_sizes is None:
        segment_sizes = [1] * len(fitted_frames)

    segments = []
    cursor = 0
    for size in segment_sizes:
        if size <= 0:
            continue
        segments.append(fitted_frames[cursor : cursor + size])
        cursor += size
    if not segments:
        return

    def timed_frames() -> Iterator[tuple[Image.Image, float]]:
        for index, segment in enumerate(segments):
            for frame in segment:
                yield frame, segment_seconds / len(segment)
            if transition == "crossfade" and index < len(segments) - 1:
                for step in range(1, CROSSFADE_STEPS + 1):
                    alpha = step / (CROSSFADE_STEPS + 1)
                    yield Image.blend(segment[-1], segments[index + 1][0], alpha), CROSSFADE_FRAME_SECONDS

    def constant_rate_frames() -> Iterator[bytes]:
        # The end of each frame is rounded, not its length, so the error never
        # adds up over a long loop. A repeated frame costs next to nothing.
        elapsed = 0.0
        written = 0
        for frame, seconds in timed_frames():
            elapsed += seconds
            repeats = max(round(elapsed * ANIMATED_FPS), 1) - written
            if repeats > 0:
                written += repeats
                data = frame.tobytes()
                for _ in range(repeats):
                    yield data

    _write_mp4(
        ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{target_w}x{target_h}", "-r", str(ANIMATED_FPS), "-i", "-"],
        dest_path, [], constant_rate_frames(),
    )


def convert_gif_to_mp4(gif_path: Path, dest_path: Path) -> None:
    """A GIF preview as the MP4 `render_animation()` would write."""
    _write_mp4(["-i", str(gif_path)], dest_path, [f"fps={ANIMATED_FPS}", "crop=trunc(iw/2)*2:trunc(ih/2)*2"])
