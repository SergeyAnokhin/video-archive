"""HTTP-layer tests for the tag vocabulary CRUD + autocomplete, tag-filtered
file listing, per-file tag listing, tagging/provider settings, and the
`tag-directory`/`tag-file` job-trigger validation (missing provider, empty
vocabulary, 404s). Does not exercise a real tagging job run (that's
`test_tagging.py`'s job, with a stubbed provider) or a real provider network
call (manual/live verification only).
"""

from __future__ import annotations

import shutil
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db_module
from app.main import app
from app.providers import registry
from app.tags import resolve_tag_color

from .conftest import make_video

ffmpeg_missing = shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None


def _insert_source_and_folder(engine, root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "clip_0.mp4").write_bytes(b"0")

    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, root_path, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test', 'local', :root, 1, :now, :now)"
            ),
            {"id": source_id, "root": str(root), "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO directories (id, source_id, relative_path, name, parent_relative_path, "
                "has_folder_preview, last_scanned_at, created_at, updated_at) "
                "VALUES (:id, :sid, '', 'Test', NULL, 0, :now, :now, :now)"
            ),
            {"id": str(uuid.uuid4()), "sid": source_id, "now": now},
        )
        file_id = str(uuid.uuid4())
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, created_at, updated_at) "
                "SELECT :fid, :sid, d.id, 'clip_0.mp4', 'clip_0.mp4', 'mp4', 1, :now, :now, 1, :now, :now "
                "FROM directories d WHERE d.source_id = :sid AND d.relative_path = ''"
            ),
            {"fid": file_id, "sid": source_id, "now": now},
        )
    return source_id, file_id


def _fresh_client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    return TestClient(app)


def test_tag_crud_and_prefix_autocomplete_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        r = client.post("/api/tags", json={"display_name": "Birthday"})
        assert r.status_code == 200
        tag_id = r.json()["id"]

        client.post("/api/tags", json={"display_name": "Beach"})

        r = client.get("/api/tags", params={"query": "bi"})
        assert [t["display_name"] for t in r.json()["tags"]] == ["Birthday"]

        r = client.put(f"/api/tags/{tag_id}", json={"display_name": "Birthday Party", "is_active": False})
        assert r.status_code == 200
        assert r.json()["display_name"] == "Birthday Party"

        r = client.post("/api/tags", json={"display_name": "birthday party"})
        assert r.status_code == 409

        r = client.delete(f"/api/tags/{tag_id}")
        assert r.status_code == 200
        r = client.delete(f"/api/tags/{tag_id}")
        assert r.status_code == 404


def test_tag_color_round_trip_and_fallback_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        tag_id = client.post("/api/tags", json={"display_name": "Sunset"}).json()["id"]

        # No color ever picked: a stable, deterministic fallback is returned
        # every time, not null/empty.
        fallback = resolve_tag_color(tag_id, None)
        r = client.get("/api/tags", params={"query": "sunset"})
        assert r.json()["tags"][0]["color"] == fallback
        r = client.get("/api/tags", params={"query": "sunset"})
        assert r.json()["tags"][0]["color"] == fallback

        # Explicitly picking a color persists it and it round-trips exactly.
        r = client.put(
            f"/api/tags/{tag_id}",
            json={"display_name": "Sunset", "color": "#123456"},
        )
        assert r.status_code == 200
        assert r.json()["color"] == "#123456"
        r = client.get("/api/tags", params={"query": "sunset"})
        assert r.json()["tags"][0]["color"] == "#123456"


def test_get_file_tags_and_tag_filtered_listing_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        r = client.get(f"/api/files/{file_id}/tags")
        assert r.status_code == 200
        assert r.json()["tags"] == []

        tag_id = client.post("/api/tags", json={"display_name": "Beach"}).json()["id"]
        now = datetime.now(timezone.utc).isoformat()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO file_tags (id, file_id, tag_id, score, provider_name, assigned_at) "
                    "VALUES (:id, :fid, :tid, 87, 'openrouter', :now)"
                ),
                {"id": str(uuid.uuid4()), "fid": file_id, "tid": tag_id, "now": now},
            )

        r = client.get(f"/api/files/{file_id}/tags")
        assert r.status_code == 200
        assert r.json()["tags"] == [
            {
                "tag_id": tag_id,
                "display_name": "Beach",
                "color": resolve_tag_color(tag_id, None),
                "score": 87,
                "provider_name": "openrouter",
                "model_name": None,
                "assigned_at": now,
                "is_user_defined": False,
                "is_ai_vocabulary": True,
            }
        ]

        r = client.get("/api/files", params={"tags": "beach"})
        assert [f["id"] for f in r.json()["files"]] == [file_id]

        r = client.get("/api/files", params={"tags": "snow"})
        assert r.json()["files"] == []

        r = client.get(f"/api/files/{uuid.uuid4()}/tags")
        assert r.status_code == 404


def test_move_tag_between_pools_keeps_file_assignments_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        tag_id = client.post("/api/tags", json={"display_name": "Cozy"}).json()["id"]
        client.post(f"/api/files/{file_id}/tags", json={"tag_id": tag_id})

        r = client.post(f"/api/tags/{tag_id}/move", json={"category": "user"})
        assert r.status_code == 200
        assert (r.json()["is_user_defined"], r.json()["is_ai_vocabulary"]) == (True, False)
        assert client.get("/api/tags", params={"category": "ai"}).json()["tags"] == []
        assert [t["display_name"] for t in client.get("/api/tags", params={"category": "user"}).json()["tags"]] == ["Cozy"]
        # The file keeps the tag (a delete + re-create would have wiped it).
        assert [t["tag_id"] for t in client.get(f"/api/files/{file_id}/tags").json()["tags"]] == [tag_id]

        r = client.post(f"/api/tags/{tag_id}/move", json={"category": "ai"})
        assert (r.json()["is_user_defined"], r.json()["is_ai_vocabulary"]) == (False, True)

        assert client.post(f"/api/tags/{tag_id}/move", json={"category": "nope"}).status_code == 422
        assert client.post(f"/api/tags/{uuid.uuid4()}/move", json={"category": "ai"}).status_code == 404


def test_manual_tag_assign_and_remove_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        # Assign an existing vocabulary entry by id -- full confidence,
        # provider "manual" rather than an AI model.
        tag_id = client.post("/api/tags", json={"display_name": "Beach"}).json()["id"]
        r = client.post(f"/api/files/{file_id}/tags", json={"tag_id": tag_id})
        assert r.status_code == 200
        r = client.get(f"/api/files/{file_id}/tags")
        assert r.json()["tags"] == [
            {
                "tag_id": tag_id,
                "display_name": "Beach",
                "color": resolve_tag_color(tag_id, None),
                "score": 100,
                "provider_name": "manual",
                "model_name": None,
                "assigned_at": r.json()["tags"][0]["assigned_at"],
                "is_user_defined": False,
                "is_ai_vocabulary": True,
            }
        ]

        # Typing a name that already exists (case/whitespace-insensitive)
        # reuses the existing tag rather than duplicating the assignment.
        r = client.post(f"/api/files/{file_id}/tags", json={"display_name": "  beach  "})
        assert r.status_code == 200
        assert len(client.get(f"/api/files/{file_id}/tags").json()["tags"]) == 1

        # Typing a brand-new name creates an ad-hoc tag and assigns it -- it
        # must NOT silently join the AI vocabulary (user request: only
        # Settings' own "add" flow populates that list).
        r = client.post(f"/api/files/{file_id}/tags", json={"display_name": "Sunset"})
        assert r.status_code == 200
        names = {t["display_name"] for t in client.get(f"/api/files/{file_id}/tags").json()["tags"]}
        assert names == {"Beach", "Sunset"}
        assert {t["display_name"] for t in client.get("/api/tags").json()["tags"]} == {"Beach"}

        # Neither tag_id nor display_name -> 422.
        r = client.post(f"/api/files/{file_id}/tags", json={})
        assert r.status_code == 422

        # Unknown file -> 404.
        r = client.post(f"/api/files/{uuid.uuid4()}/tags", json={"tag_id": tag_id})
        assert r.status_code == 404

        # Remove one assignment; the other stays.
        r = client.delete(f"/api/files/{file_id}/tags/{tag_id}")
        assert r.status_code == 200
        names = {t["display_name"] for t in client.get(f"/api/files/{file_id}/tags").json()["tags"]}
        assert names == {"Sunset"}

        # Removing an assignment that no longer exists -> 404.
        r = client.delete(f"/api/files/{file_id}/tags/{tag_id}")
        assert r.status_code == 404


def test_tags_category_query_param_scopes_to_one_pool(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        client.post("/api/tags", json={"display_name": "Beach"})  # AI vocabulary (default)
        client.post(
            "/api/tags",
            json={"display_name": "Favorite", "is_ai_vocabulary": False, "is_user_defined": True},
        )

        assert {t["display_name"] for t in client.get("/api/tags").json()["tags"]} == {"Beach"}
        assert {t["display_name"] for t in client.get("/api/tags", params={"category": "user"}).json()["tags"]} == {
            "Favorite"
        }


def test_user_defined_tag_endpoint_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        favorite_id = client.post(
            "/api/tags",
            json={"display_name": "Favorite", "is_ai_vocabulary": False, "is_user_defined": True},
        ).json()["id"]

        # Pick an existing user-defined tag by id.
        r = client.post(f"/api/files/{file_id}/tags/user-defined", json={"tag_id": favorite_id})
        assert r.status_code == 200
        names = {t["display_name"] for t in client.get(f"/api/files/{file_id}/tags").json()["tags"]}
        assert names == {"Favorite"}

        # Type a brand-new user-defined tag -- it must join the user-defined
        # pool, not the AI vocabulary or a bare ad-hoc tag.
        r = client.post(f"/api/files/{file_id}/tags/user-defined", json={"display_name": "Rewatch"})
        assert r.status_code == 200
        names = {t["display_name"] for t in client.get(f"/api/files/{file_id}/tags").json()["tags"]}
        assert names == {"Favorite", "Rewatch"}
        assert {t["display_name"] for t in client.get("/api/tags", params={"category": "user"}).json()["tags"]} == {
            "Favorite",
            "Rewatch",
        }
        assert client.get("/api/tags").json()["tags"] == []  # never joins the AI vocabulary

        # Unknown tag_id -> 404.
        r = client.post(f"/api/files/{file_id}/tags/user-defined", json={"tag_id": str(uuid.uuid4())})
        assert r.status_code == 404
        assert r.json()["detail"]["error"]["code"] == "tag_not_found"

        # Neither tag_id nor display_name -> 422.
        r = client.post(f"/api/files/{file_id}/tags/user-defined", json={})
        assert r.status_code == 422

        # Unknown file -> 404.
        r = client.post(f"/api/files/{uuid.uuid4()}/tags/user-defined", json={"tag_id": favorite_id})
        assert r.status_code == 404


def test_tagging_settings_roundtrip_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        r = client.get("/api/tagging-settings")
        assert r.status_code == 200
        assert r.json()["sample_frame_count"] == 9

        r = client.put(
            "/api/tagging-settings",
            json={"sample_frame_count": 6, "combine_into_collage": False, "top_tag_count": 5, "image_resolution": 720},
        )
        assert r.status_code == 200
        assert r.json()["sample_frame_count"] == 6
        assert r.json()["combine_into_collage"] is False
        assert r.json()["image_resolution"] == 720
        assert r.json()["quick_tag_provider_entry_id"] is None


def test_quick_tag_endpoints_over_http(tmp_path, monkeypatch):
    from app import quick_tag, tag_lab

    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        # Nothing run yet -> idle.
        assert client.get(f"/api/files/{file_id}/quick-tag").json()["status"] == "idle"

        # No enabled provider -> refused with a readable code; unknown file -> 404.
        r = client.post(f"/api/files/{file_id}/quick-tag")
        assert r.status_code == 400
        assert r.json()["detail"]["error"]["code"] == "no_provider_enabled"
        r = client.post(f"/api/files/{uuid.uuid4()}/quick-tag")
        assert r.status_code == 404

        # With a provider the POST returns at once with a running state; the
        # background body is replaced by a stub so no network is involved.
        entry = client.post(
            "/api/settings/provider-entries",
            json={
                "provider_type": "openrouter", "display_name": "or", "enabled": True,
                "api_key": "sk-test", "vision_model": "model-a",
            },
        ).json()
        monkeypatch.setattr(quick_tag._executor, "submit", lambda *_a, **_k: None)
        r = client.post(f"/api/files/{file_id}/quick-tag")
        assert r.status_code == 200
        assert (r.json()["status"], r.json()["model_name"]) == ("running", "model-a")

        # A second tap while it is running does not start another run.
        assert client.post(f"/api/files/{file_id}/quick-tag").json()["status"] == "running"

        # Finish it by hand the way the worker would, then clear the dot.
        monkeypatch.setattr(
            tag_lab, "run_tag_lab",
            lambda *_a, **_k: (_ for _ in ()).throw(tag_lab.TagLabError("tag_lab_failed", "nope")),
        )
        quick_tag.run_quick_tag(engine, file_id, entry)
        state = client.get(f"/api/files/{file_id}/quick-tag").json()
        assert (state["status"], state["error"], state["unseen"]) == ("error", "nope", True)
        assert client.post(f"/api/files/{file_id}/quick-tag/seen").json()["unseen"] is False


@pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg/ffprobe not on PATH")
def test_tagging_preview_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        root = tmp_path / "source"
        _source_id, file_id = _insert_source_and_folder(engine, root)
        make_video(root / "clip_0.mp4", duration=3.0, size="320x240")

        r = client.post(
            "/api/tagging-settings/preview",
            json={"file_id": file_id, "sample_frame_count": 4, "combine_into_collage": True, "image_resolution": 128},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["combine_into_collage"] is True
        assert len(body["images"]) == 1
        assert body["images"][0]["width"] % 128 == 0
        assert body["images"][0]["data_url"].startswith("data:image/jpeg;base64,")

        r = client.post(
            "/api/tagging-settings/preview",
            json={"file_id": file_id, "sample_frame_count": 3, "combine_into_collage": False, "image_resolution": 96},
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["images"]) == 3
        assert all(max(img["width"], img["height"]) == 96 for img in body["images"])

        r = client.post(
            "/api/tagging-settings/preview",
            json={
                "file_id": str(uuid.uuid4()),
                "sample_frame_count": 3,
                "combine_into_collage": False,
                "image_resolution": 96,
            },
        )
        assert r.status_code == 404


def test_duplicate_model_is_rejected_over_http_and_existing_duplicates_can_be_merged(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        body = {"provider_type": "openrouter", "vision_model": "openai/gpt-4o-mini"}
        assert client.post("/api/settings/provider-entries", json=body).status_code == 200
        r = client.post("/api/settings/provider-entries", json=body)
        assert r.status_code == 409
        assert r.json()["detail"]["error"]["code"] == "duplicate_entry"

        engine = db_module.get_engine()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO provider_entries (id, provider_type, display_name, enabled, vision_model, batch_enabled,"
                    " sort_order, created_at, updated_at) VALUES ('dup', 'openrouter', 'x', 1, 'openai/gpt-4o-mini', 0, 9,"
                    " '2026-01-01', '2026-01-01')"
                )
            )
        r = client.post("/api/settings/provider-entries/merge-duplicates")
        assert r.status_code == 200
        assert (r.json()["merged_groups"], r.json()["removed_entries"]) == (1, 1)
        assert len(r.json()["entries"]) == 1
        assert client.post("/api/settings/provider-entries/merge-duplicates").json()["removed_entries"] == 0


def test_provider_entries_crud_and_key_masking_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        r = client.get("/api/settings/provider-entries")
        assert r.status_code == 200
        assert r.json()["entries"] == []

        r = client.post(
            "/api/settings/provider-entries",
            json={"provider_type": "openrouter", "vision_model": "test-model", "api_key": "sk-should-not-leak"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["has_api_key"] is True
        assert "api_key" not in body
        assert "sk-should-not-leak" not in r.text
        entry_id = body["id"]

        r = client.post("/api/settings/provider-entries", json={"provider_type": "not-a-provider"})
        assert r.status_code == 400

        r = client.put(
            f"/api/settings/provider-entries/{entry_id}",
            json={"display_name": "Renamed", "enabled": True, "vision_model": "test-model", "batch_enabled": False},
        )
        assert r.status_code == 200
        assert r.json()["display_name"] == "Renamed"

        r = client.put("/api/settings/provider-entries/missing-id", json={"display_name": "x", "enabled": False})
        assert r.status_code == 404

        r = client.delete(f"/api/settings/provider-entries/{entry_id}")
        assert r.status_code == 200
        r = client.delete(f"/api/settings/provider-entries/{entry_id}")
        assert r.status_code == 404


def test_provider_entries_reorder_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        a = client.post("/api/settings/provider-entries", json={"provider_type": "gemini"}).json()
        b = client.post("/api/settings/provider-entries", json={"provider_type": "mistral"}).json()

        r = client.post("/api/settings/provider-entries/reorder", json={"ordered_ids": [b["id"], a["id"]]})
        assert r.status_code == 200
        assert [e["id"] for e in r.json()["entries"]] == [b["id"], a["id"]]

        r = client.post("/api/settings/provider-entries/reorder", json={"ordered_ids": [b["id"]]})
        assert r.status_code == 400


def test_provider_entries_export_omits_keys_unless_requested_over_http(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        client.post("/api/settings/provider-entries", json={"provider_type": "gemini", "api_key": "sk-export-me"})

        r = client.get("/api/settings/provider-entries/export")
        assert r.status_code == 200
        payload = r.json()
        assert "provider_keys" not in payload
        assert "sk-export-me" not in r.text
        assert "api_key" not in payload["entries"][0]
        assert "attachment" in r.headers["content-disposition"]

        r = client.get("/api/settings/provider-entries/export?include_keys=true")
        assert r.json()["provider_keys"] == {"gemini": "sk-export-me"}


def test_provider_entries_import_accepts_provider_keys_and_legacy_entry_keys(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        r = client.post(
            "/api/settings/provider-entries/import",
            json={
                "provider_keys": {"gemini": "sk-gemini-new"},
                "entries": [
                    # Legacy per-entry keys: ignored when the type already has
                    # a key, otherwise the first one becomes the provider key.
                    {"provider_type": "gemini", "api_key": "sk-gemini-old", "notes": "fast"},
                    {"provider_type": "mistral", "vision_model": "m-1", "api_key": "sk-mistral-1"},
                    {"provider_type": "mistral", "vision_model": "m-2", "api_key": "sk-mistral-2"},
                ],
            },
        )
        assert r.status_code == 200
        providers = {p["provider_type"]: p for p in client.get("/api/settings/providers").json()["providers"]}
        assert providers["gemini"]["key_suffix"] == "-new"
        assert providers["mistral"]["key_suffix"] == "al-1"
        entries = client.get("/api/settings/provider-entries").json()["entries"]
        assert entries[0]["notes"] == "fast"


def test_provider_api_key_endpoints_refresh_catalog_and_never_leak_key(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "list_models_for_provider_type", lambda provider_type, api_key: ["m-1", "m-2"])

    with _fresh_client(tmp_path, monkeypatch) as client:
        r = client.put("/api/settings/providers/gemini/api-key", json={"api_key": "sk-secret-9999"})
        assert r.status_code == 200
        assert "sk-secret-9999" not in r.text
        gemini = next(p for p in r.json()["providers"] if p["provider_type"] == "gemini")
        assert gemini["has_api_key"] is True
        assert gemini["key_suffix"] == "9999"
        assert gemini["catalog_count"] == 2

        r = client.get("/api/settings/providers/gemini/models")
        assert [m["model_id"] for m in r.json()["models"]] == ["m-1", "m-2"]

        assert client.put("/api/settings/providers/nope/api-key", json={"api_key": "x"}).status_code == 404

        r = client.delete("/api/settings/providers/gemini/api-key")
        gemini = next(p for p in r.json()["providers"] if p["provider_type"] == "gemini")
        assert gemini["has_api_key"] is False


def test_provider_entry_update_keeps_notes_when_omitted(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        entry = client.post("/api/settings/provider-entries", json={"provider_type": "gemini", "notes": "hi"}).json()
        r = client.put(
            f"/api/settings/provider-entries/{entry['id']}", json={"display_name": "Renamed", "enabled": True}
        )
        assert r.json()["notes"] == "hi"
        r = client.put(
            f"/api/settings/provider-entries/{entry['id']}",
            json={"display_name": "Renamed", "enabled": True, "notes": None},
        )
        assert r.json()["notes"] is None


def test_provider_entries_import_merges_instead_of_duplicating_and_skips_unknown_types(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        client.post(
            "/api/settings/provider-entries",
            json={"provider_type": "gemini", "vision_model": "g-1", "api_key": "sk-export-me"},
        )
        exported = client.get("/api/settings/provider-entries/export?include_keys=true").json()
        exported["entries"].append({**exported["entries"][0], "provider_type": "not-a-provider"})
        exported["entries"].append({**exported["entries"][0], "vision_model": "g-2", "display_name": "New one"})

        r = client.post("/api/settings/provider-entries/import", json=exported)
        assert r.status_code == 200
        report = r.json()
        assert [e["vision_model"] for e in report["entries_added"]] == ["g-2"]
        assert report["entries_existing"] == 1
        assert report["entries_skipped"] == 1
        assert report["keys_set"] == ["gemini"]

        all_entries = client.get("/api/settings/provider-entries").json()["entries"]
        assert [e["vision_model"] for e in all_entries] == ["g-1", "g-2"]
        assert all(e["has_api_key"] for e in all_entries)

        # Re-importing the same file adds nothing.
        again = client.post("/api/settings/provider-entries/import", json=exported).json()
        assert again["entries_added"] == []
        assert len(client.get("/api/settings/provider-entries").json()["entries"]) == 2


def test_provider_entries_import_reports_price_changes_and_keeps_local_stars(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        client.put(
            "/api/settings/model-pricing",
            json={"provider_type": "gemini", "model_name": "gemini-custom",
                  "input_per_million": 1.23, "output_per_million": 4.56},
        )
        client.put("/api/settings/model-stars", json={"provider_type": "gemini", "model_name": "gemini-custom", "stars": 4})
        exported = client.get("/api/settings/provider-entries/export").json()
        assert {"provider_type": "gemini", "model_name": "gemini-custom", "stars": 4} in exported["model_stars"]

        edited = {
            "model_pricing": [
                {"provider_type": "gemini", "model_name": "gemini-custom",
                 "input_per_million": 2.0, "output_per_million": 4.56},
                {"provider_type": "gemini", "model_name": "gemini-brand-new",
                 "input_per_million": 0.1, "output_per_million": 0.2},
            ],
            "model_stars": [
                {"provider_type": "gemini", "model_name": "gemini-custom", "stars": 1},
                {"provider_type": "gemini", "model_name": "gemini-brand-new", "stars": 5},
            ],
        }
        report = client.post("/api/settings/provider-entries/import", json=edited).json()
        assert [p["model_name"] for p in report["prices_added"]] == ["gemini-brand-new"]
        changed = report["prices_changed"][0]
        assert (changed["old_input_per_million"], changed["input_per_million"]) == (1.23, 2.0)
        assert report["stars_set"] == 1
        assert report["stars_kept_local"] == 1

        prices = client.get("/api/settings/model-pricing").json()["prices"]
        assert next(p for p in prices if p["model_name"] == "gemini-custom")["input_per_million"] == 2.0
        stars = {s["model_name"]: s["stars"] for s in client.get("/api/settings/model-stars").json()["stars"]}
        assert stars == {"gemini-custom": 4, "gemini-brand-new": 5}

        last = client.get("/api/settings/provider-entries/last-import").json()["report"]
        assert last["imported_at"] and last["stars_set"] == 1


def test_last_import_report_is_none_before_any_import_and_stars_validate(tmp_path, monkeypatch):
    with _fresh_client(tmp_path, monkeypatch) as client:
        assert client.get("/api/settings/provider-entries/last-import").json() == {"report": None}

        body = {"provider_type": "gemini", "model_name": "m", "stars": 3}
        assert client.put("/api/settings/model-stars", json=body).json()["stars"][0]["stars"] == 3
        assert client.put("/api/settings/model-stars", json={**body, "stars": 6}).status_code == 400
        # -1 is the manual "bad model" mark; 0 and -2 are not ratings.
        assert client.put("/api/settings/model-stars", json={**body, "stars": -1}).json()["stars"][0]["stars"] == -1
        assert client.put("/api/settings/model-stars", json={**body, "stars": 0}).status_code == 400
        assert client.put("/api/settings/model-stars", json={**body, "stars": -2}).status_code == 400
        assert client.put("/api/settings/model-stars", json={**body, "provider_type": "nope"}).status_code == 404
        assert client.put("/api/settings/model-stars", json={**body, "stars": None}).json()["stars"] == []


def test_provider_entries_model_listing_endpoints_over_http(tmp_path, monkeypatch):
    monkeypatch.setattr(
        registry, "list_models_for_provider_type", lambda provider_type, api_key: ["model-a", "model-b"]
    )

    with _fresh_client(tmp_path, monkeypatch) as client:
        r = client.post(
            "/api/settings/provider-entries/models", json={"provider_type": "gemini", "api_key": "sk-test"}
        )
        assert r.status_code == 200
        assert r.json()["models"] == ["model-a", "model-b"]

        entry = client.post(
            "/api/settings/provider-entries", json={"provider_type": "gemini", "api_key": "sk-test"}
        ).json()
        r = client.post(f"/api/settings/provider-entries/{entry['id']}/models")
        assert r.status_code == 200
        assert r.json()["models"] == ["model-a", "model-b"]

        no_key_entry = client.post("/api/settings/provider-entries", json={"provider_type": "mistral"}).json()
        r = client.post(f"/api/settings/provider-entries/{no_key_entry['id']}/models")
        assert r.status_code == 400


def test_tag_job_triggers_require_provider_and_vocabulary(tmp_path, monkeypatch):
    # The job worker thread is live for the duration of this `with` block (see
    # module docstring) and could pick up the job created below before the
    # test finishes; stub the provider call so that never means a real
    # network request with a fake key.
    monkeypatch.setattr(
        registry,
        "score_tags_with_fallback",
        lambda engine, entries, images, tags, dead_entry_ids, **_kwargs: ([50], entries[0]),
    )

    with _fresh_client(tmp_path, monkeypatch) as client:
        engine = db_module.get_engine()
        _source_id, file_id = _insert_source_and_folder(engine, tmp_path / "source")

        r = client.post("/api/jobs/tag-file", json={"file_id": file_id})
        assert r.status_code == 400
        assert r.json()["detail"]["error"]["code"] == "no_provider_configured"

        client.post(
            "/api/settings/provider-entries", json={"provider_type": "openrouter", "enabled": True, "api_key": "sk-test"}
        )

        r = client.post("/api/jobs/tag-file", json={"file_id": file_id})
        assert r.status_code == 400
        assert r.json()["detail"]["error"]["code"] == "empty_tag_vocabulary"

        client.post("/api/tags", json={"display_name": "Beach"})

        r = client.post("/api/jobs/tag-file", json={"file_id": file_id})
        assert r.status_code == 200
        assert r.json()["job_type"] == "tag"

        r = client.post("/api/jobs/tag-directory", json={"path": "does-not-exist"})
        assert r.status_code == 404

        r = client.post("/api/jobs/tag-file", json={"file_id": str(uuid.uuid4())})
        assert r.status_code == 404
