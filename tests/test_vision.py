"""Bag OCR (ai.vision): payload validation and failure reporting."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from PIL import Image

from ai.vision import VisionError, analyze_coffee_bag

_VALID = (
    '{"roaster":"Demo","name":"Lot 1","origin":"Ethiopia",'
    '"process":"Washed","roast_level":"Light","roast_date":"2026-05-01"}'
)


class TestVision(unittest.TestCase):
    def test_an_unreadable_image_is_an_error(self) -> None:
        """The failure travels with the call, so concurrent scans cannot swap it."""
        with self.assertRaisesRegex(VisionError, "Failed to read image"):
            analyze_coffee_bag(b"not an image")

    def test_a_picture_too_big_to_unpack_never_reaches_the_model(self) -> None:
        huge = io.BytesIO()
        Image.new("L", (5001, 5000)).save(huge, "PNG")
        with (
            patch("ai.vision.genai.Client") as client,
            self.assertRaises(VisionError),
        ):
            analyze_coffee_bag(huge.getvalue())
        client.assert_not_called()

    def test_the_model_gets_an_upright_jpeg_and_nothing_else(self) -> None:
        exif = Image.Exif()
        exif[0x0112] = 6  # taken with the phone on its side
        exif[0x010F] = "SecretPhone"
        photo = io.BytesIO()
        Image.new("RGB", (400, 300)).save(photo, "JPEG", exif=exif)
        with patch("ai.vision.genai.Client") as client:
            generate = client.return_value.models.generate_content
            generate.return_value.text = _VALID
            analyze_coffee_bag(photo.getvalue())
        _, sent = generate.call_args.kwargs["contents"]
        self.assertEqual(sent.inline_data.mime_type, "image/jpeg")
        seen = Image.open(io.BytesIO(sent.inline_data.data))
        self.assertEqual((seen.format, seen.size), ("JPEG", (300, 400)))
        self.assertEqual(dict(seen.getexif()), {})


class TestWhenTheModelLetsItDown(unittest.TestCase):
    def setUp(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (40, 30)).save(buffer, "JPEG")
        self.photo = buffer.getvalue()

    def _analyze(self, *answers: str | Exception | None) -> tuple[Any, int]:
        """The reading, and how many models it took. One answer per model."""
        replies = [
            answer if isinstance(answer, Exception) else SimpleNamespace(text=answer)
            for answer in answers
        ]
        with (
            patch("ai.vision.GEMINI_MODEL_CANDIDATES", ("a", "b")),
            patch("ai.vision.genai.Client") as client,
        ):
            generate = client.return_value.models.generate_content
            generate.side_effect = replies
            return analyze_coffee_bag(self.photo), generate.call_count

    def test_the_next_model_is_asked_after_an_unusable_answer(self) -> None:
        busy = OSError("503 UNAVAILABLE. This model is experiencing high demand.")
        for bad in (None, "", "not json", '{"name": "Only Name"}', busy):
            with self.subTest(bad=bad):
                reading, asked = self._analyze(bad, _VALID)
                self.assertEqual((reading["name"], asked), ("Lot 1", 2))

    def test_no_usable_answer_is_an_error_with_the_reason(self) -> None:
        with self.assertRaisesRegex(VisionError, "invalid JSON schema"):
            self._analyze("not json", "{}")

    def test_without_an_api_key_it_says_so(self) -> None:
        with (
            patch("ai.vision.genai.Client", side_effect=ValueError("no key")),
            self.assertRaisesRegex(VisionError, "not available"),
        ):
            analyze_coffee_bag(self.photo)


if __name__ == "__main__":
    unittest.main()
