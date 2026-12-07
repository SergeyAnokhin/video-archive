"""Per-job folder-listing checkpoints for the `rescan` job types.

A rescan of a huge share spends hours listing folders; a backend restart, a
network drop or a sleeping laptop used to throw all of it away. Every folder
listing the job obtains is saved here the moment it arrives, keyed by the job
id, so a restart/resume of the same job replays the saved listings instead of
asking the source again and only lists what is still missing.

Lifecycle: the rows belong to the job -- `service.restart_job()` moves them to
the new job, and they are deleted with the job (delete / retention sweep /
source switch) and when the job completes. An empty listing is never saved:
the source backends report an unreadable folder (e.g. a dropped SMB
connection) as an empty one, and replaying that would make the failure
permanent; re-listing a genuinely empty folder costs one call.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import text

from app.sources.entries import Entry, EntryStat


def save_listing(engine, job_id: str, dir_rel: str, entries: list[Entry]) -> None:
    if not entries:
        return
    payload = json.dumps(
        [
            [e.name, 1, None, None] if e.is_dir else [e.name, 0, e.stat.size, e.stat.modified_at]
            for e in entries
        ],
        separators=(",", ":"),
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT OR REPLACE INTO rescan_checkpoint_dirs (job_id, dir_rel, entries, scanned_at) "
                "VALUES (:job_id, :dir_rel, :entries, :now)"
            ),
            {"job_id": job_id, "dir_rel": dir_rel, "entries": payload, "now": datetime.now(timezone.utc).isoformat()},
        )


def load_listing(engine, job_id: str, dir_rel: str) -> list[Entry] | None:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT entries FROM rescan_checkpoint_dirs WHERE job_id = :job_id AND dir_rel = :dir_rel"),
            {"job_id": job_id, "dir_rel": dir_rel},
        ).fetchone()
    if row is None:
        return None
    return [
        Entry(name=name, is_dir=True, stat=None)
        if is_dir
        else Entry(name=name, is_dir=False, stat=EntryStat(size=size, modified_at=modified_at))
        for name, is_dir, size, modified_at in json.loads(row.entries)
    ]


def count(engine, job_id: str) -> int:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT COUNT(*) FROM rescan_checkpoint_dirs WHERE job_id = :job_id"), {"job_id": job_id}
        ).scalar_one()


def move(engine, from_job_id: str, to_job_id: str) -> None:
    """Hand a job's checkpoints to the job that restarts it."""
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE rescan_checkpoint_dirs SET job_id = :to_id WHERE job_id = :from_id"),
            {"to_id": to_job_id, "from_id": from_job_id},
        )


def purge_orphans(engine) -> int:
    """Delete checkpoints nobody can use any more: their job no longer exists
    (deleted, swept, or an abandoned handler thread saved after the job was
    removed) or already completed. Returns the number of listings removed.
    Called from `service.run_retention_sweep()` -- at worker start and then
    about once a minute between jobs."""
    with engine.begin() as conn:
        result = conn.execute(
            text(
                """
                DELETE FROM rescan_checkpoint_dirs
                WHERE NOT EXISTS (
                    SELECT 1 FROM jobs
                    WHERE jobs.id = rescan_checkpoint_dirs.job_id AND jobs.status != 'completed'
                )
                """
            )
        )
    return result.rowcount


def clear(engine, job_id: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM rescan_checkpoint_dirs WHERE job_id = :job_id"), {"job_id": job_id})
