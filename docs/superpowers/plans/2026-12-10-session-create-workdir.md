# Selected Session Directory Repair Implementation Plan

> **For agentic workers:** Use `executing-plans` to implement this bounded repair task by task. Keep the failing evidence and verification below current.

**Goal:** Preserve the web client's selected `work_dir` when creating a native session, including an idle session's first later message.

**Architecture:** The authenticated Hub handler validates only the bounded, platform-independent wire value, stores it in the existing private session field, and includes it in the existing signed Node command. The Node remains responsible for project allowlist and filesystem validation. Public HTTP/SSE DTOs retain only the safe project display alias.

**Tech Stack:** Existing Go HTTP, SQLite session repository, signed WSS commands, native Node directory resolver; no new dependency or migration.

## Constraints

- Do not modify `web/`, execute real Agent CLIs, initiate vendor authentication, or call models.
- Accept POSIX, Windows drive, and UNC absolute paths without interpreting them against the Hub's OS. Do not accept relative paths, control characters, invalid UTF-8, or values over 4096 bytes. Trim surrounding whitespace.
- Reject an explicit selected directory combined with `use_worktree`: the existing Node explicit-directory branch bypasses worktree creation. Supporting isolated subdirectories requires a separate tested design; never silently weaken isolation.
- Use existing `sessions.work_dir`; core/cache schemas remain 9/2.
- Preserve omitted `work_dir` behavior and public error/DTO privacy.

## Task 1: Establish and repair the contract

**Files:** `internal/hub/api/session_create_workdir_test.go`, `internal/hub/api/session_handlers.go`, `internal/protocol/models.go`, `internal/node/daemon/daemon.go`.

- [x] Compare the current frontend create payload with Hub and Node command decoding.
- [x] Write and run a real HTTP/WSS regression. Baseline `go test ./internal/hub/api -run TestCreateSessionForwardsSelectedWorkDirToNodeAndKeepsItPrivate -count=1` fails: `stored work_dir="", want "/workspace/agent-fleet/subdir"`.
- [x] Extend the existing protocol start args with optional `work_dir`, remove Node's redundant shadow field, persist and forward the validated input.
- [x] Verify both initial-prompt `session.start` and idle-session first `session.send`, all supported path formats, omitted fields, bounded errors, and private HTTP/SSE projection.
- [x] Verify the Node directory resolver still rejects a new session outside its project allowlist without running any CLI.

## Task 2: Review, document and deliver

**Files:** `docs/native-session-api.md`, `docs/testing/README.md`, this plan.

- [x] Document create request/response and error semantics; update prior draft/frontend status using merged evidence.
- [x] Run focused regressions, `go test ./... -count=1`, `go test -race ./... -count=1`, `go vet ./...`, and Linux/macOS/Windows cross-builds. All passed on macOS arm64. After strengthening the daemon selected-directory assertion, reran the focused four-package HTTP/resolver/daemon/protocol command successfully.
- [x] Review only this diff, check `git diff --check`, UTF-8 without BOM (11 files), and absence of schema/frontend changes.
- [ ] Fetch/rebase latest main before merge, inspect CI for the exact commit, and deploy using the canonical production runbook with backups and read-only postchecks.

## Evidence and remaining boundaries

The initial regression accidentally referenced a nonexistent protocol field and was corrected to decode the existing Node extension before collecting the runtime failure above. Compiler errors were not used as proof of the user-visible defect.

Pre-release read-only production check found the actual Hub already at v6.6.1 / `9c781db3`, not the earlier runbook's v6.6.0. Core schema9/cache2 passed quick/FK checks; all 443 sessions were idle with no active command. Deployment must preserve that newer runtime and its database writes as the rollback baseline.

Cold-history source continuation persistence, transactionality of session creation, directory/worktree composition, and real AGY ACP acceptance are separate scopes. This repair does not claim they are complete.
