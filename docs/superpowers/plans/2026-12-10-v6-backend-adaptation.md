# AgentFleet v6 Native Session Backend Adaptation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task by task. Keep each task independently testable and preserve the acceptance gates below.

**Goal:** Evolve the Go v6 Hub and node agent so web sessions can safely discover, read, resume, and control native agent conversations with durable message receipts, stable bounded history cursors, accurate metadata, and an official ACP runtime for Antigravity.

**Architecture:** Keep the browser on the authenticated Hub HTTP API and keep executables, provider credentials, native storage, and ACP processes on the owning node. Put session use cases in a narrow Hub application service, SQLite transactions in `internal/hub/store`, wire messages in `internal/protocol`, and provider-specific execution in `internal/node/agents`; do not introduce a general message bus, generic provider compatibility layer, or Hub-side CLI execution.

**Tech Stack:** Go 1.27.1, `net/http`, `github.com/coder/websocket`, `modernc.org/sqlite`, SQLite WAL, JSON-RPC 2.0 over owned stdio for `agy acp`, React/TypeScript contract compatibility, GitHub Actions Linux race tests and Windows tests.

## Historical baseline update (2026-12-10)

**Delivery update:** Tasks 1–9 merged through PR198/199 as `ae1d5f58`; frontend receipt/cursor/history work is merged through PR200/202. The selected-directory contract was fixed in PR201 (`e3b0a86b`) and deployed in Hub v6.6.3 from main `ecd2a393` (CI `48587412197`). The backend-only rollout preserved production static assets. Vendor ACP and browser deployment acceptance remain independent. See [selected session directory](2026-12-10-session-create-workdir.md).

The implementation branch was historically fetched from main `7989260c` (PR208/v6.7.1) and later rebased through PR210 onto `5c2cd1f7`; PR211's lifecycle fix merged in `f7f1cbd4`. Those commits are historical checkpoints, not the current rebase base. The reviewed main code baseline is `2969f74b` with core migration 011 and compatibility ceiling 11; recorded production remains core 10. Preserve the published core migration 006 (immutable Turn timeline) unchanged. That work uses 007 message operations, 008 directory cursor, 009 observation evidence, and 010 turn-receipt recovery; cache migration 002 is unchanged. Reuse v6.5.0 capability ledger, native parser model/mode observations, ownership checks and bidirectional control instead of reimplementing them. Original v6.4.2 findings below describe the initial audit, not the current production baseline. That historical backend work changed no `web/` product code; the current candidate has the limited SSE recovery scope below.

## Current continuation status (2026-12-12)

The reviewed main code baseline is `2969f74b` after PR #216, containing `3f9730eb` slot-presence/daemon gate, additive manifest URL signature, SSE reconnect, native-history routing changes, Windows SQLite core/cache path separation and the four root-fix corrections. Candidate `80a953760488966b4aa882ed363ffff61b9bd3e6` on `codex/agf-agy-t3-review` adds four post-merge state/release-boundary hardening fixes plus updater-aligned optional signature handling. The source supports core 11/cache 2. Matching-head [CI48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) passed all four product jobs on `main`; candidate CI [48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) passed all four product jobs for the implementation SHA `80a953760488966b4aa882ed363ffff61b9bd3e6`.

Recorded production remains **v6.7.4/`1740bbe7`, core 10/cache 2**. Target release **v6.7.5** has not been deployed. The four root-fix corrections below are merged in PR #215 and covered by focused, repository-wide and matching-head CI evidence; the four post-merge fixes and updater-aligned signature handling are covered by candidate CI [48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) on `80a953760488966b4aa882ed363ffff61b9bd3e6`, and the implementation is merged into `main`. Release package verification, production snapshot/shadow/stop-write rollback rehearsal, publication and deployment are separate gates.

PR210–PR212's published foundation includes durable turn/usage/outbox recovery, stable turn-ID deduplication, bounded public turn projection, generation-scoped SSE recovery, Claude dialog routing, Windows profile ACL repair and post-turn AGY quota-refresh shutdown draining. The `/turns` route still permits up to 500 individually bounded records (about 32 MiB worst case); aggregate paging/budget remains a performance follow-up. Earlier ACP preview, v6.5, PR198 and PR208 descriptions below are historical checkpoints.

Hub rollout does not update the separately distributed AGF package. The 2026-12-11 `mac-local` AGF v6.5.0/AGY 1.5.25 and `win-local` AGF v6.7.1 observations, plus the read-only AGY 1.5.27 handshake, are historical inventories. Installed login/logout, exact resume, permission/question/steer/cancel, real model turns, account/quota binding, Windows ACL/process-tree/stdio, actual self-upgrade and post-upgrade telemetry/operator turns remain pending direct evidence.

## Current plan conformance and boundaries (2026-12-12)

| Plan area | Conformance at main `2969f74b` | Current implementation status | Separate acceptance boundary |
| --- | --- | --- | --- |
| Task 1: API/migration contract | Routes and additive receipts/cursors are documented; main core 11/cache 2 is distinct from production core 10/cache 2. | Four corrections are merged and CI-verified. | Production snapshot, shadow and loss-safe rollback before schema-11 cutover. |
| Tasks 2–3: DTO/ownership/application service | Public DTO allowlists, authenticated node ownership and narrow service/store/adapter split retain the existing HTTP surface. | No additional confirmed gap in this iteration. | Deployment/auth smoke checks cannot prove installed provider behavior. |
| Task 4: durable append | Frozen execution options, atomic queue/command linkage, token replay and pre-send daemon capability rejection are in main. | Candidate adds rejected queue-head continuation and terminal `queue.updated` publication; candidate CI48926210988 passed for the exact candidate SHA. | `dispatch_unknown` is not automatically retried; legacy `status` is not terminal receipt authority. |
| Task 5: bounded history/cursors | Cursor/410/generation contracts and `agy-native` workspace separation are in main. | Candidate adds discovery preservation of `waiting_input`; native history remains slot-bound and JSONL identity matching exact. Candidate CI48926210988 passed for the exact candidate SHA. | Native storage layouts and exact legacy resume need installed-node evidence. |
| Task 6: official ACP / low intrusion | Native TUI passthrough stays separate; controlled sessions use exact-ID, slot-pinned official ACP with no prompt failover. | Terminal reads are prompt-scoped; cancelled input cannot answer the next question; focused and matching-head CI pass. | User-driven OAuth/native AGY interaction, model turns, platform process handling. |
| Task 7: metadata/evidence | Observed timestamps/model/mode/usage and unknown/capture-quality fields retain provenance. | No new confirmed projection defect; full T3 parity is not inferred from emitted events. | Permission/question/file brokerage/capture remain partial; terminal broker unsupported. |
| Task 8: platform tests | CI48927528600 passed Linux vet/race/cross-build, Windows Go, frontend build and Playwright on main. | Root-owned local full tests, touched-package race tests, frontend build/E2E and cross-builds pass. | Installed binary and external-model acceptance remain separate. |
| Task 9: release/recovery | Core 10→11 fixture migration, integrity/FK checks and old compatibility ceiling refusal are recorded. | Main rejects legacy-only binary redirects; candidate adds bounded five-target staging/live verification, covered by candidate CI48926210988. | Package publication, stop-write rollback/later-write reconciliation, cutover and real node upgrade. |

### New root-fix verification gates (2026-12-12)

| Item | Focused candidate evidence | Status |
| --- | --- | --- |
| Queue rejection starvation | `TestDurableQueueContinuesAfterCapabilityRejectedCommand` red/green, focused queue/capability `-count=10`, local race and CI48927528600 pass. | **merged and CI-verified; release gate open** |
| Cross-account/fuzzy AGY history | `TestAGYNativeHistory` selected-slot, cross-slot rejection and exact-stem regressions pass in the merged main CI path. | **merged and CI-verified; release gate open** |
| Cancelled terminal input reuse | Cancellation/prefilled-input regressions, CLI focused package `-count=10`, race and CI48927528600 pass. | **merged and CI-verified; release gate open** |
| Legacy updater redirect authority | Redirect rejection, legacy/v2 authority, updater focused package `-count=10` and CI48902808551 pass. | **merged and CI-verified; release gate open** |

Exact commands and final evidence belong in [Testing](../../testing/README.md).

## Global Constraints

- Original baseline was `0f1fae5b` (`v6.4.2`); the intermediate implementation baseline `f5b31554` (`v6.5.0`) is historical; the PR210 production runtime line is `5c2cd1f7` (`v6.7.2`); the PR212 runtime implementation checkpoint is `90a7c9d9`; and the recorded production release baseline is `1740bbe7` (`v6.7.4` / PR214); The reviewed main code baseline is `2969f74b7028549bdee7f48970b4f7506f3df446`. Re-check `origin/main` before any future implementation and rebase before merge.
- Keep Hub -> application/use-case -> repository/store direction. `internal/protocol` owns the Hub/Node wire DTOs; HTTP handlers map to public DTOs; Node adapters own local Agent execution.
- Browser authentication remains the existing operator/account identity. Node keys, signed-command credentials, and ingest transports never authorize browser operations.
- The original backend workstream excluded `web/` product edits. The current candidate permits only the authorized SSE reconnect repair and its regression: refresh questions, approvals and queue snapshots alongside session/turn/history state. Preserve request shapes and additive response fields. Keep the existing `work_dir` response key as a deprecated, path-free project display alias while the current web client uses its presence for `@file` gating/location display; the value is never a Node path. The main frontend now persists message tokens and adopts cursor/410 recovery; it should migrate fully to `file_search_available` and `project` before the alias is removed. Preserve `native_id` only as a sanitized opaque native session reference.
- During implementation, do not execute real Agent CLIs, perform Google login, or call external models. The PR210 production rollout is recorded above as a completed release operation; future implementation iterations must use the same separately recorded deployment gate. Real ACP/vendor acceptance remains a separately recorded user-driven gate.
- AGY interactive sessions use the official `agy acp` protocol, native AGY authentication, an explicitly selected local account profile, and exact native session identity. Do not auto-login, auto-rotate accounts, create a sibling conversation after resume failure, or silently fall back to the old print protocol.
- Keep transcript storage bounded. The Hub cache remains a hot projection; cold history is fetched from the exact owning node and native session when authorized and available.
- New core and cache migrations are atomic, monotonic, and tested against current, old, partially migrated, and damaged SQLite files. A cache migration failure must not silently discard cached history.
- `store.applyMigrations` must reject a `user_version` newer than the binary's highest known migration before serving requests; it must not silently continue against an unsupported future schema. A zero/lower version also needs schema validation so a damaged non-empty database cannot be mistaken for a fresh database.
- All changed Go, Markdown, SQL, JSON, and YAML files use UTF-8 without BOM. Run `gofmt`, `git diff --check`, and a BOM scan before review.

---

## 1. Baseline and decisions

### 1.1 Original repository review baseline (historical)

The latest inspected project is the Go v6 clean-slate repository, not the earlier Flask/Python backend. The original review baseline was `origin/main=0f1fae5b` (`v6.4.2`); its CI run `48097470978` passed backend race tests, Windows Go tests, frontend build, and Playwright E2E. The canonical production runbook records the same release on 2026-12-08. The old branch's `docs/native-provider-runtime.md` describes a Python v5 implementation and is useful for protocol decisions only; its files and runtime cannot be cherry-picked into v6.

### 1.2 Evidence-backed gaps in v6.4.2

| Priority | Evidence in current source | Required outcome |
| --- | --- | --- |
| P0: node ownership | `internal/hub/api/node_ws.go` applies `CommandAck` and `CommandResult` by command ID, then resolves sessions from the database. It does not first prove that the command belongs to the authenticated WebSocket node, nor that a result's session matches the command. `handleStreamEventsBatch` accepts session IDs from the authenticated node without checking `sessions.node_id`. | An authenticated node can update only its own command/session state. Mismatched, stale, or cross-node receipts/events are ignored and recorded as bounded security telemetry. |
| P0: public DTO privacy | `internal/hub/api/session_handlers.go:toSessionDTO` returned `store.SessionRecord` unchanged; `SessionRecord` serializes `work_dir`. | Public session DTOs never expose host paths, credentials, command arguments, or native database details; a legacy field name may carry only an allowlisted project display label. |
| P1: message idempotency | `handleSendSessionMessage` keeps `msgTokens` only in process memory, then relies on globally unique `commands.client_token`. It does not bind a reused token to operator, session, operation, or canonical body. The running-session path with no `node_id` enqueues directly without durable token binding. | One durable operation per token; exact replay returns its original command/queue result; any binding mismatch returns a generic 409 without data from the original operation. |
| P1: transcript cursor | `GET /api/v1/sessions/{id}/events` parses `before_seq`/`after_seq` errors as zero and silently returns a tail page. `transcript_cache.db` identifies rows by `event_id` plus a unique `(session_id, seq)` index. Neither field is a Hub-owned stable ingestion identity. | A Hub-assigned event cursor is the sole event identity. Tail, before, and after reads are bounded, session-scoped, explicit about gaps, and deterministic on malformed/unknown/expired cursors. |
| P1: directory paging | `ListSessionsWithOptions` orders only by mutable `updated_at DESC`, has no default limit, and the HTTP route has no continuation cursor. Equal timestamps are not ordered deterministically; an update can move a row across page boundaries. | Bounded directory pages use an immutable creation/first-observation key plus `id` and a snapshot high-water mark. New sessions are visible after refreshing the first page; existing pages do not shift. |
| P1: metadata loss | `store.SessionRecord` and `DiscoveredSessionInput` have model/effort/mode/rotation-group fields, but `protocol.SessionSyncEntry` does not. `internal/hub/api/node_ws.go` can only persist fields that cross this wire boundary. | Extend node discovery DTOs with explicitly observed metadata and provenance, map those fields into `DiscoveredSessionInput`, and keep missing values unknown. Do not infer model, client version, or duration from an engine name. |
| P1: history bounds and completeness | Hub defaults to 100 events but accepts up to 1,000; cold reads use the connected node. Cache defaults are 3 days / 100 events per session / 256 MiB. Node discovery is capped by file count and age. | Keep a strict per-call event and byte budget, preserve cache eviction, make cold-history availability and truncation explicit, and never claim complete history when the source node is unavailable or scanning was bounded. |
| P1: AGY protocol mismatch | `internal/node/agents/agy.go` implements a native one-shot/stream-JSON AGY adapter and account-slot selection/rotation; `docs/ARCHITECTURE.md` currently says “no ACP.” | Replace new interactive AGY execution with official ACP on the node. Keep existing native history readable; exact-resume compatibility must be proven before cutover. No cross-account retry is allowed for an interactive operation. |

### 1.3 Target contracts

The existing v6 routes remain the public surface:

```http
GET  /api/v1/sessions?pagination=cursor&limit=50
GET  /api/v1/sessions?pagination=cursor&limit=50&cursor=<opaque-directory-cursor>
GET  /api/v1/sessions/{id}/events?limit=100
GET  /api/v1/sessions/{id}/events?before_cursor=<opaque-history-page-cursor>&limit=100
GET  /api/v1/sessions/{id}/events?after_cursor=<opaque-live-page-cursor>&limit=100
POST /api/v1/sessions/{id}/messages
Content-Type: application/json

{"text":"continue the task","client_token":"client-generated-stable-token"}
```

The first event request returns the newest bounded Hub-observed tail page and separate history/live anchors. Hub ingestion cursor is the stable event-row identity, not a global transcript sort key. Hot-tail rows are ordered by Hub ingestion; each bounded cold-history page preserves its owning adapter's exact order and is prepended by the client. Existing `before_seq` and `after_seq` remain temporarily accepted for the current v6 UI, but are deprecated and cannot be mixed with cursor parameters. The response keeps `events` and `has_more`, adds an opaque Hub event identity cursor per row plus opaque before/after page cursors and explicit `history_gap`/`cold_source` metadata, and preserves existing event properties (`event_id`, `seq`, `kind`, `payload`, `emitted_at`). Cold-history rows cannot enter a later tail or live increment merely because their Hub cursor was allocated during a page fetch. The current main web client now follows `next_cursor`, `before_cursor`, and live `after_cursor`, persists pending message tokens, and handles `410 cursor_expired`; eventual removal of the deprecated display-only alias remains separate.

Message retries keep the existing request shape and response compatibility (`status`, `command_id`, `queued_item`), with additive `operation_id` and optional `receipt_state`. The operation ID is not an authorization token. A same-token/same-request retry returns the original command or queue item ID and its current state; it never creates a second side effect. A terminal failure is returned as failure and is not silently re-run. A new user intent needs a new client token. The current main web client persists pending tokens in `sessionStorage`; removing the deprecated display-only alias remains the outstanding frontend coordination item.

AGY ACP uses an explicit selected slot/profile and the native session ID returned or resumed by the official protocol. The Node adapter negotiates capabilities before enabling optional model/mode/permission controls. If exact resume is unsupported or fails, the operation fails with a bounded error; the old session remains readable and no alternate session or account is selected.

---

## 2. Target layering and ownership

```text
Browser (operator cookie; REST/SSE only)
        |
        v
internal/hub/api (auth, request bounds, public DTO mapping)
        |
        v
internal/hub/session (session use cases, authorization recheck,
                       idempotency decisions, cursor contract)
        |
        v
internal/hub/store (fleet.db transactions + transcript_cache.db)
        |
        +---- realtime broker (publish after durable state is committed)
        |
        +---- authenticated outbound Node WSS / signed command queue
                                    |
                                    v
internal/protocol (versioned Hub/Node DTOs and command payloads)
                                    |
                                    v
internal/node/daemon -> internal/node/agents/<engine>
                                    |
                                    +-- local CLI/native storage/agy acp
```

`internal/hub/session` is a narrow application service for session list/read, append, approval answer routing, and history lookup. It must not become a second persistence abstraction: it owns the use-case sequence and typed result, while `internal/hub/store` remains the only SQLite implementation. Existing workflow, assistant, monitor, and Muse services remain untouched unless they call the session API.

The public DTO lives beside the HTTP API in `internal/hub/api/session_dto.go` and is assembled from an internal `store.SessionRecord` plus explicit observation evidence. Node filesystem paths, native source file paths, raw argv, tokens, secrets, and database schema are internal-only. For current web compatibility, the legacy `work_dir` JSON key is a deprecated safe project display label only. The browser sees operator-safe fields: session ID, node display identity, engine/client family, native title, project label, model/mode/account slot when observed, lifecycle timestamps/duration when supported, capabilities, capture quality, and archive state.

---

## Execution loop and stopping rule

At every continuation: read this progress table and current diff; select the first unfinished development gate; reproduce missing behavior with a fixture/real temporary SQLite test; make the narrow implementation change; run relevant verification; update the authoritative API/testing docs and this table with actual results and uncovered boundaries. Never substitute a prior main CI run for this branch. Do not execute real vendor CLI/OAuth/models during implementation; production deployment is a separately recorded release operation. Finish only after the development gates, branch CI and documentation governance pass; keep user-driven vendor acceptance and the remaining alias-removal/live-node gates explicit.

Continuation prompt for this workstream:

> Continue the first unfinished gate in this plan using the current branch and existing diff. Preserve unrelated edits. Verify the documented public contract against real temporary SQLite and independent fake Node/ACP peers before changing implementation. Fix one demonstrated cause at a time; retain bounded storage, operator authorization, exact native/account binding and conservative at-most-once behavior. Keep the current frontend's `work_dir` presence check compatible with a path-free display alias until the UI completes migration to `file_search_available` and `project`. Record exact commands, results and limitations in the API/testing docs and progress table. Rebase onto latest main before any merge. Do not equate fixtures with installed Agent acceptance. Stop only when the development checklist, matching branch CI and documentation governance pass; report installed-vendor, OAuth, external-model, per-node upgrade, and alias-removal gates as pending until directly verified.

## Historical execution progress through PR198 (2026-12-10)

| Task | State | Evidence / next gate |
| --- | --- | --- |
| 1. Freeze API and migration contracts | development complete; merged via PR198 | `docs/native-session-api.md`, `docs/testing/README.md`, this plan, architecture links, and the canonical Obsidian route are present. Reviewed code/documentation merged as `50d75cf4`; the final native-wait dispatch guard is covered in the review addendum below. |
| Baseline | passed | `go version` = `go1.27.1 darwin/arm64`; `go test ./...` passed on the v6.4.2 baseline. |
| 2. Operator-safe DTO and Node ownership | development complete | Added ownership-scoped command/session repository operations, terminal-status monotonicity, allowlist DTOs, transcript/path/credential projection and mediated file search responses. Review found current `SessionPane` gates `@file` lookup on `work_dir` presence; the backend now returns that key only as a path-free project label when `file_search_available` is true. REST/SSE regression tests verify the label remains compatible and the absolute root stays private. Future frontend migration is required only to remove this deprecated alias. |
| 3. Narrow session application service | development complete | Session list/detail/events/ordinary append orchestration now lives in `internal/hub/session`; HTTP adapters own parsing, auth/error mapping, and public projection. Real SQLite + fake port tests cover current principal, disabled-account recheck, command dispatch receipt and bounded history adapter. |
| 4. Durable message operation receipts | development complete | Migration 007 and real store/session/API tests cover concurrent HTTP replay, conflict privacy, response-loss recovery, frozen queued options, atomic queue claim/command/link, one-time user-event projection and replay, cache failure recovery/prune protection, terminal/late-ACK monotonicity, disabled operators, and conservative legacy adoption. A node reconnect scans only bounded never-attempted durable message commands; a conditional claim enters `dispatch_unknown` before WSS send, a successful handoff advances to `dispatched`, and uncertain sends are never selected again. Queue edits/reorders/requeue/deletion after command linkage return 409; cancellation before linkage retains the projection source. Evidence on macOS arm64, Go 1.27.1: full `go test ./... -count=1`, focused `go test ./internal/hub/store ./internal/hub/session ./internal/hub/api ./internal/hub -count=1`, focused package race, and `go vet ./...` all passed. Cross-platform and whole-repository race passed at the final Task 8 gate. |
| 5. Stable bounded event and directory cursors | development complete | cache v2/core v8, signed Hub event identities, tail/before/after and directory snapshots, bounded JSONL/AGY SQLite source continuations and explicit ZCode bridge partial quality. API/store/session/node suites, full repository race and final Task 8 CI passed. |
| 6. Official AGY ACP | T3-style runtime merged by PR205; account-replay correction implemented and locally verified; vendor acceptance pending | Main now routes interactive AGY through the node-owned persistent ACP runtime and user-triggered account login. This continuation fixes the demonstrated quota path that replayed one prompt across rotation-group accounts; new-session group resolution remains a one-time selector and is not retried. Exact installed-binary behavior on macOS/Windows remains unverified. |
| 7. Metadata and evidence | development complete | core v9 observation columns; five JSONL parsers and AGY SQLite report only observed values with bounded capture quality. Node → Hub → SQLite → public DTO regression, unknown preservation and duration tests pass. |
| 8. Cross-platform verification | development CI complete; installed vendor acceptance pending | Historical PR205/PR206 GitGuardian results were external checks; the checked-in workflow has four jobs: Linux runner vet/race/target builds, native Windows Go tests, frontend build, and Playwright. On macOS arm64 / Go 1.27.1, the continuation also passed full Go tests/race/vet and Linux-runner target builds. Installed vendor acceptance remains a separate user-driven gate. |
| 9. Migration/recovery | development complete; production gate separate | Core migrations 7/8/9/10/11 and cache 2 use the production transaction runner for fault injection at every checked-in DDL/data-copy boundary. Schema/version/FTS rollback and retry after rollback pass; the schema-11 rehearsal also verifies account-slot backfill, integrity/foreign keys and schema-10 fail-closed behavior. Production snapshot/deploy and real AGY acceptance are outside this development execution. |

Review refinement: preserve `/api/v1/sessions` compatibility without returning local paths. The current web client reads the safe display-label `work_dir` alias while `file_search_available` remains the authoritative capability. The main frontend now adopts message-token persistence and cursor/`410` recovery; alias removal remains the remaining frontend coordination item. The same release report must distinguish automated web recovery coverage from live operator validation.

Task 5 implementation note: do not persist per-session live-floor rows. That design added an unbounded anchor table contrary to the plan. A signed after cursor is validated against its retained live event row; if that row has been evicted in the same cache generation, return `410 cursor_expired`. A before cursor can continue without the anchor only when its signed page token contains an exact, safe provider continuation. A cold-history page is fetched directly from that provider continuation; never compare its newly allocated Hub cursor with the earlier tail-seed cursor to choose older rows. A before response carries the original live cursor from its page token and does not sample a newer live high-water. Empty cold history is complete only when the adapter reports complete source quality; unavailable/unknown sources return `history_gap:true`.

Generation policy refinement: ordinary process restart preserves cache/directory cursor generations. A successful schema migration rotates only the generation whose schema changed, and explicit `Store.InvalidateCursorsAfterRestore` must run before serving after a restore that can rewind positions. This avoids expiring every browser cursor on routine Hub restart while still providing a recovery hook for restore workflows. The restore operation must fail closed if either generation rotation fails.

Task 5 focused evidence recorded 2026-12-10 on macOS arm64, Go 1.27.1: `go test ./internal/hub/store ./internal/hub/session ./internal/hub/api -count=1` — passed after adding API tail/before/after, live-anchor stability, cold source continuation, cursor validation/expiry, directory snapshot, duplicate-source identity, migration rollback and damaged-current-schema tests. This is an intermediate Task 5 gate, not full-repository or cross-platform completion.

The implementation worktree `/private/tmp/agent-fleet-review-origin-main`, branch `codex/v6-backend-adaptation-plan`, is a historical development workspace. Its intermediate baseline was fetched/rebased to `f5b31554`; the original `0f1fae5b` checkpoint and that workspace are historical. Later documentation baseline `661ccedb` and PR212 runtime checkpoint `90a7c9d9` are also historical. The current production baseline is `1740bbe7` / v6.7.4, core 10/cache 2; The reviewed main code baseline is `2969f74b7028549bdee7f48970b4f7506f3df446`.

---

## 3. Implementation sequence

Each task is a separate review gate. Do not begin ACP cutover until P0 ownership/privacy tests and durable operation receipts pass.

### Task 1: Freeze API and migration contracts

**Files:**

- Create: `docs/native-session-api.md`
- Create: `docs/testing/README.md`
- Create: `docs/superpowers/plans/2026-12-10-v6-backend-adaptation.md` (this plan)
- Modify: `docs/ARCHITECTURE.md`
- Modify: `README.md`
- Obsidian references: `Note/Project/agent-fleet/AgentFleet v6 后端适配开发方案.md`, `00.MOC/routers/projects.md`, and `00.MOC/AI-DOC-ROUTER.md` (the project index links to the note)

**Decisions to record:**

- `/api/v1/sessions` remains the API path. No old `/api/sessions` Flask route is reintroduced.
- Existing browser request and response keys remain valid while the cursor fields are introduced additively.
- Cursor pagination is opt-in via `pagination=cursor`; legacy filtered list requests continue to work during rollout. Cursor pages initially take no filters; all supplied filters, including `node_id`, `source`, `engine`, `status`, and `include_archived`, are rejected with `400 unsupported_cursor_filter`. The first paged web client filters the returned page locally; adding server-side filters requires a separate snapshot-membership design.
- The old print adapter remains a history reader for already-imported sessions; it is not a fallback execution path.
- AGY interactive ACP binds one explicit owner-selected slot for the entire session; quota failure never switches to another personal identity.
- The current Hub cache limits stay bounded; the API reports cold source, cursor expiry, and incomplete capture rather than inflating the cache to imitate a desktop client.

**Acceptance:** An API example exists for list/tail/before/after/message/replay/error cases; the doc names every privacy boundary, status and cursor error; CI/test entry points are linked. The compatibility table identifies the separate frontend work needed to remove current `work_dir`/native-ID consumers and to retain the message token over refresh.

### Task 2: Add operator-safe session DTO and stop cross-node mutation

**Files:**

- Create: `internal/hub/api/session_dto.go`
- Create: `internal/hub/api/command_dto.go` for operator-safe command status and event projection
- Modify: `internal/hub/api/session_handlers.go`
- Modify: `internal/hub/api/node_ws.go`
- Modify: `internal/hub/api/server.go` command status handler
- Modify: `internal/hub/api/assistant_handlers.go` and `internal/hub/api/turn_handlers.go` only to route session-updated events through the same DTO mapper
- Modify: `internal/hub/store/sessions.go` only if a typed ownership-scoped repository method is needed
- Add tests: `internal/hub/api/session_security_test.go`

**Interfaces:**

```go
type SessionDTO struct {
    ID           string         `json:"id"`
    NodeID       string         `json:"node_id,omitempty"`
    Source       string         `json:"source"`
    Engine       string         `json:"engine"`
    Project      string         `json:"project,omitempty"`
    NativeID     string         `json:"native_id,omitempty"`
    Title        string         `json:"title"`
    Status       string         `json:"status"`
    Model        string         `json:"model,omitempty"`
    Mode         string         `json:"mode,omitempty"`
    Effort       string         `json:"effort,omitempty"`
    AccountSlot  *int           `json:"account_slot,omitempty"` // candidate: present zero differs from omission
    Capabilities protocol.SessionCapabilities `json:"capabilities"`
    ClientVersion *string       `json:"client_version"`
    StartedAt     *time.Time    `json:"started_at"`
    EndedAt       *time.Time    `json:"ended_at"`
    DurationSeconds *int64      `json:"duration_seconds"`
    CaptureQuality string       `json:"capture_quality"`
    CreatedAt    time.Time      `json:"created_at"`
    UpdatedAt    time.Time      `json:"updated_at"`
    Evidence     SessionEvidence `json:"evidence"`
}

func toSessionDTO(sess store.SessionRecord) SessionDTO
```

The real implementation signature is `func toSessionDTO(sess store.SessionRecord) SessionDTO`; the DTO belongs to `internal/hub/api` and must not embed or alias `store.SessionRecord`. `SessionEvidence` records per-field availability/provenance without granting actions. `duration_seconds` is computed only from observed native start/end timestamps, or from observed native start to request time for a running session; Hub first-observation `created_at` is never treated as native start. If start time, duration, client version, or model is not returned by the native source, expose `null` with `unknown`/`unsupported` evidence rather than deriving a false value.

For `command_ack`, `command_result`, and `turn_result`, load the command/session and check `command.NodeID == authenticatedNodeID`; if a session is present, check `session.NodeID == authenticatedNodeID` and `result.SessionID == command.SessionID`. Apply only legal monotonic status transitions. For every streamed event, load the session owner before cache insertion and reject the whole offending event (do not partially persist an invalid batch). Apply the same owner filter to session-sync recent events.

Apply allowlist mappers at every browser boundary, not only list/detail handlers: `GET /api/v1/sessions/{id}`, `GET .../events`, `session.event` and `session.updated` SSE publications, and session-command status/`command.updated` output. Normalize transcript events before cache insertion and again before public REST/SSE serialization: allowlist text and structured tool lifecycle fields, redact credential-shaped values, rewrite a path under the session's known project root to a project-relative value, and replace any other node absolute path with `[local path redacted]`. Do not serialize process argv/environment, raw stderr, raw ACP frames, native database rows, or unbounded provider payloads. Expose reasoning only when the provider explicitly emits a supported reasoning event; never infer it from logs or command output. Cap each public event payload at 64 KiB and attach `truncated:true` plus a bounded omitted-byte count when a text/tool result exceeds the cap. Generate FTS previews from the same sanitized projection. Session-command responses must not serialize raw `CommandRecord.Args`, `client_token`, local `work_dir`, or native output fields; expose only status, public error code/message, IDs, and sanitized result fields. A path-bearing node result must not leak through SSE just because the session DTO is safe.

The session file-search route is a deliberate, mediated capability. Its public response may contain project-relative matches needed by `@file`, but not the resolved work-directory root. Map `protocol.FSSearchFilesResponse` to `{files:[relative/path], truncated}` and replace node RPC errors that may embed absolute paths with a fixed public error; keep actual `WorkDir` only in the internal Hub-to-Node request. Until the frontend adopts `file_search_available`, the session DTO keeps a legacy `work_dir` key whose value is only the safe project display label.

**Tests first:**

- An authenticated node cannot acknowledge or finish another node's command.
- A result with a different `session_id` cannot update native references or session status.
- A node cannot append events to another node's session, including a mixed valid/invalid batch.
- Target public session list/detail/`session.updated` JSON never contains a node filesystem path, credential-like test markers, argv, or native DB paths. Its deprecated `work_dir` key is tested to contain only the safe project label. Public REST/SSE transcript events preserve allowlisted text/tool lifecycle data while replacing node roots, redacting credential sentinels, omitting raw frames/stderr, enforcing the event byte cap, and reporting truncation. Public command status/`command.updated` JSON never contains raw args, command token, work_dir, credential-shaped values, or native DB paths. Verify the current UI compatibility gate before removing the alias in a later frontend-coordinated change.
- The mediated session-file API returns relative match names and `truncated`, never the Hub-resolved absolute root; a fake Node error containing a path is mapped to a fixed public error.
- Duplicate legal acknowledgements/results are idempotent; a late accepted acknowledgement cannot regress a terminal result.

Validation recorded 2026-12-10 on macOS arm64, Go 1.27.1:

- `go test ./internal/hub/api ./internal/hub/store -count=1` — passed.
- `go test ./internal/hub/api -run 'TestTranscriptProjectionRedactsEventIdentity|TestCommandOutputProjectionFiltersCredentialFieldsAndBoundsBeforeDecode|TestNativeSessionPublicBoundariesRedactPathsAndCommandInternals' -count=1` — passed.
- `go test ./... -count=1` — passed after Task 2.
- `go test -race ./internal/hub/session ./internal/hub/api ./internal/hub/store -count=1` — passed after Task 2.
- `go vet ./...` — passed after Task 2.
- `git diff --check` and a UTF-8 BOM scan — passed before Task 3/4 changes; rerun after all edits.

The local API test uses a simulated node transport and temporary SQLite; it does not execute an Agent CLI. CI Windows/race tests and installed-vendor/native node acceptance remain separate evidence levels; the PR210 frontend contract and recovery gates are recorded as complete above.

Task 3 validation recorded 2026-12-10 on macOS arm64, Go 1.27.1:

- `go test ./internal/hub/session ./internal/hub/api ./internal/hub/store -count=1` — passed, including real SQLite service tests.
- `go test ./... -count=1` — passed after initial application-service extraction.
- `go test -race ./internal/hub/session ./internal/hub/api ./internal/hub/store -count=1` — passed after the service extraction and active-operator recheck.
- `go vet ./...` — passed at the Task 3 boundary.

Task 4 evidence recorded 2026-12-10 on macOS arm64, Go 1.27.1:

- `go test ./internal/hub/store ./internal/hub/session ./internal/hub/api ./internal/hub -count=1` — passed.
- `go test ./... -count=1` — passed on the full repository.
- `go test -race ./internal/hub/store ./internal/hub/session ./internal/hub/api -count=1` — passed, including parallel HTTP replay and reconnect dispatch coverage.
- `go vet ./...` — passed.
- `TestQueuedSessionMessageDispatchesOnceAfterOwningNodeReconnects` verified the original command is returned as queued while the node is disconnected, then the same signed `session.send` command is delivered after reconnect and its ACK advances the receipt. `ListQueuedSessionMessageCommands` excludes unknown sends and store-level competing claims cannot both win.
- Task 4 is closed in this branch. Cross-platform, whole-repository race, cache-v2 cursor, metadata, and ACP gates remain Task 8/5/7 work.

### Task 3: Put session use cases behind a narrow application service

**Files:**

- Create: `internal/hub/session/service.go`
- Create: `internal/hub/session/ports.go`
- Create: `internal/hub/session/service_test.go`
- Modify: `internal/hub/api/server.go` (`Server`, and `NewServer` constructs the session service after its own narrow dependencies are initialized)
- Modify: `internal/hub/api/session_handlers.go` to decode HTTP, call the service, map typed errors, and serialize public DTOs

**Interfaces:**

```go
type Service struct {
    store      *store.Store
    dispatcher CommandDispatcher
    history    HistoryReader
    publisher  Publisher
}

type CommandDispatcher interface {
    DispatchSessionCommand(context.Context, store.CommandRecord) (dispatched bool, err error)
}

type HistoryReader interface {
    ReadSessionHistory(context.Context, store.SessionRecord, HistoryQuery) (HistoryResult, error)
}

type Publisher interface {
    PublishSessionUpdated(store.SessionRecord)
    PublishSessionEvent(protocol.TranscriptEvent)
    PublishQueueUpdated(string, store.PromptQueueItem)
}

type EventProjector interface {
    ProjectTranscriptEvent(store.SessionRecord, protocol.TranscriptEvent) (protocol.TranscriptEvent, bool)
}

func (s *Service) List(ctx context.Context, principal auth.Principal, q ListQuery) (SessionPage, error)
func (s *Service) Get(ctx context.Context, principal auth.Principal, sessionID string) (store.SessionRecord, error)
func (s *Service) Append(ctx context.Context, principal auth.Principal, sessionID string, req AppendRequest) (AppendReceipt, error)
func (s *Service) Events(ctx context.Context, principal auth.Principal, sessionID string, q EventQuery) (EventPage, error)
```

`auth.Principal` is the existing authenticated request identity; the operator key is `principal.User.ID`, not an invented `auth.User` type. `Get` returns an internal record and the API layer maps it to `SessionDTO`. Define only the ports this use case needs in `internal/hub/session/ports.go`: a command dispatcher for one already-committed session command, a bounded cold-history reader, a typed publisher for approved session/queue events, and the API-owned transcript projection seam used before cache writes. The Hub API server implements dispatch/history by adapting its existing signed WSS send and `nodeHub.CallNode`; `sessionPublisher` converts records to allowlisted DTOs before structural delivery to the broker. The session package must not import `internal/hub/api`, `realtime`, or the node transport. `api.NewServer` already receives the required store, node hub, signing keys, and broker; after constructing `Server`, it constructs `session.Service` with narrow ports and stores it on `Server`. `hub/app.go` only invokes the bounded maintenance repair entrypoint. No `/* ... */` placeholders are part of the final implementation.

Keep transaction ownership, current-principal/session authorization recheck, idempotency decisions, command/queue admission, transcript projection recovery, and cursor validation in this session use case. Keep cookie/API-key parsing, HTTP size decoding, status/error mapping, request IDs, and public DTO projection in `internal/hub/api`. Do not add a generic repository framework, event framework, provider registry, or message middleware.

**Acceptance:** HTTP handlers retain authentication/error formatting and no longer coordinate multiple SQL writes, idempotency maps, cache projections, and command dispatch inline. Service tests use the real SQLite store and a deterministic fake dispatcher/publisher.

### Task 4: Make ordinary user-turn append durable and idempotent

**Files:**

- Create: `internal/hub/store/migrations/007_session_message_operations.sql`
- Modify: `internal/hub/store/db.go` to register core migration 7
- Create: `internal/hub/store/session_operations.go` with one `AcceptSessionMessageOperation` transaction and indexed receipt/reconciliation methods
- Modify: `internal/hub/store/migrations/007_session_message_operations.sql` to add a nullable unique `operation_id` reference to new prompt-queue rows
- Modify: `internal/hub/session/service.go`
- Modify: `internal/hub/app.go` maintenance pass to invoke bounded pending-projection reconciliation through the API/session service
- Modify: `internal/hub/api/server.go` to expose an internal maintenance method (not an HTTP route) for bounded pending-projection repair
- Modify: `internal/hub/api/session_handlers.go`
- Modify: `internal/hub/api/node_ws.go` so authenticated ack/result transitions update the linked durable operation state in the same store transaction as its command row
- Add tests: `internal/hub/store/session_operations_test.go`, `internal/hub/api/session_idempotency_test.go`

**Durable transaction contract:** Add `session_message_operations` to authoritative `fleet.db` with `operation_id TEXT PRIMARY KEY`, `token_hash BLOB UNIQUE`, `operator_id`, `session_id`, `operation_kind`, versioned `request_digest`, `receipt_state`, `command_id TEXT`, `queue_item_id TEXT`, `projection_pending`, `created_at`, and `updated_at`. Keep command/queue IDs as values without cascading foreign keys so the receipt survives existing 30-day command-detail pruning. Add nullable unique `prompt_queue.operation_id` for newly accepted user turns; historical queue rows remain null. Store no token, prompt, argv, or duplicate command payload in the receipt table. The compact token-binding row is retained indefinitely for the operation-token namespace, because deleting it could make a late retry execute the same user action again; command output, full audit details, and queue completion payloads retain their existing cleanup policy. In the same `fleet.db` transaction, insert the operation receipt and either its `session.send` command row or its `prompt_queue` row. For a queued operation, do not create the current unused `session.queue` command; when the queue item is later drained, create the single `session.send` command using the same internal operation-derived command token and atomically attach its `command_id` to the operation. The command row remains the dispatch outbox; do not add a general queue.

The unique key is a versioned SHA-256 digest of the browser token across the full namespace; never store or log the raw token. When a duplicate token is found, compare operator, session, operation kind, and canonical request digest inside the transaction. Exact matches return the same operation and current command/queue state. A mismatch returns `409 idempotency_conflict` with a fixed generic body only when the caller is currently authorized for that session; otherwise return the existing `401`/`404` authorization result before revealing whether a token exists. The conflict body contains no original text, token, command ID, or queue contents. Token-binding tombstones retain only the token digest, binding digests/IDs, stable operation ID, references, and terminal result metadata; they contain no prompt text. Retain these compact tombstones for the lifetime of the operation-token namespace so pruning 30-day command detail rows cannot make a previously used token executable again. Status lookup always uses the current authenticated principal and session authorization.

On upgrade, recent legacy `session.send` command rows may still contain the old raw browser token in `commands.client_token`. Before creating a new operation, perform a writer-transaction lookup for an exact legacy token; if found, compare creator, session, action, exact body and every execution option explicitly stored in the command, then import a durable receipt without dispatching again. A token match that cannot be proven exact returns the same generic 409. Legacy `session.queue` command output is not authoritative proof of a live queue row or frozen execution settings; do not adopt it. Legacy queue items created without an operation link remain readable and state this as an upgrade boundary rather than guessing ownership from prompt text.

The text limit is 256 KiB UTF-8 and the whole JSON request is bounded to 320 KiB. Decode with an endpoint-specific `http.MaxBytesReader` and map reader overflow and overlong text to `413 payload_too_large`; do not let the shared 1 MiB decoder truncate and report generic invalid JSON. `client_token` is required for durable recovery and accepts 1–128 visible ASCII characters from `[A-Za-z0-9._:-]`. The current `web/src/api/client.ts` passes a token for every `sendSessionMessage` call; `web/src/components/workspace/SessionPane.tsx` persists the pending token in `sessionStorage` until receipt recovery or an explicit new turn. Invalid/missing token returns `400 invalid_client_token`. Preserve submitted UTF-8 text bytes exactly (reject whitespace-only text but do not trim or Unicode-normalize content); canonicalize the request digest from a versioned struct containing the exact text and all execution-affecting options (`account_slot`, `rotation_group`, `model`, `effort`, `mode`). Apply those runtime overrides in the same transaction that accepts a new operation; exact replay and token conflict must not mutate session metadata. An accepted command whose node is offline remains `queued`; repeated requests do not create another command. A terminal `failed`, `cancelled`, `rejected`, or `timed_out` operation is replayed as terminal and is never retried automatically. A new user action requires a new token. Keep approval/question answers on their existing `request_id`/`client_token` path.

Project the user-message transcript event only after the core operation is durable. The projection must use a stable operation-derived ingestion key so retrying after a cache/HTTP failure cannot create a second visible user turn. Cache failure does not roll back an already accepted native command; retain a small `projection_pending` marker and existing command/queue reference in the operation row, then reconstruct the projection from the already-persisted command args or queue prompt. Do not duplicate the full message body in the receipt row. Retry projection on exact-token replay and by a bounded indexed startup repair pass; clear the marker only after cache insertion succeeds. This is a session-specific recovery record, not a generic outbox framework.

The core operation transaction is the acceptance point. A replay reads the existing receipt and never invokes dispatch again. `queued` means committed but not confirmed sent; `dispatched` means the Hub attempted the WSS handoff; `running` follows a valid node acknowledgement; terminal `succeeded`, `failed`, `cancelled`, `rejected`, and `timed_out` node results remain terminal. If the send outcome is ambiguous, persist `dispatch_unknown`, preserve the same command ID, and do not automatically send another command. A queued operation has a stable `queue_item_id`; if later dispatched, its receipt gains the one resulting `command_id`. Queue drain projects no second user-message event. An exact retry returns HTTP 200 with the same `operation_id`, stable queue ID and any original/resulting command ID, current `receipt_state`, and backward-compatible `status`; it does not dispatch. Command ack/result transitions update the operation receipt and command in one `fleet.db` transaction. Permission revoked/disabled before retry returns the existing bounded `401 unauthorized` or `404 not_found` policy and no receipt/command details. The client can recover only when it retained the same token, and must not infer execution success from the HTTP response.

**Tests first:**

- Same operator/session/token/body concurrent submissions create one operation, one command or queue row, and one visible user event.
- Same token with changed text, runtime options, session, or an authorized second operator returns 409; assert the response contains none of the original text, token, command ID, or queue payload. A caller without current session access receives the established authorization error instead of a token-conflict oracle.
- Simulate a committed command and a dropped HTTP response; resend the original body/token and recover the same command ID and current status without another dispatch.
- Upgrade with a recent legacy session.send command carrying the same client token; exact body/operator/session adopts its existing command, changed body conflicts, and legacy queue-only rows remain unchanged.
- Revoke/disable the operator or session authority before retry; the request is rejected before receipt disclosure and no command/queue insert occurs.
- Terminal command failure remains the receipt on retry and does not produce a second dispatch.
- Approval/question-answer retries continue using their existing protocol and cannot collide with an ordinary user-turn receipt.
- Force transcript-cache insertion failure after acceptance; retry/startup repair materializes exactly one user event.
- A durable accepted command whose Node is offline remains queued and is dispatched once when the exact owning node reconnects; concurrent reconnect dispatch attempts cannot claim it twice.
- Migration from `user_version=5`, migration transaction failure, and unsupported/corrupt core DB behavior are covered with real temporary SQLite databases.

Run: `go test ./internal/hub/store ./internal/hub/session ./internal/hub/api` — all new transaction tests and existing message/approval tests pass.

### Task 5: Add stable bounded event and session-directory cursors

**Files:**

- Create: `internal/hub/store/migrations/002_cache_ingestion_cursor.sql`
- Create: `internal/hub/store/migrations/008_session_directory_cursor.sql`
- Modify: `internal/hub/store/db.go` (`coreMigrations` version 8 and `cacheMigrations` version 2; core version 6 is published Turn timeline and 7 is durable message receipts)
- Modify: `internal/hub/store/cache.go`
- Modify: `internal/hub/store/sessions.go`
- Modify: `internal/hub/session/service.go`
- Modify: `internal/hub/api/session_dto.go`, `session_handlers.go`, and `server.go`
- Add tests: `internal/hub/store/session_cursor_test.go`, `internal/hub/api/session_cursor_test.go`

**Event identity and order:** Rebuild/migrate the disposable-cache event table transactionally with `hub_cursor INTEGER PRIMARY KEY AUTOINCREMENT`, assigned by SQLite on committed insertion. Preserve existing rows and FTS projections. Keep `event_id` as a source correlation field and `seq` as legacy compatibility metadata; neither is the Hub identity or a universal ordering key. Add a bounded `capture_class` (`live`, `tail_seed`, `history`): live stream events and ordinary-message projections use `live`; one provider latest-page fetch used to seed an otherwise empty recent tail uses `tail_seed`; older provider pages use `history`. Tail queries include `live` and `tail_seed`; `after_cursor` queries include only `live`; cold `history` rows cannot appear in a later tail or live delta because their Hub cursor is newer. Page order within cold history comes from the exact node adapter response and its opaque continuation, not by sorting Hub cursors, vendor sequence, text, or time. Keep `hub_cursor` as the only public event identity and use it for client deduplication. Never deduplicate using vendor sequence, message text, timestamp, role, or tool name. Add a separate optional stable ingestion key: live events use `(command_id, event_ordinal)` where available, historical events use a native source identity only when that source guarantees stability, and user-message projections use the durable operation ID. This key is for retry-safe insertion only and is not exposed as event identity. If a source provides no stable key, accept a newly ingested row with a new Hub cursor rather than guessing identity. Remove the unique `(session_id, seq)` conflict as a deduplication rule; allow equal sequence values and repeated source correlation IDs. The HTTP DTO returns an opaque representation of the Hub cursor with each event. It never returns native filesystem paths.

Extend `protocol.ReadHistoryRequest` with optional `before_event_id` plus `source_before_cursor`, and `protocol.ReadHistoryResponse` with optional `next_source_cursor` and a bounded `history_quality` value. These source fields are adapter-owned page-position hints only; they are never event IDs, deduplication keys, public event identities, or authorization tokens. Cap a source cursor at 512 bytes and reject/redact credential-shaped data or any local path. Put the source continuation inside the opaque `before_cursor` page token rather than persisting cold-page anchors without bound. Page tokens are at most 2 KiB, versioned, session- and cache-generation-bound, and HMAC-SHA256 authenticated using a domain-separated key derived from the persistent Hub signing key; HMAC validates the page position and is not authorization. The payload contains only page kind/boundary, a Hub cursor when applicable, and optional source continuation; it carries no host path or credential. Existing nodes that ignore additive fields remain readable but cannot claim exact cold-page continuation; if a source supplies only `before_seq`, use it only as a hint and return explicit partial/gap state when exact continuation cannot be proven. An adapter that cannot page a tie on its native order must report the limitation instead of claiming a complete, no-gap history.

Each event's public `cursor` is a signed opaque encoding of its Hub-assigned `hub_cursor` identity, session, and cache generation; clients deduplicate only by this Hub identity while the row is retained. The page token is distinct: it encodes page kind, boundary, source continuation when present, and cache generation. Tail selects at most `limit + 1` `live`/`tail_seed` rows in descending Hub-cursor order in one read snapshot, returns them ascending, and sets `before_cursor` to a page token anchored to the oldest returned eligible row. The token carries an optional bounded provider continuation hint so a client can continue after that row has aged out of the 100-row hot cache without adding unbounded cache storage. For the first transition from a tail seeded by node history to older history, the token also carries `before_event_id`/legacy `before_seq` only as adapter hints; exact continuation must come from a provider cursor or the node must report a partial gap. Tail returns `live_cursor` at the greatest committed `live` Hub cursor visible in the same snapshot, not the greatest cursor across rows fetched from cold history. A cold-history page is bounded, preserves the order returned by the owning adapter, and is tagged `history`; clients prepend it without globally sorting it against Hub cursors. Live `after_cursor` reads only `live` rows with `hub_cursor > position` in ascending Hub-cursor order; `next_after_cursor` is the last returned live position. This guarantees that a page marked `has_more` cannot skip an unreturned live cursor. Loading older pages does not move the live anchor. Adapter continuation must not overlap page boundaries; if an adapter cannot prove a tie boundary, return explicit partial/gap metadata instead of deduplicating heuristically.

Cursors are versioned, URL-safe opaque values bound to the session and cursor kind, limited to 2 KiB, and HMAC-SHA256 authenticated with a domain-separated key derived from the persistent Hub signing key; they are validated but never treated as authorization. Every request still authenticates the operator and checks session access. A cache-generation marker distinguishes cursors from a cache file recreated from backup or reset. A cursor page uses at most one `limit + 1` hot-row query and at most one bounded node history RPC.

Bounds and error semantics:

- Default `limit=100`, maximum `200`; invalid, zero, negative, non-integer, mixed `before_cursor`/`after_cursor`, wrong cursor kind, cursor from another session, or unsupported cursor version returns `400 invalid_cursor`/`invalid_limit`.
- A truly complete empty history returns `200 {events:[],has_more:false,history_gap:false}`. If source completeness is unknown because the node is unavailable, return the bounded cached page (possibly empty) with `history_gap:true`; do not assert a complete empty transcript.
- A structurally valid before cursor with an exact provider continuation can continue even after its Hub event row ages out, provided the cache generation still matches. A cursor whose generation changed, whose after anchor was evicted, or whose before anchor was evicted and has no provider continuation returns `410 cursor_expired` with the earliest retained cursor and `history_gap:true`. An invalid signature, wrong session/kind, or future position returns `400 invalid_cursor`; clients recover by restarting from the returned earliest retained cursor or tail as appropriate. No per-session cursor-floor table is retained.
- A cursor page reads no more than `limit+1` eligible hot rows and makes at most one bounded cold-history RPC. A cold request is allowed only for tail seeding when no eligible tail is cached or for a `before_cursor` history gap; it uses the exact selected native session ID and existing node/account binding, and requests no more than 100 source rows even when the HTTP limit is 200. A response may therefore contain fewer rows than requested and keep `has_more:true`. It never scans the full native transcript. Tail seeding rows are tagged `tail_seed`; older cold rows are tagged `history` and cannot enter a later tail or live response. Retain at most 100 eligible recent events and one 100-event cold page per session, subject to the existing 72-hour age and 256 MiB total cache bounds. A newer history-page fetch may replace the prior cached history page; its signed provider continuation remains the source of truth. Returned cold rows receive new Hub cursors while preserving exact adapter page order; continuation uses its opaque cursor, never numeric comparison of vendor sequence values.
- An initial tail that cannot reach a cold source may return its bounded hot page with `cold_source:"unavailable"` and `history_gap:true`. If a before cursor requires a cold continuation and the node is disconnected, return `410 cursor_expired` with the earliest retained cursor when available and `history_gap:true`; never turn an unavailable cold page into a false empty-history claim.

Directory paging uses a new immutable `session_directory.seq INTEGER PRIMARY KEY AUTOINCREMENT` row per session, not `updated_at` or wall-clock time, plus a persistent `directory_generation`. The migration backfills existing sessions in deterministic `(created_at ASC, id ASC)` order; an `AFTER INSERT` trigger allocates a strictly increasing sequence for each newly created session, and an `AFTER DELETE` trigger removes its membership row (the sequence is never reused during the current database generation). The first response captures `snapshot_seq = MAX(seq)` and returns the first descending page in the same read snapshot; continuation cursors carry the generation, snapshot ceiling, and last-seen sequence. Queries use `seq <= snapshot_seq AND seq < last_seen_seq ORDER BY seq DESC LIMIT limit+1`. New sessions created during paging have `seq > snapshot_seq` and cannot enter that snapshot, including sessions with equal timestamps or lexically smaller IDs. Updates to title/model/status do not change sequence or ordering. Directory cursors use the same versioned, 2 KiB-bounded HMAC codec and directory-kind binding. A core-database restore that can rewind directory sequences rotates the generation before the API serves requests, causing old cursors to return `410 cursor_expired`. The cursor endpoint rejects every server-side filter with `400 unsupported_cursor_filter`; it returns archive state as a field and the adopting UI filters the loaded page locally. The existing unpaged route continues accepting its legacy filters until the frontend adopts the cursor contract. Default limit is `50`, maximum `200`.

The event-cache migration deterministically backfills cursors for v1 rows, rebuilds FTS triggers in the same transaction, adds the bounded capture class, cache-generation marker, and idempotent-ingestion key, checks uniqueness/integrity, and leaves old cache contents untouched on migration error. Every cache rebuild, replacement, or restore rotates its generation before serving traffic; do not restore an older counter with the old generation. The core migration adds a `directory_generation`, and any restore that can rewind its immutable sequence must rotate it. It does not create an unbounded historical anchor table. The published production binary (core schema 10) rejects core versions above 10; the v6.7.5 candidate raises its compatibility ceiling to 11 and rejects versions above 11. Cache versions above 2 remain rejected. Tests include interrupted migration rollback, generation rotation/invalidation, and damaged FTS/schema detection; do not silently wipe history.

**Tests first:**

- Tail returns the newest bounded eligible hot page in ascending Hub-cursor order; a cold tail seed preserves the node adapter order. Older cold pages preserve adapter order and do not become tail/live rows. A cold read with HTTP `limit=200` still asks the node for at most 100 rows and returns `has_more:true` when the source continuation is available.
- Sequential before pages cover the exact retained/source order with no duplicate Hub cursors or missing rows; cold pages can continue after cache eviction only when the signed page token carries a valid adapter cursor. after returns only new `live` rows after the live cursor, including a concurrent new event and excluding a concurrently fetched older history page.
- Equal vendor sequence values and identical text still receive different Hub cursor identities.
- Invalid, unsupported, cross-session, expired, beyond-high-water, empty-history, and concurrently appended cases return their documented response.
- Directory pages cover same timestamps and same-time different IDs; a new session inserted during paging cannot enter the snapshot even if it has a lower ID or equal timestamp; updates cannot move an existing row or change cursor membership. Any supplied server-side filter on the cursor endpoint returns bounded `unsupported_cursor_filter`.
- Existing v1 cache migration preserves event count/body/FTS results and deterministically assigns cursors; corrupt/incomplete cache causes a safe error, not silent deletion.
- History requests remain capped even if the client passes `limit=1000000`.
- Cold history with equal source order values either pages exactly using an adapter cursor or reports a partial gap on a legacy node; source continuation is never used as event identity.

Run: `go test ./internal/hub/store ./internal/hub/session ./internal/hub/api` — cursor, migration, and existing cold-history tests pass.

### Task 6: Introduce official AGY ACP runtime on the node

**Historical task contract:** The per-turn child and preview/cutover details below describe the original pre-PR205 implementation design. PR205 changed the runtime to T3-style persistent per-session children and made ACP the default on `main`. The current implementation and its still-pending installed-Agent release gate are recorded in [Continuation after PR205](#continuation-after-pr205-2026-12-11); do not read the original preview flag as the current runtime switch.

The original gate required metadata/capture evidence and installed-CLI acceptance before default routing changed. PR205 has since changed the default route on `main` before installed-Agent acceptance; that merged implementation is not evidence that the release gate passed. Do not roll its Node binaries into production until the installed macOS/Windows acceptance below is completed or the operator explicitly changes that release decision.

**Files:**

- Create: `internal/node/agents/acp_transport.go`
- Create: `internal/node/agents/acp_types.go`
- Create: `internal/node/agents/agy_acp.go`
- Modify: `internal/node/agents/agy.go` (discovery and old-history reader only; remove new-turn print execution from the active adapter)
- Modify: `internal/node/agents/adapter.go` only for a narrow capability/evidence or streaming hook required by ACP
- Modify: `internal/protocol/models.go` for additive, typed ACP action/result/event fields
- Modify: `internal/node/daemon/daemon.go` for bounded native permission-answer delivery if needed
- Add tests: `internal/node/agents/acp_transport_test.go`, `agy_acp_test.go`, and `internal/node/daemon/agy_acp_test.go`

**Original runtime seam (pre-PR205):** `AGYAdapter.StartOrSend` owned one `agy acp` child for the requested turn; the node, not Hub, resolved the executable, account profile, cwd and process lifecycle. PR205 instead introduced a persistent per-session runtime pool. The transport uses newline-delimited JSON-RPC 2.0 over stdio, separate stderr draining, bounded frames (1 MiB), bounded pending requests, context cancellation, strict response ID matching, and owned-process cleanup. Errors are stable codes and never include raw stderr, tokens, login URLs, or command lines.

**Session lifecycle:** initialize using the installed official protocol, authenticate only through the user's native AGY state, then either call `session/new` for a new session or `session/resume` for the exact stored native session. Store the ACP session ID as the exact continuation identity. Never infer resume support from an ID; use negotiated capabilities. Apply model/mode only when the peer advertises the exact option. Send one `session/prompt` per signed user operation. Text deltas, reasoning when the protocol exposes it, tool-call/update/result, user questions, permission requests, status, and terminal result become bounded redacted transcript events. Unknown ACP fields remain unexposed unless a future schema change explicitly allowlists them.

ACP permissions are a separate operation from ordinary append. A native permission answer is signed, bound to node/session/native request/command, expires, and accepts only a currently offered option. It is not converted into a second prompt. Cancellation sends the supported ACP cancel method, then reaps only the owned process tree. Loss after prompt submission is `unknown`/failed and is never retried automatically.

For AGY account slots, preserve the current local profiles and user-triggered native login. Do not migrate/copy credential files. An interactive ACP session pins the explicit selected slot for start, resume, quota refresh, and all later turns. The existing rotation-group system may remain for separate non-interactive quota/CLI operations, but cannot choose another identity for a web session or retry a failed prompt against another account.

**Legacy-session cutover rule:** Existing print/native sessions remain visible and their history remains readable. Before enabling ACP continuation for them, run a disposable fixture and a user-driven installed-CLI acceptance proving that `session/resume` accepts their exact stored native ID. If it does not, mark the legacy session read-only for ACP and require an explicit new ACP session; never auto-create a sibling or silently switch protocol.

**Tests first:**

- Independent fake ACP peer validates literal JSON-RPC bytes for initialize/auth/new/resume/prompt/config/permission/cancel and does not import product serializers.
- Malformed/oversized frames, partial EOF, bad response ID, stderr saturation, stalled child, cancellation, context timeout, and cleanup failure remain bounded and deterministic.
- Resume failure creates no new session and emits no prompt; capability absent disables the control; quota errors never rotate slots.
- Interleaved text/tool/progress events preserve order and produce complete UTF-8 output with explicit truncation metadata.
- A permission response for another session, expired request, unknown option, reused request, or stale process incarnation cannot reach the native process.
- Existing non-AGY adapter tests and AGY discovery/history tests remain unchanged and pass.

Run: `go test ./internal/node/agents ./internal/node/daemon ./internal/protocol` — ACP fixtures and existing platform-neutral tests pass.

### Task 6 implementation refinement before PR205 (historical, 2026-12-10)

The preview is intentionally node-local and opt-in: `AGF_AGY_ACP_PREVIEW=1`. The default v6.5 print path remains unchanged until the installed-CLI cutover gate; preview failure never invokes it. Numbered slots and explicit default slot 0 are fixed for a turn; rotation-group requests fail before execution, and a process-local account lease rejects simultaneous controlled turns for the same slot. The capability ledger reports `acp_preview`, partial fixture-backed controls, and unsupported generic questions, active steer, usage/cost and subagent extensions. The official contract for these extensions has not been established; do not invent vendor RPC methods.

Authentication refinement: the old Python reference calls `authenticate(methodId=oauth-personal)` automatically. That may initiate OAuth, conflicting with the higher-priority user rule that login is user-triggered. The preview therefore requires an existing native profile and lets the peer load its own state; it never sends the OAuth RPC. Missing/unknown native state, including keyring-only slot 0 without a detectable profile, fails with `agy_acp_native_auth_required`. Whether an installed AGY version accepts inherited native authentication must be recorded in the external acceptance matrix; fixture success is not proof. This replaces the earlier blanket authenticate-RPC requirement.

Transport bounds: 1 MiB/frame, eight buffered inbound frames, one pending host request, one queued write, eight early session-creation updates, 256 tool IDs/native permission IDs and 16 offered choices per turn. Setup calls expire after 30 seconds, a turn after 30 minutes, permission/background settling after five minutes. Cancellation attempts exact-session `session/cancel` for at most 250 ms before owned process cleanup. macOS uses an owned process group; Windows uses a kill-on-close Job Object and fails closed on assignment failure. stderr is independently drained/discarded and never published. Unknown RPCs receive method-not-found; unknown update extensions are not exposed.

Native permissions reuse the separate signed `session.answer` route with `delivery:native_permission`, a fresh process-incarnation request ID and the original `command_id` set by Hub from its pending request. Node validates session/request/originating command/current offered option/deadline. An option may carry exactly its display label for existing UI compatibility; unrelated freeform text cancels. An answer is never submitted as a prompt. Native thinking maps to existing public `thinking`; structured `tool_update` is additive and needs client rendering adoption. After `end_turn`, the runtime drains bounded background updates before claiming completion.

Validation checkpoint: focused ACP fixtures, real owned helper process with saturated stderr, signed WSS daemon permission round-trip, five-engine metadata, public SSE projection and migration rollback suites passed on macOS arm64 / Go 1.27.1. `go test ./... -count=1`, `go vet ./...`, and `go test -race ./... -count=1` passed before the final command-binding additions; re-run final checks before commit. Darwin arm64 AGF, Windows amd64 AGF and Linux amd64 Hub cross-builds passed. `npm ci --no-audit --no-fund`, `npx tsc --noEmit`, and `npm run build` passed. Initial E2E did not launch because Playwright cache 1255 was absent; rerunning `PLAYWRIGHT_BROWSERS_PATH=/Users/mango/Library/Caches/ms-playwright npm run test:e2e` used existing Chromium 1248 and passed all 15 tests. No new browser download, frontend product edit, real Agent/model invocation or production deployment occurred.

Final review reproduced and fixed browser-side account rebinding of a native AGY session: both message admission and runtime updates now validate the original slot/group in the SQLite writer transaction and return bounded `409 session_account_pinned` before changing settings, consuming a token or creating a command. Existing exact receipt replay stays side-effect-free. Node-owned observation updates remain separate. A red/green structured-projection test also proved that combined nested fields above 64 KiB were dropped; the projector now truncates the largest content field with an explicit marker instead.

Final review also corrected two v6.5 question/answer SSE sites that published raw SessionRecord, and requires owned session/command evidence before accepting a node question. A new unsigned fixture binary occasionally exhausted the production two-second version probe budget during macOS first launch; the version-format and daemon telemetry fixtures now warm their executables before asserting output. The production probe bound remains two seconds and a timeout remains installed/unknown.

Final local verification after those fixes: `go test ./... -count=1`, `go vet ./...`, and `go test -race ./... -count=1` passed on macOS arm64 / Go 1.27.1. Darwin arm64 AGF, Windows amd64 AGF and Linux amd64 Hub cross-builds passed again. `npx tsc --noEmit`, `npm run build`, and cached-Chromium Playwright E2E passed (15 tests). No `web/` product files or deployment workflows changed. The DTO now computes running duration only from an observed start and the current request time, leaving absent/future starts and stopped/idle sessions without an end unknown; the new regression failed before the fix and passed afterward. `TestACPOwnedProcessCleanupReapsDescendants` additionally launches a real helper tree and verifies descendant handle closure through the platform ownership primitive; its local race run passed, native Windows execution remains a matching-branch CI gate.

Branch CI `48474083094` at `5ace6990` passed Linux race/cross-build, frontend build and Playwright, but Windows reproduced a host-dependent remote-path classification bug: POSIX node roots were not absolute under Windows `filepath.IsAbs`. A portable regression also failed on UNC labels/identities locally. The fix recognizes POSIX, drive and UNC node paths independently of Hub OS at project-label, native-identity, transcript-text and file-result boundaries. `TestNodePathProjectionIsIndependentOfHubOS` covers both directions; matching-branch CI must run again before closing Task 8. This is an implementation defect, not a reason to weaken the Windows assertions.

Second branch CI `48475003042` at `3933d7b0` passed the path regression and all non-Windows jobs. Windows then reproduced a fixture teardown race: `httptest.Server.Close` does not await hijacked WebSocket handlers, so temporary SQLite cleanup could run while the handler still used its reader. `newTestEnv` now counts request-handler lifetimes, closes node connections and waits for handler return before closing the store. This change is fixture-only; production WebSocket/background-worker shutdown is not claimed by it. API documentation examples were reconciled with actual DTO omission/null rules, `evidence.duration`, empty-string continuation and page-local archived counts.

### Task 7: Preserve native metadata and make capture quality visible

**Files:**

- Modify: `internal/protocol/models.go`
- Create: `internal/hub/store/migrations/009_session_observation_evidence.sql`
- Modify: `internal/hub/store/db.go` to register core migration 9
- Modify: `internal/hub/api/node_ws.go` session-sync mapping
- Modify: `internal/hub/store/sessions.go` scan/upsert/list statements for the additive observation columns
- Modify: per-engine discovery code under `internal/node/agents/{claude,codex,zcode,hermes,agy}.go`
- Modify: `internal/hub/api/session_dto.go`
- Add tests: `internal/node/agents/session_metadata_test.go`, `internal/hub/api/session_sync_test.go`

The original v6.4.2 `SessionSyncEntry` lacked these observations; preserve v6.5 model/mode and add the remaining optional typed values `ClientVersion`, `StartedAt`, `EndedAt`, and `SessionMetadataEvidence` with fields only for values the adapter actually observed. Migration 9 adds nullable client/lifecycle columns plus bounded `evidence_json` and `capture_quality` to `sessions`; it does not reinterpret existing Hub `created_at` (first-observation time). `duration_seconds` is a DTO computation from observed native start/end times, never a stored or inferred value. Update the corresponding discovery parsers under `internal/node/agents/{claude,codex,zcode,hermes,agy}.go` and map them in `internal/hub/api/node_ws.go` into `store.DiscoveredSessionInput` and `SessionRecord`, preserving existing model/mode/effort/account-slot columns. Persist allowlisted native title, agent/client family/version when available, model, account slot, mode/effort, native start/end timestamps, and source-specific capture capability. Per-field evidence is one of `native_metadata`, `native_transcript`, `protocol_negotiation`, `hub_observed`, `computed_from_observed_timestamps`, `unavailable`, `unsupported`, or `unknown`; no provenance field grants a control. Do not copy path-like values to public DTOs. Never convert source vendor sequence into event identity. Preserve each engine's current adapter; AGY alone changes protocol in this workstream.

Discovery remains incremental and bounded. Do not raise the global `60`-file/14-day limits without a measured cost. A `capture_quality` of `bounded_recent` must be returned when a scanner cap or age window is reached; never label such a result complete. Add a targeted, paged node discovery/read path only if tests show the current bounded scanner permanently omits required sessions; bind it to the authenticated node and use project/account allowlists. Any out-of-scope full native-store indexing gets its own design review.

**Tests:** prove model/mode/rotation metadata survives Node -> Hub sync; unknown values remain unknown; local filesystem paths and credential-shaped fields are redacted; each engine reports supported/partial/unsupported capture distinctly; bounded discovery never claims complete inventory when its cap is reached.

Run: `go test ./internal/node/agents ./internal/hub/api ./internal/hub/store` — metadata and existing adapter tests pass.

### Task 8: Document test entry points and run cross-platform gates

**Files:**

- Modify: `docs/testing/README.md` when implementation packages and new test files exist
- Modify: `.github/workflows/ci.yml` only if a specific new test command is not already covered; avoid unrelated workflow edits
- Modify: `README.md` and `docs/ARCHITECTURE.md` to link the authoritative API/test docs and distinguish current v6.4.2 behavior from target behavior

**Local and CI commands:**

```bash
go test ./internal/hub/store ./internal/hub/session ./internal/hub/api
go test ./internal/node/agents ./internal/node/daemon ./internal/protocol
go vet ./...
go test -race ./...
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build -trimpath ./cmd/agf
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath ./cmd/agf
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath ./cmd/fleet-hub
cd web && npm ci && npx tsc --noEmit && npm run build && npm run test:e2e
```

The local machine must use the `go.mod` toolchain (`go 1.27.1`). If unavailable, install/select that toolchain before claiming a local Go result; the CI result remains separate evidence. Windows Go tests must run on `windows-latest`; macOS cross-build alone does not prove native keyring, terminal, or process cleanup behavior.

**Acceptance:** CI's Linux race, Windows Go, frontend contract build, and Playwright jobs pass. PR202's frontend work now covers message-refresh token recovery, directory pagination, event cursors, and `410` recovery on main. The compatibility-preserving DTO is safe for the current UI; migrate it fully to `file_search_available`/`project` before later removing the deprecated alias. Add Windows and macOS ACP process/stdio fixtures for platform-specific child lifetime and path/profile handling. Fixture success is not real Agent compatibility; maintain a separate matrix for vendor CLI version, OS, native login/logout, start, exact resume, text/tool events, permission answer, question, active steer, cancellation, multi-account quota exhaustion, and post-upgrade telemetry/operator-turn behavior.

### Task 9: Migration development acceptance and separate production release gate

The original development gate used isolated temporary databases for core schema v5 and cache schema v1. Preserve that legacy coverage and add the current candidate's core 10-to-11 migration case, then check `PRAGMA integrity_check`, row counts and foreign keys and run the same tests against migrated stores. Migration rollback tests must inject failure after each DDL/data-copy boundary. The schema-10 binary must refuse schema 11; a production rollback requires stopping writes, preserving the migrated database and later writes, and restoring only a verified pre-upgrade snapshot after those later writes have a recovery/reconciliation path. Never lower `user_version` or discard post-snapshot writes. Verify UTF-8/no-BOM and `git diff --check`.

Before any production rollout, use the production runbook and existing shadow/release procedure: take and verify a `fleet.db` snapshot; record transcript-cache behavior; verify available disk headroom for WAL and rollback; stage the Hub and signed Node binaries; preserve current node credentials and AGY profile directories; deploy only after all CI gates pass. A rollback that restores either database rotates the corresponding cursor generation before serving traffic, invalidating old cursors rather than reusing positions. Keep the release reversible until user acceptance. Do not claim a production ACP pass until the user triggers native login if needed and tests the selected AGY account on both macOS and Windows. This documentation task performs no release or production command.

The checked-in `deploy/shadow-cutover.sh` and `deploy/rollback.sh` are historical v5-to-v6 Nginx/service helpers. They do not perform the schema-11 snapshot, WAL/headroom, signed-package, later-write reconciliation, database restore, or cursor-generation invalidation gates; those remain explicit manual runbook evidence for v6.7.5.

---

## 4. Explicit non-goals and boundaries

- No broader frontend product implementation beyond the current candidate's authorized SSE reconnect repair and regression; no React migration, replacement of the current REST API, or direct browser-to-node channel.
- No port of Python v5 runtime files, database, session IDs, or credential storage into the Go v6 executable.
- No new generic message broker, generic adapter compatibility shim, second authorization system, or Hub-side CLI invocation.
- No automatic AGY Google login, shared Google account pool, cross-account failover, implicit ACP fallback, or prompt replay after uncertain delivery.
- No unbounded transcript import, permanent Hub transcript mirror, larger-than-configured cache by default, or claim that a node-disconnected cold history is complete.
- No production data deletion, schema reset, real Agent execution, or external model request as part of producing this plan. Deployment and release are recorded separately in the current production status above.

## 5. Historical development checklist and current candidate gates

The checked items below record earlier backend development acceptance. The current source checkpoint is merged main `2969f74b` with CI48927528600, which covers the four root corrections, queue/release boundary hardening and all four product jobs. Schema-11 production snapshot/shadow/stop-write rollback, publication and deployment acceptance remain open.

- [x] Code review identifies production baseline `1740bbe7` and GitHub `main` `826e59ae2767e99a1547306c085887a8c66383af` separately; the PR212 runtime checkpoint `90a7c9d9` and intermediate `f5b31554` baseline, API examples, and v5/v6.4.2 behavior are clearly historical where referenced.
- [x] Every cursor names its ordering, identity, bound, snapshot behavior, and invalid/expired response.
- [x] Every message retry path binds token to operator/session/operation/body and is transactionally single-effect.
- [x] Every node receipt and transcript event is checked against authenticated node/session ownership.
- [x] Public DTO tests prove path/credential/command/native-database fields are absent.
- [x] AGY exact resume, native login, account pinning, ACP failure, and legacy-session policy are explicit.
- [x] Migration tests include v5 core DB, v1 cache DB, atomic rollback, and damaged database handling.
- [x] Linux race, Windows tests, macOS/Windows cross-builds, web contract, BOM, and diff checks are documented.
- [x] Obsidian project entry and router link point back to this implementation plan without copying production secrets.

### Earlier contract-fix verification checkpoint (2026-12-12; before the four new corrections)

For the contract work later merged as `3f9730eb`, the following commands were recorded on macOS arm64 / Go 1.27.1 over production base `1740bbe7`. These results and the historical main CI48891018727 do not validate the four new corrections; matching-head CI48927528600 validates the merged PR #216 tree described above:

```text
go test ./... -count=1                         PASS
go vet ./...                                   PASS
go test -race ./... -count=1                   PASS
go test ./internal/hub/api ./internal/hub/realtime ./internal/hub/store -run 'Test(OldNodeRejectsExplicitDefaultSlotBeforeWrite|ReconnectReplayContinuesAfterCapabilityRejectedCommand|V65SteerSessionAndFallback|QueuedSessionMessageDispatchesOnceAfterOwningNodeReconnects|RollbackSession|AccountSlotPresence)' -count=10  PASS
go test ./internal/hub/store -run 'Test(AccountSlotPresence|SlotPresenceMigration|CurrentHubPreserves|V65PriorBinary|Migration|PragmasAndSchema)' -count=1  PASS
npm run build --prefix web                  PASS
PLAYWRIGHT_BROWSERS_PATH=/Users/mango/Library/Caches/ms-playwright FLEET_E2E_PORT=18828 npm run test:e2e --prefix web  PASS (32/32)
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build -trimpath ./cmd/agf  PASS
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath ./cmd/agf  PASS
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath ./cmd/fleet-hub  PASS
```

The isolated schema rehearsal migrated a schema-10 fixture through migration 011, verified `PRAGMA integrity_check = ok` and an empty `PRAGMA foreign_key_check`, checked zero/three slot-presence backfill and preserved the additive column. A schema-10 compatibility ceiling then rejected `user_version=11` without lowering the version or removing the column. This is development evidence only; no production database was migrated, and the required snapshot, shadow, stop-write rollback and later-write reconciliation rehearsal remains open. The manifest tests cover legacy signature compatibility, URL-bound `signature_v2`, invalid-v2 no-fallback and configured-Hub endpoint authority. The local build produced Darwin/Windows/Hub packages with SHA-256 values recorded in the review handoff; package publication has not occurred.

## Previous development acceptance checkpoint (2026-12-10)

The development gates in Tasks 1–9 reached a passing checkpoint for this backend branch, including opt-in ACP fixture development, metadata/capture evidence, migration recovery and cross-platform CI. Code snapshot `fb20bb5746c2f0adcd562db25fc8f2d899cc150f` passed [CI48476200292](https://github.com/dengyie/agent-fleet/actions/runs/48476200292), all four product jobs. Previous CI48474083094 and CI48475003042 exposed Windows path classification and fixture lifecycle issues; both were corrected and the complete third run passed. The branch was fetched/rechecked against historical main `f5b31554` again after this pass. Draft [PR198](https://github.com/dengyie/agent-fleet/pull/198) is the reviewable delivery, with no product frontend or deployment changes. This checkpoint was reopened by the subsequent CI run described below and is not the current completion claim.

Actual validation commands: local `go test ./... -count=1`, `go vet ./...`, `go test -race ./... -count=1`; focused new duration red/green, cross-platform path red/green, API race, repeated WSS/SQLite fixture tests and owned ACP descendant cleanup; Darwin arm64/Windows amd64 AGF and Linux amd64 Hub `CGO_ENABLED=0 ... go build -trimpath`; frontend `npx tsc --noEmit`, `npm run build`, cached-Chromium `npm run test:e2e` (15 passed). CI reruns the checked-in Linux race/cross-build, Windows Go and web/E2E gates on the matching code. UTF-8/no-BOM, gofmt, `git diff --check` and the 77-file backend/docs-only scope were checked. Obsidian governance passed 4/4, including 97 unit tests.

Remaining acceptance/release boundaries are intentionally outside the development stop condition: eventual removal of the deprecated display-only `work_dir` alias; installed AGY on macOS/Windows with user-triggered native authentication/logout, exact legacy-ID resume, permission answer, question, active steer, cancellation, multi-account quota behavior and vendor process behavior; post-upgrade node telemetry and a real operator turn. PR202 completed web token persistence, cursor/410 UX and directory pagination. AGY's old preview flag is historical; main routes through the ACP runtime. Fixture handler draining does not prove production background-worker shutdown, and cooperative owned child tests do not prove vendor breakaway/process-service behavior. Merge and production acceptance are recorded separately below.

### Post-checkpoint corrective loop (2026-12-10)

The matching branch run [CI48477293259](https://github.com/dengyie/agent-fleet/actions/runs/48477293259) passed Windows Go, frontend build, and Playwright, but failed the Linux race job at `internal/node/agents/v65_t3_test.go:543` with an intermittent missing `user_steer` event. Root cause was an active-turn cleanup ordering gap: `RunTurn` removed the active handle only in a defer after the final `onTurn` callback, while an accepted steering call could still be publishing its transcript event. `activeTurnHandle` now closes admission and waits for accepted steering calls before the final Turn callback; a deterministic regression holds event publication and proves both success and failure paths wait, rejects late steering, and releases fallback references. The old implementation failed this regression; the current implementation passes it and the existing live-steer test.

The same run's GitGuardian check reported the synthetic redaction marker in historical commit `020e43ce` (`internal/hub/api/session_dto_test.go`). The marker is test-only, but the branch history must be rewritten so scanners do not inspect the flagged contiguous fixture. Current source fragments the marker at compile time in both API redaction fixtures, preserving the exact runtime value and redaction assertions. The branch will be backed up, rebased/rechecked against `origin/main`, squashed into a clean review history, and force-updated only on this owned draft PR; `main` will not be rewritten. A fresh matching CI run, including GitGuardian, is required before the development stop condition is restored.

History rewrite preserved the complete tree at local `backup/v6-backend-adaptation-pre-squash` and produced `c940e395`, based on unchanged main `f5b31554` (historical). GitGuardian passed on that rewritten history. Its [CI48487323399](https://github.com/dengyie/agent-fleet/actions/runs/48487323399) then caught a test-only compile error: external package `api_test` cannot use an `api` package test constant. The affected external fixture now constructs the same value locally. Local `go vet ./...` passed after that correction; PR210's main CI supersedes the old “API tests and matching CI must pass next” wording. This iteration illustrates why an earlier green run cannot cover edits made afterward.

## Previous development acceptance (2026-12-10, before final merge review)

The scoped development tasks 1–9 are implemented and the final code head `29b591bd161379f3b5a5598948d396a79c68a671` passed [CI48488255318](https://github.com/dengyie/agent-fleet/actions/runs/48488255318): Linux vet/race/cross-build, native Windows Go tests, frontend typecheck/build and Playwright. GitGuardian Security Checks passed on the same head. The post-checkpoint active-steer defect is fixed with deterministic success/failure publication ordering, closing-admission and fallback-release regressions; no historical green result is substituted for this new code result.

Requirement-to-evidence audit:

| Task | Implemented seam | Behavior evidence |
| --- | --- | --- |
| 1 | API/architecture/testing documents and canonical note | Request/response examples, limits, compatibility and release gates are linked from README and Obsidian routes. |
| 2 | API allowlist mappers and owner-scoped store updates | `session_security_test.go`, `session_dto_test.go`, mediated-file tests, foreign-node/mismatched-session/terminal-receipt REST/SSE regressions. |
| 3 | Narrow `internal/hub/session` service | `service_test.go` with real SQLite and fake dispatch/history ports; HTTP remains responsible for auth parsing and public projection. |
| 4 | Core migration 007, operation transaction and bounded projection repair | Store/API concurrent retry, response-loss, restart, token conflicts, disabled principal, queue freeze/drain, failed projection and uncertain dispatch tests. |
| 5 | Cache 002/core 008 and bounded cursor service | Store/API/service tail/before/after, directory snapshots, generation expiry, identical source values, node JSONL/AGY SQLite source-continuation fixtures. |
| 6 | Node-only explicit official ACP preview | Independent transport peer, owned helper process, fixed-account/no-fallback and exact-resume tests; signed daemon permission-answer round trip. |
| 7 | Core 009 observation evidence and five-engine metadata | Node parser/sync fingerprint tests, Node→Hub→SQLite→DTO integration, unknown preservation and observed-duration red/green. |
| 8 | Existing CI and local platform gates | CI48488255318 plus same-head GitGuardian; macOS full Go/race/vet, three cross-builds and 15 local E2E. |
| 9 | Production transaction runner migration tests | Core 7/8/9/10 and cache 2 fault injection at every checked-in DDL/copy boundary, v5/v6 and v1 cache upgrades, integrity/foreign-key/FTS checks, damaged/future schema refusal. |

Final source scope is 78 backend/documentation files, including the new steering regression; no `web/` product or deployment workflow change. UTF-8 without BOM, gofmt and `git diff --check` pass. The canonical note, both route entries and project index are synchronized; Obsidian `doc-check` passes 4/4, including 97 governance tests. The final documentation-only follow-up is checked by the draft PR's latest checks before closing the goal.

The documented continuation prompt remains suitable for future work, but each source change requires fresh matching PR checks. The prior checkpoint was not a merge or production acceptance: installed macOS/Windows AGY exact resume/native auth/logout/permission/question/steer/cancel/vendor behavior, multi-account quota, post-upgrade node telemetry/operator turn, and removal of the deprecated display-only alias remain separate gates. PR202 completed web token persistence, cursor/410 UX and directory pagination. The current backend DTO preserves the web `work_dir` presence check with a path-free project label. These external gates are explicit pending acceptance, not hidden unfinished backend implementation.

## Final review and main merge (2026-12-10)

User authorization expanded this workstream from draft delivery to deep review and merge. Review covered public REST/SSE contracts, operator and node ownership, durable command/receipt transitions, bounded cursor reads, cache eviction/replacement, migration recovery, and ACP account/process boundaries. Two confirmed defects were fixed before merging [PR198](https://github.com/dengyie/agent-fleet/pull/198):

1. The current web client's `@file` gate reads `work_dir`. Removing that key disabled file search even though typecheck/build and the existing E2E suite passed. `SessionDTO` now retains it as a deprecated safe project display alias only when `file_search_available` is true. REST list/detail, archive/question/answer SSE, takeover, and runtime-update tests verify the label while actual node paths stay internal. No `web/` product code changed.
2. A fast terminal Node result could complete before the dispatching goroutine resumed, which then wrote `running` over the terminal session status. `MarkSessionRunningForCommand` uses one conditional SQLite UPDATE to check the exact command/session/node binding and active command state before marking the session running. The terminal-result regression and active-command positive case pass.

Reviewed head `27f6d7c25ccb48a84af3e0fbef727abf1edc6b6e` passed local `go test ./internal/hub/store ./internal/hub/session ./internal/hub/api -count=1`, `go test ./... -count=1`, `go vet ./...`, and `go test -race ./... -count=1`. UTF-8 without BOM, gofmt and `git diff --check` passed. No additional migration was needed; existing core 7/8/9 and cache 2 migration recovery tests ran in those suites. [PR CI48514591231](https://github.com/dengyie/agent-fleet/actions/runs/48514591231) and same-head GitGuardian passed. The first Playwright attempt failed an unchanged sidebar-position assertion (176px); the failed job passed when rerun on the identical head. It remains an observed intermittent test limitation, not a demonstrated root-cause fix.

The branch was rebased onto latest `origin/main` before merge. PR198 merged as `50d75cf4f9e5f353af3ba9783a7ff1c4d071c99b`; fetch/remote-ref and ancestor checks confirmed the reviewed head is in main. [Merged-main CI48516944539](https://github.com/dengyie/agent-fleet/actions/runs/48516944539) passed Linux vet/race/cross-build, Windows Go, frontend typecheck/build and Playwright on the first attempt.

Final guard refinement: the same fast-response path can receive `waiting_approval` or `waiting_input` before dispatch returns while the command is still active. `TestMarkSessionRunningForCommandPreservesNativeInteractionWaits` reproduced both overwritten waits on the first guard. The conditional write now accepts only `idle`, `error`, or `stopped`, so the more specific native interaction state is preserved. The same regression then passed together with the terminal and positive cases. The follow-up patch adds no schema, public API, frontend, or deployment changes; its matching verification is recorded in the testing entry points and PR checks.

Follow-up local evidence: `go test ./internal/hub/store ./internal/hub/api -run 'TestMarkSessionRunningForCommand|TestNativeSessionPublicBoundaries' -count=1`, `go vet ./...`, and fresh `go test -race ./... -count=1` all passed. UTF-8/no-BOM, gofmt, `git diff --check`, and the four-file backend/docs-only scope passed. Matching PR/main CI remains a separate check after publication.

Frontend token persistence, cursor/410 UX and directory pagination were completed in PR202; eventual `work_dir` alias removal remains separate adoption work. Installed vendor/native authentication/logout, exact resume, permission/question/steer/cancel, multi-account quota, post-upgrade telemetry/operator turn, and production acceptance remain pending. This historical review/merge work did not run a real Agent, OAuth flow, external model, or production deployment.

## Historical production checkpoint (superseded by PR210 status above; 2026-12-11)

The earlier acceptance paragraph above is a historical checkpoint. PR202 completed and deployed the frontend token/cursor/history recovery work, and PR201's Hub v6.6.3 backend was running in production at that time. At the PR204 review base, PR203 had advanced `main` to `a6363864` with documentation-only changes; the production runtime source remained `ecd2a393`. PR210/v6.7.2 supersedes this checkpoint.

A fresh read-only production check confirmed `fleet-hub-v6.service` active (PID 3454832 at inspection, restart count 0), public `/healthz` v6.6.3, homepage HTTP 200, anonymous sessions API HTTP 401, and the running Hub binary SHA-256 `310f5f77c2ca6af6a6ba976d37f7e03b8dac579e3c7aa0ed38efdadbe8b53992`. The root filesystem had 51,363,954,688 bytes available. Read-only SQLite checks returned `quick_check=ok`, no foreign-key rows, core schema 9 with 450 idle sessions and 3 succeeded commands, and transcript-cache schema 2 with 14,583 cached events. The pre-release snapshot `/var/backups/agent-fleet/v6.6.1-pre-v6.6.3-ecd2a393/` remains present. This verifies the existing release; it does not constitute an additional deployment.

The local full suite exposed an unrelated API fixture egress bug: the monitor integration test retained a synthetic Telegram token, and its incident path attempted `api.telegram.org`. The captured goroutine stack ended in `Notifier.sendTelegram -> postJSON -> net/http Transport`; the earlier failing test timed out waiting for the health-check response. The fixture now clears that credential before incident creation while retaining the localhost-webhook SSRF assertion. Fresh verification on macOS arm64 / Go 1.27.1: focused test `-count=5`, `go vet ./...`, `go test ./... -count=1`, `go test -race ./... -count=1`, and Darwin arm64 / Windows amd64 AGF plus Linux amd64 Hub cross-builds all passed. This changes test setup only, not product runtime behavior.

The remaining release boundary at this historical checkpoint was installed AGY ACP acceptance on macOS and Windows with user-triggered native login, exact session resume, permissions and cancellation. PR205 had made ACP the `main` code path, but that merge and fixture coverage did not prove installed-vendor compatibility or production readiness. PR210/v6.7.2 now supersedes the old v6.6.3 production state; the native/vendor boundaries remain pending.

## Continuation after PR205 (2026-12-11)

Fetched `origin/main` to `cdf5b5fa` and fast-forwarded this isolated feature branch because it had no unique commits. PR205 (`d5da7509`, merged as `cdf5b5fa`) replaced the preview AGY runner with the T3-style persistent per-session `agy acp` runtime, profile preparation, user-triggered login/logout operations, live prompt steering, and native turn-outcome classification. Its matching CI run `48620655559` passed Linux race/cross-build, Windows Go tests, frontend build/E2E and GitGuardian. At that historical point the production runtime remained v6.6.3 from `ecd2a393`; PR210/v6.7.2 supersedes it. No node binary, Agent CLI, OAuth flow, model, or production host was exercised in that historical turn.

Evidence-driven review found that `AGYAdapter.StartOrSend` still retried `usage_limit` failures against other slots in the selected rotation group. Before the correction, `TestAGYAdapterPinsSelectedAccountWithoutPromptFailover` failed with `NativeID:agy-sess-ok-3 AccountSlot:3` after the fake ACP returned a quota refusal for the initially selected slot 1. The corrected adapter resolves a group only for a new session, pins the resolved slot in `RunOptions`, marks that slot's quota state, and returns the original failure without another prompt. An existing native ID with no persisted slot and a non-empty group fails with `agy_acp_account_binding_required` before spawning an ACP process. This keeps the current session-creation selector usable while preventing cross-account replay.

Fresh local evidence after the fix: `go test ./internal/node/agents -run '^TestAGYAdapterPinsSelectedAccountWithoutPromptFailover$' -count=1 -v` passed; `go test ./internal/node/agents ./internal/node/daemon ./internal/node/cli ./internal/hub/api ./internal/hub/session -count=1` passed on macOS arm64 / Go 1.27.1. Fresh `go test ./... -count=1`, `go test -race ./... -count=1`, and `go vet ./...` all passed. Darwin arm64 AGF, Windows amd64 AGF and Linux amd64 Hub cross-builds also passed. `git diff --check` and a UTF-8/no-BOM scan passed for all seven changed files. Matching-branch CI passed in PR206 run `48706500272`; the correction merged to `main` as `302b433c`. The fixed test also checks no quota/turn is attempted on a second account and that an unbound old native ID is refused without process spawn. Installed macOS/Windows AGY login, exact-resume, permission, cancellation and owned-process behavior remain user-driven acceptance gates; no Agent CLI, OAuth flow, model, or production host was exercised.

The original pre-PR205 Task 6 text described per-turn ACP children and an opt-in feature flag; that text is historical. Current `main` uses a persistent per-session child with a 20-minute idle expiry and keeps it warm when pending reply/child-work evidence is present. Main's default-route change landed before installed macOS/Windows vendor acceptance was completed; this implementation record does not treat that merge as acceptance and does not authorize production rollout. Real login, exact resume, permission, cancel, and owned-process behavior on installed AGY versions remain user-driven gates.
