"""Remote encode worker: a small standalone HTTP service that runs on a more
powerful machine (e.g. a laptop) and does the heavy ffmpeg work on behalf of
the main backend (typically running in Kubernetes).

It never receives file bytes. The backend sends a *relative* path (the root
differs per machine: `\\\\nas\\video` or `Z:\\` here, `/mnt/archive` there); the
worker resolves it under its own `--root`, reads the source straight off the
shared storage, writes the encoded temp file next to it, and reports progress.
The backend then asks the worker to commit (atomic rename) or discard it.

Start it with `npm run worker` from the repository root (see
`docs/remote-worker.md`). Entry point: `python -m app.remote_worker`.
"""

PROTOCOL_VERSION = 1
SERVICE_NAME = "video-archive-worker"
