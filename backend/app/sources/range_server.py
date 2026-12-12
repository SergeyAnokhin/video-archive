"""Loopback HTTP range server: lets ffmpeg/ffprobe read just the bytes they
need of a source file that is not on the local disk.

`SourceAccess.local_copy()` downloads the *whole* file from an SMB/WebDAV
source, which for a tuning-preview clip (10 s out of a 650 MB video) or a
header probe is almost all wasted transfer. ffmpeg can read an `http://` input
with `Range` requests (container index + the stretch actually decoded), so
`serve()` publishes one source file on `127.0.0.1` for the duration of a
`with` block, backed by `SourceAccess.open_range()`.

The URL carries a random token and only listens on the loopback interface.
"""

from __future__ import annotations

import re
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)$")
_DISCONNECTS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


def parse_range(header: str | None, size: int) -> tuple[int, int, bool] | None:
    """`(start, end_inclusive, is_partial)`, or `None` when the range is not
    satisfiable. A malformed header is ignored (whole file), like most servers."""
    if not header:
        return 0, size - 1, False
    match = _RANGE_RE.match(header.strip())
    if not match:
        return 0, size - 1, False
    start_s, end_s = match.groups()
    if start_s == "":
        if end_s == "":
            return 0, size - 1, False
        suffix = int(end_s)
        if suffix == 0:
            return None
        return max(0, size - suffix), size - 1, True
    start = int(start_s)
    end = min(int(end_s), size - 1) if end_s else size - 1
    if start >= size or end < start:
        return None
    return start, end, True


def _make_handler(access, rel_path: str, size: int, token: str):
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002 - BaseHTTPRequestHandler signature
            pass

        def _serve(self, send_body: bool) -> None:
            if self.path.split("?", 1)[0] != f"/{token}":
                self.send_error(404)
                return
            parsed = parse_range(self.headers.get("Range"), size)
            if parsed is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end, partial = parsed
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if not send_body:
                return
            chunks = access.open_range(rel_path, start, end)
            try:
                for chunk in chunks:
                    self.wfile.write(chunk)
            except _DISCONNECTS:
                pass  # the reader got what it needed (ffmpeg closes after a seek)
            except Exception:  # noqa: BLE001 - source read failed mid-body: cut the connection, the reader errors out
                self.close_connection = True
            finally:
                close = getattr(chunks, "close", None)
                if close:
                    close()

        def do_GET(self) -> None:  # noqa: N802
            self._serve(True)

        def do_HEAD(self) -> None:  # noqa: N802
            self._serve(False)

    return _Handler


@contextmanager
def serve(access, rel_path: str) -> Iterator[str]:
    """Yields `http://127.0.0.1:<port>/<token>` serving `rel_path` with `Range`
    support until the block exits. Raises whatever `access.size_of()` raises
    (missing file, unreachable source) before anything is published."""
    size = access.size_of(rel_path)
    token = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(access, rel_path, size, token))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/{token}"
    finally:
        server.shutdown()
        server.server_close()
