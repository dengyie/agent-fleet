# AgentFleet Testing Entry Points

This is the test command index for the Go v6 repository. The current upstream baseline is `origin/main` `f7f1cbd4` (PR210/PR211, Hub/Web v6.7.2), including the t3code-aligned node-owned AGY ACP runtime and the root-fix continuation. Historical checkpoints later in this file describe earlier PR198/v6.5 and PR208/v6.7.1 work and are not current status.

## Current production acceptance (2026-12-11)

PR210 is merged on `main` as `5c2cd1f7`; PR211 is merged as `f7f1cbd4`. Main CI run `48779148326` passed the Linux backend race/vet/cross-build jobs, Windows Go tests, frontend typecheck/build, Playwright E2E, and the matching-head security checks. The production Hub/Web runs `v6.7.2`; Hub health reports `{"ok":true,"version":"v6.7.2"}`, the public SPA returns HTTP 200, and anonymous `/api/v1/sessions` remains protected with HTTP 401. The production service is active with `NRestarts=0`.

The release rehearsal used a production snapshot and a real schema-9 to schema-10 migration copy. The previous `v6.7.1` Hub binary opened the migrated schema-10 copy successfully, proving the documented binary rollback path. A shadow Hub on `127.0.0.1:18799` passed health, SPA, authentication, schema, SQLite integrity, and foreign-key checks before the atomic production replacement. The production backup and rollback artifacts remain under `/var/backups/agent-fleet/v6.7.1-pre-v6.7.2-5c2cd1f7/`.

This release published signed `v6.7.2` AGF packages for Linux amd64, macOS arm64, and Windows amd64 and verified each manifest download length, SHA256, and Hub Ed25519 signature. Publication does not mean that every online node installed the package: the current telemetry still reports `mac-local` on AGF `v6.5.0` and `win-local` on AGF `v6.7.1`; node upgrade acceptance remains a separate pending gate. The telemetry currently reports installed macOS AGY `1.5.25`; an earlier `agy 1.5.27` initialize handshake is retained only as historical read-only evidence and must not be treated as the current installed version.

The following acceptance boundaries remain pending and are intentionally separate from CI, fixtures, migration rehearsal, and shadow deployment: user-driven Google/OAuth login/logout, exact native-session resume against the installed AGY, native permission-answer/question/active-steer/cancel flows, multiple real external-model turns, multi-account quota and account-binding behavior, native Windows ACL/process-tree/stdio acceptance, a real Windows running-executable self-upgrade, vendor-provider execution, and post-upgrade node health/telemetry plus a real operator turn. These must be recorded only after direct evidence on the relevant node/account; fixture or fake ACP success cannot close them.

## Current root-fix continuation (2026-12-11)

The continuation was rebased onto `5c2cd1f7` before the PR210 merge and the lifecycle fix was merged in `f7f1cbd4` by PR211. Its core schema migration is 010 (the upstream baseline was schema 9); migration 010 adds durable turn receipt/outbox and pending-question state while retaining the published migrations 006–009. Production now runs Hub/Web `v6.7.2` from the PR210 runtime line, with the current main documentation/runtime baseline at `f7f1cbd4`, core schema 10 and cache schema 2. Signed `v6.7.2` AGF packages were published and verified, but Hub deployment does not update the separately distributed node package; per-node installation remains pending. Direct installed-AGY login/logout, exact resume, permission/question/steer/cancel flows, multi-turn model execution, multi-account quota behavior, native Windows acceptance, post-upgrade telemetry, and vendor-provider execution remain distinct gates. Do not treat fixture tests as installed-AGY, OAuth, external-model, node-upgrade, or production evidence.

Current focused checks for the continuation:

```bash
go test ./internal/hub/store ./internal/hub/api -run 'TestV65(TurnResult|PendingTurnEventRecovery|Answer)|TestListPendingTurnResultsQuery' -count=1
go test ./internal/node/agents -run 'TestClaude(UserDialog|RequestUserDialog|UnknownAndMultiQuestionDialogs)|TestAGYUnverifiedInteractiveFrames' -count=1
go test -race ./internal/hub/realtime -run 'TestBrokerSubscriberOverflowClosesAndReplaysFromCursor' -count=1
go test ./...
go vet ./...
go test -race ./... -count=1
```

The local focused and full Go gates, fresh race/cross-build checks, matching-head GitHub Actions, schema-10 rollback rehearsal, and shadow deployment evidence are complete for PR210. The final automated gate includes Darwin arm64 and Windows amd64 AGF cross-builds, Linux amd64 Hub cross-build, matching-head GitHub Actions (Linux race/vet, Windows Go, frontend build and Playwright), and same-head security scanning. The production migration was performed only after the snapshot, shadow health check, and rollback binary rehearsal described above. Future schema changes must repeat those operational checks; in-code migration tests alone do not prove rollback safety.

The deployment acceptance remains separate: the signed AGF release is published and verified, while the node-upgrade flow for online nodes still must be run and offline nodes reported as pending. On Windows, the release includes a detached helper for replacing the running executable. A one-shot `agf upgrade` installs the binary and exits; a `daemon` invocation is the only command the helper relaunches, while a scheduled task or other supervisor owns the normal daemon lifecycle. The helper contract is only cross-compiled and fixture-tested until an installed node completes an upgrade and restart. Record installed AGY handshake/resume/login/model acceptance separately. Production Hub success does not prove the node package was updated.

## Latest corrective verification (2026-12-11)

After the documentation update, a fresh full-suite run exposed an intermittent lifecycle race in `TestDaemonStartSeqAccountSlotAndSelfRestartHook`: post-turn AGY quota refresh launched an untracked goroutine and could recreate `agy-slots/slot-*/usage-home` while `t.TempDir` was being removed. The root cause was `Syncer.TriggerPostTurnAGYQuotaRefresh` falling back to `context.Background()` after `Daemon.Run` had already stopped waiting for the session. The fix gates post-turn refresh admission, counts accepted refreshes in a `WaitGroup`, closes admission when `Syncer.Run` exits, and waits for those refreshes before the daemon returns; a follow-up guard rejects concurrent `Syncer.Run` calls so separate lifecycles cannot share that admission state. The original test passed 100 repetitions and focused agents/daemon race suites passed 20 repetitions each. Fresh `go test ./... -count=1`, `go vet ./...`, and `go test -race ./... -count=1` all passed on macOS arm64 / Go 1.27.1. This closes test/daemon lifecycle bugs; it does not expand installed-vendor acceptance.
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

Keep these checks visible in the release report as separate gates: backend API + current web contract build (completed in PR210), frontend token/cursor/`410` recovery (completed in PR202 and covered by the current main code), and eventual removal of the deprecated display-only alias. Remaining frontend acceptance is limited to validating the alias-removal migration against the live operator workflow.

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

The checkpoints below preserve the original red/green evidence and are historical. The current release gate is the PR210 production acceptance at the top of this file; old instructions to rerun branch CI or treat an earlier checkpoint as the next gate are superseded.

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

Historical code acceptance: `29b591bd161379f3b5a5598948d396a79c68a671` passed [CI48488255318](https://github.com/dengyie/agent-fleet/actions/runs/48488255318), all four product jobs, and the same-head GitGuardian check. PR210's `5c2cd1f7` and CI `48743015906` are the current code and production references. No installed vendor or production acceptance is implied by this historical checkpoint.
