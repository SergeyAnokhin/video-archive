"""SMB implementation of the `SourceAccess` primitives (Specification §5
"SMB"), built on `smbclient` — the high-level, `os`-module-shaped API bundled
with the `smbprotocol` package fixed in Tech Stack. `smbclient` addresses
files with UNC-style path strings (`\\\\host\\share\\sub\\path`) against a
session registered once per host via `register_session()`.

Every operation goes through `_with_retry()`: if the call fails with a
connection-level error (dropped/idle session, transient network issue), the
session is re-registered once and the call retried, satisfying the
reconnect-behavior requirement for remote sources (Specification §5).

ffmpeg and PIL need a real local file to operate on, not a Python file
object, so `local_copy()` downloads the source video to a throwaway temp
directory and `commit_new_file()` uploads a locally produced file back —
conversion/preview/tagging code is otherwise unaware it's talking to SMB.

`local_copy()` has an opt-in fast path (`direct_access_enabled`, per-source
setting, Windows-only): when `app.sources.windows_unc.available()` says the
OS itself can already reach this host directly, it yields the real UNC path
instead of downloading -- see `windows_unc.py` for why this is a separate
session from the one `smbclient`/`register_session()` manages here, and why
it's a best-effort fast path with automatic fallback rather than a hard
requirement.

`commit_new_file()`/`remote_rename()`/`remote_remove()` have a matching
opt-in fast path, gated by both the same per-source setting/UNC probe *and*
an explicit `allow_direct` argument each caller passes (conversion is the
only caller that ever sets it `True`, driven by the global
`conversion_settings.direct_write_enabled` switch -- everyone else keeps
today's smbclient upload/rename/remove behavior unconditionally). When
active, these do a raw filesystem rename/remove against the UNC path
instead of smbclient traffic; any `OSError` falls back to the smbclient
path exactly like `local_copy()` falls back to downloading.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from typing import Iterator

import smbclient
import smbclient.path
from smbprotocol.exceptions import SMBException

from app.sources import smb_stats, windows_unc
from app.sources.entries import Entry, EntryStat
from app.sources.errors import SourceBusyError, is_definitive_error

logger = logging.getLogger(__name__)

_RETRYABLE = (SMBException, ConnectionError, TimeoutError, OSError)
# 4 MiB (user request, chat 2026-07-25 -- slow preview generation on a
# high-latency SMB share): fewer round-trips per file than the prior 512 KiB
# chunk size, without materially changing peak memory (still one chunk in
# flight at a time per read loop).
_CHUNK_SIZE = 4 * 1024 * 1024

# `smbclient` caches one connection per host in a process-wide registry, so
# every `SMBBackend` instance for the same host actually shares a single
# underlying socket/session -- concurrent requests (e.g. a media-info lookup
# racing a conversion job's download) issue SMB protocol messages on it at
# the same time, which the server/library isn't guaranteed to interleave
# safely (observed as "SMBException: ... 0 credits are available" and
# "read of closed file" when one thread's retry reset the shared connection
# out from under another thread's in-flight read). Serializing all backend
# calls through this lock keeps SMB traffic to one operation at a time.
#
# This lock is process-wide (every host, every source), not per-host: it
# only guards `smbclient`'s shared connection pool, not a specific share, so
# splitting it per-host wouldn't actually stop two hosts' calls from racing
# the same pool internals.
#
# `_smb_lock` is "lane 0". With `smb_pool_size` > 1 (Settings -> Source
# access, off by default) extra lanes exist, each with its OWN lock and its
# OWN `smbclient` connection cache (a separate TCP session), so operations on
# different lanes really run in parallel without sharing a socket. At size 1
# no extra lane exists and every call uses the default connection cache
# exactly as before.
_smb_lock = threading.Lock()

# Separate, always-fast lock guarding *metadata about* `_smb_lock` (who's
# holding it and since when) -- deliberately never nested inside `_smb_lock`
# itself, so a caller stuck on a hung SMB read (see `_locked()` below) can
# never make this metadata unreadable too. This is what lets the Settings UI
# show "SMB lock: busy" instead of hanging in the same way as everything else.
_state_lock = threading.Lock()
_lock_held_since: float | None = None
_lock_description: str | None = None

# How many threads are currently parked waiting for each lock object, keyed by
# the lock itself (locks are hashable, and a retired lock stays referenced by
# the very waiters counted here, so its entry can't be lost to GC). Entries for
# any lock other than the current `_smb_lock` are threads that `_locked()` can
# never wake again -- see its docstring.
_waiters_by_lock: dict[threading.Lock, int] = {}

MAX_POOL_SIZE = 8
_POLL_INTERVAL = 0.02


class _Lane:
    """One independent SMB connection slot. Lane 0 (`_LANE0`) has no lock or
    cache of its own: it IS `_smb_lock` plus smbclient's default connection
    cache, so default behavior is unchanged. Extra lanes own both."""

    def __init__(self, extra: bool):
        self.extra = extra
        self.lock = threading.Lock() if extra else None
        self.cache: dict | None = {} if extra else None
        self.registered_hosts: set[str] = set()


_LANE0 = _Lane(extra=False)
# (host, port, username, hash(password)) of sessions this process registered on
# the default connection cache; see `SMBBackend.__init__`.
_registered_sessions: set[tuple] = set()
_pool_size = 1
_extra_lanes: list[_Lane] = []
_busy_extra_lanes = 0


def set_pool_size(size: int) -> None:
    """Applies `source_io_settings.smb_pool_size`. Growing adds lanes lazily
    (their connections are opened on first use); shrinking just stops handing
    out the surplus lanes -- an operation already running on one finishes."""
    global _pool_size
    size = max(1, min(MAX_POOL_SIZE, int(size)))
    with _state_lock:
        while len(_extra_lanes) < size - 1:
            _extra_lanes.append(_Lane(extra=True))
        _pool_size = size


def _note_waiter(lock: threading.Lock, delta: int) -> None:
    with _state_lock:
        count = _waiters_by_lock.get(lock, 0) + delta
        if count > 0:
            _waiters_by_lock[lock] = count
        else:
            _waiters_by_lock.pop(lock, None)


def _acquire_lock(lock: threading.Lock, deadline: float | None) -> None:
    _note_waiter(lock, 1)
    try:
        if deadline is None:
            lock.acquire()
        elif not lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise SourceBusyError("Timed out waiting for a free SMB connection")
    finally:
        _note_waiter(lock, -1)


def _acquire_any_lane(deadline: float | None) -> tuple[threading.Lock, _Lane]:
    """Pool mode: take whichever lane is free first (lane 0 preferred),
    polling until `deadline`. Polling rather than a condition variable keeps
    the lane-0 lock exactly the plain `threading.Lock` the rest of this
    module (and its status reporting) already assumes."""
    waiting_on: threading.Lock | None = None
    try:
        while True:
            with _state_lock:
                lanes = [_LANE0, *_extra_lanes[: _pool_size - 1]]
                lock0 = _smb_lock
            for lane in lanes:
                lock = lane.lock if lane.extra else lock0
                if lock.acquire(blocking=False):
                    return lock, lane
            if waiting_on is None:
                waiting_on = lock0
                _note_waiter(waiting_on, 1)
            if deadline is not None and time.monotonic() >= deadline:
                raise SourceBusyError("Timed out waiting for a free SMB connection")
            time.sleep(_POLL_INTERVAL)
    finally:
        if waiting_on is not None:
            _note_waiter(waiting_on, -1)


@contextmanager
def _locked(description: str, *, wait_timeout: float | None = None, lane: _Lane | None = None):
    """Acquires a lane (by default the current `_smb_lock`, or any free lane
    in pool mode) while recording why, for `get_lock_status()`. Yields the
    lane so the caller can address that lane's own connection cache.

    `wait_timeout` (seconds) bounds only the *wait*: an interactive caller (a
    preview image the browser is waiting for) raises `SourceBusyError` instead
    of parking a request thread behind, say, a multi-minute conversion
    download. `None` (every job) waits as long as it takes, as before. `lane`
    re-takes a specific lane -- a stream's file handle belongs to one
    connection, so its later chunk reads must run on that same lane.

    Note the limit of `force_release_lock()`: it swaps in a new lock, so
    callers arriving *afterwards* proceed immediately, but a thread already
    parked on `lock.acquire()` below stays parked forever -- the retired
    lock's holder is by definition never going to release it. Those threads
    are reported as `orphaned_waiters` rather than being silently invisible
    (user-reported: a convert job stayed wedged while the Settings indicator
    read "not held", because a release had already cleared the metadata)."""
    global _lock_held_since, _lock_description, _busy_extra_lanes
    deadline = None if wait_timeout is None else time.monotonic() + wait_timeout
    if lane is None and _pool_size > 1:
        lock, chosen = _acquire_any_lane(deadline)
    else:
        chosen = lane if lane is not None else _LANE0
        lock = chosen.lock if chosen.extra else _smb_lock
        _acquire_lock(lock, deadline)
    try:
        with _state_lock:
            if chosen.extra:
                if chosen in _extra_lanes:  # a retired (force-released) lane isn't counted
                    _busy_extra_lanes += 1
            # Same `is` guard as the clear below: a caller that finally won a
            # lock a release has already retired is not the current lock's
            # holder, and must not report itself as one.
            elif _smb_lock is lock:
                _lock_held_since = time.monotonic()
                _lock_description = description
        try:
            yield chosen
        finally:
            with _state_lock:
                if chosen.extra:
                    if chosen in _extra_lanes:
                        _busy_extra_lanes -= 1
                # Only clear if nobody force-released (and thus already
                # cleared/reassigned) while we were running -- otherwise a
                # slow caller finishing after a force-release would wipe out
                # a newer, unrelated holder's state.
                elif _smb_lock is lock:
                    _lock_held_since = None
                    _lock_description = None
    finally:
        lock.release()


def get_lock_status() -> dict:
    """Read-only snapshot for the Settings UI -- deliberately touches only
    `_state_lock` (always fast), never `_smb_lock` itself.

    `waiters` counts threads queued behind the current holder (a healthy
    number while a big download is in flight). `orphaned_waiters` counts
    threads stranded on a lock a previous "release lock" retired: those are
    wedged for the life of the process and pressing the button again will not
    help them, so a non-zero value means the backend needs a restart.

    `pool_size`/`busy_lanes` describe the optional connection pool: `held`
    and `seconds_held` are lane 0's, so the UI should only call the NAS
    saturated when `busy_lanes >= pool_size`."""
    with _state_lock:
        held_since = _lock_held_since
        description = _lock_description
        current = _smb_lock
        waiters = _waiters_by_lock.get(current, 0)
        orphaned_waiters = sum(n for lock, n in _waiters_by_lock.items() if lock is not current)
        pool_size = _pool_size
        busy_lanes = _busy_extra_lanes + (1 if held_since is not None else 0)
    if held_since is None:
        return {
            "held": False,
            "held_since": None,
            "seconds_held": None,
            "description": None,
            "waiters": waiters,
            "orphaned_waiters": orphaned_waiters,
            "pool_size": pool_size,
            "busy_lanes": busy_lanes,
        }
    seconds_held = time.monotonic() - held_since
    held_since_iso = (datetime.now(timezone.utc) - timedelta(seconds=seconds_held)).isoformat()
    return {
        "held": True,
        "held_since": held_since_iso,
        "seconds_held": seconds_held,
        "description": description,
        "waiters": waiters,
        "orphaned_waiters": orphaned_waiters,
        "pool_size": pool_size,
        "busy_lanes": busy_lanes,
    }


def force_release_lock() -> None:
    """Escape hatch for a wedged `_smb_lock` (Settings UI "release lock"
    button): swaps in a brand-new lock so every future SMB call proceeds
    immediately. Whatever thread is stuck holding the *old* lock keeps
    holding it forever -- Python has no safe way to force a thread off a
    blocking socket call -- but that thread is now abandoned rather than
    blocking the rest of the process. Threads that were already *waiting* on
    the old lock stay stuck with it; `get_lock_status()` reports them as
    `orphaned_waiters`. Extra pool lanes are replaced the same way."""
    global _smb_lock, _lock_held_since, _lock_description, _busy_extra_lanes
    with _state_lock:
        _smb_lock = threading.Lock()
        _lock_held_since = None
        _lock_description = None
        _busy_extra_lanes = 0
        _extra_lanes[:] = [_Lane(extra=True) for _ in _extra_lanes]


def _copy_and_count(src, dst, on_progress: Callable[[int], None] | None = None) -> None:
    """`shutil.copyfileobj()` with each chunk also fed to `smb_stats` -- used
    by `local_copy()`/`commit_new_file()` so the conversion/preview/tagging
    download-and-upload round trip shows up in the network gauge too, not
    just `read_bytes()`/`open_range()` (those alone left a whole conversion
    job -- the most network-heavy job type -- invisible to it).
    `on_progress(total_bytes_copied_so_far)` fires after each chunk."""
    copied = 0
    while True:
        chunk = src.read(_CHUNK_SIZE)
        if not chunk:
            break
        dst.write(chunk)
        smb_stats.add_bytes_transferred(len(chunk))
        copied += len(chunk)
        if on_progress is not None:
            on_progress(copied)


def _unc_readable(unc_path: Path) -> bool:
    """Cheap open+close via the OS's own filesystem layer -- proves the OS
    can really read this UNC path right now, separate from (and a stronger
    signal than) `windows_unc.available()`'s own `net use` check. A plain
    function rather than inlined so tests can monkeypatch it directly."""
    try:
        with open(unc_path, "rb"):
            return True
    except OSError:
        return False


def _split_share(root_path: str) -> tuple[str, str]:
    """`root_path` stores the share name plus an optional nested subpath as
    one posix-style string, e.g. `videos` or `videos/archive/2024`
    (leading/trailing slashes are ignored)."""
    cleaned = (root_path or "").strip("/\\")
    share, _, subpath = cleaned.partition("/")
    return share, subpath


class SMBBackend:
    def __init__(
        self,
        host: str,
        port: int | None,
        root_path: str,
        username: str | None,
        password: str | None,
        direct_access_enabled: bool = False,
    ):
        self.host = host
        self.port = port or 445
        self.share, self.share_subpath = _split_share(root_path)
        self.username = username
        self.password = password
        self.direct_access_enabled = direct_access_enabled
        # Must go through the same lock as `_with_retry()`: `smbclient`
        # caches one connection per host process-wide, so an unsynchronized
        # `register_session()` here can race a concurrent request's SMB
        # traffic on that shared socket (see `_smb_lock` above).
        #
        # Skipped when this process already registered the very same session
        # (host/port/credentials): every preview request builds a backend, and
        # re-registering meant queueing on the lock behind whatever was running
        # (a multi-minute download) before the request could even start. The
        # retry path in `_call_on_lane()` re-registers whenever a call fails.
        key = (host, self.port, username, hash(password))
        if key not in _registered_sessions:
            with _locked(f"{host}: register_session"):
                self._register_session()
            _registered_sessions.add(key)

    def _register_session(self, lane: _Lane | None = None) -> None:
        extra = {"connection_cache": lane.cache} if lane is not None and lane.cache is not None else {}
        smbclient.register_session(self.host, username=self.username, password=self.password, port=self.port, **extra)
        if lane is not None:
            lane.registered_hosts.add(self.host)

    def root_name(self) -> str:
        if self.share_subpath:
            return self.share_subpath.rsplit("/", 1)[-1]
        return self.share

    def _unc(self, rel_path: str) -> str:
        parts = [p for p in (self.share, self.share_subpath, rel_path) if p]
        tail = "\\".join(p.strip("/\\").replace("/", "\\") for p in parts)
        return f"\\\\{self.host}\\{tail}"

    def _call_on_lane(self, lane: _Lane, func, *args, **kwargs):
        """Runs `func` on the connection belonging to `lane` (the caller
        already holds that lane), reconnecting and retrying once on a
        connection-level failure. A *definitive* failure (file not found,
        access denied...) is re-raised as is: it says nothing about the
        connection, and the reset below would tear down the shared session
        under every other in-flight operation (observed: one missing file
        turned a whole page of previews into 404s)."""
        if lane.cache is not None:
            if self.host not in lane.registered_hosts:
                self._register_session(lane)
            kwargs = {**kwargs, "connection_cache": lane.cache}
        try:
            return func(*args, **kwargs)
        except _RETRYABLE as exc:
            if is_definitive_error(exc):
                raise
            if lane.cache is None:
                smbclient.reset_connection_cache()
            else:
                smbclient.reset_connection_cache(connection_cache=lane.cache)
            self._register_session(lane)
            return func(*args, **kwargs)

    def _with_retry(self, func, *args, _wait_timeout: float | None = None, **kwargs):
        description = f"{self.host}: {getattr(func, '__name__', 'smb_operation')}"
        with _locked(description, wait_timeout=_wait_timeout) as lane:
            return self._call_on_lane(lane, func, *args, **kwargs)

    def scandir(self, rel_dir: str, *, wait_timeout: float | None = None) -> list[Entry]:
        def _do(**kw) -> list[Entry]:
            entries: list[Entry] = []
            for e in smbclient.scandir(self._unc(rel_dir), **kw):
                if e.is_dir():
                    entries.append(Entry(name=e.name, is_dir=True, stat=None))
                else:
                    st = e.stat()
                    entries.append(
                        Entry(
                            name=e.name,
                            is_dir=False,
                            stat=EntryStat(
                                size=st.st_size,
                                modified_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                            ),
                        )
                    )
            return entries

        try:
            return self._with_retry(_do, _wait_timeout=wait_timeout)
        except OSError:
            return []

    def exists(self, rel_path: str) -> bool:
        try:
            return bool(self._with_retry(smbclient.path.exists, self._unc(rel_path)))
        except OSError:
            return False

    def is_dir(self, rel_path: str) -> bool:
        try:
            return bool(self._with_retry(smbclient.path.isdir, self._unc(rel_path)))
        except OSError:
            return False

    def stat_rel(self, rel_path: str) -> EntryStat:
        st = self._with_retry(smbclient.stat, self._unc(rel_path))
        return EntryStat(size=st.st_size, modified_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat())

    def _direct_available(self) -> bool:
        return self.direct_access_enabled and windows_unc.available(self.host, self.share, self.username, self.password)

    def reads_in_place(self, rel_path: str) -> bool:
        """True when `local_copy()` would hand out the share's own UNC path
        (the opt-in direct-access fast path) instead of downloading."""
        if not self._direct_available():
            return False
        if _unc_readable(Path(self._unc(rel_path))):
            return True
        windows_unc.report_failure(self.host, self.username)
        return False

    @contextmanager
    def local_copy(
        self,
        rel_path: str,
        *,
        on_copy_start: Callable[[], None] | None = None,
        on_copy_progress: Callable[[int, int | None], None] | None = None,
    ) -> Iterator[Path]:
        if self._direct_available():
            unc_path = Path(self._unc(rel_path))
            if _unc_readable(unc_path):
                yield unc_path
                return
            windows_unc.report_failure(self.host, self.username)

        if on_copy_start is not None:
            on_copy_start()

        total: int | None = None
        progress: Callable[[int], None] | None = None
        if on_copy_progress is not None:
            try:
                total = self.stat_rel(rel_path).size
            except Exception:  # noqa: BLE001 - the size only feeds the percentage; log bytes without it
                total = None

            def progress(copied: int) -> None:
                on_copy_progress(copied, total)

        tmp_dir = Path(tempfile.mkdtemp(prefix="va_smb_"))
        local_path = tmp_dir / PureWindowsPath(rel_path).name
        try:
            def _download(**kw) -> None:
                with smbclient.open_file(
                    self._unc(rel_path), mode="rb", share_access="rwd", **kw
                ) as remote_f, open(local_path, "wb") as local_f:
                    _copy_and_count(remote_f, local_f, progress)

            self._with_retry(_download)
            yield local_path
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @contextmanager
    def stage_output_dir(self, rel_dir: str) -> Iterator[Path]:
        # Any local scratch directory works: `commit_new_file()` uploads
        # bytes rather than doing a same-volume move.
        tmp_dir = Path(tempfile.mkdtemp(prefix="va_smb_out_"))
        try:
            yield tmp_dir
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def commit_new_file(
        self, local_path: Path, dest_rel_path: str, *, allow_direct: bool = False, mtime: float | None = None
    ) -> None:
        if allow_direct and self._direct_available():
            try:
                if mtime is not None:
                    os.utime(local_path, (mtime, mtime))  # travels with the rename
                os.replace(local_path, self._unc(dest_rel_path))
                return
            except OSError:
                windows_unc.report_failure(self.host, self.username)

        def _upload(**kw) -> None:
            # Unlike a same-volume local move, the destination's parent
            # directory chain (e.g. `.video-archive/backups/`) may not exist
            # yet on the share -- smbclient.open_file() doesn't create it.
            parent = PureWindowsPath(dest_rel_path).parent
            if str(parent) not in ("", "."):
                smbclient.makedirs(self._unc(str(parent)), exist_ok=True, **kw)
            with open(local_path, "rb") as local_f, smbclient.open_file(
                self._unc(dest_rel_path), mode="wb", share_access="rwd", **kw
            ) as remote_f:
                _copy_and_count(local_f, remote_f)

        self._with_retry(_upload)
        if mtime is not None:
            try:
                self._with_retry(smbclient.utime, self._unc(dest_rel_path), times=(mtime, mtime))
            except _RETRYABLE:
                # The file itself is in place: a missing date must not undo that.
                logger.warning("Could not set the file date of %s", dest_rel_path, exc_info=True)
        if local_path.exists():
            local_path.unlink()

    def remote_rename(self, rel_path: str, new_rel_path: str, *, allow_direct: bool = False) -> None:
        if allow_direct and self._direct_available():
            try:
                os.replace(self._unc(rel_path), self._unc(new_rel_path))
                return
            except OSError:
                windows_unc.report_failure(self.host, self.username)
        self._with_retry(smbclient.rename, self._unc(rel_path), self._unc(new_rel_path))

    def remote_remove(self, rel_path: str, *, allow_direct: bool = False) -> None:
        if allow_direct and self._direct_available():
            try:
                os.remove(self._unc(rel_path))
                return
            except OSError:
                windows_unc.report_failure(self.host, self.username)
        self._with_retry(smbclient.remove, self._unc(rel_path))

    def remote_mkdir(self, rel_path: str) -> None:
        self._with_retry(smbclient.mkdir, self._unc(rel_path))

    def ensure_dir(self, rel_path: str) -> None:
        if rel_path not in ("", "."):
            self._with_retry(smbclient.makedirs, self._unc(rel_path), exist_ok=True)

    def remote_rmdir(self, rel_path: str) -> None:
        self._with_retry(smbclient.rmdir, self._unc(rel_path))

    def read_bytes(self, rel_path: str, *, wait_timeout: float | None = None) -> bytes:
        def _read(**kwargs) -> bytes:
            with smbclient.open_file(self._unc(rel_path), mode="rb", share_access="rwd", **kwargs) as f:
                return f.read()

        data = self._with_retry(_read, _wait_timeout=wait_timeout)
        smb_stats.add_bytes_transferred(len(data))
        return data

    def open_range(
        self, rel_path: str, start: int = 0, end: int | None = None, *, wait_timeout: float | None = None
    ) -> Iterator[bytes]:
        description = f"{self.host}: read_range"
        with _locked(description, wait_timeout=wait_timeout) as lane:
            f = self._call_on_lane(
                lane, smbclient.open_file, self._unc(rel_path), mode="rb", share_access="rwd"
            )
        # Only the *open* is serialized. The chunk reads below deliberately
        # run outside any lane: holding one for the whole stream would let a
        # slow browser block every other request, and re-taking it per chunk
        # would stall playback for the full length of any conversion download
        # (which holds lane 0 for the whole transfer).
        try:
            size = f.seek(0, 2)
            real_end = size - 1 if end is None else min(end, size - 1)
            f.seek(start)
            remaining = real_end - start + 1
            while remaining > 0:
                chunk = f.read(min(_CHUNK_SIZE, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                smb_stats.add_bytes_transferred(len(chunk))
                yield chunk
        finally:
            f.close()

    def size_of(self, rel_path: str) -> int:
        return self.stat_rel(rel_path).size

    def direct_path(self, rel_path: str) -> str:
        return self._unc(rel_path)

    def direct_access_status(self) -> bool | None:
        """`None` when the fast path isn't even enabled for this source;
        otherwise the same cached `windows_unc.available()` probe
        `local_copy()` itself checks, so callers (the `/source/status`
        endpoint) see exactly what the next file read would actually use."""
        if not self.direct_access_enabled:
            return None
        return windows_unc.available(self.host, self.share, self.username, self.password)

    def close(self) -> None:
        pass


def test_connection(host: str, port: int | None, root_path: str, username: str | None, password: str | None) -> tuple[bool, str | None]:
    """Attempt a session + directory listing without persisting anything;
    used by `POST /api/source/test-connection`."""
    try:
        backend = SMBBackend(host, port, root_path, username, password)
        backend.scandir("")
        if not backend.is_dir(""):
            return False, f"Path is not a directory: {backend.direct_path('')}"
        return True, None
    except Exception as exc:  # noqa: BLE001 - surfaced to the user as a plain message
        return False, str(exc)
