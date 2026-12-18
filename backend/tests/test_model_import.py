"""Merge-style model-list import (`app/model_import.py`): importing must never
duplicate a model, whatever else differs in the file."""

from __future__ import annotations

from app import model_import, provider_entries


def _entry(model: str, **fields) -> dict:
    return {"provider_type": "openrouter", "vision_model": model, "display_name": f"openrouter/{model}", **fields}


def test_import_matches_on_provider_and_model_ignoring_the_text_model(engine):
    provider_entries.create_entry(engine, {"provider_type": "openrouter", "vision_model": "openai/gpt-4o-mini"})

    report = model_import.import_models(
        engine, {"entries": [_entry("openai/gpt-4o-mini", text_model="openai/gpt-4o-mini"), _entry("qwen/qwen3")]}
    )

    assert [e["vision_model"] for e in provider_entries.list_entries(engine)] == ["openai/gpt-4o-mini", "qwen/qwen3"]
    assert report["entries_existing"] == 1
    assert [e["vision_model"] for e in report["entries_added"]] == ["qwen/qwen3"]


def test_importing_the_same_file_twice_adds_nothing_the_second_time(engine):
    payload = {"entries": [_entry("a", text_model="x"), _entry("a", text_model="y"), _entry("b")]}

    model_import.import_models(engine, payload)
    second = model_import.import_models(engine, payload)

    assert [e["vision_model"] for e in provider_entries.list_entries(engine)] == ["a", "b"]
    assert second["entries_added"] == []
    assert second["entries_existing"] == 3
