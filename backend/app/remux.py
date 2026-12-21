"""The `-c copy` rewrite behind the `embed_metadata` job, shared by the backend
(local run) and the remote worker, so a file remuxed on either is judged by the
same command and the same checks.

Video and audio bytes are copied untouched: only the container is rewritten
(with the conversion marker and tags added), so quality cannot change.
"""

from __future__ import annotations

from pathlib import Path

from app import conversion, conversion_marker

# A remux shifts a few container bytes around, nothing more. Anything outside
# this window means ffmpeg dropped or duplicated a stream: keep the original.
MIN_SIZE_RATIO = 0.9
MAX_SIZE_RATIO = 1.1
DURATION_TOLERANCE_SECONDS = 1.0


def build_command(source: Path | str, output: Path, metadata_args: list[str]) -> list[str]:
    return [
        conversion.ffmpeg_path() or "ffmpeg", "-y", "-i", str(source),
        "-map", "0:v", "-map", "0:a?", "-c", "copy",
        *metadata_args,
        *conversion.container_flags(output, True),
        str(output),
    ]


def check_output(
    source_info: dict, source_size: int, output_info: dict | None, output_size: int, format_size
) -> str | None:
    """What is wrong with the remuxed output, or `None` when it is safe to
    swap in for the source. `format_size` renders byte counts for the message."""
    if output_info is None or not output_info.get("has_video_stream"):
        return "output is not a valid video"
    if output_info.get("video_codec_name") != source_info.get("video_codec_name"):
        return "video codec changed"
    source_duration, output_duration = source_info.get("duration"), output_info.get("duration")
    if source_duration and output_duration and abs(source_duration - output_duration) > DURATION_TOLERANCE_SECONDS:
        return f"duration changed ({source_duration:.1f}s -> {output_duration:.1f}s)"
    if source_size and not (MIN_SIZE_RATIO <= output_size / source_size <= MAX_SIZE_RATIO):
        return f"size changed too much ({format_size(source_size)} -> {format_size(output_size)})"
    if conversion_marker.read_marker(output_info) is None:
        return "marker is missing from the output"
    return None
