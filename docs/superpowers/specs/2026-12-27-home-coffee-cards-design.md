# Home page coffee cards

Mockups: https://claude.ai/artifact/Mk9KqeaUz2WMrHnrVufysC, page "C variációk",
artboard "C4 · Zacskóváltáshoz". Pull and menu: page "Első kör".

## Why

The owner has several bags open and switches between them. The current card
shows barely two coffees a screen, repeats the origin up to three times, has a
"Dial in" button that does what tapping the card does, and leaves out the last
grind, which is the first thing to change when switching bags.

## Decided by the owner

- Direction C: the landscape fills the whole card, tinted with the muted
  colours of the origin's flag. The muted strength, not the stronger one.
- Card content C4 (below).
- Pull-to-refresh replaces the Refresh button.
- Remove "Photograph the bag for a recipe" and "Tap one to dial it in".

## The card

- Top: flag and origin; the ⋯ button (44 px target).
- Name on one line, cut with an ellipsis.
- "Medium roast · AVX", then "Today · 33 days off roast".
- Right: the last shot's grind, large, labelled "last grind".
- A missing or "Unknown" value is left out, never shown as a placeholder.
- The grind shows only when the last shot used the active setup's grinder.
  Switching setup redraws the cards. No older shot is searched for: if the
  last one was on another grinder, there is no number.
- Tapping the card, or Enter / Space on it, opens the recipe. No "Dial in".

## The ⋯ menu

A bottom sheet using the existing dialog: Bag photo (only if there is one),
Edit, Delete (keeps its confirmation). "Found online" sources leave the card;
the editor already shows them.

## The landscape

- A palette per country already in `ORIGIN_FLAGS`: sky, sun, three ridges.
- A blend takes one ridge from each of its first three countries.
- An unrecognised origin keeps a neutral dusk palette.
- Ridge shape and sun position come from the coffee's name, so two coffees
  from one country differ. A dark scrim keeps the text at 4.5:1 or better.

## Pull-to-refresh

- Home only, only when scrolled to the top and with no dialog open. The app's
  dial turns with the pull; past the threshold, releasing reloads the list.
- The current cards stay up while it loads. On failure they stay, with a toast.
- Under `prefers-reduced-motion` the dial does not spin.
- With a mouse there is no pull: the list reloads on opening Home, as today.

## Top of the page

"New coffee?", a pencil button (the old Add, labelled "Add by hand" for screen
readers) and Scan bag. "Your coffees" stands alone as a heading.

## Approaches

1. **Frontend only (chosen).** `GET /api/logs` already returns everything the
   card needs, and the browser compares the grinder with the active setup's.
2. **Server returns the last grind on the active grinder.** Would also find
   older shots, but changes the API contract for a case that mostly concerns
   finished bags.
3. **Show the engine's next grind.** One recommendation per coffee on every
   home load; slower, and the recipe page already does it.

## Non-goals

No API, database or engine change. No sorting, search or archive. The recipe
page's own coffee card stays as it is.

## Left to the builder

- Wide screens (900 px up): cards in a two- or three-column grid.
- The CSP forbids inline styles: colours go in as SVG attributes.
- Bump `sw.js` CACHE and `?v=`. v61 is claimed by the unmerged accounts branch,
  so check which number is free when merging.
- Checks: a rendered phone-size and wide screen, the pull gesture with
  emulated touch, existing tests. The feel of the pull on a real iPhone is the
  owner's to confirm.
