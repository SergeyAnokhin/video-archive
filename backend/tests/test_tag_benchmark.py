"""Tag tuning benchmark (user request): hand-picked tags vs. what each model
returns. Pure match maths, then `run_benchmark()` with the provider stubbed
(no network), the one-row-per-(model, file) upsert, that it never leaves a
Tag Lab run or file tags behind, and the stats it feeds.
"""

from __future__ import annotations

import shutil

import pytest
from sqlalchemy import text

from app import provider_entries, tag_benchmark, tag_lab, tag_lab_feedback
from app import tags as tags_service
from app.providers import registry
from app.providers.base import UsageInfo
from app.scan import scan_source

from .conftest import make_image

ffmpeg_missing = shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None


# --- compute_match -----------------------------------------------------------


def test_match_counts_only_tags_at_or_above_threshold():
    match = tag_benchmark.compute_match({"a", "b"}, {"a": 90, "b": 40, "c": 60, "d": 5}, threshold=50)
    assert match["matched_ids"] == ["a"]
    assert match["extra_ids"] == ["c"]
    assert match["missed_ids"] == ["b"]
    assert match["precision"] == 0.5 and match["recall"] == 0.5 and match["f1"] == 0.5


def test_model_that_scores_everything_high_gets_low_f1():
    # The motivating case: it "found" every tag, but not because it understood.
    scores = {tag: 70 for tag in "abcdefghij"}
    match = tag_benchmark.compute_match({"a"}, scores, threshold=50)
    assert match["recall"] == 1.0
    assert match["precision"] == 0.1
    assert match["f1"] < 0.2


def test_no_suggestions_gives_zero_not_a_crash():
    match = tag_benchmark.compute_match({"a"}, {"a": 10}, threshold=50)
    assert (match["precision"], match["recall"], match["f1"]) == (0.0, 0.0, 0.0)


def test_perfect_match():
    assert tag_benchmark.compute_match({"a", "b"}, {"a": 80, "b": 99, "c": 0}, 50)["f1"] == 1.0


# --- run_benchmark -----------------------------------------------------------


def _entry(engine, model="bench-model"):
    return provider_entries.create_entry(
        engine,
        {"provider_type": "openrouter", "display_name": model, "enabled": True, "api_key": "sk-test",
         "vision_model": model},
    )


def _image_file_id(engine, source) -> str:
    make_image(source["root"] / "photo.jpg")
    scan_source(engine, source["id"], source["root"])
    with engine.connect() as conn:
        return conn.execute(text("SELECT id FROM files WHERE relative_path = 'photo.jpg'")).fetchone().id


@pytest.fixture()
def stub_scores(monkeypatch):
    """Scores by vocabulary position, set per test through `.scores`."""
    state = {"scores": [90, 10, 80]}

    def fake(engine, entry, images, tags, **_kwargs):
        assert any("Beach — " in tag for tag in tags), "descriptions must reach the provider"
        return list(state["scores"]), UsageInfo(tokens_in=1000, tokens_out=12, cost_usd=0.002, raw_text="[]")

    monkeypatch.setattr(registry, "score_tags_with_entry", fake)
    return state


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_run_benchmark_scores_stores_and_writes_nothing_else(engine, source, stub_scores):
    entry = _entry(engine)
    beach = tags_service.create_tag(engine, {"display_name": "Beach", "description": "Sand and sea"})
    snow = tags_service.create_tag(engine, {"display_name": "Snow"})
    dog = tags_service.create_tag(engine, {"display_name": "Dog"})
    file_id = _image_file_id(engine, source)

    result = tag_benchmark.run_benchmark(engine, file_id, entry["id"], [beach["id"], dog["id"]])

    # Vocabulary order is Beach, Dog, Snow (alphabetical) -> scores 90, 10, 80:
    # Beach picked+suggested, Snow suggested but not picked, Dog picked but not suggested.
    assert [t["tag_id"] for t in result["matched"]] == [beach["id"]]
    assert [t["tag_id"] for t in result["extra"]] == [snow["id"]]
    assert [t["tag_id"] for t in result["missed"]] == [dog["id"]]
    assert result["cost_usd"] == 0.002 and result["tokens_in"] == 1000
    assert result["raw_response"] == "[]" and result["duration_ms"] >= 0
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM tag_lab_runs")).scalar() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM file_tags")).scalar() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM tag_benchmark_results")).scalar() == 1


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_rerunning_same_model_on_same_file_replaces_its_row(engine, source, stub_scores):
    entry = _entry(engine)
    beach = tags_service.create_tag(engine, {"display_name": "Beach", "description": "Sand and sea"})
    tags_service.create_tag(engine, {"display_name": "Snow"})
    file_id = _image_file_id(engine, source)

    tag_benchmark.run_benchmark(engine, file_id, entry["id"], [beach["id"]])
    stub_scores["scores"] = [0, 0, 0]
    tag_benchmark.run_benchmark(engine, file_id, entry["id"], [beach["id"]])

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT f1_value FROM tag_benchmark_results")).all()
    assert [row.f1_value for row in rows] == [0.0]


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_stats_include_benchmark_average_and_untried_models_have_none(engine, source, stub_scores):
    entry = _entry(engine)
    beach = tags_service.create_tag(engine, {"display_name": "Beach", "description": "Sand and sea"})
    tags_service.create_tag(engine, {"display_name": "Snow"})
    file_id = _image_file_id(engine, source)
    tag_benchmark.run_benchmark(engine, file_id, entry["id"], [beach["id"]])

    stats = tag_lab_feedback.get_model_stats(engine, "openrouter", "bench-model")
    assert stats["bench_files"] == 1 and stats["bench_f1"] == 1.0
    assert stats["runs_total"] == 0
    assert [s["model_name"] for s in tag_lab_feedback.get_all_model_stats(engine)] == ["bench-model"]

    other = tag_lab_feedback.get_model_stats(engine, "openrouter", "never-run")
    assert other["bench_files"] == 0 and other["bench_f1"] is None


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_truth_outside_vocabulary_is_rejected(engine, source, stub_scores):
    entry = _entry(engine)
    tags_service.create_tag(engine, {"display_name": "Beach", "description": "Sand and sea"})
    file_id = _image_file_id(engine, source)

    with pytest.raises(tag_lab.TagLabError) as excinfo:
        tag_benchmark.run_benchmark(engine, file_id, entry["id"], ["no-such-tag"])
    assert excinfo.value.code == "benchmark_truth_empty"


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_provider_failure_keeps_the_raw_reply_and_stores_nothing(engine, source, monkeypatch):
    from app.providers.base import ProviderError

    def failing(engine, entry, images, tags, **_kwargs):
        raise ProviderError("blocked by safety filter", raw_text="I cannot help", raw_full_response={"finish": "SAFETY"})

    monkeypatch.setattr(registry, "score_tags_with_entry", failing)
    entry = _entry(engine)
    beach = tags_service.create_tag(engine, {"display_name": "Beach"})
    file_id = _image_file_id(engine, source)

    with pytest.raises(tag_lab.TagLabError) as excinfo:
        tag_benchmark.run_benchmark(engine, file_id, entry["id"], [beach["id"]])

    assert excinfo.value.raw_response == "I cannot help"
    assert excinfo.value.raw_full_response == {"finish": "SAFETY"}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM tag_benchmark_results")).scalar() == 0


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_estimate_scales_with_vocabulary(engine, source):
    for name in ("Beach", "Snow", "Dog"):
        tags_service.create_tag(engine, {"display_name": name})
    file_id = _image_file_id(engine, source)

    estimate = tag_benchmark.estimate_request(engine, file_id)

    assert estimate["image_count"] == 1
    assert estimate["images"][0]["data_url"].startswith("data:image/jpeg;base64,")
    assert "Beach" in estimate["prompt"]
    assert estimate["tokens_in"] > 0 and estimate["tokens_out"] >= 16
