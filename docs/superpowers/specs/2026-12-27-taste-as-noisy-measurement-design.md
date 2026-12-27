# Taste as a noisy measurement

Short design. Direction and approach (C) chosen in conversation on
2026-12-27; this document awaits approval.

## Why

Time and yield are measured; taste is an opinion that shifts with what the
person ate or drank before. The engine already treats time as noisy (the
deadband), but takes the last taste at face value: one "sour" in the time band
changes the recipe, and one "balanced" holds a setting whatever the clock said.
Earlier tastes of the same recipe are ignored.

## Goals

- One off moment does not steer the recipe; a clear or repeated signal does.
- How much one tasting counts is learned from how consistent this person is.
- Nothing new to fill in.

## Non-goals

- Comparing with an earlier cup. People cannot do that reliably from memory.
- Asking about context (food, other coffee).
- Changing the grind-law fit, the time and ratio rules, the taste levers and
  their order, or the pre-infusion comparison.

## Approaches

- **A. Two agreeing tastings before any change.** Simplest, but repeats a
  clearly bad cup.
- **B. Points with fixed weights.** Predictable and easy to explain; the same
  for everybody. This was the recommendation.
- **C, chosen by the owner: estimate taste statistically and learn the
  person's consistency.** Adapts to the taster. Its weakness is thin data, so
  it starts from a prior that behaves like B and moves away slowly.

## Design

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
| confirmed | keep | keep: the cup beats the clock |
| promising | "promising, repeat it" | the same |
| unclear | "not enough to go on, repeat it" | today's grind correction |
| untasted | as today | as today |

- **A repeat repeats the real recipe**: the last shot's own yield and
  temperature. Today "keep it" returns the yield to 1:2, so a cup that became
  good at 1:2.3 is not the one repeated, and repeats would never pool.
- The bitter side uses the "drying" lever when at least half of its bitter-side
  tastings were drying.
- The sour lever counts as already at the long end within 0.1 of it, matching
  the pooling tolerance.
- Notes state the count ("sour twice at this recipe"), never a probability.

### Deliberately changed or kept

- Balanced but drying, and drying alone, now need confirmation; today they
  move the grind at once.
- The limit on going far finer than a setting that worked still accepts one
  good tasting. Requiring confirmation would remove that safety limit from
  most histories, or block repeating a promising finer setting.
- The history note promises "the setting stays" after one good shot. It is
  reworded so that it cannot contradict the recipe; `sw.js` and `?v=` move.

## Constraints

- Pure functions in `brewing.py`, standard library only. No migration, no API
  shape change.
- New constants go in the constants table as `HEURISTIC`, with a new section
  in `docs/science.md`. They are judgment calls, not literature values.
- `ENGINE_VERSION` moves, so old and new recommendations stay separable.

## Checks

- Tests for each verdict, the taster table, pooling boundaries (ratio,
  temperature, age), sour plus bitter, and repeating a 1:2.3 recipe.
- Existing tests that expect one mild tasting to act are updated on purpose.
- The simulator with random taste errors: fewer wrong moves than today, and
  the number of extra shots to reach the target reported.
- A before/after comparison on synthetic histories: only taste-driven
  recommendations and repeat yields or temperatures may differ.

## Left to the builder

Function names, exact note wording, and how repeated recipes are grouped.
