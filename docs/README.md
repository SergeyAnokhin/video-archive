# Documentation Index

This folder contains the living project documentation — the documents that are read and updated continuously during development. The completed V1 specification is archived separately in [`spec/`](spec/README.md) and is **not read by default** (see the note there).

## Living docs

| File | Contents | Update when |
| --- | --- | --- |
| [`code-map.md`](code-map.md) | File-by-file map of the implementation — an index over four parts: [frontend](code-map-frontend.md), [backend](code-map-backend.md), [HTTP routers](code-map-routers.md), [tests](code-map-tests.md) | Files are added, moved, or removed (update the matching part) |
| [`architecture.md`](architecture.md) | Current high-level architecture and cross-cutting conventions | A component, flow, or convention changes |
| [`development.md`](development.md) | Developer workflow: run, test, manual verification | Commands, test suites, or workflows change |
| [`deployment.md`](deployment.md) | k3s cluster deployment: CI → GHCR → ArgoCD flow, Helm chart, node placement switch, human checklist | Dockerfiles, chart, CI workflow, or cluster setup change |
| [`remote-worker.md`](remote-worker.md) | The remote encode worker: protocol, running it, safety model, what is offloaded and the fallbacks | The worker API, its safety rules, or the offloaded job types change |
| [`webdav-setup.md`](webdav-setup.md) | Configuring a `webdav` source and its NAS side (Synology DSM's WebDAV Server) | WebDAV setup steps or the connection-string convention change |

## Read by symptom, not by default

| File | Contents |
| --- | --- |
| [`verification-notes.md`](verification-notes.md) | Environment and tooling pitfalls hit while verifying: orphaned dev servers, wedged reloaders, browser-automation blind spots, live-data hazards, flaky-test shapes. Nothing here is needed to orient in the project — only to get unstuck. |

Project overview and startup instructions live in the root [`README.md`](../README.md).

**When adding to any of these:** follow the [code map's writing rules](code-map.md#writing-rules) — no provenance, one or two sentences per entry, one fact in one place, situational gotchas into `verification-notes.md`. These docs are read at the start of every session, so their size is a recurring cost.

## Archived

- [`spec/`](spec/README.md) — reference specification set (originally the V1 spec; refreshed 2026-07-16 to include post-V1 improvements). Reference only; do not read unless explicitly asked.
