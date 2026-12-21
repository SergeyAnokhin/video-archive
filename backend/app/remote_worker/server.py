"""The worker's HTTP API (`/v1/...`), built by `create_app(config)`.

Every request passes two gates before reaching a route: the caller's address
must be allowed (`security.is_allowed_address`) and the `Authorization:
Bearer <token>` header must match. Endpoints:

| Route | Purpose |
| --- | --- |
| `GET  /v1/info` | identity, root/ffmpeg/hardware status, load |
| `POST /v1/verify` | does `rel_path` exist under the root with this size? (mapping check) |
| `POST /v1/tasks` | start an encode (`kind="encode"`) or a metadata remux (`kind="remux"`) of `source_rel` into a hidden temp file |
| `GET  /v1/tasks/{id}?since=N&wait=S` | state, percent, new log lines, result; `wait` holds the answer until the task ends or S seconds pass |
| `POST /v1/tasks/{id}/cancel` | stop it |
| `POST /v1/tasks/{id}/commit` | atomically rename the finished temp onto `target_rel` |
| `POST /v1/tasks/{id}/discard` | delete the finished temp |
"""

from __future__ import annotations

import logging
import os
import platform
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import conversion, hardware_accel, hardware_decode
from app.config import APP_VERSION
from app.remote_worker import PROTOCOL_VERSION, SERVICE_NAME
from app.remote_worker.encoder import EncodeJob
from app.remote_worker.paths import PathRejected, require_temp_output_name, resolve_under_root
from app.remote_worker.security import Network, is_allowed_address, token_matches
from app.remote_worker.tasks import TaskManager, TaskNotFound, TaskStateError

logger = logging.getLogger("video_archive.worker")

TASK_KINDS = ("encode", "remux")


@dataclass
class WorkerConfig:
    root: Path
    token: str
    name: str = "worker"
    max_tasks: int = 2
    # None = loopback + private ranges only; a list = exactly those networks.
    allow_networks: list[Network] | None = None
    # `--allow-from any`: no address check, the token alone guards the API.
    allow_any_address: bool = False
    extra: dict = field(default_factory=dict)


class EncodeParams(BaseModel):
    video_codec: str
    container: str
    crf: int
    drop_audio: bool
    max_dimension: int | None = None
    extra_encoder_args: list[str] | None = None
    hardware_accel: str = "off"
    preset: str | None = "medium"


class RemuxContext(BaseModel):
    marker_text: str
    tags_value: str | None = None


class MarkerContext(BaseModel):
    profile_name: str
    tags_value: str | None = None


class TaskRequest(BaseModel):
    kind: str = "encode"
    source_rel: str
    source_size: int | None = None
    output_rel: str
    params: EncodeParams | None = None  # required for kind "encode"
    remux: RemuxContext | None = None  # required for kind "remux"
    clip: tuple[float, float] | None = None
    min_size_reduction_percent: float | None = None
    marker: MarkerContext | None = None
    timeout_seconds: int = Field(default=3600, ge=10, le=86400)
    skip_if_marked: bool = False
    # Cancel the task when the backend has not asked about it for this long.
    idle_timeout_seconds: int | None = Field(default=None, ge=30, le=3600)


class VerifyRequest(BaseModel):
    rel_path: str
    size: int | None = None


class CommitRequest(BaseModel):
    target_rel: str


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message}})


def create_app(config: WorkerConfig) -> FastAPI:
    manager = TaskManager(max_tasks=config.max_tasks)
    hardware_ready = threading.Event()

    def probe_hardware() -> None:
        try:
            hardware_accel.check_hardware_accel()
            hardware_decode.check_hardware_decode()
        finally:
            hardware_ready.set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        manager.start_reaper()
        threading.Thread(target=probe_hardware, name="hw-probe", daemon=True).start()
        yield
        manager.shutdown()

    app = FastAPI(title="Video Archive worker", lifespan=lifespan)
    app.state.manager = manager
    app.state.config = config

    @app.middleware("http")
    async def guard(request: Request, call_next):
        client_host = request.client.host if request.client else None
        if not config.allow_any_address and not is_allowed_address(client_host, config.allow_networks):
            logger.warning(
                "Rejected %s from %s: address not allowed (start the worker with --allow-from %s to accept it)",
                request.url.path, client_host, client_host,
            )
            return _error(403, "forbidden", f"Address {client_host} is not allowed to use this worker.")
        if not token_matches(config.token, request.headers.get("authorization")):
            logger.warning("Rejected %s from %s: wrong or missing token", request.url.path, client_host)
            return _error(401, "unauthorized", "Wrong or missing token.")
        return await call_next(request)

    def resolve(rel_path: str) -> Path:
        return resolve_under_root(config.root, rel_path)

    @app.get("/v1/info")
    def info():
        root_ok = config.root.is_dir()
        encode = hardware_accel.check_hardware_accel() if hardware_ready.is_set() else None
        decode = hardware_decode.check_hardware_decode() if hardware_ready.is_set() else None
        return {
            "service": SERVICE_NAME,
            "protocol": PROTOCOL_VERSION,
            "version": APP_VERSION,
            "name": config.name,
            "platform": platform.system(),
            "cpu_count": os.cpu_count(),
            "root": str(config.root),
            "root_ok": root_ok,
            "ffmpeg": conversion.ffmpeg_path() is not None,
            "ffprobe": conversion.ffprobe_path() is not None,
            "hardware_accel": {"qsv": encode.qsv, "vaapi": encode.vaapi} if encode else None,
            "hardware_decode": {"qsv": decode.qsv, "vaapi": decode.vaapi} if decode else None,
            "max_tasks": config.max_tasks,
            "task_kinds": list(TASK_KINDS),
            **manager.counts(),
        }

    @app.post("/v1/verify")
    def verify(body: VerifyRequest):
        try:
            path = resolve(body.rel_path)
        except PathRejected as exc:
            return _error(400, "bad_path", str(exc))
        try:
            size = path.stat().st_size if path.is_file() else None
        except OSError:
            size = None
        return {
            "exists": size is not None,
            "size": size,
            "size_matches": size is not None and (body.size is None or body.size == size),
        }

    @app.post("/v1/tasks")
    def create_task(body: TaskRequest):
        if body.kind not in TASK_KINDS:
            return _error(400, "unsupported_kind", f"Unknown task kind '{body.kind}'.")
        if body.kind == "encode" and body.params is None:
            return _error(400, "bad_request", "An encode task needs 'params'.")
        if body.kind == "remux" and body.remux is None:
            return _error(400, "bad_request", "A remux task needs 'remux'.")
        if not config.root.is_dir():
            return _error(409, "root_unavailable", f"The worker's root folder is not reachable: {config.root}")
        if conversion.ffmpeg_path() is None or conversion.ffprobe_path() is None:
            return _error(409, "no_ffmpeg", "ffmpeg/ffprobe are not installed on the worker machine.")
        try:
            source = resolve(body.source_rel)
            require_temp_output_name(body.output_rel)
            output = resolve(body.output_rel)
        except PathRejected as exc:
            return _error(400, "bad_path", str(exc))
        task = manager.submit(
            EncodeJob(
                source=source,
                output=output,
                params=body.params.model_dump() if body.params else {},
                kind=body.kind,
                remux=body.remux.model_dump() if body.remux else None,
                expected_source_size=body.source_size,
                clip=body.clip,
                min_size_reduction_percent=body.min_size_reduction_percent,
                marker=body.marker.model_dump() if body.marker else None,
                timeout_seconds=body.timeout_seconds,
                skip_if_marked=body.skip_if_marked,
            ),
            idle_timeout_seconds=body.idle_timeout_seconds,
        )
        return {"task_id": task.id}

    @app.get("/v1/tasks/{task_id}")
    def get_task(task_id: str, since: int = 0, wait: float = Query(default=0, ge=0, le=120)):
        try:
            return manager.snapshot(task_id, max(0, since), wait)
        except TaskNotFound:
            return _error(404, "unknown_task", "No such task (the worker may have restarted).")

    @app.post("/v1/tasks/{task_id}/cancel")
    def cancel_task(task_id: str):
        try:
            return {"state": manager.cancel(task_id)}
        except TaskNotFound:
            return _error(404, "unknown_task", "No such task.")

    @app.post("/v1/tasks/{task_id}/commit")
    def commit_task(task_id: str, body: CommitRequest):
        try:
            target = resolve(body.target_rel)
            manager.commit(task_id, target)
        except PathRejected as exc:
            return _error(400, "bad_path", str(exc))
        except TaskNotFound:
            return _error(404, "unknown_task", "No such task.")
        except TaskStateError as exc:
            return _error(409, "bad_state", str(exc))
        except OSError as exc:
            return _error(500, "commit_failed", f"Could not move the output into place: {exc}")
        return {"state": "committed"}

    @app.post("/v1/tasks/{task_id}/discard")
    def discard_task(task_id: str):
        try:
            manager.discard(task_id)
        except TaskNotFound:
            return {"state": "unknown"}
        return {"state": "discarded"}

    return app
