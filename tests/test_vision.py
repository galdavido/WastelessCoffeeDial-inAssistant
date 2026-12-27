"""Bag OCR (ai.vision): payload validation and failure reporting."""

from __future__ import annotations

import io
import unittest
from unittest.mock import patch

from PIL import Image

from ai.vision import _parse_coffee_data_response  # pyright: ignore[reportPrivateUsage]

_VALID = (
    '{"roaster":"Demo","name":"Lot 1","origin":"Ethiopia",'
    '"process":"Washed","roast_level":"Light","roast_date":"2026-05-01"}'
)


class TestVision(unittest.TestCase):
    def test_parse_coffee_data_response_validates_payload(self) -> None:
        invalid_json = '{"name":"Only Name"}'

        parsed_valid = _parse_coffee_data_response(_VALID)
        parsed_invalid = _parse_coffee_data_response(invalid_json)

        assert parsed_valid is not None
        self.assertEqual(parsed_valid["origin"], "Ethiopia")
        self.assertIsNone(parsed_invalid)

    def test_an_unreadable_image_raises_rather_than_setting_shared_state(self) -> None:
        """The failure travels with the call, so concurrent scans cannot swap it."""
        import ai.vision as vision

        with self.assertRaises(vision.VisionError) as ctx:
            vision.analyze_coffee_bag(b"not an image")
        self.assertIn("Failed to read image", str(ctx.exception))
        self.assertFalse(hasattr(vision, "get_last_vision_error"))

    def test_a_picture_too_big_to_unpack_never_reaches_the_model(self) -> None:
        import ai.vision as vision

        huge = io.BytesIO()
        Image.new("L", (5001, 5000)).save(huge, "PNG")
        with (
            patch("ai.vision.genai.Client") as client,
            self.assertRaises(vision.VisionError),
        ):
            vision.analyze_coffee_bag(huge.getvalue())
        client.assert_not_called()

    def test_the_model_gets_an_upright_jpeg_and_nothing_else(self) -> None:
        import ai.vision as vision

        exif = Image.Exif()
        exif[0x0112] = 6  # taken with the phone on its side
        exif[0x010F] = "SecretPhone"
        photo = io.BytesIO()
        Image.new("RGB", (400, 300)).save(photo, "JPEG", exif=exif)
        with patch("ai.vision.genai.Client") as client:
            generate = client.return_value.models.generate_content
            generate.return_value.text = _VALID
            vision.analyze_coffee_bag(photo.getvalue())
        _, sent = generate.call_args.kwargs["contents"]
        self.assertEqual(sent.inline_data.mime_type, "image/jpeg")
        seen = Image.open(io.BytesIO(sent.inline_data.data))
        self.assertEqual((seen.format, seen.size), ("JPEG", (300, 400)))
        self.assertEqual(dict(seen.getexif()), {})


if __name__ == "__main__":
    unittest.main()
