"""Tests for `app/model_quality.py` (user request -- one quality indicator
per model from the user's own behaviour). The pure scoring is checked on the
worked examples from the design (`docs/model-quality-indicator.md`), then the
gathering from the real tables.
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import text

from app import model_quality, tag_lab_feedback


def _inputs(lab=None, quick=None, likes=0, dislikes=0, voted=0, ignored=0, legacy=0, bench=None):
    def origin(values):
        return {"runs": 0, "kept": 0, "removed": 0, "added": 0, **(values or {})}

    return {
        "lab": origin(lab), "quick": origin(quick), "likes": likes, "dislikes": dislikes,
        "voted_unapplied_runs": voted, "ignored_runs": ignored, "legacy_skipped": legacy,
        "bench": {"files": 0, "tp": 0, "fp": 0, "fn": 0, **(bench or {})},
    }


def test_no_data_has_no_score():
    quality = model_quality.compute_quality(_inputs())
    assert quality["score"] is None and quality["level"] == "none" and quality["confidence"] == 0


def test_one_perfect_run_is_damped_and_low_confidence():
    quality = model_quality.compute_quality(_inputs(lab={"runs": 1, "kept": 6}))
    assert quality["score"] == 67 and quality["level"] == "mid" and quality["confidence"] == 1


def test_many_runs_with_sixty_percent_kept():
    quality = model_quality.compute_quality(
        _inputs(lab={"runs": 50, "kept": 240, "removed": 160, "added": 100})
    )
    assert quality["score"] == 69 and quality["confidence"] == 3


def test_rare_model_with_only_likes_stays_middling():
    quality = model_quality.compute_quality(_inputs(likes=5, voted=1))
    assert quality["score"] == 56 and quality["confidence"] == 1


def test_user_added_tags_cost_only_half():
    heavy = model_quality.compute_quality(_inputs(lab={"runs": 40, "kept": 180, "removed": 20, "added": 160}))
    assert heavy["score"] == 77 and heavy["level"] == "good"


def test_model_suggesting_everything_scores_bad():
    quality = model_quality.compute_quality(_inputs(lab={"runs": 40, "kept": 120, "removed": 280}))
    assert quality["score"] == 46 and quality["level"] == "bad"


def test_quick_runs_weigh_less_than_lab_runs():
    lab = model_quality.compute_quality(_inputs(lab={"runs": 5, "kept": 10, "removed": 30}))
    quick = model_quality.compute_quality(_inputs(quick={"runs": 5, "kept": 10, "removed": 30}))
    assert quick["score"] > lab["score"]  # same outcome, less evidence -> closer to neutral 50


def test_confidence_steps():
    assert [model_quality.confidence_for(n) for n in (0, 1, 2, 3, 9, 10, 99)] == [0, 1, 1, 2, 2, 3, 3]


# --- gathering ---------------------------------------------------------------


def _run(engine, origin="lab", model="m1", n_suggested=2):
    run_id = str(uuid.uuid4())
    suggested = [{"tag_id": f"t{i}", "display_name": f"t{i}", "score": 80} for i in range(n_suggested)]
    tag_lab_feedback.record_run(engine, run_id, "openrouter", model, "file-1", suggested, origin=origin)
    return run_id


def test_unknown_model_has_no_score(engine):
    assert model_quality.quality_for(engine, "openrouter", "nobody")["score"] is None


def test_votes_on_applied_runs_are_not_double_counted(engine):
    run_id = _run(engine)
    tag_lab_feedback.set_tag_vote(engine, run_id, "t0", "t0", -1)
    tag_lab_feedback.record_apply(engine, run_id, ["t1"])  # t0 removed, t1 kept
    inputs = model_quality.gather_inputs(engine, "openrouter", "m1")
    assert inputs["dislikes"] == 0 and inputs["voted_unapplied_runs"] == 0
    assert inputs["lab"] == {"runs": 1, "kept": 1, "removed": 1, "added": 0}


def test_votes_on_unapplied_runs_count_and_silent_runs_are_ignored(engine):
    voted, _silent = _run(engine), _run(engine)
    tag_lab_feedback.set_tag_vote(engine, voted, "t0", "t0", 1)
    inputs = model_quality.gather_inputs(engine, "openrouter", "m1")
    assert inputs["likes"] == 1 and inputs["voted_unapplied_runs"] == 1 and inputs["ignored_runs"] == 1


def test_legacy_apply_without_counts(engine):
    unchanged, edited = _run(engine, n_suggested=3), _run(engine)
    with engine.begin() as conn:
        for run_id, flag in ((unchanged, 1), (edited, 0)):
            conn.execute(
                text("INSERT INTO tag_lab_applies (run_id, unchanged, created_at) VALUES (:r, :u, 'x')"),
                {"r": run_id, "u": flag},
            )
    inputs = model_quality.gather_inputs(engine, "openrouter", "m1")
    assert inputs["lab"] == {"runs": 1, "kept": 3, "removed": 0, "added": 0}
    assert inputs["legacy_skipped"] == 1


def test_quick_origin_goes_to_its_own_bucket_and_stats_expose_quality(engine):
    run_id = _run(engine, origin="quick")
    tag_lab_feedback.record_apply(engine, run_id, ["t0", "t1", "t9"])
    stats = tag_lab_feedback.get_model_stats(engine, "openrouter", "m1")
    assert stats["quality"]["attempts"] == 1
    assert model_quality.gather_inputs(engine, "openrouter", "m1")["quick"]["added"] == 1


def _bench(engine, model, file_id, truth, scores, tp, fp, fn):
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO tag_benchmark_results
                    (provider_type, model_name, file_id, threshold, truth_json, scores_json,
                     true_positive, false_positive, false_negative, precision_value, recall_value,
                     f1_value, created_at)
                VALUES ('openrouter', :m, :f, 50, :truth, :scores, :tp, :fp, :fn, 0, 0, 0, 'x')
                """
            ),
            {"m": model, "f": file_id, "truth": json.dumps(truth), "scores": json.dumps(scores),
             "tp": tp, "fp": fp, "fn": fn},
        )


def test_benchmark_tag_nobody_found_is_not_a_miss(engine):
    truth = ["a", "b"]  # "b" is found by none of the three models
    _bench(engine, "m1", "f", truth, {"a": 90, "b": 0}, 1, 0, 1)
    _bench(engine, "m2", "f", truth, {"a": 10, "b": 0}, 0, 0, 2)
    _bench(engine, "m3", "f", truth, {"a": 90, "b": 0}, 1, 0, 1)
    assert model_quality.gather_inputs(engine, "openrouter", "m1")["bench"] == {"files": 1, "tp": 1, "fp": 0, "fn": 0}
    assert model_quality.gather_inputs(engine, "openrouter", "m2")["bench"]["fn"] == 1


def test_benchmark_with_fewer_than_three_models_keeps_all_misses(engine):
    _bench(engine, "m1", "f", ["a", "b"], {"a": 90, "b": 0}, 1, 0, 1)
    _bench(engine, "m2", "f", ["a", "b"], {"a": 90, "b": 0}, 1, 0, 1)
    assert model_quality.gather_inputs(engine, "openrouter", "m1")["bench"]["fn"] == 1
