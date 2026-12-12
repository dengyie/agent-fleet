# AgentFleet Testing Entry Points

This is the test command index for the Go v6 repository. The reviewed main code baseline is **`2969f74b`** after PR #216, which includes the `3f9730eb` contract fixes, Windows SQLite core/cache path separation, and the queue/release boundary fixes. Main supports **core 11/cache 2**. Matching-head [CI48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) passed Backend Test & Cross-Build, Windows Go Test, Frontend Typecheck & Build, and Playwright E2E.

PR #216 merged the implementation into `main` at **`2969f74b7028549bdee7f48970b4f7506f3df446`**. The implementation baseline is **`80a953760488966b4aa882ed363ffff61b9bd3e6`**; candidate [CI48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) passed all four product jobs for that exact implementation tip, and matching main [CI48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) passed all four product jobs after merge. The code is not published or deployed; production remains on the baseline recorded below.

## Current production baseline (2026-12-12)

Recorded production remains **v6.7.4/`1740bbe7`, core 10/cache 2**. The published v6.7.4 AGF package, Hub deployment, and installed-node inventory are distinct records. Target release **v6.7.5** is not deployed. A local or CI schema-11 database is not evidence of a production migration.

The earlier isolated core-10→11 rehearsal recorded `integrity_check=ok`, empty `foreign_key_check`, correct slot-presence backfill, and rejection by a schema-10 compatibility ceiling without mutating schema 11. Production snapshot/shadow/stop-write rollback with later-write preservation, package publication and deployment acceptance remain separate. Never run the old binary against schema 11 or lower `user_version` to simulate rollback.

Installed AGY OAuth/login/logout, exact resume, permission/question/steer/cancel, real external-model turns, multi-account quota/binding, native Windows ACL/process-tree/stdio, actual running-executable self-upgrade, and post-upgrade telemetry/operator turns remain pending direct evidence. Fixture, fake peer, cross-build and Hub health evidence do not close those gates.

## Current root-fix verification ledger (2026-12-12)

The eight corrections below are merged into main or completed after the prior main check. Root-owned focused and repository-wide checks on the current worktree are green. Main CI48927528600 is green for the merged PR #216 tree, and implementation CI48926210988 is green for all four product jobs on `80a953760488966b4aa882ed363ffff61b9bd3e6`, including the four post-merge state/release-boundary fixes and updater-aligned optional signature handling. Package publication, schema-11 migration/rollback rehearsal and production deployment remain separate gates. The older full-suite, web and cross-build results near the end of this file belong to the earlier contract-fix checkpoint; the current worktree evidence is recorded immediately below.

| Root-fix item | Focused candidate evidence | Status |
| --- | --- | --- |
| Durable queue starvation after pre-send capability rejection | Same-session first explicit-zero rejection and next numbered-slot dispatch; frozen args, rejected command/receipt and idle SSE are asserted. Queue/capability focused `-count=10`, local race and merged main CI48927528600 are green. | **merged and CI-verified; release gate open** |
| AGY native-history cross-account fallback / fuzzy JSONL identity | `TestAGYNativeHistoryDoesNotFallBackAcrossAccountSlots`, `TestAGYNativeHistoryReadsOnlySelectedAccountSlot`, and `TestAGYNativeHistoryRequiresExactJSONLNativeID` pass in the merged main CI path. | **merged and CI-verified; release gate open** |
| Terminal input reuse after cancelled question | Cancellation and prefilled-input regressions pass; focused CLI package `-count=10`, race and CI48902808551 are green. | **merged and CI-verified; release gate open** |
| Legacy updater redirect authority | `TestLegacyManifestRejectsCrossOriginBinaryRedirect`, legacy/v2 signature compatibility and endpoint-authority regressions pass; focused updater package `-count=10` and merged main CI48927528600 are green. | **merged and CI-verified; release gate open** |
| Native discovery preserves `waiting_input` | `TestUpsertDiscoveredSessionPreservesWaitingInput` passes in focused and store package tests; candidate CI48926210988 includes the repository test job. | **main CI-verified; release gate open** |
| Disabled queued operator cannot starve later work | `TestPopNextQueuedPromptRejectsDisabledHeadAndDrainsNext` atomically rejects the head receipt/row and returns the next enabled operation; focused/race tests pass and candidate CI48926210988 is green. | **main CI-verified; release gate open** |
| Disabled queue rejection is observable | `TestDisabledQueuedOperatorPublishesRejectedQueueUpdate` proves the API publishes a terminal `queue.updated` event after the durable head rejection; candidate CI48926210988 is green. | **main CI-verified; release gate open** |
| Release manifest verification stays bounded and matches the updater contract | `release_stage.py` prefers `signature_v2`, bounds manifest bodies to 1 MiB, rejects non-object/invalid typed metadata, aligns optional signature null handling with the Go updater, and keeps legacy endpoint/redirect checks; `python3 -m py_compile` plus candidate CI48926210988 passed. | **main CI-verified; release gate open** |

Focused verification entry points:

```bash
go test ./internal/hub/api -run 'Test(DurableQueueContinuesAfterCapabilityRejectedCommand|DurableQueuedNumberedSlotUsesFrozenOptionsAfterSessionSlotChanges|ReconnectReplayContinuesAfterCapabilityRejectedCommand|OldNodeRejectsExplicitDefaultSlotBeforeWrite)$' -count=10
go test -race ./internal/hub/api -run 'Test(DurableQueueContinuesAfterCapabilityRejectedCommand|DurableQueuedNumberedSlotUsesFrozenOptionsAfterSessionSlotChanges|ReconnectReplayContinuesAfterCapabilityRejectedCommand|OldNodeRejectsExplicitDefaultSlotBeforeWrite)$' -count=1
go test ./internal/node/agents -run TestAGYNativeHistory -count=1
go test ./internal/node/cli ./internal/node/updater -count=10
go test ./internal/hub/store ./internal/hub/api -run 'Test(PopNextQueuedPromptRejectsDisabledHeadAndDrainsNext|DisabledQueuedOperatorPublishesRejectedQueueUpdate)$' -count=1
```

Final candidate verification must record exact revision and actual results for `go test ./... -count=1`, `go vet ./...`, `go test -race ./... -count=1`, platform builds and matching GitHub checks. Implementation SHA `80a953760488966b4aa882ed363ffff61b9bd3e6` has matching candidate CI48926210988, and merged main SHA `2969f74b` has matching main CI48927528600; all four product jobs passed. Candidate package signing/download, schema-11 release/rollback and deployment results are recorded separately. A successful Hub rollout does not update a separately installed node binary.

### Root-owned current worktree verification (2026-12-12)

The merged main tree was verified after the four PR #215 fixes, the four post-merge state/release-boundary fixes, and updater-aligned optional signature handling were applied. The commands below ran against implementation tip `80a953760488966b4aa882ed363ffff61b9bd3e6`; candidate CI48926210988 and merged main CI48927528600 independently passed all four product jobs for that implementation:

```text
go test ./... -count=1                                                        PASS
go vet ./...                                                                  PASS
go test -race ./internal/hub/store ./internal/hub/api ./internal/hub/session ./internal/hub/realtime ./internal/node/agents ./internal/node/cli ./internal/node/updater -count=1  PASS
npm run build (cwd web)                                                       PASS
PLAYWRIGHT_BROWSERS_PATH=/Users/mango/Library/Caches/ms-playwright npm run test:e2e -- --reporter=line (cwd web)  PASS (32/32)
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build ./cmd/agf                              PASS
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build ./cmd/agf                            PASS
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build ./cmd/fleet-hub                         PASS
python3 .local/bin/doc-check --quick (Obsidian vault)                                  PASS (3/3)
git diff --check; UTF-8/no-BOM scan                                                   PASS
```

The full race command covers the touched Hub and node packages; candidate CI48926210988 independently passed the repository jobs for the exact candidate SHA. The online service remains v6.7.4/core 10/cache 2, and no schema-11 production migration, package publication, active release cutover, or installed-node deployment was performed.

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

The checked-in CI is `.github/workflows/ci.yml`: an Ubuntu runner performs `go vet`, `go test -race ./...`, and Linux/Darwin/Windows target builds; a separate native Windows runner performs `go test ./...`; frontend typecheck/build and Playwright E2E run in their own jobs. GitGuardian/security scanning and deployment or schema rollback rehearsal are external/manual gates when present, not jobs defined by this workflow.

## CI artifact provenance and downloadable test packages

The normal CI `Backend Test & Cross-Build` job uploads `agent-fleet-binaries` for 7 days. It contains five AGF target binaries and `fleet-hub-linux-amd64` as loose files. The default CI build date is the run time, so a rerun of the same commit is traceable to the commit but is not byte-for-byte reproducible. `web/dist` is built in a separate job and is not in that artifact; the loose artifact is therefore not a complete Hub deployment bundle and is not a signed release.

For a package that can be downloaded to a test computer, manually run [Test Package](../../.github/workflows/test-package.yml) with an exact branch, tag, or commit and a safe version label. The workflow builds the five AGF targets and Linux Hub with a commit-derived build date, builds `web/dist`, runs the AGF release self-check and Linux version smoke checks, then uploads `agent-fleet-test-packages-<commit>` for 14 days. Each platform archive contains `bin/`, `build-info.json`, `manifest.json`, `SHA256SUMS`, `README.txt`, and `LICENSE`; the Hub archive also contains `web/` and the example config. Use `gh run download <run-id> -n agent-fleet-test-packages-<commit>` or the Actions UI, then verify the archive `.sha256` and the package `SHA256SUMS` before extracting.

These are unsigned CI test bundles. They do not publish a release, change `releases_dir`, or replace the user bootstrap requirement to obtain a binary and its signed Hub manifest from a controlled release channel. `release_stage.py` gates only the five AGF node targets; `fleet-hub` and `web/dist` are a separate Hub deployment bundle and need their own version, checksum, configuration, and `/healthz` checks.

## Installed-node acceptance (macOS and Windows)

Run this checklist on a dedicated test account and workspace. Record `PASS`, `FAIL`, `BLOCKED`, or `N/A` for every gate; missing installed `agy`, OAuth access, or an external model is `BLOCKED`, not `PASS`. CI, fake peers, and fixtures do not close vendor acceptance.

| Gate | Exact action | Evidence to retain |
| --- | --- | --- |
| Artifact provenance | Download the target archive, verify its `.sha256` and `SHA256SUMS`, then run `agf version` | run URL, archive name, target, version, commit, build date, size/SHA-256 |
| Bootstrap and doctor | Put the raw `agf`/`agf.exe` in a user-controlled PATH directory; run `agf doctor --config ...`; run `agf node init --hub ... --token ... --name ...`; retain the old executable/config/key/profile | exact commands, redacted output, node ID, credential/config paths |
| User service | Run `agf node install --dry-run`, then install; check `launchctl print gui/$UID/com.agentfleet.agf` on macOS, `schtasks /Query /TN AgentFleetDaemon /V` on Windows | service definition, process/log path, Hub `/healthz`, node capability telemetry |
| AGY account lifecycle | Run real OAuth login/logout and `agf agy accounts --json` for the selected test accounts | AGY version/ACP initialize version, account and profile/slot map, redacted logs |
| Slot isolation | Exercise explicit slot 0 and slots 1/2, then inspect profile roots and account binding | session IDs, selected slots, profile paths, no cross-account contamination |
| ACP interaction | Test new session, exact resume, permission/question answer, active steer, cancellation, and terminal cleanup | request/turn IDs, timestamps, child-process check, PASS/FAIL per operation |
| Model and quota | Run a real model turn and exhaust one account's quota; verify the prompt is not replayed on another account | provider/model, quota response, account binding, redacted transcript |
| Upgrade and rollback | Run `agf upgrade --check`, then `agf upgrade`; restart the user service and verify the running executable version; exercise rollback with the retained `.prev` | before/after versions, telemetry commit/capabilities, service reconnect, rollback health |
| Post-upgrade operation | Perform a real operator turn after reconnect and confirm telemetry, history, and controls remain healthy | operator/session IDs, Hub health, exact commands, log paths and redaction status |

An evidence record should include: `run_url`, workflow, commit, artifact name and retention, target, version, build date, SHA-256, size, `vcs.revision`, `vcs.modified`, host OS/build, AGF/AGY versions, slot/profile, test timestamp, exact commands, log paths, redaction status, and the gate result. `agf node install` installs a user service; it does not prove daemon health or AGY compatibility.

### v6.7.5 release artifact gate

The release allowlist in `internal/hub/api/release_handlers.go` requires exactly five AGF files: `agf-linux-amd64`, `agf-linux-arm64`, `agf-darwin-arm64`, `agf-darwin-amd64`, and `agf-windows-amd64.exe`. Build from a clean checkout with all metadata explicitly injected; a `dev/none/unknown` binary is not a release artifact:

```bash
VERSION=v6.7.5
COMMIT=$(git rev-parse HEAD)
BUILD_DATE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
LDFLAGS="-s -w -X main.Version=${VERSION} -X main.Commit=${COMMIT} -X main.BuildDate=${BUILD_DATE}"
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-linux-amd64 ./cmd/agf
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-linux-arm64 ./cmd/agf
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-darwin-arm64 ./cmd/agf
CGO_ENABLED=0 GOOS=darwin GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-darwin-amd64 ./cmd/agf
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-windows-amd64.exe ./cmd/agf
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/fleet-hub-linux-amd64 ./cmd/fleet-hub
python3 deploy/release_stage.py --dist-dir dist --staging-dir /opt/agent-fleet-v6/data/releases-v6.7.5 --version "${VERSION}" --commit "${COMMIT}"
# After a shadow Hub is configured with that staging directory:
python3 deploy/release_stage.py --staging-dir /opt/agent-fleet-v6/data/releases-v6.7.5 --hub-url https://fleet-shadow.example.com --hub-public-key "${HUB_PUBLIC_KEY}" --version "${VERSION}" --commit "${COMMIT}" --verify-live-hub
```

Run those commands from a clean checkout of the exact commit named by `COMMIT`; set `BUILD_DATE` explicitly in CI/release automation when byte-for-byte reproducibility is required. `--self-check --commit "${COMMIT}"` checks the five fixed filenames and each `dist-dir` binary's clean-tree `vcs.revision`/`vcs.modified` metadata before network access. Normal mode creates a new sibling staging directory and atomically renames its same-filesystem temporary directory into place. `--verify-live-hub` is a separate second step for a Hub already configured to serve that staging directory; it validates the existing `staging-dir` and does not require or read `dist-dir`. Pointing it at the active Hub validates the active release and does not validate a new staging directory. It refuses to overwrite an existing directory and, in live mode, fetches each manifest and binary with redirects disabled. It verifies `signature_v2` when present, otherwise the legacy `signature`, plus the expected version/target, byte size, and SHA-256; legacy v1-only manifests must use the configured Hub's fixed binary endpoint. Manifest bodies are bounded to 1 MiB, while local staging and verification hash files in bounded chunks up to 512 MiB. The Hub computes manifests dynamically from staged binaries; it does not read hand-written manifest files. The script leaves the active `releases_dir` unchanged; a successful run is a staging/manifest gate, not a production deployment.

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
| Linux Hub | `go vet ./...`; `go test -race ./...`; Linux runner target build | Staged deployment and recovery rehearsal before any production rollout |
| macOS node | `GOOS=darwin` build; shared node tests | Native process cancellation/cleanup, installed `agy acp` handshake/resume, user-driven login state and exact selected account |
| Windows node | Windows CI `go test ./...`; Ubuntu runner Windows target build | Native process-tree cleanup, profile path/ACL handling, installed `agy acp` handshake/resume, user-driven login state and exact selected account |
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

The ACP helper peer validates independent literal JSON-RPC over pipes and a real owned helper child. It covers frame/pending/write bounds, UTF-8, partial EOF, strict IDs, exact resume/no sibling, negotiated model/mode, saturated stderr, command-bound permission choice, stale incarnation/replay, cancellation, account exclusion, and no print fallback. `TestAGYAdapterPinsSelectedAccountWithoutPromptFailover` proves a new session may resolve a selected group once, but a quota refusal cannot replay its prompt on another slot; an unbound existing native ID fails before any profile is selected. The daemon fixture uses signed WSS turn/answer commands. No fixture runs an installed Agent, login, or model. These tests do not prove vendor compatibility or production deployment. Every focused `-run` expression must match at least one existing test; a Go exit code of 0 with `[no tests to run]` is not release evidence.

Metadata tests cover all five JSONL parsers, observed timestamps/evidence, unknown preservation, DTO privacy and native-duration computation. Migration tests use the production transaction runner with injected faults at each checked-in SQL boundary for core 7/8/9/10/11 and cache 2; the schema-11 account-slot backfill, original schema/version/FTS state and later normal upgrade are checked.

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

## Earlier contract-fix checkpoint: `3f9730eb` (2026-12-12)

The following work was based on PR214 `1740bbe7` and merged as `3f9730eb`; the historical main `f5a52837` added the Windows SQLite path fix and passed CI48891018727. This is earlier evidence and does not cover the four additional regressions in the current ledger:

- `account_slot: 0` explicitly selects the shared native/default AGY profile; only slots 1–10 are isolated. Presence must survive create, direct send, runtime patch, assistant dispatch, queue drain, replay, restart, discovery, and node protocol JSON. Schema 11 persists `account_slot_explicit`; omitted slot requests retain legacy default behavior and an omitted/explicit mismatch returns `409 idempotency_conflict`. Old-daemon compatibility is gated by the authenticated Hello `session_account_slot_presence` capability before WSS send, including reconnect/replay paths; AGY vendor versions cannot authorize it.
- Release manifests retain the legacy `signature` canonical for old nodes and add `signature_v2` covering `download_url`. New verification prefers v2; legacy manifests are restricted to the configured Hub binary endpoint.
- SSE reconnect invalidates durable questions, approvals, and queue snapshots in addition to sessions, turns, and history. The reconnect regression must verify recovery after the replay ring is missed.
- AGY native history with native identity and the `agy-native` discovery marker reads only node-owned native storage; it clears the supplied workspace before entering the adapter. Workspace file search and new execution containment remain unchanged.

Recorded local evidence for that earlier checkpoint on 2026-12-12: full Go tests, `go vet`, and whole-repository race tests passed; focused capability/reconnect/claim-rollback tests passed at `-count=10`; the schema-10-to-11 isolated copy passed integrity and foreign-key checks and the old compatibility ceiling rejected schema 11 without mutation; updater/API manifest compatibility tests passed; `npm run build --prefix web` passed; Playwright passed 32/32; and all three requested cross-builds passed. Main CI48902808551 subsequently passed. New candidate verification, package publication, production snapshot/shadow/stop-write rollback rehearsal and deployment remain separate gates. Fixture and fake-peer results cannot prove installed AGY OAuth, external-model behavior, or node-upgrade acceptance.

The unstripped local candidate artifacts were written outside the repository to `/tmp/agf-v675-build`: `agf-darwin-arm64` (19,342,290 bytes, SHA-256 `9a5348bc43d817d72133d30fcb40e2b34df2341fe3e5b47a0884ad430bd5997f`), `agf-windows-amd64.exe` (20,676,608 bytes, SHA-256 `a8c8df0af7e340c15f1aa85864a8e06bf32e811d7ecfcc9448174f1476033da5`), and `fleet-hub-linux-amd64` (22,575,317 bytes, SHA-256 `ef7002524b590961b472bf16e250a701da855de43ef22ae38a5678cf03a73bc5`). These are earlier checkpoint verification artifacts only; they do not contain the four new corrections and are not current release artifacts. No release manifest or package was published at that checkpoint.
