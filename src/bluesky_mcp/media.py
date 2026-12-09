"""Files attached to posts: safe access to ``BLUESKY_MEDIA_DIR`` and image processing.

The model names files by path, so every path is untrusted input. A file is read
only if it is a regular file inside the media folder: no ``..``, no symlinks
anywhere below the folder, no devices or pipes.

Images are always decoded and re-encoded with Pillow, never uploaded as they
are. That removes metadata (EXIF camera data and GPS location), applies the EXIF
rotation, scales them to Bluesky's limits and rejects decompression bombs. Only
a few decoders are enabled, which keeps Pillow's attack surface small.

Videos are uploaded as they are, after a size check and a content check (the
type comes from the file's first bytes, not from its name).

Nothing here talks to the network: ``prepare_post`` uses it to build a preview,
and ``publish_post`` uses it again to check that the file has not changed.
"""

from __future__ import annotations

import hashlib
import io
import os
import stat
import unicodedata
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from bluesky_mcp.params import InvalidArgumentError

MAX_IMAGE_INPUT_BYTES = 50_000_000
"""Largest image file read from disk (before scaling)."""
MAX_VIDEO_BYTES = 100_000_000
"""Bluesky's limit for one video."""
MAX_IMAGE_BYTES = 1_000_000
"""Bluesky's limit for one image blob (lexicon ``maxSize``)."""
MAX_IMAGE_SIDE = 2000
"""Longest side after scaling; the Bluesky app does the same."""
MAX_IMAGE_PIXELS = 50_000_000
"""Images with more pixels are refused before decoding (decompression bombs)."""
MAX_IMAGES_PER_POST = 4
ALT_MAX_GRAPHEMES = 2000
"""The Bluesky app's limit for alt text."""

IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
"""The only decoders Pillow may use."""

_JPEG_QUALITIES = (90, 82, 74, 66, 58)
_SCALE_STEP = 0.8
_MAX_SCALE_STEPS = 8
_GPS_IFD = 0x8825

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)  # opening a FIFO must not hang


class MediaError(InvalidArgumentError):
    """A file cannot be attached. The message says why and what to do."""


@dataclass(frozen=True, slots=True)
class MediaFile:
    path: str
    """Path relative to the media folder, as shown to the user."""
    data: bytes
    sha256: str


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    data: bytes
    mime: str
    width: int
    height: int
    sha256: str
    notes: list[str] = field(default_factory=list[str])
    """What was changed, for the preview (metadata removed, scaled, ...)."""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- files ----------------------------------------------------------------------------


def resolve_in_dir(media_dir: Path, path: str) -> tuple[str, Path]:
    """The file's path relative to ``media_dir`` and its real location.

    Accepts a relative path or an absolute path inside the folder. Refuses
    anything that leaves the folder or passes through a symlink.
    """
    if not path.strip() or any(unicodedata.category(c)[0] in "CZ" and c != " " for c in path):
        # Control, format and line-separator characters could change how the
        # path reads in the confirmation question; real file names rarely need them.
        raise MediaError("The file path is empty or has invisible or control characters.")
    # abspath on purpose: it normalizes ".." without following symlinks, which
    # Path.resolve() would do; links are checked separately below.
    configured = Path(os.path.abspath(media_dir))  # noqa: PTH100
    real_base = Path(os.path.realpath(media_dir))
    given = Path(path).expanduser()
    if given.is_absolute():
        absolute = Path(os.path.abspath(given))  # noqa: PTH100
        for base in (configured, real_base):
            if absolute.is_relative_to(base):
                relative = absolute.relative_to(base)
                break
        else:
            raise _outside(path)
    else:
        relative = Path(os.path.normpath(given))
    if relative.parts[:1] == ("..",) or relative.is_absolute():
        raise _outside(path)
    if relative == Path():
        raise MediaError(f"{path!r} is the media folder itself; name a file inside it.")
    candidate = real_base / relative
    if os.path.realpath(candidate) != str(candidate):
        raise MediaError(
            f"{path!r} is or passes through a symbolic link; copy the file into the media "
            "folder instead (links are refused so they cannot point outside it)."
        )
    return relative.as_posix(), candidate


def read_media_file(media_dir: Path, path: str, *, max_bytes: int) -> MediaFile:
    """Read a regular file inside ``media_dir``, at most ``max_bytes`` long."""
    relative, candidate = resolve_in_dir(media_dir, path)
    try:
        fd = os.open(candidate, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK)
    except FileNotFoundError:
        raise MediaError(f"{relative!r} was not found in the media folder.") from None
    except OSError:
        raise MediaError(f"{relative!r} cannot be opened.") from None
    with os.fdopen(fd, "rb", closefd=True) if _is_regular(fd) else _closed(fd, relative) as f:
        size = os.fstat(f.fileno()).st_size
        if size > max_bytes:
            raise MediaError(f"{relative!r} is {_size(size)}; the limit is {_size(max_bytes)}.")
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:  # it grew after fstat
        raise MediaError(f"{relative!r} is larger than {_size(max_bytes)}.")
    if not data:
        raise MediaError(f"{relative!r} is empty.")
    return MediaFile(path=relative, data=data, sha256=sha256_hex(data))


def _is_regular(fd: int) -> bool:
    return stat.S_ISREG(os.fstat(fd).st_mode)


def _closed(fd: int, relative: str) -> io.BufferedReader:
    """Close a descriptor that is not a regular file and refuse it."""
    os.close(fd)
    raise MediaError(f"{relative!r} is not a regular file.")


# --- images ---------------------------------------------------------------------------


def process_image(data: bytes, *, name: str = "the image") -> ProcessedImage:
    """Decode, strip metadata, rotate, scale and re-encode an image for Bluesky.

    Deterministic: the same input bytes give the same output bytes, so
    ``publish_post`` can check the result against the preview.
    """
    notes: list[str] = []
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(data), formats=IMAGE_FORMATS) as im:
                _check_pixels(im, name)
                if getattr(im, "n_frames", 1) > 1:
                    notes.append("animated: only the first frame is posted")
                exif = im.getexif()
                if exif.get_ifd(_GPS_IFD):
                    notes.append("GPS location removed")
                elif exif or "xmp" in im.info or "XML:com.adobe.xmp" in im.info:
                    notes.append("metadata removed")
                im.seek(0)
                im.load()
                frame = ImageOps.exif_transpose(im)
                icc = im.info.get("icc_profile")
        except MediaError:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise MediaError(f"{name} decodes to too many pixels and was refused.") from None
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError, EOFError):
            raise MediaError(
                f"{name} is not a readable image; use JPEG, PNG, WebP or GIF."
            ) from None

    alpha = frame.mode in ("RGBA", "LA", "PA") or (
        frame.mode == "P" and "transparency" in frame.info
    )
    image = frame.convert("RGBA" if alpha else "RGB")
    image.info = {}  # no encoder may copy EXIF, XMP or text chunks from the source
    if max(image.size) > MAX_IMAGE_SIDE:
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
        notes.append(f"scaled to {image.width}x{image.height}")

    for _ in range(_MAX_SCALE_STEPS):
        encoded = _encode(image, alpha=alpha, icc=icc)
        if encoded is not None:
            out, mime = encoded
            if len(out) < len(data) * 0.9 and len(data) > MAX_IMAGE_BYTES:
                notes.append(f"compressed to {_size(len(out))}")
            return ProcessedImage(
                data=out,
                mime=mime,
                width=image.width,
                height=image.height,
                sha256=sha256_hex(out),
                notes=list(dict.fromkeys(notes)),
            )
        size = (max(1, int(image.width * _SCALE_STEP)), max(1, int(image.height * _SCALE_STEP)))
        image = image.resize(size, Image.Resampling.LANCZOS)  # pyright: ignore[reportUnknownMemberType]
        notes = [n for n in notes if not n.startswith("scaled to")]
        notes.append(f"scaled to {image.width}x{image.height}")
    raise MediaError(f"{name} could not be made smaller than {_size(MAX_IMAGE_BYTES)}.")


def _check_pixels(im: Image.Image, name: str) -> None:
    """Refuse huge images from the header, before any pixel is decoded."""
    if im.width * im.height > MAX_IMAGE_PIXELS:
        raise MediaError(
            f"{name} is {im.width}x{im.height} pixels; images over "
            f"{MAX_IMAGE_PIXELS // 1_000_000} megapixels are refused."
        )


def _encode(image: Image.Image, *, alpha: bool, icc: object) -> tuple[bytes, str] | None:
    """The first encoding that fits ``MAX_IMAGE_BYTES``, or ``None``."""
    extra = {"icc_profile": icc} if isinstance(icc, bytes) else {}
    if alpha:
        buf = io.BytesIO()
        image.save(buf, "PNG", optimize=True, **extra)
        if buf.tell() <= MAX_IMAGE_BYTES:
            return buf.getvalue(), "image/png"
        for quality in _JPEG_QUALITIES:
            buf = io.BytesIO()
            image.save(buf, "WEBP", quality=quality, method=4, **extra)
            if buf.tell() <= MAX_IMAGE_BYTES:
                return buf.getvalue(), "image/webp"
        return None
    for quality in _JPEG_QUALITIES:
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=quality, optimize=True, **extra)
        if buf.tell() <= MAX_IMAGE_BYTES:
            return buf.getvalue(), "image/jpeg"
    return None


# --- videos ---------------------------------------------------------------------------


def sniff_video(data: bytes) -> str | None:
    """The video type from the first bytes, or ``None`` if it is not a video."""
    head = data[:16]
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand.startswith((b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1")):
            return None  # still images in an ISO container (AVIF, HEIC)
        return "video/quicktime" if brand == b"qt  " else "video/mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    if head[:4] in (b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3"):
        return "video/mpeg"
    return None


def video_mime(data: bytes, *, name: str = "the video") -> str:
    """The video type from its first bytes; refuses anything else."""
    mime = sniff_video(data)
    if mime is None:
        raise MediaError(f"{name} is not a supported video; use MP4, MOV, WebM or MPEG.")
    return mime


# --- helpers --------------------------------------------------------------------------


def _outside(path: str) -> MediaError:
    return MediaError(f"{path!r} is outside the media folder (BLUESKY_MEDIA_DIR).")


def _size(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1_000:
        return f"{n / 1_000:.0f} KB"
    return f"{n} B"


def human_size(n: int) -> str:
    """File size for previews and confirmations."""
    return _size(n)


# --- what the tools use -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MediaConfig:
    folder: Path | None = None
    """``BLUESKY_MEDIA_DIR``; ``None`` turns attachments off."""
    require_alt: bool = True
    """``BLUESKY_REQUIRE_ALT``: refuse images and videos without alt text."""

    def require_folder(self) -> Path:
        if self.folder is None:
            raise MediaError(
                "Attaching files is off. Set BLUESKY_MEDIA_DIR to the folder that holds "
                "the files (see Configuration in the README)."
            )
        return self.folder


def load_image(config: MediaConfig, path: str) -> tuple[MediaFile, ProcessedImage]:
    """Read and process an image from the media folder (blocking: run in a thread)."""
    source = read_media_file(config.require_folder(), path, max_bytes=MAX_IMAGE_INPUT_BYTES)
    return source, process_image(source.data, name=repr(source.path))


def load_video(config: MediaConfig, path: str) -> tuple[MediaFile, str]:
    """Read a video from the media folder and check its type (blocking)."""
    source = read_media_file(config.require_folder(), path, max_bytes=MAX_VIDEO_BYTES)
    return source, video_mime(source.data, name=repr(source.path))


def load_media(config: MediaConfig, path: str) -> tuple[MediaFile, ProcessedImage | str]:
    """Read an image or a video, told apart by content, not by file name (blocking).

    Returns the source file and either the processed image or the video type.
    """
    source = read_media_file(config.require_folder(), path, max_bytes=MAX_VIDEO_BYTES)
    mime = sniff_video(source.data)
    if mime is not None:
        return source, mime
    if len(source.data) > MAX_IMAGE_INPUT_BYTES:
        raise MediaError(
            f"{source.path!r} is {_size(len(source.data))}; images over "
            f"{_size(MAX_IMAGE_INPUT_BYTES)} are refused."
        )
    return source, process_image(source.data, name=repr(source.path))
