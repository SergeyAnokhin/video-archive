# video-archive

Video Archive is a local-first, Windows-targeted web application for browsing a video directory source (local folder, SMB share, or WebDAV share), converting videos in bulk with ffmpeg, generating preview collages stored next to the videos, and tagging videos through external AI providers. A Vite + React + TypeScript frontend and a FastAPI + SQLite backend run together from the repository root; UI in English/Russian with eight theme presets (Strict, Playful, Casino, Neon Night, Toxic Arcade, Cyber Violet, Vivid Glam, Mono Ice).

## Capabilities

What the application does today. Implementation details and file locations are in [docs/code-map.md](docs/code-map.md); how the pieces fit together in [docs/architecture.md](docs/architecture.md).

- **Sources** — several saved sources at once (`local` folders, `smb` shares, `webdav` shares), switchable from Settings without losing each one's data. Switching away backs the outgoing source up onto its own disk and auto-restores on the way back; app-wide settings are shared and never touched by a switch. All file access goes through the uniform [`backend/app/sources/`](backend/app/sources/) layer, so every feature behaves identically across all three protocols.
  - An `smb` source can opt into Windows-only **direct access** to read files straight off their UNC path instead of downloading each one, falling back automatically. Conversion's write side has its own separate opt-in switch. Media-info lookups for `.mp4`/`.mov`/`.m4v` also get a protocol-independent header-only fast path.
  - A `webdav` source talks plain HTTP via `httpx` (no third-party WebDAV library) and can skip TLS verification for a self-signed certificate — see [`docs/webdav-setup.md`](docs/webdav-setup.md).
- **Library UI** — collapsible directory tree, card grid with animated GIF thumbnails, scoped search (`tag:`/`file:`/`path:`) with autocomplete, and a per-file info panel holding every per-file action (preview, tag, convert, tune, similar, move, delete). A Home button in the top bar (and in the Duplicates screen's header; key Ctrl+Home) leaves every mode — largest files, duplicates, search, quick filter, selection — and shows the source root.
  - Opening a folder shows the cached listing at once and re-checks just that folder against the source in the background (one directory listing, no rescan): added, removed and changed files and subfolders appear without a manual rescan, so a folder edited from another machine is current when you enter it.
  - Prev/next navigation (buttons and arrow keys) in the player, image viewer, and info panel walks the current folder's sorted listing, or the search results' order while a search is active. A vertical swipe over the video closes the player.
  - A folder with more than 100 files offers **Split by date** in its menu: files move into nested `year/month/day` folders (date from the file name, else its modification time), with the depth chosen in a dialog and levels shared by all files dropped.
  - Folders can be created, deleted (if empty), and starred; favorites (with a pick-a-subfolder menu where they have subfolders) and recently used folders (opened from or moved into) both surface as one-click "move this video here" targets in the player. Moving is a true rename on the source (no copy) that carries the preview assets and tags along; if the destination already has a file of that name, a dialog shows both files (preview, size, resolution) and lets you replace it, keep it and drop the moved one, or cancel. Each folder also shows its own top-5 tags, computed recursively on request.
- **Keyboard, multi-select & tooltips** — Total Commander / Explorer-style keys, and every main button's tooltip is a short description plus its key in brackets, e.g. `(Del)`. Shortcuts follow the character a key types (so French AZERTY works) and the physical key on non-Latin layouts (Russian); plain keys never fire while typing in a field.
  - Everywhere: Esc closes the topmost dialog; Ctrl+F search; Ctrl+B folder tree; Ctrl+J jobs; Ctrl+, settings; H hide/show previews; F switches every picture and video between the whole frame with black bars (default) and a filled, cropped frame — the same mode in the grid, image viewer, player and info card (video grid previews are pre-rendered collages, so only the player changes), remembered per browser; the nav drawer (menu button) holds the Duplicates, Largest files and fit/fill icon buttons above the folder tree; L cycle theme; Shift+E leftover tune clips; Shift+D duplicates screen; Shift+L largest files screen.
  - Library grid: arrows/Home/End move a cursor over folders and files; Space toggles the file under it; Shift+arrows or Shift+click (on the card or its checkbox) add a range to the current selection, Total Commander style; Ctrl+click toggles; Ctrl+A selects all folders and files (folder cards have the same checkbox / Ctrl+click / Shift+click); Del moves the selection (or the file under the cursor) to the trash, no confirmation; Esc clears it. Backspace up a folder (Esc does the same when no menu, dialog, search or selection is open; otherwise Esc closes that first), in the player/image viewer A (Alt+A inside the tag text field) starts AI tagging in the background without opening the tag menu — a dot on the tag button shows it working and ready, Ctrl+Home root, F5 refresh, F7 new folder, Alt+↓ history, Ctrl+Shift+F filter, S sort, Shift+C / Shift+P / Shift+T convert / preview / tag the folder, F10 more actions.
  - **Group actions** on the selected files (bar above the grid): **Tags** — add to the existing tags, or replace them with AI tags and manual tags as independent switches; **Move** — into one folder, files whose name already exists there stay put and are counted; **Delete**; **AI tags…** (A) and **Convert…** (C, videos only) each start one background job over exactly the selection — files plus everything under selected folders (`scope_type='files'`, `file_ids` + `directory_paths`; convert keeps the usual safe-replace rules). Tags and Move act on the selected files only; selected folders are deleted only when empty. Not offered inside search results.
  - Player / image viewer / info card: ←/→ prev/next; Del trash (no confirmation); Alt+Enter info; T / U tag popovers (only one pop-up menu is open at a time, and all close when the viewer moves to another file; their text field is focused on open only on a mouse/trackpad device, never on a phone, so the screen keyboard stays down); M stream/direct link; Shift+→ / Ctrl+→ skip 10 s / 1 min; info card also F6 move, Enter play, P preview, C convert, E tune, D similar. Esc inside the player/viewer closes an open tag popover first, the viewer on the next press; videos in the player loop; the transparency of the buttons drawn over them is a Settings → Interface slider. The favorite-folder row in the player/viewer is keyboard-driven: `1`–`9` open the Nth favorite (it moves at once when it has no subfolders; digits are matched by physical key, so AZERTY needs no Shift), `0` the recent folders; inside a menu ↑/↓/Home/End, type-ahead letters, → drill in, ← up, Enter pick, Esc close the menu only. Moving or deleting a file from the player or viewer stays in it and shows the next file in the current sort order (the previous one at the end), so a folder can be sorted file by file.
- **Standalone images** — a photo in a video folder is a first-class library item: it appears in the grid and search, opens in a full-screen viewer, and supports tagging (including AI), move, delete, and "similar". Video conversion and preview generation stay video-only; a photo has its own **Tune** window and photo profiles (see Conversion).
- **Background jobs** — a three-lane worker (CPU-bound, network-bound for AI tagging, and a small interactive lane for tuning previews) runs `rescan`, `convert`, `preview`, `tag`, `backup`, `restore`, `cleanup`, `optimize_db`, `tune_preview`.
  - Live per-item progress — a rescan shows folder-walk progress (current top-level folder, i of N, ETA) before the per-file phase, and saves every folder listing as it goes, so a restarted or resumed rescan (after a crash, a network drop, a reboot) continues instead of re-walking the source; cooperative cancellation, and pause/resume; a repeated Cancel force-terminates an unresponsive job. A job left running by a backend restart is marked failed and flagged distinctly from a real error, so it shows up as restartable.
  - An SSE-streamed event log (Jobs modal + Log Viewer) with per-stage progress, the exact ffmpeg command line for a convert job, and per-file original vs. resulting resolution and size. 24-hour retention for finished jobs.
  - A configurable number of files — or, for a single file, its own independent per-item work — runs concurrently (Settings → Performance).
- **Remote workers** — conversion, tuning-preview clips and the "Mark converted files" remux can run on a stronger machine (e.g. a laptop) started with `npm run worker`, added in Settings → Performance with a connection check; it reads and writes the shared storage by relative path, authenticates by token and client address, and the backend falls back to local encoding when it is unreachable. Not part of backups. See [docs/remote-worker.md](docs/remote-worker.md).
- **Conversion** — saved ffmpeg profiles (codec, container, max dimension, CRF, drop-audio, `preset`, optional Intel QSV hardware encoding with automatic software fallback) with a safe-replace pipeline: encode to a temp file, validate with ffprobe, and replace the original only on success and only if it shrinks the source by at least a configurable minimum percentage.
  - Resizing only ever shrinks a source that exceeds the target — never upscales. mp4 output always gets `-movflags +faststart`.
  - **Converted files carry their own marker**: a conversion writes the profile and its parameters (encoder, CRF, preset, audio, max size) plus the file's tags into the output's metadata, so the file stays recognisable after a lost or restored database and when the same archive is also converted from another machine or the generated PowerShell script. A convert job checks the file itself before encoding and skips an already-marked one (updating the database from the marker); a first probe of a file in a new database adopts its marker and merges its tags (ad-hoc, never into the AI vocabulary). A conversion thrown away for saving less than the minimum is recorded too (the original is remuxed with a `skipped` marker, no quality change), so the file is not downloaded and encoded again. The folder menu's **Mark converted files** job remuxes (`-c copy`, no quality change) already-converted files that lack a marker. The file info panel shows the marker's parameters (result, encoder, CRF, preset, audio, size limit, date).
  - **Tuning with preview** (the default mode of the per-file Tune window): pick parameter sets and a fragment (start and length, default 10 s from the 10th second); each set encodes just that fragment into a temporary `tune-preview_*` clip next to the original. The window shows the original and every variant in embedded players — play one by one or all in sync, zoom/pan all of them together, lay them out in a row, a grid or vertical centre strips, go full-screen, and tick the one you pick. Each variant shows an estimated size of the whole file at its parameters next to the original's real size. It also shows how long that variant's fragment took to encode — on this backend or on a remote worker (marked) — to compare the profiles' speed. Closing the window deletes the clips; any left behind by a crash or restart are flagged by a top-bar icon and listed in Settings → Backup & Maintenance for deletion. The old full-file sweep stays available as the "Full files" mode.
  - Test mode preserves the original as `<name>.original.<ext>`; per-file tuning sweeps parameter ranges into `<name>.variant-<params>.mp4` outputs and can promote a variant's parameters into a saved profile. Both artifact kinds are excluded from bulk jobs.
  - A directory can also **generate a standalone PowerShell script** reproducing the same command and safe-replace guarantee, to run on any machine with filesystem access to that directory — no backend involved.
  - **Photos** have saved *photo profiles* (max longer side, JPEG quality, progressive) and a per-file **Tune** window: render several size/quality variants, compare them with the original under one shared zoom, then apply the chosen one (safe replace — only if smaller by the same minimum percentage; always JPEG, aspect ratio kept, never upscaled) or save it as a profile.
- **Previews** — two distinct artifacts, configured on separate Settings tabs.
  - The **collage**: a JPEG grid written next to its video (`<name>.jpg`), shown only in the info panel's static view. Its layout is edited in a construction-set editor with presets and a live preview.
  - The **animated preview**: a GIF per file plus `folder-preview.gif` per folder, shown on grid hover, written into the source's own `.video-archive/previews/` so it travels with the source. Source mode (still frames or short clips), segment duration, and an optional crossfade are configurable.
  - Frames are ranked by local face/person detection (ONNX models downloaded on first use; degrades to blur-score ranking offline), extracted using Intel QSV/VAAPI hardware *decode* when available, and by default seek to the nearest keyframe for speed (switchable to exact timestamps).
- **AI tagging** — a user-defined tag vocabulary and a priority-ordered list of provider entries (OpenRouter, Gemini, FAL, Mistral; any number, several per type allowed) with automatic fallback when an entry fails. Each provider has one API key shared by all its entries; its model catalog is cached and refreshed at most once a day. Each model entry is edited in one place — model picked from the catalog, its price, and a free-form comment. Each assigned tag's score and the model that produced it are shown on cards and in the info panel.
  - **Quick AI tagging**: the player's tag popover has a one-tap AI button that runs a default model (picked in Settings → Tagging) in the background — keep watching, a dot on the button shows when new tags are ready. It only adds tags; what you then keep, remove or add by hand is recorded per model (tags kept / removed / missed) next to the Tag Lab model stats.
  - A provider + model appears once in the model list: adding, importing (matched on provider + model) and restoring a backup never create a second copy, and if duplicates already exist Settings shows a **Remove duplicates** button (only then) that merges them — stars, prices and statistics belong to the model and are kept.
  - **Tag limits**: besides how many of the best tags to keep, Settings → Tagging has a minimum probability — tags a model scored below it (the 20–25% filler some models add next to the few real matches) are dropped before the best are taken. It applies to folder tagging, the player's AI button and Tag Lab's pre-selection.
  - **Tag Lab**: tagging a single file opens a synchronous one-shot dialog (no job queue, no batch API) for comparing provider entries — the images and prompt render immediately, then the model's raw reply, its full raw JSON, usage, and suggested tags are reviewable before applying. The raw response stays visible even when parsing it fails, so a bad response is self-diagnosable.
  - Tag Lab's model list is one compact line per model and has a quick search (words in any order), a provider filter and a logarithmic input-price-limit slider. Three one-tap price caps (≤ $0.15 / ≤ $0.5 / ≤ $2 input per 1M tokens) are also in the Tag tuning window (which has the same search and provider filter) and Settings' model list, which has its own search. The filters of Tag Lab and Tag tuning are remembered between visits.
  - Tag Lab surfaces two per-model signals, both keyed by provider type + model name: an editable **$/1M-token price** (refreshed daily from OpenRouter's catalog; manual or imported from a price file for the others — automatic updates and imports overwrite manual edits) and a **rating** (per-tag like/dislike plus an applied-unchanged/with-edits/never KPI). Besides, you can give each model a personal verdict: one to five stars, or a red "no entry" sign left of the stars for a model that misbehaves (it sorts below unrated models, and the star filter's "any" still shows it). The same stars and the quality score show on every row of Settings' model list, so keep / disable / delete can be decided there.
  - **Tag tuning**: from a file's info panel, mark by hand which AI-vocabulary tags are right for that image/video, then run many models on it at once and see how closely each one matches — precision / recall / F1 at a score threshold, so a model that scores every tag a little does not look accurate. The window shows a cost estimate before running, can re-run just the models that failed or just those not asked yet (e.g. after loosening a price filter) while keeping the other results, the exact images and prompt that were sent, live per-model progress with retry, and each model's own reply plus the provider's full API reply. Every result feeds the per-model statistics in Settings → Tagging.
  - **Tag descriptions**: each AI-vocabulary tag can carry a short definition that is sent to the model as `name — definition`, so a one-word tag is not ambiguous. A description can be typed in the Settings add-tag form (a second field next to the name) or edited outside the app: export the names + descriptions as JSON, fill them in (e.g. in an AI chat), import them back (matched by name; blank entries never erase text). Hovering a tag in Settings shows its description.
  - Tags live in three pools: the **AI vocabulary** (the only pool ever sent to a provider), **user-defined** tags (a short subjective list attached through a dedicated picker), and plain **ad-hoc** tags typed onto a file. All three are searchable and appear in suggestions, but only a pool's own Settings "add" flow populates it — a tag never silently joins the AI vocabulary. Manually assigned tags record 100% confidence, provider `manual`.
  - Every tag has its own background color, rendered identically everywhere, with a deterministic fallback for tags nobody has recolored.
  - What the model sees is configurable in Settings → Tagging (frame count, collage vs. separate images, resolution, request timeout), with a "preview what the model sees" button. Provider-side batch tagging (about half the price, results arrive later) for Gemini/Mistral is used when an entry has batch enabled, and automatically for any run of 10+ files to tag (`AUTO_BATCH_MIN_FILES` in [tag.py](backend/app/jobs/tag.py)); it is persisted the moment a batch is accepted, so it survives a restart.
  - API keys and SMB/WebDAV credentials live only in the git-ignored `backend/secrets.env`, never in the database or API responses.
- **Backend health & load indicator** — a pulsing status dot (green responding / amber slow / red unreachable, both timeouts configurable) plus a compact CPU/memory/SMB-network gauge with four click-cycled display modes. Settings → Performance adds a history chart of the same signals over a selectable 30 min/4h/12h/24h range.
- **Playback** — embedded HTML5 player over a Range-capable backend streaming proxy, or a copyable direct local/UNC path plus a raw-stream link; switchable per session. Translucent thumb-corner buttons: +10 s / +1 min skip, delete, info, move-to-folder row, and two tag popovers (own tags and user-defined tags) that list what is on the file with remove buttons. The image viewer has the same cluster with previous/next in place of the skip buttons.
- **Similar files** — perceptual-hash signatures computed as a best-effort side effect of preview generation (videos) or of tagging/a lazy check (images), surfaced through a per-file "Similar" action. A video and an image are never compared against each other.
- **Duplicates screen** — a whole-folder / whole-source search (Shift+D or the Duplicates button in the nav drawer) for exact copies and similar videos/photos. A background `duplicates` job indexes cheaply (video = frames of its GIF preview, photo = the image; no video bytes are read, files without a preview are skipped and counted), then lists pairs left/right, biggest files first, with a similarity percent, large thumbnails, identical values faded and differing ones emphasised, and a ★ / larger-file "Keep" suggestion. Per pair: trash the left or right file (Ctrl+Shift+←/→), "not a duplicate" (N), or a synchronized side-by-side compare. A similarity slider (70–100 %) filters on the client; videos are paired only when durations are within ±3 %. The search is a resumable job: opening the screen with no result starts one for the whole source by itself, a stored result is shown at once with a **Run again** button, and a search can be paused, continued after a network drop, or continues automatically after a backend restart (every hash is cached; a dropped share fails the job instead of overwriting the previous result).
- **Largest files** — Shift+L or the nav drawer's Largest files button turns the library grid into a list of the source's biggest videos and photos (same tiles, selection, group actions, viewers and info card as a folder), with a menu for All / Videos only / Photos only and a top 10 / 50 / 100 / 200. Each video tile has its own convert button (opens that file's convert dialog), and the info card shows the folder the file lives in. A tile shows a spinner while a convert job is encoding that file and a clock while it waits; a file whose conversion finishes stays on screen with its new size and a green check until you leave the screen (in test mode the preserved original appears right beside the new file, so you can play both and keep one); the rest re-sort as usual.
- **Trash** — every file deletion (library, viewer, player, bulk, duplicates screen, move-with-replace) asks nothing and moves the file with its previews to `.video-archive/trash/` on the source; the library's ⋮ menu opens the trash (thumbnails, restore / delete for good) or empties it. The trash lives on the source disk only — no database table, never part of a backup. Entries older than 30 days are erased automatically. Tags are not restored. Folder deletion (empty folders only) still confirms.
- **Backup & maintenance** — manual backup/restore of library metadata (files, folders, file tags) plus portable app-wide settings (tag catalog with descriptions, profiles, providers, preview/tagging/interface settings, model ratings/pricing, Tag Lab history; machine-specific performance/conversion/I-O settings are excluded) as zip packages in the source's `.video-archive/backups/` (any backup can be downloaded to this computer, and a downloaded one uploaded back into the list) with configurable retention (the same mechanism runs automatically on a source switch), plus stale-record cleanup and SQLite `VACUUM`/`ANALYZE`.
  - Settings → Backup also has an **application-settings export/import**: a JSON bundle of every app-wide setting not tied to one source. Provider entries (they carry plaintext API keys) and sources are deliberately excluded.

## Local Run

The repository root is the single developer entrypoint: one command starts frontend and backend together.

### Prerequisites

- Node.js 20+
- Python 3.11+
- ffmpeg on `PATH` (`winget install ffmpeg`)
- Internet access on first preview generation (or first `pytest` run touching preview code): face-detection model files (~39 MB total) are downloaded once into `backend/models/` (git-ignored) and cached from then on. Preview generation still works offline, with reduced frame-selection quality (blur-score ranking only).

### Startup

```powershell
npm.cmd install
npm.cmd run dev
```

- Frontend: `http://127.0.0.1:5173`
- Backend: `http://127.0.0.1:8010` (health at `/api/health`, app info at `/api/app/info`)

Both dev servers listen on `0.0.0.0`, not just loopback, so the app is also reachable from another device on the same network (e.g. a phone) or connected to it via the phone's own hotspot — open Settings → Network for the address(es) to use and setup instructions for both cases. There is no authentication, so this reachability is scoped to trusted local/private networks only.

Frontend and backend also remain independently runnable from their own directories (`npm run dev` inside `frontend/` or `backend/`).

## Remote Worker (any Windows PC)

A stronger computer can do the ffmpeg work (conversion, tuning-preview clips) for the main app, e.g. the one in Kubernetes. The worker needs this repository, Python, Node.js, ffmpeg, and access to the **same video folder** as the main app (it reads and writes files itself; only relative paths and parameters travel over the network). Details and the safety model: [docs/remote-worker.md](docs/remote-worker.md).

**1. Install and start the worker** (PowerShell, on the worker PC):

```powershell
winget install Python.Python.3.12 OpenJS.NodeJS.LTS Gyan.FFmpeg    # once; reopen the terminal afterwards
git clone https://github.com/SergeyAnokhin/video-archive.git
cd video-archive
npm.cmd run worker -- --root "Z:\VideoArchive"                       # first start; flags are remembered in backend\worker.env
```

The first start installs the Python packages, then prints the worker's addresses and a **token** (generated once and saved). Later starts need only `npm.cmd run worker`. Useful flags: `--port` (default 8765), `--name`, `--max-tasks` (encodes at once, default 2), `--allow-from <ip/cidr,...|any>`.

**2. Let the network in** (administrator PowerShell, once):

```powershell
New-NetFirewallRule -DisplayName "Video Archive worker" -Direction Inbound -Protocol TCP -LocalPort 8765 -Action Allow
```

**3. Check that it works** (on the worker PC; use the printed token):

```powershell
curl.exe -H "Authorization: Bearer <token>" http://localhost:8765/v1/info
```

A JSON answer with the worker's name, `root`, `root_ok`, `ffmpeg`/`ffprobe` flags and free slots means it is up (`root_ok` and `ffmpeg` should be `true`); `401` means a wrong or missing token. From the main app's machine run the same command with the worker's LAN address instead of `localhost` to prove it is reachable.

**4. Add it to the main app:** Settings → Performance → *Remote workers* → enter the name, `http://<worker-ip>:8765` and the token → **Check connection**. It should report the worker online with the *same video folder*. After saving, conversions and tuning previews use it automatically (the log of each file says which machine encoded it); pick *only on this server* or *only on a remote worker* per run in the convert dialogs, or switch the worker off in the list to send everything back to the main backend.

Notes: the main app (or cluster) must reach the worker's IP (LAN/VPN). If the worker rejects the cluster's address, its log prints the exact `--allow-from` value to add. To give several files to a worker at once raise *Parallel conversion* in Settings → Performance. Workers are machine-specific and are not part of backups.

## Kubernetes Deployment

The same repository also deploys onto a k3s cluster through a GitOps loop: a push to `main` builds backend/frontend images into GHCR and ArgoCD rolls them out (namespace `video-archive`). The backend can be switched between the general-purpose node and the powerful `role=compute` node via one Helm value. The local dev loop above is unaffected. The frontend is also installable as a PWA on Android over HTTPS — see [docs/deployment.md#installing-as-a-pwa-on-android](docs/deployment.md#installing-as-a-pwa-on-android). See [docs/deployment.md](docs/deployment.md).

## Project Structure

- [`package.json`](package.json) — root developer entrypoint that starts frontend and backend together.
- [`frontend/`](frontend/) — Vite + React + TypeScript app.
- [`backend/`](backend/) — FastAPI app, SQLite database (git-ignored), schema versioning.
- [`docs/`](docs/) — living project documentation.

## Documentation

Read these before changing code — they are maintained to make navigation fast (see [`docs/README.md`](docs/README.md) for the index):

- [`docs/code-map.md`](docs/code-map.md) — file-by-file map of the implementation (split into frontend / backend / routers / tests parts). **Start here to find where anything lives.**
- [`docs/architecture.md`](docs/architecture.md) — high-level architecture, key flows, and the cross-cutting conventions table.
- [`docs/development.md`](docs/development.md) — how to run, test, and manually verify changes, including known environment pitfalls.
- [`docs/webdav-setup.md`](docs/webdav-setup.md) — configuring a `webdav` source, including Synology DSM's WebDAV Server.

`docs/spec/` is a frozen pre-implementation specification archive kept for reference only — **do not read it by default**; trust the code and the living docs above.

## Local Test Data

`test-data/VideoArchive/` holds real camera-recording samples for manually exercising the `local` source (scanning, browsing, conversion, etc.). It mirrors what a real source root looks like:

```text
test-data/VideoArchive/
  Foscam/2026/05/06/alarm_20260506_144929.mp4
  ReolinkFront/2026/03/04/ReolinkFront_00_20260304000003.mp4
```

- Top-level folders are camera names; nested folders are date-partitioned (`YYYY/MM/DD`).
- This directory is git-ignored (`/test-data/` in [`.gitignore`](.gitignore)) — it stays local, is not committed, and is not part of the application source.
- To use it as a source, point a `local` source's root path at `test-data/VideoArchive` (or a subfolder of it).
- If a dev session already has this connected as a saved source (common across sessions, since source config persists in the SQLite db), you can safely add another saved source pointing at a scratch subfolder and switch to it (Settings → Saved sources) — switching backs up and restores each source's own files/tags automatically, so nothing is lost. Only in-progress job history isn't preserved across a switch, so let any running jobs finish first if that matters.
- Since this directory is git-ignored and persists locally across sessions, it can accumulate folders beyond the `Foscam`/`ReolinkFront` samples shown above (e.g. real personal footage copied in for a specific manual test). Check the folder/file names in the currently connected source before browsing into it for verification — don't assume it only contains the documented camera samples.
