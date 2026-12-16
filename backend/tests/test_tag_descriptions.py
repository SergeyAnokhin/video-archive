"""Tag descriptions (user request): a short explanation per AI-vocabulary tag
that is sent to the model next to the tag name. Edited outside the app via a
JSON export/import (`app/tags.py::export_descriptions/import_descriptions`),
so these tests cover that round trip, that a plain tag update never wipes a
description, and that the prompt carries it. No provider is called.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

import app.db as db_module
from app import tags as tags_service
from app.main import app
from app.providers.base import build_prompt, prompt_labels


def test_export_lists_ai_vocabulary_with_descriptions(engine):
    tags_service.create_tag(engine, {"display_name": "Beach", "description": "  Sand and\nsea  "})
    tags_service.create_tag(engine, {"display_name": "Mood", "is_ai_vocabulary": False, "is_user_defined": True})

    payload = tags_service.export_descriptions(engine)

    assert payload["format"] == "video-archive-tag-descriptions"
    assert payload["tags"] == [{"name": "Beach", "description": "Sand and sea"}]


def test_import_updates_by_name_and_never_creates_or_blanks(engine):
    tags_service.create_tag(engine, {"display_name": "Beach", "description": "old"})
    tags_service.create_tag(engine, {"display_name": "Dog"})

    report = tags_service.import_descriptions(
        engine,
        {"tags": [
            {"name": " beach ", "description": ""},          # blank -> keep "old"
            {"name": "DOG", "description": "A dog, any breed"},
            {"name": "Ghost", "description": "no such tag"},
        ]},
    )

    assert report == {"updated": ["Dog"], "unchanged": 1, "unknown": ["Ghost"]}
    by_name = {tag["display_name"]: tag["description"] for tag in tags_service.list_tags(engine)}
    assert by_name == {"Beach": "old", "Dog": "A dog, any breed"}


def test_import_accepts_plain_name_to_description_map(engine):
    tags_service.create_tag(engine, {"display_name": "Cat"})

    report = tags_service.import_descriptions(engine, {"Cat": "A domestic cat"})

    assert report["updated"] == ["Cat"]


def test_update_without_description_field_keeps_it(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "t.db")
    monkeypatch.setattr(db_module, "_engine", None)
    with TestClient(app) as client:
        tag = client.post("/api/tags", json={"display_name": "Beach", "description": "Sand and sea"}).json()
        # Older client body: no `description` key at all.
        client.put(f"/api/tags/{tag['id']}", json={"display_name": "Beach", "color": "#112233"})
        assert client.get("/api/tags").json()["tags"][0]["description"] == "Sand and sea"

        exported = client.get("/api/tags/descriptions/export")
        assert exported.status_code == 200
        assert "attachment" in exported.headers["content-disposition"]
        assert exported.json()["tags"] == [{"name": "Beach", "description": "Sand and sea"}]


def test_prompt_labels_and_prompt_carry_the_description():
    labels = prompt_labels([{"display_name": "Beach", "description": "Sand and sea"}, {"display_name": "Dog"}, None])
    assert labels == ["Beach — Sand and sea", "Dog", None]

    prompt = build_prompt(labels[:2])
    assert "0: Beach — Sand and sea" in prompt
    assert "authoritative" in prompt


def test_prompt_without_descriptions_has_no_definition_note():
    assert "authoritative" not in build_prompt(["Beach", "Dog"])
