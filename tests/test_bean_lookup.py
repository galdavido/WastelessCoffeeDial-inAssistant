"""The nightly lookup: what it believes, what it may write, where it may go."""

from __future__ import annotations

import json
import os
import threading
import unittest
from datetime import datetime
from typing import Any
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from _db import DatabaseTestCase, Seeded
from ai import web_lookup
from ai.web_lookup import (
    Answer,
    Fact,
    Finding,
    decide,
    excerpt_for,
    is_roasters_own,
    level_in,
    look_up,
    process_in,
    search,
    supported_value,
)
from ai.web_tools import (
    EnginesRefused,
    LookupUnavailable,
    parse_page,
    require_public,
)
from core import bean_lookup
from core.bean_lookup import lookup_enabled, run, run_with_model, seconds_until


class TestReadingAPhrase(unittest.TestCase):
    def test_levels_in_hungarian_and_english(self) -> None:
        for phrase, level in (
            ("Pörkölés: világos", "Light"),
            ("Közepesen sötét (Medium-Dark)", "Medium-Dark"),
            ("Közepes-Sötét", "Medium-Dark"),
            ("közepes pörkölés", "Medium"),
            ("medium-light roast", "Medium-Light"),
        ):
            self.assertEqual(level_in(phrase), level, phrase)

    def test_several_levels_or_none_is_no_answer(self) -> None:
        # The first is a real shop's filter widget with its labels run together.
        for phrase in ("SötétKözepesen sötét", "light / dark", "delightful", ""):
            self.assertIsNone(level_in(phrase), phrase)

    def test_processes(self) -> None:
        self.assertEqual(process_in("Száraz (naturál)"), "Natural")
        self.assertEqual(process_in("Natural / Dry"), "Natural")
        self.assertEqual(process_in("Mosott (washed)"), "Washed")
        self.assertIsNone(process_in("mosott vagy naturál"))

    def test_a_quote_must_be_on_the_page_and_on_topic(self) -> None:
        page = "Testesség: medium body\n" + "x " * 60 + "\nPörkölés: világos"
        self.assertEqual(supported_value("roast_level", "világos", page), "Light")
        self.assertIsNone(supported_value("roast_level", "medium body", page))
        self.assertIsNone(supported_value("roast_level", "dark roast", page))
        self.assertIsNone(supported_value("process", "honey", "Notes of honey"))

    def test_a_labelled_line_outranks_the_rest_of_a_shop_page(self) -> None:
        # Utopia Coffee's page: a menu, a scale, categories, another coffee.
        page = (
            "Medium Pörkölés5\nPörkölési szint\nVilágosKözepesSötét\n"
            "Pörkölési dátum2026. 12. 01.\n"
            "Kategóriák: Szemes Kávé, Világos Pörkölés\n"
            "Bean On Optimum\nKözepes pörkölés"
        )
        self.assertIsNone(supported_value("roast_level", "Közepes", page))
        self.assertEqual(supported_value("roast_level", "Világos", page), "Light")

    def test_a_label_need_not_be_quoted_exactly(self) -> None:
        page = "Feldolgozás: mosott\nPörkölési profil: világos"
        self.assertEqual(
            supported_value("roast_level", "Pörkölés: világos", page), "Light"
        )


class TestWhosePage(unittest.TestCase):
    def test_the_roasters_own_site(self) -> None:
        self.assertTrue(is_roasters_own("https://www.avxcafe.hu/x", "AVX"))
        self.assertTrue(
            is_roasters_own("https://twentyeight.hu/", "Twenty Eight by Hernyák Gábor")
        )
        self.assertFalse(
            is_roasters_own("https://beans.hu/", "Bean On Coffee Roastery")
        )

    def test_another_roasters_coffee_of_the_same_name_is_ignored(self) -> None:
        page = parse_page(
            "https://shop.hu/nicaragua-matagalpa",
            "<h1>Nicaragua Matagalpa</h1><p>Pörkölés: sötét</p>",
        )
        self.assertIsNone(excerpt_for(page, "Bean On Roastery", "Nicaragua Matagalpa"))

    def test_a_shops_category_page_is_not_read(self) -> None:
        markup = "<h1>Kávék</h1><p>AVX Brazil Santos</p><p>Pörkölés: sötét</p>"
        shop = parse_page("https://shop.hu/kavek", markup)
        self.assertIsNone(excerpt_for(shop, "AVX", "Brazil Santos"))
        own = parse_page("https://avxcafe.hu/kavek", markup)
        self.assertIn("sötét", excerpt_for(own, "AVX", "Brazil Santos") or "")

    def test_scripts_are_not_text(self) -> None:
        page = parse_page("https://a.hu", "<script>dark roast</script><p>Hi</p>")
        self.assertEqual(page.text, "Hi")

    def test_only_public_web_addresses_are_fetched(self) -> None:
        for url in (
            "http://127.0.0.1/",
            "http://192.168.50.202/",
            "http://169.254.169.254/",
            "http://[::1]/",
            "file:///etc/passwd",
            "http://1.1.1.1:5432/",
        ):
            with self.assertRaises(ValueError, msg=url):
                require_public(url)
        require_public("https://1.1.1.1/")


def found(url: str, level: str, own: bool = False) -> Finding:
    return Finding(url, own, {"roast_level": level})


class TestDeciding(unittest.TestCase):
    def _value(self, *findings: Finding) -> str | None:
        answer = decide("roast_level", findings)
        return answer.value if answer else None

    def test_one_shop_is_not_enough_and_one_site_is_one_shop(self) -> None:
        self.assertIsNone(self._value(found("https://a.hu/1", "Light")))
        self.assertIsNone(
            self._value(
                found("https://a.hu/1", "Light"), found("https://www.a.hu/2", "Light")
            )
        )
        self.assertEqual(
            self._value(
                found("https://a.hu/1", "Light"), found("https://b.hu/1", "Light")
            ),
            "Light",
        )

    def test_disagreement_is_no_answer(self) -> None:
        self.assertIsNone(
            self._value(
                found("https://a.hu", "Medium"),
                found("https://b.hu", "Medium"),
                found("https://c.hu", "Medium-Dark"),
            )
        )

    def test_the_roaster_outranks_the_shops(self) -> None:
        self.assertEqual(
            self._value(
                found("https://a.hu", "Medium"),
                found("https://roaster.hu", "Dark", own=True),
            ),
            "Dark",
        )

    def test_the_model_alone_cannot_put_a_value_in(self) -> None:
        page = parse_page("https://avxcafe.hu/kasese", "<h1>Kasese</h1><p>roast</p>")
        quotes: dict[Fact, str] = {"roast_level": "dark roast", "process": "DROP TABLE"}
        with (
            patch.object(web_lookup, "search", return_value=[page.url]),
            patch.object(web_lookup, "fetch_page", return_value=page),
            patch.object(web_lookup, "read_quotes", return_value=quotes),
        ):
            self.assertEqual(look_up("AVX", "Kasese"), {})


class TestLookingUp(unittest.TestCase):
    """From a question to an answer, with the web and the model scripted."""

    PAGE = parse_page(
        "https://avxcafe.hu/kasese",
        "<h1>Kasese</h1><p>Pörkölés: világos</p><p>Feldolgozás: mosott</p>",
    )

    def _look_up(self, *replies: str | Exception) -> tuple[dict[Fact, Answer], int]:
        """The answers, and how often the model was asked."""
        with (
            patch.object(web_lookup, "search_web", return_value=[self.PAGE.url]),
            patch.object(web_lookup, "fetch_page", return_value=self.PAGE),
            patch.object(web_lookup, "ask_model", side_effect=replies) as model,
        ):
            return look_up("AVX", "Kasese"), model.call_count

    @staticmethod
    def _reply(about_it: bool = True) -> str:
        return json.dumps(
            {
                "describes_this_coffee": about_it,
                "roast_level": "Pörkölés: világos",
                "process": "Feldolgozás: mosott",
            }
        )

    def test_the_roasters_own_page_is_believed(self) -> None:
        answers, _ = self._look_up(self._reply())
        self.assertEqual(
            answers,
            {
                "roast_level": Answer("Light", self.PAGE.url),
                "process": Answer("Washed", self.PAGE.url),
            },
        )

    def test_another_coffees_page_or_a_garbled_answer_says_nothing(self) -> None:
        for reply in (self._reply(about_it=False), "", "not json"):
            self.assertEqual(self._look_up(reply)[0], {}, reply)

    def test_the_model_gets_one_second_chance(self) -> None:
        down = LookupUnavailable("restarting")
        answers, asked = self._look_up(down, self._reply())
        self.assertEqual((len(answers), asked), (2, 2))
        with self.assertRaises(LookupUnavailable):
            self._look_up(down, down)


class TestSearching(unittest.TestCase):
    def _search(self, *results: list[str] | Exception) -> tuple[list[str], list[str]]:
        """The addresses found, and what was asked."""
        with patch.object(web_lookup, "search_web", side_effect=results) as asked:
            return search("AVX", "Kasese"), [c.args[0] for c in asked.call_args_list]

    def test_the_roasters_own_site_is_searched_too_and_comes_first(self) -> None:
        found, asked = self._search(
            ["https://shop.hu/1", "https://avxcafe.hu/"],
            ["https://shop.hu/1", "https://shop.hu/2"],
            ["https://avxcafe.hu/kasese"],
        )
        self.assertEqual(asked[-1], "site:avxcafe.hu Kasese")
        self.assertEqual(
            found,
            [
                "https://avxcafe.hu/",
                "https://avxcafe.hu/kasese",
                "https://shop.hu/1",
                "https://shop.hu/2",
            ],
        )

    def test_one_refused_query_is_not_the_end(self) -> None:
        refused = EnginesRefused("blocked")
        self.assertEqual(self._search(refused, ["https://a.hu"])[0], ["https://a.hu"])
        # Refused every time: the coffee stays due, rather than "not found".
        with self.assertRaises(EnginesRefused):
            self._search(refused, refused)


class TestTheSchedule(unittest.TestCase):
    def test_next_run_is_tonight_or_tomorrow(self) -> None:
        zone = ZoneInfo("Europe/Budapest")
        at = datetime(2026, 12, 27, 2, 20, tzinfo=zone)
        self.assertEqual(seconds_until(3, at), 3600)
        self.assertEqual(seconds_until(3, at.replace(hour=3)), 86400)

    def test_it_is_off_unless_switched_on(self) -> None:
        urls = {"WCDA_SEARXNG_URL": "http://s", "WCDA_OLLAMA_URL": "http://o"}
        with patch.dict(os.environ, {**urls, "WCDA_BEAN_LOOKUP": ""}):
            self.assertFalse(lookup_enabled())
            self.assertIsNone(bean_lookup.start_nightly())
        with patch.dict(os.environ, {**urls, "WCDA_BEAN_LOOKUP": "1"}):
            self.assertTrue(lookup_enabled())

    def test_a_bad_night_does_not_end_the_nights(self) -> None:
        nights: list[int] = []
        finished = threading.Event()

        def night() -> int:
            nights.append(len(nights))
            if len(nights) == 1:
                raise LookupUnavailable("down")
            if len(nights) == 2:
                raise RuntimeError("a bug")
            finished.set()
            return 0

        def wait(*_: object) -> float:
            return 0 if len(nights) < 3 else 60

        with (
            patch.object(bean_lookup, "lookup_enabled", return_value=True),
            patch.object(bean_lookup, "seconds_until", wait),
            patch.object(bean_lookup, "run_with_model", night),
            self.assertLogs("wcda.lookup", "WARNING") as logs,
        ):
            stop = bean_lookup.start_nightly()
            assert stop is not None
            self.addCleanup(stop.set)
            self.assertTrue(finished.wait(10))
        self.assertEqual([r.levelname for r in logs.records], ["WARNING", "ERROR"])

    def test_the_model_is_let_go_even_after_a_failure(self) -> None:
        release = Mock()
        with (
            patch.object(bean_lookup, "prepare_model"),
            patch.object(bean_lookup, "release_model", release),
            patch.object(bean_lookup, "run", side_effect=RuntimeError("a bug")),
            self.assertRaises(RuntimeError),
        ):
            run_with_model()
        release.assert_called_once()
        self.assertFalse(bean_lookup.model_lock.locked())


class TestWriting(DatabaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.seeded = Seeded(self.api.owner)
        self._set(roast_level="Unknown", process="Natural", roaster="AVX")
        self.asked: list[str] = []

    def _set(self, **fields: Any) -> None:
        from database.database import SessionLocal
        from database.models import Bean

        with SessionLocal() as db:
            bean = db.get(Bean, self.seeded.bean_id)
            for field, value in fields.items():
                setattr(bean, field, value)
            db.commit()

    def _bean(self) -> Any:
        from database.database import SessionLocal
        from database.models import Bean

        with SessionLocal() as db:
            return db.get(Bean, self.seeded.bean_id)

    def _run(self, level: str | None = "Light", **options: Any) -> int:
        def find(_roaster: str, name: str) -> dict[Fact, Answer]:
            self.asked.append(name)
            if level is None:
                return {}
            url = "https://avxcafe.hu/b"
            return {
                "roast_level": Answer(level, url),
                "process": Answer("Washed", url),
            }

        return run(find=find, owner=self.api.owner, **options)

    def _edit(self, **fields: str) -> None:
        bean = self._bean()
        body = {
            "roaster": bean.roaster,
            "name": bean.name,
            "origin": bean.origin,
            "process": bean.process,
            "roast_level": bean.roast_level,
            **fields,
        }
        self.ok(self.api.put(f"/api/logs/{bean.id}", json=body))

    def _sources(self) -> dict[str, str]:
        return self.ok(self.api.get("/api/logs"))["entries"][0]["looked_up"]

    def test_it_fills_the_gap_and_nothing_else(self) -> None:
        self.assertEqual(self._run(), 1)
        bean = self._bean()
        self.assertEqual((bean.roast_level, bean.roast_level_ord), ("Light", 1))
        self.assertEqual(bean.process, "Natural")
        self.assertEqual(self._sources(), {"roast_level": "https://avxcafe.hu/b"})

    def test_a_dry_run_writes_nothing(self) -> None:
        self.assertEqual(self._run(dry_run=True), 0)
        self.assertEqual(self._bean().roast_level, "Unknown")
        self.assertIsNone(self._bean().looked_up_at)

    def test_an_unusual_label_the_user_typed_is_not_a_gap(self) -> None:
        self._set(roast_level="Omni")
        self.assertEqual(self._run(), 0)
        self.assertEqual(self.asked, [])

    def test_without_a_roaster_or_a_name_there_is_nothing_to_search(self) -> None:
        for blank in ({"roaster": "Unknown"}, {"roaster": "AVX", "name": ""}):
            self._set(**blank)
            self.assertEqual(self._run(), 0)
        self.assertEqual(self.asked, [])

    def test_a_fruitless_search_waits_two_weeks(self) -> None:
        self._run(None)
        self._run(None)
        self.assertEqual(self.asked, ["B"])
        # A corrected name is a new question.
        self._edit(name="Better name")
        self._run(None)
        self.assertEqual(self.asked, ["B", "Better name"])

    def test_the_users_correction_is_final(self) -> None:
        self._run()
        self._edit(origin="Peru")
        self.assertIn("roast_level", self._sources())
        self._edit(roast_level="Unknown")
        self.assertEqual(self._sources(), {})
        self.assertEqual(self._run(everything=True), 0)
        self.assertEqual(self._bean().roast_level, "Unknown")

    def test_a_dead_service_leaves_the_coffee_due(self) -> None:
        def down(*_: str) -> dict[Fact, Answer]:
            raise LookupUnavailable("down")

        with self.assertRaises(LookupUnavailable):
            run(find=down, owner=self.api.owner)
        self.assertIsNone(self._bean().looked_up_at)


if __name__ == "__main__":
    unittest.main()
