"""Migration 0019 takes every shot already logged for one that ran."""

from __future__ import annotations

import unittest

from sqlalchemy import text

from _db import MigrationTestCase


class TestChokedMigration(MigrationTestCase):
    def test_shots_already_there_are_kept_as_shots_that_ran(self) -> None:
        self.migrate("upgrade", "0018")
        with self.engine.begin() as conn:
            gear = conn.execute(
                text(
                    "INSERT INTO equipment (type, brand, model) "
                    "VALUES ('grinder', 'x', 'y') RETURNING id"
                )
            ).scalar_one()
            bean = conn.execute(
                text(
                    "INSERT INTO beans "
                    "(owner, roaster, name, origin, process, roast_level) "
                    "VALUES ('me', 'r', 'n', 'o', 'p', 'l') RETURNING id"
                )
            ).scalar_one()
            insert = text(
                "INSERT INTO dial_in_logs (owner, bean_id, grinder_id, machine_id, "
                "grind_setting, dose_g, yield_g) VALUES ('me', :b, :g, :g, '1', 18, 36)"
            )
            conn.execute(insert, {"b": bean, "g": gear})
        self.migrate("upgrade", "0019")
        with self.engine.begin() as conn:
            # The previous version of the app, which does not name the column.
            conn.execute(insert, {"b": bean, "g": gear})
            rows = conn.execute(text("SELECT choked, yield_g FROM dial_in_logs")).all()
        self.assertEqual([tuple(row) for row in rows], [(False, 36.0), (False, 36.0)])

        self.migrate("downgrade", "0018")
        self.assertEqual(self.version(), "0018")
        with self.engine.connect() as conn:
            left = conn.execute(text("SELECT count(*) FROM dial_in_logs")).scalar_one()
        self.assertEqual(left, 2)


if __name__ == "__main__":
    unittest.main()
