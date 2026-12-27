# Accounts: sign-in by e-mail code, account deletion and data export

Status: **approved by the owner** (2026-12-27).

## Why

Today a user is whoever Tailscale says they are, so only people invited to
the tailnet can use the app. A public beta, and later an iOS app, need an
identity that works for strangers. Apple also requires an app that offers
account creation to offer account deletion inside the app.

## Goals

- Anyone with an e-mail address can sign in, with no password.
- A signed-in user can download all their data, and delete their account and
  everything in it, without contacting anyone.
- One user can never see another's data, photos or typed-in equipment.
- The dev and friends instances behave exactly as they do now.

## Non-goals

- AI usage limits, AI consent, the 18+ confirmation and the privacy notice.
  Separate design, **required before strangers are let in**.
- Hosting, domain and public backups. Separate design.
- The iOS app, Sign in with Apple, bearer tokens, a login for App Review.
- Moving dev or friends data into public accounts; changing an e-mail address.

## Failure would be

- A public server that puts every visitor in one shared account.
- Anything here deleting or hiding data on the dev or friends instance.

## Approaches

- **A, chosen by the owner: a 6-digit code by e-mail, built in.** No password
  to store or reset, no new vendor holding the users, and the same flow works
  in a native app. We own the abuse limits, and sign-in depends on mail
  arriving.
- B, rejected: a link in the e-mail. On iPhone the link opens in Safari, whose
  cookies are separate from an app installed on the Home Screen, so the user
  would be signed in at the wrong place.
- C, rejected: a hosted identity service. Less code, but another processor of
  personal data, a running cost, and its scripts would need the CSP opened.

## What the code does today that this must change

1. `get_owner` treats **any** `WCDA_AUTH_MODE` other than `tailscale` as
   `single`. A typo on a public server would give everyone the same account.
2. `GET /api/log-images/{name}` checks no identity: whoever has the name gets
   the photo.
3. A scanned bag's photo is written to disk before any shot is saved, and
   nothing records whose it is. If no shot follows, it cannot be found again
   to delete.
4. The equipment library lists every user's entries to everyone. That suits
   friends; among strangers it publishes free text nobody moderates.

## Design

### The new mode

`WCDA_AUTH_MODE=accounts`, beside `single` and `tailscale`. In **every** mode,
an unknown value now stops startup with a clear message. Unset still means
`single`.

Accounts mode also refuses to start without `WCDA_AUTH_SECRET` (32+
characters) and a mail setting.

`owner` stays the scoping key on every table. For an account it is
`acct:<uuid>`, not the e-mail address, so the address lives in one table only.
`get_owner` stays the single place identity is decided; in this mode it looks
the session cookie up in the database and answers 401 if it is not valid.
`single` and `tailscale` still touch no database to do it.

### Tables (migration 0015, hand-written)

| Table | Holds |
|---|---|
| `accounts` | `id` (uuid), `email` (unique, trimmed and lower-cased), `created_at` |
| `auth_challenges` | `id` (random), `purpose` (`sign_in` / `delete`), `email`, `code_hash`, `ip_hash`, `attempts`, `created_at`, `expires_at`, `used_at` |
| `auth_sessions` | `token_hash`, `account_id`, `created_at`, `last_seen_at`, `expires_at` |
| `uploads` | `image_name` (unique), `owner` (NULL = waiting to be deleted), `created_at` |

The migration fills `uploads` from the photos existing shots refer to, taking
the owner from the shot. It moves and deletes no file.

### Signing in

1. `POST /api/auth/code {email}` sends a code and returns a `challenge_id`.
   The answer is the same whether or not the account exists.
2. `POST /api/auth/verify {challenge_id, code}` creates the account if it is
   new and sets the session cookie.
3. `POST /api/auth/sign-out` ends this session.

Rules:

- A code lives 10 minutes, works once, and dies after 5 wrong tries. Tries are
  counted with one atomic update, so parallel guesses cannot exceed 5.
- The code is stored only as an HMAC under `WCDA_AUTH_SECRET`, bound to its
  challenge. Someone requesting codes for your address gets a different
  challenge, so they cannot use up your tries.
- Sending limits: one a minute and 5 an hour per address, 20 an hour per IP,
  and `WCDA_MAIL_DAILY_CAP` (default 200) for the whole server. Over the limit
  is a 429 that says when to try again. Counted from `auth_challenges`, so no
  Redis. The IP is stored as an HMAC.
- Challenges are deleted after 24 hours.
- Cookie: `__Host-wcda_session`, `HttpOnly`, `Secure`, `SameSite=Lax`. The
  token is 256 random bits and only its SHA-256 is stored. It lasts 90 days
  from last use, refreshed at most once a day.
- These routes answer 404 in the other two modes.

### Sending mail

Python's own `smtplib`, set by `WCDA_SMTP_HOST`, `_PORT`, `_USER`,
`_PASSWORD` and `WCDA_MAIL_FROM`, so any provider works and there is no new
dependency. TLS is required, with a 10-second timeout. If sending fails the
user is told so and the challenge is dropped. `WCDA_MAIL=log` writes the code
to the log instead, for local testing only; startup warns loudly.

Codes and addresses are never logged otherwise.

### Photos (all modes)

- A scan records its photo in `uploads` under the scanning user.
- `GET /api/log-images/{name}` returns 404 unless the photo is the caller's.
- Saving a shot attaches a photo only if it is the caller's.

### Equipment (accounts mode only)

The library shows the built-in entries and the user's own. Setups accept only
those too. The other modes keep the shared library.

### Export

`GET /api/account/export` downloads a ZIP: `data.json` with every row the user
owns, plus their photos. It is streamed, because `/tmp` in the container is a
128 MB memory disk. Accounts mode only.

### Deletion

Settings -> Delete account explains what goes, offers the export, then asks for
a **fresh e-mail code**, so an unlocked phone is not enough.

`POST /api/account/delete-code` sends it; `DELETE /api/account
{challenge_id, code}` does it. The code must belong to the signed-in account
and to the `delete` purpose. Accounts mode only: on dev and friends the route
is a 404, so real history cannot be wiped by it.

It is immediate and permanent, in one transaction: settings, shots,
recommendations, coffees, setups, own equipment, all sessions, and the address on any codes (kept 24 hours as a digest, for the limits),
then the account. An equipment entry somebody else still uses would only lose
its owner; in this mode that should not occur.

Photo files cannot join a transaction, so their `uploads` rows are set to
owner NULL inside it and the files are removed right after. A sweep at startup
and once a day retries what is left. It also clears photos no shot refers to
after 7 days. **The sweep runs only in accounts mode, and only deletes files
named by an `uploads` row**, never by listing the folder.

Backups still hold deleted data until they rotate out. The hosting design must
set that period (the friends stack keeps six months, which is too long; I would
use 14 days), and the privacy notice must state it. A restored backup needs
later deletions applied again, so each deletion logs its account id.

### Screens

```
  Barista AI                     Check your mail
  Sign in with your e-mail       We sent a code to a@b.hu
  [ you@example.com        ]     [ _ _ _ _ _ _ ]
  [      Send code         ]     [     Sign in     ]
                                 Send again (0:42) · Change address
```

- The code field uses `autocomplete="one-time-code"` and `inputmode="numeric"`.
- `/api/version` gains `auth_mode`, so the page knows whether to offer sign-in.
  `/api/whoami` gains `email` (null in the other modes) for Settings.
- The page's roughly 20 `fetch` calls go through one helper. In accounts mode a
  401 opens sign-in, and a half-entered shot must survive signing in again.
- Settings -> Account: address, Download my data, Sign out, Delete account.
- Same look as the rest of the app; no inline styles; `sw.js` and `?v=` bumped.

## Trying it out

**Not by switching dev to accounts mode**: the real history belongs to `owner`
and would seem to vanish. Instead `compose.accounts.yaml` starts a third,
separate stack: project `wcda-accounts`, own database and volumes, port
`127.0.0.1:8084`, `WCDA_MAIL=log`. Its database gets a network alias of its
own, for the reason CLAUDE.md gives about a bare `db`.

## Tests

Written first, in the style of `test_api_flows.py`:

- sign-in: new and returning user, wrong, expired and reused code, the sixth
  try, parallel guesses, a code used for the wrong purpose, every limit;
- sessions: expired, signed out, forged; the cookie's flags;
- startup: unknown mode, missing secret, missing mail setting;
- isolation: a second account is refused the first one's coffees, shots,
  setups, equipment and photos;
- export contains every owned table; deletion leaves no row or file in any
  owned table and leaves a second account untouched. Both walk the models for
  an `owner` column, so a table added later fails the test until handled;
- `single` and `tailscale` behave as before, and refuse the account routes;
- the 0015 backfill on a database that already has photos.

## Order of work

Each step can be merged alone and is harmless to the running instances.

1. Photo ownership, and refusing an unknown mode.
2. Accounts, codes, sessions, mail, private equipment.
3. Sign-in screens and the single `fetch` helper.
4. Export and deletion, with their Settings screens.
5. `compose.accounts.yaml`, README, CLAUDE.md, `docs/openapi.json`.

## Calls made here, for the owner to check

- Sign-in lasts 90 days from last use.
- Deletion is immediate, with no grace period to change your mind.
- Strangers do not see each other's equipment entries.
- Photos from scans that never became a shot go after 7 days (accounts mode).
- Screens and mails are in English, like the app.

## Left to the builder

Names of modules and helpers, exact wording, how the ZIP is streamed, and how
the existing direct calls to `get_owner` in the tests are adapted. Behind a
reverse proxy the client IP must come from the trusted proxy only; the setting
belongs to the hosting design, but the code must not read `X-Forwarded-For`
itself.
