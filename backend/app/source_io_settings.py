"""Global "source access" settings singleton (user request 2026-12-10): two
opt-in remedies for slow/unstable previews on a network source (SMB).

The problem they address: every SMB call in the process queues behind one
lock on one connection (`app/sources/smb_backend.py`), so opening a folder
with dozens of previews serves them strictly one at a time, and one stalled
call delays or fails the rest. Both settings default to *off* / today's
behavior:

* `smb_pool_size` -- how many independent SMB connections the backend may use
  at once (1 = the single shared connection that has always been used).
* `preview_cache_*` -- keep a local on-disk copy of the preview GIF/JPEG files
  already read from the source, so a second visit to a folder doesn't touch
  the network at all (`app/preview_cache.py`).

Same singleton pattern as `performance_settings`.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text

DEFAULT_SMB_POOL_SIZE = 1
MIN_SMB_POOL_SIZE = 1
MAX_SMB_POOL_SIZE = 8

DEFAULT_PREVIEW_CACHE_ENABLED = False
DEFAULT_PREVIEW_CACHE_MAX_MB = 1024
MIN_PREVIEW_CACHE_MAX_MB = 16
MAX_PREVIEW_CACHE_MAX_MB = 102400

# Entries not read for this many days are dropped (0 = keep until evicted by
# size or cleared by hand).
DEFAULT_PREVIEW_CACHE_MAX_AGE_DAYS = 30
MIN_PREVIEW_CACHE_MAX_AGE_DAYS = 0
MAX_PREVIEW_CACHE_MAX_AGE_DAYS = 3650


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clamp(value, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def _row_to_dict(row) -> dict:
    return {
        "smb_pool_size": row.smb_pool_size,
        "preview_cache_enabled": bool(row.preview_cache_enabled),
        "preview_cache_max_mb": row.preview_cache_max_mb,
        "preview_cache_max_age_days": row.preview_cache_max_age_days,
        "updated_at": row.updated_at,
    }


def get_settings(engine) -> dict:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM source_io_settings WHERE id = 1")).fetchone()
    return _row_to_dict(row)


def update_settings(engine, data: dict) -> dict:
    current = get_settings(engine)
    merged = {**current, **{k: v for k, v in data.items() if k in current}}
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE source_io_settings SET smb_pool_size = :pool, preview_cache_enabled = :enabled, "
                "preview_cache_max_mb = :max_mb, preview_cache_max_age_days = :max_age, updated_at = :now "
                "WHERE id = 1"
            ),
            {
                "pool": _clamp(merged["smb_pool_size"], MIN_SMB_POOL_SIZE, MAX_SMB_POOL_SIZE),
                "enabled": 1 if merged["preview_cache_enabled"] else 0,
                "max_mb": _clamp(merged["preview_cache_max_mb"], MIN_PREVIEW_CACHE_MAX_MB, MAX_PREVIEW_CACHE_MAX_MB),
                "max_age": _clamp(
                    merged["preview_cache_max_age_days"], MIN_PREVIEW_CACHE_MAX_AGE_DAYS, MAX_PREVIEW_CACHE_MAX_AGE_DAYS
                ),
                "now": _now(),
            },
        )
    return get_settings(engine)


def apply_runtime_settings(engine) -> None:
    """Pushes the persisted pool size into the live SMB backend. Called at
    startup and after every settings update (the pool is process state, not
    something a request can read from the DB on demand)."""
    from app.sources import smb_backend

    smb_backend.set_pool_size(get_settings(engine)["smb_pool_size"])


def seed_default_settings(conn) -> None:
    """Idempotently insert the singleton row (migration 53)."""
    conn.execute(
        text(
            "INSERT OR IGNORE INTO source_io_settings "
            "(id, smb_pool_size, preview_cache_enabled, preview_cache_max_mb, preview_cache_max_age_days, updated_at) "
            "VALUES (1, :pool, :enabled, :max_mb, :max_age, :now)"
        ),
        {
            "pool": DEFAULT_SMB_POOL_SIZE,
            "enabled": 1 if DEFAULT_PREVIEW_CACHE_ENABLED else 0,
            "max_mb": DEFAULT_PREVIEW_CACHE_MAX_MB,
            "max_age": DEFAULT_PREVIEW_CACHE_MAX_AGE_DAYS,
            "now": _now(),
        },
    )
