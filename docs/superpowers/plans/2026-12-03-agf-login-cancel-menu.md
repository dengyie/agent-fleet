# AGF login cancellation menu implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let terminal users cancel a pending AGY login by number and read the same AGY states across account and overview screens.

**Architecture:** Keep ownership, flow fencing and idempotency in the existing public HTTP API. Select only active Fleet login flows from a fetched directory, revalidate the selected account/flow before submitting, and print an exact explicit recovery command before a write. Preserve the existing explicit cancellation and JSON contracts.

**Tech Stack:** Python standard library, existing AGF terminal renderer, pytest, real fixture Hub HTTP/SQLite and scripted node reports.

## Global Constraints

- Work on the existing isolated feature worktree; leave the primary worktree untouched.
- UTF-8 without BOM; no new dependencies or credential stores.
- Do not start real OAuth, Agents, model calls or production login cancellation during acceptance.
- Menu cancellation/empty directories issue no mutation. Never infer a new flow when replaying an explicit client token.
- Keep native defaults separate from Fleet profiles. Only label native option 0 when the configured local Hub/machine match the observed target.
- Use the existing PR, platform CI, deployment receiver and signed client updater; preserve rollback and snapshot gates.

### Task 1: Select and fence pending login cancellation

**Files:** `tools/agf.py`, `tools/agf_agy.py`, `tools/agf_ui.py`, `tests/test_agf_agy.py`.

**Interfaces:** `agf agy cancel-login` opens a terminal menu; explicit `--profile`/`--account`, `--login-command-id` and `--client-token` retain their API meaning. A missing flow ID is inferred only in a terminal without a supplied recovery token. `starting`/`waiting`/`verifying` plus a valid `cmd_…` define a cancellable menu row.

- [x] Add regressions for exact account/flow selection, no active login, cancellation, noninteractive use, changed flow, explicit recovery after a lost response and invalid arguments. Use fixture `live`, interrupt Google-code input after the scripted node reports `waiting`, and assert only one selected `cancel_login` wire is dispatched.
- [x] Run `python3 -m pytest tests/test_agf_agy.py -q -k cancel_login` and retain failing output before implementation.
- [x] Allow omitted flow IDs in validation; route cancellation to a dedicated selector. Return a no-op receipt when no active flow exists; otherwise freeze the selected flow ID, reread that account, reject changes, and submit the original flow with a printed recovery command. Keep explicit replay independent of current readiness.
- [x] Add an actionable `agf agy cancel-login` hint to interrupted login and active account listings. Keep private Google input hidden and JSON stdout singular.
- [x] Rerun the same regressions and existing AGY/auth/human CLI checks.

### Task 2: Consistent overview and release verification

**Files:** `tools/agf_ui.py`, `tools/agf_agy.py`, `tools/agf_status.py`, `tests/test_agf_inventory.py`, `tests/test_agf_human_ui.py`, `docs/native-cli-api.md`, `docs/testing/README.md`.

**Interfaces:** Share AGY state labels in terminal presentation. Native discovery remains local evidence; overview may add target-match metadata, but remote views must not offer a local identity as target option 0.

- [x] Add failing overview checks for expired/disabled labels and option 0 on a matching local target only.
- [x] Reuse the terminal state helper and local routing match check; keep unavailable account directories distinct from an empty available directory. Add concise menu/login/cancellation guidance.
- [x] Update the existing CLI and testing documentation with menu/no-op/recovery behavior and native target boundaries.
- [x] Run related AGF/auth/account/identity/inventory/parser/packaging tests, Ruff's existing rule set, Python 3.10 syntax, UTF-8/no-BOM and `git diff --check`.
- [ ] Fetch/rebase latest main, publish a narrowly scoped PR, complete Linux/macOS/Windows CI, merge and follow the original automatic deployment. Independently verify the run's artifacts and production receipt.
- [ ] Install the signed client with the existing updater; verify real human/JSON output, empty cancellation and menu exit with HTTP writes blocked. Record evidence in the existing canonical operations note and its routers.

## Local verification recorded before publication

- Initial failure evidence: 16 new cancellation failures and 4 overview failures; existing cancellation remained covered.
- Focused original scenarios after implementation: 21 passed.
- Final combined related regression: 472 passed, 2 platform skips (121.07 seconds).
- Full-source existing Ruff rules, Python 3.10 syntax, UTF-8/no-BOM and diff checks passed.
- Real local human/JSON account, overview, native-zero selection/cancellation, root/login/cancellation menus and sessions passed under an HTTP mutation blocker; 20 reads, zero writes, unchanged Fleet authentication cache.
- Exact publication, deployment and installed-client outcomes must be verified separately; local checks do not preclaim those results.
