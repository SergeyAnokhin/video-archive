"""Backend-neutral error classification for source reads.

Why this exists: a source read can fail because the file is genuinely gone
(a definitive answer, safe to report as 404 and never worth retrying) or
because the connection hiccuped / is saturated (transient, must NOT be
reported as 404 -- the browser would then give up on a perfectly good file).
`smbprotocol` raises `SMBOSError(OSError, SMBException)`, which is *not* a
`FileNotFoundError` subclass even when its errno is ENOENT, so the check has
to look at the errno, not just the type.
"""

from __future__ import annotations

import errno

# Errors that describe the *path*, not the connection: the answer will be the
# same on a fresh connection, so retrying (and resetting the shared SMB
# session to do so) only hurts every other in-flight operation.
_DEFINITIVE_ERRNOS = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.EEXIST, errno.EISDIR, errno.ENOTEMPTY}
)
_NOT_FOUND_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR})


# How long an interactive request (a preview the browser is waiting on, a
# range request of a playing video) may queue for a free SMB connection before
# answering 503 -- long enough to ride out a normal burst, short enough that
# abandoned requests don't pile up and exhaust the server's thread pool.
INTERACTIVE_WAIT_SECONDS = 20.0


class SourceBusyError(Exception):
    """A source operation waited too long for a free connection. The source
    itself may be perfectly healthy -- the caller should answer 503 and let
    the client retry, not conclude anything about the file."""


def is_not_found(exc: BaseException) -> bool:
    if isinstance(exc, FileNotFoundError):
        return True
    if isinstance(exc, OSError) and exc.errno in _NOT_FOUND_ERRNOS:
        return True
    # WebDAV: `read_bytes()` calls `raise_for_status()`.
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 404


def is_definitive_error(exc: BaseException) -> bool:
    """True when retrying on a fresh connection cannot change the outcome."""
    return isinstance(exc, OSError) and (
        isinstance(exc, (FileNotFoundError, PermissionError, FileExistsError, IsADirectoryError, NotADirectoryError))
        or exc.errno in _DEFINITIVE_ERRNOS
    )


def http_error_for_source_failure(exc: BaseException, not_found_message: str):
    """Maps a failed source read to the HTTP answer a browser should act on:
    404 only when the source *says* the file is missing; anything else
    (saturated connection, dropped session, timeout) is a transient 503 with a
    `Retry-After`, so the client retries instead of caching a false "gone"."""
    from fastapi import HTTPException

    if is_not_found(exc):
        return HTTPException(
            status_code=404,
            detail={"error": {"code": "preview_not_found", "message": not_found_message}},
        )
    return HTTPException(
        status_code=503,
        detail={"error": {"code": "source_unavailable", "message": "The source is busy or unreachable; retry shortly."}},
        headers={"Retry-After": "2"},
    )
