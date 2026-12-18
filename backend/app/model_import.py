"""Merge-style import of the model list (user request): the exported JSON is
meant to be handed to an AI chat that adds missing models and refreshes
prices, then loaded back -- so importing must *merge*, never duplicate or
wipe local state.

* Entries match on `(provider_type, vision_model)` -- the text model is not
  part of the identity (a file edited elsewhere that only differs in it once
  produced a duplicate of every model); an entry with no vision model falls
  back to `(provider_type, text_model)`. An existing match is left untouched
  (its enabled flag, order, name and notes are the user's), only unknown ones
  are created.
* Prices are upserted; the report lists new and changed rates with old/new.
* Personal star ratings from the file only fill models that have none
  locally -- a rating already given here is never overwritten.
* Tag Lab statistics live in their own tables and are never touched.
* API keys are applied only if the file carries them (the default export
  leaves them out).

The returned report is also persisted (`model_ratings.save_import_report()`)
so Settings can show "what changed" for the last import.
"""

from __future__ import annotations

from app import model_pricing, model_ratings, provider_entries, secrets_store

_PRICE_SOURCES = ("manual", "openrouter_api", "catalog_import")


def _entry_key(provider_type: str, vision_model: str | None, text_model: str | None) -> tuple:
    if vision_model:
        return (provider_type, vision_model)
    return (provider_type, None, text_model or None)


def import_models(engine, payload: dict) -> dict:
    entries: list[dict] = payload.get("entries") or []
    prices: list[dict] = payload.get("model_pricing") or []
    stars: list[dict] = payload.get("model_stars") or []
    provider_keys: dict[str, str] = payload.get("provider_keys") or {}

    keys_set = []
    for provider_type, api_key in provider_keys.items():
        if provider_type in provider_entries.PROVIDER_TYPES and api_key:
            secrets_store.set_provider_api_key(provider_type, api_key)
            keys_set.append(provider_type)

    existing = {
        _entry_key(e["provider_type"], e["vision_model"], e["text_model"]) for e in provider_entries.list_entries(engine)
    }
    added_entries = []
    existing_count = 0
    skipped = 0
    for item in entries:
        data = {k: v for k, v in item.items() if k != "sort_order"}
        legacy_key = data.pop("api_key", None)
        key = _entry_key(data.get("provider_type"), data.get("vision_model"), data.get("text_model"))
        if key in existing:
            existing_count += 1
            continue
        try:
            created = provider_entries.create_entry(engine, data)
        except provider_entries.UnknownProviderTypeError:
            skipped += 1
            continue
        except provider_entries.DuplicateEntryError:
            existing_count += 1
            continue
        existing.add(key)
        added_entries.append(
            {
                "provider_type": created["provider_type"],
                "vision_model": created["vision_model"],
                "display_name": created["display_name"],
            }
        )
        # Pre-"one key per provider" export format.
        if legacy_key and not secrets_store.get_provider_api_key(created["provider_type"]):
            secrets_store.set_provider_api_key(created["provider_type"], legacy_key)

    prices_added = []
    prices_changed = []
    prices_unchanged = 0
    for price in prices:
        provider_type, model_name = price.get("provider_type"), price.get("model_name")
        new_in, new_out = price.get("input_per_million"), price.get("output_per_million")
        if not provider_type or not model_name or new_in is None or new_out is None:
            continue
        old = model_pricing.get_price(engine, provider_type, model_name)
        if old == (new_in, new_out):
            prices_unchanged += 1
            continue
        source = price.get("source") if price.get("source") in _PRICE_SOURCES else "catalog_import"
        model_pricing.upsert_price(engine, provider_type, model_name, new_in, new_out, source)
        row = {"provider_type": provider_type, "model_name": model_name, "input_per_million": new_in,
               "output_per_million": new_out}
        if old is None:
            prices_added.append(row)
        else:
            prices_changed.append({**row, "old_input_per_million": old[0], "old_output_per_million": old[1]})

    stars_set = 0
    stars_kept_local = 0
    for item in stars:
        provider_type, model_name, value = item.get("provider_type"), item.get("model_name"), item.get("stars")
        if not provider_type or not model_name or not isinstance(value, int):
            continue
        if not model_ratings.MIN_STARS <= value <= model_ratings.MAX_STARS:
            continue
        if model_ratings.get_stars(engine, provider_type, model_name) is not None:
            stars_kept_local += 1
            continue
        model_ratings.set_stars(engine, provider_type, model_name, value)
        stars_set += 1

    return model_ratings.save_import_report(
        engine,
        {
            "entries_added": added_entries,
            "entries_existing": existing_count,
            "entries_skipped": skipped,
            "prices_added": prices_added,
            "prices_changed": prices_changed,
            "prices_unchanged": prices_unchanged,
            "stars_set": stars_set,
            "stars_kept_local": stars_kept_local,
            "keys_set": keys_set,
        },
    )
