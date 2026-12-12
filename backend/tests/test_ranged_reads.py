"""Ranged reading of remote sources: the loopback HTTP server
(`app/sources/range_server.py`), `SourceAccess.ranged_input()` and the shared
in-flight dedupe of `media_probe.probe_and_cache()`."""

from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

from app import conversion, media_probe
from app.sources import range_server
from app.sources.access import SourceAccess
from app.sources.local_backend import LocalBackend

from .conftest import make_video

DATA = bytes(range(256)) * 40  # 10240 bytes


class _FakeAccess:
    """Only what the range server needs; records every `open_range()` call."""

    def __init__(self, data: bytes = DATA):
        self.data = data
        self.calls: list[tuple[int, int | None]] = []

    def size_of(self, rel_path: str) -> int:
        if rel_path == "missing":
            raise FileNotFoundError(rel_path)
        return len(self.data)

    def open_range(self, rel_path, start=0, end=None):
        self.calls.append((start, end))
        end = len(self.data) - 1 if end is None else end
        for offset in range(start, end + 1, 1000):
            yield self.data[offset : min(offset + 1000, end + 1)]


def _get(url: str, range_header: str | None = None, method: str = "GET"):
    request = urllib.request.Request(url, method=method)
    if range_header:
        request.add_header("Range", range_header)
    return urllib.request.urlopen(request, timeout=5)


def test_parse_range_cases():
    assert range_server.parse_range(None, 100) == (0, 99, False)
    assert range_server.parse_range("bytes=10-19", 100) == (10, 19, True)
    assert range_server.parse_range("bytes=90-", 100) == (90, 99, True)
    assert range_server.parse_range("bytes=-10", 100) == (90, 99, True)
    assert range_server.parse_range("bytes=0-500", 100) == (0, 99, True)
    assert range_server.parse_range("bytes=100-", 100) is None
    assert range_server.parse_range("bytes=20-10", 100) is None
    assert range_server.parse_range("garbage", 100) == (0, 99, False)


def test_server_serves_only_the_requested_range_under_its_token():
    access = _FakeAccess()
    with range_server.serve(access, "a.wmv") as url:
        assert url.startswith("http://127.0.0.1:")

        whole = _get(url)
        assert whole.status == 200 and whole.read() == DATA
        assert whole.headers["Accept-Ranges"] == "bytes"

        part = _get(url, "bytes=1000-1999")
        assert part.status == 206
        assert part.headers["Content-Range"] == f"bytes 1000-1999/{len(DATA)}"
        assert part.read() == DATA[1000:2000]
        assert access.calls[-1] == (1000, 1999)  # only that range was read from the source

        tail = _get(url, "bytes=-16")
        assert tail.read() == DATA[-16:]

        head = _get(url, method="HEAD")
        assert head.status == 200 and head.headers["Content-Length"] == str(len(DATA)) and head.read() == b""

        with pytest.raises(urllib.error.HTTPError) as unsatisfiable:
            _get(url, f"bytes={len(DATA)}-")
        assert unsatisfiable.value.code == 416

        with pytest.raises(urllib.error.HTTPError) as wrong_token:
            _get(url.rsplit("/", 1)[0] + "/nope")
        assert wrong_token.value.code == 404


def test_server_stops_when_the_block_exits_and_missing_file_raises_before_publishing():
    access = _FakeAccess()
    with range_server.serve(access, "a.wmv") as url:
        pass
    with pytest.raises(OSError):
        _get(url)

    with pytest.raises(FileNotFoundError):
        with range_server.serve(access, "missing"):
            pass


def test_local_source_is_read_in_place(tmp_path):
    (tmp_path / "v.mp4").write_bytes(b"x")
    access = SourceAccess(LocalBackend(tmp_path), "local")
    with access.ranged_input("v.mp4") as source:
        assert isinstance(source, Path) and source == tmp_path / "v.mp4"


def test_remote_source_without_direct_access_gets_an_http_url(tmp_path):

    # A non-local, non-direct protocol (e.g. WebDAV) is served over loopback.
    access = SourceAccess(LocalBackend(tmp_path), "webdav")
    (tmp_path / "v.wmv").write_bytes(DATA)
    with access.ranged_input("v.wmv") as source:
        assert isinstance(source, str) and source.startswith("http://127.0.0.1:")
        assert _get(source, "bytes=0-9").read() == DATA[:10]


def test_ffprobe_reads_a_video_through_the_range_server(tmp_path):
    import shutil

    if shutil.which("ffprobe") is None or shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg/ffprobe not on PATH")
    make_video(tmp_path / "clip.mp4", duration=1.0)
    access = SourceAccess(LocalBackend(tmp_path), "webdav")
    with access.ranged_input("clip.mp4") as source:
        info = conversion.probe_media(source)
    assert info is not None and info["width"] == 160 and info["height"] == 120


# --- media_probe in-flight dedupe -------------------------------------------


@contextmanager
def _noop_ranged(source):
    yield source


def test_concurrent_probes_of_one_file_version_share_a_single_probe(engine, monkeypatch):
    calls = []
    release = threading.Event()

    def slow_probe(path):
        calls.append(path)
        release.wait(timeout=5)
        return {"width": 1, "height": 2, "video_codec_name": "wmv3", "format_name": "asf", "duration": 3.0, "bit_rate": 4}

    class _Access:
        def ranged_input(self, rel):
            return _noop_ranged("http://probe")

    monkeypatch.setattr(conversion, "probe_media", slow_probe)
    results: list = []

    def run():
        results.append(media_probe.probe_and_cache(engine, _Access(), "f1", "a.wmv", "wmv", 10, "t"))

    threads = [threading.Thread(target=run) for _ in range(3)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 5
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)  # let the followers reach the in-flight entry
    release.set()
    for thread in threads:
        thread.join(timeout=5)

    assert len(calls) == 1
    assert len(results) == 3 and all(r and r["video_codec_name"] == "wmv3" for r in results)
    assert media_probe._inflight == {}


def test_probe_falls_back_to_a_full_copy_when_the_ranged_read_cannot_probe(engine, monkeypatch):
    probed = []

    def probe(path):
        probed.append(path)
        return None if isinstance(path, str) else {"width": 5, "height": 6, "video_codec_name": "h264"}

    class _Access:
        def ranged_input(self, rel):
            return _noop_ranged("http://probe")

        def local_copy(self, rel):
            return _noop_ranged(Path("copy.wmv"))

    monkeypatch.setattr(conversion, "probe_media", probe)
    info = media_probe.probe_and_cache(engine, _Access(), "f2", "a.wmv", "wmv", 10, "t")

    assert info["width"] == 5
    assert probed == ["http://probe", Path("copy.wmv")]
