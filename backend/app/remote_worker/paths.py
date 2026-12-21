"""Mapping of the backend's relative paths onto this machine's storage root.

The backend only ever sends `relative/posix/paths`; they are resolved under
the worker's `--root` after rejecting everything that could point elsewhere
(absolute paths, drive letters, `..`, empty parts). Pure functions, no I/O.
"""

from __future__ import annotations

import os
import re
from pathlib import Path


class PathRejected(ValueError):
    """The relative path is not safe to resolve under the root."""


# The encode's temp output: a hidden file written next to the source, named by
# the backend (`.{stem}.convert-{8 hex}.{ext}`, see `jobs/convert.py::
# _temp_output_path`). An encode may write nowhere else, so even an
# authenticated caller cannot make the worker overwrite an existing video.
_TEMP_OUTPUT_NAME = re.compile(r"^\..+\.convert-[0-9a-f]{8}\.[A-Za-z0-9]{1,8}$")


def split_relative(rel_path: str) -> list[str]:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise PathRejected("Empty path.")
    if "\x00" in rel_path or "\\" in rel_path:
        raise PathRejected("Path must use '/' separators and contain no control characters.")
    if rel_path.startswith("/"):
        raise PathRejected("Path must be relative.")
    parts = rel_path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise PathRejected("Path contains an empty, '.' or '..' part.")
        # `C:` and NTFS alternate data streams (`file.mp4:stream`).
        if os.name == "nt" and ":" in part:
            raise PathRejected("Path contains ':'.")
    return parts


def resolve_under_root(root: Path, rel_path: str) -> Path:
    """`root` joined with `rel_path`; raises `PathRejected` for anything that
    is not a plain relative path."""
    return root.joinpath(*split_relative(rel_path))


def require_temp_output_name(rel_path: str) -> None:
    name = split_relative(rel_path)[-1]
    if not _TEMP_OUTPUT_NAME.match(name):
        raise PathRejected("An encode may only write a hidden '.<name>.convert-<id>.<ext>' temp file.")
