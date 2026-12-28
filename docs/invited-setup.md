# The app for invited friends

Friends open a link, type their e-mail address and get a code. No Tailscale on
their side. Only addresses on the invite list get a code.

It is a stack of its own (`compose.invited.yaml`, port `8085`), with its own
database, photos and settings. The dev and Tailscale instances stay as they
are, and stay private.

Below, `C` stands for
`docker compose -f compose.invited.yaml --env-file .env.invited`.

## 1. Settings

Create `.env.invited` beside `.env` (git ignores it), readable by you only:

```sh
touch .env.invited && chmod 600 .env.invited
```

```ini
# openssl rand -hex 24
POSTGRES_PASSWORD=
# openssl rand -hex 32
WCDA_AUTH_SECRET=
# From a project with billing on, see below.
GEMINI_API_KEY=
WCDA_INVITED_EMAILS=anna@example.com,bela@example.com
WCDA_SMTP_HOST=smtp.gmail.com
WCDA_SMTP_PORT=587
# The Gmail address, and its app password without the spaces.
WCDA_SMTP_USER=
WCDA_SMTP_PASSWORD=
# Barista AI <the same Gmail address>
WCDA_MAIL_FROM=
# Where bug reports go. Nobody sees it. Empty: no reporting in the app.
WCDA_REPORTS_TO=
# Shown to everyone on the sign-in screen. May stay empty.
WCDA_CONTACT_EMAIL=
```

Keep comments on lines of their own: behind an empty setting, one would become
its value.

- **Mail:** a Gmail account of its own is best. An app password needs 2-step
  verification: Google Account → Security → App passwords.
- **Gemini:** Google's terms allow only the paid service for users in the EU.
  Prepaid credit is also the hard stop on the bill. The app itself allows 20 bag
  scans and 60 explanations a day per person, and 300 uses for everyone
  (`WCDA_AI_DAILY_CAP`); a restart starts that count again.

## 2. Start it

```sh
C up -d --build
C logs web | grep "Database:"            # wcda-invited-db, nothing else
curl -s http://127.0.0.1:8085/api/version   # "auth_mode":"accounts"
```

A missing or malformed invite list stops the server; `C logs web` says so.

## 3. Open it to the internet

**From here on anyone can reach the sign-in screen.** Funnel must be allowed in
the tailnet policy, which the first `tailscale funnel` command offers to do:

```jsonc
"nodeAttrs": [{ "target": ["autogroup:member"], "attr": ["funnel"] }]
```

```sh
tailscale funnel --bg --https=10000 http://127.0.0.1:8085
tailscale funnel status
```

Only port 10000 may say "Funnel on"; 443 and 8443 must say "tailnet only". The
link is `https://<machine>.<tailnet>.ts.net:10000`. The first time, the name can
take ten minutes to appear.

Then, on a phone with Tailscale and Wi-Fi off: open the link, sign in, scan a
bag. `C logs web` must show the phone's public address, not one starting with
172 or 192.168: the limit on codes counts by it.

## Everyday

| To | Do |
| --- | --- |
| Invite someone | Add the address to `WCDA_INVITED_EMAILS`, `C up -d`, send them the link |
| Take someone off | Remove the address, `C up -d`. They are signed out at once; their data stays |
| Take it offline | `tailscale funnel --https=10000 off` |
| Update it | `C up -d --build` |

Someone who deletes their account can sign up again until they are off the list.

## Restore a backup

Every night the database is dumped to `backups/invited/`, and the photos are
archived to `backups/invited/photos/`, where they stay 14 days. To make both now:
`C exec db-backup /backup.sh`. The dumps are plain SQL despite the `.sql.gz`
name. **This replaces everything in the database:**

```sh
C stop web
C exec -T db dropdb -U barista barista_db
C exec -T db createdb -U barista barista_db
C exec -T db psql -U barista -d barista_db -v ON_ERROR_STOP=1 < backups/invited/last/<file>.sql.gz
C start web
```

The photos, once `web` runs again. Only missing ones are put back:

```sh
C exec db-backup ls /backups/photos
C exec -T db-backup cat /backups/photos/<file>.tar | C exec -T web tar -x --skip-old-files -C /app/data/log_images
```

Whoever deleted their account after that dump has it back. Delete it again for
them.
