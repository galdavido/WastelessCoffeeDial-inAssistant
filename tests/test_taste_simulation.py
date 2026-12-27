"""Off moments must not steer the recipe: docs/science.md#taste-noise."""

from __future__ import annotations

import unittest

from _taste_sim import run

# Engine 1.3.0 on the same 100 coffees, measured with tests/_taste_sim.py on
# 2026-12-27.
WRONG_MOVES_1_3_0 = 2.65
MEAN_QUALITY_1_3_0 = 4.077


class TestAgainstEngine130(unittest.TestCase):
    def test_fewer_wrong_moves_without_worse_cups(self) -> None:
        result = run(0.8, range(100))
        self.assertLess(result.wrong_moves, 0.75 * WRONG_MOVES_1_3_0)
        self.assertGreaterEqual(result.mean_quality, MEAN_QUALITY_1_3_0)


if __name__ == "__main__":
    unittest.main()
