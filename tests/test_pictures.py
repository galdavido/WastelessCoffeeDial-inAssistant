"""Which pictures are too big, which only look it, and where they are kept."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from core.pictures import BadPicture, clean_jpeg
from core.uploads import uploads_dir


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


class TestWhereTheyAreKept(unittest.TestCase):
    def test_a_folder_that_cannot_be_made_is_not_the_end(self) -> None:
        """The container is read-only apart from its volume."""
        with tempfile.TemporaryDirectory() as root:
            blocked = Path(root, "a file")
            blocked.touch()
            wanted = {"LOG_IMAGES_DIR": str(blocked / "photos")}
            with patch.dict(os.environ, wanted):
                with patch("tempfile.gettempdir", return_value=root):
                    self.assertEqual(
                        uploads_dir.__wrapped__(), Path(root, "wcda_log_images")
                    )
                with patch("tempfile.gettempdir", return_value=str(blocked)):
                    self.assertIsNone(uploads_dir.__wrapped__())


if __name__ == "__main__":
    unittest.main()
