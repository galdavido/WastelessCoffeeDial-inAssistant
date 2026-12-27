# Recommended values in the shot wizard

**Why.** Step 1 of the wizard pre-fills grind, dose and temperature, and the
timer shows only a clock. Once a value is changed, or a shot is running, what
the engine recommended is no longer visible.

**Decided by the owner (2026-12-27), from clickable mockups:** rulers for
step 1, targets on the existing ring for the timer, and pre-infusion/rest
labelled "your usual" when the engine is only repeating the habit.

## Approaches

- Step 1: a slider with a mark, or a **ruler dragged under a fixed needle**
  (picked: finer to set).
- Timer: **marks on the ring** (picked: closest to today's timer), or one lane
  per phase.

## Behaviour

- Each ruler moves in 0.5, or in whole dial steps on a grinder whose step is
  coarser than that. It also stops on the recommended value, which on a
  stepless dial can be a tenth like 19.4. The − / + buttons move by the
  grinder's own step, and the number can still be typed.
- A green mark and "Back to N" show the recommendation; a note gives the
  difference ("1.1 coarser"). With no recommendation there is no mark.
- The timer marks the current phase's target on the ring, shows what was set,
  and lists all three phases against their targets.
- During the pull, "Stop at N g" is the most prominent instruction: the engine
  aims at taste, and a dominant clock would bias the logged times.

## Constraints

- Every number comes from the engine. `recipe.prep_is_usual` tells the browser
  whether pre-infusion and rest are the habit or a recommendation.
- No recipe number changes, so `ENGINE_VERSION` stays.
- Dragging ticks through `navigator.vibrate` where it exists. iPhones have no
  such API, and iOS 26.5 reportedly closed the hidden-switch workaround for
  anything but a real tap, so a dragged ruler stays silent there.
