# Shot Rating Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Collect an optional 1-5 rating in the shot wizard, and make the engine use one meaning of "a shot that worked" and stop calling a no-taste shot "on target".

**Architecture:** Three layers, each test-first: the pure engine (`core/brewing.py`), the feedback API and grading (`web_schemas.py`, `shots.py`, `routes/coffees.py`), and the PWA (`static/`). The history endpoint already returns `rating`; only the wizard path drops it.

**Tech Stack:** Python 3.14, FastAPI, Pydantic v2, SQLAlchemy, unittest/pytest; vanilla JS PWA.

**Spec:** `docs/superpowers/specs/2026-12-16-shot-rating-design.md`

## Global Constraints

- Rating is optional, integer 1-5; out of range on `/api/feedback` is a 422.
- `ENGINE_VERSION` becomes `"1.2.0"` (`src/core/engine.py`).
- "Worked" is `tasted_right()` everywhere (balanced, or rated >= 4 with no taste; never drying).
- `astringent` counts as an outcome only when it is `True` (the wizard always sends a boolean).
- Every number comes from the engine; `app.js` computes none. No inline styles (CSP).
- `sw.js` `CACHE` `wcda-v51` -> `wcda-v52`; every `?v=51` in `index.html` and `admin.html` -> `?v=52`.
- After the API change run `python -m core.openapi_export` and commit `docs/openapi.json`.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- API tests need a disposable `DATABASE_URL` (README "Tests and checks"), never the dev or prod DB.

## Review Focus

1. An older cached client posts feedback with no `rating` key -> saved with rating None, no error. (Task 2 test.)
2. A shot rated 2 with no taste that also ran fast -> the time rule still corrects the grind first; the hold note applies only when time is in band. (Task 1 test.)
3. Editing a coffee in the library re-grades its latest shot -> a drying-only shot stays `measured` (the regrade in `routes/coffees.py` must pass `astringent`). (Task 2 test.)
4. Reopening the wizard after a save -> the rating row is cleared, like taste. (Task 3 manual check.)
5. A drying-only shot that is also rated 5 -> drying wins: one step coarser, not "on target". (Task 1 test.)

---

### Task 1: Engine — one meaning of "worked", no-taste branches

**Files:**
- Modify: `src/core/brewing.py` (`finest_useful_clicks` acceptable list ~l.918; `correct()` taste stage ~l.1235)
- Modify: `src/core/engine.py` (`ENGINE_VERSION`)
- Test: `tests/test_brewing_correction.py`

**Interfaces:**
- Consumes: `tasted_right(shot: ShotRecord) -> bool` (exists).
- Produces: no new names; `correct()` signature unchanged.

- [ ] **Step 1: Write the failing tests** — in `TestTastePolicy` (use `_on_target_shot`, `K6`, `FIXED_TEMP_MACHINE`, `beta_prior(K6)`), and two leap-limit tests beside `test_the_leap_limit_is_not_called_channeling`:

```python
def test_a_no_taste_shot_rated_low_holds_and_asks_for_the_taste(self):
    r = correct(
        self._on_target_shot(rating=2), TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE
    )
    self.assertEqual((r.grind_clicks, r.yield_g), (33.0, 36.0))
    self.assertFalse(any("on target" in n for n in r.notes))
    self.assertTrue(any("sour or bitter" in n for n in r.notes))


def test_a_no_taste_unrated_shot_is_not_called_on_target(self):
    r = correct(self._on_target_shot(), TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
    self.assertEqual(r.grind_clicks, 33.0)
    self.assertFalse(any("on target" in n for n in r.notes))


def test_a_no_taste_shot_rated_well_is_on_target(self):
    r = correct(
        self._on_target_shot(rating=4), TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE
    )
    self.assertTrue(any("on target" in n for n in r.notes))


def test_drying_with_no_taste_goes_one_step_coarser(self):
    r = correct(
        self._on_target_shot(astringent=True, rating=5),
        TARGET,
        beta_prior(K6),
        K6,
        FIXED_TEMP_MACHINE,
    )
    assert r.grind_clicks is not None
    self.assertTrue(is_finer(33.0, r.grind_clicks, K6))  # coarser by one step
    self.assertEqual(abs(r.grind_clicks - 33.0), K6.step_clicks)


def test_a_fast_no_taste_shot_rated_low_is_still_corrected(self):
    r = correct(
        self._on_target_shot(time_s=17.0, rating=2),
        TARGET,
        beta_prior(K6),
        K6,
        FIXED_TEMP_MACHINE,
    )
    assert r.grind_clicks is not None
    self.assertTrue(is_finer(r.grind_clicks, 33.0, K6))


def test_a_sour_shot_rated_well_does_not_set_the_leap_limit(self):
    s = ShotRecord(
        18.0, grind_clicks=30.0, yield_g=36.0, time_s=27.0, rating=5, taste_axis="sour"
    )
    self.assertIsNone(finest_useful_clicks([s], K6, TARGET).hard_clicks)


def test_a_drying_shot_rated_well_does_not_set_the_leap_limit(self):
    s = ShotRecord(
        18.0, grind_clicks=30.0, yield_g=36.0, time_s=27.0, rating=5, astringent=True
    )
    self.assertIsNone(finest_useful_clicks([s], K6, TARGET).hard_clicks)
```

Check the drying-leap test's shot raises no channeling sign on its own (no taste → not sour → no sign); if `hard_clicks` comes from a sign instead, assert `hard_kind != "guess"`.

- [ ] **Step 2: Run them to see them fail**

Run: `pytest tests/test_brewing_correction.py -k "no_taste or leap_limit or drying_with" -v`
Expected: the 5 new no-taste/drying tests and 2 leap-limit tests FAIL; `rated_well_is_on_target` may already pass.

- [ ] **Step 3: Implement**

- `finest_useful_clicks`: `acceptable = [s.grind_clicks for s in history if s.grind_clicks is not None and tasted_right(s)]`.
- `correct()`: where `offset` is falsy, split on `last.taste_axis is None` before the final "on target" note:
  - `last.astringent` and `grind is not None` → note `"drying with no taste given: over-extracted, so one step coarser"`, return `build(grind_clicks=snap_to_step(finer_by(grind, -1, grinder), grinder), grind_note=notes[-1])`.
  - `last.rating is not None and last.rating >= 4` → fall through to the existing on-target note.
  - `last.rating is not None and last.rating <= 2` → note `"rated low, but without a taste there is no telling which way to go -- mark it sour or bitter next time"`, return `build(grind_note=notes[-1])`.
  - otherwise → note `"no taste given -- if it tasted good, repeat it; if not, mark how it tasted so the next step has a direction"`, return `build(grind_note=notes[-1])`.
- `engine.py`: `ENGINE_VERSION = "1.2.0"`.

- [ ] **Step 4: Run the whole pure suite**

Run: `pytest tests/test_brewing_correction.py tests/test_engine.py tests/test_rationale.py tests/test_eval_harness.py -q`
Expected: all pass (the rationale allow-list covers engine notes; the new notes carry no digits).

- [ ] **Step 5: Commit**

```bash
git add src/core/brewing.py src/core/engine.py tests/test_brewing_correction.py
git commit -m "fix(engine): one meaning of a shot that worked; no-taste shots are not on target"
```

### Task 2: API — rating on feedback, drying counts as an outcome

**Files:**
- Modify: `src/core/web_schemas.py` (`FeedbackRequest`)
- Modify: `src/core/shots.py` (`classify_data_quality`, feedback save ~l.160-190, `resolve_log_values` call)
- Modify: `src/core/routes/coffees.py` (regrade ~l.283)
- Modify: `docs/openapi.json` (regenerated)
- Test: `tests/test_shots.py`, `tests/test_api_flows.py`

**Interfaces:**
- Produces: `FeedbackRequest.rating: Annotated[int, Field(ge=1, le=5)] | None = None`; `classify_data_quality(*, grind_clicks, time_s, yield_g, rating, taste_axis, astringent: bool | None = None) -> str`.

- [ ] **Step 1: Write the failing tests**

`tests/test_shots.py`, `TestClassifyDataQuality`:
- `test_drying_alone_satisfies_the_outcome_requirement`: `astringent=True`, rating/taste None → `"measured"`.
- `test_not_drying_is_not_an_outcome`: `astringent=False`, rating/taste None → `"partial"`.

`tests/test_api_flows.py` (new class `TestShotRating(FlowTestCase)`, using `make_setup`, `scan`, `log_shot`, `only_coffee`):
- `test_a_rated_shot_is_saved_and_shown_in_history`: `log_shot(coffee, rating=4)` → `GET /api/beans/{id}/shots` → `shots[0]["rating"] == 4`.
- `test_a_rating_outside_one_to_five_is_rejected`: post with `rating=6` and `rating=0` → status 422.
- `test_feedback_without_a_rating_still_saves`: `log_shot(coffee)` (no key) → `shots[0]["rating"] is None`, `data_quality` measured as today.
- `test_a_drying_shot_with_no_taste_is_measured`: `log_shot(coffee, taste_axis=None, astringent=True)` → the shot counts as measured (assert via the history row's measured flag, as `test_editing_the_coffee_keeps_its_latest_shot_measured` does).
- `test_editing_the_coffee_keeps_a_drying_only_shot_measured`: same shot, then the coffee edit `PUT` as in that existing test → still measured.

- [ ] **Step 2: Run them to see them fail**

Run: `pytest tests/test_shots.py tests/test_api_flows.py -k "rating or drying" -v` (with the disposable `DATABASE_URL`)
Expected: FAIL (`unexpected keyword 'astringent'`; rating 6 accepted; rating None in history).

- [ ] **Step 3: Implement**

- `classify_data_quality`: `has_outcome = rating is not None or taste_axis is not None or astringent is True`.
- Feedback save: `rating=body.rating` on the row and in the `classify_data_quality` call, plus `astringent=body.astringent`.
- `routes/coffees.py` regrade: pass `astringent=latest.astringent`.
- `resolve_log_values` leaves `astringent` out (the form has none).

- [ ] **Step 4: Regenerate the contract and run the checks**

Run: `python -m core.openapi_export && pytest -q && ruff check . && ruff format --check . && mypy src && pyright`
Expected: all green; `git diff docs/openapi.json` shows only `rating` added to `FeedbackRequest`.

- [ ] **Step 5: Commit**

```bash
git add src/core/web_schemas.py src/core/shots.py src/core/routes/coffees.py docs/openapi.json tests/test_shots.py tests/test_api_flows.py
git commit -m "feat(api): accept a 1-5 rating with a shot; drying counts as an outcome"
```

### Task 3: PWA — rating row in the wizard, shown in history

**Files:**
- Modify: `src/web/static/index.html` (wizard step 3, after the drying hint ~l.444; `?v=`)
- Modify: `src/web/static/app.js` (state ~l.1449, reset ~l.1641, `saveFeedback` payload ~l.1705, history row ~l.350)
- Modify: `src/web/static/style.css` (only if the taste-button styles need a selector for the new row)
- Modify: `src/web/static/sw.js`, `src/web/static/admin.html` (version bump)
- Test: `tests/test_web_app.py` (existing version/inline-style assertions)

**Interfaces:**
- Consumes: `rating` on `POST /api/feedback` (Task 2); `shot.rating` already in the history response.

- [ ] **Step 1: Wizard markup** — below the drying hint, a field labelled "Rating" with `<div class="taste-scale rating-scale" id="rating-scale" role="group" aria-label="Rating">` holding five `<button type="button" class="taste-btn" data-rating="1">1</button>` … `5`, and a `dialog-hint` "Optional. How good was it overall?".

- [ ] **Step 2: Wizard behaviour** — `let wizRating = null;` beside `wizTaste`; cleared where `wizTaste` is cleared (also unselect the buttons); click handler mirrors the taste one (tap the selected value to clear) using `Number(btn.dataset.rating)`; add `rating: wizRating` to the `saveFeedback` payload.

- [ ] **Step 3: History** — in the history row's verdict, when `shot.rating` is a number add `<span class="chip">${escapeHtml(String(shot.rating))}/5</span>`.

- [ ] **Step 4: Version bump** — `wcda-v52` in `sw.js`; `?v=52` on every asset tag in `index.html` and `admin.html`.

- [ ] **Step 5: Check**

Run: `node --check src/web/static/app.js && pytest tests/test_web_app.py -q`
Expected: no syntax error; tests pass. Manual: open the wizard, pick taste and rating, save, reopen — both rows cleared; the history shows "4/5".

- [ ] **Step 6: Commit**

```bash
git add src/web/static/
git commit -m "feat(pwa): rate a shot in the wizard and see the rating in the history"
```
