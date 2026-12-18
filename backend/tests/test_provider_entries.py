"""Provider entry CRUD tests (`app/provider_entries.py`): the user-managed,
priority-ordered list that replaced the old fixed-4-row `provider_configs`
table. HTTP-level concerns (masking over the wire, export, model listing
errors) live in `test_tagging_router.py`; this file exercises the service
layer directly.
"""

from __future__ import annotations

import pytest

from app import provider_entries, secrets_store


def test_create_entry_assigns_incrementing_sort_order(engine):
    first = provider_entries.create_entry(engine, {"provider_type": "gemini"})
    second = provider_entries.create_entry(engine, {"provider_type": "mistral"})
    assert first["sort_order"] == 0
    assert second["sort_order"] == 1

    entries = provider_entries.list_entries(engine)
    assert [e["id"] for e in entries] == [first["id"], second["id"]]


def test_create_entry_defaults_display_name_from_type_and_model(engine):
    entry = provider_entries.create_entry(engine, {"provider_type": "gemini", "vision_model": "gemini-2.5-flash"})
    assert entry["display_name"] == "gemini/gemini-2.5-flash"


def test_create_entry_rejects_unknown_provider_type(engine):
    with pytest.raises(provider_entries.UnknownProviderTypeError):
        provider_entries.create_entry(engine, {"provider_type": "not-a-provider"})


def test_create_entry_stores_api_key_and_masks_it(engine):
    entry = provider_entries.create_entry(engine, {"provider_type": "openrouter", "api_key": "sk-test-1234"})
    assert "api_key" not in entry
    assert entry["has_api_key"] is True
    assert entry["key_suffix"] == "1234"


def test_multiple_entries_of_same_provider_type_share_one_key(engine):
    a = provider_entries.create_entry(engine, {"provider_type": "gemini", "api_key": "sk-aaaa"})
    b = provider_entries.create_entry(engine, {"provider_type": "gemini", "api_key": "sk-bbbb"})
    assert a["id"] != b["id"]
    entries = provider_entries.list_entries(engine)
    assert {e["provider_type"] for e in entries} == {"gemini"}
    assert [e["key_suffix"] for e in entries] == ["bbbb", "bbbb"]


def test_entry_without_own_key_uses_provider_key(engine):
    secrets_store.set_provider_api_key("mistral", "sk-shared-4321")
    entry = provider_entries.create_entry(engine, {"provider_type": "mistral"})
    assert entry["has_api_key"] is True
    assert entry["key_suffix"] == "4321"


def test_entry_notes_are_stored_and_updated(engine):
    entry = provider_entries.create_entry(engine, {"provider_type": "gemini", "notes": "good at night scenes"})
    assert entry["notes"] == "good at night scenes"
    updated = provider_entries.update_entry(engine, entry["id"], {"notes": "slow"})
    assert updated["notes"] == "slow"


def test_migrate_api_keys_picks_highest_priority_key_and_flags_conflict(engine):
    low = provider_entries.create_entry(engine, {"provider_type": "gemini"})
    high = provider_entries.create_entry(engine, {"provider_type": "gemini"})
    same = provider_entries.create_entry(engine, {"provider_type": "mistral"})
    provider_entries.reorder_entries(engine, [high["id"], low["id"], same["id"]])
    secrets_store.set_entry_api_key(low["id"], "sk-low")
    secrets_store.set_entry_api_key(high["id"], "sk-high")
    secrets_store.set_entry_api_key(same["id"], "sk-mistral")

    with engine.begin() as conn:
        provider_entries.migrate_api_keys(conn)

    assert secrets_store.get_provider_api_key("gemini") == "sk-high"
    assert secrets_store.get_provider_api_key("mistral") == "sk-mistral"
    # Old keys are kept; only gemini had a different one left behind.
    assert secrets_store.get_entry_api_key(low["id"]) == "sk-low"
    gemini_ids = provider_entries.entry_ids_by_type(engine, "gemini")
    assert secrets_store.legacy_entry_keys_differ("gemini", gemini_ids) is True
    assert secrets_store.legacy_entry_keys_differ("mistral", [same["id"]]) is False

    provider_entries.delete_legacy_entry_keys(engine, "gemini")
    assert secrets_store.legacy_entry_keys_differ("gemini", gemini_ids) is False
    assert secrets_store.get_provider_api_key("gemini") == "sk-high"


def test_update_entry_changes_fields_and_rotates_key(engine):
    entry = provider_entries.create_entry(engine, {"provider_type": "mistral", "api_key": "sk-old"})
    updated = provider_entries.update_entry(
        engine,
        entry["id"],
        {
            "display_name": "My Mistral",
            "enabled": False,
            "vision_model": "pixtral-large",
            "text_model": None,
            "batch_enabled": True,
            "api_key": "sk-new-5678",
        },
    )
    assert updated["display_name"] == "My Mistral"
    assert updated["enabled"] is False
    assert updated["vision_model"] == "pixtral-large"
    assert updated["batch_enabled"] is True
    assert updated["key_suffix"] == "5678"


def test_update_entry_returns_none_for_unknown_id(engine):
    assert provider_entries.update_entry(engine, "missing", {"display_name": "x"}) is None


def test_delete_entry_removes_row_and_secret(engine):
    entry = provider_entries.create_entry(engine, {"provider_type": "openrouter", "api_key": "sk-test"})
    assert provider_entries.delete_entry(engine, entry["id"]) is True
    assert provider_entries.get_entry(engine, entry["id"]) is None
    assert provider_entries.delete_entry(engine, entry["id"]) is False


def test_reorder_entries_rewrites_sort_order(engine):
    a = provider_entries.create_entry(engine, {"provider_type": "gemini"})
    b = provider_entries.create_entry(engine, {"provider_type": "mistral"})
    c = provider_entries.create_entry(engine, {"provider_type": "openrouter"})

    reordered = provider_entries.reorder_entries(engine, [c["id"], a["id"], b["id"]])
    assert [e["id"] for e in reordered] == [c["id"], a["id"], b["id"]]
    assert [e["sort_order"] for e in reordered] == [0, 1, 2]


def test_reorder_entries_rejects_mismatched_id_set(engine):
    a = provider_entries.create_entry(engine, {"provider_type": "gemini"})
    provider_entries.create_entry(engine, {"provider_type": "mistral"})

    with pytest.raises(ValueError):
        provider_entries.reorder_entries(engine, [a["id"], "not-a-real-id"])


# --- Unique (provider_type, vision_model) and merging of existing duplicates ---


def _insert_duplicate(engine, template: dict, **overrides) -> str:
    """Bypasses the uniqueness check, like rows created before it existed."""
    import uuid

    from sqlalchemy import text

    row = {**template, "id": str(uuid.uuid4()), **overrides}
    with engine.begin() as conn:
        order = conn.execute(text("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM provider_entries")).scalar()
        conn.execute(
            text(
                "INSERT INTO provider_entries (id, provider_type, display_name, enabled, vision_model, text_model,"
                " batch_enabled, notes, sort_order, created_at, updated_at)"
                " VALUES (:id, :provider_type, :display_name, :enabled, :vision_model, :text_model,"
                " :batch_enabled, :notes, :order, '2026-01-01', '2026-01-01')"
            ),
            {**row, "order": order},
        )
    return row["id"]


def _entry_row(**fields) -> dict:
    base = {
        "provider_type": "openrouter", "display_name": "openrouter/m", "enabled": True, "vision_model": "m",
        "text_model": None, "batch_enabled": False, "notes": None,
    }
    return {**base, **fields}


def test_create_entry_rejects_a_model_already_in_the_list(engine):
    provider_entries.create_entry(engine, {"provider_type": "openrouter", "vision_model": "openai/gpt-4o-mini"})
    with pytest.raises(provider_entries.DuplicateEntryError):
        provider_entries.create_entry(
            engine, {"provider_type": "openrouter", "vision_model": "openai/gpt-4o-mini", "text_model": "other"}
        )
    # The same model name under another provider, or entries without a model, are fine.
    provider_entries.create_entry(engine, {"provider_type": "mistral", "vision_model": "openai/gpt-4o-mini"})
    provider_entries.create_entry(engine, {"provider_type": "openrouter"})
    provider_entries.create_entry(engine, {"provider_type": "openrouter"})
    assert len(provider_entries.list_entries(engine)) == 4


def test_update_entry_rejects_switching_onto_a_taken_model_but_allows_other_edits(engine):
    a = provider_entries.create_entry(engine, {"provider_type": "gemini", "vision_model": "m-a"})
    b = provider_entries.create_entry(engine, {"provider_type": "gemini", "vision_model": "m-b"})
    with pytest.raises(provider_entries.DuplicateEntryError):
        provider_entries.update_entry(engine, b["id"], {"vision_model": "m-a"})
    assert provider_entries.update_entry(engine, a["id"], {"notes": "same model, new note"})["notes"] == "same model, new note"

    dup = _insert_duplicate(engine, _entry_row(provider_type="gemini", vision_model="m-a"))
    # A row that already clashes stays editable (toggling enabled etc.).
    assert provider_entries.update_entry(engine, dup, {"enabled": False})["enabled"] is False


def test_duplicate_groups_finds_only_clashing_models(engine):
    a = provider_entries.create_entry(engine, {"provider_type": "openrouter", "vision_model": "m"})
    provider_entries.create_entry(engine, {"provider_type": "gemini", "vision_model": "m"})
    provider_entries.create_entry(engine, {"provider_type": "openrouter"})
    assert provider_entries.duplicate_groups(engine) == []

    dup = _insert_duplicate(engine, _entry_row())
    groups = provider_entries.duplicate_groups(engine)
    assert [[e["id"] for e in group] for group in groups] == [[a["id"], dup]]


def test_merge_duplicates_keeps_the_top_entry_and_folds_settings_into_it(engine):
    from sqlalchemy import text

    first = provider_entries.create_entry(
        engine, {"provider_type": "openrouter", "vision_model": "m", "enabled": False, "notes": "fast"}
    )
    other = provider_entries.create_entry(engine, {"provider_type": "mistral", "vision_model": "keep-me"})
    dup1 = _insert_duplicate(
        engine,
        _entry_row(display_name="My cheap one", batch_enabled=True, text_model="t-model", notes="fast"),
    )
    dup2 = _insert_duplicate(engine, _entry_row(notes="second note"))
    with engine.begin() as conn:
        conn.execute(text("UPDATE tagging_settings SET quick_tag_provider_entry_id = :id"), {"id": dup2})

    assert provider_entries.merge_duplicates(engine) == {"groups": 1, "removed": 2}

    entries = provider_entries.list_entries(engine)
    assert [e["id"] for e in entries] == [first["id"], other["id"]]
    merged = entries[0]
    assert merged["enabled"] is True  # one member was enabled
    assert merged["batch_enabled"] is True
    assert merged["text_model"] == "t-model"
    assert merged["display_name"] == "My cheap one"  # custom name beats the default
    assert merged["notes"] == "fast\nsecond note"  # distinct notes, not repeated
    with engine.connect() as conn:
        quick = conn.execute(text("SELECT quick_tag_provider_entry_id FROM tagging_settings")).scalar()
    assert quick == first["id"]  # re-pointed, not left dangling
    assert dup1 not in {e["id"] for e in entries}
    assert provider_entries.merge_duplicates(engine) == {"groups": 0, "removed": 0}


def test_merge_duplicates_leaves_per_model_stars_prices_and_stats_alone(engine):
    from app import model_pricing, model_ratings

    provider_entries.create_entry(engine, {"provider_type": "openrouter", "vision_model": "m"})
    _insert_duplicate(engine, _entry_row())
    model_ratings.set_stars(engine, "openrouter", "m", 4)
    model_pricing.upsert_price(engine, "openrouter", "m", 0.1, 0.4, "manual")

    provider_entries.merge_duplicates(engine)

    assert model_ratings.get_stars(engine, "openrouter", "m") == 4
    assert model_pricing.get_price(engine, "openrouter", "m") == (0.1, 0.4)
