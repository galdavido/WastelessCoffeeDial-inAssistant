"""What a web page may be believed to say about a grinder or a machine."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest.mock import patch

from ai import gear_specs
from ai.gear_specs import (
    Spec,
    SpecFinding,
    Value,
    believe,
    look_up_gear,
    values_in,
)
from ai.web_tools import Page

NOTHING: dict[Spec, Value] = {}

QUOTES: list[tuple[str, dict[Spec, Value]]] = [
    (
        "each click moves the burr by 0.008mm/8 microns",
        {"grind_um_per_click": 8},
    ),
    ("8 µm per click", {"grind_um_per_click": 8}),
    ("12,5 microns per step", {"grind_um_per_click": 12.5}),
    ("10 clicks", NOTHING),
    ("195", NOTHING),
    ("about five numbers", NOTHING),
    ("espresso particles are 30 microns", NOTHING),
    ("13 to 33 microns per step", NOTHING),
    ("3 clicks are 48 microns", NOTHING),
    ("stepless, 10 microns", NOTHING),
    ("Dial range 0 – 40", {"grind_min_clicks": 0, "grind_max_clicks": 40}),
    ("settings from 1 to 40", {"grind_min_clicks": 1, "grind_max_clicks": 40}),
    ("Dial range 0.0 rotations – 24.0 rotations", NOTHING),
    ("dial range 0 - 24 rotations", NOTHING),
    ("espresso setting 5 to 10", NOTHING),
    ("espresso settings 0 to 12", NOTHING),
    ("40mm conical steel burrs", {"burr_type": "conical"}),
    ("55 mm flat burrs", {"burr_type": "flat"}),
    ("available with flat or conical burrs", NOTHING),
    ("a flat 10% discount", NOTHING),
    ("double basket: 14 g", {"basket_size_g": 14}),
    ("single basket 9 g, double basket 14 g", NOTHING),
    ("14 g in the cup from the double basket", NOTHING),
    ("32 g basket yield", NOTHING),
    ("brew temperature 90–96 °C", {"temp_min_c": 90, "temp_max_c": 96}),
    (
        "brewing temperature between 88°C and 96°C",
        {"temp_min_c": 88, "temp_max_c": 96},
    ),
    ("194–205 °F brew temperature", NOTHING),
    ("milk is best at 55 °C", NOTHING),
    ("brew temperature 92 °C", NOTHING),
    ("92", NOTHING),
    ("adjustable brew temperature", {"temp_controllable": True}),
    ("the brew temperature cannot be adjusted", NOTHING),
    ("you can adjust the brew temperature", {"temp_controllable": True}),
    ("you can't adjust the brew temperature", NOTHING),
    ("PID temperature control", NOTHING),
    ("Dial range: 0-40 clicks per rotation", NOTHING),
    ("settings 0-40 per revolution", NOTHING),
    ("each full turn has settings 0-40", NOTHING),
    ("20 microns per 2 clicks", NOTHING),
    ("every two clicks move 20 microns", NOTHING),
    ("4 microns per half click", NOTHING),
    (
        "8 microns per click 90 clicks per rotation",
        {"grind_um_per_click": 8},
    ),
    ("58 mm portafilter. grind 18 g of coffee", NOTHING),
    ("58 mm portafilter, 18 g of coffee", NOTHING),
    ("double basket included. Grind 18 g", NOTHING),
    ("adjustable brew temperature is not available", NOTHING),
    ("it lacks an adjustable brew temperature", NOTHING),
]


class TestReadingAQuote(unittest.TestCase):
    def test_what_a_quote_states(self) -> None:
        for quote, expected in QUOTES:
            with self.subTest(quote=quote):
                self.assertEqual(values_in(quote, quote), expected)

    def test_a_quote_must_be_on_the_page(self) -> None:
        self.assertEqual(values_in("8 µm per click", "Free delivery"), NOTHING)
        self.assertEqual(values_in("", "Free delivery"), NOTHING)

    def test_the_words_around_a_short_quote_count(self) -> None:
        """The model often quotes the number and leaves the label behind."""
        page = "Grind\nEach click is\n8 microns of burr travel"
        self.assertEqual(values_in("8 microns", page), {"grind_um_per_click": 8})
        self.assertEqual(
            values_in("0 to 12", "Settings for espresso: 0 to 12 on the dial"), NOTHING
        )

    def test_what_follows_a_quote_can_change_it(self) -> None:
        """The model quotes the good half of a sentence as readily as all of it."""
        for quote, page in (
            ("Dial range: 0-40 clicks", "Dial range: 0-40 clicks per rotation"),
            ("settings 0-40", "settings 0-40 per revolution"),
            ("20 microns", "steps: 20 microns per 2 clicks"),
            ("18 g", "Comes with a basket. 18 g of coffee"),
            (
                "adjustable brew temperature",
                "adjustable brew temperature is not available",
            ),
        ):
            with self.subTest(page=page):
                self.assertEqual(values_in(quote, page), NOTHING)

    def test_the_next_sentence_does_not_count(self) -> None:
        page = "Settings run from 0 to 40. One rotation is 20 clicks."
        self.assertEqual(
            values_in("Settings run from 0 to 40", page),
            {"grind_min_clicks": 0, "grind_max_clicks": 40},
        )


def finding(url: str, own: bool = False, **values: Any) -> SpecFinding:
    return SpecFinding(url, own, values)  # type: ignore[arg-type]


class TestBelieving(unittest.TestCase):
    def test_the_makers_own_word_beats_two_shops(self) -> None:
        answer = believe(
            [
                finding("https://a.com/1", grind_um_per_click=10.0),
                finding("https://b.com/1", grind_um_per_click=10.0),
                finding("https://maker.com/x", own=True, grind_um_per_click=8.0),
            ]
        )["grind_um_per_click"]
        self.assertEqual((answer.value, answer.single_source), (8.0, False))
        self.assertEqual(answer.source_url, "https://maker.com/x")

    def test_two_sites_agreeing_are_enough(self) -> None:
        answer = believe(
            [
                finding("https://a.com/1", burr_type="flat"),
                finding("https://b.com/1", burr_type="flat"),
            ]
        )["burr_type"]
        self.assertFalse(answer.single_source)

    def test_one_site_is_marked_however_many_pages_it_has(self) -> None:
        answer = believe(
            [
                finding("https://a.com/1", burr_type="flat"),
                finding("https://www.a.com/2", burr_type="flat"),
            ]
        )["burr_type"]
        self.assertTrue(answer.single_source)

    def test_disagreement_is_no_answer(self) -> None:
        self.assertEqual(
            believe(
                [
                    finding("https://a.com/1", grind_um_per_click=12.7),
                    finding("https://b.com/1", grind_um_per_click=20.0),
                    finding("https://c.com/1", grind_um_per_click=20.0),
                ]
            ),
            {},
        )


class TestLookingUp(unittest.TestCase):
    def _look_up(self, page: Page, reading: dict[str, Any], model: str) -> Any:
        self.asked = 0

        def ask(_prompt: str, _schema: Any) -> str:
            self.asked += 1
            return json.dumps({"is_this_product": True, **reading})

        with (
            patch.object(gear_specs, "search_web", return_value=[page.url]),
            patch.object(gear_specs, "fetch_page", return_value=page),
            patch.object(gear_specs, "ask_model", side_effect=ask),
        ):
            return look_up_gear("grinder", "Baratza", model)

    def test_a_page_is_read_and_its_source_kept(self) -> None:
        page = Page(
            "https://shop.com/encore-esp",
            "Baratza Encore ESP",
            "Settings run from 0 to 40.\n40mm conical burrs",
        )
        found = self._look_up(
            page,
            {
                "dial_range": "0 to 40",
                "microns_per_click": "",
                "burrs": "40mm conical burrs",
            },
            "Encore ESP",
        )
        self.assertEqual(found["grind_max_clicks"].value, 40)
        self.assertEqual(found["burr_type"].source_url, page.url)
        self.assertTrue(found["burr_type"].single_source)

    def test_a_page_about_another_model_is_not_read(self) -> None:
        page = Page("https://shop.com/encore", "Baratza Encore", "conical burrs")
        self.assertEqual(
            self._look_up(page, {"burrs": "conical burrs"}, "Encore ESP"), {}
        )
        self.assertEqual(self.asked, 0)

    def test_the_model_alone_cannot_put_a_value_in(self) -> None:
        page = Page("https://shop.com/x", "Baratza Encore ESP", "Conical burrs.")
        found = self._look_up(
            page,
            {"dial_range": "0 to 40", "microns_per_click": "8 µm per click"},
            "Encore ESP",
        )
        self.assertEqual(found, {})

    def test_a_plus_is_another_model(self) -> None:
        page = Page("https://shop.com/k", "Baratza K", "conical burrs")
        plus = Page("https://shop.com/k", "Baratza K+", "conical burrs")
        reading = {"burrs": "conical burrs"}
        self.assertEqual(self._look_up(page, reading, "K+"), {})
        self.assertIn("burr_type", self._look_up(plus, reading, "K+"))

    def test_only_the_makers_own_site_speaks_for_the_maker(self) -> None:
        for site, single in (("baratzaparts.com", True), ("www.baratza.com", False)):
            with self.subTest(site=site):
                page = Page(f"https://{site}/x", "Baratza Encore", "conical burrs")
                found = self._look_up(page, {"burrs": "conical burrs"}, "Encore")
                self.assertEqual(found["burr_type"].single_source, single)

    def test_the_prompt_offers_no_value_to_repeat(self) -> None:
        """Asked about a page that did not say, the model gave the prompt's own
        examples back, and a common one could be on the page by chance."""
        for kind, questions in gear_specs._QUESTIONS.items():  # pyright: ignore[reportPrivateUsage]
            for question in questions.values():
                self.assertNotRegex(question, r"\d|conical|flat", kind)

    def test_a_page_the_model_says_is_a_variant_is_dropped(self) -> None:
        page = Page("https://shop.com/x", "Baratza Encore ESP", "Conical burrs.")
        found = self._look_up(
            page,
            {"burrs": "Conical burrs", "is_this_product": False},
            "Encore",
        )
        self.assertEqual(found, {})


if __name__ == "__main__":
    unittest.main()
