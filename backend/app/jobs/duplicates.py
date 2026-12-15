"""`duplicates` job: find exact and similar copies across the active source
(see `app/duplicates.py` for the method) and store the pair list the
Duplicates screen shows.

Two job items: `signatures` (hash every new/changed file -- the only slow
phase, reading a small GIF preview per video and the picture itself per image,
parallel like the other bulk jobs -- and probe a video's duration/resolution
when it was never probed) and `compare` (exact copies by size + sampled hash,
similar ones by hash distance). The search scope is a folder's files (or the
whole source) against everything: a pair is kept when at least one side is in
scope. Not pausable: nothing is stored until the compare phase has finished.
"""

from __future__ import annotations

import itertools
import threading
import time

from sqlalchemy import text

from app import duplicates, media_probe, performance_settings
from app.jobs import service
from app.media import preview_gif_relative_path
from app.sources import get_source_access

_PROGRESS_INTERVAL_SECONDS = 1.0


def _stopped(engine, job: dict, message: str) -> tuple[str, str] | None:
    stop = service.check_stop_requested(job["id"])
    if not stop:
        return None
    verb = "Cancelled" if stop == "cancel" else "Paused"
    service.log_event(engine, job["id"], None, "info", f"job_{stop}_honored", f"{verb} {message}")
    return ("cancelled" if stop == "cancel" else "paused"), f"{verb} {message}"


def run_duplicates_job(engine, job: dict) -> tuple[str, str]:
    params = job["parameters"] or {}
    scope_path = (params.get("path") or "").strip("/")
    kinds = [kind for kind in (params.get("kinds") or ["video", "image"]) if kind in ("video", "image")]
    if not kinds:
        raise RuntimeError("No file kind selected.")

    with engine.connect() as conn:
        source = conn.execute(text("SELECT * FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
    if source is None:
        raise RuntimeError("No active source is configured.")
    access = get_source_access(source)

    candidates = duplicates.list_candidates(engine, source.id, set(kinds))
    by_id = {c.id: c for c in candidates}
    service.set_job_total_items(engine, job["id"], 2)

    # --- phase 1: signatures ---------------------------------------------
    sig_item = service.create_job_item(engine, job["id"], item_key="signatures", step_name="signatures")
    service.start_job_item(engine, sig_item)
    bases = duplicates.cached_bases(engine)
    todo = [
        c
        for c in candidates
        if bases.get(c.id) != c.basis or (c.kind == "video" and c.media_probed_at is None)
    ]
    service.log_event(
        engine, job["id"], None, "info", "job_parameters",
        f"Parameters: scope='{scope_path or '(whole source)'}', kinds={kinds}; {len(candidates)} file(s), "
        f"{len(todo)} to hash.",
    )

    progress = {"done": 0, "last": 0.0}
    progress_lock = threading.Lock()

    def process_one(candidate) -> None:
        try:
            _prepare(engine, access, candidate, bases)
        except Exception as exc:  # noqa: BLE001 - one file must not abort the job
            service.log_event(
                engine, job["id"], None, "warning", "job_item_failed",
                f"Could not hash {candidate.relative_path}: {exc}",
            )
        with progress_lock:
            progress["done"] += 1
            now = time.monotonic()
            if now - progress["last"] >= _PROGRESS_INTERVAL_SECONDS or progress["done"] == len(todo):
                progress["last"] = now
                service.update_job_item_progress(
                    engine, sig_item, 100 * progress["done"] / max(1, len(todo)),
                    f"{progress['done']} / {len(todo)} files",
                )

    iterator = iter(todo)
    worker_count = max(1, performance_settings.get_settings(engine)["parallel_workers"])
    _results, stop = service.run_sliding_window(
        job["id"], worker_count, lambda: next(iterator, None), process_one
    )
    if stop:
        stopped = _stopped(engine, job, f"after hashing {progress['done']} of {len(todo)} file(s).")
        if stopped:
            return stopped
    service.complete_job_item(engine, sig_item, message=f"Hashed {len(todo)} file(s).")

    # --- phase 2: compare -------------------------------------------------
    compare_item = service.create_job_item(engine, job["id"], item_key="compare", step_name="compare")
    service.start_job_item(engine, compare_item)

    signatures = duplicates.load_signatures(engine, set(by_id))
    found: dict[tuple[str, str], tuple[float, bool]] = {}

    max_distance = duplicates.max_distance_for(duplicates.MIN_STORED_SIMILARITY)
    for kind in kinds:
        items = [
            (c.id, signatures[c.id], c.duration_seconds)
            for c in candidates
            if c.kind == kind and c.id in signatures
        ]
        for a, b, distance in duplicates.find_similar_pairs(items, max_distance, check_duration=kind == "video"):
            found[(a, b)] = (distance, False)

    stopped = _stopped(engine, job, "before the exact-copy check.")
    if stopped:
        return stopped

    exact_pairs = _find_exact_pairs(engine, job, access, candidates, scope_path)
    if exact_pairs is None:
        return _stopped(engine, job, "during the exact-copy check.") or ("cancelled", "Cancelled.")
    for pair in exact_pairs:
        found[pair] = (0.0, True)

    pairs = [
        (a, b, distance, exact)
        for (a, b), (distance, exact) in found.items()
        if duplicates.in_scope(by_id[a].relative_path, scope_path)
        or duplicates.in_scope(by_id[b].relative_path, scope_path)
    ]
    pairs.sort(key=lambda pair: (not pair[3], pair[2]))
    pairs = pairs[: duplicates.MAX_STORED_PAIRS]

    skipped = sum(1 for c in candidates if c.id not in signatures)
    duplicates.replace_results(
        engine,
        job_id=job["id"],
        source_id=source.id,
        scope_path=scope_path,
        kinds=kinds,
        compared_files=len(signatures),
        skipped_without_signature=skipped,
        pairs=pairs,
    )
    exact_count = sum(1 for pair in pairs if pair[3])
    summary = (
        f"Compared {len(signatures)} file(s): {len(pairs)} pair(s) found, {exact_count} exact"
        + (f"; {skipped} file(s) skipped (no preview or unreadable)" if skipped else "")
        + "."
    )
    service.complete_job_item(engine, compare_item, message=summary)
    return "completed", summary


def _prepare(engine, access, candidate, bases: dict[str, str]) -> None:
    """Hashes one file (when its cached signature is missing or stale) and
    probes a video's duration/resolution when it was never probed."""
    if bases.get(candidate.id) != candidate.basis:
        if candidate.kind == "video":
            # No preview (or no GIF on the source yet): no signature, counted
            # later as "skipped" -- generating previews is what fixes it.
            if candidate.has_preview_asset:
                try:
                    data = access.read_bytes(preview_gif_relative_path(candidate.relative_path))
                except Exception:  # noqa: BLE001
                    data = None
                hashes = duplicates.signature_from_gif(data) if data else None
                if hashes is not None:
                    duplicates.store_signature(engine, candidate.id, candidate.basis, hashes)
        else:
            decoded = duplicates.signature_from_image(access.read_bytes(candidate.relative_path))
            if decoded is not None:
                hashes, (width, height) = decoded
                duplicates.store_signature(engine, candidate.id, candidate.basis, hashes)
                with engine.begin() as conn:
                    conn.execute(
                        text("UPDATE files SET width = :w, height = :h WHERE id = :id AND width IS NULL"),
                        {"w": width, "h": height, "id": candidate.id},
                    )

    if candidate.kind == "video" and candidate.media_probed_at is None:
        info = media_probe.probe_and_cache(
            engine, access, candidate.id, candidate.relative_path, candidate.extension,
            candidate.size_bytes, candidate.modified_at,
        )
        if info and info.get("duration"):
            candidate.duration_seconds = info["duration"]


def _find_exact_pairs(engine, job, access, candidates, scope_path: str) -> list[tuple[str, str]] | None:
    """Pairs of same-kind, same-size files with equal sampled hashes. Only
    size groups with a file in scope are read. `None` when stopped."""
    groups: dict[tuple[str, int], list] = {}
    for candidate in candidates:
        if candidate.size_bytes > 0:
            groups.setdefault((candidate.kind, candidate.size_bytes), []).append(candidate)

    pairs: list[tuple[str, str]] = []
    for members in groups.values():
        if len(members) < 2 or not any(duplicates.in_scope(m.relative_path, scope_path) for m in members):
            continue
        if service.check_stop_requested(job["id"]):
            return None
        by_hash: dict[str, list[str]] = {}
        for member in members:
            try:
                digest = duplicates.quick_hash(access, member.relative_path, member.size_bytes)
            except Exception as exc:  # noqa: BLE001 - an unreadable file just has no exact twin
                service.log_event(
                    engine, job["id"], None, "warning", "job_item_failed",
                    f"Could not read {member.relative_path}: {exc}",
                )
                continue
            by_hash.setdefault(digest, []).append(member.id)
        for ids in by_hash.values():
            for a, b in itertools.combinations(sorted(ids), 2):
                pairs.append((a, b))
    return pairs
