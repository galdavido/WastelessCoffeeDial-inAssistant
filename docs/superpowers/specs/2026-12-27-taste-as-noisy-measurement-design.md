# Taste as a noisy measurement

Short design. Direction and approach (C) chosen in conversation on
2026-12-27. Revised the same day for engine 1.3.0 (PR #17), which added
best-shot memory and grind experiments; this version was approved.

## Why

Time and yield are measured; taste is an opinion that shifts with what the
person ate or drank before. The engine already treats time as noisy (the
deadband), but takes the last taste at face value: one "sour" in the time band
changes the recipe, and one "balanced" holds a setting whatever the clock said.
Earlier tastes of the same recipe are ignored by the correction.

Engine 1.3.0 leans on single cups more (checked by running it): one 4/5 starts
a grind experiment; one 5/5 outranks a setting rated 4/5 three times; one sour
experiment rules that setting out of every later experiment.

## Goals

- One off moment does not steer the recipe; a clear or repeated signal does.
- How much one tasting counts is learned from how consistent this person is.
- The same holds for the 1-5 rating, wherever it picks a setting.
- Nothing new to fill in.

## Non-goals

- Comparing with an earlier cup. People cannot do that reliably from memory.
- Asking about context (food, other coffee).
- Changing the grind-law fit, the time and ratio rules, the taste levers and
  their order, or the pre-infusion comparison.
- Changing the AI suggestion card or the bean lookup.

## Approaches

- **A. Two agreeing tastings before any change.** Simplest, but repeats a
  clearly bad cup.
- **B. Points with fixed weights.** Predictable and easy to explain; the same
  for everybody. This was the recommendation.
- **C, chosen by the owner: estimate taste statistically and learn the
  person's consistency.** Adapts to the taster. Its weakness is thin data, so
  it starts from a prior that behaves like B and moves away slowly.

## Design: taste

### Which tastings belong together

Same coffee, same recipe as the last shot, within 14 days of it:

- same grind; dose within the existing 0.5 g tolerance;
- comparable pre-infusion and pause (existing rule);
- ratio within 0.1;
- brew temperature within 0.5 C. The existing 1 C tolerance is too loose here:
  the temperature lever moves 1 C, so old tastings would count against the new
  recipe.

An untasted last shot still uses earlier tastings of its recipe.

### Score

Existing scale: very sour -2, sour -1, balanced 0, bitter +1, very bitter +2.

- Drying adds 1 to balanced or bitter, capped at +2. With no taste it is +1.
- Sour and drying stays -1 (or -2); it remains a channeling sign elsewhere.
- No taste but rated 4+, not drying: 0. Rated lower: not a tasting.

### Estimate

The recipe's true taste `m` has prior N(0, 1); each tasting is `m` plus noise
of width `s`. The posterior is normal, in closed form. Verdicts, in order:

| Verdict | Condition |
|---|---|
| off (sour or bitter side) | P(m beyond 0.5 on that side) >= 0.65 |
| confirmed | P(abs(m) < 0.5) >= 0.65, and at least half the tastings score 0 |
| promising | not confirmed, every tasting scores 0 |
| unclear | any other mix |
| untasted | no tastings |

The "at least half" rule stops one sour plus one bitter from averaging into a
confirmed balance.

### Learning consistency

`s` is pooled from repeated recipes across all coffees on the setup, grouped
by the rules above, and shrunk like the existing shot noise:
`s = sqrt((ss + 8 * 0.8^2) / (df + 8))`, never below 0.5. The floor is there
because agreement on a five-step scale does not prove zero noise.

| Taster | s | Mild "sour" acts after |
|---|---|---|
| New | 0.8 | 2 tastings |
| Consistent (about 6 agreeing repeats) | 0.6 | 1 tasting |
| Inconsistent | 1.0 | 3 tastings |

"Very sour", "very bitter" and "bitter and drying" act at once in all three.

### What each verdict does

| Verdict | Time in band | Time out of band |
|---|---|---|
| off | today's taste lever | today's grind correction |
| confirmed | keep, or experiment (below) | keep: the cup beats the clock |
| promising | "promising, repeat it" | the same |
| unclear | "not enough to go on, repeat it" | today's grind correction |
| untasted | as today | as today |

- **A repeat repeats the real recipe**: the last shot's own yield and
  temperature. 1.3.0 does this at a 5/5 best shot; an unrated good cup at 1:2.3
  is still sent back to 1:2, and such repeats would never pool.
- The bitter side uses the "drying" lever when at least half of its bitter-side
  tastings were drying.
- The sour lever counts as already at the long end within 0.1 of it, matching
  the pooling tolerance.
- Notes state the count ("sour twice at this recipe"), never a probability.

## Design: best recipe and experiments

This replaces the single-cup decisions inside `next_step.py`. The memory, the
one-step experiment and its labels stay.

### Quality of a recipe

Each tasting gives a quality from 1 to 5:

| Tasting | Quality |
|---|---|
| tasted right | its rating, or 4 if unrated (as today) |
| mild complaint | its rating capped at 3, or 3 if unrated |
| clear complaint: very sour, very bitter, bitter and drying | its rating capped at 2, or 1 if unrated |
| no taste, rated 1-3 | its rating |

A recipe's true quality has prior N(3.5, 1), with rating noise learned exactly
like taste noise but separately (start 0.8, weight 8, floor 0.5). Recipe A beats
B when P(A > B) >= 0.85. Memory groups by the recipe rules above, without the
14-day limit, so the same grind at 1:2 and at 1:2.3 are two recipes.

### Choosing the best

Candidates are recipes where more than half the tastings were right (as
today). Start from the most tasted, then the higher mean, then the older;
another candidate replaces it only if it beats it. So for a new taster one 5/5
does not displace two 4/5s, but two 5/5s do. A lone 5/5 is not forgotten: it is
the next experiment.

### The next step

With a best recipe, first match wins:

1. **Last shot at another recipe.**
   - Best beats it, or its taste verdict is off: go back to the best.
   - It ran out of the time band and is not promising or confirmed: go back.
   - It has used up its tastings (2, or 3 while its estimate is above the
     best's): go back.
   - Otherwise: repeat it once more.
2. **Last shot at the best recipe.**
   - Taste not confirmed: the verdict table above (repeat, or the taste lever).
   - Confirmed, and its rated good cups average 4.5 or more: keep it.
   - Confirmed, last shot rated, ratio and dose unchanged, coffee not
     degassing: experiment.
   - Otherwise: keep it.

Without a best recipe the ordinary correction decides, using the verdict table.

### Which experiment

In order: a recipe with a higher estimate than the best that has not yet proved
it; an untried neighbour one step away (toward the middle of the time band
first, as today); a tried neighbour that is not ruled out.

A setting is ruled out by a clear complaint, or once it has used up its
tastings (2, or 3 while its estimate is above the best's). **One mild bad cup
may send the recipe back but never rules a setting out.** Every setting reaches
a limit, so the search ends: usually at most 4 cups for the two neighbours.

## Added after the final review

Simulated sequences showed gaps in the rules above. These close them:

- **Weighing error.** A ratio within 0.1 of 1:1.8, 1:2 or 1:2.3 counts as that
  ratio, for pooling and for a repeat; any other is kept as measured. The ratio
  band has 0.05 of slack. Without this the target crept with every overshoot,
  and an 18 g dose looped at 1:1.8.
- **Unclear has a limit.** After 5 tastings the side with at least half the cups,
  and more than twice the other side, acts; else mostly balanced is confirmed;
  else the verdict is "scattered" and the advice is to check the puck.
- **A low rating without a taste** (2 or less) blocks promising and confirmed.
- **The best recipe** must not be off lately and must have a ratio the engine
  would recommend.
- **Notes give the real reason** for going back: worse, off, no better after its
  trial, or missed the time.

## Deliberately changed or kept

- Balanced but drying, and drying alone, now need confirmation; today they
  move the grind at once.
- The limit on going far finer than a setting that worked still accepts one
  good tasting. Requiring confirmation would remove that safety limit from
  most histories, or block repeating a promising finer setting.
- An experiment usually costs two cups instead of one, and starts only after a
  confirmed cup.
- No frontend change: 1.3.0 already dropped the history note's promise that the
  setting stays.

## Constraints

- `next_step.corrected_recipe()` stays the one path for both the engine and the
  backtest.
- Pure functions in `brewing.py`, standard library only. No migration, no API
  shape change.
- New constants go in the constants table as `HEURISTIC`, with a new section
  in `docs/science.md`. They are judgment calls, not literature values.
- `ENGINE_VERSION` moves, so old and new recommendations stay separable.

## Checks

- Tests for each verdict, the taster table, pooling boundaries (ratio,
  temperature, age), sour plus bitter, and repeating a 1:2.3 recipe.
- Tests for the three 1.3.0 cases under Why, each branch of the next step, and
  a search that always ends.
- Existing tests, `test_next_step.py` included, that expect one mild tasting or
  one rating to act are updated on purpose.
- The simulator with random taste and rating errors, against 1.3.0: fewer
  wrong moves, and the number of extra shots to reach the target reported.
- A before/after comparison on synthetic histories: only taste- or
  rating-driven recommendations and repeat yields or temperatures may differ.

## Left to the builder

Function names, exact note wording, and how repeated recipes are grouped.
