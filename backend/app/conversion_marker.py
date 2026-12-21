"""Conversion marker stored INSIDE a video file's own metadata.

The database says "this file is converted", but the same archive is also
worked on from other machines/databases (a laptop running the app or the
generated PowerShell script, a restored backup, a lost database). The marker
travels with the file instead, so every one of them can tell a file was
already encoded -- a second lossy encode visibly degrades quality.

Two container metadata keys are written by ffmpeg during a conversion (and by
the `embed_metadata` job for files converted before this existed):

- `va_conversion` -- `key=value;key=value;...`, values percent-encoded:
  `v` (format version), `profile` (profile name), `codec`, `enc` (the encoder
  ffmpeg actually used), `crf`, `preset`, `hw`, `audio` (`copy`/`drop`),
  `maxdim`, `extra`, `at` (UTC timestamp), `stamped=1` when written after the
  fact from the database record (parameters then reflect the profile as it is
  now, not necessarily as it was), `skipped=1` when the conversion was tried
  but its result thrown away for saving too little (`saved` = the percentage
  it saved, `need` = the threshold; the parameters are then the ones tried,
  and the file's own streams are unchanged). A skipped marker still counts as
  "processed": the same file is not encoded again.
- `va_tags` -- the file's tags at write time, `name|score|provider` entries
  separated by `,` (percent-encoded parts).

Writing needs no extra pass: ffmpeg already rewrites the file. Reading is free
too: `conversion.probe_media()` returns the container tags and
`mp4_probe` reads them straight from the `moov` header.

`adopt_from_probe()` is the read side: it records the marker into the
database (`converted_at`, `last_conversion_profile_id` when a profile of that
name exists here) and merges the embedded tags into the file's tags.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote, unquote

from sqlalchemy import text

MARKER_KEY = "va_conversion"
TAGS_KEY = "va_tags"
MARKER_VERSION = 1
APP_NAME = "video-archive"

_FALLBACK_PROVIDER = "file"


def _enc(value: object) -> str:
    return quote(str(value), safe="")


def build_marker(
    profile_name: str | None,
    params: dict,
    *,
    encoder: str | None = None,
    stamped: bool = False,
    now: datetime | None = None,
    with_time: bool = True,
    skipped: dict | None = None,
) -> str:
    """The `va_conversion` value (`with_time=False` leaves `at` out: the
    generated PowerShell script appends its own run-time stamp). `params` is `convert._effective_params()`'s
    shape (video_codec, crf, preset, hardware_accel, drop_audio, max_dimension,
    extra_encoder_args); missing keys are simply left out."""
    moment = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fields: list[tuple[str, object]] = [("v", MARKER_VERSION), ("app", APP_NAME)]
    if profile_name:
        fields.append(("profile", profile_name))
    if params.get("video_codec"):
        fields.append(("codec", params["video_codec"]))
    if encoder:
        fields.append(("enc", encoder))
    if params.get("crf") is not None:
        fields.append(("crf", params["crf"]))
    if params.get("preset"):
        fields.append(("preset", params["preset"]))
    if params.get("hardware_accel"):
        fields.append(("hw", params["hardware_accel"]))
    if "drop_audio" in params:
        fields.append(("audio", "drop" if params["drop_audio"] else "copy"))
    fields.append(("maxdim", params.get("max_dimension") or 0))
    if params.get("extra_encoder_args"):
        fields.append(("extra", " ".join(params["extra_encoder_args"])))
    if with_time:
        fields.append(("at", moment))
    if stamped:
        fields.append(("stamped", 1))
    if skipped is not None:
        fields.append(("skipped", 1))
        fields.append(("saved", f"{skipped['saved_percent']:.1f}"))
        fields.append(("need", f"{skipped['needed_percent']:g}"))
    return ";".join(f"{key}={_enc(value)}" for key, value in fields)


def parse_marker(value: str | None) -> dict | None:
    """The decoded `va_conversion` fields (all strings), or `None` when
    `value` is not a marker this app wrote."""
    if not value:
        return None
    fields: dict[str, str] = {}
    for part in value.split(";"):
        key, sep, raw = part.partition("=")
        if sep and key.strip():
            fields[key.strip()] = unquote(raw)
    if "v" not in fields:
        return None
    return fields


def build_tags_value(entries: list[dict]) -> str | None:
    """`entries` are `{name, score, provider}`; `None` when there are none."""
    parts = [
        "|".join((_enc(entry["name"]), _enc(entry.get("score", 100)), _enc(entry.get("provider") or "")))
        for entry in entries
        if entry.get("name")
    ]
    return ",".join(parts) or None


def parse_tags_value(value: str | None) -> list[dict]:
    result: list[dict] = []
    for part in (value or "").split(","):
        pieces = part.split("|")
        name = unquote(pieces[0]).strip()
        if not name:
            continue
        try:
            score = int(unquote(pieces[1])) if len(pieces) > 1 else 100
        except ValueError:
            score = 100
        provider = unquote(pieces[2]).strip() if len(pieces) > 2 else ""
        result.append({"name": name, "score": max(1, min(100, score)), "provider": provider or None})
    return result


def metadata_args(marker: str | None, tags_value: str | None = None) -> list[str]:
    """`-metadata` arguments for an ffmpeg command line."""
    args: list[str] = []
    if marker:
        args += ["-metadata", f"{MARKER_KEY}={marker}"]
    if tags_value:
        args += ["-metadata", f"{TAGS_KEY}={tags_value}"]
    return args


def _container_tags(info: dict | None) -> dict[str, str]:
    raw = (info or {}).get("tags") or {}
    return {str(key).lower(): value for key, value in raw.items() if isinstance(value, str)}


def read_marker(info: dict | None) -> dict | None:
    """The marker in a `probe_media()`/`mp4_probe` result, or `None`."""
    return parse_marker(_container_tags(info).get(MARKER_KEY))


def raw_marker(info: dict | None) -> str | None:
    """The unparsed `va_conversion` value (what the database stores)."""
    value = _container_tags(info).get(MARKER_KEY)
    return value if parse_marker(value) is not None else None


def read_embedded_tags(info: dict | None) -> list[dict]:
    return parse_tags_value(_container_tags(info).get(TAGS_KEY))


def _number(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def to_api(raw: str | None) -> dict | None:
    """The stored `va_conversion` value as the info panel shows it (typed,
    `None` for anything this app did not write)."""
    marker = parse_marker(raw)
    if marker is None:
        return None
    crf = _number(marker.get("crf"))
    max_dimension = _number(marker.get("maxdim"))
    return {
        "profile": marker.get("profile") or None,
        "codec": marker.get("codec") or None,
        "encoder": marker.get("enc") or None,
        "crf": int(crf) if crf is not None and crf == int(crf) else crf,
        "preset": marker.get("preset") or None,
        "hardware_accel": marker.get("hw") or None,
        "audio": marker.get("audio") or None,
        "max_dimension": int(max_dimension) if max_dimension else None,
        "extra_args": marker.get("extra") or None,
        "at": marker.get("at") or None,
        "stamped": marker.get("stamped") == "1",
        "skipped": marker.get("skipped") == "1",
        "saved_percent": _number(marker.get("saved")),
        "needed_percent": _number(marker.get("need")),
    }


def describe(marker: dict) -> str:
    """Short human text for a job log line."""
    parts = [f"profile '{marker['profile']}'" if marker.get("profile") else "unknown profile"]
    if marker.get("skipped"):
        parts.append(f"conversion was ignored (saved {marker.get('saved', '?')}% of the needed {marker.get('need', '?')}%)")
    if marker.get("codec"):
        parts.append(marker["codec"])
    if marker.get("crf"):
        parts.append(f"crf {marker['crf']}")
    if marker.get("at"):
        parts.append(marker["at"][:10])
    return ", ".join(parts)


def collect_tags(engine, file_id: str) -> list[dict]:
    """The file's current tags in `build_tags_value()`'s input shape."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT tc.display_name, ft.score, ft.provider_name
                FROM file_tags ft JOIN tag_catalog tc ON tc.id = ft.tag_id
                WHERE ft.file_id = :file_id AND ft.score > 0
                ORDER BY ft.score DESC, tc.display_name
                """
            ),
            {"file_id": file_id},
        ).all()
    return [{"name": row.display_name, "score": row.score, "provider": row.provider_name} for row in rows]


def collect_tags_value(engine, file_id: str) -> str | None:
    return build_tags_value(collect_tags(engine, file_id))


def adopt_from_probe(engine, file_id: str, info: dict | None) -> dict:
    """Record what a file's own metadata says into the database. Never
    overwrites: `converted_at` is only set while empty and embedded tags are
    only added (`tags.add_scored_tags()` leaves an existing assignment alone),
    so reading a stale file can never undo something done here. Tags typed
    into the file become ordinary ad-hoc tags -- they never join the AI
    vocabulary. Returns `{"marker": dict | None, "tags_added": int}`."""
    from app import conversion_profiles, tags

    marker = read_marker(info)
    embedded = read_embedded_tags(info)
    added = 0

    if marker is not None:
        profile_id = None
        if marker.get("profile"):
            wanted = marker["profile"].strip().lower()
            for profile in conversion_profiles.list_profiles(engine):
                if profile["name"].strip().lower() == wanted:
                    profile_id = profile["id"]
                    break
        moment = marker.get("at") or datetime.now(timezone.utc).isoformat()
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE files
                    SET converted_at = :at,
                        last_conversion_profile_id = COALESCE(last_conversion_profile_id, :profile_id)
                    WHERE id = :id AND converted_at IS NULL
                    """
                ),
                {"id": file_id, "at": moment, "profile_id": profile_id},
            )
            conn.execute(
                text("UPDATE files SET conversion_marker = :raw WHERE id = :id AND conversion_marker IS NULL"),
                {"id": file_id, "raw": raw_marker(info)},
            )

    if embedded:
        scored = []
        for entry in embedded:
            tag = tags.get_or_create_tag(engine, entry["name"])
            scored.append(
                {
                    "id": tag["id"],
                    "score": entry["score"],
                    "provider_name": entry["provider"] or _FALLBACK_PROVIDER,
                    "model_name": None,
                }
            )
        added = tags.add_scored_tags(engine, file_id, scored)

    return {"marker": marker, "tags_added": added}
