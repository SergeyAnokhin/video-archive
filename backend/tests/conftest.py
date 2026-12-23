"""Shared fixtures: every test gets its own temp SQLite db and never touches
the developer's real `backend/video_archive.db` (which may have a real
worker/dev-server attached to it).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path, PurePosixPath

import httpx
import pytest
from sqlalchemy import text

import app.db as db_module
import app.secrets_store as secrets_store_module


@pytest.fixture(autouse=True)
def isolated_secrets_file(tmp_path, monkeypatch):
    """Every test gets its own secrets file, never the developer's real
    `backend/secrets.env` (Stage 6 tagging/provider tests write API keys)."""
    monkeypatch.setattr(secrets_store_module, "SECRETS_PATH", tmp_path / "secrets.env")


@pytest.fixture(autouse=True)
def isolated_remote_workers(tmp_path, monkeypatch):
    """Own worker-token file and a clean dispatcher cache per test, never the
    developer's real `backend/remote_workers.env`."""
    import app.remote_workers as remote_workers_module

    monkeypatch.setattr(remote_workers_module, "TOKENS_PATH", tmp_path / "remote_workers.env")
    remote_workers_module.reset_runtime_state()


@pytest.fixture(autouse=True)
def isolated_machine_id(tmp_path, monkeypatch):
    """Every test gets its own machine id file, never the developer's real one."""
    import app.machine_id as machine_id_module

    monkeypatch.setattr(machine_id_module, "MACHINE_ID_PATH", tmp_path / "machine_id")


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DATABASE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_engine", None)
    db_module.init_db()
    return db_module.get_engine()


@pytest.fixture()
def source(engine, tmp_path):
    """An active `local` source row pointing at an empty temp directory."""
    source_root = tmp_path / "source"
    source_root.mkdir()
    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, root_path, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test', 'local', :root, 1, :now, :now)"
            ),
            {"id": source_id, "root": str(source_root), "now": now},
        )
    return {"id": source_id, "root": source_root}


def make_files(root: Path, count: int, subdir: str = "clips") -> None:
    folder = root / subdir
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (folder / f"clip_{i:04d}.mp4").write_bytes(b"0")


class FakeSMBFS:
    """In-memory fake of the tiny slice of the `smbclient` module API used by
    `app/sources/smb_backend.py`, so SMB-source tests exercise the real
    `SMBBackend` code (UNC path building, retry-on-error, upload/download
    plumbing) without a real network/SMB server (none is available in this
    environment). Keyed by host/share so `SMBBackend._unc()`'s output round-trips
    back to a relative posix path via `_to_rel()`.
    """

    def __init__(self, host: str, share: str):
        self.host = host
        self.share = share
        self.prefix = f"\\\\{host}\\{share}"
        self.files: dict[str, tuple[bytes, float]] = {}
        self.dirs: set[str] = set()
        self.fail_next: list[Exception] = []

    def _to_rel(self, unc_path: str) -> str:
        assert unc_path.startswith(self.prefix), f"{unc_path} not under {self.prefix}"
        return unc_path[len(self.prefix):].strip("\\").replace("\\", "/")

    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    def seed(self, rel_path: str, content: bytes) -> None:
        self.files[rel_path] = (content, datetime.now(timezone.utc).timestamp())

    def read(self, rel_path: str) -> bytes:
        return self.files[rel_path][0]

    def exists(self, rel_path: str) -> bool:
        if rel_path == "":
            return True
        return (
            rel_path in self.files
            or rel_path in self.dirs
            or any(k.startswith(rel_path + "/") for k in self.files)
        )

    # -- smbclient-shaped API -------------------------------------------------

    def register_session(self, *a, **k) -> None:
        self._maybe_fail()

    def reset_connection_cache(self, *a, **k) -> None:
        pass

    def scandir(self, unc_path: str, **kwargs):
        self._maybe_fail()
        rel_dir = self._to_rel(unc_path)
        prefix = f"{rel_dir}/" if rel_dir else ""
        seen_dirs: set[str] = set()
        entries = []
        for key in list(self.files):
            if not key.startswith(prefix):
                continue
            remainder = key[len(prefix):]
            if "/" in remainder:
                child_dir = remainder.split("/", 1)[0]
                if child_dir not in seen_dirs:
                    seen_dirs.add(child_dir)
                    entries.append(_FakeEntry(child_dir, True, None))
            else:
                content, mtime = self.files[key]
                entries.append(_FakeEntry(remainder, False, _FakeStat(len(content), mtime)))
        return entries

    def stat(self, unc_path: str, **kwargs):
        self._maybe_fail()
        rel_path = self._to_rel(unc_path)
        if rel_path not in self.files:
            raise FileNotFoundError(2, "No such file or directory", unc_path)
        content, mtime = self.files[rel_path]
        return _FakeStat(len(content), mtime)

    def open_file(self, unc_path: str, mode: str = "r", **kwargs):
        self._maybe_fail()
        rel_path = self._to_rel(unc_path)
        if "w" in mode:
            # Mirrors real SMB: opening a file for write does not create
            # missing parent directories (unlike a local filesystem move).
            parent = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
            if not self.exists(parent):
                raise OSError(2, "No such file or directory", unc_path)
        return _FakeSMBFile(self, rel_path, mode)

    def rename(self, src_unc: str, dst_unc: str, **kwargs) -> None:
        self._maybe_fail()
        src_rel, dst_rel = self._to_rel(src_unc), self._to_rel(dst_unc)
        self.files[dst_rel] = self.files.pop(src_rel)

    def utime(self, unc_path: str, times=None, **kwargs) -> None:
        self._maybe_fail()
        rel_path = self._to_rel(unc_path)
        self.files[rel_path] = (self.files[rel_path][0], times[1])

    def remove(self, unc_path: str, **kwargs) -> None:
        self._maybe_fail()
        del self.files[self._to_rel(unc_path)]

    def mkdir(self, unc_path: str, **kwargs) -> None:
        self._maybe_fail()
        self.dirs.add(self._to_rel(unc_path))

    def makedirs(self, unc_path: str, exist_ok: bool = False, **kwargs) -> None:
        self._maybe_fail()
        rel_path = self._to_rel(unc_path)
        if not exist_ok and self.exists(rel_path):
            raise OSError(17, "File exists", unc_path)
        parts = rel_path.split("/")
        for i in range(len(parts)):
            self.dirs.add("/".join(parts[: i + 1]))

    def rmdir(self, unc_path: str, **kwargs) -> None:
        self._maybe_fail()
        self.dirs.discard(self._to_rel(unc_path))

    def path_exists(self, unc_path: str, **kwargs) -> bool:
        return self.exists(self._to_rel(unc_path))

    def path_isdir(self, unc_path: str, **kwargs) -> bool:
        rel_path = self._to_rel(unc_path)
        return rel_path == "" or (rel_path not in self.files and self.exists(rel_path))


@dataclass(frozen=True)
class _FakeStat:
    st_size: int
    st_mtime: float


class _FakeEntry:
    def __init__(self, name: str, is_directory: bool, stat_result):
        self.name = name
        self._is_dir = is_directory
        self._stat = stat_result

    def is_dir(self) -> bool:
        return self._is_dir

    def stat(self):
        return self._stat


class _FakeSMBFile:
    def __init__(self, fs: FakeSMBFS, rel_path: str, mode: str):
        self._fs = fs
        self._rel_path = rel_path
        self._writing = "w" in mode
        if not self._writing and rel_path not in fs.files:
            raise FileNotFoundError(2, "No such file or directory", rel_path)
        content = b"" if self._writing else fs.files[rel_path][0]
        import io

        self._buf = io.BytesIO(content)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def write(self, data: bytes) -> int:
        return self._buf.write(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._buf.seek(offset, whence)

    def close(self) -> None:
        if self._writing:
            self._fs.files[self._rel_path] = (self._buf.getvalue(), datetime.now(timezone.utc).timestamp())
        self._buf.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()


@pytest.fixture()
def fake_smb(monkeypatch):
    """Patches `smbclient`'s module-level functions with an in-memory fake so
    `app.sources.smb_backend.SMBBackend` can be exercised without a real SMB
    server. Returns the `FakeSMBFS` instance for seeding/assertions."""
    import smbclient
    import smbclient.path

    from app.sources import smb_backend

    smb_backend._registered_sessions.clear()
    fs = FakeSMBFS(host="testnas", share="testshare")
    monkeypatch.setattr(smbclient, "register_session", fs.register_session)
    monkeypatch.setattr(smbclient, "reset_connection_cache", fs.reset_connection_cache)
    monkeypatch.setattr(smbclient, "scandir", fs.scandir)
    monkeypatch.setattr(smbclient, "stat", fs.stat)
    monkeypatch.setattr(smbclient, "open_file", fs.open_file)
    monkeypatch.setattr(smbclient, "rename", fs.rename)
    monkeypatch.setattr(smbclient, "utime", fs.utime)
    monkeypatch.setattr(smbclient, "remove", fs.remove)
    monkeypatch.setattr(smbclient, "mkdir", fs.mkdir)
    monkeypatch.setattr(smbclient, "makedirs", fs.makedirs)
    monkeypatch.setattr(smbclient, "rmdir", fs.rmdir)
    monkeypatch.setattr(smbclient.path, "exists", fs.path_exists)
    monkeypatch.setattr(smbclient.path, "isdir", fs.path_isdir)
    return fs


@pytest.fixture()
def smb_source(engine, fake_smb):
    """An active `smb` source row pointing at the `fake_smb` fake share."""
    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, host, port, root_path, "
                "username_ref, secret_ref, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test SMB', 'smb', :host, 445, :root, 'SOURCE_USERNAME', 'SOURCE_PASSWORD', "
                "1, :now, :now)"
            ),
            {"id": source_id, "host": fake_smb.host, "root": fake_smb.share, "now": now},
        )
    return {"id": source_id, "fs": fake_smb}


class FakeWebDAVFS:
    """In-memory fake WebDAV server: an `httpx.MockTransport` handler that
    understands `PROPFIND`/`GET` (with `Range`)/`PUT`/`DELETE`/`MKCOL`/`MOVE`
    against the same kind of files/dirs dict `FakeSMBFS` uses, so
    `app.sources.webdav_backend.WebDAVBackend`'s real PROPFIND-XML
    building/parsing and Range-header logic gets exercised without a real
    WebDAV server (none is available in this environment, same constraint as
    SMB's `FakeSMBFS` -- see `docs/development.md`)."""

    def __init__(self, base_url: str = "https://testnas"):
        self.base_url = base_url.rstrip("/")
        self.files: dict[str, tuple[bytes, float]] = {}
        self.dirs: set[str] = set()
        self.fail_next: list[Exception] = []

    def _maybe_fail(self, request: httpx.Request) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    def seed(self, rel_path: str, content: bytes) -> None:
        self.files[rel_path] = (content, datetime.now(timezone.utc).timestamp())

    def read(self, rel_path: str) -> bytes:
        return self.files[rel_path][0]

    def exists(self, rel_path: str) -> bool:
        if rel_path == "":
            return True
        return (
            rel_path in self.files
            or rel_path in self.dirs
            or any(k.startswith(rel_path + "/") for k in self.files)
        )

    def is_dir(self, rel_path: str) -> bool:
        return rel_path == "" or (rel_path not in self.files and self.exists(rel_path))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self._maybe_fail(request)
        request.read()  # buffer the (possibly streamed) request body into `.content`
        rel_path = request.url.path.strip("/")
        method = request.method

        if method == "PROPFIND":
            return self._propfind(request, rel_path)
        if method == "GET":
            return self._get(request, rel_path)
        if method == "PUT":
            # Like Nextcloud/ownCloud: a client may state the file's own date.
            mtime = float(request.headers.get("X-OC-Mtime") or datetime.now(timezone.utc).timestamp())
            self.files[rel_path] = (request.content, mtime)
            return httpx.Response(201, request=request)
        if method == "MKCOL":
            parent = str(PurePosixPath(rel_path).parent)
            if parent not in ("", ".") and not self.exists(parent):
                return httpx.Response(409, request=request)
            if rel_path in self.dirs:
                return httpx.Response(405, request=request)
            self.dirs.add(rel_path)
            return httpx.Response(201, request=request)
        if method == "DELETE":
            if rel_path in self.files:
                del self.files[rel_path]
            else:
                self.dirs.discard(rel_path)
            return httpx.Response(204, request=request)
        if method == "MOVE":
            dest_rel = httpx.URL(request.headers.get("Destination", "")).path.strip("/")
            if rel_path in self.files:
                self.files[dest_rel] = self.files.pop(rel_path)
            else:
                self.dirs.discard(rel_path)
                self.dirs.add(dest_rel)
            return httpx.Response(201, request=request)
        return httpx.Response(405, request=request)

    def _propfind(self, request: httpx.Request, rel_path: str) -> httpx.Response:
        if not self.exists(rel_path):
            return httpx.Response(404, request=request)
        responses = [self._response_xml(rel_path)]
        if request.headers.get("Depth") == "1" and self.is_dir(rel_path):
            prefix = f"{rel_path}/" if rel_path else ""
            seen: set[str] = set()
            for key in list(self.files) + list(self.dirs):
                if key == rel_path or not key.startswith(prefix):
                    continue
                child = key[len(prefix):].split("/", 1)[0]
                if child and child not in seen:
                    seen.add(child)
                    responses.append(self._response_xml(f"{prefix}{child}"))
        body = (
            '<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">'
            + "".join(responses)
            + "</D:multistatus>"
        )
        return httpx.Response(
            207, request=request, content=body.encode("utf-8"), headers={"Content-Type": "application/xml"}
        )

    def _response_xml(self, rel_path: str) -> str:
        href = f"/{rel_path}" if rel_path else "/"
        if self.is_dir(rel_path):
            return (
                f"<D:response><D:href>{href}/</D:href><D:propstat><D:prop>"
                "<D:resourcetype><D:collection/></D:resourcetype></D:prop>"
                "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
            )
        content, mtime = self.files[rel_path]
        last_modified = format_datetime(datetime.fromtimestamp(mtime, tz=timezone.utc), usegmt=True)
        return (
            f"<D:response><D:href>{href}</D:href><D:propstat><D:prop>"
            "<D:resourcetype/>"
            f"<D:getcontentlength>{len(content)}</D:getcontentlength>"
            f"<D:getlastmodified>{last_modified}</D:getlastmodified>"
            "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
        )

    def _get(self, request: httpx.Request, rel_path: str) -> httpx.Response:
        if rel_path not in self.files:
            return httpx.Response(404, request=request)
        content, _ = self.files[rel_path]
        range_header = request.headers.get("Range")
        if range_header:
            start_s, _, end_s = range_header.replace("bytes=", "").partition("-")
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else len(content) - 1
            chunk = content[start : end + 1]
            return httpx.Response(
                206,
                request=request,
                content=chunk,
                headers={"Content-Range": f"bytes {start}-{end}/{len(content)}"},
            )
        return httpx.Response(200, request=request, content=content)


@pytest.fixture()
def fake_webdav(monkeypatch):
    """Redirects every `httpx.Client` constructed anywhere in the process
    (in particular by `WebDAVBackend`, which doesn't pass an explicit
    `transport` when built via `get_source_access()`) to an in-memory
    `FakeWebDAVFS` instead of the real network -- the `httpx.Client` analogue
    of `fake_smb`'s monkeypatching of `smbclient`'s module functions."""
    fs = FakeWebDAVFS()
    real_client = httpx.Client

    def _client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fs.handle)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _client_factory)
    return fs


@pytest.fixture()
def webdav_source(engine, fake_webdav):
    """An active `webdav` source row pointing at the `fake_webdav` fake server."""
    source_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, protocol, host, port, root_path, "
                "username_ref, secret_ref, verify_ssl, is_active, created_at, updated_at) "
                "VALUES (:id, 'Test WebDAV', 'webdav', :host, NULL, '', "
                "'SOURCE_USERNAME', 'SOURCE_PASSWORD', 1, 1, :now, :now)"
            ),
            {"id": source_id, "host": fake_webdav.base_url, "now": now},
        )
    return {"id": source_id, "fs": fake_webdav}


def make_video(path: Path, *, size: str = "160x120", duration: float = 0.5) -> None:
    """Encode a tiny real video with ffmpeg (h264/mp4-ish by default) so
    conversion tests exercise real ffmpeg/ffprobe instead of fixture bytes."""
    import subprocess

    path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"testsrc=duration={duration}:size={size}:rate=5",
            "-pix_fmt", "yuv420p",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Failed to generate test video: {result.stderr[-500:]}")


def make_10bit_video(path: Path, *, duration: float = 1.0) -> None:
    """A 10-bit HEVC (Main 10) video, what phones and cameras record as HDR."""
    import subprocess

    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=duration={duration}:size=640x360:rate=25",
            "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-crf", "5",
            "-x265-params", "log-level=error", str(path),
        ],
        check=True, timeout=30,
    )


SHOT_AT = "2019-07-14T10:20:30.000000Z"
SHOT_AT_TIMESTAMP = 1563099630.0


def make_dated_video(path: Path, *, duration: float = 1.0) -> None:
    """A video shot in 2019: `creation_time` in the container, matching mtime."""
    import os
    import subprocess

    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=320x240:rate=5",
            "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-crf", "5", "-metadata", f"creation_time={SHOT_AT}", str(path),
        ],
        check=True, timeout=30,
    )
    os.utime(path, (SHOT_AT_TIMESTAMP, SHOT_AT_TIMESTAMP))


def make_truncated_video(path: Path) -> None:
    """A 12 s video of which only the first half was copied: the header (at the
    front) still promises 12 s, and ffmpeg encodes what is there without an error."""
    import subprocess

    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=12:size=320x240:rate=5",
            "-pix_fmt", "yuv420p", "-g", "5", "-movflags", "+faststart", str(path),
        ],
        check=True, timeout=30,
    )
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])


def make_image(path: Path, *, size: tuple[int, int] = (160, 120), color: tuple[int, int, int] = (0, 0, 0)) -> None:
    """Writes a real, decodable JPEG/PNG (PIL, already a dependency) so
    standalone-image tests don't need ffmpeg."""
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
