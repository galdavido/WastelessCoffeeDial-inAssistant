# Bug Reports Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Testers report a problem from inside the app, and it reaches the owner by e-mail with the details needed to find the cause.

**Architecture:** The browser keeps a short list of recent events and posts it with the tester's text and screenshots to one new route. The server stores the report, answers, then mails it; the daily run mails what is still unsent and deletes what is old. Everything is behind accounts mode plus `WCDA_REPORTS_TO`; only the request id exists in every mode.

**Tech Stack:** FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Postgres 16, Pillow, stdlib `smtplib`; vanilla JS with IndexedDB. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-27-bug-reports-design.md`

## Global Constraints

- Text 1-4000 characters, not blank. At most 3 screenshots, JPEG/PNG/WebP, 8 MB each, stored as JPEG of at most 2000 px. At most 20 events of 300 characters.
- 10 reports per account and 100 per server in 24 hours. Kept 90 days.
- `WCDA_REPORTS_TO` never reaches a response. Addresses, report text and details are never logged.
- Report routes are 404 outside accounts mode and without `WCDA_REPORTS_TO`.
- Migrations are hand-written; next is 0017. After an API change run `python -m core.openapi_export`.
- Static changes bump the asset version everywhere to 62, or above main's if that is higher. No inline styles. API calls go through `apiFetch`.
- Tests use a disposable `DATABASE_URL`, never dev or prod. Every task ends with `pytest`, `ruff check . && ruff format --check .`, `mypy src` and `pyright` clean.
- Do not push, deploy or open a PR unless the owner asks.

## Review Focus

1. The connection drops after the server stored the report but before the phone heard back -> the retry neither stores nor mails it twice. (Task 3)
2. A report's first line contains a line break, or is very long -> it is still mailed, with a one-line subject. (Task 2)
3. A report waits offline and another account signs in on that phone -> it is not sent under their name. (Task 5)
4. The account is deleted between storing and mailing -> no mail, no crash, no row left. (Task 3)
5. A screenshot is really a HEIC, a broken file or a huge "pixel bomb" -> a clear 4xx, and the typed text is still in the form. (Tasks 3 and 4)

## Files

| File | Responsibility |
|---|---|
| `src/core/request_id.py` (new) | an id per request, and the 5xx log line |
| `src/core/mailer.py` | also sends a report; shares the connection code |
| `src/core/bug_reports.py` (new) | settings, limits, screenshots, storing, mailing, expiry |
| `src/core/routes/reports.py` (new) | `POST /api/reports` |
| `migrations/versions/0017_bug_reports.py` (new) | two tables |
| `src/web/static/app.js`, `index.html`, `style.css` | events, form, offline queue |

---

### Task 1: An id on every request

**Files:**
- Create: `src/core/request_id.py`
- Modify: `src/core/web_server.py`, `src/core/routes/common.py` (`server_error`)
- Test: `tests/test_request_id.py` (new)

**Interfaces:**
- Produces: `request_id() -> str`, the current request's id (8 lowercase hex characters; `"-"` outside a request); response header `X-Request-ID`.

- [ ] **Step 1: Failing tests**, on a small FastAPI app that uses the same middleware and handler, with `raise_server_exceptions=False`:
  - `test_every_answer_carries_a_new_id`: two GETs, both headers match `^[0-9a-f]{8}$` and differ; a client's own `X-Request-ID` is ignored.
  - `test_a_crash_is_logged_under_the_id_it_answered_with`: a route raises `ValueError("secret")`; the answer is 500, JSON `{"detail": "Something went wrong."}`, without `secret`, with the header; a log line contains that id, the method and the path.
  - `test_a_handled_server_error_names_the_id`: a route raises `server_error(exc, "x")`; the logged line contains the header's id.
  - `test_the_logged_path_has_no_query`: `/boom?email=a@b.c` -> `a@b.c` is in no log line.
- [ ] **Step 2: Run** `pytest tests/test_request_id.py -v`. Expected: FAIL, no module `core.request_id`.
- [ ] **Step 3: Implement.** A `ContextVar` and `request.state.request_id`, set in a middleware added outside `SecurityHeadersMiddleware`; it logs one line for any answer of 500 or above. An `Exception` handler builds the JSON 500 and sets the header itself, because an unhandled error skips the middleware; Starlette still re-raises, so tests keep their tracebacks. Do not put the id in the log *format*: `alembic.ini` replaces the root handlers at startup.
- [ ] **Step 4: Run** the full checks. Expected: PASS.
- [ ] **Step 5: Commit** `feat(server): give every request an id that the log repeats`

### Task 2: Mailing a report

**Files:**
- Modify: `src/core/mailer.py`
- Test: `tests/test_mailer.py`

**Interfaces:**
- Produces: `send_report(to: str, reply_to: str, text: str, details: str, images: Sequence[bytes], report_id: str) -> None`, raising `MailError`. `send_code` keeps its signature.

Mail, fixed here: subject `Barista AI report: ` + the first non-empty line of the text, whitespace collapsed, at most 60 characters. Body: the text, a line `---`, the details, then `Report <report_id>`. Attachments `screenshot-1.jpg` and so on.

- [ ] **Step 1: Failing tests** (class `TestReports(MailerTestCase)`):
  - `test_a_report_can_be_answered`: `To`, `Reply-To`, `From`, subject, both texts in the body, two JPEG attachments with those names.
  - `test_the_subject_is_always_one_short_line`: `"\n\n  a\r\nBcc: x@y.z"` -> subject ends `: a` and there is no `Bcc` header; 500 characters -> the part after the colon is at most 60.
  - `test_a_failure_names_nobody`: each failure in the existing list raises `MailError`, and neither address nor text is in the log.
  - `test_log_mode_says_only_that_there_is_one`: `WCDA_MAIL=log` -> no connection; the log has the id, not the text or the addresses.
- [ ] **Step 2: Run** `pytest tests/test_mailer.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement**, moving the connect, TLS, login and send steps of `send_code` into one private function both use.
- [ ] **Step 4: Run** the full checks. Expected: PASS.
- [ ] **Step 5: Commit** `feat(mail): send a bug report that can be answered`

### Task 3: Taking a report in

**Files:**
- Create: `migrations/versions/0017_bug_reports.py`, `src/core/bug_reports.py`, `src/core/routes/reports.py`
- Modify: `src/database/models.py`, `src/core/routes/__init__.py`, `src/core/routes/meta.py`, `src/core/web_schemas.py`, `src/core/api_schemas.py`, `src/core/account_data.py`, `src/core/routes/account.py` (export), `src/core/housekeeping.py`, `src/core/web_server.py`, `docs/openapi.json`, `docs/tailscale-setup.md` (the claim SQL), `compose.accounts.yaml`, `.env.example`, `README.md`, `CLAUDE.md`
- Test: `tests/test_bug_reports.py` (new), `tests/test_account_data.py`

**Interfaces:**
- Consumes: `send_report`, `MailError` (Task 2).
- Produces, for the front end:
  - `POST /api/reports`, multipart: `report` (JSON string of `BugReportInput`) and 0-3 `screenshots`. 200 `{"status": "received"}`, also for a repeat of one's own id.
  - `/api/version` gains `bug_reports: bool` and `contact_email: str | None`.
- Produces, in `web_schemas.py` (all `extra="forbid"`, every string capped):
  - `BugReportInput`: `id: UUID`, `text: str`, `details: ReportDetails`.
  - `ReportDetails`: `app_version`, `server_version`: `int | None`; `engine_version: str | None`; `user_agent`, `screen_size`, `language`, `screen`: `str`; `dialog: str | None`; `installed`, `online`: `bool`; `bean_id`, `recommendation_id`: `int | None`; `events: list[ReportEvent]`.
  - `ReportEvent`: `at: datetime`, `kind: Literal["screen", "request", "error"]`, `text: str`.
- Produces, in `bug_reports.py`: `reports_to() -> str | None`; `store_report(db, owner, report, images) -> bool` (False for a repeat); `mail_report(report_id) -> None`; `mail_waiting_reports() -> None`; `delete_old_reports(db) -> None`.

Tables: `bug_reports` (`id` String primary key, `owner` String indexed, `created_at` timestamptz indexed, `text` Text, `details_json` Text, `mailed_at` timestamptz nullable) and `bug_report_images` (`report_id` foreign key `ON DELETE CASCADE`, `position` Integer, `image` LargeBinary; primary key both).

- [ ] **Step 1: Failing tests** (`ReportsTestCase(AccountsTestCase)`, with `WCDA_REPORTS_TO` set and `core.bug_reports.send_report` replaced by a recorder):
  - `test_it_is_stored_and_mailed_with_the_testers_address`: one row with `mailed_at` set; `reply_to` is the account's address; the details name the event that was sent.
  - `test_the_same_report_twice_is_one`: same id twice -> both 200, one row, one mail.
  - `test_someone_elses_id_is_refused`: 400 (409 already means "another account is signed in here"), and their row is unchanged.
  - `test_a_mail_that_fails_goes_out_with_the_daily_run`: `MailError` -> still 200, `mailed_at` null; `run_housekeeping()` mails it once, and a second run mails nothing.
  - `test_an_account_deleted_before_the_mail_sends_nothing`: `mail_report` for a missing id returns quietly.
  - `test_limits`: the 11th of one account in 24 h is 429 with `Retry-After`; so is the 101st of the server; two sent at once with 9 stored leave 10.
  - `test_screenshots_are_made_again`: a 3000x1500 JPEG with GPS data -> stored 2000x1000, JPEG, no EXIF; a transparent PNG is accepted.
  - `test_bad_screenshots_are_refused_and_nothing_is_stored`: text bytes named `.jpg` 400, an image over 50 megapixels 400, over 8 MB 413, four files 400.
  - `test_bad_text_and_details_are_refused`: blank, 4001 characters, 21 events, an unknown key, a NUL character -> 422.
  - `test_it_needs_a_sign_in`: 401. `test_it_does_not_exist_elsewhere`: 404 in `single`, in `tailscale`, and in accounts mode without `WCDA_REPORTS_TO`.
  - `test_the_version_says_whether_there_is_a_form`: `bug_reports` true or false accordingly; `contact_email` as set; the `WCDA_REPORTS_TO` address appears nowhere in the answer.
  - `test_reports_go_after_ninety_days`: 91 days old goes with its image, 89 stays.
- [ ] **Step 2: Extend `test_account_data.py`**: `full_account` also sends a report with a screenshot. The export has `reports/<id>-1.jpg`; deletion leaves no row in either table.
- [ ] **Step 3: Run** `pytest tests/test_bug_reports.py tests/test_account_data.py -v`. Expected: FAIL.
- [ ] **Step 4: Migration, models, `bug_reports.py`.** Counting and inserting happen under a `pg_advisory_xact_lock` with a number of its own, as in `auth_codes.issue_code`; the repeat check comes before the limits. Check pixel dimensions before decoding. `mail_report` opens its own session and takes the row with `FOR UPDATE SKIP LOCKED`, so the daily run and the request cannot both mail it.
- [ ] **Step 5: Route and the rest.** The route queues `mail_report` as a background task. Add `BugReport` to `purge_owner`, the image files to the export, and both daily jobs to `run_housekeeping`, where a mail failure must not stop the cleaning. Warn at startup when accounts mode has no `WCDA_REPORTS_TO`. The try-out stack sets it to `reports@example.com`, which `WCDA_MAIL=log` never mails.
- [ ] **Step 6: Run** `python -m core.openapi_export`, then the full checks. Expected: PASS.
- [ ] **Step 7: Commit** `feat(reports): take bug reports in and mail them`

### Task 4: The form

**Files:**
- Modify: `src/web/static/app.js`, `index.html`, `style.css`, `sw.js`, `admin.html`
- Test: `tests/test_web_app.py`

**Interfaces:**
- Consumes: `POST /api/reports`, `/api/version` (Task 3), `X-Request-ID` (Task 1).
- Produces: `noteEvent(kind, text)`; `showError(msg)`; `openReport()`; `postReport(report, files) -> Promise<Response>`.

- [ ] **Step 1: Failing tests**
  - `test_every_failure_can_be_reported`: no `showToast('❌` and no `showToast('⚠️ ' + (err` is left in `app.js`; `showError` is used instead.
  - `test_the_report_form_is_in_the_page`: `index.html` has `report-dialog`, `report-text`, `report-files`, `report-details`, `btn-report`, `signin-contact`.
- [ ] **Step 2: Run** `pytest tests/test_web_app.py -v`. Expected: FAIL.
- [ ] **Step 3: Events.** `apiFetch` notes each request with its path cut at `?`; `showTab`, the wizard and `openDialog` note the screen; `showError`, `window` `error` and `unhandledrejection` note errors. The last 20 stay, in `sessionStorage`; signing out and deleting the account clear them. Never note anything from `/api/auth/*`.
- [ ] **Step 4: Form.** Copy and behaviour as in the spec. `report-dialog` comes last among the dialogs, so it opens above the wizard. `openReport` fixes the details and the report id; the preview is printed from the same object that is sent, through `textContent`. Send is disabled while sending. A 4xx shows its message in the form and keeps the text and pictures. The toast has `pointer-events: none`, so only its variant with the button turns taps on.
- [ ] **Step 5: Sign-in link.** `signin-contact` is a `mailto:` with an encoded subject and body, hidden without `contact_email`.
- [ ] **Step 6: Bump** the asset version. Run the full checks. Expected: PASS.
- [ ] **Step 7: Commit** `feat(web): report a problem from inside the app`

### Task 5: Reports that wait for a connection

**Files:**
- Modify: `src/web/static/app.js`

**Interfaces:**
- Consumes: `postReport` (Task 4).
- Produces: `keepReport(owner, report, files)`; `sendWaitingReports()`.

- [ ] **Step 1: Queue.** IndexedDB database `wcda-reports`, one entry per report id, with the owner. A network failure or a 5xx keeps the report. Remember the last known owner in `localStorage`, so a page opened offline knows whose report it is; signing out forgets it. If the owner is unknown or IndexedDB fails, the form stays open with "No connection. Try again."
- [ ] **Step 2: Sending later.** Runs after `loadAccount` learns the owner and on `online`, one run at a time, and only for entries of `accountOwner`. A 200 removes the entry. A 400, 413 or 422 can never succeed, so it removes the entry and says "A saved report could not be sent." Anything else (no network, 401, 409, 429, 5xx) leaves it for next time.
- [ ] **Step 3: Deleting the account** removes that owner's entries.
- [ ] **Step 4: Run** the full checks. Expected: PASS.
- [ ] **Step 5: Commit** `feat(web): keep a report until there is a connection`

### Task 6: Try it for real

- [ ] **Step 1:** Start a trial copy of `compose.accounts.yaml` under another project name and a free port, on throwaway volumes.
- [ ] **Step 2:** In Playwright with an iPhone profile, check each and compare with the spec: a report from Settings; one from a failed save, whose event carries the error code found in the server log; two screenshots; "What else is sent" equals the stored `details_json`; offline -> kept -> back online -> stored once; offline -> another account signs in -> not sent; answer lost after storing -> one row; HEIC refused with the text kept; reload keeps the events; the sign-in link. Look at the form, the toast and the sign-in screen at the phone's width and at 320 px.
- [ ] **Step 3:** Send one report through a local SMTP catcher with TLS and read the mail as it arrives. Expected: subject, Reply-To, details and pictures as in Task 2.
- [ ] **Step 4:** Remove only what this task started. Commit any fix with a test.

## Not in this plan

AI limits, AI consent, 18+ confirmation, the privacy notice, hosting. A real mail provider is chosen with hosting.
