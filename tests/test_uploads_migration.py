"""Migration 0015 records whose the photos already on disk are."""

from __future__ import annotations

import unittest

from sqlalchemy import text

from _db import MigrationTestCase


class TestUploadsMigration(MigrationTestCase):
    def test_existing_photos_get_the_owner_of_their_shot(self) -> None:
        self.migrate("upgrade", "0014")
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
            for image in ("a.jpg", "a.jpg", None, ""):
                conn.execute(
                    text(
                        "INSERT INTO dial_in_logs (owner, bean_id, grinder_id, "
                        "machine_id, grind_setting, dose_g, image_path) "
                        "VALUES ('me', :b, :g, :g, '1', 18, :image)"
                    ),
                    {"b": bean, "g": gear, "image": image},
                )
        self.migrate("upgrade", "0015")
        with self.engine.connect() as conn:
            rows = conn.execute(text("SELECT image_name, owner FROM uploads")).all()
        self.assertEqual([tuple(row) for row in rows], [("a.jpg", "me")])

        self.migrate("downgrade", "0014")
        self.assertEqual(self.version(), "0014")


if __name__ == "__main__":
    unittest.main()
