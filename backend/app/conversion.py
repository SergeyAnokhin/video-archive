"""ffmpeg conversion + validation helpers (Specification §7-8, Tech Stack).

Building blocks used by the `convert` job handler (`app/jobs/convert.py`):
probing a source file with ffprobe, building the ffmpeg command for a
profile, running the encode, and validating the result before it is ever
allowed to replace or preserve-alongside a source file.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

# Short codec names used in profiles/variants -> (ffmpeg encoder, ffprobe-reported codec name).
_CODEC_INFO = {
    "h265": ("libx265", "hevc"),
    "h264": ("libx264", "h264"),
    "vp9": ("libvpx-vp9", "vp9"),
    "av1": ("libaom-av1", "av1"),
}

# (video_codec, hardware_accel) -> ffmpeg hw encoder name. Only pairs with a
# real, reasonably reliable hw encoder are listed; any pair absent here (e.g.
# ("av1", "vaapi") -- av1_vaapi support is inconsistent across Intel
# media-driver versions) falls back to the software encoder in
# resolve_encoder() below.
_HW_CODEC_INFO: dict[tuple[str, str], str] = {
    ("h264", "qsv"): "h264_qsv",
    ("h265", "qsv"): "hevc_qsv",
    ("vp9", "qsv"): "vp9_qsv",
    ("av1", "qsv"): "av1_qsv",
    ("h264", "vaapi"): "h264_vaapi",
    ("h265", "vaapi"): "hevc_vaapi",
    ("vp9", "vaapi"): "vp9_vaapi",
}


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_path() -> str | None:
    return shutil.which("ffprobe")


def probe_media(path: Path) -> dict | None:
    """Run ffprobe and return format/video-stream info, or None if the file
    isn't a recognizable media file (or ffprobe isn't available)."""
    probe_bin = ffprobe_path()
    if not probe_bin:
        return None

    try:
        result = subprocess.run(
            [
                probe_bin,
                "-v", "error",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            # ffprobe's JSON output is always UTF-8, regardless of the
            # OS console codepage (e.g. cp1252 on many Windows setups) that
            # `text=True` would otherwise decode with by default -- that
            # mismatch previously raised UnicodeDecodeError inside
            # subprocess's stdout reader thread for any source path
            # containing non-Latin-1 characters (e.g. Cyrillic filenames),
            # silently truncating `result.stdout` to None/empty and making
            # a perfectly valid video look "not probeable".
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if result.returncode != 0:
        return None

    try:
        data = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        # TypeError covers `result.stdout` coming back `None`/empty despite
        # a 0 exit code (e.g. a genuinely unparseable probe).
        return None

    video_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    video_stream = video_streams[0] if video_streams else None
    fmt = data.get("format", {})

    bit_rate = fmt.get("bit_rate") or (video_stream.get("bit_rate") if video_stream else None)

    return {
        "has_video_stream": video_stream is not None,
        "width": video_stream.get("width") if video_stream else None,
        "height": video_stream.get("height") if video_stream else None,
        "video_codec_name": video_stream.get("codec_name") if video_stream else None,
        "pix_fmt": video_stream.get("pix_fmt") if video_stream else None,
        "format_name": fmt.get("format_name"),
        "duration": float(fmt["duration"]) if fmt.get("duration") else None,
        # The video stream's own length: the container's is that of its longest
        # stream, which can be the audio (see `video_duration()`).
        "video_duration": _stream_duration(video_stream),
        "bit_rate": int(bit_rate) if bit_rate else None,
        # Container-level metadata (carries the conversion marker, see
        # `app/conversion_marker.py`).
        "tags": fmt.get("tags") or {},
    }


def _stream_duration(stream: dict | None) -> float | None:
    """A stream's length in seconds; Matroska/WebM report it as a
    `DURATION` tag (`HH:MM:SS.fraction`) instead of a field."""
    if not stream:
        return None
    try:
        if stream.get("duration"):
            return float(stream["duration"])
    except ValueError:
        pass
    for key, value in (stream.get("tags") or {}).items():
        if key.lower().startswith("duration"):
            return _parse_ffmpeg_out_time(value)
    return None


def video_duration(info: dict | None) -> float | None:
    """How long the picture lasts, `None` when the file does not say."""
    info = info or {}
    return info.get("video_duration") or info.get("duration")


def source_date_args(source_info: dict | None) -> list[str]:
    """`-metadata` arguments that carry over the source's `creation_time`
    (when the video was shot): ffmpeg drops it from every file it writes."""
    for key, value in ((source_info or {}).get("tags") or {}).items():
        if key.lower() == "creation_time" and value:
            return ["-metadata", f"creation_time={value}"]
    return []


def effective_max_dimension(source_info: dict | None, configured_max: int | None) -> int | None:
    """Resizing only applies when the source exceeds the configured maximum
    dimension (Specification §7)."""
    if not configured_max or not source_info:
        return None
    width = source_info.get("width")
    height = source_info.get("height")
    if not width or not height:
        return None
    if max(width, height) <= configured_max:
        return None
    return configured_max


def has_hw_mapping(video_codec: str, hardware_accel: str) -> bool:
    return (video_codec, hardware_accel) in _HW_CODEC_INFO


def resolve_encoder(video_codec: str, hardware_accel: str = "off") -> str:
    """Resolve the actual ffmpeg encoder name for a (codec, backend) pair.
    Callers are responsible for only passing a hardware_accel value that a
    prior availability probe (app/hardware_accel.py) confirmed works on this
    host -- this function does no I/O and never fails, it just falls back to
    the software encoder for any (codec, backend) pair with no hw mapping."""
    if hardware_accel and hardware_accel != "off":
        hw_encoder = _HW_CODEC_INFO.get((video_codec, hardware_accel))
        if hw_encoder:
            return hw_encoder
    encoder, _ = _CODEC_INFO.get(video_codec, (video_codec, video_codec))
    return encoder


def quality_args(encoder: str, crf: int) -> list[str]:
    """The constant-quality flag for `encoder`. Intel QSV encoders do not
    know `-crf` (ffmpeg accepts and silently ignores it, so every CRF produced
    the same default-bitrate file); their equivalent is `-global_quality`
    (ICQ mode), which sits on the same 1-51 scale and, measured against
    libx265, gives a comparable size/quality at the same number."""
    if encoder.endswith("_qsv"):
        return ["-global_quality", str(crf)]
    return ["-crf", str(crf)]


def ffprobe_codec_name(video_codec: str) -> str:
    """The codec name ffprobe reports for a profile's short `video_codec`
    (e.g. `h265` -> `hevc`)."""
    _, codec_name = _CODEC_INFO.get(video_codec, (video_codec, video_codec))
    return codec_name


def build_ffmpeg_command(
    input_path: Path,
    output_path: Path,
    *,
    video_codec: str,
    crf: int,
    drop_audio: bool,
    max_dimension: int | None = None,
    extra_encoder_args: list[str] | None = None,
    hardware_accel: str = "off",
    decode_hw: bool = True,
    source_pix_fmt: str | None = None,
    preset: str | None = None,
    clip_start: float | None = None,
    clip_duration: float | None = None,
    metadata_args: list[str] | None = None,
) -> list[str]:
    """`metadata_args` (`app/conversion_marker.py::metadata_args()`) are extra
    `-metadata key=value` pairs written into the output container.

    `clip_start`/`clip_duration` (tuning preview fragments) encode only
    that stretch of the source: `-ss`/`-t` go before `-i`, which is
    frame-accurate when re-encoding, so the clip's first frame is the
    original's frame at `clip_start` and the two can be played in sync.

    `decode_hw=True` (the default, post-V1, user request) hardware-decodes
    the source whenever available, same automatic-no-setting-needed
    reasoning `app/preview.py`'s frame extraction already uses: unlike
    `hardware_accel` (the ENCODER, gated behind a per-profile setting
    because of a real quality/size trade-off), decode output is
    bit-identical to software decode, so there's nothing to trade off.
    `decode_hw=False` is for `app/jobs/convert.py::_encode_and_validate`'s
    software-encoder retry after a hardware encode failure -- ruling out
    hardware decode as a variable too on that second attempt.
    `source_pix_fmt` (`probe_media()["pix_fmt"]`) picks the format decoded
    frames are downloaded in, see `hardware_decode.download_format()`."""
    # Local import: `app.hardware_decode` imports `ffmpeg_path` from this
    # module, so a module-level import here would be circular.
    from app import hardware_decode as hw_decode

    encoder = resolve_encoder(video_codec, hardware_accel)
    decode_backend = hw_decode.decode_backend_for(source_pix_fmt) if decode_hw else None

    args = [ffmpeg_path() or "ffmpeg", "-y", *hw_decode.hwaccel_input_args(decode_backend)]
    if clip_start:
        args += ["-ss", f"{clip_start:g}"]
    if clip_duration:
        args += ["-t", f"{clip_duration:g}"]
    args += ["-i", str(input_path), "-c:v", encoder, *quality_args(encoder, crf)]

    # `-preset` is x264/x265/vpx software-encoder vocabulary; hardware
    # encoders (qsv/vaapi) either don't accept it or use a different preset
    # scale, so only apply it when we resolved to the software encoder.
    if preset and not has_hw_mapping(video_codec, hardware_accel):
        args += ["-preset", preset]

    filters = []
    if decode_backend:
        # Same "Impossible to convert between the formats" failure
        # `app/preview.py`'s frame extraction hit for mjpeg output applies
        # here too: a hw-decoded frame comes back in a GPU-specific surface
        # format that no downstream filter or software encoder can consume
        # directly without this download step first (verified there against
        # a real file: identical pixel output to software decode).
        filters.append(f"hwdownload,format={hw_decode.download_format(source_pix_fmt)}")
    if max_dimension:
        # Shrink only the larger side, preserve aspect ratio, keep both
        # dimensions even (required by libx265/libx264 4:2:0 encoding).
        filters.append(
            f"scale='if(gt(iw,ih),min(iw,{max_dimension}),-2)':'if(gt(iw,ih),-2,min(ih,{max_dimension}))'"
        )
    if filters:
        args += ["-vf", ",".join(filters)]

    if drop_audio:
        args.append("-an")
    else:
        args += ["-c:a", "copy"]

    if extra_encoder_args:
        args += extra_encoder_args

    args += list(metadata_args or [])
    args += container_flags(output_path, bool(metadata_args))

    args.append(str(output_path))
    return args


def container_flags(output_path: Path, with_metadata: bool) -> list[str]:
    """Muxer flags for `output_path`'s container. mp4: the moov atom goes to
    the front of the file so the embedded player can start playback after
    fetching just the first Range request instead of needing the tail of the
    file first (user report: long stall before playback starts over the
    streaming proxy); `use_metadata_tags` is what lets the mp4 muxer keep
    custom `-metadata` keys (the conversion marker) at all. No-op for
    containers other than mp4."""
    if output_path.suffix.lower() == ".mp4":
        return ["-movflags", "+faststart+use_metadata_tags" if with_metadata else "+faststart"]
    return []


def _parse_ffmpeg_out_time(value: str) -> float | None:
    """Parses `-progress`'s `out_time=HH:MM:SS.ffffff` line into seconds."""
    try:
        hours, minutes, seconds = value.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except (ValueError, AttributeError):
        return None


def is_crash_exit_code(returncode: int | None) -> bool:
    """True when `returncode` indicates ffmpeg was killed by an unhandled
    exception/signal rather than exiting on its own -- Windows unhandled SEH
    exceptions (e.g. `STATUS_DLL_INIT_FAILED`, 0xC0000142, seen crashing a
    QSV hardware-decode attempt) come back as NTSTATUS values (0xC000xxxx,
    or 0x8000xxxx for a breakpoint; `Popen.returncode` reports the raw
    `GetExitCodeProcess` DWORD unsigned); POSIX reports death-by-signal as a
    negative returncode. The top bit alone is not enough: on an ordinary
    failure recent ffmpeg versions exit with their negative error code, which
    Windows reports as e.g. 0xFFFFFFEA (-22, invalid argument)."""
    return returncode is not None and (returncode < 0 or returncode >> 16 in (0x8000, 0xC000))


def run_ffmpeg(
    args: list[str],
    timeout: int = 3600,
    *,
    duration: float | None = None,
    on_progress: Callable[[float], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_exit_code: Callable[[int | None], None] | None = None,
) -> tuple[bool, str]:
    """Run an ffmpeg command; returns (success, stderr tail for diagnostics).

    Runs via `Popen` with `-progress pipe:1 -nostats` instead of a single
    blocking `subprocess.run()` so two things become possible (post-V1, user
    request): `on_progress(percent)` is called as the encode advances
    (parsed from the `out_time=` lines against `duration` in seconds) so a
    live progress bar can move within a single file's encode instead of only
    jumping between files; and `should_stop()`, polled between progress
    lines, lets a cooperative cancel/pause request kill an in-flight encode
    right away instead of only being noticed once ffmpeg finishes on its own
    (previously the only way out of a stuck encode was the force-cancel path
    in `app/jobs/service.py::cancel_job`). `on_exit_code(returncode)`, called
    only for a genuine non-zero ffmpeg exit (never on cancel/timeout, which
    aren't ffmpeg's own doing), lets a caller distinguish a real process
    crash (see `is_crash_exit_code()`) from an ordinary ffmpeg-level
    failure -- `app/jobs/convert.py` uses it to stop offering hardware
    decode for the rest of the run after it crashes the process outright."""
    # `-progress pipe:1` is a global option -- inserted right after the
    # binary so it applies regardless of where the caller's own args end.
    popen_args = [args[0], "-progress", "pipe:1", "-nostats", *args[1:]]
    try:
        # See probe_media()'s comment: ffmpeg's stderr log can echo the
        # source path, so decoding it against the OS console codepage
        # instead of UTF-8 risks the same reader-thread crash for
        # non-Latin-1 filenames.
        process = subprocess.Popen(
            popen_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        return False, str(exc)

    stderr_tail: list[str] = []

    def _drain_stderr() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            stderr_tail.append(line.rstrip("\n"))
            del stderr_tail[:-10]

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    deadline = time.monotonic() + timeout
    stopped = False
    timed_out = False
    assert process.stdout is not None
    for line in process.stdout:
        line = line.strip()
        if on_progress and duration and line.startswith("out_time="):
            out_time_seconds = _parse_ffmpeg_out_time(line.split("=", 1)[1])
            if out_time_seconds is not None:
                on_progress(min(100.0, out_time_seconds / duration * 100))
        if should_stop is not None and should_stop():
            stopped = True
            process.terminate()
            break
        if time.monotonic() > deadline:
            timed_out = True
            process.kill()
            break

    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)
    stderr_thread.join(timeout=5)

    if stopped:
        return False, "Cancelled."
    if timed_out:
        return False, f"ffmpeg timed out after {timeout}s"
    if process.returncode != 0:
        if on_exit_code is not None:
            on_exit_code(process.returncode)
        tail = "\n".join(stderr_tail[-10:])
        return False, tail or f"ffmpeg exited with code {process.returncode}"
    if on_progress:
        on_progress(100.0)
    return True, ""


# How much shorter than its source a full encode may be before it counts as cut
# off: container headers round, and a last frame's length is a guess.
MAX_SHORTFALL_SECONDS = 2.0
MAX_SHORTFALL_RATIO = 0.005


def validate_converted_output(
    path: Path, *, video_codec: str, container: str, source_info: dict | None = None
) -> tuple[bool, str]:
    """Lightweight validation pass (Specification §8.1): existence, non-zero
    size, ffprobe-recognized media, expected video stream, and expected
    container/codec combination. Deliberately avoids full decode playback.

    `source_info` (the source's `probe_media()`, for an encode of the whole
    file) adds a length check: ffmpeg exits successfully after encoding only
    the readable part of a damaged or half-copied source, and that output must
    never replace the original.
    """
    if not path.exists():
        return False, "Output file does not exist."
    if path.stat().st_size == 0:
        return False, "Output file is empty."

    info = probe_media(path)
    if info is None:
        return False, "Output is not recognized as a valid media file by ffprobe."
    if not info["has_video_stream"]:
        return False, "Output has no video stream."

    if path.suffix.lstrip(".").lower() != container.lower():
        return False, f"Output extension does not match expected container: {container}."

    expected_codec_name = ffprobe_codec_name(video_codec)
    if info["video_codec_name"] != expected_codec_name:
        return False, (
            f"Output video codec ({info['video_codec_name']}) does not match "
            f"expected codec ({expected_codec_name})."
        )

    source_seconds = video_duration(source_info)
    if source_seconds:
        output_seconds = video_duration(info) or 0.0
        if source_seconds - output_seconds > max(MAX_SHORTFALL_SECONDS, source_seconds * MAX_SHORTFALL_RATIO):
            return False, (
                f"Output is shorter than the source ({output_seconds:.1f}s instead of {source_seconds:.1f}s): "
                "the source file is probably damaged or incomplete."
            )

    return True, ""


def encode_variant_suffix(profile: dict, overrides: dict) -> str:
    """Build the `<params>` part of `<basename>.variant-<params>.mp4`
    (Specification §8.3), e.g. `d1000-crf28`, `h264-d1000-crf28` or `qsv-crf28`."""
    parts: list[str] = []

    codec = overrides.get("video_codec", profile["video_codec"])
    if codec != profile["video_codec"]:
        parts.append(codec)

    # Encoder engine, only when it differs from the profile's: `cpu` for the
    # software encoder, otherwise the hardware backend's own name.
    profile_hw = profile.get("hardware_accel") or "off"
    hardware = overrides.get("hardware_accel", profile_hw)
    if hardware != profile_hw:
        parts.append("cpu" if hardware == "off" else hardware)

    max_dimension = overrides.get("max_dimension", profile.get("max_dimension"))
    if max_dimension:
        parts.append(f"d{max_dimension}")
    elif "max_dimension" in overrides and profile.get("max_dimension"):
        # Explicit 0 = "keep the source size" against a profile that limits it.
        parts.append("dsrc")

    crf = overrides.get("crf", profile["crf"])
    parts.append(f"crf{crf}")

    preset = overrides.get("preset", profile.get("preset"))
    if preset and preset != profile.get("preset"):
        parts.append(f"preset-{preset}")

    return "-".join(parts)
