# Frontend production review — 2026-11-29

Review baseline: GitHub main `3196a52951d02c18666f02c947fb92ba79768c05`.
Scope: shell routing and identity, HTTP/SSE/store ownership, native directory and
chat, assistant progress, account/settings lifecycle, results and deployment
identity. Backend and node execution remain maintained by their existing owners.

## Findings and fixes

### [P2] Focus and cached navigation discarded loaded directory pages

`frontend/assets/views/sessions.js` called a fresh `load()` on window focus and
route resume. After loading later pages and filtering for an original managed
session, returning to the window replaced the snapshot with the first page. The
filter remained populated, so the original session appeared missing again.

The directory now keeps its loaded server snapshot across focus and cached
navigation. Explicit refresh and server filter changes start a fresh snapshot.
A request interrupted by suspension resumes the same operation and cursor.
Session detail still independently validates current authority before writes;
directory preservation does not grant stale control permissions.

Regression: `test_native_chat_browser[directory-lifetime]`, desktop and mobile:
106 records, later-page keyword match, focus, return from chat, explicit refresh,
and an interrupted append resumed from its original cursor. Before the fix the
focus assertion failed with zero matching cards.

### [P2] A cancelled HTTP read could trigger global identity revalidation

`frontend/assets/api/client.js` dispatched `fleet-auth-required` immediately on
a 401 response, even when its request controller had already been aborted. A
late response from a cancelled view could hide the active workspace and start an
unnecessary identity check. Body handling rejected the aborted request only
after this global side effect.

The JSON and finite-stream HTTP boundaries now check cancellation before
dispatching the identity event. Active 401 responses retain their existing
behavior. The body deadline fixture simulates each transport completing after
abort, asserts no identity event, and separately verifies active JSON and stream
401s still emit one. Both cancelled-response paths failed before their fixes.

## Verification

- Baseline frontend/browser/settings/static-release selection: 158 passed,
  2 subtests. New regressions failed on the baseline.
- Focused directory and HTTP cancellation/deadline selection: 11 passed.
- Final selection including native chat, assistant, settings, separation, XSS,
  release layout and main-review regressions: 173 passed, 2 subtests.
- `git diff --check` and UTF-8 without BOM checked.
- Baseline production CI `46192109965`: all five jobs succeeded; independent
  public verification matched all 114 resources to that run's frontend artifact.
- Authenticated read-only Chrome checks: 40 desktop/mobile route/settings
  combinations; no page exceptions or business writes. Memory API 404 is the
  existing disabled-feature response, visibly handled by the page.
- Mac and Windows original sessions discoverable, send available; read-only
  imports remain disabled. Tool cards visible, keyboard/settings/reload checks
  passed; all 104 observed JS/CSS resource versions matched the baseline SHA.

## Operational finding

Production requests initially timed out and one independent remote check
returned Cloudflare 502. Azure guest inspection found the HK root volume at
100% usage (about 155 MB free) and high load. The deployed receipt and running
backend still identified the latest main, with no pending deployment or
maintenance marker. The site later recovered and the independent public and
browser checks above passed. Capacity recovery and final deployment verification
are recorded in the canonical operations runbook; successful historical CI alone
does not prove current availability.

## Architecture and limits

The fixes stay at the lifecycle owner and HTTP boundary. Public DTOs, backend
authorization, signed command handling, model behavior and account schema are
unchanged. No unused module was confirmed: diagnostic session/task/machine
views still have active callers, so there is no code deletion list.

No real model turn, Google authorization, destructive node control or production
business mutation was executed by this review. Local fault injection proves the
specified failure paths; it does not establish vendor or OAuth availability.
