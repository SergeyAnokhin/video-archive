"""Remote encode workers, backend side: the saved list, the HTTP client, the
connection check, and picking a worker for a job item.

A *worker* (`app/remote_worker/`) is a small service on a stronger machine
that can read the same video storage. The backend sends it relative paths and
encode parameters, never file bytes. This module owns:

- the saved list (table `remote_workers`, tokens in `remote_workers.env`);
  deliberately outside every backup table set and outside `secrets.env`, so it
  is never exported, restored, or copied to another machine;
- `WorkerClient`, a thin `httpx` wrapper over the worker's `/v1` API;
- `check_worker()`, the Settings "Check connection" (reachability, token,
  whether its root really is this source's folder);
- `acquire()`, which hands a job item an online worker (or `None`, meaning
  "encode locally"), caching health so an offline laptop costs one short
  timeout per half minute, not one per file.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from dotenv import dotenv_values, set_key, unset_key
from sqlalchemy import text

from app import config

TOKENS_PATH = config.REMOTE_WORKERS_SECRETS_PATH

PROTOCOL_VERSION = 1
HEALTH_TTL_SECONDS = 20.0
OFFLINE_TTL_SECONDS = 30.0
SOURCE_MISMATCH_TTL_SECONDS = 600.0
CONNECT_TIMEOUT_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 10.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- errors ---------------------------------------------------------------


class WorkerError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class WorkerUnreachable(WorkerError):
    """Nothing answered (refused, timed out, DNS) -- as opposed to an answer
    saying no."""

    def __init__(self, message: str):
        super().__init__("unreachable", message)


class InvalidWorker(ValueError):
    pass


# --- tokens ----------------------------------------------------------------


def _token_key(worker_id: str) -> str:
    return f"WORKER_{worker_id.replace('-', '_').upper()}_TOKEN"


def get_token(worker_id: str) -> str | None:
    if not TOKENS_PATH.exists():
        return None
    return dotenv_values(TOKENS_PATH).get(_token_key(worker_id)) or None


def _set_token(worker_id: str, token: str) -> None:
    TOKENS_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_PATH.touch(exist_ok=True)
    set_key(str(TOKENS_PATH), _token_key(worker_id), token, quote_mode="never")


def _delete_token(worker_id: str) -> None:
    if TOKENS_PATH.exists():
        unset_key(str(TOKENS_PATH), _token_key(worker_id))


# --- saved list ------------------------------------------------------------


def normalize_url(url: str) -> str:
    cleaned = (url or "").strip().rstrip("/")
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise InvalidWorker("The address must look like http://192.168.1.50:8765")
    return cleaned


def _public(row) -> dict:
    token = get_token(row.id)
    return {
        "id": row.id,
        "name": row.name,
        "url": row.url,
        "enabled": bool(row.enabled),
        "position": row.position,
        "has_token": bool(token),
        "token_suffix": token[-4:] if token else None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def list_workers(engine) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM remote_workers ORDER BY position, created_at")).all()
    return [_public(row) for row in rows]


def get_worker(engine, worker_id: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM remote_workers WHERE id = :id"), {"id": worker_id}).fetchone()
    return _public(row) if row else None


def create_worker(engine, *, name: str, url: str, token: str, enabled: bool = True) -> dict:
    name = (name or "").strip()
    if not name:
        raise InvalidWorker("Give the worker a name.")
    if not (token or "").strip():
        raise InvalidWorker("The token is required.")
    url = normalize_url(url)
    worker_id = str(uuid.uuid4())
    now = _now()
    with engine.begin() as conn:
        position = conn.execute(text("SELECT COALESCE(MAX(position), -1) + 1 FROM remote_workers")).scalar()
        conn.execute(
            text(
                "INSERT INTO remote_workers (id, name, url, enabled, position, created_at, updated_at) "
                "VALUES (:id, :name, :url, :enabled, :position, :now, :now)"
            ),
            {"id": worker_id, "name": name, "url": url, "enabled": int(enabled), "position": position, "now": now},
        )
    _set_token(worker_id, token.strip())
    return get_worker(engine, worker_id)


def update_worker(
    engine, worker_id: str, *, name: str | None = None, url: str | None = None, token: str | None = None,
    enabled: bool | None = None,
) -> dict | None:
    current = get_worker(engine, worker_id)
    if current is None:
        return None
    new_name = current["name"] if name is None else name.strip()
    if not new_name:
        raise InvalidWorker("Give the worker a name.")
    new_url = current["url"] if url is None else normalize_url(url)
    new_enabled = current["enabled"] if enabled is None else enabled
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE remote_workers SET name = :name, url = :url, enabled = :enabled, updated_at = :now "
                "WHERE id = :id"
            ),
            {"id": worker_id, "name": new_name, "url": new_url, "enabled": int(new_enabled), "now": _now()},
        )
    if token is not None and token.strip():
        _set_token(worker_id, token.strip())
    _forget(worker_id)
    return get_worker(engine, worker_id)


def delete_worker(engine, worker_id: str) -> bool:
    with engine.begin() as conn:
        deleted = conn.execute(text("DELETE FROM remote_workers WHERE id = :id"), {"id": worker_id}).rowcount
    _delete_token(worker_id)
    _forget(worker_id)
    return bool(deleted)


# --- client ----------------------------------------------------------------


class WorkerClient:
    """`client` is injectable for tests (a FastAPI `TestClient` bound to a
    worker app); normally a plain `httpx.Client` on the worker's URL."""

    def __init__(self, url: str, token: str, *, client: httpx.Client | None = None):
        self._token = token
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=url,
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(self, method: str, path: str, *, json=None, params=None, timeout: float | None = None) -> dict:
        extra = {} if timeout is None else {"timeout": timeout}
        try:
            response = self._client.request(
                method, path, json=json, params=params, headers={"Authorization": f"Bearer {self._token}"}, **extra
            )
        except httpx.TimeoutException as exc:
            raise WorkerUnreachable(f"Timed out ({type(exc).__name__}).") from exc
        except httpx.HTTPError as exc:
            raise WorkerUnreachable(f"{type(exc).__name__}: {exc}") from exc
        if response.status_code >= 400:
            code, message = "error", f"HTTP {response.status_code}"
            try:
                detail = response.json().get("detail")
                if isinstance(detail, dict):
                    code, message = detail.get("code", code), detail.get("message", message)
            except ValueError:
                pass
            raise WorkerError(code, message, response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            raise WorkerError("bad_reply", "The address answered, but not with a worker's JSON.") from exc

    def info(self) -> dict:
        data = self._request("GET", "/v1/info")
        if data.get("service") != "video-archive-worker":
            raise WorkerError("not_a_worker", "The address answered, but it is not a Video Archive worker.")
        return data

    def verify(self, rel_path: str, size: int | None) -> dict:
        return self._request("POST", "/v1/verify", json={"rel_path": rel_path, "size": size})

    def submit(self, payload: dict) -> str:
        return self._request("POST", "/v1/tasks", json=payload)["task_id"]

    def poll(self, task_id: str, since: int, wait: float = 0.0) -> dict:
        """`wait`: long poll -- the worker answers as soon as the task ends, or
        after `wait` seconds with whatever is new."""
        return self._request(
            "GET", f"/v1/tasks/{task_id}", params={"since": since, "wait": wait},
            timeout=wait + REQUEST_TIMEOUT_SECONDS,
        )

    def cancel(self, task_id: str) -> None:
        self._request("POST", f"/v1/tasks/{task_id}/cancel")

    def commit(self, task_id: str, target_rel: str) -> None:
        self._request("POST", f"/v1/tasks/{task_id}/commit", json={"target_rel": target_rel})

    def discard(self, task_id: str) -> None:
        self._request("POST", f"/v1/tasks/{task_id}/discard")


# --- connection check (Settings) ---------------------------------------------


def _sample_files(engine, limit: int = 3) -> list[tuple[str, int]]:
    """A few old files of the active source: unlikely to have changed since
    the last scan, so their stored size is a fair fingerprint of the folder."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT f.relative_path, f.size_bytes FROM files f JOIN sources s ON s.id = f.source_id "
                "WHERE s.is_active = 1 AND f.is_video_supported = 1 AND f.size_bytes > 0 "
                "ORDER BY f.modified_at ASC LIMIT :limit"
            ),
            {"limit": limit},
        ).all()
    return [(row.relative_path, row.size_bytes) for row in rows]


def check_root(engine, client: WorkerClient) -> dict:
    """Is the worker's root the same folder tree as the active source?"""
    samples = _sample_files(engine)
    if not samples:
        return {"state": "unchecked", "message": "No scanned videos yet to compare against.", "sample": None}
    exists_but_differs = False
    for rel_path, size in samples:
        try:
            answer = client.verify(rel_path, size)
        except WorkerError as exc:
            return {"state": "error", "message": exc.message, "sample": rel_path}
        if answer.get("size_matches"):
            return {"state": "ok", "message": "Same folder: a sample file was found with the same size.", "sample": rel_path}
        exists_but_differs = exists_but_differs or bool(answer.get("exists"))
    if exists_but_differs:
        return {
            "state": "mismatch",
            "message": "Files with these names exist but their sizes differ: the root points at a different copy.",
            "sample": samples[0][0],
        }
    return {
        "state": "missing",
        "message": f"'{samples[0][0]}' was not found under the worker's root: check --root.",
        "sample": samples[0][0],
    }


def check_connection(engine, url: str, token: str, *, client: httpx.Client | None = None) -> dict:
    """Full diagnostic for the Settings button. Never raises."""
    result: dict = {"state": "error", "message": "", "latency_ms": None, "info": None, "root": None}
    try:
        worker = WorkerClient(normalize_url(url), token, client=client)
    except InvalidWorker as exc:
        result["message"] = str(exc)
        return result
    try:
        started = time.monotonic()
        try:
            info = worker.info()
        except WorkerUnreachable as exc:
            result.update(state="unreachable", message=exc.message)
            return result
        except WorkerError as exc:
            state = {"unauthorized": "unauthorized", "forbidden": "forbidden"}.get(exc.code, "error")
            result.update(state=state, message=exc.message)
            return result
        result["latency_ms"] = round((time.monotonic() - started) * 1000)
        result["info"] = info
        if info.get("protocol") != PROTOCOL_VERSION:
            result.update(
                state="incompatible",
                message=f"The worker speaks protocol {info.get('protocol')}, this backend {PROTOCOL_VERSION}: update both.",
            )
            return result
        problems = []
        if not info.get("root_ok"):
            problems.append("its root folder is not reachable")
        if not info.get("ffmpeg") or not info.get("ffprobe"):
            problems.append("ffmpeg/ffprobe not found on its PATH")
        result["state"] = "online"
        result["message"] = ("Connected, but " + " and ".join(problems) + ".") if problems else "Connected."
        if info.get("root_ok"):
            result["root"] = check_root(engine, worker)
        return result
    finally:
        worker.close()


# --- picking a worker for a job item ----------------------------------------


@dataclass
class _State:
    online_until: float = 0.0
    offline_until: float = 0.0
    last_problem: str = ""
    in_flight: int = 0
    max_tasks: int = 1
    unusable_for_source: dict[str, float] = field(default_factory=dict)


_lock = threading.Lock()
_states: dict[str, _State] = {}


def _state(worker_id: str) -> _State:
    return _states.setdefault(worker_id, _State())


def _forget(worker_id: str) -> None:
    with _lock:
        _states.pop(worker_id, None)


def forget_health(worker_id: str) -> None:
    """Drop the cached online/offline verdict so the next job item re-checks."""
    with _lock:
        state = _states.get(worker_id)
        if state:
            state.online_until = 0.0
            state.offline_until = 0.0


def reset_runtime_state() -> None:
    """Test-only."""
    with _lock:
        _states.clear()


@dataclass
class Lease:
    """A worker reserved for one job item; `release()` when done."""

    worker: dict
    client: WorkerClient
    _released: bool = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        with _lock:
            state = _states.get(self.worker["id"])
            if state:
                state.in_flight = max(0, state.in_flight - 1)
        self.client.close()


def _probe(worker: dict, token: str, client_factory) -> tuple[bool, str, dict | None]:
    client = (client_factory or _default_client_factory)(worker["url"], token)
    try:
        info = client.info()
    except WorkerError as exc:
        return False, exc.message, None
    finally:
        client.close()
    if info.get("protocol") != PROTOCOL_VERSION:
        return False, f"protocol {info.get('protocol')} (backend speaks {PROTOCOL_VERSION})", None
    if not info.get("root_ok"):
        return False, "its root folder is not reachable", None
    if not info.get("ffmpeg") or not info.get("ffprobe"):
        return False, "ffmpeg/ffprobe not found on its PATH", None
    return True, "", info


def _default_client_factory(url: str, token: str) -> WorkerClient:
    return WorkerClient(url, token)


def _is_online(worker: dict, client_factory=None) -> tuple[bool, str]:
    now = time.monotonic()
    with _lock:
        state = _state(worker["id"])
        if now < state.online_until:
            return True, ""
        if now < state.offline_until:
            return False, state.last_problem
    token = get_token(worker["id"])
    if not token:
        ok, problem, info = False, "no token saved", None
    else:
        ok, problem, info = _probe(worker, token, client_factory)
    with _lock:
        state = _state(worker["id"])
        if ok:
            state.online_until = time.monotonic() + HEALTH_TTL_SECONDS
            state.offline_until = 0.0
            state.max_tasks = max(1, int(info.get("max_tasks") or 1))
        else:
            state.offline_until = time.monotonic() + OFFLINE_TTL_SECONDS
            state.online_until = 0.0
            state.last_problem = problem
    return ok, problem


def mark_offline(worker_id: str, problem: str) -> None:
    """A task lost its worker mid-run: stop offering it for a while."""
    with _lock:
        state = _state(worker_id)
        state.online_until = 0.0
        state.offline_until = time.monotonic() + OFFLINE_TTL_SECONDS
        state.last_problem = problem


def mark_source_unusable(worker_id: str, source_id: str, seconds: float = SOURCE_MISMATCH_TTL_SECONDS) -> None:
    """The worker's root turned out not to be this source's folder."""
    with _lock:
        _state(worker_id).unusable_for_source[source_id] = time.monotonic() + seconds


def acquire(engine, source_id: str | None = None, *, client_factory=None) -> tuple[Lease | None, list[str]]:
    """The least-busy online worker enabled for use, reserved for one item,
    plus a note per worker that could not be used (for the job log)."""
    problems: list[str] = []
    candidates: list[tuple[float, int, dict]] = []
    for position, worker in enumerate(list_workers(engine)):
        if not worker["enabled"]:
            continue
        with _lock:
            blocked = source_id is not None and time.monotonic() < _state(worker["id"]).unusable_for_source.get(source_id, 0.0)
        if blocked:
            problems.append(f"{worker['name']}: its root is not this source's folder")
            continue
        online, problem = _is_online(worker, client_factory)
        if not online:
            problems.append(f"{worker['name']}: {problem or 'offline'}")
            continue
        with _lock:
            state = _state(worker["id"])
            load = state.in_flight / max(1, state.max_tasks)
        candidates.append((load, position, worker))
    if not candidates:
        return None, problems
    _, _, worker = min(candidates, key=lambda item: (item[0], item[1]))
    with _lock:
        _state(worker["id"]).in_flight += 1
    factory = client_factory or _default_client_factory
    return Lease(worker=worker, client=factory(worker["url"], get_token(worker["id"]) or "")), problems


def describe_for_log(engine) -> str | None:
    """One line for the start of a job: which workers are configured and
    whether each is usable right now; `None` when none are enabled."""
    parts = []
    for worker in list_workers(engine):
        if not worker["enabled"]:
            continue
        online, problem = _is_online(worker)
        parts.append(f"{worker['name']} ({worker['url']}) {'online' if online else 'offline: ' + (problem or 'no answer')}")
    return "; ".join(parts) if parts else None
