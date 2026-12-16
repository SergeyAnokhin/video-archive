"""One quality indicator per (provider_type, model_name) from the user's own
behaviour (user request: the picker showed too many separate percentages --
likes, unchanged, edited, runs -- and none of them said "is this model good",
nor how much data stood behind it).

Everything is counted in **tags** and reduced to the usual precision / recall
/ F1 pair, the same scale the tag-tuning benchmark (`app/tag_benchmark.py`)
already uses:

* precision -- of what the model suggested, how much the user kept;
* recall    -- of what the user wanted, how much the model found.

Signals (weights in `_W_*`):

| source                          | precision hits / misses  | recall found / missed        |
|---------------------------------|--------------------------|------------------------------|
| Tag Lab apply                   | kept / removed  x1       | kept x1 / added x0.5         |
| quick tagging outcome           | kept / removed  x0.5     | kept x0.5 / added x0.25      |
| likes / dislikes on runs that   | like / dislike  x1       | -                            |
| were never applied              |                          |                              |
| legacy apply "unchanged" (no    | every suggested tag kept | every suggested tag found    |
| counts stored)                  |                          |                              |
| tuning benchmark                | matched / extra  x1      | matched / missed x1 (tags no |
|                                 |                          | model found are not a miss)  |

Why these choices:

* Tags the user adds are only half a miss (a quarter for quick tagging): some
  of them a model cannot see in a few frames at all.
* Votes on *applied* runs are not counted -- the same tag being kept or
  removed is already there; counting both would punish one mistake twice.
* Quick tagging is recorded straight after the run, so silence looks like
  agreement; it therefore weighs half.
* Not counted at all: applied runs with edits recorded before kept/removed/
  added existed (their detail is unknown), runs nobody reacted to, and the
  personal star rating (a separate, manual signal).
* Use itself does not raise the score, only the *confidence* (attempts).

Small samples are damped by `PRIOR` pseudo-tags of "50 %" on each side, so one
perfect run reads as "fine, too early to tell" rather than "excellent".
"""

from __future__ import annotations

import json

from sqlalchemy import text

PRIOR = 6
_W_QUICK = 0.5
_W_ADDED_LAB = 0.5
_W_ADDED_QUICK = 0.25
# A truth tag counts as "too hard" for a file only when at least this many
# models were benchmarked on it and none of them found it.
HARD_TAG_MIN_MODELS = 3

GOOD_AT = 70
MID_AT = 50


def confidence_for(attempts: int) -> int:
    """0 = no data, 1 = 1-2 attempts, 2 = 3-9, 3 = 10+."""
    if attempts <= 0:
        return 0
    if attempts < 3:
        return 1
    return 2 if attempts < 10 else 3


def compute_quality(inputs: dict) -> dict:
    """Pure scoring from the counters `gather_inputs()` collects."""
    lab, quick, bench = inputs["lab"], inputs["quick"], inputs["bench"]
    likes, dislikes = inputs["likes"], inputs["dislikes"]

    hits = lab["kept"] + _W_QUICK * quick["kept"] + likes + bench["tp"]
    misses = lab["removed"] + _W_QUICK * quick["removed"] + dislikes + bench["fp"]
    found = lab["kept"] + _W_QUICK * quick["kept"] + bench["tp"]
    missed = _W_ADDED_LAB * lab["added"] + _W_ADDED_QUICK * quick["added"] + bench["fn"]

    attempts = lab["runs"] + quick["runs"] + inputs["voted_unapplied_runs"] + bench["files"]
    detail = {
        "tags_kept": lab["kept"] + quick["kept"],
        "tags_removed": lab["removed"] + quick["removed"],
        "tags_added": lab["added"] + quick["added"],
        "bench_files": bench["files"],
        "ignored_runs": inputs["ignored_runs"],
        "legacy_skipped": inputs["legacy_skipped"],
    }
    if attempts == 0:
        return {"score": None, "level": "none", "confidence": 0, "attempts": 0,
                "precision": None, "recall": None, **detail}

    precision = (hits + PRIOR) / (hits + misses + 2 * PRIOR)
    recall = (found + PRIOR) / (found + missed + 2 * PRIOR)
    f1 = 2 * precision * recall / (precision + recall)
    score = round(f1 * 100)
    level = "good" if score >= GOOD_AT else "mid" if score >= MID_AT else "bad"
    return {
        "score": score,
        "level": level,
        "confidence": confidence_for(attempts),
        "attempts": attempts,
        "precision": round(precision * 100),
        "recall": round(recall * 100),
        **detail,
    }


def _empty_origin() -> dict:
    return {"runs": 0, "kept": 0, "removed": 0, "added": 0}


def _bench_inputs(conn, provider_type: str, model_name: str | None) -> dict:
    """Benchmark counters for the model. A truth tag that none of >=
    `HARD_TAG_MIN_MODELS` benchmarked models found on that file is dropped
    from this model's misses (the tag is probably not visible in frames)."""
    rows = conn.execute(
        text(
            """
            SELECT file_id, provider_type, model_name, threshold, truth_json, scores_json,
                   true_positive, false_positive, false_negative
            FROM tag_benchmark_results
            WHERE file_id IN (
                SELECT file_id FROM tag_benchmark_results
                WHERE provider_type = :provider_type AND model_name IS :model_name
            )
            """
        ),
        {"provider_type": provider_type, "model_name": model_name},
    ).all()
    by_file: dict[str, list] = {}
    for row in rows:
        by_file.setdefault(row.file_id, []).append(row)

    result = {"files": 0, "tp": 0, "fp": 0, "fn": 0}
    for file_rows in by_file.values():
        mine = next(
            (r for r in file_rows if r.provider_type == provider_type and r.model_name == model_name), None
        )
        if mine is None:
            continue
        fn = mine.false_negative
        if len(file_rows) >= HARD_TAG_MIN_MODELS:
            found_by_anyone: set[str] = set()
            for r in file_rows:
                scores = json.loads(r.scores_json)
                found_by_anyone |= {tag_id for tag_id, score in scores.items() if score >= r.threshold}
            hard = [t for t in json.loads(mine.truth_json) if t not in found_by_anyone]
            fn = max(0, fn - len(hard))
        result["files"] += 1
        result["tp"] += mine.true_positive
        result["fp"] += mine.false_positive
        result["fn"] += fn
    return result


def gather_inputs(engine, provider_type: str, model_name: str | None) -> dict:
    params = {"provider_type": provider_type, "model_name": model_name}
    origins = {"lab": _empty_origin(), "quick": _empty_origin()}
    legacy_skipped = 0
    with engine.connect() as conn:
        applies = conn.execute(
            text(
                """
                SELECT r.origin, a.unchanged, a.kept_count, a.removed_count, a.added_count,
                       r.suggested_tags_json
                FROM tag_lab_runs r JOIN tag_lab_applies a ON a.run_id = r.id
                WHERE r.provider_type = :provider_type AND r.model_name IS :model_name
                """
            ),
            params,
        ).all()
        votes = conn.execute(
            text(
                """
                SELECT
                    COUNT(DISTINCT r.id) AS voted_runs,
                    SUM(CASE WHEN f.vote = 1 THEN 1 ELSE 0 END) AS likes,
                    SUM(CASE WHEN f.vote = -1 THEN 1 ELSE 0 END) AS dislikes
                FROM tag_lab_tag_feedback f
                JOIN tag_lab_runs r ON r.id = f.run_id
                LEFT JOIN tag_lab_applies a ON a.run_id = r.id
                WHERE r.provider_type = :provider_type AND r.model_name IS :model_name
                  AND a.run_id IS NULL
                """
            ),
            params,
        ).fetchone()
        unapplied = conn.execute(
            text(
                """
                SELECT COUNT(*) FROM tag_lab_runs r
                LEFT JOIN tag_lab_applies a ON a.run_id = r.id
                WHERE r.provider_type = :provider_type AND r.model_name IS :model_name
                  AND a.run_id IS NULL
                """
            ),
            params,
        ).scalar() or 0
        bench = _bench_inputs(conn, provider_type, model_name)

    for row in applies:
        bucket = origins["quick" if row.origin == "quick" else "lab"]
        if row.kept_count is None:
            # Recorded before kept/removed/added existed: only an exact match
            # is informative (every suggested tag was kept).
            if not row.unchanged:
                legacy_skipped += 1
                continue
            kept, removed, added = len(json.loads(row.suggested_tags_json)), 0, 0
        else:
            kept, removed, added = row.kept_count, row.removed_count or 0, row.added_count or 0
        bucket["runs"] += 1
        bucket["kept"] += kept
        bucket["removed"] += removed
        bucket["added"] += added

    voted_unapplied = votes.voted_runs or 0
    return {
        **origins,
        "likes": votes.likes or 0,
        "dislikes": votes.dislikes or 0,
        "voted_unapplied_runs": voted_unapplied,
        "ignored_runs": max(0, unapplied - voted_unapplied),
        "legacy_skipped": legacy_skipped,
        "bench": bench,
    }


def quality_for(engine, provider_type: str, model_name: str | None) -> dict:
    return compute_quality(gather_inputs(engine, provider_type, model_name))


__all__ = ["compute_quality", "gather_inputs", "quality_for", "confidence_for"]
