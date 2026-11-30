# AGF Login Simplification and Multi User Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task with verification checkpoints.

**Goal:** Reuse an already valid Fleet CLI session without reopening authorization, replace manual confirmation-code entry with a one-click browser grant, and add a detailed top-level `agf status` command that reports the local runtime and all visible Fleet/provider accounts without exposing credentials.

**Architecture:** Keep Fleet account sessions authoritative in the existing SQLite `AccountStore`. A browser grant remains short-lived and revocable, but its opaque grant handle is carried in the CLI-opened URL; the page fetches the visible account choices and approves the selected account by click. The local CLI first validates its cached token, discards stale pending state, and only creates a grant when no valid token exists. `agf status` is a read-only composition of cached Fleet identity, client runtime receipts, provider status/account data and machine metadata; it never starts an Agent, login flow, model call or provider mutation.

**Tech Stack:** Python argparse/Flask, SQLite account repository, existing `AuthStore` and `ProviderAccountClient`, vanilla CSP-protected authorization page, pytest and Playwright fixture tests.

## Global Constraints

- Do not modify `frontend/` product code.
- Do not run real OAuth, Agent CLI, model calls, or provider login during tests.
- Do not print or return passwords, bearer tokens, device secrets, runner credentials, node credentials, or raw command lines.
- Preserve existing account/session and provider-account APIs; add only the smallest account-selection route needed by the browser grant.
- Keep all documents and code UTF-8 without BOM.
- Existing valid CLI sessions must be reused; `agf login` must not create a second session or open a browser.

### Task 1: Reproduce and fix valid-session relogin

**Files:**
- Modify: `tools/agf_auth.py`
- Test: `tests/test_agf_auth.py`

**Interfaces:** `authenticated_client(origin)` remains the read-only token validator. `_browser` must accept a record containing both `token` and stale `pending`, validate `token` first, and return it without network grant creation or browser launch.

- [ ] Write a regression that seeds a valid token plus an expired pending secret, patches `webbrowser.open` and `/api/accounts/cli/start` to fail if called, runs `agf login --json`, and asserts the same user/token is retained and `pending` is removed.
- [ ] Run the focused test and observe the pre-fix failure.
- [ ] In `_browser`, try `record.get('token')` before `record.get('pending')`; on success return the cached token and user. When the token is invalid, remove only the stale token and continue with the existing pending recovery path.
- [ ] Make the final cache write omit `pending` on every successful login.
- [ ] Run the focused regression plus the existing auth suite.

### Task 2: Replace confirmation-code UI with one-click account selection

**Files:**
- Modify: `hub/accounts/cli_http.py`, `hub/accounts/cli_grants.py`, `hub/accounts/cli_authorize.html`, `tools/agf_auth.py`
- Test: `tests/test_account_cli_login.py`, `tests/test_agf_auth.py`, `tests/fixtures/frontend/cli_login_browser.cjs`
- Docs: `docs/native-cli-api.md`

**Interfaces:**
- `POST /api/accounts/cli/start` returns `verification_uri` containing an opaque `grant` query value and no user-facing code.
- `GET /api/accounts/cli/options?grant=<handle>` returns `{ok:true,user:{...},accounts:[...]}` for the logged-in browser; account entries are public DTOs only.
- `POST /api/accounts/cli/approve` accepts `{grant:<handle>,user_id:<id>}`; the server validates the browser session, grant, and selected account in one SQLite transaction. A normal user may select only itself; an admin may select one visible active account.
- Existing device-secret polling and cancellation remain unchanged for CLI recovery; the grant handle is never the bearer session token and expires with the grant.

- [ ] Add failing API tests for `start` returning a URL handle, options rejecting signed-out browsers, options returning a single account for a normal user, and admin options returning visible active users without passwords/tokens.
- [ ] Add failing approval tests for one-click `{grant,user_id}` and reject cross-account selection by non-admins.
- [ ] Change `CliGrants.start` to return a bounded opaque handle derived from the persisted code, and add `options(handle,browser_token)` plus selected-account validation in `approve`.
- [ ] Add the route and ensure public-boundary/rate-limit/error behavior remains consistent and all responses are bounded.
- [ ] Replace the page input/form with a row of accessible account buttons showing initials and display name/email. Fetch options automatically, render the current account as the first choice, and approve on one click. Keep a login link only when the browser is signed out; never ask for a code.
- [ ] Update `_browser` to open the handle URL, remove confirmation-code validation/output, and poll until authorized.
- [ ] Update the Playwright fixture to log in the disposable browser, click the account icon, and assert no code input exists.
- [ ] Run account HTTP, browser fixture, and auth regression tests.

### Task 3: Add read-only top-level `agf status`

**Files:**
- Modify: `tools/agf.py`, `tools/agf_auth.py`, `tools/agf_provider.py` (only if a shared status helper is required)
- Test: `tests/test_agf_auth.py`, `tests/test_agf_cli_contract.py`, `tests/test_agf_provider_actions.py`
- Docs: `docs/native-cli-api.md`, `docs/testing/README.md`

**Interfaces:**
- `agf status [--hub HUB] [--config PATH] [--json]` is read-only and exits 0 when the local config is readable, even if Fleet is signed out; its JSON includes `command`, `hub`, `fleet` (`state`, public user when authenticated), `machine`, `client` (`version`, `sequence`, `managed`), `runtime` role receipts, and `providers` with bounded provider/account states.
- `--user USER_ID_OR_EMAIL` filters visible Fleet/provider account detail where supported; it never changes login state.
- Human output is concise but detailed enough for diagnosis; JSON is stable and redacted.

- [ ] Add failing parser/help and JSON tests for signed-out and signed-in status, asserting no browser, password prompt, subprocess Agent launch, or network mutation.
- [ ] Implement `_status` using `authenticated_client` opportunistically; map `fleet_login_required` to `fleet.state="signed_out"` rather than an error. Read client runtime receipts and provider `status`/`accounts` through existing read-only clients only.
- [ ] Add `status` to the top-level parser and dispatch before provider actions. Keep `agf agy status` unchanged.
- [ ] Add human formatting with one line per visible user/account and an icon/initial marker, while keeping JSON authoritative.
- [ ] Run the focused CLI suites and full relevant regression.

### Task 4: Documentation and release verification

**Files:**
- Modify: `docs/native-cli-api.md`, `docs/testing/README.md`

- [ ] Document one-click browser authorization, valid-session reuse, account-selection semantics, error/status states, and `agf status` examples.
- [ ] Run `git diff --check`, UTF-8/BOM scan, compileall, Ruff, focused tests, and the required CI test entry.
- [ ] Rebase onto latest `main`, push a feature branch, wait for Linux/Windows/macOS CI, merge to `main`, wait for package/deploy, and perform read-only production checks before reporting completion.
