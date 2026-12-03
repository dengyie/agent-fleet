# AGF human CLI implementation plan

**Goal:** Make routine AGF commands readable and actionable: a bare-command menu, numbered AGY account/task/login choices, saved Fleet account switching, local session choices and human receipts/events. Keep `--json` for automation.

**Architecture:** Keep account ownership, authentication and task binding in the existing public HTTP flow. Render the account directory in `tools/agf_agy.py`; resolve a menu choice against that single fetched list to its exact account ID. Preserve explicit `--profile`/`--account` and the `--json` receipt contract.

**Constraints:** UTF-8 without BOM; isolated feature worktree; no new dependency, credential store, OAuth or model calls during validation. `accounts` remains read-only. Numeric profile names remain literal in `--profile` and login-name input; only numbered menus interpret list positions. Preserve existing ownership and authorization checks.

## Implementation and verification

- [x] Inspect installed CLI, latest main and account contracts; run the existing AGY test baseline (22 passed).
- [x] Add HTTP/SQLite regressions for human/JSON account lists, exact numbered task binding, duplicate/numeric names, invalid/unready selections, cancellation, noninteractive input and terminal escaping. Old implementation failed the new behavior checks.
- [x] Add human list/status rendering, a bounded numbered task picker with `q` cancellation, empty-directory guidance and unready-account rejection before task submission. Keep login names and explicit selectors compatible.
- [x] Update the existing CLI contract and testing entry; AGY, account CLI, parser and packaging/boundary suite: 202 passed, 1 Windows-only skip, 2 subtests. Ruff, compileall, diff check and all six changed files' UTF-8/no-BOM check passed. Real directory rendering and numbered selection of existing account `2` verified; cancelled before entering any task. Login recovery token remains printed before account creation; task input cancellation also exits before dispatch.
- [ ] Rebase latest main, publish a PR, follow platform CI, merge and verify deployment under the existing project release convention.
- [ ] Update the local signed client through its existing updater and verify real human/JSON output and canceling the menu without dispatching a task.

## Expanded human CLI scope (user follow-up)

- [x] Demonstrate missing behavior with the new human CLI suite (7 failed, 1 passed before wiring).
- [x] Add shared terminal-safe text/choice/receipt rendering without dependencies, bare `agf` menu, saved Fleet `login --select`, AGY login/add menu, local `session list` and optional-ID show/stop menus. Read and revalidate exact identities before acting.
- [x] Retain explicit selectors, JSON receipts/event cursors and recovery tokens before any request; escape terminal controls; cancel before mutation.
- [x] Add human/JSON, exact identity, cancellation, source filtering and packaging checks; include human CLI coverage in Windows/macOS CI. Final combined run: 266 passed, 2 conditional skips, 2 subtests (93.11s); full-source Ruff, scoped compilation, UTF-8/no-BOM and diff checks passed. Real PTY bare-menu cancellation also verified.
- [ ] Complete final combined verification, rebase the final diff onto the public snapshot and publish through the existing release workflow.

## Google identity and native terminal clarification

- [x] Confirm Hub account names and `pa_...` IDs are labels/Fleet IDs, not Google identities. Use the same owned native profile; no second credential store.
- [x] Require matching local Hub/machine/owner/account/revision/current login flow, bounded private metadata and the exact successful native login log. Missing, expired or remote evidence remains unknown; successful proof is explicitly labeled last authenticated.
- [x] Reproduce a real-log format mismatch with a failing regression, then recognize the exact `consumerOAuth:` success marker. Add cross-scope, malformed, ambiguous, oversized and symlink evidence tests and human email-priority checks. No real email is committed to the public repository.
- [x] Clarify that numbered selection binds one Fleet ACP task. Direct `agy` retains its native default login; AGY 1.5.18 only documents directory flags on `acp`, so no unverified ordinary-TUI account-switch contract is introduced.
- [x] Fresh combined AGF/auth/HTTP/account/identity/inventory/packaging/terminal/launcher regression: 372 passed, 12 platform skips (91.73s). Real directory JSON and login/task cancellation verified with HTTP writes blocked; Fleet auth-cache hashes unchanged. Full-source Ruff, scoped compile, diff and UTF-8/no-BOM checks passed.
- [ ] Complete exact-head platform CI, merge/deploy validation and the local signed-client update.

## Windows CI environment recovery

- [x] Exact PR-head Windows run reproduced the existing main failure: 119 failures/57 setup errors, including private account/auth stores, converge on the required NTFS-volume check under runner-managed temporary storage. Retain the product safety gate.
- [x] Add a failing CI contract check, then move TEMP/TMP and pytest basetemp to a unique LOCALAPPDATA directory after explicitly validating its volume is NTFS. Keep evidence artifacts under the normal runner directory.
- [x] Retest exposed that the now-valid NTFS run exceeds the former 15-minute Windows job limit (cancelled at 14m after the test step started); extend the job to 45 minutes and add a contract guard against shortening it below that limit.
- [ ] Verify the final candidate on all three CI platforms after both Windows CI corrections.

## Native default account follow-up

**Goal:** Make the existing native AGY login visible and explicitly selectable alongside Fleet profiles, without importing credentials. Read historical email only from the bounded known native authentication log and keep login state unknown. Real inspected JSON configuration contains no email.

**Architecture:** Keep the JSON `accounts` array reserved for Hub-owned profiles. Add separate bounded `native_default` discovery metadata only when the configured local Hub/machine match the target. Human lists and task menus show this as option `0`, preserving profile numbers. Selecting it or passing `--native-default` submits the existing task API without `provider_account_id`; task recovery must verify that field remains absent/null. Preserve the default adapter environment and native home/keyring.

**Files:** `tools/agf.py` owns the explicit flag and provider boundary; `tools/agf_agy.py` owns scoped discovery, list/menu rendering and default-task submission. Extend `tests/test_agf_agy.py` with actual HTTP/SQLite tests and retain existing account/adapter/worker regressions. Update the CLI/provider contracts in place.

- [x] Add failing checks for local native discovery with unchanged profile JSON, explicit/default menu task binding, remote Hub/machine isolation, native-only directories, cancellation before writes and rejection of conflicting selectors.
- [x] Implement bounded local discovery and option `0`; use `None` internally for the explicitly chosen native default, never a fabricated `pa_...` record. Reject a returned task bound to a Fleet profile when native default was requested.
- [x] Verify credentials are not read or modified, no OAuth/model calls during acceptance, and existing explicit profile behavior remains stable. Historical native email adds nine failing-then-passing checks. Combined focused regression: 394 passed, 2 platform skips (180 native/menu/identity checks plus 214 unchanged auth/account/worker checks); full-source Ruff, Python 3.10 syntax, diff and UTF-8/no-BOM checks passed. Real local native email/menu/JSON/option-0 then task-input cancellation passed with HTTP writes blocked and unchanged Fleet auth cache. Real AGY cli.log is a relative log/cli-YYYYMMDD_HHMMSS.log symlink; a failing rotation regression justified allowing only that same-namespace one-hop link, with ownership, size, target and concurrent-replacement checks.
- [ ] Rebase latest public main, publish a PR, complete platform CI and the existing deployment workflow. Update the signed local client and verify installed list/menu/JSON/cancellation with HTTP writes blocked; retain rollback.

## Numbered relogin shortcut (2026-12-03)

**Goal:** Accept `agf agy login -1` / `-2` as direct relogin of the current directory's first / second independent account, including a ready account. Existing `--profile` / `--account` behavior remains compatible.

**Root cause and implementation:** The parser currently has only one optional action positional, so `-1` fails before account selection. Add one bounded negative-number positional, permit it only for AGY login, reject selector conflicts before HTTP, and resolve it once using the same account directory as the numbered menu. Reuse existing login/token/flow handling. Print an ID-pinned recovery command before login writes so retries remain tied to the selected account even if the directory changes. Native `[0]` remains outside independent-account login.

- [x] Reproduce unsupported `-1` and out-of-range handling with two failing HTTP/SQLite tests (both returned usage error 64).
- [x] Implement parser, exact selection, forced relogin and human error; cover conflicts, out-of-range, existing literal names/task arguments, and recovery after directory change. `agf agy login -1` resolves the first account in the current directory order, forces login even when ready, and prints an ID-pinned recovery command.
- [x] Run AGF/account/parser/packaging regressions; update the CLI contract. Focused account/parser suite: 362 passed, 1 skipped; product Ruff, Python 3.10 syntax, diff and UTF-8/no-BOM checks passed.
- [ ] Rebase latest public main, publish, verify platform CI and deployment, and update the signed local client while preserving the modified previous release.
