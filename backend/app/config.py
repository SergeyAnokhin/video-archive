"""Backend-wide constants and paths."""

import os
from pathlib import Path

APP_VERSION = "0.1.0"

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Container/cluster override (docs/deployment.md): when VIDEO_ARCHIVE_STATE_DIR
# is set, every piece of mutable backend state (SQLite DB, secrets.env,
# detection models, logs) lives under that directory — in Kubernetes it
# points at the persistent volume. Unset (the normal local run) everything
# stays in its historical place next to the code.
_STATE_DIR_ENV = os.environ.get("VIDEO_ARCHIVE_STATE_DIR")
STATE_DIR = Path(_STATE_DIR_ENV) if _STATE_DIR_ENV else BACKEND_DIR

# Optional separate location for the opt-in preview cache (Settings -> Source
# access): a cache can be big and is disposable, so on a server it is better on
# its own disk/volume than inside the state dir. Unset -> `<state dir>/preview-cache`.
_PREVIEW_CACHE_DIR_ENV = os.environ.get("VIDEO_ARCHIVE_PREVIEW_CACHE_DIR")
PREVIEW_CACHE_DIR = Path(_PREVIEW_CACHE_DIR_ENV) if _PREVIEW_CACHE_DIR_ENV else None

DATABASE_PATH = STATE_DIR / "video_archive.db"
SECRETS_PATH = STATE_DIR / "secrets.env"

# Remote encode workers' shared secrets (Settings -> Performance -> Remote
# workers). Deliberately NOT `secrets.env`: that file can be included in a
# backup and restored onto another machine, and a worker token is tied to this
# installation only.
REMOTE_WORKERS_SECRETS_PATH = STATE_DIR / "remote_workers.env"
