"""Quick AI tagging (`app/quick_tag.py`): the playback screen's one-tap run.
The provider-facing `tag_lab.run_tag_lab()` is replaced by a fake that records
a run the same way the real one does, so these tests need neither ffmpeg nor
a network -- what they cover is the merge into the file's tags, the
accepted/removed/added outcome numbers, and the settings-driven entry choice.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app import provider_entries, quick_tag, tag_lab, tag_lab_feedback, tagging_settings
from app import tags as tags_service


def _insert_file(engine, source, file_id="f1") -> str:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, created_at, updated_at) "
                "VALUES (:id, :sid, 'd1', 'clip.mp4', 'clip.mp4', 'mp4', 1, '2024', '2024', 1, '2024', '2024')"
            ),
            {"id": file_id, "sid": source["id"]},
        )
    return file_id


def _entry(engine, **overrides) -> dict:
    data = {
        "provider_type": "openrouter", "display_name": "or", "enabled": True,
        "api_key": "sk-test", "vision_model": "model-a",
    }
    data.update(overrides)
    return provider_entries.create_entry(engine, data)


@pytest.fixture()
def fake_run(monkeypatch):
    """`run_tag_lab` stand-in: scores each given tag name from `scores`
    (default: Beach 90, Snow 80, Dog 0) and records the run like the real one."""
    state = {"scores": {"Beach": 90, "Snow": 80, "Dog": 0}, "calls": []}

    def fake(engine, file_id, provider_entry_id, *, origin="lab", suggested_limit=None):
        state["calls"].append({"entry": provider_entry_id, "origin": origin, "limit": suggested_limit})
        ranked = sorted(state["scores"].items(), key=lambda kv: kv[1], reverse=True)
        by_name = {t["display_name"]: t for t in tags_service.list_tags(engine)}
        tags_out = [
            {"tag_id": by_name[name]["id"], "display_name": name, "color": "#000000", "score": score}
            for name, score in ranked
        ]
        suggested = [t for t in tags_out if t["score"] > 0]
        if suggested_limit is not None:
            suggested = suggested[:suggested_limit]
        run_id = str(uuid.uuid4())
        entry = provider_entries.get_entry(engine, provider_entry_id)
        tag_lab_feedback.record_run(
            engine, run_id, entry["provider_type"], entry["vision_model"], file_id, suggested, origin=origin
        )
        return {
            "run_id": run_id, "provider_type": entry["provider_type"],
            "model_name": entry["vision_model"], "tags": tags_out,
        }

    monkeypatch.setattr(tag_lab, "run_tag_lab", fake)
    return state


@pytest.fixture()
def vocab(engine):
    return {name: tags_service.create_tag(engine, {"display_name": name}) for name in ("Beach", "Snow", "Dog")}


def _file_tag_names(engine, file_id) -> dict[str, str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tc.display_name, ft.provider_name FROM file_tags ft "
                "JOIN tag_catalog tc ON tc.id = ft.tag_id WHERE ft.file_id = :f"
            ),
            {"f": file_id},
        ).all()
    return {row.display_name: row.provider_name for row in rows}


def test_run_adds_suggested_tags_and_keeps_existing_ones(engine, source, fake_run, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source)
    tags_service.assign_file_tag(engine, file_id, vocab["Dog"]["id"])  # hand-picked beforehand
    tags_service.assign_user_defined_tag(engine, file_id, display_name="Rewatch")

    quick_tag.run_quick_tag(engine, file_id, entry)

    assert _file_tag_names(engine, file_id) == {
        "Beach": "openrouter", "Snow": "openrouter", "Dog": "manual", "Rewatch": "manual",
    }
    state = quick_tag.get_state(file_id)
    assert (state["status"], state["unseen"], state["tag_count"]) == ("done", True, 2)
    assert fake_run["calls"][0]["origin"] == "quick"
    assert fake_run["calls"][0]["limit"] == tagging_settings.get_settings(engine)["top_tag_count"]


def test_run_skips_tags_below_the_minimum_score(engine, source, fake_run, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source, "f-min")
    tagging_settings.update_settings(engine, {"top_tag_count": 10, "min_tag_score": 85})  # Beach 90, Snow 80

    quick_tag.run_quick_tag(engine, file_id, entry)

    assert _file_tag_names(engine, file_id) == {"Beach": "openrouter"}


def test_run_does_not_overwrite_a_manual_assignment_of_a_suggested_tag(engine, source, fake_run, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source, "f2")
    tags_service.assign_file_tag(engine, file_id, vocab["Beach"]["id"])

    quick_tag.run_quick_tag(engine, file_id, entry)

    assert _file_tag_names(engine, file_id)["Beach"] == "manual"
    assert quick_tag.get_state(file_id)["tag_count"] == 1  # only Snow was new


def test_outcome_follows_manual_edits_after_the_run(engine, source, fake_run, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source, "f3")
    quick_tag.run_quick_tag(engine, file_id, entry)

    def stats():
        return tag_lab_feedback.get_model_stats(engine, "openrouter", "model-a")

    first = stats()
    assert (first["runs_total"], first["applied_unchanged_count"]) == (1, 1)
    assert (first["tags_kept"], first["tags_removed"], first["tags_added"]) == (2, 0, 0)

    # The user takes Snow out and puts Dog on (a vocabulary tag the model missed)...
    tags_service.remove_file_tag(engine, file_id, vocab["Snow"]["id"])
    tags_service.assign_file_tag(engine, file_id, vocab["Dog"]["id"])
    quick_tag.note_tags_changed(engine, file_id)
    # ...and adds a tag of their own, which the model could never have picked.
    tags_service.assign_user_defined_tag(engine, file_id, display_name="Rewatch")
    quick_tag.note_tags_changed(engine, file_id)

    second = stats()
    assert (second["applied_unchanged_count"], second["applied_changed_count"]) == (0, 1)
    assert (second["tags_kept"], second["tags_removed"], second["tags_added"]) == (1, 1, 1)


def test_vocabulary_tag_already_on_file_before_the_run_is_not_counted_as_added(engine, source, fake_run, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source, "f4")
    tags_service.assign_file_tag(engine, file_id, vocab["Dog"]["id"])
    quick_tag.run_quick_tag(engine, file_id, entry)

    quick_tag.note_tags_changed(engine, file_id)

    stats = tag_lab_feedback.get_model_stats(engine, "openrouter", "model-a")
    assert (stats["tags_kept"], stats["tags_removed"], stats["tags_added"]) == (2, 0, 0)


def test_note_tags_changed_ignores_files_without_a_quick_run(engine, source, vocab):
    file_id = _insert_file(engine, source, "f5")
    tags_service.assign_file_tag(engine, file_id, vocab["Beach"]["id"])
    quick_tag.note_tags_changed(engine, file_id)  # must be a silent no-op
    assert tag_lab_feedback.get_all_model_stats(engine) == []


def test_failed_run_reports_error_state(engine, source, monkeypatch, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source, "f6")

    def boom(*_args, **_kwargs):
        raise tag_lab.TagLabError("tag_lab_failed", "model said no")

    monkeypatch.setattr(tag_lab, "run_tag_lab", boom)
    quick_tag.run_quick_tag(engine, file_id, entry)

    state = quick_tag.get_state(file_id)
    assert (state["status"], state["error"]) == ("error", "model said no")
    assert _file_tag_names(engine, file_id) == {}


def test_mark_seen_clears_the_unseen_flag(engine, source, fake_run, vocab):
    entry = _entry(engine)
    file_id = _insert_file(engine, source, "f7")
    quick_tag.run_quick_tag(engine, file_id, entry)
    assert quick_tag.get_state(file_id)["unseen"] is True
    assert quick_tag.mark_seen(file_id)["unseen"] is False


def test_resolve_entry_prefers_the_configured_one_else_first_enabled(engine):
    first = _entry(engine, display_name="first", vision_model="m1")
    second = _entry(engine, display_name="second", vision_model="m2")

    assert quick_tag.resolve_entry(engine)["id"] == first["id"]

    tagging_settings.update_settings(engine, {"quick_tag_provider_entry_id": second["id"]})
    assert quick_tag.resolve_entry(engine)["id"] == second["id"]

    provider_entries.update_entry(engine, second["id"], {"enabled": False})
    assert quick_tag.resolve_entry(engine)["id"] == first["id"]  # chosen entry no longer enabled


def test_start_without_an_enabled_provider_is_refused(engine, source):
    file_id = _insert_file(engine, source, "f8")
    with pytest.raises(quick_tag.QuickTagError) as excinfo:
        quick_tag.start(engine, file_id)
    assert excinfo.value.code == "no_provider_enabled"


def test_start_unknown_file_is_refused(engine):
    _entry(engine)
    with pytest.raises(quick_tag.QuickTagError) as excinfo:
        quick_tag.start(engine, str(uuid.uuid4()))
    assert excinfo.value.code == "file_not_found"


def test_settings_update_without_the_key_keeps_the_chosen_entry(engine):
    entry = _entry(engine)
    tagging_settings.update_settings(engine, {"quick_tag_provider_entry_id": entry["id"]})
    tagging_settings.update_settings(engine, {"top_tag_count": 5})  # e.g. a settings import
    assert tagging_settings.get_settings(engine)["quick_tag_provider_entry_id"] == entry["id"]
    tagging_settings.update_settings(engine, {"quick_tag_provider_entry_id": None})
    assert tagging_settings.get_settings(engine)["quick_tag_provider_entry_id"] is None


def test_add_scored_tags_skips_unknown_ids_and_duplicates(engine, source, vocab):
    file_id = _insert_file(engine, source, "f9")
    item = {"id": vocab["Beach"]["id"], "score": 70, "provider_name": "openrouter", "model_name": "m"}
    inserted = tags_service.add_scored_tags(
        engine, file_id, [item, item, {**item, "id": "gone"}]
    )
    assert inserted == 1
    assert tags_service.list_file_tag_ids(engine, file_id) == {vocab["Beach"]["id"]}
