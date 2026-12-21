"""`python -m app.remote_worker` -- starts the worker (`npm run worker`).

Settings come from, in order of priority: command-line flags, `VA_WORKER_*`
environment variables, and the git-ignored `worker.env` next to the backend's
other state. Flags given on a run are written back to `worker.env`, so the
first start is `npm run worker -- --root "Z:\\VideoArchive"` and every later
one just `npm run worker`. A token is generated and saved on first start.
"""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import socket
import sys
from pathlib import Path

from dotenv import dotenv_values, set_key

from app.config import STATE_DIR
from app.remote_worker.security import parse_networks
from app.remote_worker.server import WorkerConfig, create_app

ENV_PATH = STATE_DIR / "worker.env"
DEFAULT_PORT = 8765


def _load_saved() -> dict[str, str]:
    return {key: value for key, value in dotenv_values(ENV_PATH).items() if value} if ENV_PATH.exists() else {}


def _save(key: str, value: str) -> None:
    ENV_PATH.touch(exist_ok=True)
    set_key(str(ENV_PATH), key, value, quote_mode="never")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="npm run worker --", description="Video Archive remote encode worker")
    parser.add_argument("--root", help="folder on THIS machine that is the video source's root (e.g. Z:\\Video or \\\\nas\\video)")
    parser.add_argument("--token", help="shared secret the backend must send (generated and saved when omitted)")
    parser.add_argument("--port", type=int, help=f"listen port (default {DEFAULT_PORT})")
    parser.add_argument("--host", help="listen address (default 0.0.0.0)")
    parser.add_argument("--name", help="display name (default: this machine's name)")
    parser.add_argument("--max-tasks", type=int, help="encodes running at once (default 2)")
    parser.add_argument(
        "--allow-from",
        help="comma-separated IPs/CIDRs allowed to call the worker, or 'any' "
        "(default: loopback and private networks only)",
    )
    return parser


def _pick(args_value, key: str, saved: dict[str, str], default=None):
    """flag > environment > worker.env > default."""
    if args_value is not None:
        return args_value, True
    env_value = os.environ.get(key)
    if env_value:
        return env_value, False
    if saved.get(key):
        return saved[key], False
    return default, False


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    saved = _load_saved()

    values: dict[str, tuple[object, bool]] = {
        "VA_WORKER_ROOT": _pick(args.root, "VA_WORKER_ROOT", saved),
        "VA_WORKER_TOKEN": _pick(args.token, "VA_WORKER_TOKEN", saved),
        "VA_WORKER_PORT": _pick(args.port, "VA_WORKER_PORT", saved, DEFAULT_PORT),
        "VA_WORKER_HOST": _pick(args.host, "VA_WORKER_HOST", saved, "0.0.0.0"),
        "VA_WORKER_NAME": _pick(args.name, "VA_WORKER_NAME", saved, socket.gethostname()),
        "VA_WORKER_MAX_TASKS": _pick(args.max_tasks, "VA_WORKER_MAX_TASKS", saved, 2),
        "VA_WORKER_ALLOW_FROM": _pick(args.allow_from, "VA_WORKER_ALLOW_FROM", saved, ""),
    }
    root_value = values["VA_WORKER_ROOT"][0]
    if not root_value:
        print(
            "No root folder configured. Start with the folder that is the video source's root on this machine:\n"
            '  npm run worker -- --root "Z:\\VideoArchive"\n'
            "(it is remembered in worker.env, so later starts need no flags)",
            file=sys.stderr,
        )
        return 2

    token = str(values["VA_WORKER_TOKEN"][0] or "")
    new_token = False
    if not token:
        token = secrets.token_urlsafe(24)
        values["VA_WORKER_TOKEN"] = (token, True)
        new_token = True

    for key, (value, from_flag) in values.items():
        if from_flag:
            _save(key, str(value))

    allow_raw = str(values["VA_WORKER_ALLOW_FROM"][0] or "").strip()
    allow_any = allow_raw.lower() == "any"
    try:
        networks = None if allow_any or not allow_raw else parse_networks(allow_raw.split(","))
    except ValueError as exc:
        print(f"Bad --allow-from value: {exc}", file=sys.stderr)
        return 2

    config = WorkerConfig(
        root=Path(str(root_value)),
        token=token,
        name=str(values["VA_WORKER_NAME"][0]),
        max_tasks=max(1, int(values["VA_WORKER_MAX_TASKS"][0])),
        allow_networks=networks,
        allow_any_address=allow_any,
    )
    host = str(values["VA_WORKER_HOST"][0])
    port = int(values["VA_WORKER_PORT"][0])

    from app.conversion import ffmpeg_path
    from app.network_info import get_lan_addresses

    print()
    print(f'Video Archive worker "{config.name}"')
    print(f"  Listening : http://{host}:{port}")
    for address in get_lan_addresses():
        print(f"  Reach it  : http://{address}:{port}   <- use this in Settings > Performance > Remote workers")
    print(f"  Root      : {config.root}  [{'OK' if config.root.is_dir() else 'NOT REACHABLE'}]")
    print(f"  ffmpeg    : {'found' if ffmpeg_path() else 'NOT FOUND on PATH'}")
    print(f"  Token     : {token}{'   (new, saved to worker.env)' if new_token else ''}")
    if allow_any:
        print("  Accepts   : any address (token only)")
    elif networks is not None:
        print(f"  Accepts   : {', '.join(str(n) for n in networks)}")
    else:
        print("  Accepts   : loopback and private networks (add --allow-from for anything else)")
    print()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import uvicorn

    uvicorn.run(create_app(config), host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
