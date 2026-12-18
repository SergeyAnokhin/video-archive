"""Shared vision-provider request scaffolding (Specification §12.3, §18).

Every provider module builds its own request against its own API shape, but
they all send the same prompt (score each vocabulary tag 0-100 against the
attached image(s)) and expect the same reply shape back: a single JSON array
of integers, one per tag, in the exact order the tags were listed. Indexed
scoring (rather than asking the model to echo tag text) avoids any
case/whitespace text-matching ambiguity when parsing the reply.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass


class ProviderError(Exception):
    """Raised when a provider request fails or its response can't be parsed
    into scores. Callers (the tagging job) treat this as a failed job item,
    never as something that should invent placeholder tags.

    `raw_text`/`raw_full_response` carry whatever of the provider's actual
    reply was successfully received before the failure (user request -- the
    model's raw answer should still be inspectable even when interpreting it
    fails, e.g. "Unexpected Gemini response shape"). Both are `None` when
    nothing was received yet (e.g. the HTTP request itself failed)."""

    def __init__(self, message: str, *, raw_text: str | None = None, raw_full_response: dict | None = None):
        super().__init__(message)
        self.raw_text = raw_text
        self.raw_full_response = raw_full_response


_ERROR_DETAIL_MAX_CHARS = 400


def _error_detail(body: object) -> str | None:
    """The human-readable reason inside a provider's JSON error body:
    OpenRouter/OpenAI/Mistral `{"error": {"message": ...}}`, Gemini
    `{"error": {"message": ...}}`, plain `{"message"|"detail": ...}`, plus
    OpenRouter's moderation `metadata.reasons`, and FAL's validation errors
    `{"detail": [{"msg": ...}]}`."""
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    detail_field = body.get("detail")
    if isinstance(detail_field, list):
        detail_field = "; ".join(str(d["msg"]) for d in detail_field if isinstance(d, dict) and d.get("msg"))
    candidates = [error.get("message") if isinstance(error, dict) else error, body.get("message"), detail_field]
    detail = next((c for c in candidates if isinstance(c, str) and c.strip()), None)
    metadata = error.get("metadata") if isinstance(error, dict) else None
    reasons = metadata.get("reasons") if isinstance(metadata, dict) else None
    if isinstance(reasons, list) and reasons:
        extra = "reasons: " + ", ".join(str(r) for r in reasons)
        detail = f"{detail} ({extra})" if detail else extra
    return detail[:_ERROR_DETAIL_MAX_CHARS] if detail else None


def http_error(label: str, exc: Exception) -> ProviderError:
    """`ProviderError` for a failed provider HTTP call. For a non-2xx reply the
    provider's own error body is kept (user request -- a bare "403 Forbidden"
    hid the actual reason, e.g. OpenRouter's content moderation): its reason is
    appended to the message and the body is attached as `raw_text` /
    `raw_full_response`, so the tuning/Tag Lab windows can show it."""
    message = f"{label} request failed: {exc}"
    response = getattr(exc, "response", None)
    body_text = getattr(response, "text", None) if response is not None else None
    if not body_text:
        return ProviderError(message)
    try:
        body = json.loads(body_text)
    except ValueError:
        body = None
    detail = _error_detail(body) or (body_text.strip()[:_ERROR_DETAIL_MAX_CHARS] if body is None else None)
    if detail:
        message = f"{message} — {detail}"
    return ProviderError(
        message, raw_text=body_text, raw_full_response=body if isinstance(body, dict) else {"body": body_text}
    )


@dataclass
class UsageInfo:
    """Token usage for one provider call, parsed from whatever usage
    metadata that provider's response exposes (user request -- usage
    statistics with tokens/cost per model). `None` fields mean the provider
    didn't report that count (e.g. FAL, which has no fixed response schema
    to parse one from) rather than a real zero."""

    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None
    """The provider's own reported cost for this call, when it exposes one
    directly (FAL's `openrouter/router/vision` gateway returns a computed
    `usage.cost` alongside token counts). `None` for providers that only
    report token counts, which get costed via the editable rate table in
    `app/model_pricing.py` instead -- see `tag_lab.py`'s
    `estimated_cost_usd` field, which prefers this value when present."""
    raw_text: str | None = None
    """The provider's raw reply text before parsing (user request -- Tag Lab
    shows the exact model output). For OpenRouter/Gemini/Mistral this is the
    model's message/content text (the same string `parse_scores()` reads);
    for FAL, which has no fixed response schema, this is the full JSON
    response body serialized back to text, same as `BatchPollResult.
    raw_texts`'s per-file convention on the batch path."""
    raw_full_response: dict | None = None
    """The provider's complete parsed JSON response body (user request --
    `raw_text` alone dropped technical fields like usage/model/finish reason
    that live outside the message content; Tag Lab shows this one as
    formatted JSON so those fields are inspectable too)."""


@dataclass
class BatchPollResult:
    """One poll of a persisted batch submission (user request -- batch
    tagging must survive a service restart). `done=False` means keep
    waiting; a caller polls again later rather than treating this as an
    error. `done=True` with `error` set means the provider-side job itself
    failed (as opposed to individual files not being resolved, which is
    represented in `results` the same way `submit_batch()` always has: a
    `None` value for that key)."""

    done: bool
    results: dict[str, list[int] | None] | None = None
    usage: UsageInfo | None = None
    error: str | None = None
    raw_texts: dict[str, str] | None = None
    """Each file's raw provider reply text, keyed the same as `results` (user
    request -- log the exact model output before it's parsed/ranked, so a
    parsing or scoring bug downstream still leaves a record of what the
    model actually said). Only populated once the batch resolves
    successfully; absent entries mean that key's response couldn't even be
    extracted (see each provider's `poll_batch()`)."""


def encode_image_base64(image_bytes: bytes) -> str:
    return base64.b64encode(image_bytes).decode("ascii")


# Separates a tag's name from its optional explanation inside one prompt
# label ("name — explanation"). Providers pass the labels through untouched.
TAG_DESCRIPTION_SEPARATOR = " — "


def format_tag_label(display_name: str, description: str | None) -> str:
    return f"{display_name}{TAG_DESCRIPTION_SEPARATOR}{description}" if description else display_name


def prompt_labels(vocabulary: list[dict | None]) -> list[str | None]:
    """One prompt label per vocabulary tag, in order: the name plus the tag's
    description when it has one (user request -- one word is often too vague
    for a model). A `None` entry (a tag deleted since a batch was submitted)
    stays `None`, keeping scores positionally aligned."""
    return [format_tag_label(tag["display_name"], tag.get("description")) if tag else None for tag in vocabulary]


def build_prompt(tags: list[str]) -> str:
    numbered = "\n".join(f"{i}: {tag}" for i, tag in enumerate(tags))
    explained = any(TAG_DESCRIPTION_SEPARATOR in str(tag) for tag in tags)
    clarification = (
        f"Some tags carry a definition after \"{TAG_DESCRIPTION_SEPARATOR.strip()}\". The definition is authoritative: "
        "it states exactly what the tag means, what counts as a match and what does not. "
        "Judge such a tag strictly by its definition, not by the name alone; if what is visible does not fit "
        "the definition, give a low score even when the name alone seems related. "
        "The definition is not part of the tag name.\n"
        if explained
        else ""
    )
    return (
        "You are scoring how well a fixed vocabulary of tags matches the attached image(s), "
        "which are sampled frames from one video.\n"
        "Score each tag's relevance from 0 (not present/not applicable) to 100 (clearly present).\n"
        f"{clarification}\n"
        f"Tags:\n{numbered}\n\n"
        "Respond with ONLY a JSON array of integers, one score per tag, in the exact order listed "
        "above (same length, same order). Do not include tag names, explanations, or any other text."
    )


_ARRAY_RE = re.compile(r"\[[\s\S]*\]")


def parse_scores(response_text: str, expected_count: int, *, raw_full_response: dict | None = None) -> list[int]:
    match = _ARRAY_RE.search(response_text or "")
    if not match:
        raise ProviderError(
            "Provider response did not contain a JSON array of scores.",
            raw_text=response_text, raw_full_response=raw_full_response,
        )
    try:
        values = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ProviderError(
            f"Provider response was not valid JSON: {exc}",
            raw_text=response_text, raw_full_response=raw_full_response,
        ) from exc
    if not isinstance(values, list):
        raise ProviderError(
            "Provider response JSON array was expected but not found.",
            raw_text=response_text, raw_full_response=raw_full_response,
        )

    scores = [max(0, min(100, int(v))) for v in values[:expected_count]]
    while len(scores) < expected_count:
        scores.append(0)
    return scores
