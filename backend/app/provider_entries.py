"""AI provider entry CRUD (Specification §18, Settings §6, API §13).

Unlike the old fixed-4-row `provider_configs` table this replaces, provider
entries are a user-managed, priority-ordered list: any number of entries per
`provider_type` are allowed (e.g. two different Gemini keys/models), created
and deleted freely through the API. `sort_order` is the fallback priority —
the tag job (`app/jobs/tag.py`) tries enabled entries in ascending
`sort_order`, falling through to the next one on failure.

Only non-secret fields live in `provider_entries`; the API key belongs to
the provider type, not the entry -- one key per provider in the local
secrets file (`app/secrets_store.py`), shared by every entry of that type.
It is never returned to the frontend -- only whether one is currently set
(`has_api_key`) and a masked suffix (`key_suffix`). An `api_key` passed to
create/update still sets that shared provider key.

`notes` is a free-form user comment about the model (user request).

A model appears once: `(provider_type, vision_model)` is unique among entries
with a model (user request -- an import once produced pairs of identical
rows). Creating/changing an entry onto a taken pair raises
`DuplicateEntryError`; `duplicate_groups()` / `merge_duplicates()` clean up
rows that already clash. Stars, prices, usage, quality stats and tag history
are all keyed by `(provider_type, model_name)`, not by entry id, so merging
entries never splits or loses them -- only the entry's own settings and the
two id references (`tagging_settings.quick_tag_provider_entry_id`,
`batch_submissions.provider_entry_id`) have to be carried over.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app import secrets_store

PROVIDER_TYPES = ("openrouter", "gemini", "fal", "mistral")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UnknownProviderTypeError(Exception):
    pass


class DuplicateEntryError(Exception):
    """Another entry already holds this `(provider_type, vision_model)`."""


def model_taken(conn, provider_type: str, vision_model: str | None, exclude_id: str | None = None) -> bool:
    """True when an entry other than `exclude_id` already has this model."""
    if not vision_model:
        return False
    row = conn.execute(
        text(
            "SELECT 1 FROM provider_entries WHERE provider_type = :provider_type AND vision_model = :model"
            " AND id IS NOT :exclude_id LIMIT 1"
        ),
        {"provider_type": provider_type, "model": vision_model, "exclude_id": exclude_id},
    ).fetchone()
    return row is not None


def _row_to_dict(row) -> dict:
    return {
        "id": row.id,
        "provider_type": row.provider_type,
        "display_name": row.display_name,
        "enabled": bool(row.enabled),
        "vision_model": row.vision_model,
        "text_model": row.text_model,
        "batch_enabled": bool(row.batch_enabled),
        "sort_order": row.sort_order,
        "notes": row.notes,
        "has_api_key": secrets_store.get_provider_api_key(row.provider_type) is not None,
        "key_suffix": secrets_store.get_provider_api_key_suffix(row.provider_type),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def list_entries(engine) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM provider_entries ORDER BY sort_order, created_at")).all()
    return [_row_to_dict(row) for row in rows]


def get_entry(engine, entry_id: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM provider_entries WHERE id = :id"), {"id": entry_id}).fetchone()
    return _row_to_dict(row) if row else None


def create_entry(engine, data: dict) -> dict:
    provider_type = data.get("provider_type")
    if provider_type not in PROVIDER_TYPES:
        raise UnknownProviderTypeError(f"Unknown provider type: {provider_type}")

    entry_id = str(uuid.uuid4())
    now = _now()
    vision_model = data.get("vision_model") or None
    with engine.begin() as conn:
        if model_taken(conn, provider_type, vision_model):
            raise DuplicateEntryError(f"The model {provider_type}/{vision_model} is already in the list.")
        next_order = conn.execute(text("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM provider_entries")).scalar()
        conn.execute(
            text(
                """
                INSERT INTO provider_entries
                    (id, provider_type, display_name, enabled, vision_model, text_model,
                     batch_enabled, notes, sort_order, created_at, updated_at)
                VALUES (:id, :provider_type, :display_name, :enabled, :vision_model, :text_model,
                        :batch_enabled, :notes, :sort_order, :now, :now)
                """
            ),
            {
                "id": entry_id,
                "provider_type": provider_type,
                "display_name": data.get("display_name") or f"{provider_type}/{data.get('vision_model') or '?'}",
                "enabled": bool(data.get("enabled", True)),
                "vision_model": vision_model,
                "text_model": data.get("text_model"),
                "batch_enabled": bool(data.get("batch_enabled", False)),
                "notes": data.get("notes"),
                "sort_order": next_order,
                "now": now,
            },
        )
    if data.get("api_key"):
        secrets_store.set_provider_api_key(provider_type, data["api_key"])
    return get_entry(engine, entry_id)


def update_entry(engine, entry_id: str, data: dict) -> dict | None:
    existing = get_entry(engine, entry_id)
    if existing is None:
        return None

    merged = {**existing, **data}
    now = _now()
    with engine.begin() as conn:
        # Only a *change of model* is checked, so the other fields of a row that
        # already clashes (before the user merges duplicates) stay editable.
        if merged["vision_model"] != existing["vision_model"] and model_taken(
            conn, existing["provider_type"], merged["vision_model"], exclude_id=entry_id
        ):
            raise DuplicateEntryError(
                f"The model {existing['provider_type']}/{merged['vision_model']} is already in the list."
            )
        conn.execute(
            text(
                """
                UPDATE provider_entries
                SET display_name = :display_name, enabled = :enabled, vision_model = :vision_model,
                    text_model = :text_model, batch_enabled = :batch_enabled, notes = :notes,
                    updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "display_name": merged["display_name"],
                "enabled": bool(merged["enabled"]),
                "vision_model": merged["vision_model"],
                "text_model": merged["text_model"],
                "batch_enabled": bool(merged["batch_enabled"]),
                "notes": merged["notes"],
                "now": now,
                "id": entry_id,
            },
        )
    if data.get("api_key"):
        secrets_store.set_provider_api_key(existing["provider_type"], data["api_key"])
    return get_entry(engine, entry_id)


def delete_entry(engine, entry_id: str) -> bool:
    with engine.begin() as conn:
        result = conn.execute(text("DELETE FROM provider_entries WHERE id = :id"), {"id": entry_id})
    if result.rowcount > 0:
        # Pre-migration per-entry key, if one was left behind.
        secrets_store.delete_entry_api_key(entry_id)
        return True
    return False


def reorder_entries(engine, ordered_ids: list[str]) -> list[dict]:
    with engine.begin() as conn:
        existing_ids = {row.id for row in conn.execute(text("SELECT id FROM provider_entries"))}
        if set(ordered_ids) != existing_ids:
            raise ValueError("Reorder list must contain exactly the current set of provider entry ids.")
        now = _now()
        for index, entry_id in enumerate(ordered_ids):
            conn.execute(
                text("UPDATE provider_entries SET sort_order = :order, updated_at = :now WHERE id = :id"),
                {"order": index, "now": now, "id": entry_id},
            )
    return list_entries(engine)


def duplicate_groups(engine) -> list[list[dict]]:
    """Entries sharing one `(provider_type, vision_model)`, each group in
    priority order (best first). Entries without a model never clash."""
    groups: dict[tuple, list[dict]] = {}
    for entry in list_entries(engine):
        if entry["vision_model"]:
            groups.setdefault((entry["provider_type"], entry["vision_model"]), []).append(entry)
    return [group for group in groups.values() if len(group) > 1]


def _default_name(entry: dict) -> str:
    return f"{entry['provider_type']}/{entry['vision_model'] or '?'}"


def merge_duplicates(engine) -> dict:
    """Folds every duplicate group into its highest-priority entry and returns
    `{"groups": n, "removed": m}`.

    The survivor keeps its place in the order. It becomes enabled / batch-enabled
    if any member was, takes a custom display name over a default one, the first
    text model set, and the distinct notes of all members. Anything that pointed
    at a removed entry (quick-tag choice, batch submissions) is re-pointed first.
    """
    groups = duplicate_groups(engine)
    removed_ids: list[str] = []
    now = _now()
    with engine.begin() as conn:
        for group in groups:
            survivor, others = group[0], group[1:]
            custom_name = next((e["display_name"] for e in group if e["display_name"] != _default_name(e)), None)
            notes = "\n".join(dict.fromkeys(e["notes"].strip() for e in group if e["notes"] and e["notes"].strip()))
            conn.execute(
                text(
                    """
                    UPDATE provider_entries
                    SET display_name = :display_name, enabled = :enabled, text_model = :text_model,
                        batch_enabled = :batch_enabled, notes = :notes, updated_at = :now
                    WHERE id = :id
                    """
                ),
                {
                    "display_name": custom_name or survivor["display_name"],
                    "enabled": any(e["enabled"] for e in group),
                    "text_model": next((e["text_model"] for e in group if e["text_model"]), None),
                    "batch_enabled": any(e["batch_enabled"] for e in group),
                    "notes": notes or None,
                    "now": now,
                    "id": survivor["id"],
                },
            )
            for other in others:
                params = {"keep": survivor["id"], "old": other["id"]}
                conn.execute(
                    text("UPDATE tagging_settings SET quick_tag_provider_entry_id = :keep WHERE quick_tag_provider_entry_id = :old"),
                    params,
                )
                conn.execute(
                    text("UPDATE batch_submissions SET provider_entry_id = :keep WHERE provider_entry_id = :old"), params
                )
                conn.execute(text("DELETE FROM provider_entries WHERE id = :old"), params)
                removed_ids.append(other["id"])
    for entry_id in removed_ids:
        # Pre-migration per-entry key, if one was left behind.
        secrets_store.delete_entry_api_key(entry_id)
    return {"groups": len(groups), "removed": len(removed_ids)}


def migrate_api_keys(conn) -> None:
    """Called once from `init_db()` (migration 49): copies the old
    per-entry keys to one key per provider type, highest-priority entry
    first. See `secrets_store.migrate_entry_keys_to_provider_keys()`."""
    rows = conn.execute(text("SELECT id, provider_type FROM provider_entries ORDER BY sort_order, created_at")).all()
    secrets_store.migrate_entry_keys_to_provider_keys([(row.id, row.provider_type) for row in rows])


def entry_ids_by_type(engine, provider_type: str) -> list[str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id FROM provider_entries WHERE provider_type = :provider_type"),
            {"provider_type": provider_type},
        ).all()
    return [row.id for row in rows]


def delete_legacy_entry_keys(engine, provider_type: str) -> None:
    """Drops the pre-migration per-entry keys left behind for
    `provider_type` once the user has checked the shared provider key."""
    for entry_id in entry_ids_by_type(engine, provider_type):
        secrets_store.delete_entry_api_key(entry_id)
