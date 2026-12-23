"""The conversion marker stored inside a video's own metadata
(`app/conversion_marker.py`): the pure format, the real ffmpeg round trip
(written by a conversion, read back by ffprobe and by the mp4 header fast
path), the "file says converted, database says not" skip, the
`embed_metadata` job for files converted before markers existed, and tag
merging. The ffmpeg-backed tests are skipped when ffmpeg isn't on PATH.
"""

from __future__ import annotations

import shutil

import pytest
from sqlalchemy import text

from app import conversion, conversion_marker, conversion_profiles, conversion_settings, mp4_probe, tags
from app.jobs import convert, embed_metadata, service
from app.scan import scan_source
from app.sources import SourceAccess
from app.sources.local_backend import LocalBackend

from .conftest import SHOT_AT, SHOT_AT_TIMESTAMP, make_dated_video, make_video

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not on PATH",
)

PARAMS = {
    "video_codec": "h265", "crf": 22, "preset": "medium", "hardware_accel": "qsv",
    "drop_audio": True, "max_dimension": 720, "extra_encoder_args": ["-tag:v", "hvc1"],
}


# --- format (no ffmpeg) --------------------------------------------------------


def test_marker_round_trip_keeps_awkward_values():
    text_value = conversion_marker.build_marker("Mobile; 720p = small", PARAMS, encoder="hevc_qsv")
    marker = conversion_marker.parse_marker(text_value)

    assert marker["profile"] == "Mobile; 720p = small"
    assert (marker["codec"], marker["enc"], marker["crf"]) == ("h265", "hevc_qsv", "22")
    assert (marker["audio"], marker["maxdim"], marker["extra"]) == ("drop", "720", "-tag:v hvc1")
    assert marker["at"].endswith("Z")
    assert "stamped" not in marker


def test_marker_without_time_and_stamped_flag():
    assert "at" not in conversion_marker.parse_marker(conversion_marker.build_marker("P", PARAMS, with_time=False))
    assert conversion_marker.parse_marker(conversion_marker.build_marker("P", PARAMS, stamped=True))["stamped"] == "1"


def test_parse_marker_rejects_foreign_values():
    assert conversion_marker.parse_marker(None) is None
    assert conversion_marker.parse_marker("") is None
    assert conversion_marker.parse_marker("some other comment") is None


def test_tags_value_round_trip_and_clamping():
    value = conversion_marker.build_tags_value(
        [
            {"name": "a, b|c", "score": 87, "provider": "gemini"},
            {"name": "plain", "score": 100, "provider": None},
        ]
    )
    parsed = conversion_marker.parse_tags_value(value)

    assert parsed == [
        {"name": "a, b|c", "score": 87, "provider": "gemini"},
        {"name": "plain", "score": 100, "provider": None},
    ]
    assert conversion_marker.build_tags_value([]) is None
    assert conversion_marker.parse_tags_value("x|999|m")[0]["score"] == 100
    assert conversion_marker.parse_tags_value("x|oops")[0]["score"] == 100


# --- helpers --------------------------------------------------------------------


def _profile(engine, **overrides) -> dict:
    data = {"name": "Marker Profile", "video_codec": "h265", "container": "mp4", "crf": 30, "drop_audio": True}
    data.update(overrides)
    return conversion_profiles.create_profile(engine, data)


def _row(engine, rel: str):
    with engine.connect() as conn:
        return conn.execute(text("SELECT * FROM files WHERE relative_path = :rel"), {"rel": rel}).fetchone()


def _run(engine, job_type: str, runner, scope_type: str, scope_ref, parameters: dict) -> dict:
    job = service.create_job(engine, job_type, scope_type, scope_ref, parameters)
    service.start_job(engine, job["id"])
    status, message = runner(engine, job)
    service.finish_job(engine, job["id"], status, message)
    return service.get_job(engine, job["id"])


def _convert(engine, file_id: str, profile_id: str, **extra) -> dict:
    return _run(
        engine, "convert", convert.run_convert_job, "file", file_id,
        {"file_id": file_id, "profile_id": profile_id, "mode": "production", **extra},
    )


@pytest.fixture(autouse=True)
def _no_size_gate(engine):
    # A toy clip barely shrinks, and the marker itself costs a few hundred bytes.
    conversion_settings.update_settings(engine, {"min_size_reduction_percent": 0})


def _tag(engine, file_id: str, name: str) -> None:
    tags.assign_file_tag(engine, file_id, tags.get_or_create_tag(engine, name)["id"])


def _file_tag_names(engine, file_id: str) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tc.display_name FROM file_tags ft JOIN tag_catalog tc ON tc.id = ft.tag_id "
                "WHERE ft.file_id = :id"
            ),
            {"id": file_id},
        ).all()
    return {row.display_name for row in rows}


# --- real ffmpeg ------------------------------------------------------------------


@needs_ffmpeg
def test_conversion_writes_marker_and_tags_readable_by_ffprobe_and_header_probe(engine, source):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _profile(engine)
    row = _row(engine, "clips/clip.mp4")
    _tag(engine, row.id, "Beach")

    job = _convert(engine, row.id, profile["id"])
    assert job["status"] == "completed"

    path = source["root"] / "clips" / "clip.mp4"
    marker = conversion_marker.read_marker(conversion.probe_media(path))
    assert marker["profile"] == "Marker Profile"
    assert marker["enc"] == "libx265"
    assert marker["crf"] == "30"
    assert [t["name"] for t in conversion_marker.read_embedded_tags(conversion.probe_media(path))] == ["Beach"]

    # The SMB-friendly header-only path sees the very same thing.
    access = SourceAccess(LocalBackend(source["root"]), "local")
    fast = mp4_probe.probe_media(access, "clips/clip.mp4", path.stat().st_size)
    assert conversion_marker.read_marker(fast) == marker
    assert [t["name"] for t in conversion_marker.read_embedded_tags(fast)] == ["Beach"]


@needs_ffmpeg
def test_file_marked_converted_is_skipped_even_when_database_has_no_record(engine, source):
    """The reported double conversion: converted elsewhere, this database
    never heard of it."""
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _profile(engine)
    row = _row(engine, "clips/clip.mp4")
    assert _convert(engine, row.id, profile["id"])["status"] == "completed"
    converted_size = (source["root"] / "clips" / "clip.mp4").stat().st_size

    # Another database: same file on disk, no conversion record.
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE files SET converted_at = NULL, last_conversion_profile_id = NULL WHERE id = :id"),
            {"id": row.id},
        )
    job = _convert(engine, row.id, profile["id"])

    items = service.get_job_items(engine, job["id"])
    assert items[0]["status"] == "skipped"
    assert "Already converted" in items[0]["message"]
    assert (source["root"] / "clips" / "clip.mp4").stat().st_size == converted_size
    healed = _row(engine, "clips/clip.mp4")
    assert healed.converted_at is not None
    assert healed.last_conversion_profile_id == profile["id"]


@needs_ffmpeg
def test_marked_file_is_recognised_from_the_header_without_downloading_it(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _profile(engine)
    row = _row(engine, "clips/clip.mp4")
    assert _convert(engine, row.id, profile["id"])["status"] == "completed"
    with engine.begin() as conn:
        conn.execute(text("UPDATE files SET converted_at = NULL WHERE id = :id"), {"id": row.id})

    # The convert job's download passes `on_copy_start`; the in-place read a
    # ranged probe does on a local source does not.
    downloads = []
    real_local_copy = SourceAccess.local_copy

    def spy(self, rel_path, **kwargs):
        if kwargs.get("on_copy_start") is not None:
            downloads.append(rel_path)
        return real_local_copy(self, rel_path, **kwargs)

    monkeypatch.setattr(SourceAccess, "local_copy", spy)
    job = _convert(engine, row.id, profile["id"])

    assert service.get_job_items(engine, job["id"])[0]["status"] == "skipped"
    assert downloads == []


@needs_ffmpeg
def test_unmarked_file_is_still_converted(engine, source):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    row = _row(engine, "clips/clip.mp4")

    job = _convert(engine, row.id, _profile(engine)["id"])

    assert service.get_job_items(engine, job["id"])[0]["status"] == "completed"


@needs_ffmpeg
def test_embed_metadata_job_stamps_known_converted_files_without_reencoding(engine, source):
    make_video(source["root"] / "clips" / "old.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _profile(engine, name="Old Profile", video_codec="h264")
    row = _row(engine, "clips/old.mp4")
    _tag(engine, row.id, "Dog")
    with engine.begin() as conn:  # converted before markers existed: DB knows, file does not
        conn.execute(
            text("UPDATE files SET converted_at = '2026-01-01T00:00:00+00:00', last_conversion_profile_id = :p WHERE id = :id"),
            {"p": profile["id"], "id": row.id},
        )
    path = source["root"] / "clips" / "old.mp4"
    before = conversion.probe_media(path)
    assert conversion_marker.read_marker(before) is None

    job = _run(engine, "embed_metadata", embed_metadata.run_embed_metadata_job, "source", None, {"path": ""})

    assert job["status"] == "completed"
    after = conversion.probe_media(path)
    marker = conversion_marker.read_marker(after)
    assert marker["profile"] == "Old Profile"
    assert marker["stamped"] == "1"
    assert [t["name"] for t in conversion_marker.read_embedded_tags(after)] == ["Dog"]
    # Remux only: same codec, resolution and duration.
    assert (after["video_codec_name"], after["width"], after["height"]) == (
        before["video_codec_name"], before["width"], before["height"],
    )
    assert after["duration"] == pytest.approx(before["duration"], abs=0.1)
    assert _row(engine, "clips/old.mp4").size_bytes == path.stat().st_size

    # A second run has nothing left to rewrite.
    again = _run(engine, "embed_metadata", embed_metadata.run_embed_metadata_job, "source", None, {"path": ""})
    assert service.get_job_items(engine, again["id"])[0]["status"] == "skipped"


@needs_ffmpeg
def test_embed_metadata_keeps_the_recording_date(engine, source):
    path = source["root"] / "clips" / "old.mp4"
    make_dated_video(path)
    scan_source(engine, source["id"], source["root"])
    with engine.begin() as conn:
        conn.execute(text("UPDATE files SET converted_at = '2026-01-01T00:00:00+00:00'"))

    job = _run(engine, "embed_metadata", embed_metadata.run_embed_metadata_job, "source", None, {"path": ""})

    assert job["status"] == "completed"
    info = conversion.probe_media(path)
    assert conversion_marker.read_marker(info) is not None
    assert info["tags"]["creation_time"] == SHOT_AT
    assert path.stat().st_mtime == SHOT_AT_TIMESTAMP


def test_embed_metadata_does_not_download_an_already_marked_file(engine, source, monkeypatch):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _profile(engine)
    row = _row(engine, "clips/clip.mp4")
    assert _convert(engine, row.id, profile["id"])["status"] == "completed"
    path = source["root"] / "clips" / "clip.mp4"
    marked_size = path.stat().st_size

    # The job's download passes `on_copy_progress`; a local source's in-place
    # ranged probe does not.
    downloads = []
    real_local_copy = SourceAccess.local_copy

    def spy(self, rel_path, **kwargs):
        if kwargs.get("on_copy_progress") is not None:
            downloads.append(rel_path)
        return real_local_copy(self, rel_path, **kwargs)

    monkeypatch.setattr(SourceAccess, "local_copy", spy)
    job = _run(engine, "embed_metadata", embed_metadata.run_embed_metadata_job, "source", None, {"path": ""})

    assert service.get_job_items(engine, job["id"])[0]["status"] == "skipped"
    assert downloads == []
    assert path.stat().st_size == marked_size


@needs_ffmpeg
def test_embed_metadata_ignores_files_the_database_does_not_call_converted(engine, source):
    make_video(source["root"] / "clips" / "raw.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    path = source["root"] / "clips" / "raw.mp4"
    size = path.stat().st_size

    job = _run(engine, "embed_metadata", embed_metadata.run_embed_metadata_job, "source", None, {"path": ""})

    assert job["total_items"] == 0
    assert path.stat().st_size == size


@needs_ffmpeg
def test_first_probe_adopts_marker_and_merges_tags_but_never_resurrects_removed_ones(engine, source):
    """A file carrying a marker and tags shows up in a database that knows
    nothing about it (restore / second machine)."""
    from app import media_probe

    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    profile = _profile(engine)
    row = _row(engine, "clips/clip.mp4")
    _tag(engine, row.id, "Beach")
    _tag(engine, row.id, "Dog")
    assert _convert(engine, row.id, profile["id"])["status"] == "completed"

    # Forget everything the database knew, keep one tag the user added here.
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM file_tags WHERE file_id = :id"), {"id": row.id})
        conn.execute(
            text(
                "UPDATE files SET converted_at = NULL, last_conversion_profile_id = NULL, "
                "media_probed_at = NULL, width = NULL WHERE id = :id"
            ),
            {"id": row.id},
        )
    _tag(engine, row.id, "Local only")

    access = SourceAccess(LocalBackend(source["root"]), "local")
    fresh = _row(engine, "clips/clip.mp4")
    media_probe.probe_and_cache(
        engine, access, fresh.id, fresh.relative_path, fresh.extension, fresh.size_bytes, fresh.modified_at
    )

    adopted = _row(engine, "clips/clip.mp4")
    assert adopted.converted_at is not None
    assert adopted.last_conversion_profile_id == profile["id"]
    assert _file_tag_names(engine, row.id) == {"Beach", "Dog", "Local only"}
    # Merged tags stay ad-hoc: they never join the AI vocabulary on their own.
    assert not tags.get_or_create_tag(engine, "Beach")["is_ai_vocabulary"]

    # Removing one afterwards is final: the probe is cached, nothing re-merges.
    beach = tags.get_or_create_tag(engine, "Beach")
    tags.remove_file_tag(engine, row.id, beach["id"])
    media_probe.probe_and_cache(
        engine, access, fresh.id, fresh.relative_path, fresh.extension, fresh.size_bytes, fresh.modified_at
    )
    assert "Beach" not in _file_tag_names(engine, row.id)


def test_generated_script_marks_and_skips_marked_files():
    from app.conversion_script import generate_powershell_script

    profile = {
        "name": "Phone 720", "video_codec": "h265", "container": "mp4", "crf": 28, "drop_audio": True,
        "max_dimension": 720, "hardware_accel": "off", "preset": "medium", "extra_encoder_args": None,
    }
    script, _ = generate_powershell_script(profile=profile, overrides=None, root_hint="R", relative_paths=["a.mp4"])

    assert "format_tags=va_conversion" in script
    assert "profile=Phone%20720" in script
    assert "+faststart+use_metadata_tags" in script
    assert "Already converted (marker in file)" in script


# --- conversion ignored for saving too little ----------------------------------------


@needs_ffmpeg
def test_ignored_conversion_still_marks_the_file_so_it_is_not_tried_again(engine, source):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    path = source["root"] / "clips" / "clip.mp4"
    profile = _profile(engine)
    row = _row(engine, "clips/clip.mp4")
    before = conversion.probe_media(path)
    conversion_settings.update_settings(engine, {"min_size_reduction_percent": 90})  

    job = _convert(engine, row.id, profile["id"])

    item = service.get_job_items(engine, job["id"])[0]
    assert item["status"] == "skipped"
    # The original's streams are untouched; only the metadata gained the marker.
    after = conversion.probe_media(path)
    assert (after["video_codec_name"], after["width"], after["height"]) == (
        before["video_codec_name"], before["width"], before["height"],
    )
    marker = conversion_marker.read_marker(after)
    assert marker["skipped"] == "1" and marker["profile"] == "Marker Profile"
    assert float(marker["need"]) == 90
    updated = _row(engine, "clips/clip.mp4")
    assert updated.converted_at is not None
    assert updated.last_conversion_profile_id == profile["id"]
    assert conversion_marker.parse_marker(updated.conversion_marker)["skipped"] == "1"
    api = conversion_marker.to_api(updated.conversion_marker)
    assert api["skipped"] is True and api["crf"] == 30 and api["needed_percent"] == 90

    # Next run: recognised from the file, nothing downloaded or encoded.
    again = _convert(engine, row.id, profile["id"])
    assert "Already converted" in service.get_job_items(engine, again["id"])[0]["message"]


@needs_ffmpeg
def test_ignored_conversion_in_test_mode_only_sets_the_database_flag(engine, source):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    path = source["root"] / "clips" / "clip.mp4"
    row = _row(engine, "clips/clip.mp4")
    original_bytes = path.read_bytes()
    conversion_settings.update_settings(engine, {"min_size_reduction_percent": 90})

    job = _convert(engine, row.id, _profile(engine)["id"], mode="test")

    assert service.get_job_items(engine, job["id"])[0]["status"] == "skipped"
    assert path.read_bytes() == original_bytes
    updated = _row(engine, "clips/clip.mp4")
    assert updated.converted_at is not None
    assert updated.conversion_marker is None


@needs_ffmpeg
def test_media_info_api_exposes_the_stored_marker_fields(engine, source):
    make_video(source["root"] / "clips" / "clip.mp4", size="480x360", duration=1.0)
    scan_source(engine, source["id"], source["root"])
    row = _row(engine, "clips/clip.mp4")
    assert _convert(engine, row.id, _profile(engine)["id"])["status"] == "completed"

    stored = _row(engine, "clips/clip.mp4").conversion_marker
    api = conversion_marker.to_api(stored)

    assert (api["profile"], api["encoder"], api["crf"], api["audio"]) == ("Marker Profile", "libx265", 30, "drop")
    assert api["skipped"] is False and api["stamped"] is False and api["at"]
    assert conversion_marker.to_api(None) is None
    assert conversion_marker.to_api("not ours") is None
