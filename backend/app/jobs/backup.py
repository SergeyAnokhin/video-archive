"""`backup` job execution (Job Model, Specification §19): wraps
`app/backup.py`'s `create_backup()` in a job since it writes to the source's
technical folder and, for SMB, involves a network round-trip. A single,
fast, whole-source action with no per-file notion, so it never creates job
items (same reasoning as `optimize_db`).

`queue_automatic_backup()` is the schedule: the job worker calls it now and
then, and it queues a normal `backup` job once the active source's last backup
is older than the configured interval."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app import backup, backup_settings
from app.jobs import service
from app.sources import get_source_access


# After an automatic backup was queued (it may have failed: the source was
# offline), leave the source alone this long before trying again.
AUTO_BACKUP_RETRY_HOURS = 6


def queue_automatic_backup(engine) -> str | None:
    """Queues a `backup` job when one is due; returns its id. Local database
    reads only, so checking never wakes up the source's disks."""
    interval_days = backup_settings.get_settings(engine)["auto_backup_interval_days"]
    if interval_days <= 0:
        return None
    now = datetime.now(timezone.utc)
    with engine.connect() as conn:
        source = conn.execute(text("SELECT id, last_backup_at FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
        if source is None:
            return None
        if source.last_backup_at and now - datetime.fromisoformat(source.last_backup_at) < timedelta(days=interval_days):
            return None
        # Nothing scanned yet: an empty backup would only push a useful one out.
        if conn.execute(text("SELECT 1 FROM files WHERE source_id = :id LIMIT 1"), {"id": source.id}).fetchone() is None:
            return None
        recent_attempt = conn.execute(
            text(
                "SELECT 1 FROM jobs WHERE job_type = 'backup' "
                "AND (status IN ('queued', 'running', 'paused') OR created_at > :retry_after) LIMIT 1"
            ),
            {"retry_after": (now - timedelta(hours=AUTO_BACKUP_RETRY_HOURS)).isoformat()},
        ).fetchone()
        if recent_attempt is not None:
            return None
    return service.create_job(engine, "backup", "maintenance", None, {"include_secrets": False, "automatic": True})["id"]


def run_backup_job(engine, job: dict) -> tuple[str, str]:
    params = job["parameters"] or {}
    include_secrets = bool(params.get("include_secrets", False))

    with engine.connect() as conn:
        source_row = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
    if source_row is None:
        raise RuntimeError("No active source is configured.")

    access = get_source_access(source_row)
    result = backup.create_backup(engine, access, source_row, include_secrets=include_secrets)

    message = f"Backup created: {result['filename']}"
    if result.get("removed_old_backups"):
        message += f" ({result['removed_old_backups']} old backup(s) removed by retention)."
    service.log_event(engine, job["id"], None, "info", "job_item_completed", message)
    return "completed", message
