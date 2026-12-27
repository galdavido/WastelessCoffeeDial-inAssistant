# Bug reports from inside the app

Status: **approach and design approved by the owner** (2026-12-27). Lines
marked *(my call)* were added while writing this up.

Builds on accounts mode (PR #22), and must not merge before it.

## Why

Before strangers use the public version, 20-50 testers will. A tester should
be able to report a problem in a few taps, and the owner should understand it
without asking back what phone it was or what was on the screen.

## Goals

- A report takes one sentence and one tap. A screenshot is optional.
- It arrives as an e-mail, and "Reply" writes to the tester.
- It carries what the owner would otherwise have to ask for.
- The tester can see, before sending, everything that is sent.
- A report is not lost to a bad connection or a mail server that is down.

## Non-goals

- A list, statuses or search for reports: the inbox is the list.
- Automatic crash reports. Nothing leaves the phone until Send is tapped.
- Reports on the dev and friends instances. They keep working as now.
- The privacy notice. It is a separate design, and must mention that reports
  are e-mailed and stay in the owner's mailbox until deleted there.

## Approaches

- **A, chosen by the owner: e-mail, with a copy in the database.** Seen at
  once, and answered with Reply. Needs a working mail server, which accounts
  mode needs anyway.
- B, rejected: a GitHub issue per report. A tidy list, but the repository is
  public, so testers' data would be too.
- C, rejected: a plain mail link. Almost no work, but it attaches nothing by
  itself, and the details are the point.

## What the tester sees

App copy is English. A "Report a problem" button in Settings, and a "Report"
button on error messages, open the same form:

```
Report a problem
┌──────────────────────────┐
│ What happened?           │
└──────────────────────────┘
[+ Add screenshot]   (up to 3)
▸ What else is sent
      [Send]  [Cancel]
```

- An error message with the button stays for 8 s instead of 2.8 *(my call)*.
- "What else is sent" shows the details exactly as they go out. They are fixed
  when the form opens, so what was read is what is sent.
- Sent: "Thanks, your report was sent." Kept for later: "No connection. Your
  report will be sent when you are back online."
- The sign-in screen has a "Can't sign in?" link that opens an e-mail to a
  public contact address, with the app version and browser filled in. It is
  hidden when no such address is set.

## What is sent

By the tester: the text (1-4000 characters) and up to 3 screenshots they pick.

By the app: app version (this page's and the server's), engine version,
browser and device string, screen size, language, whether it runs from the
Home Screen, whether it is online, the open screen and dialog, and the last 20
events. An event is a screen opened, a request (method, path without its
query, status, duration, error code) or an error message. Also the ids of the
coffee and recommendation on screen *(my call: "this recipe is wrong" is the
likeliest report, and the ids find the recipe in the database)*.

Never: sign-in codes, text typed anywhere else, bag photos.

**Error code.** Every response carries an `X-Request-ID`. A request that ends
in a 5xx is logged with the same id, so an event in a report leads to the
traceback.

## Server rules

- Only in accounts mode, and only with `WCDA_REPORTS_TO` set; otherwise the
  routes are 404 and the app shows no button. Accounts mode without it logs a
  warning at startup.
- `WCDA_REPORTS_TO` is where reports go, and is never shown to anyone.
  `WCDA_CONTACT_EMAIL` is the public address on the sign-in screen, and should
  not be a personal one. Both are optional.
- Stored first, then mailed after the answer has gone out. A report that could
  not be mailed is tried again by the daily run.
- The app picks each report's id, so sending the same one twice stores and
  mails it once.
- 10 reports per account in 24 hours, and 100 for the whole server *(my call:
  otherwise many throwaway accounts could flood the mailbox and the disk)*.
- Screenshots: JPEG, PNG or WebP, 8 MB each. Each is decoded and saved again
  as a JPEG of at most 2000 px (one at a time, and none over 50 megapixels, or
  25 for PNG and WebP, so that a few files cannot use up the memory), which also drops its location data. They live
  in the database, so deleting a report leaves no file behind *(my call)*.
- The e-mail is plain text, with the tester's address as Reply-To.
- Kept for 90 days. Deleted with the account, and included in the data
  download, screenshots too. Mails already sent are the owner's to delete.
- `WCDA_MAIL=log` logs that a report was stored, never its content.

## On the phone

- A report is kept in IndexedDB, screenshots included, before it is sent, and
  removed once the server has it. So it survives the phone dropping the app
  while its owner reads a sign-in code. One that is still there is tried again
  at startup and when the connection returns.
- If the server cannot read a kept report's screenshots, the text is sent
  without them. If it refuses the text too, the form opens with it again.
- It belongs to the account that wrote it. If someone else signs in on that
  phone, it waits, and is never sent under their name. Deleting the account
  deletes its waiting reports.
- The events survive a reload (`sessionStorage`), because reloading is the
  first thing people do. Signing out clears them.

## Failure would be

- A tester's report lost without them knowing.
- Something in a report that "What else is sent" did not show.
- One person's report or events going out under another's name.
