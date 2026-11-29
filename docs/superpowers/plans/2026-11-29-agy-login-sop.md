# User-initiated AGY login implementation plan

> **For agentic workers:** Execute inline using the executing-plans workflow. Do not initiate real provider login during development or release verification.

**Goal:** Let the operator initiate an isolated AGY Google login from Fleet CLI or the existing website, following one documented SOP.

**Architecture:** Extend `tools/fleet-client.py` with `provider-accounts` commands backed exclusively by the existing public operator HTTP APIs. Keep HTTP, interactive secret handling and the finite login workflow in `tools/provider_accounts_cli.py`. No Hub/SQLite/native account protocol changes and no frontend product changes.

**Tech Stack:** Python 3.10+ standard library, existing deadline HTTP transport, Flask/SQLite acceptance fixtures, existing Chrome acceptance.

## Global constraints

- User explicitly starts login; help, installation, status, list, creation, startup and publication never start it.
- Fleet administrator login is distinct from Google authorization. Prompt for Fleet password and Google response with echo disabled; no secret command arguments, environment imports or persistent cookie files.
- Only configured HTTPS origin (loopback HTTP for tests) receives Fleet credentials; redirects are never followed.
- Reuse persistent `client_token` replay and original `login_command_id`. Print recovery token before writes; uncertain writes never generate a new attempt.
- Ready requires the account state, not merely a succeeded command receipt. Preserve the original deadline and stop on failure, replacement or cancellation.
- No actual AGY executable, Google OAuth, external model, live account mutation or browser login in verification.
- All files UTF-8 without BOM. Primary worktree stays untouched.

## Task 1: CLI login lifecycle and real HTTP tests

Files: `tools/fleet-client.py`, new `tools/provider_accounts_cli.py`, new `tests/test_provider_accounts_cli.py`.

- [x] Add failing acceptance tests for `list`, `create`, `show`, `login`, `cancel-login`, inert help, rejected origins, secret redaction and same-token recovery over real local HTTP/SQLite.
- [x] Run `PYTHONPATH=. python3 -m pytest tests/test_provider_accounts_cli.py -q` and capture missing-entrypoint failure.
- [x] Add `provider-accounts --hub ORIGIN --operator ADMIN {list,create,show,login,cancel-login}`. `create` takes machine/name; account operations take an account ID; writes allow a reusable client token. `cancel-login` requires the original command ID.
- [x] Authenticate through `/api/accounts/login`, retain only the host session cookie in memory and log out in `finally`. Use bounded response reads and deadline HTTP; errors print stable codes only.
- [x] Login POSTs one explicit operation, polls its original flow, prints only a validated Google URL, reads the response privately, submits with a deterministic child token and waits for `ready`. Ctrl-C/EOF stop local waiting; server flow is only cancelled by explicit cancel or its existing timeout.
- [x] Run the focused CLI tests and existing provider account/control/release tests. Inspect the release closure to confirm the new module ships through the existing `tools/` inclusion.

## Task 2: SOP and webpage verification

Files: `docs/native-provider-accounts.md`, `docs/testing/README.md`, `README.md`.

- [x] Add an authoritative Chinese SOP covering prerequisites, webpage buttons, macOS/Windows CLI examples, first/second account creation, no default credential import, 300-second expiry, lost-response recovery, cancel and state meanings.
- [x] Link the SOP from README and add exact CLI/browser test commands to the testing index.
- [x] Run existing desktop/mobile account browser acceptance against a local Hub with simulated node reports, and confirm mutations occur only after explicit clicks.
- [x] Run Ruff, Python 3.10 syntax parsing, `git diff --check`, UTF-8/BOM validation and verify scope contains no frontend product, deployment implementation or schema changes.
- [ ] Record fresh results, commit, rebase latest public main, then follow the existing authorized GitHub publication workflow. Public-read-only verification must not create accounts or start login. A real Google login remains for the operator to initiate after delivery.

## Verification evidence

- Baseline: `PYTHONPATH=. python3 -m pytest tests/test_provider_accounts.py tests/test_provider_accounts_frontend.py::test_provider_account_browser_contract_and_task_recovery tests/test_round7_client_release.py -q` — 77 passed.
- First CLI test run failed at import because `tools.provider_accounts_cli` did not exist; the implemented entrypoint then passed the focused HTTP suite.
- Final local account/control/binding/CLI/release/installer scope: 228 passed. Browser `tests/test_provider_accounts_frontend.py` using installed Playwright/Chrome: 3 passed, including desktop/mobile explicit-action assertions.
- Windows physical machine, isolated fixture source: 16 passed, 11 skipped. The skipped tests require the POSIX Hub signed store. The first oversized-body case failed before execution because the generated pytest ID exceeded Windows environment-variable limits; explicit short IDs fixed it, then the same oversized HTTP case passed.
- Ruff (E9/F63/F7/F82/F401), Python 3.10 syntax parsing, UTF-8 without BOM and `git diff --check` passed. No Hub/schema/frontend product/deployment implementation changes and no new dependencies.
- Real Google login, vendor CLI and model prompts were not initiated. Existing default profiles were not read or modified. Production publication remains separately verifiable from these fixture results.
