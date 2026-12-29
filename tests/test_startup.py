"""What happens between the container starting and the first request.

The other tests use the app without its lifespan, so this is the only place
where a startup that cannot finish would be noticed before a deploy.
"""

from __future__ import annotations

import os
import threading
import unittest
from typing import Any, cast
from unittest.mock import patch

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from _db import MigrationTestCase, require_database
from core import db_bootstrap, gear_lookup
from core.admin_db import warn_if_half_configured
from core.db_bootstrap import run_migrations, seed_baseline_equipment
from database.models import Base, Equipment

SECRET = "s" * 32


class TestTheAppStarts(unittest.TestCase):
    def setUp(self) -> None:
        require_database()

    def test_it_serves_and_leaves_no_thread_behind(self) -> None:
        from core.web_server import app

        accounts = {
            "WCDA_AUTH_MODE": "accounts",
            "WCDA_AUTH_SECRET": SECRET,
            "WCDA_MAIL": "log",
            "WCDA_INVITED_EMAILS": "*",
        }
        single = {"WCDA_AUTH_MODE": "single"}
        # Nothing listens there, and what other tests left queued stays so.
        lookups = {
            "WCDA_BEAN_LOOKUP": "1",
            "WCDA_GEAR_LOOKUP": "1",
            "WCDA_SEARXNG_URL": "http://127.0.0.1:1",
            "WCDA_OLLAMA_URL": "http://127.0.0.1:1",
        }
        for env, expected in (
            ({**single, **lookups}, {"bean-lookup", "gear-lookup"}),
            (accounts, {"housekeeping"}),
        ):
            before = set(threading.enumerate())
            with (
                self.subTest(mode=env["WCDA_AUTH_MODE"]),
                patch.dict(os.environ, env),
                patch.object(gear_lookup, "_work_off"),
            ):
                with TestClient(app) as client:
                    self.assertEqual(client.get("/healthz").status_code, 200)
                    started = {
                        t
                        for t in set(threading.enumerate()) - before
                        if t.name in {"bean-lookup", "gear-lookup", "housekeeping"}
                    }
                self.assertEqual({t.name for t in started}, expected)
                # Its idle wait ends by itself after a while; no need to sit it out.
                gear_lookup._wake.set()  # pyright: ignore[reportPrivateUsage]
                for thread in started:
                    thread.join(10)
                    self.assertFalse(thread.is_alive(), thread.name)

    def test_a_dashboard_without_a_token_is_warned_about(self) -> None:
        url = {"WCDA_ADMIN_DATABASE_URL": "postgresql://x/y"}
        with (
            patch.dict(os.environ, {**url, "WCDA_ADMIN_TOKEN": ""}),
            self.assertLogs("wcda.admin", "WARNING"),
        ):
            warn_if_half_configured()
        with (
            patch.dict(os.environ, {**url, "WCDA_ADMIN_TOKEN": "t"}),
            self.assertNoLogs("wcda.admin", "WARNING"),
        ):
            warn_if_half_configured()


class TestWaitingForTheDatabase(unittest.TestCase):
    def _run(self, *outcomes: Exception | None) -> int:
        """How many times it slept."""
        with (
            patch.object(db_bootstrap.command, "upgrade", side_effect=outcomes),
            patch.object(db_bootstrap.time, "sleep") as sleep,
        ):
            run_migrations(retries=3, delay_seconds=2.0)
            return sleep.call_count

    def test_a_database_that_is_still_starting_is_waited_for(self) -> None:
        self.assertEqual(self._run(None), 0)
        self.assertEqual(self._run(OSError("refused"), OSError("refused"), None), 2)

    def test_the_app_does_not_start_on_an_old_schema(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "after 3 attempts") as ctx:
            self._run(*[OSError("refused")] * 3)
        self.assertIsInstance(ctx.exception.__cause__, OSError)


class TestANewDatabase(MigrationTestCase):
    def test_the_first_hardware_is_put_in_once(self) -> None:
        self.migrate("upgrade", "head")
        session = sessionmaker(bind=self.engine)
        with patch.object(db_bootstrap, "SessionLocal", session):
            seed_baseline_equipment()
            seed_baseline_equipment()
        with session() as db:
            rows = db.query(Equipment).order_by(Equipment.type).all()
        self.assertEqual([r.type for r in rows], ["espresso_machine", "grinder"])
        # Shared, so nobody can edit them: a blank would stay blank.
        self.assertEqual([r.owner for r in rows], [None, None])
        k6 = rows[1]
        self.assertEqual((k6.grind_min_clicks, k6.grind_step_clicks), (0, 1))
        self.assertEqual(k6.grind_um_per_click, 16)
        self.assertEqual(k6.finer_direction, "lower_is_finer")

    def test_the_migrations_build_what_the_models_describe(self) -> None:
        """Both are written by hand, and a difference only shows at runtime."""
        self.migrate("upgrade", "head")
        with self.engine.connect() as conn:
            context = MigrationContext.configure(conn, opts={"compare_type": True})
            found: list[Any] = compare_metadata(context, Base.metadata)
        flat: list[Any] = []
        for item in found:  # changes to a column come wrapped in their own list
            flat += cast(list[Any], item) if isinstance(item, list) else [item]
        # Written in the migrations alone, and harmless to the models.
        only_in_the_database = {"remove_index", "remove_constraint"}
        self.assertEqual([d for d in flat if d[0] not in only_in_the_database], [])


if __name__ == "__main__":
    unittest.main()
