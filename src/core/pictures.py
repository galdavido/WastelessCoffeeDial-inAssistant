"""Make an uploaded picture safe to handle: bounded, upright, and only a picture.

A small file can unpack to hundreds of megabytes, so pictures take turns, and
one with too many pixels is refused from its header. The result is a new JPEG,
without the location and whatever else the phone wrote beside the picture.
"""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageOps

# A JPEG can be unpacked at a fraction of its size; the others cannot.
# 51 and not 50 million: phones call 8160 x 6144 fifty megapixels.
_MAX_PIXELS_JPEG = 51_000_000
_MAX_PIXELS = 25_000_000
# One thread rather than a lock: each thread that unpacked one would keep some
# of that memory for itself afterwards.
_unpacking = ThreadPoolExecutor(1, thread_name_prefix="pictures")


class BadPicture(Exception):
    """Not a picture we can read."""


def clean_jpeg(content: bytes, max_side: int, quality: int = 85) -> bytes:
    return _unpacking.submit(_clean, content, max_side, quality).result()


def _clean(content: bytes, max_side: int, quality: int) -> bytes:
    try:
        with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as opened:
            # Known from the header, before anything is unpacked.
            # An HDR photo is an MPO: a JPEG with a second one behind it.
            jpeg = opened.format in {"JPEG", "MPO"}
            most = _MAX_PIXELS_JPEG if jpeg else _MAX_PIXELS
            if opened.width * opened.height > most:
                raise BadPicture("too many pixels")
            opened.thumbnail((max_side, max_side))
            upright = ImageOps.exif_transpose(opened).convert("RGBA")
        # On white: a page is, and black would swallow its text.
        page = Image.new("RGB", upright.size, "white")
        page.paste(upright, mask=upright)
        out = io.BytesIO()
        page.save(out, "JPEG", quality=quality)
    except BadPicture:
        raise
    except Exception as exc:  # Pillow raises almost anything on a broken file
        raise BadPicture("not a readable picture") from exc
    return out.getvalue()
