"""Media folder access and image processing: no network, files in tmp_path."""

from __future__ import annotations

import io
import os
import re
from pathlib import Path

import pytest
from PIL import Image

from bluesky_mcp import media
from bluesky_mcp.bluesky import new_tid
from bluesky_mcp.media import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_SIDE,
    MediaConfig,
    MediaError,
    load_media,
    process_image,
    read_media_file,
    resolve_in_dir,
    sniff_video,
    video_mime,
)

ORIENTATION = 0x0112
GPS_IFD = 0x8825


def image_bytes(
    size: tuple[int, int] = (40, 20),
    fmt: str = "JPEG",
    mode: str = "RGB",
    exif: Image.Exif | None = None,
    noise: bool = False,
) -> bytes:
    if noise:
        image = Image.frombytes(mode, size, os.urandom(size[0] * size[1] * len(mode)))
    else:
        image = Image.new(mode, size, (200, 30, 30, 128)[: len(mode)])
    buf = io.BytesIO()
    kwargs = {"exif": exif.tobytes()} if exif is not None else {}
    image.save(buf, fmt, **kwargs)
    return buf.getvalue()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    base = tmp_path / "media"
    base.mkdir()
    return base


# --- paths ----------------------------------------------------------------------------


def test_relative_and_absolute_paths_inside_the_folder(folder: Path) -> None:
    (folder / "sub").mkdir()
    (folder / "sub" / "a.jpg").write_bytes(b"x")
    assert resolve_in_dir(folder, "sub/a.jpg")[0] == "sub/a.jpg"
    assert resolve_in_dir(folder, str(folder / "sub" / "a.jpg"))[0] == "sub/a.jpg"


@pytest.mark.parametrize(
    "path",
    ["../secret", "sub/../../secret", "/etc/passwd", "", "  ", "a\x00b", "."],
)
def test_paths_that_leave_the_folder_are_refused(folder: Path, path: str) -> None:
    with pytest.raises(MediaError):
        resolve_in_dir(folder, path)


def test_symlinks_are_refused_even_inside_the_folder(folder: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("token")
    (folder / "link.jpg").symlink_to(secret)
    (folder / "inner.jpg").write_bytes(b"x")
    (folder / "alias.jpg").symlink_to(folder / "inner.jpg")
    (folder / "dirlink").symlink_to(tmp_path)
    for path in ("link.jpg", "alias.jpg", "dirlink/secret.txt"):
        with pytest.raises(MediaError, match=r"outside|link"):
            read_media_file(folder, path, max_bytes=100)


def test_folder_itself_is_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.jpg").write_bytes(b"x")
    link = tmp_path / "link"
    link.symlink_to(real)
    assert read_media_file(link, "a.jpg", max_bytes=10).data == b"x"
    assert read_media_file(link, str(real / "a.jpg"), max_bytes=10).data == b"x"


def test_read_refuses_missing_directories_pipes_large_and_empty(folder: Path) -> None:
    (folder / "dir").mkdir()
    os.mkfifo(folder / "pipe")
    (folder / "big").write_bytes(b"x" * 11)
    (folder / "empty").write_bytes(b"")
    cases = {
        "nope": "not found",
        "dir": "not a regular file",
        "pipe": "not a regular file",
        "big": "the limit is",
        "empty": "empty",
    }
    for path, fragment in cases.items():
        with pytest.raises(MediaError, match=fragment):
            read_media_file(folder, path, max_bytes=10)


def test_read_hashes_the_content(folder: Path) -> None:
    (folder / "a").write_bytes(b"abc")
    f = read_media_file(folder, "a", max_bytes=10)
    assert f.sha256 == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_no_folder_configured() -> None:
    with pytest.raises(MediaError, match="BLUESKY_MEDIA_DIR"):
        load_media(MediaConfig(), "a.jpg")


# --- images ---------------------------------------------------------------------------


def test_gps_and_exif_are_removed_and_rotation_applied() -> None:
    exif = Image.Exif()
    exif[ORIENTATION] = 6  # rotate 90 degrees clockwise to display
    exif[GPS_IFD] = {1: "N", 2: (55.0, 45.0, 0.0)}
    out = process_image(image_bytes((40, 20), exif=exif))
    assert "GPS location removed" in out.notes
    assert (out.width, out.height) == (20, 40)
    decoded = Image.open(io.BytesIO(out.data))
    assert not decoded.getexif()
    assert out.mime == "image/jpeg"


def test_plain_metadata_is_reported() -> None:
    exif = Image.Exif()
    exif[0x010F] = "CameraMaker"
    out = process_image(image_bytes(exif=exif))
    assert out.notes == ["metadata removed"]
    assert b"CameraMaker" not in out.data


def test_transparent_png_stays_png() -> None:
    out = process_image(image_bytes(fmt="PNG", mode="RGBA"))
    assert out.mime == "image/png"
    assert Image.open(io.BytesIO(out.data)).mode == "RGBA"


def test_large_images_are_scaled_and_compressed() -> None:
    out = process_image(image_bytes((3000, 1500), noise=True))
    assert max(out.width, out.height) <= MAX_IMAGE_SIDE
    assert len(out.data) <= MAX_IMAGE_BYTES
    assert any(n.startswith("scaled to") for n in out.notes)


def test_processing_is_deterministic() -> None:
    data = image_bytes((300, 200), noise=True)
    assert process_image(data).sha256 == process_image(data).sha256


def test_animated_gif_posts_the_first_frame() -> None:
    frames = [Image.new("RGB", (10, 10), c) for c in ((255, 0, 0), (0, 0, 255))]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:])
    out = process_image(buf.getvalue())
    assert "animated: only the first frame is posted" in out.notes


@pytest.mark.parametrize("fmt", ["BMP", "TIFF"])
def test_other_formats_are_refused(fmt: str) -> None:
    with pytest.raises(MediaError, match="not a readable image"):
        process_image(image_bytes(fmt=fmt))


def test_garbage_is_refused() -> None:
    with pytest.raises(MediaError, match="not a readable image"):
        process_image(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)


def test_huge_dimensions_are_refused_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(MediaError, match="megapixels"):
        process_image(image_bytes((20, 20)))


def test_decompression_bombs_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(MediaError, match="too many pixels"):
        process_image(image_bytes((20, 20)))


def test_image_that_cannot_shrink_enough(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "MAX_IMAGE_BYTES", 10)
    with pytest.raises(MediaError, match="could not be made smaller"):
        process_image(image_bytes((50, 50), noise=True))


# --- videos ---------------------------------------------------------------------------

MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00" + b"\x00" * 32
MOV = b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00" + b"\x00" * 32
AVIF = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00" + b"\x00" * 32


@pytest.mark.parametrize(
    ("data", "mime"),
    [
        (MP4, "video/mp4"),
        (MOV, "video/quicktime"),
        (b"\x1a\x45\xdf\xa3" + b"\x00" * 20, "video/webm"),
        (b"\x00\x00\x01\xba" + b"\x00" * 20, "video/mpeg"),
        (AVIF, None),
        (b"GIF89a", None),
    ],
)
def test_video_sniffing(data: bytes, mime: str | None) -> None:
    assert sniff_video(data) == mime


def test_video_mime_refuses_non_videos() -> None:
    with pytest.raises(MediaError, match="not a supported video"):
        video_mime(b"hello world, not a video")


def test_load_media_tells_images_and_videos_apart(folder: Path) -> None:
    (folder / "clip.jpg").write_bytes(MP4)  # the name lies; the content decides
    (folder / "pic.mp4").write_bytes(image_bytes())
    config = MediaConfig(folder=folder)
    assert load_media(config, "clip.jpg")[1] == "video/mp4"
    loaded = load_media(config, "pic.mp4")[1]
    assert not isinstance(loaded, str)
    assert loaded.mime == "image/jpeg"


def test_load_media_caps_image_input(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "MAX_IMAGE_INPUT_BYTES", 10)
    (folder / "a.jpg").write_bytes(image_bytes())
    with pytest.raises(MediaError, match="images over"):
        load_media(MediaConfig(folder=folder), "a.jpg")


# --- record keys ----------------------------------------------------------------------


def test_tids_are_valid_and_increasing() -> None:
    tids = [new_tid() for _ in range(200)]
    assert all(re.fullmatch(r"[2-7a-j][2-7a-z]{12}", t) for t in tids)
    assert tids == sorted(tids)
    assert len(set(tids)) == len(tids)
