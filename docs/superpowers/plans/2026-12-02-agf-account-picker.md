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
