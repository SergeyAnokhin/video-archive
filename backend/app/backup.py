"""Backup creation and restore (Specification §19, Backup Format).

A backup is a single zip package written into the source's technical folder
(`.video-archive/backups/`, Specification §5.3) via `SourceAccess`, so it
works the same way for `local` and `smb` sources and survives a local
metadata wipe (source switch) since it never leaves the source disk.

Package contents (see `docs/spec/backup-format.md`):

- `manifest.json`: backup id, timestamps, app/schema version, source name.
- `data.json`: the local metadata a source switch wipes (`directories`,
  `files`, `file_tags`) plus the global settings entities backup-format.md
  lists as included data (conversion/photo profiles, tag catalog, preview/
  tagging/provider/playback/backup/interface settings, model pricing and
  ratings, Tag Lab history) and the machine-specific settings (performance,
  conversion thresholds, I/O, monitoring, log rotation), stamped with the
  `machine_id` in the manifest: restore applies the latter only on the same
  system unless told otherwise. Video files, preview collages,
  and job history are deliberately not included (backup-format.md "Excluded
  Data"; job history is short-lived 24h-retention data, not durable state).
- `secrets.env` (optional): a raw copy of the local secrets file, included
  only when the user explicitly opts in at backup time (`include_secrets`).

Restore is a full replace for the source-scoped tables (they belong to
*this* source only) and an upsert-by-id for the global settings tables (so a
restore never deletes a global entity the backup simply didn't know about).
"""

from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from datetime import datetime, timezone

from sqlalchemy import text

from app import backup_settings as backup_settings_service
from app import machine_id, provider_entries, secrets_store
from app.config import APP_VERSION

BACKUP_DIR = ".video-archive/backups"
MANIFEST_NAME = "manifest.json"
DATA_NAME = "data.json"
SECRETS_NAME = "secrets.env"

# Tables restored with a full delete-then-reinsert scoped to the active
# source (their rows only ever make sense for one specific source).
_SOURCE_SCOPED_TABLES = ("directories", "files")

# Tables restored with an upsert-by-id (global settings, not tied to a
# source, so restoring must not wipe entries the backup didn't include).
#
# Not captured at all: usage/job/duplicate/sample history.
_GLOBAL_SINGLE_TABLES = (
    "preview_settings",
    "tagging_settings",
    "playback_settings",
    "backup_settings",
    "interface_settings",
)
_GLOBAL_MULTI_TABLES = (
    "conversion_profiles",
    "tag_catalog",
    "provider_entries",
    "preview_layout_presets",
    "image_profiles",
    "model_pricing",
    "model_ratings",
    # Tag Lab / tag-tuning history: feeds the model quality indicator.
    "tag_lab_runs",
    "tag_lab_tag_feedback",
    "tag_lab_applies",
    "tag_benchmark_results",
)

# Tuned per machine (hardware, disks, network). Always written to the package
# (stamped with the machine id), but restored only when the restoring system
# has the same machine id as the backup -- or when the user explicitly asks.
# `conversion_profiles.hardware_accel` follows the same rule.
_MACHINE_SPECIFIC_TABLES = (
    "performance_settings",
    "conversion_settings",
    "source_io_settings",
    "resource_monitor_settings",
    "backend_health_settings",
    "log_rotation_settings",
)


class RestoreError(Exception):
    """Raised when a backup package is missing, invalid, or incompatible."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_timestamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _insert_or_replace(conn, table: str, row: dict) -> None:
    columns = list(row.keys())
    column_list = ", ".join(columns)
    placeholders = ", ".join(f":{c}" for c in columns)
    conn.execute(text(f"INSERT OR REPLACE INTO {table} ({column_list}) VALUES ({placeholders})"), row)


# --- listing --------------------------------------------------------------


def _read_manifest(access, rel_path: str) -> dict:
    with access.local_copy(rel_path) as local_path:
        with zipfile.ZipFile(local_path, "r") as zf:
            return json.loads(zf.read(MANIFEST_NAME))


def _same_machine(manifest: dict) -> bool:
    """False for backups made before machine ids existed."""
    backup_machine = manifest.get("machine_id")
    return bool(backup_machine) and backup_machine == machine_id.get_machine_id()


def list_backups(access) -> list[dict]:
    """Backups found in the active source's technical folder, newest first.
    Returns `[]` (rather than erroring) when the folder doesn't exist yet."""
    entries = access.scandir(BACKUP_DIR)
    backups: list[dict] = []
    for entry in entries:
        if entry.is_dir or not entry.name.endswith(".zip"):
            continue
        rel_path = f"{BACKUP_DIR}/{entry.name}"
        try:
            manifest = _read_manifest(access, rel_path)
        except Exception:  # noqa: BLE001 - a corrupt/unreadable package is skipped, not fatal
            continue
        backups.append(
            {
                "id": entry.name[: -len(".zip")],
                "filename": entry.name,
                "size_bytes": entry.stat.size if entry.stat else None,
                **manifest,
                "machine_match": _same_machine(manifest),
            }
        )
    backups.sort(key=lambda b: b["created_at"], reverse=True)
    return backups


# --- create -----------------------------------------------------------------


def _collect_data(engine, source_id: str) -> dict:
    with engine.connect() as conn:
        directories = [dict(r._mapping) for r in conn.execute(
            text("SELECT * FROM directories WHERE source_id = :sid"), {"sid": source_id}
        )]
        files = [dict(r._mapping) for r in conn.execute(
            text("SELECT * FROM files WHERE source_id = :sid"), {"sid": source_id}
        )]
        file_tags = [dict(r._mapping) for r in conn.execute(
            text(
                "SELECT ft.* FROM file_tags ft JOIN files f ON ft.file_id = f.id WHERE f.source_id = :sid"
            ),
            {"sid": source_id},
        )]
        global_rows = {
            table: [
                dict(r._mapping)
                for r in conn.execute(
                    text(f"SELECT * FROM {table}" + (" WHERE is_builtin = 0" if table == "preview_layout_presets" else ""))
                )
            ]
            for table in (*_GLOBAL_MULTI_TABLES, *_GLOBAL_SINGLE_TABLES, *_MACHINE_SPECIFIC_TABLES)
        }

    return {
        "directories": directories,
        "files": files,
        "file_tags": file_tags,
        **global_rows,
    }


def create_backup(engine, access, source_row, include_secrets: bool = False) -> dict:
    backup_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    manifest = {
        "backup_id": backup_id,
        "created_at": now.isoformat(),
        "app_version": APP_VERSION,
        "schema_version": _schema_version(),
        "source_name": source_row.name,
        "includes_secrets": bool(include_secrets and secrets_store.SECRETS_PATH.exists()),
        "includes_machine_settings": True,
        "machine_id": machine_id.get_machine_id(),
        "machine_name": machine_id.get_machine_name(),
    }
    data = _collect_data(engine, source_row.id)
    filename = f"{_format_timestamp(now)}_{backup_id[:8]}.zip"

    with access.stage_output_dir(BACKUP_DIR) as stage_dir:
        local_zip = stage_dir / filename
        with zipfile.ZipFile(local_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
            zf.writestr(DATA_NAME, json.dumps(data))
            if manifest["includes_secrets"]:
                zf.write(secrets_store.SECRETS_PATH, SECRETS_NAME)
        access.commit_new_file(local_zip, f"{BACKUP_DIR}/{filename}")

    with engine.begin() as conn:
        conn.execute(
            text("UPDATE sources SET last_backup_at = :now WHERE id = :id"), {"now": now.isoformat(), "id": source_row.id}
        )
    removed = _enforce_retention(engine, access)
    return {**manifest, "filename": filename, "removed_old_backups": removed}


def _schema_version() -> int:
    from app.db import SCHEMA_VERSION

    return SCHEMA_VERSION


def _enforce_retention(engine, access) -> int:
    settings = backup_settings_service.get_settings(engine)
    retention = max(1, settings["retention_count"])
    backups = list_backups(access)
    if len(backups) <= retention:
        return 0

    stale = backups[retention:]  # already sorted newest-first, so the tail is the oldest
    removed = 0
    for entry in stale:
        try:
            access.remote_remove(f"{BACKUP_DIR}/{entry['filename']}")
            removed += 1
        except Exception:  # noqa: BLE001 - best-effort cleanup, a failed delete isn't fatal
            pass
    return removed


# --- delete -----------------------------------------------------------------


def delete_backup(access, backup_id: str) -> bool:
    rel_path = f"{BACKUP_DIR}/{backup_id}.zip"
    if not access.exists(rel_path):
        return False
    access.remote_remove(rel_path)
    return True


# --- download / upload ------------------------------------------------------

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class BackupImportError(Exception):
    """Raised when an uploaded file is not a usable backup package."""


class BackupExistsError(Exception):
    """Raised when an uploaded package is already among the source's backups."""


def read_backup_bytes(access, backup_id: str) -> bytes | None:
    """Raw zip of a backup (for saving it to the user's own disk), or `None`
    when there is no such backup. An id that is not a bare filename stem is
    treated as not found, so it can never reach outside the backups folder."""
    if not _SAFE_ID.fullmatch(backup_id):
        return None
    rel_path = f"{BACKUP_DIR}/{backup_id}.zip"
    if not access.exists(rel_path):
        return None
    with access.local_copy(rel_path) as local_zip:
        return local_zip.read_bytes()


def import_backup(access, data: bytes) -> dict:
    """Store an uploaded backup zip among the source's backups, so it shows in
    the list and can be restored like one made here. Retention is not applied:
    an old package uploaded on purpose must not be pruned at once as "oldest";
    the next regular backup trims the list as usual."""
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = zf.namelist()
            if MANIFEST_NAME not in names or DATA_NAME not in names:
                raise BackupImportError("Not a backup package: manifest or data is missing.")
            manifest = json.loads(zf.read(MANIFEST_NAME))
            json.loads(zf.read(DATA_NAME))
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BackupImportError(f"Not a backup package: {exc}") from exc

    backup_id = manifest.get("backup_id") if isinstance(manifest, dict) else None
    created_at = manifest.get("created_at") if isinstance(manifest, dict) else None
    if not isinstance(backup_id, str) or not _SAFE_ID.fullmatch(backup_id) or not isinstance(created_at, str):
        raise BackupImportError("Not a backup package: manifest is incomplete.")
    try:
        stamp = _format_timestamp(datetime.fromisoformat(created_at))
    except ValueError as exc:
        raise BackupImportError("Not a backup package: bad creation time.") from exc

    # Same naming as `create_backup`, so a downloaded-then-uploaded package
    # lands under its original name.
    filename = f"{stamp}_{backup_id[:8]}.zip"
    rel_path = f"{BACKUP_DIR}/{filename}"
    if access.exists(rel_path) or any(b["backup_id"] == backup_id for b in list_backups(access)):
        raise BackupExistsError(backup_id)

    with access.stage_output_dir(BACKUP_DIR) as stage_dir:
        local_zip = stage_dir / filename
        local_zip.write_bytes(data)
        access.commit_new_file(local_zip, rel_path)
    return {"id": filename[: -len(".zip")], "filename": filename, **manifest}


# --- restore ------------------------------------------------------------


def restore_backup(
    engine,
    access,
    source_row,
    backup_id: str,
    *,
    include_global: bool = True,
    include_machine_settings: bool | None = None,
) -> dict:
    """`include_global=False` restores only this source's own scoped data
    (directories/files/file_tags) and leaves every global settings table and
    the secrets file untouched -- used when auto-restoring during a source
    switch (user request: app-wide settings are shared across all sources
    and must never change as a side effect of switching). The default
    (`True`) keeps the original manual "Restore from backup" behavior.

    `include_machine_settings` governs the machine-specific tables
    (`_MACHINE_SPECIFIC_TABLES` and each conversion profile's
    `hardware_accel`): `None` restores them only when the backup came from
    this same system (machine id), `True` forces them, `False` skips them.
    When skipped, a profile keeps its local `hardware_accel` (`off` for a new
    profile)."""
    rel_path = f"{BACKUP_DIR}/{backup_id}.zip"
    if not access.exists(rel_path):
        raise RestoreError(f"Backup not found: {backup_id}")

    with access.local_copy(rel_path) as local_zip:
        with zipfile.ZipFile(local_zip, "r") as zf:
            names = zf.namelist()
            if MANIFEST_NAME not in names or DATA_NAME not in names:
                raise RestoreError("Backup package is invalid: missing manifest or data.")
            try:
                manifest = json.loads(zf.read(MANIFEST_NAME))
                data = json.loads(zf.read(DATA_NAME))
            except (json.JSONDecodeError, KeyError) as exc:
                raise RestoreError(f"Backup package is invalid: {exc}") from exc
            secrets_bytes = zf.read(SECRETS_NAME) if SECRETS_NAME in names else None

    schema_version = _schema_version()
    if manifest.get("schema_version", 0) > schema_version:
        raise RestoreError(
            f"Backup schema version {manifest.get('schema_version')} is newer than this app supports "
            f"({schema_version}); update the application before restoring."
        )

    machine_match = _same_machine(manifest)
    restore_machine = machine_match if include_machine_settings is None else include_machine_settings
    skipped_machine_tables = [
        table for table in _MACHINE_SPECIFIC_TABLES if data.get(table)
    ] if include_global and not restore_machine else []

    source_id = source_row.id
    with engine.begin() as conn:
        local_hardware_accel = (
            {} if restore_machine
            else {r.id: r.hardware_accel for r in conn.execute(text("SELECT id, hardware_accel FROM conversion_profiles"))}
        )
        conn.execute(
            text("DELETE FROM file_tags WHERE file_id IN (SELECT id FROM files WHERE source_id = :sid)"),
            {"sid": source_id},
        )
        for table in _SOURCE_SCOPED_TABLES:
            conn.execute(text(f"DELETE FROM {table} WHERE source_id = :sid"), {"sid": source_id})

        for table in _SOURCE_SCOPED_TABLES:
            for row in data.get(table, []):
                _insert_or_replace(conn, table, {**row, "source_id": source_id})
        for row in data.get("file_tags", []):
            _insert_or_replace(conn, "file_tags", row)
        if include_global:
            for table in (*_GLOBAL_MULTI_TABLES, *_GLOBAL_SINGLE_TABLES):
                for row in data.get(table, []):
                    if table == "conversion_profiles" and not restore_machine:
                        row = {**row, "hardware_accel": local_hardware_accel.get(row["id"], "off")}
                    # A backup from another machine holds the same models under other
                    # ids; restoring them by id would duplicate every model.
                    if table == "provider_entries" and provider_entries.model_taken(
                        conn, row["provider_type"], row.get("vision_model"), exclude_id=row["id"]
                    ):
                        continue
                    _insert_or_replace(conn, table, row)
            if restore_machine:
                for table in _MACHINE_SPECIFIC_TABLES:
                    for row in data.get(table, []):
                        _insert_or_replace(conn, table, row)

    if include_global and secrets_bytes is not None:
        secrets_store.SECRETS_PATH.write_bytes(secrets_bytes)

    counts = {key: len(value) for key, value in data.items()}
    return {
        "manifest": manifest,
        "counts": counts,
        "machine_match": machine_match,
        "skipped_machine_tables": skipped_machine_tables,
    }
