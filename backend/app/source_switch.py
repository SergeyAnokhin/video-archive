"""Shared "switch the active source" flow (user request): replaces the old
destructive single-slot model (every `PUT /source` wiped *all* `sources` rows
and every source-scoped table, with no way back) with support for several
saved sources that can be switched between without losing each one's own
data.

Local metadata (`directories`/`files`/`file_tags`/...) only ever holds the
currently active source's rows -- switching away from a source first backs
it up (`app/backup.py`, written to that source's own `.video-archive/
backups/`) before wiping, and switching to a source auto-restores its own
scoped data from its most recent backup if one exists there. Global settings
tables are never touched by this flow (`include_global=False`), since the
user wants app-wide settings shared across every source, not overwritten by
whatever an old backup happened to contain.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text

from app import backup
from app.jobs import service
from app.sources import get_source_access

# Wiped unconditionally on every switch, same as the original `PUT /source`
# handler. `jobs`/`job_items`/`app_events` have no `source_id` column (job
# history is short-lived 24h-retention data, never backed up -- see
# `app/backup.py`), so they are simply cleared rather than scoped.
_SCOPED_DELETE_STATEMENTS = (
    "DELETE FROM file_tags",
    "DELETE FROM file_similarity_signatures",
    "DELETE FROM duplicate_pairs",
    "DELETE FROM duplicate_run",
    "DELETE FROM duplicate_signatures",
    "DELETE FROM duplicate_quick_hashes",
    "DELETE FROM duplicate_dismissed",
    "DELETE FROM app_events",
    "DELETE FROM job_items",
    "DELETE FROM rescan_checkpoint_dirs",
    "DELETE FROM jobs",
    "DELETE FROM files",
    "DELETE FROM directories",
)


class PreviousSourceBackupError(Exception):
    """Backing up the outgoing source failed (typically it is unreachable or
    its saved credentials no longer work). Nothing has been changed yet when
    this is raised, so the caller can report it and let the user retry or
    explicitly switch anyway with `skip_backup=True`."""

    def __init__(self, source_name: str, reason: str):
        super().__init__(reason)
        self.source_name = source_name
        self.reason = reason


def _needs_first_scan(engine, source_id: str) -> bool:
    with engine.connect() as conn:
        has_dirs = conn.execute(
            text("SELECT 1 FROM directories WHERE source_id = :sid LIMIT 1"), {"sid": source_id}
        ).fetchone()
        if has_dirs:
            return False
        pending = conn.execute(
            text(
                "SELECT 1 FROM jobs WHERE job_type = 'rescan' "
                "AND status IN ('queued', 'running', 'pausing', 'paused') LIMIT 1"
            )
        ).fetchone()
    return pending is None


def switch_active_source(engine, new_row, *, skip_backup: bool = False) -> dict:
    """Activate `new_row` (an existing `sources` table row). Returns
    `{"row": <refreshed row>, "detected_backups": [...], "auto_restored": {...} | None}`.

    The outgoing source is backed up first. If that fails and `skip_backup`
    is false, `PreviousSourceBackupError` is raised before anything is
    modified; with `skip_backup=True` the failure is ignored and the
    outgoing source's local metadata is discarded (user request: a broken
    old source must never block switching away from it)."""
    with engine.connect() as conn:
        old_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()

    already_active = old_row is not None and old_row.id == new_row.id
    if not already_active and old_row is not None and not skip_backup:
        try:
            backup.create_backup(engine, get_source_access(old_row), old_row)
        except Exception as exc:  # noqa: BLE001 - any failure reaching/writing the old source
            raise PreviousSourceBackupError(old_row.name, str(exc) or type(exc).__name__) from exc

    now = datetime.now(timezone.utc).isoformat()
    if not already_active:
        with engine.begin() as conn:
            conn.execute(text("UPDATE sources SET is_active = 0 WHERE is_active = 1"))
            conn.execute(
                text("UPDATE sources SET is_active = 1, updated_at = :now WHERE id = :id"),
                {"now": now, "id": new_row.id},
            )
            for statement in _SCOPED_DELETE_STATEMENTS:
                conn.execute(text(statement))

    access = get_source_access(new_row)
    detected_backups = backup.list_backups(access)
    auto_restored = None
    if not already_active and detected_backups:
        try:
            result = backup.restore_backup(
                engine, access, new_row, detected_backups[0]["id"], include_global=False
            )
            auto_restored = {"backup_id": detected_backups[0]["id"], "counts": result["counts"]}
        except backup.RestoreError:
            pass

    # Diff-based (the same `rescan` job the "rescan whole library" button
    # uses), so this reconciles any filesystem drift since the backup was
    # taken -- or does a first-time scan when there was nothing to restore --
    # while preserving ids/tags the restore just put in place. Runs as a
    # background job rather than a synchronous walk here: a full walk of a
    # large/slow share (SMB especially) can take a while, and a job gives the
    # frontend live per-item progress (top-bar activity indicator, Jobs
    # modal) instead of a request that blocks with no feedback until the
    # whole tree has been walked.
    #
    # Skipped when `already_active`: that means `new_row` has the same
    # (protocol, root_path) as what was already active -- e.g. a user request
    # to reconnect the same source with new connection parameters (host,
    # credentials, direct-access toggle) -- so the data on disk hasn't
    # changed and there's nothing to reconcile. Exception: a reconnect to a
    # source that has no directory rows at all (its first scan never ran or
    # was lost, e.g. the job was wiped) would otherwise stay empty forever
    # (`GET /directories/children` 404s), so it gets the first-time scan unless
    # a rescan is already queued/running.
    scan_job = None
    if not already_active or _needs_first_scan(engine, new_row.id):
        scan_job = service.create_job(
            engine, job_type="rescan", scope_type="source", scope_ref=None, parameters={"path": ""}
        )

    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM sources WHERE id = :id"), {"id": new_row.id}).fetchone()

    return {
        "row": row,
        "detected_backups": detected_backups,
        "auto_restored": auto_restored,
        "scan_job": scan_job,
    }
