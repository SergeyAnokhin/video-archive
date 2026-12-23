# Remote encode worker

A small standalone service ([`backend/app/remote_worker/`](../backend/app/remote_worker/)) that runs on a stronger machine (e.g. a laptop) and does the ffmpeg work for the main backend, typically the one in Kubernetes. The backend never sends file bytes: it sends a *relative* path plus encode parameters, the worker reads the video straight from the same shared storage under its own root folder and writes the result next to it. Workers are managed in Settings → Performance → Remote workers.

```text
backend (k8s)                                   worker (laptop)
 convert / tune_preview item                     --root Z:\Video   (backend sees /mnt/video)
   |  POST /v1/tasks {source_rel, params, ...}-->  resolve under root, ffprobe, ffmpeg -> .name.convert-<id>.mp4
   |  GET  /v1/tasks/{id}?since=N&wait=S  (every worker_poll_seconds, long poll) <-- percent + log lines (mirrored into the job log, prefixed 🖥️ [name])
   |  sees the temp file on the share (same size)
   |  POST /v1/tasks/{id}/commit {target_rel}  -->  os.replace(temp, target)   (atomic)
   v  DB update as for a local conversion
```

## Running a worker

```powershell
npm run worker -- --root "Z:\VideoArchive"   # first start; flags are remembered in backend/worker.env
npm run worker                               # later starts
```

Needs Node, Python, ffmpeg on `PATH`, and access to the same video folder. It prints its address and a token (generated and saved on first start); enter both in Settings. Flags: `--port` (8765), `--name`, `--max-tasks` (2), `--allow-from`, `--token`; also `VA_WORKER_*` env vars. Windows may ask once to allow Python through the firewall.

## Safety model

| Concern | Rule |
| --- | --- |
| Who may call | Client address must be allowed (default: loopback + private/CGNAT ranges; `--allow-from 10.0.0.5,192.168.1.0/24` or `any`) **and** the bearer token must match. A rejected address is logged with the exact `--allow-from` to add — behind Kubernetes the worker usually sees the node's address, not the pod's. |
| Paths | Only `a/b/c.mp4`-style relative paths; absolute, `..`, drive letters, backslashes are refused. An encode may only write a hidden `.<name>.convert-<8 hex>.<ext>`, so it cannot overwrite a video. |
| Right folder? | The backend sends the source's size; the worker refuses on mismatch (`source_mismatch`) and the backend stops using that worker for that source for 10 min. Settings → *Check connection* compares sample files and shows ✅/❌. |
| Safe replace | Unchanged: the worker validates the output (including its length against the source), keeps the source's dates and applies the minimum size reduction — with its own copy of the code, so update a worker together with the backend; the original is only replaced by the atomic commit after both pass. A conversion marker already in the source is detected before encoding. |
| Not restored | The list lives in table `remote_workers` (not in any backup/export table set); tokens in git-ignored `remote_workers.env` (not `secrets.env`, which a backup can carry). |

## What is offloaded, and fallbacks

Offloaded: `convert` items (production and test mode), `tune_preview` clips, and the `embed_metadata` remux (task kind `remux`: `-c copy` rewrite adding the marker and tags; the backend first reads the container header itself, so a file that is already marked never reaches a worker; a worker that predates `remux` is skipped for it without being marked offline). A convert item whose output saved too little is also finished with a `remux` that writes a `skipped` marker into the original. Everything else (previews, tagging, hashing, scans) still runs on the backend. Per item the backend picks the least busy online worker (health cached 20 s, offline 30 s); with none usable, or if the worker vanishes mid-run (no answer for *Remote worker: treat as unavailable after*, default 60 s), the item is encoded locally and the log says why. Choose where an item runs per job in the convert/tune dialogs (shown only when a worker is enabled): `auto` (above), `local` (never a worker) or `remote` (worker only; the item fails instead of falling back) -- the job parameter `execution`. Disabling a worker in Settings sends everything back to this backend. A real encode failure on the worker fails the item like a local one. The state is asked every *Remote worker: how often to ask for task state* seconds (Settings -> Performance, default 5; the worker holds the request open and answers at once when the task ends, so completion is never delayed). A worker cancels tasks nobody asks about for the lost-after time plus a margin (sent per task, 2 min default otherwise) and deletes uncommitted outputs after 1 h. The worker prints the same lines (progress by 10 %, ffmpeg command, validation) on its own console as `[task] ...`. The job log names the machine per item (`🖥️ Encoding on remote worker 'X'` / `💻 Encoding on this backend`). Raise *Parallel conversion* to give a worker several files at once.

## Files

See [code-map-backend.md](code-map-backend.md) (`remote_worker/`, `remote_workers.py`, `jobs/remote_encode.py`, `jobs/convert_remote.py`) and the tests in [`test_remote_worker.py`](../backend/tests/test_remote_worker.py), [`test_remote_workers.py`](../backend/tests/test_remote_workers.py).
