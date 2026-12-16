# Model quality indicator

One number per AI model (`(provider_type, model_name)`), computed from the user's own behaviour, shown as the first cell of every row in the Tag Lab model picker ([`TagLabModelPicker.tsx`](../frontend/src/components/TagLabModelPicker.tsx), badge in [`ModelMeters.tsx`](../frontend/src/components/ModelMeters.tsx)). Scoring lives in [`backend/app/model_quality.py`](../backend/app/model_quality.py) and is returned as `quality` inside each [`get_model_stats()`](../backend/app/tag_lab_feedback.py) entry. The manual star rating is a separate signal and never enters the score.

```text
 tag_lab_applies (lab / quick) ─┐
 votes on never-applied runs ───┼─> hits, misses, found, missed  ─> precision, recall ─> F1 = score 0..100
 tag_benchmark_results ─────────┘                                   (+PRIOR smoothing)
 number of attempts ──────────────────────────────────────────────> confidence bars 1..3
```

## Formula

Counted in tags. `PRIOR = 6` pseudo-tags at 50 % damp small samples: `precision = (hits + 6) / (hits + misses + 12)`, same for recall; `score = round(100 · F1)`.

| Source | hits / misses (precision) | found / missed (recall) |
| --- | --- | --- |
| Tag Lab apply | kept / removed ×1 | kept ×1 / added ×0.5 |
| Quick tagging outcome | kept / removed ×0.5 | kept ×0.5 / added ×0.25 |
| Like / dislike on a run that was **never applied** | like / dislike ×1 | — |
| Legacy apply (`kept_count` NULL) that was `unchanged` | every suggested tag kept | every suggested tag found |
| Tag-tuning benchmark | matched / extra ×1 | matched / missed ×1 |

Rules behind the table:

- Tags the user added count as half a miss (quarter for quick tagging): some cannot be seen in frames at all.
- Votes on applied runs are ignored — the kept/removed counts already carry the same information.
- Quick tagging records its outcome right after the run, so silence looks like agreement; it weighs half.
- A benchmark truth tag that none of ≥3 benchmarked models found on that file is dropped from every model's misses.
- Not counted: legacy applies with edits (no detail stored), runs with no apply and no votes, usage frequency (it only raises confidence).

## Display

| Part | Meaning |
| --- | --- |
| Dot | green ≥ 70, amber 50–69, red < 50, empty ring = no data |
| Bars | attempts behind the score: 1–2 → 1 bar, 3–9 → 2, 10+ → 3 (attempts = applied runs + voted never-applied runs + benchmark files) |
| Tooltip | score, confidence, precision with kept/removed, recall with added, benchmark files + F1, what was not counted |

Worked examples (checked in [`test_model_quality.py`](../backend/tests/test_model_quality.py)): 1 run with 6 tags all kept → 67 (1 bar); 50 runs, 240 kept / 160 removed / 100 added → 69 (3 bars); 5 likes only → 56; 40 runs, 180 kept / 20 removed / 160 added → 77; 40 runs, 120 kept / 280 removed → 46.
