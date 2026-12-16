"""Stable id of this installation, used to tell whether a backup was made on
the same system (see `app/backup.py`: machine-specific settings are restored
only when it matches, or when the user insists).

A random UUID kept next to the database (`STATE_DIR/machine_id`): it survives
restarts and container re-creation as long as the state folder does, and is
different on every other machine/install -- which is exactly the "same
hardware/system" question a backup restore needs answered.
"""

from __future__ import annotations

import platform
import uuid

from app.config import STATE_DIR

MACHINE_ID_PATH = STATE_DIR / "machine_id"


def get_machine_id() -> str:
    try:
        existing = MACHINE_ID_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    created = str(uuid.uuid4())
    MACHINE_ID_PATH.write_text(created, encoding="utf-8")
    return created


def get_machine_name() -> str:
    return platform.node()
