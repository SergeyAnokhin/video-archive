"""Date-based folder splitting ("split this folder by year/month/day").

Planning logic with a single DB read (`list_split_candidates()`):
`file_date()` decides which calendar day a file
belongs to (a `YYYYMMDD`-style date in its name, else its modification time),
`analyze()` offers the splitting depths that actually make sense for a given
set of files (a level every file shares is dropped -- one year means no year
folders), and `target_subpath()` renders the nested `2024/05/12` target.
`app/jobs/split_by_date.py` executes a chosen plan with `file_ops.move_file()`.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime

from sqlalchemy import text

LEVELS = ("year", "month", "day")

# Valid `levels` values: every contiguous slice of LEVELS (the depths
# `analyze()` can offer), e.g. ["month", "day"] once all files share a year.
VALID_LEVEL_SETS: tuple[tuple[str, ...], ...] = tuple(
    LEVELS[start:end] for start in range(len(LEVELS)) for end in range(start + 1, len(LEVELS) + 1)
)

# A date in a file name: 2024-05-12, 2024_05_12, 20240512, optionally followed
# directly by a HHMMSS[mmm] time (camera names like ..._20260304000003).
# Digits glued on the left, or any other digit run on the right, rule it out,
# so a long counter or a unix timestamp is not mistaken for a date.
_NAME_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d\d)[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?=(?:\d{6}\d{0,3})?(?!\d))"
)


def list_split_candidates(conn, directory_id: str):
    """The directory's own video/image rows -- the same set
    `GET /directories/children` lists, shared by the dry-run endpoint and the
    job so both see identical files."""
    return conn.execute(
        text(
            "SELECT id, relative_path, file_name, modified_at FROM files "
            "WHERE directory_id = :dir_id AND (is_video_supported = 1 OR is_image_supported = 1) "
            "ORDER BY file_name COLLATE NOCASE"
        ),
        {"dir_id": directory_id},
    ).all()


def date_from_name(file_name: str) -> date | None:
    for match in _NAME_DATE.finditer(file_name):
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:  # e.g. 20230230
            continue
    return None


def date_from_mtime(modified_at: str | None) -> date | None:
    """`modified_at` is the ISO-8601 UTC string the scan stores; the day is
    taken in the backend machine's local time zone."""
    if not modified_at:
        return None
    try:
        return datetime.fromisoformat(modified_at).astimezone().date()
    except ValueError:
        return None


def file_date(file_name: str, modified_at: str | None) -> tuple[date | None, str]:
    """`(date, source)` with source `"name"`, `"mtime"` or `"none"`."""
    from_name = date_from_name(file_name)
    if from_name is not None:
        return from_name, "name"
    from_mtime = date_from_mtime(modified_at)
    if from_mtime is not None:
        return from_mtime, "mtime"
    return None, "none"


def target_subpath(day: date, levels: tuple[str, ...] | list[str]) -> str:
    parts = {"year": f"{day.year:04d}", "month": f"{day.month:02d}", "day": f"{day.day:02d}"}
    return "/".join(parts[level] for level in levels)


def analyze(files: list[tuple[str, str | None]]) -> dict:
    """`files` is `[(file_name, modified_at), ...]`. Returns the counts, the
    covered period, and the offered splitting depths with the folder count and
    the biggest resulting folder for each."""
    dated: list[date] = []
    from_name = from_mtime = 0
    for name, modified_at in files:
        day, source = file_date(name, modified_at)
        if day is None:
            continue
        dated.append(day)
        if source == "name":
            from_name += 1
        else:
            from_mtime += 1

    result: dict = {
        "file_count": len(files),
        "dated_count": len(dated),
        "undated_count": len(files) - len(dated),
        "from_name": from_name,
        "from_mtime": from_mtime,
        "min_date": min(dated).isoformat() if dated else None,
        "max_date": max(dated).isoformat() if dated else None,
        "options": [],
    }
    if not dated:
        return result

    # Drop the leading levels all files share; the offered depths are the
    # prefixes of what remains (year -> year/month -> year/month/day, ...).
    if len({d.year for d in dated}) > 1:
        first = 0
    elif len({(d.year, d.month) for d in dated}) > 1:
        first = 1
    elif len(set(dated)) > 1:
        first = 2
    else:
        return result

    for end in range(first + 1, len(LEVELS) + 1):
        levels = LEVELS[first:end]
        groups = Counter(target_subpath(d, levels) for d in dated)
        result["options"].append(
            {"levels": list(levels), "folder_count": len(groups), "largest_group": max(groups.values())}
        )
    return result
