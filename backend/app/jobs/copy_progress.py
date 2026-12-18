"""Throttled "N% copied" job-log lines for the whole-file download that
`SourceAccess.local_copy()` does for SMB/WebDAV sources (user request: a
multi-GB copy took two minutes of log silence). The backend calls the returned
callback with `(bytes_copied, total_bytes_or_None)` after every chunk; the
reporter turns that into one log line per `step_percent` of progress (or per
`UNKNOWN_TOTAL_STEP_BYTES` when the remote size is unknown).
"""

from __future__ import annotations

import time
from collections.abc import Callable

UNKNOWN_TOTAL_STEP_BYTES = 256 * 1024 * 1024


def format_size(num_bytes: int) -> str:
    """Human-readable size, mirroring the frontend's `formatSize()`
    (`frontend/src/utils/format.ts`) unit-for-unit."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    units = ["KB", "MB", "GB", "TB"]
    value = num_bytes / 1024
    unit_index = 0
    while value >= 1024 and unit_index < len(units) - 1:
        value /= 1024
        unit_index += 1
    return f"{value:.1f} {units[unit_index]}"


def make_copy_progress_reporter(
    log: Callable[[str], None], *, label: str = "Copying source file", step_percent: int = 10
) -> Callable[[int, int | None], None]:
    """`log(message)` is called at most once per `step_percent` boundary
    crossed. Never reports 100 % itself -- the caller's own "Copy finished"
    line does. A retry that restarts the download (`copied` going backwards)
    resets the reporter."""
    state = {"next_mark": step_percent, "last_copied": 0, "t0": time.monotonic(), "next_bytes": UNKNOWN_TOTAL_STEP_BYTES}

    def _report(copied: int, total: int | None) -> None:
        if copied < state["last_copied"]:
            state.update(next_mark=step_percent, t0=time.monotonic(), next_bytes=UNKNOWN_TOTAL_STEP_BYTES)
        state["last_copied"] = copied
        elapsed = max(time.monotonic() - state["t0"], 1e-6)
        speed = f"{format_size(int(copied / elapsed))}/s"
        if total:
            if copied >= total:
                return
            percent = copied * 100 // total
            if percent < state["next_mark"]:
                return
            state["next_mark"] = percent // step_percent * step_percent + step_percent
            log(f"{label}: {percent}% ({format_size(copied)} of {format_size(total)}, {speed})")
        else:
            if copied < state["next_bytes"]:
                return
            state["next_bytes"] = copied + UNKNOWN_TOTAL_STEP_BYTES
            log(f"{label}: {format_size(copied)} copied ({speed})")

    return _report
