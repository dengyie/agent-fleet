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
- [x] Rebase/merge PR #201; latest main `ecd2a393` CI `48587412197` passed all four jobs. Deploy Hub v6.6.3 after isolated acceptance and verified pre-deploy DB snapshots; read-only postchecks passed.

## Evidence and remaining boundaries

The initial regression accidentally referenced a nonexistent protocol field and was corrected to decode the existing Node extension before collecting the runtime failure above. Compiler errors were not used as proof of the user-visible defect.

Pre-release production check found Hub v6.6.1 / `9c781db3` with core schema9/cache2. Immediately before switching v6.6.3, a fresh backup at `/var/backups/agent-fleet/v6.6.1-pre-v6.6.3-ecd2a393` passed quick/integrity/FK checks; there were no active sessions or commands. After deploy the binary SHA matched the candidate, service stayed active with restart count 0, public health returned v6.6.3, anonymous sessions returned 401, database schemas/integrity remained unchanged, and the existing static web tree was byte-identical. Production had 444 idle sessions and no active commands during postcheck. PR #202 frontend static assets were not deployed as part of this backend-only rollout.

Cold-history source continuation persistence, transactionality of session creation, directory/worktree composition, and real AGY ACP acceptance are separate scopes. This repair does not claim they are complete.
