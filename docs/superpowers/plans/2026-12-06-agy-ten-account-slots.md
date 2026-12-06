# AGY ten account slots implementation plan

**Goal:** `agf agy login -1` through `-10` log in an existing numbered account or create an empty slot, while account numbers remain stable on this CLI installation.

**Architecture:** Keep the existing Hub account and OAuth APIs. Store only bounded slot-to-account references and pending create identities in the existing private CLI state area, scoped by Hub, Fleet user, and machine. The server's existing 64-account safety bound remains compatible; the CLI offers ten slots for new accounts and retains access to existing larger directories.

**Constraints:** UTF-8 without BOM; preserve native credentials and runtime services; explicit login only; no automatic task or model request; preserve original account IDs when recovering unknown writes. Work stays in the existing feature worktree. Local installation uses a separate source preview and an atomic CLI entry change.

## Task 1 — Reproduce and implement stable numbered creation

Files: `tests/test_agf_agy.py`, new `tools/agf_agy_slots.py`, `tools/agf_agy.py`.

- [x] Add a real disposable HTTP/SQLite test: create two accounts, run `login -10`, assert a third account with `account_number == 10`, and rerun numbered selection after the Hub list order changes.
- [x] Add an exhaustion test: log in slots 1 through 10, reject empty slot 11 and a new named account before any HTTP mutation, while existing slots can still reauthenticate.
- [x] Run these tests before implementation and retain the observed failures.
- [x] Implement `AccountSlots(origin, operator, machine)` with private atomic JSON publication. A slot is empty, bound to an account ID, or a pending `{name, token}` create. Validate size, schema, namespace, uniqueness, and token syntax; never store credentials.
- [x] Implement `bind_rows(rows)` to keep saved IDs stable and adopt initially discovered accounts in their current order. A pending create prevents unknown rows from being assigned to the wrong slot. Missing bound accounts retain their slot.
- [x] Implement numbered creation under the store lock: reread the Hub list, enforce the ten-slot creation bound, persist the create identity before POST, validate the returned account, then bind its ID. Unknown responses leave the same create identity recoverable; OAuth waiting happens after releasing the lock.
- [x] Re-run the original failure tests plus creation-loss, concurrent creation, namespace and invalid-store cases.

## Task 2 — Make menus and errors describe the same slots

Files: `tools/agf.py`, `tools/agf_agy.py`, `tools/agf_status.py`, `tools/agf_ui.py`, existing CLI tests.

- [x] Display slots 1–10, empty slots with their `agf agy login -N` command, used count, and existing Google identity labels.
- [x] Make the login menu select an existing or empty slot. Keep explicit `--profile` names literal and `--account` recovery pinned to its original ID.
- [x] Make chat selection, `accounts`, and aggregate `status` use the same local slot references. JSON adds an optional `account_number` and retains real-account-only arrays.
- [x] Delay login token output until a login write is possible, and omit unknown-write recovery advice for missing slots, full capacity, and local preflight errors.
- [x] Verify menu cancellation, sparse slot 10, named profile compatibility, and no task/OAuth on account inspection.

## Task 3 — Verify and install locally

Files: `docs/native-cli-api.md`, `docs/testing/README.md`, release notes and readmes; private installation evidence outside Git.

- [x] Update the CLI contract and link this plan from its existing documentation entry.
- [x] Run `python3 -m pytest tests/test_agf_agy.py tests/test_agf_agy_chat.py tests/test_agf_human_ui.py tests/test_agf_multiuser.py tests/test_provider_accounts_cli.py tests/test_agf_packaging.py -q`, plus the slot-specific tests.
- [x] Run Ruff fatal/import checks, Python 3.10 parsing and `git diff --check`.
- [x] Copy the verified client source closure to a fresh local preview, preserve and hash the previous entry, atomically update `~/.local/bin/agf`, and verify the actual installed menu without starting Google OAuth or a model task.
- [x] Record exact source, file hashes, old entry and rollback. Preserve current signed runtime, credentials, services and earlier previews; update the canonical private deployment entry.

## Verification and delivery

- CLI regression: 218 passed, 1 platform-specific skip. Adjacent identity/inventory/deployment tests: 152 passed. Final creation/recovery regressions: 25 passed.
- The installed client source itself passed three disposable HTTP/SQLite scenarios: sparse slot 10, ten-account creation boundary, and unknown create response recovery.
- Actual local `agf` displayed slots 1–10 and preserved existing accounts 1/2. Read-only installed acceptance reached account 2 chat input and exited cleanly: six HTTP reads, zero HTTP writes/model calls. Login menu cancellation returned 130.
- Local source preview `16eace1a4fa8` is not a signed release. It remains active until the managed client contains the account-slot module; old entry, runtime, credentials and rollback evidence remain preserved. Formal PR checks are independent of this local acceptance.
