# A link for friends, by invitation

Status: **approach and design approved by the owner** (2026-12-27).

## Why

Friends should be able to use the app from a link, without installing
Tailscale. Strangers are not wanted yet, so a rented server, a domain, the 18+
question, a lawyer-checked privacy notice and a published company address can
wait until they are.

## Approaches

- A, rejected: stay on the Tailscale instance. It works today, but everyone has
  to install Tailscale, and bug reports do not exist there.
- **B, chosen: accounts mode on the home server, behind Tailscale Funnel, for
  invited addresses only.** Free, and nothing to rent. One port of the home
  server becomes reachable from the internet, with only this app behind it.
- C, rejected for now: a rented EU server. Right for strangers, not needed for
  a few friends.

## What it does

1. **Invitations.** `WCDA_INVITED_EMAILS` lists who may sign in. In accounts
   mode it is required: startup stops without it, and only `*` lets anyone in,
   so an open server is never an accident. Taking an address off the list ends
   that person's access at once; their data stays. An uninvited address gets the
   same answer as any other, no mail is sent, and the code step says whom to ask.
2. **Limits on AI use,** accounts mode only: 20 bag photos and 60 explanations a
   day per person, and `WCDA_AI_DAILY_CAP` (default 300) for everyone together.
   Over it, a scan says to type the coffee in, and explanations fall back to the
   template. Recipe numbers never depend on it. Counted in memory, per UTC day:
   a restart starts again, and prepaid Gemini credit is the hard stop.
3. **Big pictures.** Bag photos go through the same one-at-a-time unpacking as
   screenshots, with the same pixel limits, in every mode. What is sent to
   Gemini is an upright JPEG of at most 4096 px, without location data. Uploads
   are taken from signed-in people only, up to 30 MB, and any other request
   body up to 256 KB: strangers can reach the server, and it reads a body
   before it looks at who sent it.
4. **Saying so.** In accounts mode, a line under the scan button says that
   Google's AI reads the photo and writes explanations from coffees and shots.
5. **Its own stack,** `compose.invited.yaml`: project `wcda-invited`, port
   `127.0.0.1:8085`, its own database, photos, nightly dump and settings file
   (`.env.invited`). Turning Funnel on is a separate, manual step.

## Not in this

Strangers, and everything listed under Why. Moving friends' coffees over from
the Tailscale instance: only if they ask for it.

## Failure would be

- Someone uninvited getting an account.
- Anything on the dev or Tailscale instance becoming reachable from outside.
- A loop or a curious friend running up the Gemini bill.
