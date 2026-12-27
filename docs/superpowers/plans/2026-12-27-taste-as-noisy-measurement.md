# Taste as a Noisy Measurement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One off tasting no longer steers the recipe: taste and rating are pooled per recipe and weighed by how consistent this taster is.

**Architecture:** A new pure module, `core/taste.py`, groups shots into recipes, estimates taste and quality, and learns the noise. `brewing.correct()` receives its verdict as a value, so `brewing.py` never imports it. `next_step.py` picks the best recipe and the experiments from those estimates; `corrected_recipe()` stays the one path for engine and backtest.

**Tech Stack:** Python 3.14, stdlib `statistics.NormalDist`, unittest/pytest.

**Spec:** `docs/superpowers/specs/2026-12-27-taste-as-noisy-measurement-design.md`

## Global Constraints

- Pure functions, stdlib only. No migration, no API shape change, no frontend change.
- Every new number is a `HEURISTIC` entry in `brewing.CONSTANTS`, anchored at `#taste-noise`.
- Notes give counts ("sour twice at this recipe"), never probabilities.
- `finest_useful_clicks()` keeps using per-shot `tasted_right()`.
- `ENGINE_VERSION` becomes `"1.4.0"`.
- Commit trailer: `Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>`.
- Checks run in a throwaway container with `git`, `libatomic1` and `.[dev,ml]`. API tests need a disposable `DATABASE_URL`, never the dev or prod database.

## Review Focus

1. The last shot has no taste but earlier ones of its recipe do -> the earlier ones decide. (Task 1)
2. Yield weighed by hand drifts (35.4 g, 36.8 g) -> still one recipe. (Task 1)
3. The user asks for another dose while an experiment is due -> no experiment; the dose is the one change. (Task 3)
4. Shots without `created_at`, `yield_g` or grind -> no crash; a shot without a grind matches only itself. (Task 1)
5. The best recipe is at another ratio on the same click -> the return keeps its label and its yield. (Task 3)

---

### Task 1: `core/taste.py` — recipes, scores, estimates, noise

**Files:**
- Create: `src/core/taste.py`, `tests/test_taste.py`
- Modify: `src/core/brewing.py` (constants; `TasteReading` beside `ShotRecord`)
- Modify: `docs/science.md` (new section 5.13 `{#taste-noise}`, so constant anchors resolve)

**Interfaces — produces:**

```python
# brewing.py
Verdict = Literal["off", "confirmed", "promising", "unclear", "untasted"]

@dataclass(frozen=True)
class TasteReading:
    verdict: Verdict
    side: int = 0          # -1 sour, +1 bitter; 0 unless verdict == "off"
    drying: bool = False   # at least half the bitter-side tastings were drying
    tastings: int = 0
    agreeing: int = 0      # tastings on `side`

# taste.py
@dataclass(frozen=True)
class Estimate:
    mean: float
    var: float

def same_recipe(a: ShotRecord, b: ShotRecord) -> bool
def group_recipes(shots: Sequence[ShotRecord]) -> list[tuple[ShotRecord, ...]]
def taste_score(shot: ShotRecord) -> int | None
def quality(shot: ShotRecord) -> float | None
def clear_complaint(shot: ShotRecord) -> bool
def taste_noise(history: Sequence[ShotRecord]) -> float
def rating_noise(history: Sequence[ShotRecord]) -> float
def read_taste(last: ShotRecord, history: Sequence[ShotRecord], noise: float) -> TasteReading
def estimate_quality(shots: Sequence[ShotRecord], noise: float) -> Estimate | None
def beats(a: Estimate, b: Estimate) -> bool
```

Constants: `taste_noise_prior` 0.8, `taste_noise_prior_weight` 8, `taste_noise_floor` 0.5 (all three shared by rating noise), `taste_prior_sd` 1.0, `taste_off_threshold` 0.5, `taste_confidence` 0.65, `taste_window_days` 14, `recipe_ratio_tolerance` 0.1, `recipe_temp_tolerance_c` 0.5, `quality_prior_mean` 3.5, `quality_prior_sd` 1.0, `quality_confidence` 0.85. The unrated good cup keeps `unrated_right_score`.

- [ ] **Step 1: Write the failing tests** in `tests/test_taste.py`. Helper `shot(taste, rating=None, **kw)`: 18 g, click 33, 36 g, 27 s, `bean_id=1`.

`TestSameRecipe`:
- yields 35.4 and 36.8 match; 36.0 and 41.4 do not
- 93.0 C and 94.0 C do not match; 93.0 C and `None` do
- different `bean_id`, click, or 0.5 g of dose do not match
- `grind_clicks=None` matches only the same object; `yield_g=None` against 36 g does not match

`TestScores` (`taste_score`, `quality`):

| shot | score | quality |
|---|---|---|
| balanced, unrated / rated 5 | 0 | 4 / 5 |
| balanced + drying, rated 5 | 1 | 3 |
| drying only, unrated | 1 | 3 |
| sour, unrated / rated 2 / rated 5 | -1 | 3 / 2 / 3 |
| sour + drying | -1 | 3 |
| bitter + drying, unrated / rated 4 | 2 | 1 / 2 |
| very_sour / very_bitter, unrated | -2 / 2 | 1 |
| no taste, rated 5 / 3 / none | 0 / None / None | 5 / 3 / None |

`TestReadTaste`, tastes newest first:

| noise | tastes | verdict, side |
|---|---|---|
| 0.8 | sour | unclear, 0 |
| 0.8 | sour, sour | off, -1 |
| 0.8 | very_sour | off, -1 |
| 0.8 | bitter + drying | off, +1, `drying=True` |
| 0.8 | balanced | promising |
| 0.8 | balanced, balanced | confirmed |
| 0.8 | sour, bitter | unclear |
| 0.8 | none, sour, sour | off, -1, `tastings=2`, `agreeing=2` |
| 0.8 | none | untasted |
| 0.6 | sour | off, -1 |
| 1.0 | sour, sour | unclear |
| 1.0 | sour x3 | off, -1 |

Also: a second sour 15 days older is ignored, one 13 days older counts, one with `created_at=None` counts.

`TestNoise`: no repeats -> 0.8; seven identical shots -> `sqrt(8*0.64/14)`; twenty identical -> 0.5; repeats of two different beans never form one group.

`TestBeats` at noise 0.8: `[5]` does not beat `[4, 4]`; `[5, 5]` does; `[4, 4]` beats `[2]`, not `[3]`, and beats `[3, 3]`. `estimate_quality` of untasted shots is `None`.

- [ ] **Step 2:** Run `pytest tests/test_taste.py -q`. Expected: import error for `core.taste`.
- [ ] **Step 3: Implement.** `same_recipe` reuses `prep_comparable()` and adds the stricter ratio and temperature rules. `group_recipes` is greedy against each group's first shot and keeps input order. Both estimates share one helper: precision `1/prior_sd² + n/noise²`. Noise: `sqrt((ss + weight*prior²) / (df + weight))`, floored, over `group_recipes`. The verdict order is the spec's table; "confirmed" also needs at least half the tastings at score 0.
- [ ] **Step 4:** Write science.md 5.13: the score and quality tables, the formula, the taster table, and that every value is a judgment call.
- [ ] **Step 5:** Run `pytest tests/test_taste.py -q`, then the full `pytest -q`. Expected: all pass; nothing uses the module yet.
- [ ] **Step 6:** Commit `feat(engine): estimate taste and quality from repeated tastings`.

### Task 2: `correct()` acts on the verdict, and a repeat repeats the real recipe

**Files:**
- Modify: `src/core/brewing.py` (`correct()`)
- Test: `tests/test_brewing_correction.py`

**Interfaces:**
- Consumes: `TasteReading`.
- Produces: `correct(..., taste: TasteReading | None = None)`. `None` means "take the last shot at face value" through `face_value(shot: ShotRecord) -> TasteReading` in `brewing.py`: sour side -> off/-1; bitter -> off/+1, `drying` from the shot; drying with balanced or no taste -> off/+1, `drying=True`; `tasted_right()` -> confirmed; else untasted. Existing direct callers and lever tests therefore keep their results.

- [ ] **Step 1: Write the failing tests**, class `TestTasteVerdict`, on the existing 33-click, 28 s shot:
- `unclear`, in band, sour at 41.4 g -> grind 33, yield 41.4, note contains "again"
- `unclear`, 17 s -> finer (the clock decides)
- `promising`, in band -> grind 33, note contains "promising", none says "on target"
- `promising`, 17 s -> grind 33, `target_time_s` 17
- `confirmed`, last shot sour, in band -> grind 33, yield unchanged
- `off`/-1, `agreeing=2`, last shot balanced -> yield above 36, note contains "twice"
- `off`/+1 with `drying=True` -> one step coarser; with `drying=False` -> shorter yield, same grind
- `confirmed` at 41.4 g with no `taste` argument (balanced shot) -> yield 41.4
- `unclear` at 96 C on the PID machine -> 96 C kept
- sour lever at ratio 2.22 (long end 2.3) on the PID machine -> temperature +1, not yield
- [ ] **Step 2:** Run `pytest tests/test_brewing_correction.py -q`. Expected: the new class fails on the unknown argument.
- [ ] **Step 3: Implement.** Replace every read of `last.taste_axis`, `last.astringent` and `tasted_right(last)` with the reading; only the untasted notes still look at `last.rating`. Every hold (confirmed, promising, unclear, untasted) keeps `ratio * dose` as yield. The first three also keep the last temperature. The "already long" check uses `recipe_ratio_tolerance`.
- [ ] **Step 4:** Run `pytest -q`. Expected: pass. A pre-existing test may change only where it asserted the 1:2 reset on a good cup.
- [ ] **Step 5:** Commit `feat(engine): correct from a taste verdict; a repeat keeps its yield`.

### Task 3: Best recipe and experiments from estimates

**Files:**
- Modify: `src/core/next_step.py`, `src/core/engine.py` (call, `ENGINE_VERSION`), `src/core/eval_harness.py` (call)
- Modify: `docs/science.md` 5.12, `CLAUDE.md` (layout line: add `taste.py`)
- Test: `tests/test_next_step.py`

**Interfaces:**
- Consumes: everything Task 1 produces; `correct(taste=...)`.
- Produces: `best_recipe(bean_history, noise: float) -> BestRecipe | None`, where `BestRecipe` has `shot: ShotRecord`, `shots: tuple[ShotRecord, ...]`, `estimate: Estimate`; it replaces `best_setting`/`BestSetting`. `corrected_recipe(..., setup_history: Sequence[ShotRecord] = ())`: noise is learned from it, or from `bean_history` when empty. Engine passes `history`, harness passes `past`.

- [ ] **Step 1: Rewrite the tests.** Shots newest first; new taster unless noted.

Best recipe:
- `[4/5@33, 5/5@30]` -> best is 30 (equal counts: higher mean)
- `[5/5@31, 4/5@32 x3]` -> best is 32; `[5/5@31 x2, 4/5@32 x3]` -> 31
- the existing "one lucky puck" case still gives 33

Last shot elsewhere (best is `4/5@33 x2`):
- 32 rated 3, bitter -> grind 32, `step is None`
- 32 rated 2, sour -> `return_to_best`, 33
- 32 very sour, unrated -> `return_to_best`
- 32 untasted at 15 s -> `return_to_best`
- 32 rated 4 twice, balanced -> `return_to_best` (tastings used up)
- the existing 31/35 case, heavier-dose case and "nothing tasted right" case stay as they are
- best at click 33 and 41.4 g, last at click 33 and 36 g rated 2 sour -> `step == "return_to_best"`, yield 41.4

Last shot at the best:
- one 4/5 at 33 -> repeat 33, `step is None`
- two 4/5 at 33, 20 s -> `experiment`, 32; at 27, 33 s -> 28
- two 5/5 -> kept, `step is None`, the best shot's time
- 5/5, 5/5, then one sour -> kept, not corrected
- 4/5@32 x3 with one older 5/5@31 -> `experiment`, 31
- no rating on the last shot, 3 days off roast, or `dose_g=17` -> `step is None`

Ruling out (best `4/5@33 x2`, last at 33):
- 32 tried once, sour 2/5 -> next experiment is 34; with 34 used up too -> 32 again
- 32 once very sour, 34 used up -> `step is None`, 33

Search ends: for constant answers (every cup 4/5; every cup away from 33 sour 2/5; every cup away from 33 rated 3), feed each recipe back as the next shot, 20 times. The last 5 recipes are identical and no neighbour of 33 has more than 3 cups.

Noise source: with a `setup_history` of another bean holding 7 identical repeats, one 3/5 at 32 returns to 33 at once.

- [ ] **Step 2:** Run `pytest tests/test_next_step.py -q`. Expected: failures on `best_recipe` and the new outcomes.
- [ ] **Step 3: Implement** the spec's "The next step" list in its order. Decisions the spec leaves open:
  - A repeat, a hold and a correction all go through `correct(taste=reading)`; `remembered_step` returns a recipe only for return, keep-the-top and experiment.
  - Used up: `len(tastings) >= (3 if estimate.mean > best.estimate.mean else 2)`.
  - A neighbour's record is found with `same_recipe(replace(best.shot, grind_clicks=n), s)`.
  - Experimenting on an unproven higher recipe uses `_recipe_of` with its own wording. It is skipped if `dose_g` was given and differs from that recipe's dose by `dose_pair_min_diff_g`.
  - `step` is cleared only if a guardrail moved the grind back to the last shot's setting, not when the recipe asked for that click itself.
- [ ] **Step 4:** Update science.md 5.12 to the new rules, the CLAUDE.md layout line, and `ENGINE_VERSION = "1.4.0"`.
- [ ] **Step 5:** Run `pytest -q && ruff check . && ruff format --check . && mypy src && pyright` with the disposable database. Expected: all green, `docs/openapi.json` unchanged.
- [ ] **Step 6:** Commit `feat(engine): choose the best recipe and experiments from repeated tastings`.

### Task 4: Prove it against 1.3.0

**Files:**
- Create: `tests/_taste_sim.py` (fixture, also runnable), `tests/test_taste_simulation.py`
- Modify: `docs/science.md` 5.13 (results)

**Interfaces — produces:** `run(sigma: float, seeds: range, shots: int = 20) -> SimResult` with `wrong_moves: float`, `shots_to_good: float`, `mean_quality: float`, `final_quality: float`. It may call only `corrected_recipe`, `fit_setup` and other names that exist in 1.3.0, so the same file runs against both versions.

- [ ] **Step 1: Write the simulator.** True taste `m = 0.35*(optimum - clicks) + 1.5*(ratio - 2)`, true quality `5 - 1.2*abs(m)`; the optimum is drawn from 28..38 and the first shot is 4 clicks off. Time follows the prior law through 27.5 s at click 33, with `ln` noise 0.12. Reported taste is `round(m + N(0, sigma))` clipped to ±2, rating `round(quality + N(0, sigma))` clipped to 1..5. A wrong move is a changed grind or yield after a shot whose true `abs(m) < 0.5`, to a recipe whose true quality is lower. `shots_to_good` is the first shot with `abs(m) < 0.5`.
- [ ] **Step 2: Compare.** Run 500 seeds at sigma 0.4, 0.8 and 1.2 against this branch and against `git archive origin/main src` unpacked in the scratchpad.
- [ ] **Step 3: Gate.** Go on only if, at 0.8 and 1.2, wrong moves fall and `mean_quality` over all 20 shots is not lower. **Otherwise stop and take the numbers to the owner; do not tune constants until the simulator agrees.** Report the numbers either way, 0.4 included.
- [ ] **Step 4:** Pin it: `test_taste_simulation.py` runs 100 seeds at 0.8 and asserts wrong moves stay under the measured 1.3.0 value, written as a literal with its source in a comment.
- [ ] **Step 5: Before/after diff.** In the scratchpad, run both versions over 1000 random synthetic histories. Expected: histories without any taste or rating differ only in the yield of a hold; every other difference has a taste or rating in it.
- [ ] **Step 6:** Put the result table in science.md 5.13, run all checks, commit `test(engine): simulate off moments against engine 1.3.0`.

Nothing is pushed or deployed by this plan; both need the owner's word.
