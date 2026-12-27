"""The experimental sound timer: its switch, and the detector in sound.js.

The detector is plain JavaScript, so node runs it on made-up spectra: a pump is
a comb of mains harmonics over noise, a grinder is loud broadband noise.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.web_server import app

_SOUND_JS = Path(__file__).resolve().parents[1] / "src/web/static/sound.js"

_BENCH = """
let seed = 7;
const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
const RATE = 48000, HZ = RATE / SOUND.FFT, BINS = 505;
const noise = () => 10 * Math.log10(-Math.log(rnd()));   // one FFT bin of noise
const frame = (kind) => Array.from({ length: BINS }, (_, i) => {
  const f = SOUND.LOW_HZ + i * HZ;
  const tone = f % 100 < HZ ? 25 - f / 400 : 4;
  const add = { quiet: 0, pump: tone, faint: tone * 0.7, grinder: 25, both: Math.max(tone, 25) };
  return -90 + noise() + add[kind];
});
const many = (n, kind) => Array.from({ length: n }, () => frame(kind));
const model = soundLearn(many(60, 'quiet'), many(100, 'pump'), RATE);
// [kind, seconds] pieces -> what the ear makes of them
const hear = (pieces) => {
  const tracker = soundTracker(model);
  let t = 0;
  for (const [kind, s] of pieces) {
    for (const end = t + s * 1000; t < end; t += SOUND.TICK_MS) {
      tracker.push(t, soundScore(frame(kind), model));
    }
  }
  return { runs: tracker.runs, times: soundTimes(soundMarks(tracker.runs)) };
};
"""


def _node(expression: str) -> Any:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("node not available")
    script = (
        _SOUND_JS.read_text(encoding="utf-8")
        + _BENCH
        + f"console.log(JSON.stringify({expression}));"
    )
    done = subprocess.run([node, "-"], input=script, capture_output=True, text=True)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


class TestSwitch(unittest.TestCase):
    def test_the_microphone_is_only_allowed_where_it_is_switched_on(self) -> None:
        client = TestClient(app)
        for value, policy in (("", "microphone=()"), ("1", "microphone=(self)")):
            with patch.dict(os.environ, {"WCDA_SOUND_TIMER": value}):
                response = client.get("/api/version")
            self.assertIn(policy, response.headers["Permissions-Policy"])
            self.assertEqual(response.json()["sound_timer"], bool(value))


class TestDetector(unittest.TestCase):
    def assert_times(self, got: dict[str, float], **want: float | None) -> None:
        for phase, seconds in want.items():
            if seconds is None:
                self.assertIsNone(got[phase], phase)
            else:
                self.assertAlmostEqual(got[phase], seconds, delta=0.2, msg=phase)

    def test_a_whole_shot(self) -> None:
        heard = _node(
            "hear([['quiet', 3], ['pump', 6], ['quiet', 4], ['pump', 28], ['quiet', 2]])"
        )
        self.assert_times(heard["times"], pre=6, rest=4, shot=28)

    def test_no_pre_infusion(self) -> None:
        heard = _node("hear([['quiet', 3], ['pump', 25], ['quiet', 2]])")
        self.assert_times(heard["times"], pre=None, rest=None, shot=25)

    def test_a_quieter_pump_under_pressure_still_counts(self) -> None:
        heard = _node("hear([['quiet', 3], ['faint', 25], ['quiet', 2]])")
        self.assert_times(heard["times"], shot=25)

    def test_a_grinder_is_not_a_pump(self) -> None:
        self.assertEqual(_node("hear([['quiet', 3], ['grinder', 15]])")["runs"], [])

    def test_a_noise_over_the_pump_does_not_end_the_shot(self) -> None:
        heard = _node(
            "hear([['quiet', 3], ['pump', 10], ['both', 5], ['pump', 10], ['quiet', 2]])"
        )
        self.assert_times(heard["times"], shot=25)

    def test_a_short_knock_is_ignored(self) -> None:
        heard = _node(
            "hear([['quiet', 3], ['pump', 0.3], ['quiet', 2], ['pump', 25], ['quiet', 2]])"
        )
        self.assertEqual(len(heard["runs"]), 1)

    def test_a_pump_it_cannot_tell_from_the_quiet_is_refused(self) -> None:
        self.assertIsNone(
            _node("soundLearn(many(60, 'quiet'), many(100, 'quiet'), RATE)")
        )

    def test_it_shows_the_harmonics_it_learned(self) -> None:
        for peak in _node("model.peaks"):
            self.assertLess(min(peak % 100, 100 - peak % 100), 25)
