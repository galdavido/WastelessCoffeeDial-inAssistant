# Gear: pick a grinder and a machine, and look up what they can do

Status: **approach and design approved by the owner in chat** (2026-12-27).
Builds on accounts mode (PR #22).

## Why

Friends will soon sign in by e-mail. Setting up must take a minute or two and
no knowledge of the app. Nobody keeps several named setups, the owner included.

## Goals

- "Setup" disappears from the screen. There are two lists: the current grinder
  and the current machine.
- A new user is asked for both, and gets no recipe until they answer.
- Type a maker and a model, press one button, and the model on the owner's
  computer fills in what it can find, each value with its source.
- No shot and no learned grind is lost.

## Non-goals

- Running anywhere but the owner's computer. If that changes, the search needs
  a different path to the model.
- Looking up without being asked; correcting entries that already exist;
  recognising gear from a photo.

## Failure would be

- A wrong number that looks certain. A blank is safe: the engine abstains.
- Splitting or mixing the history of two grinders.
- Friends' searches getting the owner's address blocked by search engines.

## What exists today

- What the engine learns belongs to a setup row: one grinder with one machine.
  The owner has 39 shots on one pair and 16 on another.
- A new user silently gets the first shared grinder and machine.
- The web search and local model run in the dev stack, for the nightly coffee
  lookup, and only dev can reach them.

## Approaches

- **A, chosen: keep the setup row as a hidden pair.** Choosing gear finds or
  creates the row for that pair. History returns when you switch back, and the
  engine, shots and database keep their shape.
- B, rejected: drop setups and key history on grinder and machine columns.
  Same behaviour for the user; rewrites the engine's queries and live data.
- C, rejected: one setup per user, edited in place. A new grinder would inherit
  the old one's click numbers.

For the search:

- **A, chosen: a queue in the database, worked off one at a time by the app.**
  A search takes 1-2 minutes, the GPU holds one model, and a locked phone must
  not lose the result.
- B, rejected: answer within the request. Phones drop it, and two people at
  once would compete for the GPU.

## Design

### Choosing gear

- Settings has one card, "Your gear": Grinder and Machine lists, with an add
  button for each and an edit button for your own entries.
- The header shows both names. Tapping it opens the same two lists.
- With nothing chosen, the app opens that dialog on start. Recipe routes answer
  409 "Choose your grinder and machine first".
- Existing users keep what is active now. If a pair has several setup rows, the
  one with the most shots is used, then the oldest.
- An entry can be deleted unless it is currently chosen, has shots, or someone
  else uses it. Leftover pairs without shots go with it.
- The equipment form keeps its fields. Its type is fixed by the button that
  opened it. A newly added entry becomes the chosen one.
- The shared K6 gets its known 16 microns a click when a new database is made;
  nobody could edit that blank entry.

### Looking up

- "Look up the details" is enabled once maker and model are filled in, and is
  hidden where the search is not running.
- It fills **empty** fields only. The user saves. Nothing is saved for them.
- Looked up: dial range, microns per click, burr type; basket size, brew
  temperature range, whether the temperature can be set. Not the click step or
  which way is finer: pages rarely say either.
- The model only points at a phrase. Code accepts it when the phrase is on the
  page, names the right unit beside the right word, and is plausible.
- The maker's own site decides. Otherwise two agreeing sites do. A value from
  one site is filled in but marked "one site only, please check". Sites that
  disagree leave the field blank.
- While it runs the form says how many are ahead. The app stays usable; the
  dialog can be closed and the same search picked up again.
- A result is kept for everyone, by maker and model. A search that found
  nothing may be repeated after a day.
- Limits: 10 new searches a person a day, 20 waiting in all.

### Trial, 2026-12-27

Four products were read with the existing search and model: 70-100 s each.
Every quote needs checking in code, because most were on the page and still
wrong: "10 clicks" given as microns, 55 °C as a brew temperature, a cup's 32 g
as the basket. For the J-Ultra three sites agreed on 8 microns. For the Encore
ESP they disagreed. The fifth product got no results: the search engines had
started refusing after four quick searches.

### Reaching the model

The search and model services join a network of their own, `wcda-lookup`. An
overlay file connects another stack's app to it. No database is on it, and dev's
app is not either.

## Calls made here, for the owner to check

- The limits above, and one day before a fruitless search may be repeated.
- One-site values are filled in, with a warning, rather than left out.
- The old setup routes are removed, not kept beside the new one.
- Screens are in English, like the app.
