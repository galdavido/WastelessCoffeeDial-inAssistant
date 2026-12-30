# CLAUDE.md

Rules and traps for working in this repo. How to configure, run, test and
lay it out is in [`README.md`](README.md); this file does not repeat those
commands.

## What this is

**Wasteless Coffee Dial-in Assistant** — a FastAPI + Google Gemini espresso
dial-in helper with a vanilla-JS PWA frontend. Scan a coffee bag, get a
grind/dose/temperature recipe informed by your own past logs (RAG over a
Postgres history).

## Session state — read this first

`docs/SESSION-STATE.md` is the working memory for whatever task is in flight,
so it survives a disconnect or a context reset. It is deliberately separate
from the three things that already exist: this file is durable repo truth,
auto-memory holds cross-session lessons, and `git log` is what shipped —
none of them hold "where are we in this job."

- **First action of every ask:** read `docs/SESSION-STATE.md`.
- **Update it after any meaningful step**, and *always before* a long or
  risky operation (deploy, migration, container rebuild) so an interruption
  mid-op is recoverable.
- **On task completion:** move `Now` into `Done this thread`, clear
  `Next steps`, promote anything under `System notes discovered` into this
  file or auto-memory, and trim `Done this thread` back to ~10 lines.
- Keep every section short — it is working memory, not a changelog.
- **It is gitignored and local-only:** update it, but never commit it.

## Layout

The tree is in README's "Project layout"; what it does not say:

- `src/core/routes/` — one `APIRouter` per area: `meta` (shell, health,
  version, whoami), `account` (sign-in, export, deletion), `recipe` (scan, recommendation, feedback, photos),
  `coffees` (library + shot history), `gear` (current grinder and machine, equipment,
  lookups, settings),
  `reports` (bug reports, accounts mode only).
  `common.py` holds `STATIC_DIR` and the request-scoped `active_setup`
  dependency.
- `src/core/` — `web_server.py` (entry), `web_schemas.py` (request models),
  `api_schemas.py` (response models), `openapi_export.py` (writes
  `docs/openapi.json`), the route helpers
  (`parsing.py`, `beans.py`, `setups.py`, `shots.py`), `auth.py` (the three
  modes), accounts mode's `accounts.py`, `auth_codes.py`, `mailer.py`,
  `account_data.py`, `bug_reports.py`, `housekeeping.py`, `ai_budget.py` (AI
  uses a day) and `body_limit.py`, `pictures.py` (every uploaded picture goes
  through it, one at a time), `request_id.py` (the id a report shares
  with the log), `uploads.py` (whose each photo is),
  DB bootstrap/session, and the engine: `engine.py` orchestrates `retrieval.py`
  → `calibration.py` → `next_step.py` (best-recipe memory, then the correction)
  → `brewing.py` (pure, no DB) → `choked.py` (pure; the last word on the grind) → rationale. `taste.py` (pure) pools the tastings
  of one recipe and learns how consistent the taster is; `next_step.py` uses it.
  `eval_harness.py` + `backtest_cli.py` measure it; `time_models.py` is the
  model interface the harness scores, and `challengers.py` the scikit-learn
  models it compares against the engine (offline only -- the web image has no
  scikit-learn, and `tests/test_model_compare.py` fails if anything else
  imports it). `admin_*.py` is the
  dev-only dashboard.
- `src/ai/` — the Gemini calls: `vision.py` (bag OCR), `rationale.py`
  (prose around numbers the engine already fixed); `model_selection.py` holds
  the model fallback chain, the time budgets and the shared `json_config()`.
- `src/database/` — SQLAlchemy 2.0 models + engine (the one place `.env` is
  loaded).
- `src/web/static/` — the PWA: `index.html`, `app.js`, `sound.js`, `style.css`, `sw.js`.
- `migrations/` — Alembic. `tests/` — pytest; the support files beside the
  tests are `_sim.py` (physics simulator, a test fixture), `_fixtures.py` (the
  shared K6 grinder and 18 g basket machine), `_db.py` (real-Postgres test
  support, including the `Seeded` helper) and `_js.py` (runs functions cut out
  of `app.js` by name in node; `tests/test_app_js.py` uses it).
- Package layout: code lives under `src/` (`pyproject.toml` `package-dir`).

## The two instances

The dev and prod stacks run side by side on one host, so they must not share a
port: **dev owns `8082`, prod owns `8081`.** The commands that bring each one
up are in README's "Run it".

- **Dev is not a scratch instance.** It is the one used day to day, and its DB
  holds the real bean/shot history: treat its data like production data. It is
  on the LAN at `http://192.168.50.202:8082` and over tailnet HTTPS at
  `https://docker-server.tail844e55.ts.net:8443` (Serve; the secure context the
  shot timer's wake lock needs).
- **Prod binds to loopback only** (`127.0.0.1:8081`), fronted by
  `tailscale serve` on 443 (command in `docs/tailscale-setup.md`). Friends
  reach it at the tailnet HTTPS URL, not on the LAN. `WCDA_PROD_BIND` can
  widen that bind address, but **only** together with `WCDA_AUTH_MODE=single`
  — publishing on `0.0.0.0` while in `tailscale` mode lets anyone on the LAN
  forge the identity header.
- Identity headers are populated for tailnet users, **including external users
  who accepted a node share** — that is what lets friends in — but never for
  *tagged* devices, which is the usual cause of an unexpected 401.
  `GET /api/whoami` reports the resolved owner and mode, and touches no DB.
- Host-side Tailscale setup (Serve, the ACL that keeps shared friends off this
  box's other services, inviting people, claiming pre-multi-user rows):
  **`docs/tailscale-setup.md`**.
- **Accounts mode (`WCDA_AUTH_MODE=accounts`) is for invited friends, over a
  public link.** `WCDA_INVITED_EMAILS` says who may sign in, and startup stops
  without it. `compose.invited.yaml` is the real stack: port **`8085`**, loopback
  only, settings in `.env.invited`, real data once friends use it; see
  `docs/invited-setup.md`. **Only port 10000 may ever be on Funnel**: 443 and
  8443 are the friends' and the dev instance, and must stay tailnet only.
  `compose.accounts.yaml` is the try-out stack: port **`8084`**, own
  volumes, throwaway data. **Never switch dev to it**: the history belongs to
  `owner` and would seem to vanish. Export, deletion and the photo sweep exist
  in this mode only, so they cannot reach the dev or friends data. A new table
  with an `owner` column must be added to `account_data.purge_owner`;
  `tests/test_account_data.py` fails until it is.
- **Admin dashboard (dev only):** `/admin` on 8082 reads the **prod** database
  live through a `SELECT`-only role (create it once with
  `scripts/create_readonly_role.sql`). It is mounted only when both
  `WCDA_ADMIN_DATABASE_URL` and `WCDA_ADMIN_TOKEN` are set — that is the dev
  instance and never prod, so prod's attack surface is unchanged. It comes up
  through the `compose.admin.yaml` overlay, which is separate because it joins
  `wcda-prod_backend`, and a missing external network is a hard startup
  failure: folding it into `compose.yaml` would stop the daily driver whenever
  the prod stack is down.
- **A container on two compose networks resolves a bare service name to
  whichever stack answers first.** Both projects have a service called `db`, so
  once the overlay put the dev web container on `wcda-prod_backend` its plain
  `db` started resolving to the *prod* database: the dev app read the friends'
  rows for half a day and showed an empty list, because the dev owner owns
  nothing there. Nothing was written, but only by luck. So: the dev database is
  addressed **only** as `wcda-dev-db` (a network alias that exists on one
  network), the admin URL uses the **container** name `wcda-prod-db-1`, and
  `tests/test_admin.py` fails if a bare `db` comes back. The app logs
  `Database: ...` at startup — check it in `docker logs` when data looks
  missing.
- To ship a change to the running prod app, use the **`deploy` skill**.

## Database

- **The compose stacks stay on `pgvector/pgvector:pg16`**, although no
  migration uses `vector` and CI and the tests run on plain Postgres 16.
  Migration 0009 dropped the extension and the unmodelled `scraped_equipment`
  table (a `vector(768)` column) left from the pre-Alembic schema; swapping the
  image under a live volume is risk for no gain. To confirm on the host: `\dx`
  and `\dt scraped_equipment` in `psql` should show neither.
- Migrations are hand-written; **never autogenerate**.
- **Equipment is shared but owned.** Everyone can pick any entry to brew with;
  only `equipment.owner` may edit or delete it, and owner-NULL rows (the
  seeded hardware) are read-only. Migration 0007 backfilled owners — see
  `docs/tailscale-setup.md` for reassigning a row.
- **Despite the `.sql.gz` name the nightly dumps are plain, uncompressed
  SQL**: piping them through `gunzip` fails with "not in gzip format". The
  restore command is in README's "Database".
- **`docker compose up -d --build web` starts only `web` and its `depends_on`,
  never `db-backup`** — bring the stack up without naming a service, or the
  nightly dump quietly never runs.
- **Volume names follow the compose project name, so renaming a project
  orphans its data** — naming the projects in 2026-08 did exactly that. The
  orphaned database was deliberately discarded on 2026-09-08, so do not go
  looking for it: the live data is `wcda_postgres_data` (dev, history from
  2026-09-06) and `wcda-prod_postgres_data` (prod). The old
  `wastelesscoffeedial-inassistant_log_images` volume is still dangling (known,
  not live data).
- **Never run `docker volume prune` or `docker system prune --volumes`**
  here: the two stacks' live volumes are only ever attached while their
  containers exist, and a stopped stack's data would go with it. Check
  `docker volume ls` before assuming a fresh start is safe.

## Tests, lint, types

The commands are in README's "Tests and checks".

- `tests/test_api_flows.py` drives the real routes, engine and Postgres with
  only the Gemini calls stubbed, one fresh Tailscale user per test. It needs
  `DATABASE_URL` pointing at a **disposable** database, skips when none is
  reachable, and **fails** instead when `CI` is set. New API behaviour gets a
  test there.
- **`docs/openapi.json` is the API contract, generated and committed.**
  Changing a request or response shape means updating its model
  (`web_schemas.py` / `api_schemas.py`) and running
  `python -m core.openapi_export`; `tests/test_openapi.py` fails until you do,
  and also fails on any `/api/` route without a `response_model`. There is no
  runtime `/openapi.json`, `/docs` or `/redoc` (`openapi_url=None`).
- **Pyright runs strict over `src`, `tests` and `migrations`** (`[tool.pyright]`
  in `pyproject.toml`, which Pylance reads too), alongside mypy rather than
  instead of it. Its version is pinned: each release adds checks. It targets
  3.14, the interpreter every image runs -- at 3.12 typeshed lacks
  `string.templatelib` and pyright reports the 3.14 stdlib's own source; mypy
  keeps the 3.12 floor. Silence one rule on one line,
  `# pyright: ignore[ruleName]`, with the reason beside it; a test reaching a
  private helper marks the import with `reportPrivateUsage`.
- **CI's Postgres service is plain `postgres:16-alpine`** — a migration that
  runs `CREATE EXTENSION vector` would fail CI; add pgvector to the CI service
  if that ever happens.

## Frontend conventions

- No build step, no framework. Edit the files in `src/web/static/` directly.
- **Type and colour live in `:root` in `style.css`.** Instrument Serif sets
  headings, the shot clock and filled buttons; Hanken Grotesk does the rest.
  Both are **self-hosted** in `static/fonts/` and precached by `sw.js` — they
  have to be, because the CSP is `default-src 'self'` with no `font-src`, so
  Google Fonts is blocked outright.
- **The CSP also blocks inline styles**: no `<style>` blocks, and no `style=""`
  inside an `innerHTML` template. Dynamic values go through
  `element.style.setProperty()` (CSSOM, which is not blocked) or a data
  attribute the stylesheet reads.
- The look is warm and muted, never neon, and controls are printed rather than
  glossy — flat fills with a letterpress keyline, no gradients or white inner
  highlights. Chart series in `admin.css` are three separate hues, not three
  shades of clay, because muted earth tones alone fail colour-blind separation.
- **`sw.js` has `const CACHE = 'wcda-vN'` — bump N on every change to a static
  asset** so clients fetch the new bundle, and move the `?v=` on the CSS/JS
  tags in **every** page (`index.html` and `admin.html`) to match;
  `tests/test_web_app.py` asserts they agree, and that neither page carries
  an inline style. The service worker is network-first
  for the app shell (HTML/JS/CSS), cache-only as an offline fallback.
- Over plain HTTP on a bare IP the service worker does not register (not a
  secure context); Add-to-Home-Screen still works.

## Gotchas

- **FastAPI matches routes in definition order.** Declare literal paths before
  parameterised siblings, or the literal is parsed as an id.
- **A bag photo has an owner in every mode** (`uploads`, migration 0015).
  `/api/log-images/` answers 404 to anyone else, and a shot can only attach
  the caller's own photo.
- **The kept photo is a cleaned, smaller copy** (`pictures.clean_jpeg`), never
  the uploaded file, which says where it was taken. `app.js` shrinks big photos
  before sending them.
- **A shot sent twice is stored once** (`shots._saved_already`): the same outcome
  on the same `recommendation_id` is a save whose answer was lost. The app must
  keep using each recipe for one shot only.
- **A choked shot is never a measurement** (`dial_in_logs.choked`,
  `core/choked.py`): it has no time, weight or taste, and only keeps this
  coffee's grind coarser. Outcomes are written through `shots.outcome_columns`,
  which sees to that and grades the shot.
- **`benchTurn` in `app.js` goes up when another coffee is opened.** Anything that
  awaits and then writes to the bench compares it first, or a slow scan lands
  under somebody's running shot. Saving a shot holds the wizard open instead
  (`savingShot`).
- **In `app.js`, call the API through `apiFetch`, not `fetch`**: it is what
  asks to sign in again when a session has ended, then repeats the request. A
  test enforces it.
- **Every number comes from the engine.** Doses, grinds, yields and
  temperatures are decided in `core/` and returned as `recipe`; the browser
  only displays them, and Gemini's prose is checked against them
  (`ai/rationale.scrub_numerals`). Don't compute a recipe number in `app.js`.
- **The one exception is the experimental AI card** (`ai/suggestion.py`,
  `POST /api/ai-suggestion`): there the model picks the numbers, checked only
  against the hardware. It never sees the engine's recipe and is never merged into
  it; its rows are `recommendations.source = 'ai'`. `WCDA_AI_SUGGESTION` turns it
  on, in `compose.yaml` only, so it is absent from prod. Every
  shot stores both proposals (`recommendation_id`, `ai_recommendation_id`) beside
  what was set; if the card was not asked for, the AI is asked after the save, from
  the facts as they were before the shot (`inputs_json.shown = false`).
  `wcda-backtest` tallies both.
- **The sound timer only watches** (`static/sound.js`, `WCDA_SOUND_TIMER`, dev
  only). It hears the pump go on-off-on-off and times it beside the taps; the taps
  are what is logged. Audio, the learned spectrum and the comparisons stay in the
  phone's `localStorage`. The flag also opens `microphone` in Permissions-Policy.
- **The nightly bean lookup never overwrites and never trusts the model**
  (`core/bean_lookup.py`, `ai/web_lookup.py`; dev only, `WCDA_BEAN_LOOKUP`). It
  fills only an unknown roast level or process. The local model points at a
  phrase; code checks it is on the page and maps it to a fixed label, and the
  roaster's own site or two agreeing shops must state it. `beans.looked_up` keeps
  the page. Gemini's `google_search` tool returned 429 on every model under this
  project's key (2026-12-27), which is why it is self-hosted.
- **A `BrewSetup` row is a hidden pair, one grinder with one machine.** Users
  choose the two (`PUT /api/gear`); `setups.choose_gear` finds or creates the
  row. What the engine learns is keyed to it, so never edit a row's grinder in
  place: its clicks would be read on another dial. No active pair is a 409 from
  every recipe route, but a 409 can also mean "another account is signed in".
- **The gear lookup offers, it never saves** (`core/gear_lookup.py`,
  `ai/gear_specs.py`, `WCDA_GEAR_LOOKUP`). The local model points at a phrase;
  `values_in` wants it on the page with the right unit beside the right word. A
  new misreading goes into the table in `tests/test_gear_specs.py` first.
- **`wcda-lookup` is the network other stacks reach SearXNG and Ollama on**
  (`compose.lookup.yaml`). No database may join it (the bare-`db` trap above),
  nor dev's `web`, which has no sign-in.
- **Response models forbid unknown keys and require every field**, so a
  serializer key missing from its model in `api_schemas.py` is a 500
  (`ResponseValidationError` names the field), not a silently dropped field.
  That is the point: it fails in `test_api_flows.py` before `app.js` misses
  it. `CoffeeDataOut` is the one loose model (it echoes the client's
  `coffee_data`), and the two recipe routes use
  `response_model_exclude_unset=True` so its defaults add no null keys.
- **The Gemini chain is bounded by a wall-clock budget, not by the API's
  mood.** `try_model_candidates` takes a whole-chain `budget_s` and a
  per-attempt `attempt_timeout_s`, set in `ai/model_selection.py`: 4 s and
  2 s for the rationale (`DEFAULT_BUDGET_S`, `DEFAULT_ATTEMPT_TIMEOUT_S`),
  45 s and 22 s for bag OCR (`VISION_BUDGET_S`, `VISION_ATTEMPT_TIMEOUT_S`).
  It enforces them client-side in a worker thread, because the SDK cannot:
  `HttpOptions.timeout` also populates `X-Server-Timeout`, which the API
  rejects below 10s, and the SDK passes `timeout=None` on each request,
  overriding any `client_args` timeout. An over-budget attempt is *abandoned*,
  not cancelled — hence `shutdown(wait=False)`, since the executor's `__exit__`
  would join exactly the thread being abandoned.
- **Model availability must be checked by calling, not by `models.list`.**
  `gemini-2.5-flash-lite` was still listed while returning 404 "no longer
  available" on every call. A 404 or a 503 now *skips* to the next candidate;
  only a chain-wide fault (bad API key, permission denied) stops it.
- **The rationale's numeral allow-list covers the whole engine-authored
  prompt**, not just `recipe.numeric_tokens()`. The engine's notes and
  confidence label name past grind settings and shot counts, and the prompt
  invites the model to explain them — scoping the list to the recipe alone
  rejected good answers for quoting the engine back.
- `git commit` trailer: `Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>`.

## Decided, don't reopen

Settled by the owner; each stays as is unless there is a new reason.

- **HEIC photos are refused.** Pillow has no HEIF decoder installed, and
  phones convert HEIC to JPEG when a web page asks for an image. One more
  native dependency in a read-only container isn't worth it.
- **`/api/logs/*` keeps its name.** It manages coffees, not shots, but a
  rename would break cached clients to fix a name. `core/routes/coffees.py`
  explains it in its first lines.
- **`pip-audit` stays advisory in CI.** Advisories arrive without any code
  change and would redden unrelated PRs. Read its output whenever
  dependencies are bumped.
- **Espresso only (2026-10-15).** Pour-over, moka, ristretto and lungo were
  removed from the engine, API, database (migration 0010) and PWA; equipment
  is a grinder or an espresso machine. The research is kept in
  `docs/science.md` Appendix A. When moka returns it needs its own flow: its
  extract averages ~80 °C and the final sputtering phase extracts the
  harshest compounds (Navarini 2009), which argues for a heat-cut prompt
  rather than a grind change.
