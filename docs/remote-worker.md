# Remote encode worker

A small standalone service ([`backend/app/remote_worker/`](../backend/app/remote_worker/)) that runs on a stronger machine (e.g. a laptop) and does the ffmpeg work for the main backend, typically the one in Kubernetes. The backend never sends file bytes: it sends a *relative* path plus encode parameters, the worker reads the video straight from the same shared storage under its own root folder and writes the result next to it. Workers are managed in Settings → Performance → Remote workers.

```text
backend (k8s)                                   worker (laptop)
 convert / tune_preview item                     --root Z:\Video   (backend sees /mnt/video)
   |  POST /v1/tasks {source_rel, params, ...}-->  resolve under root, ffprobe, ffmpeg -> .name.convert-<id>.mp4
   |  GET  /v1/tasks/{id}?since=N  (every 1 s) <-- percent + log lines (mirrored into the job log, prefixed 🖥️ [name])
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
| Safe replace | Unchanged: the worker validates the output and applies the minimum size reduction; the original is only replaced by the atomic commit after both pass. A conversion marker already in the source is detected before encoding. |
| Not restored | The list lives in table `remote_workers` (not in any backup/export table set); tokens in git-ignored `remote_workers.env` (not `secrets.env`, which a backup can carry). |

## What is offloaded, and fallbacks

Offloaded: `convert` items (production and test mode) and `tune_preview` clips. Everything else (previews, tagging, hashing, scans) still runs on the backend. Per item the backend picks the least busy online worker (health cached 20 s, offline 30 s); with none usable, or if the worker vanishes mid-run (45 s without answer), the item is encoded locally and the log says why. A real encode failure on the worker fails the item like a local one. A worker cancels tasks nobody polls for 2 min and deletes uncommitted outputs after 1 h. The job log names the machine per item (`🖥️ Encoding on remote worker 'X'` / `💻 Encoding on this backend`). Raise *Parallel conversion* to give a worker several files at once.

## Files

See [code-map-backend.md](code-map-backend.md) (`remote_worker/`, `remote_workers.py`, `jobs/remote_encode.py`, `jobs/convert_remote.py`) and the tests in [`test_remote_worker.py`](../backend/tests/test_remote_worker.py), [`test_remote_workers.py`](../backend/tests/test_remote_workers.py).
