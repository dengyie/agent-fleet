# AGY personal session admission implementation plan

> Execute inline with the evidence-driven bugfix and verification workflows. Preserve the primary checkout and all native credentials.

**Goal:** Keep an AGY session's Google account usable only by its original operator, through native ACP and explicit user interaction.

**Architecture:** Resolve the exact Runner attempt through the existing Task repository. TaskService owns the immutable task/operator/account admission; SessionService invokes that admission before an AGY append or native permission reservation. The Hub composition injects the application service callback. Native metadata and public DTOs never grant account use.

**Tech stack:** Existing Flask, application services, SQLite, signed Supervisor outbox and pytest.

## Constraints and audit baseline

- Follow T3 commit `eec21fa2250fc95a4dbaf8c11e94ac5305d66a9b`: official `agy acp`, native `--login`, isolated profile, explicit personal account selection.
- No new OAuth or external model call in development, release or acceptance.
- No credential import, account rotation, account pool, reverse API or editor identity impersonation.
- Multiple profiles are independent choices for the same person's use, not shared quotas.
- No frontend product, deployment implementation, migration or unrelated Agent changes; UTF-8 without BOM.
- Already accepted operations retain their read-only idempotency receipt recovery. New provider effects require current ownership/readiness.

## Task 1: Close AGY continuation ownership admission

Files: `hub/application/task_service.py`, `hub/application/session_service.py`, `hub/composition/core.py`, `tests/test_agy_session_admission.py`.

- [x] Reproduce a foreign administrator posting to an existing account-bound AGY session through real Flask/SQLite; verify no command should be added.
- [x] Reproduce native permission reservation by a foreign administrator and new sends after account disable; require rejection before reservation/queue.
- [x] Add `TaskService.assert_session_account(session, actor)`: exact machine/attempt/session binding, original task owner, original AGY account; reuse `ProviderAccountService.assert_ready`.
- [x] Inject the guard into SessionService from composition. Apply it to new `append_user_turn` and `answer_native_request` effects, before native question reservation. Keep stop controls available to administrators.
- [x] Verify owner/default-account compatibility, original token recovery, real assistant entrypoint, unavailable SQLite/account store and no secret details in errors. Recheck non-AGY session behavior.
- [x] Update existing account/runtime/testing contracts and T3 reference with the discovered Fleet-specific permission boundary.
- [x] Run focused tests and required integration gates; lint/diff/encoding checks pass.
- [ ] Rebase current main, publish, and verify production with the existing release chain.

## Task 2: Keep default-account execution on personal native authentication

- [x] Fetch and compare the same five upstream files at current T3 main `3763606d20cd834ebfb419ef1525695b397af793`; personal ACP/login contract unchanged.
- [x] Reproduce ambient API/GCP credentials reaching both the default adapter and a directly invoked ACP worker: two failing tests, including an actual independent native-protocol peer process.
- [x] Remove API/GCP environment grants from the default adapter; sanitize again at the actual vendor spawn boundary with the existing environment allowlist. Disable execution-time browser launch/self-update, preserve default home/keyring, and keep explicit profile isolation unchanged.
- [ ] Rerun focused/integration/platform gates and install the new signed client after successful main deployment. Preserve prior releases, runtime configuration and all default/profile authentication state.

## Review boundaries

Fleet's administrative session reads and stop operations remain administrative. This change grants no Google account sharing. It cannot prove which human typed an authenticated HTTP request or that differently named profiles contain distinct Google identities. Workflow/assistant task sources remain explicit application commands and do not become a model API proxy; an unattended AGY scheduler or shared-account product is outside this supported use.

## Executed evidence

- Before implementation: `uv run --with-requirements requirements-test.txt python -m pytest -q tests/test_agy_session_admission.py` — 4 failed, all four misuse paths queued or accepted unexpectedly.
- After implementation: the 19-suite AGY/session/task regression command recorded in the delivery report — 530 passed in 40.75s.
- `git diff --check`; `uv run --with ruff==0.17.3 ruff check --select E9,F63,F7,F82,F401 hub tools connectors fleet_core`; all 10 changed/new files UTF-8 without BOM — passed.
- No schema fields, migrations, frontend product files or deployment logic changed. Default ACP runtime environment is additionally tightened by Task 2. Generic model takeover is already unavailable for AGY and remains unavailable. Native answer replay requires current admission; ordinary accepted-message receipts remain read-only recoverable.

- Task 2 fresh verification: the same two new failing tests pass, followed by the complete 19-suite regression command — 532 passed in 41.62s (JUnit retained privately). Updated the old default-env fixture expectation to the personal-authentication contract. Lint/diff and all 15 changed files UTF-8 without BOM pass.
