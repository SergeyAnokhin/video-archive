"""Split-by-date: date detection (name first, then mtime), which splitting
depths are offered, and the `split_by_date` job that moves files into nested
`year/month/day` folders (collage JPG and DB rows travelling along)."""

from __future__ import annotations

import os
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import date_split
from app.jobs import service
from app.jobs.split_by_date import run_split_by_date_job
from app.main import app
from app.scan import scan_source


def _mtime_utc(year: int, month: int, day: int) -> str:
    # Noon local, so the local calendar day survives the UTC round trip.
    return datetime(year, month, day, 12, 0).astimezone().isoformat()


# --- date detection ------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("IMG_20240512_101500.jpg", date(2024, 5, 12)),
        ("alarm_20260506_144929.mp4", date(2026, 5, 6)),
        ("ReolinkFront_00_20260304000003.mp4", date(2026, 3, 4)),
        ("2024-05-12 trip.mp4", date(2024, 5, 12)),
        ("clip_2024_05_12.mp4", date(2024, 5, 12)),
        ("20230230_x.mp4", None),  # not a real day
        ("clip_1714000000.mp4", None),  # unix timestamp
        ("clip_0042.mp4", None),
        ("video_120240512.mp4", None),  # digit glued on the left
    ],
)
def test_date_from_name(name, expected):
    assert date_split.date_from_name(name) == expected


def test_file_date_falls_back_to_mtime_and_reports_source():
    assert date_split.file_date("20240512_a.mp4", _mtime_utc(2020, 1, 1)) == (date(2024, 5, 12), "name")
    assert date_split.file_date("a.mp4", _mtime_utc(2020, 1, 2)) == (date(2020, 1, 2), "mtime")
    assert date_split.file_date("a.mp4", None) == (None, "none")


def test_target_subpath():
    assert date_split.target_subpath(date(2024, 5, 2), ["year", "month", "day"]) == "2024/05/02"
    assert date_split.target_subpath(date(2024, 5, 2), ["month", "day"]) == "05/02"
    assert date_split.target_subpath(date(2024, 5, 2), ["day"]) == "02"


# --- offered depths ------------------------------------------------------------


def _files(*days: tuple[int, int, int]):
    return [(f"f{i}.mp4", _mtime_utc(*d)) for i, d in enumerate(days)]


def test_options_for_several_years():
    result = date_split.analyze(_files((2023, 1, 1), (2023, 1, 2), (2024, 6, 1)))
    assert [o["levels"] for o in result["options"]] == [
        ["year"],
        ["year", "month"],
        ["year", "month", "day"],
    ]
    year_option = result["options"][0]
    assert year_option["folder_count"] == 2 and year_option["largest_group"] == 2
    assert result["min_date"] == "2023-01-01" and result["max_date"] == "2024-06-01"
    assert result["from_mtime"] == 3 and result["from_name"] == 0


def test_options_drop_the_shared_year():
    result = date_split.analyze(_files((2024, 1, 1), (2024, 3, 5)))
    assert [o["levels"] for o in result["options"]] == [["month"], ["month", "day"]]


def test_options_drop_the_shared_year_and_month():
    result = date_split.analyze(_files((2024, 3, 1), (2024, 3, 5), (2024, 3, 5)))
    assert [o["levels"] for o in result["options"]] == [["day"]]
    assert result["options"][0]["largest_group"] == 2


def test_no_options_when_everything_is_one_day():
    assert date_split.analyze(_files((2024, 3, 5), (2024, 3, 5)))["options"] == []


def test_undated_files_are_counted_and_excluded():
    result = date_split.analyze([("a.mp4", None), ("20240101_b.mp4", None), ("20240202_c.mp4", None)])
    assert result["file_count"] == 3 and result["dated_count"] == 2 and result["undated_count"] == 1
    assert result["from_name"] == 2


# --- the job ---------------------------------------------------------------------


def _scanned_folder(engine, source):
    folder = source["root"] / "inbox"
    folder.mkdir()
    for name, day in (
        ("IMG_20240512_1.mp4", None),
        ("IMG_20240512_2.mp4", None),
        ("alarm_20240601_1.mp4", None),
        ("plain.mp4", (2024, 7, 9)),
    ):
        path = folder / name
        path.write_bytes(b"0")
        if day:
            stamp = datetime(*day, 12, 0).timestamp()
            os.utime(path, (stamp, stamp))
    (folder / "IMG_20240512_1.jpg").write_bytes(b"collage")  # collage of the first video
    scan_source(engine, source["id"], source["root"])
    return folder


def _run(engine, levels):
    job = service.create_job(
        engine, "split_by_date", "directory", "inbox", {"path": "inbox", "levels": levels}
    )
    return run_split_by_date_job(engine, job), job


def test_job_moves_files_and_collage_into_nested_folders(engine, source):
    folder = _scanned_folder(engine, source)

    (status, summary), job = _run(engine, ["year", "month", "day"])

    assert status == "completed", summary
    assert "Moved 4 of 4 file(s) into 7 new folder(s)" in summary
    assert (folder / "2024" / "05" / "12" / "IMG_20240512_1.mp4").exists()
    assert (folder / "2024" / "05" / "12" / "IMG_20240512_1.jpg").exists()  # collage followed
    assert (folder / "2024" / "05" / "12" / "IMG_20240512_2.mp4").exists()
    assert (folder / "2024" / "06" / "01" / "alarm_20240601_1.mp4").exists()
    assert (folder / "2024" / "07" / "09" / "plain.mp4").exists()  # no date in name -> mtime
    assert not (folder / "IMG_20240512_1.mp4").exists()
    with engine.connect() as conn:
        rels = {r.relative_path for r in conn.execute(text("SELECT relative_path FROM files WHERE is_video_supported = 1"))}
        dirs = {r.relative_path for r in conn.execute(text("SELECT relative_path FROM directories"))}
    assert "inbox/2024/05/12/IMG_20240512_1.mp4" in rels
    assert {"inbox/2024", "inbox/2024/05", "inbox/2024/05/12", "inbox/2024/07/09"} <= dirs
    items = service.get_job_items(engine, job["id"])
    assert len(items) == 4 and all(i["status"] == "completed" for i in items)


def test_job_with_fewer_levels(engine, source):
    folder = _scanned_folder(engine, source)

    (status, _summary), _job = _run(engine, ["month"])

    assert status == "completed"
    assert (folder / "05" / "IMG_20240512_1.mp4").exists()
    assert (folder / "06" / "alarm_20240601_1.mp4").exists()


def test_job_skips_a_file_when_the_destination_name_is_taken(engine, source):
    folder = _scanned_folder(engine, source)
    # Same name already exists in the target folder (known to the DB too).
    (folder / "2024" / "07" / "09").mkdir(parents=True)
    (folder / "2024" / "07" / "09" / "plain.mp4").write_bytes(b"other")
    scan_source(engine, source["id"], source["root"])

    (status, summary), job = _run(engine, ["year", "month", "day"])

    assert status == "completed"
    assert "skipped 1" in summary
    assert (folder / "plain.mp4").exists()  # original untouched
    assert [i["status"] for i in service.get_job_items(engine, job["id"])].count("skipped") == 1


def test_job_is_idempotent(engine, source):
    folder = _scanned_folder(engine, source)
    _run(engine, ["year", "month", "day"])

    (status, summary), _job = _run(engine, ["year", "month", "day"])

    assert status == "completed"
    assert "Moved 0 of 0" in summary
    assert (folder / "2024" / "05" / "12" / "IMG_20240512_1.mp4").exists()


def test_job_cancel_is_honored(engine, source):
    _scanned_folder(engine, source)
    job = service.create_job(
        engine, "split_by_date", "directory", "inbox", {"path": "inbox", "levels": ["year"]}
    )
    service.request_cancel(job["id"])

    status, message = run_split_by_date_job(engine, job)

    assert status == "cancelled" and "0 of 4" in message
    service.clear_cancel_request(job["id"])


def test_job_rejects_invalid_levels(engine, source):
    _scanned_folder(engine, source)
    job = service.create_job(
        engine, "split_by_date", "directory", "inbox", {"path": "inbox", "levels": ["year", "day"]}
    )
    with pytest.raises(RuntimeError):
        run_split_by_date_job(engine, job)


# --- endpoints -------------------------------------------------------------------


def test_preview_endpoint(engine, source):
    _scanned_folder(engine, source)
    client = TestClient(app)

    r = client.get("/api/directories/date-split-preview", params={"path": "inbox"})

    assert r.status_code == 200
    body = r.json()
    assert body["file_count"] == 4 and body["from_name"] == 3 and body["from_mtime"] == 1
    assert [o["levels"] for o in body["options"]][0] == ["month"]  # all in 2024

    assert client.get("/api/directories/date-split-preview", params={"path": "nope"}).status_code == 404


def test_split_endpoint_validates_and_queues(engine, source):
    _scanned_folder(engine, source)
    client = TestClient(app)

    bad = client.post("/api/jobs/split-by-date", json={"path": "inbox", "levels": ["year", "day"]})
    assert bad.status_code == 400
    assert bad.json()["detail"]["error"]["code"] == "invalid_levels"
    assert client.post("/api/jobs/split-by-date", json={"path": "inbox", "levels": []}).status_code == 400
    assert client.post("/api/jobs/split-by-date", json={"path": "nope", "levels": ["day"]}).status_code == 404

    ok = client.post("/api/jobs/split-by-date", json={"path": "inbox", "levels": ["month", "day"]})
    assert ok.status_code == 200
    job = ok.json()
    assert job["job_type"] == "split_by_date" and job["status"] == "queued"
    assert job["parameters"] == {"path": "inbox", "levels": ["month", "day"]}
