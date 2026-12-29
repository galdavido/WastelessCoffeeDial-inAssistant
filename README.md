# Wasteless Coffee Dial-in Assistant (WCDA)

An espresso dial-in helper. Photograph a coffee bag, and the app reads it
with Gemini and gives you a starting recipe — grind, dose, yield,
temperature — worked out from your own logged shots on your own grinder. Log
how each shot ran and tasted, and the next recipe is corrected from it.

Every number comes from a deterministic engine (`src/core/brewing.py`,
`calibration.py`, `engine.py`), grounded in [`docs/science.md`](docs/science.md).
The language model only reads the bag and writes the explanation, and a
numeric allow-list rejects any figure it tries to add.

FastAPI + SQLAlchemy + PostgreSQL, with a vanilla-JS PWA front end (no build
step).

## How a request flows

1. `POST /api/analyze` reads the bag photo: `ai/vision.analyze_coffee_bag`.
2. `POST /api/recommendation` calls `core/engine.recommend`, which pulls your
   past shots on this grinder and machine (`retrieval.fetch_calibration_shots`)...
3. ...fits the grinder's response to them (`calibration.fit_setup`)...
4. ...corrects from this coffee's latest shot (`brewing.correct`) or, for a
   new coffee, solves the fit for the target (`brewing.clicks_for_target`),
   then clamps every field to the gear (`brewing.apply_guardrails`)...
5. ...and has Gemini explain it (`ai/rationale.write_rationale`), with a
   deterministic template (`render_template`) when it is slow or unavailable.

## Two instances

| | Dev (daily driver) | Prod (friends) |
| --- | --- | --- |
| Compose file | `compose.yaml` (project `wcda`) | `compose.prod.yaml` (project `wcda-prod`) |
| Web | `0.0.0.0:8082` — on the LAN | `127.0.0.1:8081` — behind `tailscale serve` |
| Identity | `WCDA_AUTH_MODE=single`: one implicit owner | `WCDA_AUTH_MODE=tailscale`: the `Tailscale-User-Login` header |
| Postgres | `127.0.0.1:5434` | internal only |

Both hold real data and both back themselves up nightly (`db-backup`). Tailscale
setup, inviting friends and moving data between identities are in
[`docs/tailscale-setup.md`](docs/tailscale-setup.md).

## Configuration

```bash
cp .env.example .env    # then set POSTGRES_PASSWORD and GEMINI_API_KEY
```

`.env` is git-ignored and excluded from the Docker build context.

| Variable | Purpose | Default |
| --- | --- | --- |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | The compose database's credentials | `barista` / — / `barista_db` |
| `DATABASE_URL` | SQLAlchemy/Alembic connection string (compose sets it) | — |
| `GEMINI_API_KEY` | Google Gemini key. Without it scans fail and explanations fall back to a template | — |
| `WCDA_AUTH_MODE` | `single`, `tailscale` (see above) or `accounts` (sign in with an e-mailed code; see "Accounts mode"). Anything else stops startup | `single` |
| `WCDA_SINGLE_USER` | The owner every request maps to in `single` mode | `owner` |
| `WCDA_HOST` / `WEB_PORT` | Bind address and port when run directly | `127.0.0.1` / `8080` |
| `LOG_IMAGES_DIR` | Where bag photos are stored | `./data/log_images` |
| `WCDA_GEMINI_MODELS` | Comma-separated model fallback list | see `ai/model_selection.py` |
| `WCDA_GEMINI_THINKING` | `low`, `high` or `off` for Gemini 3.x | `low` |
| `WCDA_LLM_BUDGET_S` | Wall-clock budget, in seconds, for the whole Gemini chain behind the explanation; over it, the template wins | `4` |
| `WCDA_VISION_BUDGET_S` | The same budget for bag-photo OCR, which has no fallback | `45` |
| `LOG_LEVEL` | Python logging level | `INFO` |
| `WCDA_BEAN_LOOKUP` | `1` looks up a missing roast level or process on the web every night, with the self-hosted SearXNG and Ollama of `compose.yaml`'s `lookup` profile (set `COMPOSE_PROFILES=lookup` too; needs an NVIDIA GPU). `WCDA_LOOKUP_HOUR`, `WCDA_LOOKUP_TZ` and `WCDA_LOOKUP_MODEL` tune it. By hand: `python -m core.bean_lookup --dry-run` | off |
| `WCDA_GEAR_LOOKUP` | `1` offers "Look up the details" when adding a grinder or a machine, on the same two services. For another stack see "Looking gear up" | off |
| `WCDA_ADMIN_DATABASE_URL`, `WCDA_ADMIN_TOKEN` | Dev only: the `/admin` usage dashboard over the prod database | unset |

## Run it

```bash
docker compose up -d --build                                           # dev
docker compose -f compose.prod.yaml --env-file .env up -d --build      # prod
docker compose -f compose.yaml -f compose.admin.yaml up -d --build     # dev + /admin
```

### Accounts mode

For people outside the tailnet: anyone on the invite list can sign in with a
6-digit code sent by e-mail, download their data and delete their account.
[`docs/invited-setup.md`](docs/invited-setup.md) runs it for friends, over a
public link. To try it, start its own stack beside the others, on data you can
throw away:

```bash
export WCDA_AUTH_SECRET=$(openssl rand -hex 32)
docker compose -f compose.accounts.yaml up -d --build                  # http://localhost:8084
docker compose -f compose.accounts.yaml logs web | grep "code for"     # the sign-in code
```

| Variable | Purpose | Default |
| --- | --- | --- |
| `WCDA_AUTH_SECRET` | Signs the codes; 32+ characters, required | — |
| `WCDA_INVITED_EMAILS` | Who may sign in: addresses with commas between them, or `*` for anyone; required | — |
| `WCDA_AI_DAILY_CAP` | Bag scans and explanations a day for everyone together; each person has 20 and 60 | `300` |
| `WCDA_SMTP_HOST`, `WCDA_SMTP_PORT`, `WCDA_SMTP_USER`, `WCDA_SMTP_PASSWORD` | The mail server; 587 with STARTTLS or 465 with TLS | port `587` |
| `WCDA_MAIL_FROM` | The sender address | — |
| `WCDA_MAIL_DAILY_CAP` | The most codes the whole server sends in 24 hours | `200` |
| `WCDA_MAIL` | `log` writes the codes to the log instead; local testing only | `smtp` |
| `WCDA_REPORTS_TO` | Where bug reports sent from the app are mailed; never shown to anyone. Unset, the app offers no reporting | unset |
| `WCDA_CONTACT_EMAIL` | The public address behind "Can't sign in?" | unset |

Bring a stack up without naming a service: `up web` starts `web` and its
dependencies but not `db-backup`, and the nightly dump quietly stops.

Without Docker:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
export DATABASE_URL=postgresql+psycopg2://barista:pw@localhost:5434/barista_db
python -m core.web_server        # http://127.0.0.1:8080, migrates on startup
```

That `DATABASE_URL` (port 5434) is the live dev database. Use it to run the
app, never for pytest.

`wcda-backtest` (or `python -m core.backtest_cli` inside the container) measures
the engine against your logged shots; it is read-only.
`wcda-backtest --compare` also scores the engine's ln(T_r) predictions against
simple baselines and small statistical models (ridge, Gaussian process,
boosted trees, a one-layer MLP), both leave-one-out and walk-forward (past
shots only), with each gap paired against the engine. The models need
scikit-learn, which the web image does not carry, so run it from a venv with
`pip install -e '.[dev,ml]'` and `DATABASE_URL` pointed at the database to
read.

### Looking gear up

The dev stack runs the search engine and the local model (`COMPOSE_PROFILES=lookup`).
Another stack borrows them through an overlay, with the dev stack up first:

```bash
docker compose -f compose.accounts.yaml -f compose.lookup.yaml up -d --build
docker compose -f compose.prod.yaml -f compose.lookup.yaml --env-file .env up -d --build
```

A search takes a minute or two and they run one at a time. It only fills blank
fields of the form, each with its source; nothing is saved until the user does.

## Database

PostgreSQL 16, schema managed by Alembic in `migrations/`. The app runs
`alembic upgrade head` on startup, retrying while the database comes up.
Migrations are hand-written — do not autogenerate them.

Each stack's `db-backup` service writes a nightly dump: prod to `backups/db/`,
dev to `backups/dev-db/`, invited friends to `backups/invited/`, with their photos
(`backups/` is git-ignored). Despite the `.sql.gz`
name they are plain SQL, so restore with a straight redirect into `psql`, not
through `gunzip`:

```bash
docker compose -f compose.prod.yaml exec -T db \
  psql -U barista -d barista_db < backups/db/last/<file>.sql.gz         # prod
docker compose exec -T db \
  psql -U barista -d barista_db < backups/dev-db/last/<file>.sql.gz     # dev
```

## Tests and checks

The API tests migrate and write to whatever `DATABASE_URL` points at, so it
must be a disposable Postgres -- never the dev database (port 5434) nor the
prod one. The test helper refuses those hosts unless
`WCDA_TESTS_ALLOW_LIVE_DB=1`. A throwaway:

```bash
docker run --rm -d -p 5440:5432 -e POSTGRES_USER=wcda -e POSTGRES_PASSWORD=wcda -e POSTGRES_DB=wcda_test postgres:16-alpine
export DATABASE_URL=postgresql+psycopg2://wcda:wcda@localhost:5440/wcda_test
```

```bash
pytest                            # API tests need the disposable DATABASE_URL
ruff check . && ruff format --check .
mypy src
pyright                           # strict; Pylance reads the same config
python -m core.openapi_export     # regenerate docs/openapi.json after an API change
```

`docs/openapi.json` is the API contract: every request and response shape,
generated from the code and committed. The app serves no `/openapi.json` or
`/docs`; open the file in any OpenAPI viewer. `tests/test_openapi.py` fails
until it is regenerated.

pytest is configured in `pyproject.toml` (`pythonpath = ["src"]`). With no
local venv, run the same commands in a throwaway `python:3.14-slim` container
with the repo mounted, after `pip install -e '.[dev]'`.

Most tests are pure and need nothing. `tests/test_api_flows.py` drives the
HTTP API against a real Postgres (Gemini stubbed): it skips locally when no
database is reachable, and fails in CI instead. The tests of the frontend's
JavaScript need `node`, on the same terms. CI
(`.github/workflows/ci.yml`) runs all of it on pushes to `main` and on pull
requests: lint, format, mypy, pyright, migrations, tests and a Docker build.

## Project layout

```text
src/
  ai/          vision.py (bag OCR), rationale.py (explanation), model_selection.py
               suggestion.py (experimental AI next shot, WCDA_AI_SUGGESTION)
               web_lookup.py (roast level and process from the web, no Gemini)
               gear_specs.py (what a grinder or machine can do, likewise)
               web_tools.py (search, pages and local model for both)
  core/
    routes/    meta, recipe, coffees, gear -- the HTTP API
    engine.py  one recommendation: retrieve, calibrate, correct, guard, explain
    brewing.py, calibration.py, next_step.py, retrieval.py   the deterministic engine
    ai_facts.py                                what the AI suggestion is told
    bean_lookup.py                             the nightly run of web_lookup
    gear_lookup.py                             the queue of gear searches
    eval_harness.py, backtest_cli.py           measuring the engine
    parsing.py, beans.py, setups.py, shots.py  helpers behind the routes
    web_schemas.py, api_schemas.py             request and response models
    openapi_export.py                          writes docs/openapi.json
    auth.py, db_bootstrap.py, db_session.py, web_server.py
    admin_*.py the dev-only usage dashboard
  database/    models and engine
  web/static/  index.html, app.js, sound.js, style.css, sw.js, admin.*
migrations/    Alembic
tests/         pytest; _sim.py is the physics simulator the engine tests use,
               _fixtures.py the shared K6 grinder and 18 g machine, _db.py
               the real-Postgres support, _js.py runs app.js functions in node
docs/          science.md (every constant's source), tailscale-setup.md,
               openapi.json (the generated API contract)
```

## Security model

- **Identity.** In `tailscale` mode the app trusts the `Tailscale-User-Login`
  header, which `tailscale serve` sets from the authenticated tailnet user.
  That is only safe while the app is reachable solely through Serve, so prod
  binds to loopback. `single` mode has no identity at all and belongs on a
  trusted network only.
- **Isolation.** Every coffee, shot, gear choice, recommendation and setting is
  scoped to its owner. Equipment is a shared catalogue: anyone can use an
  entry, but only whoever added it can change it, and the seeded entries are
  read-only.
- **Uploads** are limited to 8 MB of JPEG, PNG or WebP, and decoded locally
  before anything is sent to Gemini.
- **Browser.** A strict CSP (`default-src 'self'`) with no inline scripts or
  styles, and fonts self-hosted.
- **Containers.** Prod's database has no published port, and its web
  container runs `read_only` with `cap_drop: ALL`.
- **Secrets** live in `.env`, never in the image. Server errors are logged in
  full and returned to the client as generic messages.
