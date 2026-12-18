"""`jobs/copy_progress.py` reporter + the `on_copy_progress` hook of the
SMB/WebDAV `local_copy()` downloads."""

from __future__ import annotations

from app.jobs.copy_progress import make_copy_progress_reporter
from app.sources import smb_backend
from app.sources.smb_backend import SMBBackend
from app.sources.webdav_backend import WebDAVBackend

from .test_sources_webdav import _backend as _webdav_backend

MB = 1024 * 1024


def test_reporter_logs_once_per_ten_percent_and_never_hundred():
    lines: list[str] = []
    report = make_copy_progress_reporter(lines.append)
    total = 100 * MB
    for copied in range(4 * MB, total + 1, 4 * MB):
        report(copied, total)
    percents = [int(line.split(": ")[1].split("%")[0]) for line in lines]
    assert percents == [12, 20, 32, 40, 52, 60, 72, 80, 92]
    assert "of 100.0 MB" in lines[0]


def test_reporter_resets_when_download_restarts():
    lines: list[str] = []
    report = make_copy_progress_reporter(lines.append)
    report(60 * MB, 100 * MB)
    count_after_first_pass = len(lines)
    report(10 * MB, 100 * MB)  # retry restarted from zero
    assert len(lines) == count_after_first_pass + 1


def test_reporter_unknown_total_logs_by_bytes():
    lines: list[str] = []
    report = make_copy_progress_reporter(lines.append)
    report(100 * MB, None)
    assert lines == []
    report(300 * MB, None)
    assert len(lines) == 1 and "300.0 MB copied" in lines[0]


def test_smb_local_copy_reports_progress_with_total(fake_smb, monkeypatch):
    monkeypatch.setattr(smb_backend, "_CHUNK_SIZE", 4)
    fake_smb.seed("clips/movie.mp4", b"0123456789")
    backend = SMBBackend("testnas", 445, "testshare", "user", "pass")
    calls: list[tuple[int, int | None]] = []

    with backend.local_copy("clips/movie.mp4", on_copy_progress=lambda c, t: calls.append((c, t))):
        pass
    assert calls == [(4, 10), (8, 10), (10, 10)]


def test_webdav_local_copy_reports_progress(fake_webdav):
    fake_webdav.seed("clips/movie.mp4", b"remote-bytes")
    backend = _webdav_backend(fake_webdav)
    calls: list[tuple[int, int | None]] = []

    with backend.local_copy("clips/movie.mp4", on_copy_progress=lambda c, t: calls.append((c, t))):
        pass
    assert calls and calls[-1][0] == len(b"remote-bytes")
