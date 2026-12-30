"""The parts of app.js and sw.js that decide something, run in node.

Every recipe number comes from the engine, but what the user typed reaches it
through this code, and so does the shot they have just pulled.
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from _js import cut, run_js, source


class TestWhatWasTyped(unittest.TestCase):
    def _each(self, function: str, values: list[Any]) -> list[Any]:
        script = cut(
            "app.js", "parseDecimal", "parseNullableNumber", "parseNullableInt"
        )
        return run_js(script, f"{json.dumps(values)}.map((v) => {function}(v))")

    def test_a_comma_is_a_decimal_point(self) -> None:
        """A Hungarian phone's keypad has no other."""
        typed = ["18,5", "18.5", " 7 ", "0"]
        self.assertEqual(self._each("parseNullableNumber", typed), [18.5, 18.5, 7, 0])

    def test_what_is_not_a_number_is_nothing_and_never_zero(self) -> None:
        typed = ["", "  ", None, "abc", "18 g", "1,5,2"]
        self.assertEqual(self._each("parseNullableNumber", typed), [None] * 6)
        self.assertEqual(self._each("parseNullableInt", ["", None, "x"]), [None] * 3)
        self.assertEqual(self._each("parseNullableInt", ["4", " 12 "]), [4, 12])


class TestDates(unittest.TestCase):
    def test_the_date_is_the_phones_own(self) -> None:
        # 23:30 UTC is already tomorrow in Budapest, still today in New York.
        moment = "localIsoDate(new Date('2026-01-05T23:30:00Z'))"
        script = cut("app.js", "localIsoDate")
        for zone, day in (
            ("Europe/Budapest", "2026-01-06"),
            ("America/New_York", "2026-01-05"),
        ):
            self.assertEqual(run_js(script, moment, TZ=zone), day)

    def test_days_are_counted_by_the_calendar(self) -> None:
        script = """
        const RealDate = Date;
        const now = new RealDate(2026, 2, 30, 7, 0).getTime();  // past a clock change
        globalThis.Date = class extends RealDate {
          constructor(...a) { a.length ? super(...a) : super(now); }
        };
        """ + cut("app.js", "relativeDay")
        days = run_js(
            script,
            "[[30, 6], [29, 23], [28, 1], [10, 12]]"
            ".map(([d, h]) => relativeDay(new RealDate(2026, 2, d, h).toISOString()))"
            ".concat(relativeDay(new RealDate(2026, 0, 5).toISOString()), relativeDay(null))",
            TZ="Europe/Budapest",
        )
        self.assertEqual(
            days,
            [
                "Today",
                "Yesterday",
                "2 days ago",
                "20 days ago",
                "Jan 5",
                "Not brewed yet",
            ],
        )


class TestWhatIsShown(unittest.TestCase):
    def test_a_name_cannot_carry_markup(self) -> None:
        shown = run_js(
            cut("app.js", "escapeHtml"), """escapeHtml(`<img src="x" onerror='y'>&`)"""
        )
        self.assertEqual(
            shown, "&lt;img src=&quot;x&quot; onerror=&#39;y&#39;&gt;&amp;"
        )

    def test_the_running_shot_against_its_window(self) -> None:
        script = cut("app.js", "shotBand")
        window = {"lo": 25, "hi": 30}
        for seconds, target, band in (
            (24.9, window, "before"),
            (25, window, "in"),
            (30, window, "in"),
            (30.1, window, "past"),
            # One number is met while the clock rounds to it.
            (27.6, {"lo": 28, "hi": 28}, "in"),
            (28.6, {"lo": 28, "hi": 28}, "past"),
            (10, None, "none"),
        ):
            got = run_js(script, f"shotBand({seconds}, {json.dumps(target)})")
            self.assertEqual(got, band, (seconds, target))

    def test_an_origin_gets_its_flags_in_the_order_it_names_them(self) -> None:
        script = cut("app.js", "ORIGIN_FLAGS", "flagsForOrigin")
        origins = ["Kenya, Ethiopia (Guji)", "Unknown", None]
        self.assertEqual(
            run_js(script, f"{json.dumps(origins)}.map(flagsForOrigin)"),
            [["🇰🇪", "🇪🇹"], [], []],
        )

    def test_a_refusal_is_told_in_words(self) -> None:
        """Once it was "❌ [object Object]"."""
        script = cut("app.js", "FIELD_NAMES", "refusedField", "getApiErrorMessage")
        too_big = {
            "loc": ["body", "dose_g"],
            "msg": "Input should be less than or equal to 60",
        }
        cases: tuple[tuple[Any, str], ...] = (
            ({"detail": "Coffee not found"}, "Coffee not found"),
            ({"detail": [too_big]}, "Dose: should be less than or equal to 60"),
            (
                {"detail": [{"loc": ["body"], "msg": "Value error, no coffee"}]},
                "no coffee",
            ),
            ({"detail": []}, "Save failed"),
            ({}, "Save failed"),
            (None, "Save failed"),
        )
        for payload, message in cases:
            got = run_js(
                script, f"getApiErrorMessage({json.dumps(payload)}, 'Save failed')"
            )
            self.assertEqual(got, message)


_SAVING = """
const calls = [];
const note = (name) => (...args) => { calls.push([name, ...args]); };
const next = { disabled: false, textContent: 'Log this shot' };
const $ = (id) => (id === 'btn-wiz-next' ? next : null);
const [showToast, showError, hideToast, closeShotWizard, clearRecommendation, showPanel,
  loadHistory, soundKeepShot] = ['showToast', 'showError', 'hideToast', 'closeShotWizard',
  'clearRecommendation', 'showPanel', 'loadHistory', 'soundKeepShot'].map(note);
const refreshRecommendation = async () => true;
const currentScanDose = () => 18;
let currentCoffeeData = { name: 'Kochere' }, currentBeanId = null, currentImageName = 'a.jpg';
let currentRecommendationId = 7, aiSuggestion = null, lastBrewTempC = null;
let savingShot = false, wizMarks = {}, sent = null;
let answer = { ok: true, json: async () => ({ bean_id: 5 }) };
const apiFetch = async (path, options) => {
  sent = JSON.parse(options.body);
  if (answer instanceof Error) throw answer;
  return answer;
};
"""


class TestSavingAShot(unittest.TestCase):
    def _save(self, worked: dict[str, Any], before: str = "") -> dict[str, Any]:
        script = _SAVING + cut(
            "app.js",
            "SAVE_GIVES_UP_MS",
            "FIELD_NAMES",
            "refusedField",
            "getApiErrorMessage",
            "saveFeedback",
        )
        # JSON has no NaN, which is what a blank field is read as.
        shot = json.dumps(worked).replace("NaN", "Number.NaN")
        return run_js(
            script,
            f"(async () => {{ {before}; await saveFeedback({shot}); "
            "return { sent, calls: calls.map((c) => c[0]), error: calls.find("
            "(c) => c[0] === 'showError')?.[1], currentBeanId, currentImageName,"
            " savingShot, disabled: next.disabled }; })()",
        )

    def test_what_was_not_measured_is_sent_as_not_measured(self) -> None:
        blank = float("nan")
        sent = self._save(
            {"grind": "", "dose": blank, "yield_g": blank, "time_s": None}
        )["sent"]
        for field in ("actual_grind", "yield_g", "time_s", "taste_axis", "rating"):
            self.assertIsNone(sent[field], field)
        self.assertEqual(sent["dose_g"], 18)

    def test_a_timer_left_running_is_not_a_pre_infusion(self) -> None:
        sent = self._save({"preinfusion_s": 301, "pause_s": 4.5, "time_s": 27.3})[
            "sent"
        ]
        self.assertIsNone(sent["preinfusion_s"])
        self.assertEqual((sent["pause_s"], sent["time_s"]), (4.5, 27.3))

    def test_a_saved_shot_uses_the_recipe_and_the_photo_up(self) -> None:
        after = self._save({"time_s": 27})
        self.assertEqual(after["sent"]["recommendation_id"], 7)
        self.assertEqual(after["sent"]["image_name"], "a.jpg")
        self.assertIn("clearRecommendation", after["calls"])
        self.assertIn("closeShotWizard", after["calls"])
        self.assertEqual(after["currentBeanId"], 5)
        self.assertIsNone(after["currentImageName"])
        self.assertFalse(after["savingShot"])

    def test_a_failed_save_keeps_everything_for_another_try(self) -> None:
        refused = (
            "answer = { ok: false, json: async () => "
            "({ detail: [{ loc: ['body', 'dose_g'], msg: 'Input should be a number' }] }) }"
        )
        for failure, message in (
            ("answer = new Error('No connection. Try again.')", "No connection."),
            (refused, "Dose: should be a number"),
        ):
            after = self._save({"time_s": 27}, before=failure)
            self.assertIn(message, after["error"])
            self.assertNotIn("closeShotWizard", after["calls"])
            self.assertNotIn("clearRecommendation", after["calls"])
            self.assertEqual(after["currentImageName"], "a.jpg")
            self.assertFalse(after["savingShot"] or after["disabled"])


class TestWhenTheSessionEnds(unittest.TestCase):
    def _fetch(self, mode: str, answers: list[int]) -> dict[str, Any]:
        script = (
            f"const answers = {json.dumps(answers)}; const authMode = {json.dumps(mode)};"
            """
            const sent = []; let signInsSoFar = 0, asked = 0, usedAccount = false;
            const accountOwner = 'acct:1';
            const noteEvent = () => {}, loadGear = () => {};
            const getAuthMode = async () => authMode;
            const signIn = async () => { asked += 1; signInsSoFar += 1; };
            globalThis.fetch = async (path, options) => {
              sent.push([path, options.body, options.headers['X-WCDA-Account']]);
              const status = answers.shift();
              return { status, ok: status === 200, headers: new Map() };
            };
            """ + cut("app.js", "apiFetch")
        )
        return run_js(
            script,
            "apiFetch('/api/feedback', { method: 'POST', body: 'shot' })"
            ".then((res) => ({ status: res.status, sent, asked }))",
        )

    def test_the_same_request_is_sent_again_after_signing_in(self) -> None:
        got = self._fetch("accounts", [401, 200])
        self.assertEqual((got["status"], got["asked"]), (200, 1))
        self.assertEqual(got["sent"], [["/api/feedback", "shot", "acct:1"]] * 2)

    def test_the_other_modes_have_no_sign_in_to_offer(self) -> None:
        got = self._fetch("tailscale", [401])
        self.assertEqual((got["status"], got["asked"], len(got["sent"])), (401, 0, 1))


_WORKER = """
const handlers = {}, stored = new Map();
globalThis.self = {
  addEventListener: (kind, handler) => { handlers[kind] = handler; },
  skipWaiting() {}, clients: { claim() {} },
};
const removed = [];
const key = (r) => (typeof r === 'string' ? r : new URL(r.url).pathname);
globalThis.caches = {
  open: async () => ({ put: async (r, res) => { stored.set(key(r), res.text); } }),
  match: async (r) => (stored.has(key(r)) ? { text: stored.get(key(r)) } : undefined),
  keys: async () => ['wcda-v1', CACHE],
  delete: async (name) => { removed.push(name); },
};
let network = null;                       // null: no connection
globalThis.fetch = async () => {
  if (!network) throw new TypeError('offline');
  return { ...network, clone: () => network };
};
const ask = async (path, more = {}) => {
  let answer = 'left to the browser';
  handlers.fetch({
    request: { method: 'GET', url: `https://app.test${path}`, mode: 'cors', ...more },
    respondWith: (promise) => { answer = promise; },
  });
  if (answer instanceof Promise) {
    answer = await answer.then((r) => r?.text ?? 'nothing', () => 'failed');
    await new Promise((done) => setTimeout(done));   // let it store the copy
  }
  return answer;
};
"""


class TestTheServiceWorker(unittest.TestCase):
    def _run(self, *steps: str) -> Any:
        script = _WORKER + source("sw.js")
        return run_js(
            script,
            "(async () => { const out = []; " + " ".join(steps) + " return out; })()",
        )

    ONLINE = "network = { ok: true, text: 'fresh' };"
    OFFLINE = "network = null;"

    @staticmethod
    def _ask(path: str, more: str = "{}") -> str:
        return f"out.push(await ask({json.dumps(path)}, {more}));"

    def test_the_app_opens_without_a_connection(self) -> None:
        page = self._ask("/", "{ mode: 'navigate' }")
        script = self._ask("/static/app.js")
        self.assertEqual(
            self._run(self.ONLINE, page, script, self.OFFLINE, page, script),
            ["fresh"] * 4,
        )

    def test_the_network_wins_over_an_older_copy(self) -> None:
        script = self._ask("/static/app.js")
        newer = "network = { ok: true, text: 'newer' };"
        self.assertEqual(
            self._run(self.ONLINE, script, newer, script), ["fresh", "newer"]
        )

    def test_an_error_page_does_not_become_the_offline_copy(self) -> None:
        script = self._ask("/static/app.js")
        broken = "network = { ok: false, text: 'error 500' };"
        self.assertEqual(
            self._run(self.ONLINE, script, broken, script, self.OFFLINE, script),
            ["fresh", "error 500", "fresh"],
        )

    def test_an_api_answer_is_never_kept(self) -> None:
        """The next person at this phone would be shown it."""
        logs = self._ask("/api/logs")
        self.assertEqual(
            self._run(self.ONLINE, logs, self.OFFLINE, logs), ["fresh", "failed"]
        )
        self.assertEqual(
            self._run(self._ask("/api/feedback", "{ method: 'POST' }")),
            ["left to the browser"],
        )

    def test_an_old_version_is_cleared_away(self) -> None:
        activate = "await new Promise((d) => handlers.activate({ waitUntil: (p) => p.then(d) }));"
        self.assertEqual(self._run(activate, "out.push(...removed);"), ["wcda-v1"])


if __name__ == "__main__":
    unittest.main()
