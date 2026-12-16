"""Tag tuning benchmark (user request): the user picks, by hand, which AI-
vocabulary tags belong to one image/video, then runs many models on that file
and sees how closely each model's tags match the hand-picked ones. The result
of every model is stored per (provider_type, model_name, file) so it feeds the
same per-model statistics Tag Lab already shows.

Why a threshold and not "every tag the model scored": some models answer with
a low non-zero score for nearly every tag. Counting those as suggestions would
make them look thorough, so a tag only counts as *suggested* at or above
`threshold` (default 50 of 100). Match quality is then the usual precision /
recall / F1 against the hand-picked set:

* precision -- of the tags the model suggested, how many I also picked;
* recall    -- of the tags I picked, how many the model found;
* F1        -- their harmonic mean, the single "how well did it match" number.

A model that suggests everything has recall 1 but a tiny precision, so a low
F1 -- exactly the case the plain "it returned all tags" reading hides.

The model call is `tag_lab._score_with_entry()`, i.e. one picked entry, no
fallback, nothing written to the file's tags and no `tag_lab_runs` row (a
benchmark call must not count as a never-applied Tag Lab run).
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone

from sqlalchemy import text

from app import tag_lab
from app.tag_lab import TagLabError

DEFAULT_THRESHOLD = 50

# Rough token model, used only for the "this test will cost about..." figure
# shown before anything is sent. Providers tokenize images differently, so it
# is deliberately generic: ~1 token per 750 px of image, ~4 characters per
# text token, and a reply of roughly 2 tokens per tag (a JSON array of ints).
_PIXELS_PER_IMAGE_TOKEN = 750
_CHARS_PER_TEXT_TOKEN = 4
_TOKENS_PER_TAG_REPLY = 2
_MIN_REPLY_TOKENS = 16


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_match(truth_ids: set[str], scores: dict[str, int], threshold: int) -> dict:
    """`scores`: tag_id -> 0..100 for every vocabulary tag the model scored."""
    threshold = max(1, min(100, int(threshold)))
    suggested = {tag_id for tag_id, score in scores.items() if score >= threshold}
    matched = suggested & truth_ids
    precision = len(matched) / len(suggested) if suggested else 0.0
    recall = len(matched) / len(truth_ids) if truth_ids else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "threshold": threshold,
        "matched_ids": sorted(matched),
        "extra_ids": sorted(suggested - truth_ids),
        "missed_ids": sorted(truth_ids - suggested),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def estimate_request(engine, file_id: str) -> dict:
    """What one model call for this file looks like: the sampled images and
    the prompt exactly as every model will receive them, plus an approximate
    token size so the UI can price a whole run before starting it. One call
    on purpose -- building the images (frame sampling) is the slow part, so
    the window asks for them and the estimate together."""
    row = tag_lab._file_row(engine, file_id)
    _images, prompt, images_out, vocabulary, _settings = tag_lab._images_and_prompt(engine, file_id, row)
    image_tokens = sum(
        math.ceil(image["width"] * image["height"] / _PIXELS_PER_IMAGE_TOKEN) for image in images_out
    )
    prompt_tokens = math.ceil(len(prompt) / _CHARS_PER_TEXT_TOKEN)
    return {
        "images": images_out,
        "prompt": prompt,
        "image_count": len(images_out),
        "prompt_chars": len(prompt),
        "tokens_in": image_tokens + prompt_tokens,
        "tokens_out": max(_MIN_REPLY_TOKENS, len(vocabulary) * _TOKENS_PER_TAG_REPLY),
    }


def run_benchmark(
    engine, file_id: str, provider_entry_id: str, truth_tag_ids: list[str], threshold: int = DEFAULT_THRESHOLD
) -> dict:
    """Runs one model on one file and stores how well it matched
    `truth_tag_ids`. Truth ids outside the active AI vocabulary are dropped
    (a model can only be asked about tags it is given)."""
    started = time.monotonic()
    scored = tag_lab._score_with_entry(engine, file_id, provider_entry_id)
    duration_ms = round((time.monotonic() - started) * 1000)
    entry, vocabulary, usage = scored["entry"], scored["vocabulary"], scored["usage"]
    if not entry["vision_model"]:
        raise TagLabError("provider_not_configured", "This entry has no vision model selected.")

    vocabulary_ids = {tag["id"] for tag in vocabulary}
    truth = {tag_id for tag_id in truth_tag_ids if tag_id in vocabulary_ids}
    if not truth:
        raise TagLabError("benchmark_truth_empty", "Pick at least one tag from the AI vocabulary first.")

    scores = {tag["id"]: score for tag, score in zip(vocabulary, scored["scores"])}
    match = compute_match(truth, scores, threshold)
    tokens_in, tokens_out, cost = usage.tokens_in, usage.tokens_out, scored["cost"]

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO tag_benchmark_results
                    (provider_type, model_name, file_id, threshold, truth_json, scores_json,
                     true_positive, false_positive, false_negative, precision_value, recall_value, f1_value,
                     tokens_in, tokens_out, cost_usd, created_at)
                VALUES
                    (:provider_type, :model_name, :file_id, :threshold, :truth, :scores,
                     :tp, :fp, :fn, :precision, :recall, :f1, :tokens_in, :tokens_out, :cost, :now)
                ON CONFLICT(provider_type, model_name, file_id) DO UPDATE SET
                    threshold = :threshold, truth_json = :truth, scores_json = :scores,
                    true_positive = :tp, false_positive = :fp, false_negative = :fn,
                    precision_value = :precision, recall_value = :recall, f1_value = :f1,
                    tokens_in = :tokens_in, tokens_out = :tokens_out, cost_usd = :cost, created_at = :now
                """
            ),
            {
                "provider_type": entry["provider_type"],
                "model_name": entry["vision_model"],
                "file_id": file_id,
                "threshold": match["threshold"],
                "truth": json.dumps(sorted(truth)),
                "scores": json.dumps(scores),
                "tp": len(match["matched_ids"]),
                "fp": len(match["extra_ids"]),
                "fn": len(match["missed_ids"]),
                "precision": match["precision"],
                "recall": match["recall"],
                "f1": match["f1"],
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "cost": cost,
                "now": _now(),
            },
        )

    names = {tag["id"]: tag["display_name"] for tag in vocabulary}
    return {
        "provider_type": entry["provider_type"],
        "model_name": entry["vision_model"],
        "threshold": match["threshold"],
        "precision": match["precision"],
        "recall": match["recall"],
        "f1": match["f1"],
        "matched": [{"tag_id": i, "display_name": names[i], "score": scores[i]} for i in match["matched_ids"]],
        "extra": [{"tag_id": i, "display_name": names[i], "score": scores[i]} for i in match["extra_ids"]],
        "missed": [{"tag_id": i, "display_name": names[i], "score": scores[i]} for i in match["missed_ids"]],
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": cost,
        "duration_ms": duration_ms,
        # What the model wrote, and the provider's complete reply -- the two
        # views the tuning window offers per model (not stored: they only
        # matter while the user is looking at the run).
        "raw_response": usage.raw_text,
        "raw_full_response": usage.raw_full_response,
    }
