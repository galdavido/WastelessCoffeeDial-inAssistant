# Shot rating in the wizard, and one meaning of "a shot that worked"

Short design. Approved in conversation on 2026-12-16.

## Why

The engine reads a shot's 1-5 rating in three places, but the shot wizard
never collects one: `FeedbackRequest` has no `rating` field and
`shots.py` saves `rating=None`. The only way to rate is the coffee edit
dialog's "Latest dial-in" field, which overwrites the newest shot. Dev has
37 measured shots and 0 ratings. As a result:

- the pre-infusion comparison in `prep_advice` (>= 3 rated shots at each of
  two durations) can never fire, so a pre-infusion experiment is never
  judged;
- the channeling floor's "finest shot that worked" (`brewing.py:918`)
  accepts rating >= 4 *or* balanced, while `correct()` uses
  `tasted_right()` (balanced, or rated >= 4 with no taste, never drying): a
  sour or drying shot rated 4 loosens the floor;
- a measured shot with no taste falls through `correct()` to "this one
  looks on target", even when rated 1;
- a wizard shot ticked only "drying" (no taste) is graded `partial` and
  never reaches the engine, so the more specific over-extraction marker is
  thrown away.

## Goals

- Rate a shot (optional, 1-5) in the wizard's taste step; see it in the
  shot history.
- One definition of "worked" in the engine: `tasted_right()`.
- A shot with no taste is never called "on target" unless it was rated
  >= 4.
- Drying with no taste counts as an outcome and moves the grind one step
  coarser.

## Non-goals

- Making taste or rating required. Quick logging stays quick.
- Changing `prep_advice` itself: it starts working once ratings exist.
- The coffee edit dialog's rating field stays as it is.

## Approaches

- **A, chosen: rating in the wizard.** One optional extra tap; the engine's
  rating paths come alive and the fixes above have data to act on. Rating
  says "how good overall", which taste (a direction) cannot: a balanced but
  flat shot, and the pre-infusion comparison, need it.
- B, rejected: drop rating from the engine and decide everything from taste
  and the drying flag. Simpler, no extra tap, but loses "fine, not great"
  and leaves the pre-infusion comparison without a metric.

## Design

**Wizard (step 3).** A "Rating" row of five toggle buttons, 1-5, styled
like the taste scale, below it; tapping the selected one clears it. Sent as
`rating` with the shot. Reset with the wizard.

**API.** `FeedbackRequest.rating: int | None`, 1-5 enforced by the model
(422 outside it). Saved on the row. `docs/openapi.json` regenerated.

**Grading.** `classify_data_quality` counts an outcome when rating or taste
is given, or `astringent is True` (the wizard always sends a boolean, so
`False` must not count).

**History.** The shot history shows the rating ("4/5") when present.

**Engine** (`ENGINE_VERSION` 1.1.0 -> 1.2.0):

- `finest_useful_clicks`' acceptable shots are `tasted_right(s)`.
- `correct()`, after the time rules, when there is no taste:
  - drying -> one step coarser (same note style as "drying and bitter");
  - else rated >= 4 -> "looks on target, repeat it" (unchanged);
  - else rated 1-2 -> hold every number; note: rated low, but without a
    taste there is no telling which way to go -- mark it sour or bitter;
  - else (rating 3 or none) -> hold; note: no taste given -- if it was good
    repeat it, otherwise mark how it tasted.
- Balanced and the taste branches are unchanged.

**Frontend assets.** `sw.js` cache bump and matching `?v=` on `index.html`
and `admin.html`.

## Tests

Test-first: `correct()` no-taste branches and the floor's acceptable set in
the brewing unit tests; `test_api_flows.py` for a rated wizard shot saved
and returned in history, an out-of-range rating rejected, and a drying-only
shot graded measured.

## Left to the builder

Exact copy of the two hold notes and the rating row's label; where the
rating sits in the history row.
