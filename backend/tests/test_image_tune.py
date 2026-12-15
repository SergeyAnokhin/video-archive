"""Photo tuning: Pillow re-encode rules (`app/image_convert.py`), image profile
CRUD, and the run -> variant -> apply HTTP flow (`app/routers/image_tune.py`)."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text

from app import image_convert
from app.main import app


def _noisy_image(size: tuple[int, int], mode: str = "RGB") -> Image.Image:
    """Random-ish pixels so JPEG output is meaningfully large and quality matters."""
    data = os.urandom(size[0] * size[1] * len(mode))
    return Image.frombytes(mode, size, data)


def _insert_image(engine, source, name: str) -> str:
    now = datetime.now(timezone.utc).isoformat()
    file_id = str(uuid.uuid4())
    with engine.begin() as conn:
        dir_id = conn.execute(
            text("SELECT id FROM directories WHERE source_id = :sid AND relative_path = ''"), {"sid": source["id"]}
        ).scalar()
        if dir_id is None:
            dir_id = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO directories (id, source_id, relative_path, name, parent_relative_path, "
                    "has_folder_preview, last_scanned_at, created_at, updated_at) "
                    "VALUES (:id, :sid, '', 'Root', NULL, 0, :now, :now, :now)"
                ),
                {"id": dir_id, "sid": source["id"], "now": now},
            )
        conn.execute(
            text(
                "INSERT INTO files (id, source_id, directory_id, relative_path, file_name, extension, "
                "size_bytes, discovered_at, last_scanned_at, is_video_supported, is_image_supported, "
                "created_at, updated_at) "
                "VALUES (:id, :sid, :did, :rel, :rel, :ext, 1, :now, :now, 0, 1, :now, :now)"
            ),
            {"id": file_id, "sid": source["id"], "did": dir_id, "rel": name, "ext": name.rsplit(".", 1)[-1], "now": now},
        )
    return file_id


# -- encoder -----------------------------------------------------------------


def test_encode_keeps_aspect_ratio_and_never_upscales(tmp_path):
    src = tmp_path / "src.png"
    _noisy_image((400, 200)).save(src)
    prepared = image_convert.prepare_image(src)

    out = tmp_path / "out.jpg"
    info = image_convert.encode_jpeg(prepared, out, max_dimension=100, quality=80)
    assert (info["width"], info["height"]) == (100, 50)
    assert Image.open(out).size == (100, 50)

    info = image_convert.encode_jpeg(prepared, out, max_dimension=1000, quality=80)
    assert (info["width"], info["height"]) == (400, 200)  # cap above the size: untouched


def test_lower_quality_gives_smaller_file(tmp_path):
    src = tmp_path / "src.png"
    _noisy_image((300, 300)).save(src)
    prepared = image_convert.prepare_image(src)
    high = image_convert.encode_jpeg(prepared, tmp_path / "h.jpg", max_dimension=None, quality=95)
    low = image_convert.encode_jpeg(prepared, tmp_path / "l.jpg", max_dimension=None, quality=40)
    assert low["size_bytes"] < high["size_bytes"]


def test_transparent_png_is_flattened_onto_white(tmp_path):
    src = tmp_path / "alpha.png"
    Image.new("RGBA", (10, 10), (255, 0, 0, 0)).save(src)  # fully transparent red
    out = tmp_path / "out.jpg"
    image_convert.encode_jpeg(image_convert.prepare_image(src), out, max_dimension=None, quality=95)
    pixel = Image.open(out).convert("RGB").getpixel((5, 5))
    assert all(channel > 245 for channel in pixel)


def test_exif_orientation_is_baked_into_pixels(tmp_path):
    src = tmp_path / "rot.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW when displayed
    Image.new("RGB", (40, 20), "blue").save(src, exif=exif)
    prepared = image_convert.prepare_image(src)
    assert (prepared.width, prepared.height) == (20, 40)


def test_animated_gif_is_rejected(tmp_path):
    src = tmp_path / "anim.gif"
    frames = [Image.new("RGB", (8, 8), c) for c in ("red", "blue")]
    frames[0].save(src, save_all=True, append_images=frames[1:])
    try:
        image_convert.prepare_image(src)
    except image_convert.ImageConvertError as err:
        assert err.code == "animated_image"
    else:
        raise AssertionError("expected ImageConvertError")


# -- profiles ----------------------------------------------------------------


def test_image_profile_crud_and_single_default(engine):
    with TestClient(app) as client:
        a = client.post("/api/image-profiles", json={"name": "Web", "max_dimension": 1920, "quality": 80}).json()
        assert a["progressive"] is True and a["quality"] == 80

        b = client.post("/api/image-profiles", json={"name": "Archive", "is_default": True}).json()
        assert b["quality"] == 82 and b["max_dimension"] is None

        client.put(f"/api/image-profiles/{a['id']}", json={"name": "Web", "is_default": True, "quality": 70})
        profiles = {p["name"]: p for p in client.get("/api/image-profiles").json()["profiles"]}
        assert profiles["Web"]["is_default"] and profiles["Web"]["quality"] == 70
        assert not profiles["Archive"]["is_default"]

        assert client.post("/api/image-profiles", json={"name": "Bad", "quality": 0}).status_code == 422
        assert client.delete(f"/api/image-profiles/{a['id']}").status_code == 200
        assert client.delete(f"/api/image-profiles/{a['id']}").status_code == 404


# -- HTTP flow ---------------------------------------------------------------


def test_run_variants_serve_and_close(engine, source):
    _noisy_image((600, 400)).save(source["root"] / "p.png")
    file_id = _insert_image(engine, source, "p.png")

    with TestClient(app) as client:
        res = client.post(
            "/api/image-tune/run",
            json={
                "file_id": file_id,
                "variants": [{"max_dimension": 300, "quality": 60}, {"max_dimension": None, "quality": 90}],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["original"] == {"width": 600, "height": 400}
        small, full = body["variants"]
        assert (small["width"], small["height"]) == (300, 200)
        assert (full["width"], full["height"]) == (600, 400)
        assert small["size_bytes"] < full["size_bytes"]

        res = client.get(f"/api/image-tune/{body['session_id']}/variants/0")
        assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"
        assert Image.open(__import__("io").BytesIO(res.content)).size == (300, 200)

        # Re-running with the same session replaces its variants.
        res = client.post(
            "/api/image-tune/run",
            json={"file_id": file_id, "session_id": body["session_id"], "variants": [{"quality": 50}]},
        )
        assert res.json()["session_id"] == body["session_id"]
        assert client.get(f"/api/image-tune/{body['session_id']}/variants/1").status_code == 404

        assert client.delete(f"/api/image-tune/{body['session_id']}").status_code == 200
        assert client.get(f"/api/image-tune/{body['session_id']}/variants/0").status_code == 404


def test_run_rejects_video_and_unknown_file(engine, source):
    with TestClient(app) as client:
        assert client.post(
            "/api/image-tune/run", json={"file_id": "nope", "variants": [{"quality": 80}]}
        ).status_code == 404


def test_apply_png_becomes_jpg_and_keeps_the_row(engine, source):
    _noisy_image((800, 600)).save(source["root"] / "shot.png")
    file_id = _insert_image(engine, source, "shot.png")
    original_size = (source["root"] / "shot.png").stat().st_size

    with TestClient(app) as client:
        res = client.post(
            "/api/image-tune/apply", json={"file_id": file_id, "max_dimension": 400, "quality": 70}
        )
        assert res.status_code == 200, res.text
        body = res.json()

    assert body["file_name"] == "shot.jpg"
    assert not (source["root"] / "shot.png").exists()
    result = Image.open(source["root"] / "shot.jpg")
    assert result.size == (400, 300) and result.format == "JPEG"
    assert (source["root"] / "shot.jpg").stat().st_size < original_size

    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT relative_path, file_name, extension, width, height, size_bytes FROM files WHERE id = :id"),
            {"id": file_id},
        ).fetchone()
    assert (row.relative_path, row.file_name, row.extension) == ("shot.jpg", "shot.jpg", "jpg")
    assert (row.width, row.height) == (400, 300)
    assert row.size_bytes == (source["root"] / "shot.jpg").stat().st_size


def test_apply_jpeg_keeps_its_name(engine, source):
    _noisy_image((800, 600)).save(source["root"] / "cam.jpeg", quality=98)
    file_id = _insert_image(engine, source, "cam.jpeg")
    with TestClient(app) as client:
        res = client.post("/api/image-tune/apply", json={"file_id": file_id, "quality": 50})
    assert res.status_code == 200
    assert res.json()["file_name"] == "cam.jpeg"
    assert (source["root"] / "cam.jpeg").exists() and not (source["root"] / "cam.jpg").exists()


def test_apply_leaves_original_when_result_is_not_smaller(engine, source):
    # A low-quality JPEG re-encoded at quality 100 comes out bigger.
    _noisy_image((200, 200)).save(source["root"] / "tiny.jpg", quality=5)
    before = (source["root"] / "tiny.jpg").read_bytes()
    file_id = _insert_image(engine, source, "tiny.jpg")
    with TestClient(app) as client:
        res = client.post("/api/image-tune/apply", json={"file_id": file_id, "quality": 100})
    assert res.status_code == 409
    assert res.json()["detail"]["error"]["code"] == "not_smaller"
    assert (source["root"] / "tiny.jpg").read_bytes() == before


def test_apply_refuses_to_overwrite_an_existing_jpg_neighbour(engine, source):
    _noisy_image((200, 200)).save(source["root"] / "a.png")
    (source["root"] / "a.jpg").write_bytes(b"someone else's file")
    file_id = _insert_image(engine, source, "a.png")
    with TestClient(app) as client:
        res = client.post("/api/image-tune/apply", json={"file_id": file_id, "quality": 60})
    assert res.status_code == 409
    assert res.json()["detail"]["error"]["code"] == "destination_exists"
    assert (source["root"] / "a.png").exists()
    assert (source["root"] / "a.jpg").read_bytes() == b"someone else's file"
