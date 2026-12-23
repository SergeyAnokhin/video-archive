"""Duplicate / near-duplicate detection across a whole source (the
"Duplicates" screen). Pure helpers plus the SQL around them; the `duplicates`
job (`app/jobs/duplicates.py`) drives it and `routers/duplicates.py` serves
the result.

Two independent signals are combined into one list of pairs:

- **exact copies** -- same kind, same size and the same SHA-1 of three 64 KB
  samples (start / middle / end), read with ranged reads so a big video is
  never downloaded;
- **similar files** -- a 256-bit dHash per image, and per video one dHash for
  each of up to `ANIMATED_MAX_FRAMES` frames of its animated preview (the frames
  the preview job already picked, so nothing is decoded from the video and no
  bytes of the video itself travel over SMB). A resized or re-encoded copy
  keeps nearly the same gradients, so the Hamming distance stays small; two
  videos are compared as the mean, over each one's frames, of the closest frame
  of the other (symmetrised) -- tolerant to the two previews sampling slightly
  different instants. Videos whose durations differ by more than
  `DURATION_TOLERANCE` are never paired; images and videos never meet.

Distance is on the 0..`HASH_BITS` scale; `similarity_percent()` turns it into
the figure the UI shows. Signatures are cached in `duplicate_signatures` with
a `basis` stamp, so only new or changed files are hashed on a repeat run.
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageSequence
from sqlalchemy import text

from app.media import ORIGINAL_MARKER, TUNE_PREVIEW_PREFIX, VARIANT_MARKER

HASH_BITS = 256
_HASH_BYTES = HASH_BITS // 8
ANIMATED_MAX_FRAMES = 12
DURATION_TOLERANCE = 0.03  # relative, of the longer of the two
MIN_STORED_SIMILARITY = 70  # percent; pairs below it are never stored
MAX_STORED_PAIRS = 20000
QUICK_HASH_CHUNK = 64 * 1024

_POPCOUNT = np.array([bin(value).count("1") for value in range(256)], dtype=np.uint8)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- scoring ----------------------------------------------------------------


def similarity_percent(distance: float, bits: int = HASH_BITS) -> int:
    """100 for identical hashes, ~50 for unrelated pictures."""
    return max(0, min(100, round(100 * (1 - distance / bits))))


def max_distance_for(min_percent: int) -> float:
    return (1 - min_percent / 100) * HASH_BITS


# --- hashing ----------------------------------------------------------------


def _dhash(gray: Image.Image) -> str:
    """16x16 horizontal-gradient hash of a grayscale image, as 64 hex chars."""
    small = gray.resize((17, 16), Image.LANCZOS)
    pixels = np.asarray(small, dtype=np.int16)
    bits = pixels[:, 1:] > pixels[:, :-1]
    return np.packbits(bits.reshape(-1)).tobytes().hex()


def _spread(total: int, wanted: int) -> list[int]:
    if total <= wanted:
        return list(range(total))
    return sorted({round(i * (total - 1) / (wanted - 1)) for i in range(wanted)})


def signature_from_gif(data: bytes) -> list[str] | None:
    """dHashes of up to `ANIMATED_MAX_FRAMES` evenly spaced frames of an animated
    GIF (a still GIF yields one). `None` when the bytes are not a readable GIF."""
    try:
        with Image.open(io.BytesIO(data)) as gif:
            wanted = set(_spread(getattr(gif, "n_frames", 1), ANIMATED_MAX_FRAMES))
            last = max(wanted)
            hashes: list[str] = []
            for index, frame in enumerate(ImageSequence.Iterator(gif)):
                if index in wanted:
                    hashes.append(_dhash(frame.convert("L")))
                if index >= last:
                    break
    except Exception:  # noqa: BLE001 - a corrupt preview just has no signature
        return None
    return hashes or None


def signature_from_mp4(data: bytes) -> list[str] | None:
    """`signature_from_gif()` for an MP4 preview."""
    hashes: list[str] = []
    with tempfile.TemporaryDirectory(prefix="va_signature_") as work_dir:
        path = Path(work_dir) / "preview.mp4"
        path.write_bytes(data)
        capture = cv2.VideoCapture(str(path))
        try:
            wanted = set(_spread(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), ANIMATED_MAX_FRAMES))
            for index in range(max(wanted, default=-1) + 1):
                if not capture.grab():
                    break
                if index in wanted:
                    ok, frame = capture.retrieve()
                    if ok:
                        hashes.append(_dhash(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))))
        finally:
            capture.release()
    return hashes or None


def signature_from_image(data: bytes) -> tuple[list[str], tuple[int, int]] | None:
    """One dHash of the whole picture (EXIF orientation applied, so a rotated
    and an upright copy still match) plus its upright `(width, height)`.
    `None` when it cannot be decoded."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if image.getexif().get(0x0112) in (5, 6, 7, 8):
                width, height = height, width
            image.draft("RGB", (128, 128))  # cheap DCT-scaled JPEG decode; no-op elsewhere
            return [_dhash(ImageOps.exif_transpose(image).convert("L"))], (width, height)
    except Exception:  # noqa: BLE001
        return None


def quick_hash(access, rel_path: str, size: int) -> str:
    """SHA-1 of the size plus three 64 KB samples (start, middle, end)."""
    digest = hashlib.sha1(str(size).encode())
    offsets = sorted({0, max(0, size // 2 - QUICK_HASH_CHUNK // 2), max(0, size - QUICK_HASH_CHUNK)})
    for start in offsets:
        for chunk in access.open_range(rel_path, start, min(size - 1, start + QUICK_HASH_CHUNK - 1)):
            digest.update(chunk)
    return digest.hexdigest()


# --- candidates and cached signatures ---------------------------------------


@dataclass
class Candidate:
    id: str
    relative_path: str
    extension: str
    kind: str  # "video" | "image"
    size_bytes: int
    modified_at: str | None
    has_preview_asset: bool
    preview_generated_at: str | None
    duration_seconds: float | None
    media_probed_at: str | None

    @property
    def basis(self) -> str:
        stamp = self.preview_generated_at if self.kind == "video" else self.modified_at
        return f"{self.size_bytes}|{stamp}"

    @property
    def quick_basis(self) -> str:
        """What the cached exact-copy hash was computed from."""
        return f"{self.size_bytes}|{self.modified_at}"


def is_excluded_name(file_name: str) -> bool:
    """Test-mode artifacts (`.original.`, `.variant-`, tune-preview clips) are
    deliberate copies of another file, so they never count as duplicates."""
    return ORIGINAL_MARKER in file_name or VARIANT_MARKER in file_name or file_name.startswith(TUNE_PREVIEW_PREFIX)


def list_candidates(engine, source_id: str, kinds: set[str]) -> list[Candidate]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, relative_path, file_name, extension, size_bytes, modified_at,
                       is_video_supported, is_image_supported, has_preview_asset,
                       preview_generated_at, duration_seconds, media_probed_at
                FROM files
                WHERE source_id = :sid AND (is_video_supported = 1 OR is_image_supported = 1)
                ORDER BY relative_path
                """
            ),
            {"sid": source_id},
        ).all()
    result = []
    for row in rows:
        kind = "video" if row.is_video_supported else "image"
        if kind not in kinds or is_excluded_name(row.file_name):
            continue
        result.append(
            Candidate(
                id=row.id,
                relative_path=row.relative_path,
                extension=row.extension,
                kind=kind,
                size_bytes=row.size_bytes or 0,
                modified_at=row.modified_at,
                has_preview_asset=bool(row.has_preview_asset),
                preview_generated_at=row.preview_generated_at,
                duration_seconds=row.duration_seconds,
                media_probed_at=row.media_probed_at,
            )
        )
    return result


def cached_bases(engine) -> dict[str, str]:
    with engine.connect() as conn:
        return {row.file_id: row.basis for row in conn.execute(text("SELECT file_id, basis FROM duplicate_signatures"))}


def store_signature(engine, file_id: str, basis: str, hashes: list[str]) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO duplicate_signatures (file_id, basis, hashes, updated_at)
                VALUES (:id, :basis, :hashes, :now)
                ON CONFLICT(file_id) DO UPDATE
                SET basis = :basis, hashes = :hashes, updated_at = :now
                """
            ),
            {"id": file_id, "basis": basis, "hashes": json.dumps(hashes), "now": _now()},
        )


def cached_quick_hashes(engine) -> dict[str, tuple[str, str]]:
    """`file id -> (basis, digest)` of every cached exact-copy hash."""
    with engine.connect() as conn:
        return {
            row.file_id: (row.basis, row.digest)
            for row in conn.execute(text("SELECT file_id, basis, digest FROM duplicate_quick_hashes"))
        }


def store_quick_hash(engine, file_id: str, basis: str, digest: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO duplicate_quick_hashes (file_id, basis, digest) VALUES (:id, :basis, :digest)
                ON CONFLICT(file_id) DO UPDATE SET basis = :basis, digest = :digest
                """
            ),
            {"id": file_id, "basis": basis, "digest": digest},
        )


def load_signatures(engine, file_ids: set[str]) -> dict[str, np.ndarray]:
    """`(frames, 32)` uint8 arrays by file id, for the ids that have a signature."""
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT file_id, hashes FROM duplicate_signatures")).all()
    result: dict[str, np.ndarray] = {}
    for row in rows:
        if row.file_id in file_ids:
            hashes = json.loads(row.hashes)
            if hashes:
                result[row.file_id] = np.frombuffer(bytes.fromhex("".join(hashes)), dtype=np.uint8).reshape(
                    len(hashes), _HASH_BYTES
                )
    return result


# --- pair finding -----------------------------------------------------------


def _pairwise_distances(frames: list[np.ndarray]) -> np.ndarray:
    """`M[i, j]` = mean over i's frames of the Hamming distance to j's closest
    frame (not symmetric). One image = one frame, so this covers images too."""
    count = len(frames)
    all_frames = np.concatenate(frames)
    starts = np.cumsum([0] + [len(f) for f in frames[:-1]])
    matrix = np.empty((count, count), dtype=np.float32)
    for i, own in enumerate(frames):
        xor = np.bitwise_xor(own[:, None, :], all_frames[None, :, :])
        per_frame = _POPCOUNT[xor].sum(axis=2, dtype=np.uint16)  # (own frames, all frames)
        closest = np.minimum.reduceat(per_frame, starts, axis=1)  # (own frames, files)
        matrix[i] = closest.mean(axis=0)
    return matrix


def find_similar_pairs(
    items: list[tuple[str, np.ndarray, float | None]],
    max_distance: float,
    check_duration: bool,
) -> list[tuple[str, str, float]]:
    """`items` are `(file id, frame hashes, duration)` of ONE kind. Returns
    `(id_a, id_b, distance)` with `id_a < id_b` and `distance <= max_distance`."""
    if len(items) < 2:
        return []
    matrix = _pairwise_distances([frames for _id, frames, _duration in items])
    symmetric = (matrix + matrix.T) / 2
    rows, cols = np.nonzero(np.triu(symmetric <= max_distance, k=1))
    pairs = []
    for i, j in zip(rows.tolist(), cols.tolist()):
        if check_duration:
            da, db = items[i][2], items[j][2]
            if da and db and abs(da - db) > DURATION_TOLERANCE * max(da, db):
                continue
        a, b = sorted((items[i][0], items[j][0]))
        pairs.append((a, b, float(symmetric[i, j])))
    return pairs


def in_scope(relative_path: str, scope_path: str) -> bool:
    return not scope_path or relative_path == scope_path or relative_path.startswith(scope_path + "/")


# --- results ----------------------------------------------------------------


def replace_results(
    engine,
    *,
    job_id: str,
    source_id: str,
    scope_path: str,
    kinds: list[str],
    compared_files: int,
    skipped_without_signature: int,
    pairs: list[tuple[str, str, float, bool]],
) -> None:
    """Swaps the stored pair list for this run's result (only the latest run
    is kept) and records the run's own figures."""
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM duplicate_pairs"))
        if pairs:
            conn.execute(
                text(
                    "INSERT INTO duplicate_pairs (file_a_id, file_b_id, distance, exact) "
                    "VALUES (:a, :b, :distance, :exact)"
                ),
                [{"a": a, "b": b, "distance": distance, "exact": int(exact)} for a, b, distance, exact in pairs],
            )
        conn.execute(
            text(
                """
                INSERT INTO duplicate_run
                    (id, job_id, source_id, scope_path, kinds, compared_files, skipped_without_signature, finished_at)
                VALUES (1, :job_id, :source_id, :scope, :kinds, :compared, :skipped, :now)
                ON CONFLICT(id) DO UPDATE SET
                    job_id = :job_id, source_id = :source_id, scope_path = :scope, kinds = :kinds,
                    compared_files = :compared, skipped_without_signature = :skipped, finished_at = :now
                """
            ),
            {
                "job_id": job_id,
                "source_id": source_id,
                "scope": scope_path,
                "kinds": ",".join(kinds),
                "compared": compared_files,
                "skipped": skipped_without_signature,
                "now": _now(),
            },
        )


def dismiss_pair(engine, file_a_id: str, file_b_id: str) -> None:
    a, b = sorted((file_a_id, file_b_id))
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT OR IGNORE INTO duplicate_dismissed (file_a_id, file_b_id, created_at) "
                "VALUES (:a, :b, :now)"
            ),
            {"a": a, "b": b, "now": _now()},
        )


def _side(row, prefix: str, favorites: list[str]) -> dict:
    path = getattr(row, f"{prefix}_path")
    return {
        "id": getattr(row, f"{prefix}_id"),
        "relative_path": path,
        "file_name": getattr(row, f"{prefix}_name"),
        "kind": "video" if getattr(row, f"{prefix}_video") else "image",
        "is_video_supported": bool(getattr(row, f"{prefix}_video")),
        "is_image_supported": bool(getattr(row, f"{prefix}_image")),
        "size_bytes": getattr(row, f"{prefix}_size"),
        "width": getattr(row, f"{prefix}_width"),
        "height": getattr(row, f"{prefix}_height"),
        "duration_seconds": getattr(row, f"{prefix}_duration"),
        "has_preview_asset": bool(getattr(row, f"{prefix}_has_preview")),
        "preview_generated_at": getattr(row, f"{prefix}_preview_at"),
        "in_favorite": any(in_scope(path, favorite) for favorite in favorites if favorite),
    }


def list_results(engine) -> dict:
    """The latest run plus its pairs (dismissed ones and pairs with a vanished
    file left out), best first: exact copies, then by similarity."""
    with engine.connect() as conn:
        source = conn.execute(text("SELECT id FROM sources WHERE is_active = 1 LIMIT 1")).fetchone()
        run = conn.execute(text("SELECT * FROM duplicate_run WHERE id = 1")).fetchone()
        if source is None or run is None or run.source_id != source.id:
            return {"run": None, "pairs": []}
        favorites = [
            r.relative_path
            for r in conn.execute(
                text("SELECT relative_path FROM directories WHERE source_id = :sid AND is_favorite = 1"),
                {"sid": source.id},
            )
        ]
        rows = conn.execute(
            text(
                """
                SELECT p.distance, p.exact,
                  a.id AS a_id, a.relative_path AS a_path, a.file_name AS a_name,
                  a.is_video_supported AS a_video, a.is_image_supported AS a_image, a.size_bytes AS a_size,
                  a.width AS a_width, a.height AS a_height, a.duration_seconds AS a_duration,
                  a.has_preview_asset AS a_has_preview, a.preview_generated_at AS a_preview_at,
                  b.id AS b_id, b.relative_path AS b_path, b.file_name AS b_name,
                  b.is_video_supported AS b_video, b.is_image_supported AS b_image, b.size_bytes AS b_size,
                  b.width AS b_width, b.height AS b_height, b.duration_seconds AS b_duration,
                  b.has_preview_asset AS b_has_preview, b.preview_generated_at AS b_preview_at
                FROM duplicate_pairs p
                JOIN files a ON a.id = p.file_a_id
                JOIN files b ON b.id = p.file_b_id
                WHERE NOT EXISTS (
                    SELECT 1 FROM duplicate_dismissed d
                    WHERE d.file_a_id = p.file_a_id AND d.file_b_id = p.file_b_id
                )
                ORDER BY p.exact DESC, p.distance ASC
                """
            )
        ).all()

    return {
        "run": {
            "job_id": run.job_id,
            "scope_path": run.scope_path,
            "kinds": run.kinds.split(","),
            "compared_files": run.compared_files,
            "skipped_without_signature": run.skipped_without_signature,
            "finished_at": run.finished_at,
        },
        "pairs": [
            {
                # 100% is reserved for byte-level copies; a near-identical
                # re-encode must not read as "exact".
                "similarity": 100 if row.exact else min(99, similarity_percent(row.distance)),
                "exact": bool(row.exact),
                "a": _side(row, "a", favorites),
                "b": _side(row, "b", favorites),
            }
            for row in rows
        ],
    }
