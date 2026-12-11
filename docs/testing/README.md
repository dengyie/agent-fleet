# AgentFleet Testing Entry Points

This is the test command index for the Go v6 repository. The current main/release baseline is `origin/main` `1740bbe7` (v6.7.4, PR214 AGY CLI hardening), with core schema 10/cache schema 2. The committed v6.7.5 candidate is rebased onto that baseline and targets schema 11; it has not been deployed. The PR212 checkpoint remains the node-owned AGY ACP runtime foundation. Historical checkpoints later in this file describe earlier PR198/v6.5 and PR208/v6.7.1 work and are not current status.

## Current production baseline (2026-12-12)

Production is independently verified at v6.7.4 / commit `1740bbe7`, with core schema 10 and cache schema 2. The public SPA and authentication boundary remain part of the recorded v6.7.4 acceptance, and the production service is active. This document does not claim a newer deployment.

The v6.7.5 candidate adds migration 011 and would move core schema 10 to 11. It has not been deployed. The isolated migration rehearsal now passes the candidate copy through `PRAGMA integrity_check` and an empty `PRAGMA foreign_key_check`, verifies slot-presence backfill, and proves a schema-10 compatibility ceiling rejects schema 11 without lowering `user_version` or changing the additive column. The production stop-write rollback rehearsal, matching-head CI, package publication and deployment acceptance remain pending; no isolated schema-11 result should be read as current production evidence.

The published v6.7.4 AGF package and installed-node observations are separate operational records. Hub deployment does not update the separately distributed node package, so per-node installation, upgrade and installed-AGY acceptance remain pending unless directly evidenced on that node.

The following acceptance boundaries remain pending and are intentionally separate from CI, fixtures, migration rehearsal, and shadow deployment: user-driven Google/OAuth login/logout, exact native-session resume against the installed AGY, native permission-answer/question/active-steer/cancel flows, multiple real external-model turns, multi-account quota and account-binding behavior, native Windows ACL/process-tree/stdio acceptance, a real Windows running-executable self-upgrade, vendor-provider execution, and post-upgrade node health/telemetry plus a real operator turn. These must be recorded only after direct evidence on the relevant node/account; fixture or fake ACP success cannot close them.

## Current root-fix continuation (2026-12-12; pending final evidence)

The current continuation is rebased onto PR214 `1740bbe7`; its core target is migration 011 (schema 11) while production remains on core schema 10/cache schema 2. Migration 010 and the published migrations 006–009 are part of the existing baseline; migration 011 and its compatibility gate are candidate work. Direct installed-AGY login/logout, exact resume, permission/question/steer/cancel flows, multi-turn model execution, multi-account quota behavior, native Windows acceptance, post-upgrade telemetry, and vendor-provider execution remain distinct gates. Do not treat fixture tests as installed-AGY, OAuth, external-model, node-upgrade, or production evidence.

Current focused checks for the continuation:

```bash
go test ./internal/hub/store ./internal/hub/api -run 'TestV65(TurnResult|PendingTurnEventRecovery|Answer)|TestListPendingTurnResultsQuery' -count=1
go test ./internal/node/agents -run 'TestClaude(UserDialog|RequestUserDialog|UnknownAndMultiQuestionDialogs)|TestAGYUnverifiedInteractiveFrames' -count=1
go test -race ./internal/hub/realtime -run 'TestBrokerSubscriberOverflowClosesAndReplaysFromCursor' -count=1
go test ./...
go vet ./...
go test -race ./... -count=1
```

The prior local/CI gates and schema-10 rehearsal are historical PR212/v6.7.4 evidence. Fresh candidate evidence on 2026-12-12 includes `go test ./... -count=1`, `go vet ./...`, `go test -race ./... -count=1`, frontend `npm run build --prefix web`, Playwright E2E with 32 passing tests, focused capability/reconnect/rollback tests at `-count=10`, and Darwin arm64, Windows amd64 and Linux amd64 cross-builds. The final automated gate still includes matching-head GitHub Actions (Linux race/vet, Windows Go, frontend build and Playwright), and same-head security scanning. No production schema-11 migration has been performed; future release work must repeat the snapshot, shadow, stop-write rollback and deployment checks. In-code migration tests alone do not prove rollback safety.

The deployment acceptance remains separate: the signed AGF release is published and verified, while the node-upgrade flow for online nodes still must be run and offline nodes reported as pending. On Windows, the release includes a detached helper for replacing the running executable. A one-shot `agf upgrade` installs the binary and exits; a `daemon` invocation is the only command the helper relaunches, while a scheduled task or other supervisor owns the normal daemon lifecycle. The helper contract is only cross-compiled and fixture-tested until an installed node completes an upgrade and restart. Record installed AGY handshake/resume/login/model acceptance separately. Production Hub success does not prove the node package was updated.

## Historical PR212 corrective verification (2026-12-11)

At this historical checkpoint, a full-suite run exposed an intermittent lifecycle race in `TestDaemonStartSeqAccountSlotAndSelfRestartHook`: post-turn AGY quota refresh launched an untracked goroutine and could recreate `agy-slots/slot-*/usage-home` while `t.TempDir` was being removed. The root cause was `Syncer.TriggerPostTurnAGYQuotaRefresh` falling back to `context.Background()` after `Daemon.Run` had already stopped waiting for the session. The fix gates post-turn refresh admission, counts accepted refreshes in a `WaitGroup`, closes admission when `Syncer.Run` exits, and waits for those refreshes before the daemon returns; a follow-up guard rejects concurrent `Syncer.Run` calls so separate lifecycles cannot share that admission state. The original test passed 100 repetitions and focused agents/daemon race suites passed 20 repetitions each. `go test ./... -count=1`, `go vet ./...`, and `go test -race ./... -count=1` passed on macOS arm64 / Go 1.27.1 at that checkpoint. Those results do not cover current candidate edits or expand installed-vendor acceptance.

## Current baseline checks

Use the Go version required by `go.mod` (`1.27.1`).

```bash
go test ./internal/hub/api ./internal/hub/store
go test ./internal/node/agents ./internal/node/daemon ./internal/protocol
go vet ./...
go test -race ./...
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build -trimpath -o /tmp/agf-darwin-arm64 ./cmd/agf
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath -o /tmp/agf-windows-amd64.exe ./cmd/agf
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o /tmp/fleet-hub-linux-amd64 ./cmd/fleet-hub
```

Frontend contract checks (run because public response compatibility is part of the backend change):

```bash
cd web
npm ci
npx tsc --noEmit
npm run build
npm run test:e2e
```

The checked-in CI is `.github/workflows/ci.yml`: Linux `go vet`, `go test -race ./...`, Linux/macOS/Windows cross-builds, Windows `go test ./...`, frontend typecheck/build, and Playwright E2E.

## Native-session adaptation focused checks

As the implementation plan adds these files, each command should become runnable at the task where its package is introduced:

```bash
go test ./internal/hub/store ./internal/hub/session ./internal/hub/api
go test ./internal/node/agents ./internal/node/daemon ./internal/protocol
```

Focused Task 2 ownership/privacy regression gate:

```bash
go test ./internal/hub/api ./internal/hub/store -count=1
go test ./internal/hub/api -run 'TestTranscriptProjectionRedactsEventIdentity|TestCommandOutputProjectionFiltersCredentialFieldsAndBoundsBeforeDecode|TestNativeSessionPublicBoundariesRedactPathsAndCommandInternals|TestAuthenticatedNodeCannotMutateAnotherNodesCommandsOrSessions' -count=1
go test ./internal/hub/api ./internal/hub/store -run 'TestSessionDTO|TestNativeSessionPublicBoundaries|TestMarkSessionRunningForCommand' -count=1
```

These tests use a temporary SQLite database and a simulated authenticated Node WebSocket. They cover ownership-scoped receipts, cross-session rejection, terminal status monotonicity, public DTO projection (including the path-free legacy `work_dir` display alias), path/credential redaction, mediated file search, and output bounds. They do not prove native Agent execution, Windows process behavior, or production readiness.

The final review regressions also cover dispatch returning after a terminal receipt or a native approval/input wait. The session-running update checks command/session/node binding and active command state in one SQLite statement; it may transition only idle/error/stopped sessions. Both native wait states failed the regression before that restriction and pass afterward. The current UI's deprecated `work_dir` presence check remains satisfied by a safe project label, verified across REST/SSE; this is not a node filesystem argument.

Task 4 durable message acceptance and replay gate:

```bash
go test ./internal/hub/store ./internal/hub/session ./internal/hub/api ./internal/hub -count=1
go test -race ./internal/hub/store ./internal/hub/session ./internal/hub/api -count=1
go vet ./...
```

This gate exercises concurrent same-token HTTP submissions, a single command and visible user event, same-token conflict privacy, response-loss replay, terminal receipt recovery, disabled-operator rejection, queue option freezing and cancellation, one-time projection/recovery, pending-projection retention during pruning, conservative legacy queue adoption, migration rollback/upgrade, and at-most-once dispatch claims. `dispatch_unknown` is deliberately excluded from node-reconnect dispatch. Local green on these checks is still not a cross-platform ACP or production result.

Task 5 cursor, migration, and directory gate:

```bash
go test ./internal/hub/store ./internal/hub/session ./internal/hub/api -count=1
go test -race ./internal/hub/store ./internal/hub/session ./internal/hub/api -count=1
```

The focused suite covers HTTP tail/before/after pages, stable live anchors while older pages load, exact provider-continuation routing without comparing cold-page Hub cursors to tail-seed cursors, cache eviction recovery, invalid/duplicate/mixed cursors and limits, identical vendor identity/sequence rows receiving distinct Hub cursors, current-cache schema refusal without data reset, generation stability across ordinary restart and explicit restore invalidation, v1 cache migration/FTS rollback, directory snapshots across equal timestamps/updates/new inserts/deletion of the highest sequence, and filter rejection. Node history fixtures additionally verify JSONL line/byte bounds, same-line event ordinals, append-safe continuation, exact page concatenation, AGY SQLite step-index continuation, and explicit ZCode bridge partial quality. Task 5 local acceptance, migration recovery and whole-repository race have passed on macOS arm64 / Go 1.27.1; matching-branch Linux/Windows CI remains required. Exact local checkpoints are recorded in the plan.

Focused source-continuation fixtures:

```bash
go test ./internal/node/agents -run 'TestJSONLHistory|TestAGYSQLiteHistoryPages|TestZCodeDesktopBridgeAndCLIFallback|TestClaudeCodexHermesHistoryPaginationAndSyncerFingerprint' -count=1
go test ./internal/hub/api ./internal/hub/session -run 'TestCursorHistoryRejectsLegacySequenceAsUnboundedContinuation|Test.*Cursor' -count=1
```

These tests do not execute installed Agent CLIs. A node page reads at most 100 native JSONL source lines / 4 MiB, or 100 AGY SQLite step rows / 4 MiB of payload, per history call. Legacy sequence-only cold requests return `partial` rather than scanning a full native transcript. ZCode desktop bridge remains `partial` until its forward-only API has a precise reverse continuation.

Expected focused behavior coverage:

- Hub authenticated-node ownership for acknowledgements, results, turn results, stream events, and sync batches.
- Path-free public session DTOs at list/detail and every `session.updated` SSE site; session command status/`command.updated` excludes raw args, client token, node paths, and unredacted output.
- Mediated session file search returns only project-relative file names and a truncation flag; absolute workdir values and node error strings never reach browser responses.
- Real SQLite concurrent ordinary-message idempotency, response-loss recovery, legacy-command adoption, token mismatch, permission revocation, terminal command status, approval-question separation, queue drain linkage, and projection repair after cache failure.
- Atomic core/cache migrations from `fleet.db` schema v5 and `transcript_cache.db` schema v1; interrupted migration rollback and damaged/unsupported database refusal.
- Event tail in Hub hot order, exact adapter order within each cold page, consecutive `before_cursor` pages, live-only `after_cursor`, same-source-sequence distinct Hub identity, concurrent live ingestion while an older page is fetched, empty history, malformed/foreign/expired/bad-HMAC cursor, exact cold continuation after cache eviction, legacy-source partial-gap semantics, cold-node unavailable, and strict per-session/age/byte/RPC bounds. Confirm `history` rows never enter tail/live queries and the cache retains no more than one 100-event cold page per session.
- Transcript REST/SSE test sentinels prove local roots and credentials are redacted while safe tool lifecycle fields survive; hidden reasoning is never synthesized; oversized text/tool output is byte-bounded and explicitly marked truncated; FTS does not index pre-redaction payloads.
- Stable directory pages with equal timestamps, cursor ties, and concurrent session insert/update.
- Cache/directory generation changes after schema migration, reset/replacement, or explicit post-restore invalidation expire old cursors with `410 cursor_expired`; ordinary process restart preserves generations, and retained event rows prevent silently aliasing an evicted event.
- Future/unknown schema version rejection and damaged non-empty version-zero database refusal; legacy `session.send` token exact-match adoption without another command.
- Independent fake AGY ACP peer for JSON-RPC bytes, exact session resume, capability negotiation, interleaved text/tool events, permission binding, cancellation, malformed/oversized frames, loss-after-prompt unknown result, and process cleanup.

Tests use temporary SQLite databases, deterministic fake node transports, and fake Agent executables/protocol peers. They do not call external models or perform Google login. Fixture success is not evidence that a particular installed AGY release supports the negotiated behavior.

## Frontend contract gates

The current web client now persists pending message tokens in `sessionStorage`, follows event and directory cursors, and handles `410 cursor_expired` recovery. The backend's legacy `work_dir` response field still contains only the safe project display label while `file_search_available` is true; the UI should eventually migrate fully to that capability and the `project` label before the alias is removed.

Keep these checks visible in the release report as separate gates: the published backend API/web contract and PR202 token/cursor/`410` recovery; the current candidate's questions/approvals/queue reconnect regression and fresh frontend checks; and eventual removal of the deprecated display-only alias with live operator validation. An earlier build or E2E result does not cover the candidate reconnect edit.

## Platform acceptance matrix

| Platform | Automated evidence | Separate native acceptance |
| --- | --- | --- |
| Linux Hub | `go vet ./...`; `go test -race ./...`; Hub cross-build | Staged deployment and recovery rehearsal before any production rollout |
| macOS node | `GOOS=darwin` build; shared node tests | Native process cancellation/cleanup, installed `agy acp` handshake/resume, user-driven login state and exact selected account |
| Windows node | Windows CI `go test ./...`; Windows cross-build | Native process-tree cleanup, profile path/ACL handling, installed `agy acp` handshake/resume, user-driven login state and exact selected account |
| Web contract | Typecheck/build/E2E against the Hub API; cursor/token/410 recovery in main | Live operator validation before removing the deprecated display-only `work_dir` alias |

## Evidence reporting

Report the exact command, platform, Go version, exit result, and skipped tests. Keep CI, local fixture, installed Agent binary, user-driven login, external model, staging deployment, and production deployment as separate evidence levels. Do not infer a higher level from a lower one.

## ACP runtime, metadata and migration recovery

```bash
go test ./internal/node/agents -run 'TestACP|TestAGYACP|TestAGYAdapterPinsSelectedAccountWithoutPromptFailover|TestNativeMetadata|TestObservationSync' -count=1
go test ./internal/node/daemon -run TestDaemonAGYACP -count=1
go test ./internal/hub/api -run 'TestNativeObservation|TestNodeQuestionRequires|TestNativeSessionPublicBoundaries|TestTranscriptProjection' -count=1
go test ./internal/hub/store -run 'TestDiscoveredObservation|TestObservationMigration|TestMigrationRollbackAtEveryDDLAndCopyBoundary' -count=1
```

The ACP helper peer validates independent literal JSON-RPC over pipes and a real owned helper child. It covers frame/pending/write bounds, UTF-8, partial EOF, strict IDs, exact resume/no sibling, negotiated model/mode, saturated stderr, command-bound permission choice, stale incarnation/replay, cancellation, account exclusion, and no print fallback. `TestAGYAdapterPinsSelectedAccountWithoutPromptFailover` proves a new session may resolve a selected group once, but a quota refusal cannot replay its prompt on another slot; an unbound existing native ID fails before any profile is selected. The daemon fixture uses signed WSS turn/answer commands. No fixture runs an installed Agent, login, or model. These tests do not prove vendor compatibility or production deployment.

Metadata tests cover all five JSONL parsers, observed timestamps/evidence, unknown preservation, DTO privacy and native-duration computation. Migration tests use the production transaction runner with injected faults at each checked-in SQL boundary for core 7/8/9 and cache 2; original schema/version/FTS and later normal upgrade are checked.

macOS local frontend E2E checkpoint: 15 passed using existing cached Chromium 1248 via `PLAYWRIGHT_BROWSERS_PATH=/Users/mango/Library/Caches/ms-playwright npm run test:e2e`. An earlier attempt failed before browser startup because expected cache 1255 was absent; no browser was downloaded. CI must still use its matching Playwright browser. Local cross-builds do not replace native Windows process/ACL/stdio tests or branch CI.

Final-review regressions include `TestNativeAGYAccountCannotBeReboundByAppendOrRuntimeUpdate`, `TestNativeAGYRuntimeAndMessageRejectAccountRebinding`, and `TestTranscriptProjectionBoundsCombinedStructuredFieldsWithoutDroppingEvent`. They reproduced native account mutation and dropped oversized structured events before the fixes. The version-format and daemon telemetry fixtures warm freshly linked unsigned mock binaries before checking the production two-second version probe; a real probe timeout still reports installed/unknown.

## Historical root-fix checkpoints (superseded by PR210)

The checkpoints below preserve the original red/green evidence and are historical. Current production is v6.7.4 / `1740bbe7`, core 10/cache 2; the v6.7.5 candidate gates at the top of this file remain pending. Old instructions to rerun a historical branch CI or treat an earlier checkpoint as the next gate are superseded.

Final-review continuation gates (historical evidence):

```bash
go test ./internal/hub/api -run 'TestRunningSessionDTODurationRequiresObservedStart|TestObservedSessionDTOComputesDurationAndRedactsMetadata' -count=1
go test -race ./internal/node/agents -run TestACPOwnedProcessCleanupReapsDescendants -count=1
```

The duration regression failed before the fix; only observed native start/end or running start/current time yields a duration. Hub creation time is never substituted. The process-tree test uses this package's own executable: an owned parent starts a descendant after ownership assignment, and cleanup must close both processes' inherited stdout handles within three seconds. It runs on macOS locally and Windows in CI without invoking any installed Agent. This does not prove a vendor process cannot spawn before Windows job assignment, use breakaway behavior, or create external services; installed-vendor acceptance remains separate.

Cross-platform path regression: `go test ./internal/hub/api -run TestNodePathProjectionIsIndependentOfHubOS -count=1` covers POSIX, Windows drive and UNC paths as project labels, native identities and transcript text on every host OS. The initial Windows CI run `48474083094` failed on this boundary; the later PR210 CI supersedes that branch rerun instruction.

Windows teardown regression: the second branch CI `48475003042` passed portable path assertions but failed a temporary SQLite removal in `TestNativeSessionPublicBoundariesRedactPathsAndCommandInternals`. `newTestEnv` now waits for hijacked HTTP/WebSocket handlers to return before store closure. The focused rerun and later PR210 CI supersede the original instruction to rerun the complete matching-branch Windows CI. This fixture fix does not establish production worker shutdown behavior.

Previous code acceptance checkpoint: `fb20bb57` passed [CI48476200292](https://github.com/dengyie/agent-fleet/actions/runs/48476200292), all four product jobs (Linux vet/race/cross-build, Windows Go, frontend typecheck/build and Playwright). Both earlier Windows failures were fixed; draft PR198 retains the separate frontend/vendor/production release gates. The final code adds no frontend product or deployment-workflow changes.

Latest corrective loop: [CI48477293259](https://github.com/dengyie/agent-fleet/actions/runs/48477293259) passed Windows Go, frontend typecheck/build, and Playwright, but its Linux race job intermittently missed the accepted `user_steer` event. The adapter fix closes active steering admission and drains accepted calls before final Turn publication. The regression commands below are preserved as historical evidence; PR210's matching-head CI and GitGuardian supersede the old rerun instruction.

```bash
go test ./internal/node/agents -run 'TestActiveSteer|TestV65LiveActiveSteerAndHonestFallback' -count=20
go test -race ./internal/node/agents -run 'TestActiveSteerPublicationPrecedesTurnCompletion|TestActiveSteerFallbackReleasesLifetimeReference|TestV65LiveActiveSteerAndHonestFallback' -count=10
```

Both commands pass on macOS arm64 / Go 1.27.1. The deterministic test fails against the pre-fix adapter and passes after the fix. GitGuardian's historical fixture finding is handled by a source-fragmented compile-time marker plus a clean history rewrite; no redaction assertion is removed and no scanner is disabled.

Rewritten-history checkpoint `c940e395` passed GitGuardian, but [CI48487323399](https://github.com/dengyie/agent-fleet/actions/runs/48487323399) caught an external-test-package constant reference in `wave63_test.go`. That external fixture now uses its own compile-time string construction; fresh `go vet ./...` passed at that historical checkpoint. PR210's main CI supersedes the old API-suite and matching-branch “next acceptance gate” wording.

Historical code acceptance: `29b591bd161379f3b5a5598948d396a79c68a671` passed [CI48488255318](https://github.com/dengyie/agent-fleet/actions/runs/48488255318), all four product jobs, and the same-head GitGuardian check. PR210's `5c2cd1f7` and CI `48743015906` are later historical references, superseded by the current baseline at the top of this file. No installed-vendor or current candidate acceptance is implied by this historical checkpoint.

## Rebase continuation: PR214 review fixes (2026-12-12)

This branch is rebased onto `origin/main=1740bbe7` / v6.7.4. The committed v6.7.5 candidate addresses four contract gaps; local final evidence is recorded below, while matching-head CI, package publication and deployment remain pending:

- `account_slot: 0` explicitly selects the shared native/default AGY profile; only slots 1–10 are isolated. Presence must survive create, direct send, runtime patch, assistant dispatch, queue drain, replay, restart, discovery, and node protocol JSON. Schema 11 persists `account_slot_explicit`; omitted slot requests retain legacy default behavior and an omitted/explicit mismatch returns `409 idempotency_conflict`. Old-daemon compatibility is gated by the authenticated Hello `session_account_slot_presence` capability before WSS send, including reconnect/replay paths; AGY vendor versions cannot authorize it.
- Release manifests retain the legacy `signature` canonical for old nodes and add `signature_v2` covering `download_url`. New verification prefers v2; legacy manifests are restricted to the configured Hub binary endpoint.
- SSE reconnect invalidates durable questions, approvals, and queue snapshots in addition to sessions, turns, and history. The reconnect regression must verify recovery after the replay ring is missed.
- AGY native history with native identity and the `agy-native` discovery marker reads only node-owned native storage; it clears the supplied workspace before entering the adapter. Workspace file search and new execution containment remain unchanged.

Fresh local evidence on 2026-12-12: full Go tests, `go vet`, and whole-repository race tests passed; focused capability/reconnect/claim-rollback tests passed at `-count=10`; the schema-10-to-11 isolated copy passed integrity and foreign-key checks and the old compatibility ceiling rejected schema 11 without mutation; updater/API manifest compatibility tests passed; `npm run build --prefix web` passed; Playwright passed 32/32; and all three requested cross-builds passed. Matching-head CI, package publication, production snapshot/shadow/stop-write rollback rehearsal and deployment remain separate gates. Fixture and fake-peer results cannot prove installed AGY OAuth, external-model behavior, or node-upgrade acceptance.

The unstripped local candidate artifacts were written outside the repository to `/tmp/agf-v675-build`: `agf-darwin-arm64` (19,342,290 bytes, SHA-256 `9a5348bc43d817d72133d30fcb40e2b34df2341fe3e5b47a0884ad430bd5997f`), `agf-windows-amd64.exe` (20,676,608 bytes, SHA-256 `a8c8df0af7e340c15f1aa85864a8e06bf32e811d7ecfcc9448174f1476033da5`), and `fleet-hub-linux-amd64` (22,575,317 bytes, SHA-256 `ef7002524b590961b472bf16e250a701da855de43ef22ae38a5678cf03a73bc5`). These are verification artifacts only; no release manifest or package was published.
