"""Which pictures are too big, and which only look it."""

from __future__ import annotations

import io
import unittest

from PIL import Image

from core.pictures import BadPicture, clean_jpeg


def _picture(width: int, height: int, kind: str) -> bytes:
    out = io.BytesIO()
    page = Image.new("L", (width, height))
    if kind == "MPO":
        page.save(out, "MPO", save_all=True, append_images=[Image.new("L", (8, 8))])
    else:
        page.save(out, kind)
    return out.getvalue()


class TestPictureLimits(unittest.TestCase):
    def test_a_phone_at_full_resolution_is_fine(self) -> None:
        # MPO is what an HDR photo calls itself: a JPEG with a second one behind.
        for kind in ("JPEG", "MPO"):
            with self.subTest(kind):
                small = clean_jpeg(_picture(8160, 6144, kind), 100)
                self.assertEqual(Image.open(io.BytesIO(small)).size, (100, 75))

    def test_more_than_that_is_not(self) -> None:
        for kind, width, height in (
            ("JPEG", 9000, 6144),
            ("MPO", 9000, 6144),
            ("PNG", 5001, 5000),
            ("WEBP", 5001, 5000),
        ):
            with self.subTest(kind), self.assertRaises(BadPicture):
                clean_jpeg(_picture(width, height, kind), 100)


if __name__ == "__main__":
    unittest.main()
