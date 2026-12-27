"""Support for the tests that run against a real Postgres.

Most of the suite is DB-free. The API-flow tests are not: they exercise the
routes, the engine and the models together, which is the only way to catch a
bug that lives in how those pieces meet.

Locally, with no database reachable, those tests skip. In CI (``CI`` set, as
GitHub Actions does) an unreachable database is a failure instead, so a broken
service container can never turn the suite green by skipping it.
"""

from __future__ import annotations

import os
import unittest
import uuid
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

_ready: bool | None = None

# Hosts and ports that belong to the live stacks (dev owns 5434; ``db`` is a
# live stack's service name inside the compose network).
_LIVE_HOSTS = {
    "wcda-dev-db",
    "wcda-prod-db-1",
    "wcda-accounts-db",
    "wcda-invited-db",
    "db",
}
_LIVE_PORTS = {5434}


def refuse_live_database(url: str | None) -> None:
    """Raise if ``url`` names a live database, unless explicitly overridden.

    The tests create rows (some visible to every user) and run migrations, so
    pointing them at the dev or prod database pollutes real data. A skip would
    hide the mistake, so this fails loudly.
    """
    if not url or os.getenv("WCDA_TESTS_ALLOW_LIVE_DB") == "1":
        return
    parsed = make_url(url)
    if parsed.host in _LIVE_HOSTS or parsed.port in _LIVE_PORTS:
        raise RuntimeError(
            f"refusing to run tests against {parsed.host}:{parsed.port}: it looks "
            "like a live database. Point DATABASE_URL at a disposable Postgres, "
            "or set WCDA_TESTS_ALLOW_LIVE_DB=1 to override."
        )


def require_database() -> None:
    """Skip (locally) or fail (in CI) unless the schema is at head."""
    global _ready
    refuse_live_database(os.getenv("DATABASE_URL"))
    if _ready is None:
        try:
            from core.db_bootstrap import run_migrations

            run_migrations(retries=1)
            _ready = True
        except Exception as exc:
            if os.getenv("CI"):
                raise
            _ready = False
            print(f"database tests skipped: {exc}")
    if not _ready:
        raise unittest.SkipTest("no database reachable (set DATABASE_URL)")


class ApiClient:
    """A TestClient that speaks as one Tailscale user.

    Every test gets a fresh owner, so tests are isolated from each other and
    from whatever the database already holds without any teardown -- and the
    same mechanism is what keeps two friends' data apart in production.
    """

    def __init__(self, client: TestClient, owner: str | None = None) -> None:
        self.client = client
        self.owner = owner or f"tester-{uuid.uuid4().hex[:10]}@example.com"
        self.headers = {"Tailscale-User-Login": self.owner}

    def get(self, url: str, **kwargs: Any) -> Any:
        return self.client.get(url, headers=self.headers, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self.client.post(url, headers=self.headers, **kwargs)

    def put(self, url: str, **kwargs: Any) -> Any:
        return self.client.put(url, headers=self.headers, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> Any:
        return self.client.delete(url, headers=self.headers, **kwargs)


class DatabaseTestCase(unittest.TestCase):
    """Runs every request in ``tailscale`` mode, as a fresh user per test."""

    @classmethod
    def setUpClass(cls) -> None:
        require_database()
        from core.web_server import app

        cls.client = TestClient(app)

    def setUp(self) -> None:
        self._saved_mode = os.environ.get("WCDA_AUTH_MODE")
        os.environ["WCDA_AUTH_MODE"] = "tailscale"
        self.api = ApiClient(self.client)

    def tearDown(self) -> None:
        if self._saved_mode is None:
            os.environ.pop("WCDA_AUTH_MODE", None)
        else:
            os.environ["WCDA_AUTH_MODE"] = self._saved_mode

    def another_user(self) -> ApiClient:
        return ApiClient(self.client)

    def ok(self, response: Any) -> Any:
        """The JSON body of a 200, or a failure that shows what came back."""
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


class AccountsTestCase(DatabaseTestCase):
    """Runs every request in ``accounts`` mode. Codes land in ``self.mail``."""

    def setUp(self) -> None:
        env = {
            "WCDA_AUTH_SECRET": "test-secret-" * 4,
            "WCDA_MAIL_DAILY_CAP": "1000",
            "WCDA_INVITED_EMAILS": "*",
        }
        settings = patch.dict(os.environ, env)
        settings.start()
        self.addCleanup(settings.stop)
        super().setUp()  # which puts the mode back afterwards
        os.environ["WCDA_AUTH_MODE"] = "accounts"
        self.mail: list[tuple[str, str, str]] = []

        def catch(email: str, code: str, purpose: str) -> None:
            self.mail.append((email, code, purpose))

        mailer = patch("core.auth_codes.send_code", catch)
        mailer.start()
        self.addCleanup(mailer.stop)
        # Or a sweep would start minutes later, in the middle of another test.
        sweep = patch("core.routes.account.sweep_soon")
        self.sweep_soon = sweep.start()
        self.addCleanup(sweep.stop)
        # The limits count what earlier tests sent, too.
        self.sql("DELETE FROM auth_challenges")

    def sql(self, statement: str, **values: Any) -> Any:
        """Run one statement; the rows, for a SELECT."""
        from database.database import SessionLocal

        with SessionLocal() as db:
            result = db.execute(text(statement), values)
            rows = result.all() if statement.startswith("SELECT") else None
            db.commit()
            return rows

    def age_codes(self, minutes: float) -> None:
        """Pretend every code so far was sent this much earlier."""
        self.sql(
            "UPDATE auth_challenges SET "
            "created_at = created_at - make_interval(secs => :s), "
            "expires_at = expires_at - make_interval(secs => :s)",
            s=minutes * 60,
        )

    def browser(self) -> TestClient:
        from core.web_server import app

        # https, or the client would never send a Secure cookie back.
        return TestClient(app, base_url="https://testserver")

    def new_email(self) -> str:
        return f"tester-{uuid.uuid4().hex[:10]}@example.com"

    def sign_in(self, email: str | None = None) -> TestClient:
        self.age_codes(2)
        browser = self.browser()
        sent = self.ok(
            browser.post("/api/auth/code", json={"email": email or self.new_email()})
        )
        body = {"challenge_id": sent["challenge_id"], "code": self.mail[-1][1]}
        self.ok(browser.post("/api/auth/verify", json=body))
        return browser


class Seeded:
    """Rows written straight to the database for one fresh owner.

    A unique owner per instance keeps tests isolated without any teardown, the
    same trick ``ApiClient`` uses.
    """

    def __init__(self, owner: str | None = None) -> None:
        from database.database import SessionLocal
        from database.models import Bean, BrewSetup, Equipment

        self.owner = owner or f"seed-{uuid.uuid4().hex[:10]}@example.com"
        with SessionLocal() as db:
            grinder = Equipment(owner=self.owner, type="grinder", brand="T", model="G")
            machine = Equipment(owner=self.owner, type="machine", brand="T", model="M")
            bean = Bean(
                owner=self.owner,
                roaster="R",
                name="B",
                origin="O",
                process="washed",
                roast_level="medium",
            )
            db.add_all([grinder, machine, bean])
            db.flush()
            setup = BrewSetup(
                owner=self.owner,
                name="Seeded",
                grinder_id=grinder.id,
                machine_id=machine.id,
            )
            db.add(setup)
            db.commit()
            self.grinder_id, self.machine_id = grinder.id, machine.id
            self.bean_id, self.setup_id = bean.id, setup.id

    def add_shot(self, **fields: Any) -> int:
        """Add one shot; ``fields`` override the measured-espresso defaults."""
        from database.database import SessionLocal
        from database.models import DialInLog

        values: dict[str, Any] = {
            "owner": self.owner,
            "bean_id": self.bean_id,
            "grinder_id": self.grinder_id,
            "machine_id": self.machine_id,
            "setup_id": self.setup_id,
            "grind_setting": "20",
            "grind_clicks": 20,
            "dose_g": 18.0,
            "yield_g": 36.0,
            "time_s": 28,
            "data_quality": "measured",
        }
        values.update(fields)
        with SessionLocal() as db:
            row = DialInLog(**values)
            db.add(row)
            db.commit()
            return int(row.id)

    def add_recommendation(self, **fields: Any) -> int:
        from database.database import SessionLocal
        from database.models import Recommendation

        values: dict[str, Any] = {
            "owner": self.owner,
            "bean_id": self.bean_id,
            "setup_id": self.setup_id,
            "engine_version": "test",
        }
        values.update(fields)
        with SessionLocal() as db:
            row = Recommendation(**values)
            db.add(row)
            db.commit()
            return int(row.id)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "needs DATABASE_URL")
class MigrationTestCase(unittest.TestCase):
    """Migrates a database of its own, created and dropped around each test,
    so the shared test database stays at head."""

    def setUp(self) -> None:
        self.original = os.environ["DATABASE_URL"]
        refuse_live_database(self.original)
        self.name = f"wcda_mig_{uuid.uuid4().hex[:8]}"
        server = make_url(self.original)
        self.admin = create_engine(server, isolation_level="AUTOCOMMIT")
        with self.admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{self.name}"'))
        self.url = server.set(database=self.name)
        os.environ["DATABASE_URL"] = self.url.render_as_string(hide_password=False)
        self.engine = create_engine(self.url)

    def tearDown(self) -> None:
        os.environ["DATABASE_URL"] = self.original
        self.engine.dispose()
        with self.admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{self.name}"'))
        self.admin.dispose()

    def migrate(self, direction: str, revision: str) -> None:
        from alembic import command

        from core.db_bootstrap import (
            _alembic_config,  # pyright: ignore[reportPrivateUsage]
        )

        getattr(command, direction)(_alembic_config(), revision)

    def columns(self, table: str) -> dict[str, bool]:
        return {
            c["name"]: c["nullable"] for c in inspect(self.engine).get_columns(table)
        }

    def version(self) -> str:
        with self.engine.connect() as conn:
            return conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
