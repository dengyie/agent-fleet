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

- [x] Write and run the regression that seeds a valid token plus a stale pending secret; the test proves no grant or browser is created and the pending record is removed.
- [x] Reproduce the pre-fix grant creation, then validate the cached token before any pending flow.
- [x] In `_browser`, try `record.get('token')` before `record.get('pending')`; invalid tokens are cleared and pending recovery remains available.
- [x] Make the final cache write omit `pending` on every successful login.
- [x] Run the focused regression plus the existing auth suite.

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

- [x] Add API and account-selection regressions for URL handles, signed-out rejection, normal-user/admin visibility, one-click approval, and redaction.
- [x] Return a bounded grant handle from `CliGrants.start`, expose `options(handle,browser_token)`, and validate the selected account inside the approval transaction.
- [x] Add the route with the existing public boundary, rate limits, and bounded responses.
- [x] Replace the page input/form with accessible account buttons showing initials, name, and email; no confirmation code is requested.
- [x] Open the handle URL from `_browser`, then poll the existing device secret until authorized.
- [x] Update the Playwright fixture to log in the disposable browser, click the account button, and assert no code input exists.
- [x] Run account HTTP and auth regression tests; Playwright remains opt-in when its module is unavailable.

### Task 3: Add read-only top-level `agf status`

**Files:**
- Modify: `tools/agf.py`, `tools/agf_auth.py`, `tools/agf_provider.py` (only if a shared status helper is required)
- Test: `tests/test_agf_auth.py`, `tests/test_agf_cli_contract.py`, `tests/test_agf_provider_actions.py`
- Docs: `docs/native-cli-api.md`, `docs/testing/README.md`

**Interfaces:**
- `agf status [--hub HUB] [--config PATH] [--json]` is read-only and exits 0 when the local config is readable, even if Fleet is signed out; its JSON includes `command`, `hub`, `fleet` (`state`, public user when authenticated), `machine`, `client` (`version`, `sequence`, `managed`), `runtime` role receipts, and `providers` with bounded provider/account states.
- `--user USER_ID_OR_EMAIL` filters visible Fleet/provider account detail where supported; it never changes login state.
- Human output is concise but detailed enough for diagnosis; JSON is stable and redacted.

- [x] Add parser/help and JSON/human-output tests for signed-out and signed-in status, including no browser/password/subprocess side effects.
- [x] Implement `_status` using `authenticated_client` opportunistically; map `fleet_login_required` to `fleet.state="signed_out"` and read only public runtime/provider DTOs.
- [x] Add `status` to the top-level parser and dispatch before provider actions; `agf agy status` remains unchanged.
- [x] Add human formatting with one line per visible user/account and an icon marker, while keeping JSON authoritative.
- [x] Run the focused CLI suites and relevant provider regressions.

### Task 4: Documentation and release verification

**Files:**
- Modify: `docs/native-cli-api.md`, `docs/testing/README.md`

- [x] Document one-click browser authorization, valid-session reuse, account-selection semantics, error/status states, and `agf status` examples.
- [x] Run `git diff --check`, UTF-8/BOM scan, compileall, Ruff, and focused tests. GitHub PR CI is running on the public `main`-based branch.
- [ ] Merge to `main`, wait for package/deploy, and perform read-only production checks; this remains pending CI and repository merge permissions.
