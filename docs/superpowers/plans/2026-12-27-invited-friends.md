# Invited Friends Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Invited people use the app from a public link on the home server, and nobody else can.

**Spec:** `docs/superpowers/specs/2026-12-27-invited-friends-design.md`

## Global Constraints

- No migration: other branches are adding theirs.
- Dev and friends behave as before, except for the picture limits.
- Stacked on `claude/bug-reports`. Turning Funnel on needs the owner's word.

## Review Focus

1. An address typed with capitals or spaces, in the list or in the form -> still invited.
2. A person taken off the list with a live session -> signed out, data kept.
3. The list is empty, missing or malformed -> the server does not start.
4. Everybody arrives through one proxy -> the per-network code limit counts real addresses, not the proxy.
5. The AI limit is reached between scan and explanation -> the scan still gives a recipe.

### Task 1: Big pictures

- [ ] `core/pictures.py`: `BadPicture`; `clean_jpeg(content: bytes, max_side: int, quality: int = 85) -> bytes`, moved out of `bug_reports.py`. `ai/vision.py` sends its result to Gemini as JPEG bytes. Tests: a scan of an over-limit picture is refused without a Gemini call; what Gemini gets is an upright JPEG without EXIF.
- [ ] `core/body_limit.py`: an ASGI middleware, 413 over 30 MB, by `Content-Length` and by counting a body that has none. Commit.

### Task 2: Invitations

- [ ] `auth.py`: `is_invited(email) -> bool`; `check_auth_config` requires `WCDA_INVITED_EMAILS`; `current_account` answers 401 for an account no longer invited. `send_sign_in_code` answers an uninvited address with a made-up challenge: no row, no mail. The code step gets a hint. Commit.

### Task 3: AI limits and the notice

- [ ] `core/ai_budget.py`: `allow(owner, kind: Literal["scan", "explain"]) -> bool`, always True outside accounts mode. `analyze_image` answers 429 over it; `_recommend` turns `explain` off. The line under the scan button. Commit.

### Task 4: The stack

- [ ] `compose.invited.yaml`, `docs/invited-setup.md`, README, CLAUDE.md, `.env.example`. Start it on throwaway volumes and walk through: uninvited, invited, scan refused over the limit, removal from the list, real client address through a forwarding header, dump and restore. Commit.

### Task 5: One independent review, one fix pass, PR.
