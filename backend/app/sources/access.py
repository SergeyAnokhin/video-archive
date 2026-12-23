"""`SourceAccess`: the protocol-agnostic facade used by scan/convert/preview/
tag job code and the browsing/playback routers (Specification §5). It
dispatches every call to a `LocalBackend`, `SMBBackend`, or `WebDAVBackend`
instance, so callers only ever deal with relative-path strings — never a raw
`pathlib.Path` that may or may not point at a real local file.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from app import secrets_store
from app.sources.entries import Entry, EntryStat
from app.sources.local_backend import LocalBackend


class SourceAccess:
    def __init__(self, backend, protocol: str):
        self._backend = backend
        self.protocol = protocol

    # -- browsing / scan --

    def root_name(self) -> str:
        return self._backend.root_name()

    def scandir(self, rel_dir: str, *, wait_timeout: float | None = None) -> list[Entry]:
        """`wait_timeout` only matters for SMB (queueing for a free
        connection, raising `SourceBusyError`); other backends ignore it."""
        if self.protocol == "smb":
            return self._backend.scandir(rel_dir, wait_timeout=wait_timeout)
        return self._backend.scandir(rel_dir)

    def walk(
        self, subtree_rel: str = "", scandir: Callable[[str], list[Entry]] | None = None
    ) -> Iterator[tuple[str, str | None, list[Entry]]]:
        """Recursive walk of `subtree_rel` (default: the whole source),
        yielding `(dir_rel, parent_rel, entries)` for that directory and
        every descendant, built generically on `scandir()` so both backends
        share this logic (mirrors `os.walk`'s shape closely enough to drop
        into the existing scan/rescan code).

        `scandir` replaces the directory lister -- how a resumed rescan
        replays checkpointed listings instead of re-listing the source."""
        lister = scandir or self.scandir
        subtree_rel = subtree_rel.strip("/")
        parent_rel = None if not subtree_rel else (subtree_rel.rsplit("/", 1)[0] if "/" in subtree_rel else "")
        stack: list[tuple[str, str | None]] = [(subtree_rel, parent_rel)]

        while stack:
            dir_rel, parent = stack.pop()
            entries = lister(dir_rel)
            yield dir_rel, parent, entries
            for entry in entries:
                if entry.is_dir and entry.name != ".video-archive":
                    child_rel = f"{dir_rel}/{entry.name}" if dir_rel else entry.name
                    stack.append((child_rel, dir_rel))

    def exists(self, rel_path: str) -> bool:
        return self._backend.exists(rel_path)

    def is_dir(self, rel_path: str) -> bool:
        return self._backend.is_dir(rel_path)

    def stat_rel(self, rel_path: str) -> EntryStat:
        return self._backend.stat_rel(rel_path)

    # -- processing (convert/preview/tag) --

    @contextmanager
    def local_copy(
        self,
        rel_path: str,
        *,
        on_copy_start: Callable[[], None] | None = None,
        on_copy_progress: Callable[[int, int | None], None] | None = None,
    ) -> Iterator[Path]:
        """`on_copy_progress(bytes_copied, total_bytes_or_None)` fires after
        each downloaded chunk, only on a real download (like `on_copy_start`)."""
        with self._backend.local_copy(
            rel_path, on_copy_start=on_copy_start, on_copy_progress=on_copy_progress
        ) as path:
            yield path

    def reads_in_place(self, rel_path: str) -> bool:
        """True when `local_copy()` hands out the file itself instead of
        downloading it first (local source, SMB direct access)."""
        return self.protocol == "local" or (self.protocol == "smb" and self._backend.reads_in_place(rel_path))

    @contextmanager
    def ranged_input(self, rel_path: str) -> Iterator[Path | str]:
        """An ffmpeg/ffprobe input that does not need the whole file on disk:
        a real path when the file is readable in place (local source, SMB
        direct access), otherwise a loopback `http://` URL served from
        `open_range()` (`app/sources/range_server.py`), so a seek/probe
        transfers only the bytes it reads rather than the entire video.
        Callers must treat a `str` result as "not a local file" (no `stat()`,
        no sibling output) and may fall back to `local_copy()` if reading it
        fails."""
        if self.reads_in_place(rel_path):
            with self.local_copy(rel_path) as path:
                yield path
            return
        from app.sources import range_server

        with range_server.serve(self, rel_path) as url:
            yield url

    @contextmanager
    def stage_output_dir(self, rel_dir: str) -> Iterator[Path]:
        with self._backend.stage_output_dir(rel_dir) as path:
            yield path

    def commit_new_file(
        self, local_path: Path, dest_rel_path: str, *, allow_direct: bool = False, modified_at: str | None = None
    ) -> None:
        """`modified_at` (as in `EntryStat`) is the file date to give it: a
        converted file keeps its original's. Best effort -- some WebDAV
        servers always stamp the upload time."""
        mtime = datetime.fromisoformat(modified_at).timestamp() if modified_at else None
        self._backend.commit_new_file(local_path, dest_rel_path, allow_direct=allow_direct, mtime=mtime)

    def remote_rename(self, rel_path: str, new_rel_path: str, *, allow_direct: bool = False) -> None:
        self._backend.remote_rename(rel_path, new_rel_path, allow_direct=allow_direct)

    def remote_remove(self, rel_path: str, *, allow_direct: bool = False) -> None:
        self._backend.remote_remove(rel_path, allow_direct=allow_direct)

    def remote_mkdir(self, rel_path: str) -> None:
        self._backend.remote_mkdir(rel_path)

    def ensure_dir(self, rel_path: str) -> None:
        self._backend.ensure_dir(rel_path)

    def remote_rmdir(self, rel_path: str) -> None:
        self._backend.remote_rmdir(rel_path)

    # -- playback --

    def read_bytes(self, rel_path: str, *, wait_timeout: float | None = None) -> bytes:
        """`wait_timeout` only matters for SMB (queueing for a free
        connection); other backends have no such queue and ignore it."""
        if self.protocol == "smb":
            return self._backend.read_bytes(rel_path, wait_timeout=wait_timeout)
        return self._backend.read_bytes(rel_path)

    def open_range(
        self, rel_path: str, start: int = 0, end: int | None = None, *, wait_timeout: float | None = None
    ) -> Iterator[bytes]:
        if self.protocol == "smb":
            return self._backend.open_range(rel_path, start, end, wait_timeout=wait_timeout)
        return self._backend.open_range(rel_path, start, end)

    def size_of(self, rel_path: str) -> int:
        return self._backend.size_of(rel_path)

    def direct_path(self, rel_path: str) -> str:
        return self._backend.direct_path(rel_path)

    def direct_access_status(self) -> bool | None:
        return self._backend.direct_access_status()

    def close(self) -> None:
        self._backend.close()


def get_source_access(source_row) -> SourceAccess:
    """Build the right `SourceAccess` for a `sources` table row."""
    if source_row.protocol == "smb":
        from app.sources.smb_backend import SMBBackend

        username, password = secrets_store.get_source_credentials_for(
            source_row.username_ref, source_row.secret_ref
        )
        # `getattr` rather than a direct attribute access: not every caller's
        # SELECT is guaranteed to include this column (most use `s.*`, but a
        # narrower query shouldn't hard-fail just because this opt-in fast
        # path can't be evaluated -- it just stays off, same as the default).
        direct_access_enabled = bool(getattr(source_row, "direct_access_enabled", False))
        backend = SMBBackend(
            source_row.host, source_row.port, source_row.root_path, username, password, direct_access_enabled
        )
        return SourceAccess(backend, "smb")

    if source_row.protocol == "webdav":
        from app.sources.webdav_backend import WebDAVBackend

        username, password = secrets_store.get_source_credentials_for(
            source_row.username_ref, source_row.secret_ref
        )
        verify_ssl = bool(getattr(source_row, "verify_ssl", True))
        backend = WebDAVBackend(source_row.host, source_row.port, source_row.root_path, username, password, verify_ssl)
        return SourceAccess(backend, "webdav")

    return SourceAccess(LocalBackend(Path(source_row.root_path)), "local")
