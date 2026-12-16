# Go v6.5 T3 Capability Matrix & Evidence Ledger

- **Date**: 2026-12-10
- **Scope**: Go v6.5 T3 capability ledger, bidirectional control, immutable turn timeline, P0 node ownership guards, and Windows AGY slot hardening
- **Supersedes (for Go v6)**: Pre-v6 Python review findings in [`2026-12-10-agf-agy-t3code-cli-review.md`](2026-12-10-agf-agy-t3code-cli-review.md) remain pinned to Python commit `a3418517f2b44c83bc52bf8463797466afa45441` and do not apply to the Go v6 mainline.

> **Current status (`v6.8.0`–`v6.8.14`, 2026-12-16):** Mainline `main` advances through `v6.8.14` on **core schema 12 / cache schema 2** (`012_turn_checkpoints.sql`), with the `tencent-lh` Hub deployment running the `v6.8.x` line. Since `v6.8.0`, `BuildEngineCapabilityEntryWithBroker` enables `terminal_broker` (`supported`) across installed engines when the node-owned bounded interactive PTY broker (`internal/node/terminal`) is enabled; `v6.8.0`–`v6.8.14` also add the Git workbench, immutable turn checkpoints, multi-engine quota board, AGY anti-risk hardening / per-slot proxies / unified `installation_id` / `TOS_DISABLED` & `VALIDATION_REQUIRED` quarantine + explicit Slot 0 refresh + cross-restart/reconnect quota cooldown (`RefreshAGYQuotaAutoWithCooldown`), default AGY `full-access` permissions (`v3` stripping `unsandboxed(*)`), unified input mode (`altScreenMode=always`, conflict-free `ctrl+z`/`alt+v` keybindings), hardened ACP `allow_once` & open model matching, removing fake `SSH_CONNECTION` injection in favor of `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` + `antigravity-keyring-unavailable` to restore local clipboard image/file paste (while preserving genuine parent `SSH_CONNECTION`), Windows hidden Task Scheduler launcher / interactive console & Job Object signal handling / supervised self-upgrade / `ProbeEngineVersion` cache, `UpsertDiscoveredSession` `StatusError` stale-idle protection, Hub `ReconcileStaleCommands` (`2h` cutoff), Daemon RFC 6455 WebSocket `conn.Ping` keepalive (`20s`/`10s`), and `zcode 0.18.4` `--output-format stream-json` CLI parsing (`--cwd`, `--mode`, `--resume`, `-p`, omitting unsupported `--model`).
>
> **Historical status (2026-12-12):** The reviewed main code baseline on 2026-12-12 was `2969f74b` after PR #216, including `3f9730eb` contract fixes and Windows SQLite path separation; source then supported **core 11/cache 2**. [CI48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) passed all four product jobs on merged main; implementation CI [48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) passed all four product jobs for the exact implementation SHA. Follow-up candidate `80a953760488966b4aa882ed363ffff61b9bd3e6` added discovery/wait-state, disabled-queue publication, release-staging boundary fixes and updater-aligned optional signature handling; candidate [CI48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) passed all four product jobs for that exact SHA, and the implementation merged into `main`. At that 2026-12-12 snapshot, recorded production was **v6.7.4/`1740bbe7`, core 10/cache 2** and target v6.7.5 was not yet deployed. See [the plan comparison](../superpowers/plans/2026-12-10-v6-backend-adaptation.md#current-plan-conformance-and-boundaries-2026-12-12) and [Testing](../testing/README.md). The v6.5 title records the ledger's origin.

---

## 1. Single Mainline Baseline

- **Repository**: `github.com/dengyie/agent-fleet` (`main` branch)
- **Runtime**: Pure-Go `CGO_ENABLED=0` static binaries (`fleet-hub` and `agf`) with embedded `modernc.org/sqlite` and React 19 / TypeScript SPA (`web/dist`)
- **Python Coexistence**: None — zero Python Hub, runner, or ACP runtime coexists in the v6 mainline
- **Wire & API Surface**:
  - Node capability ledger: `NodeTelemetry.EngineCapabilities` populated by `ProbeEngineVersion` / `BuildEngineCapabilityEntryWithBroker` (`internal/node/agents/capabilities.go`), served via `GET /api/v1/nodes/{id}/capabilities`
  - Bidirectional questions: `FrameQuestionRequest` -> `StatusWaitingInput` (`waiting_input`), `GET /api/v1/sessions/{id}/questions`, `POST /api/v1/sessions/{id}/answer`
  - Active steer & runtime metadata: `POST /api/v1/sessions/{id}/steer` (`live_stdin` vs `queue_fallback`), `PATCH /api/v1/sessions/{id}/runtime`
  - Immutable turn timeline & checkpoints: SQLite Schema v6 (`006_v65_t3_turn_timeline.sql`) + Schema v12 (`012_turn_checkpoints.sql`) enforcing `(session_id, command_id)` uniqueness on `turn_results` and recording `checkpoint_ref` / `checkpoint_tree` / `checkpoint_state`
  - Interactive PTY terminal broker & Git workbench (`v6.8.0+`): `/api/v1/sessions/{id}/terminals` & `/api/v1/terminals/{tid}/*`; `/api/v1/sessions/{id}/git/*` & `/api/v1/sessions/{id}/turns/{turnId}/revert`
  - AGY anti-risk policy & slot config (`v6.8.0+`): `PUT /api/v1/nodes/{id}/agy/policy`, `POST /api/v1/nodes/{id}/agy/slot-config`, and explicit `slot_explicit` quota refresh via `POST /api/v1/nodes/{id}/agy/refresh-quota`

---

## 2. Historical Host Observations and Isolation Contract (2026-12-11)

The versions below are dated observations, not a fresh installed-version inventory. Isolation entries describe the numbered-slot adapter contract; slot 0 shares native state and is not isolated. A daemon's support for explicit-zero wire semantics is negotiated by `HelloPayload.ProtocolCapabilities["session_account_slot_presence"]`, independently of these vendor versions.

| Host ID | Platform | Native `agy` Binary Version | Numbered-Slot Isolation Contract |
| --- | --- | --- | --- |
| `win-local` | Windows `amd64` | `1.5.27` *(historical read-only initialize handshake; not current installed telemetry)* | Reparse point / symlink rejection (`FILE_ATTRIBUTE_REPARSE_POINT`) + owner-only NTFS ACL (`icacls /inheritance:r /grant:r *<SID>:(OI)(CI)F`, `.acl-owner-v1` marker) |
| `mac-local` | macOS `arm64` | `1.5.25` *(2026-12-11 telemetry; current installation requires a fresh observation)* | Symlink rejection across path components + `0700` private slot home |

> Note: When a CLI binary is absent on a given host (`ProbeEngineVersion` returns `installed = false`), `BuildEngineCapabilityEntryWithBroker` marks `file_broker` and `terminal_broker` as `unsupported` (`source: adapter_contract`) and all remaining 15 dimensions as `unsupported` (`source: binary_probe`, reason: `"CLI binary not detected on node"`). When Hub telemetry predates v6.5 capability reporting, `GET /api/v1/nodes/{id}/capabilities` returns `unknown` (`source: hub_fallback`).

---

## 3. Full 17-Dimension T3 Capability Ledger

The statuses below reflect the `adapter_contract` emitted by `BuildEngineCapabilityEntryWithBroker` (`internal/node/agents/capabilities.go`) when the corresponding engine CLI binary is installed on the node (and `terminal_broker_enabled: true` in `v6.8.0+`).

### 3.1 Summary Matrix (`supported` / `partial` / `unsupported`)

| # | Dimension | `agy` (`acp`) | `claude_code` (`stream_json`) | `codex` (`jsonl`) | `zcode` (`cli`) | `hermes` (`cli`) | `pi` (`cli`) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `native_terminal` | `supported` | `supported` | `supported` | `supported` | `supported` | `partial` |
| 2 | `slot_isolation` | `supported` | `unsupported` | `unsupported` | `unsupported` | `unsupported` | `unsupported` |
| 3 | `exact_resume` | `supported` | `supported` | `supported` | `supported` | `supported` | `unsupported` |
| 4 | `streaming_text` | `supported` | `supported` | `supported` | `supported` | `supported` | `unsupported` |
| 5 | `tool_timeline` | `supported` | `supported` | `supported` | `supported` | `supported` | `unsupported` |
| 6 | `permission_approval` | `partial` | `supported` | `partial` | `partial` | `partial` | `unsupported` |
| 7 | `generic_question` | `partial` | `partial` | `partial` | `partial` | `partial` | `unsupported` |
| 8 | `active_steer` | `supported` | `partial` | `partial` | `partial` | `partial` | `unsupported` |
| 9 | `cancel_interrupt` | `supported` | `supported` | `supported` | `supported` | `supported` | `unsupported` |
| 10 | `model_mode_control` | `supported` | `supported` | `partial` | `partial` | `partial` | `unsupported` |
| 11 | `usage_cost` | `supported` | `supported` | `partial` | `supported` | `supported` | `unsupported` |
| 12 | `plan_checkpoint` | `supported` | `supported` | `partial` | `partial` | `partial` | `unsupported` |
| 13 | `subagent_background` | `supported` | `supported` | `partial` | `partial` | `partial` | `unsupported` |
| 14 | `per_turn_diff` | `supported` | `supported` | `supported` | `supported` | `supported` | `unsupported` |
| 15 | `file_broker` | `partial` | `unsupported` | `unsupported` | `unsupported` | `unsupported` | `unsupported` |
| 16 | `terminal_broker` | `supported` *(when broker enabled)* | `supported` *(when broker enabled)* | `supported` *(when broker enabled)* | `supported` *(when broker enabled)* | `supported` *(when broker enabled)* | `supported` *(when broker enabled)* |
| 17 | `capture_quality` | `partial` | `partial` | `partial` | `partial` | `partial` | `unsupported` |

In `v6.8.0+`, when the node-owned bounded interactive PTY broker is enabled (`terminal_broker_enabled: true`), the AGY column has 13 `supported` and 4 `partial` dimensions at the adapter-contract level (12 `supported`, 4 `partial`, 1 `unsupported` when `terminal_broker` is disabled, and `Pi` always reports `terminal_broker` per the node's broker setting while keeping its remaining adapter dimensions `unsupported`). This supports the low-intrusion T3-alignment direction, but it is not a percentage of real T3 product parity: native TUI control stays separate, permission/question and capture quality remain partial, general unrestricted file brokerage remains disabled, and installed-vendor behavior requires direct evidence.

### 3.2 Source & Boundary Notes per Dimension

All implemented dimension statuses below originate from `source: adapter_contract` when the binary is detected (with `installed`/`version` from `ProbeEngineVersion` under a `2s` timeout and path/secret redaction):

| Dimension | Truthful Contract & Boundary |
| --- | --- |
| `native_terminal` | `supported` for `agy`, `claude_code`, `codex`, `zcode`, `hermes` (interactive CLI launch available); `partial` for `pi` (CLI binary detected, no headless Go adapter registered in node manager). |
| `slot_isolation` | `supported` only for `agy` (Windows owner-only NTFS ACL + `FILE_ATTRIBUTE_REPARSE_POINT` check; Unix `0700` private `HOME` + symlink check across slots `1`–`10`; slot 0 is shared native state, not isolated); `unsupported` for `claude_code`, `codex`, `zcode`, `hermes`, `pi`. |
| `exact_resume` | `supported` for `agy` through negotiated ACP exact native-session resume; missing capability or resume failure is a bounded failure without a new-session fallback, `claude_code` (`--resume` native session ID), `codex` (`codex exec resume <thread_id> --json`), `zcode` / `hermes` (`--resume`); `unsupported` for `pi`. |
| `streaming_text` | `supported` for `agy` (ACP message/thought chunks) and `claude_code` (stream-json deltas), `codex` (`item.updated` / `item.completed` JSONL), `zcode` (`--output-format stream-json` NDJSON `model.streaming` `text_delta`/`reasoning_delta` with `turn.completed`/`result` fallback), `hermes` (CLI JSON events); `unsupported` for `pi`. |
| `tool_timeline` | `supported` for `agy`, `claude_code`, `codex` (`command_execution`, `mcp_tool_call`, `file_change`), `zcode` (`tool.updated` normalized to `tool_call`/`tool_result` plus legacy JSONL), `hermes`; `unsupported` for `pi`. |
| `permission_approval` | `partial` for `agy` (manager confirm-mode and ACP permission handling are implemented, but installed-vendor wire acceptance remains separate); `supported` for `claude_code` (confirm-mode pre-approval + SDK permission requests); `partial` for `codex` (`codex exec --json` is non-interactive by default), `zcode`, `hermes`; `unsupported` for `pi`. |
| `generic_question` | `partial` for `agy` (ACP interaction questions and elicitation forms are mapped to the Hub question flow, but installed-vendor wire acceptance remains separate); `partial` for `claude_code` (single-question SDK `AskUserQuestionPermissionDialog`; other dialog kinds and multi-question requests are cancelled); `partial` for `codex`, `zcode`, `hermes` (hooked when emitted, rare on non-interactive runs); `unsupported` for `pi`. |
| `active_steer` | `supported` for `agy` through concurrent ACP prompt/session steering with queue fallback; `partial` for `claude_code`, `codex`, `zcode`, and `hermes` (active sessions can use live steering when the provider transport permits it; one-shot/offline turns fall back honestly to the `queue_fallback` priority queue); `unsupported` for `pi`. |
| `cancel_interrupt` | `supported` for `agy`, `claude_code`, `codex`, `zcode`, `hermes` (context cancellation + `session.stop` interruption); `unsupported` for `pi`. |
| `model_mode_control` | `supported` for `agy` through ACP-advertised model/mode/configuration controls; requested settings are gated by the negotiated session contract and `claude_code` (`--model` + manager confirm/ask mode controls); `partial` for `codex` (`--model` flag; effort/mode rely on manager/CLI defaults), `zcode` (`--mode` mapped to `yolo`/`build`/`edit`/`plan`/`guarded`; `--model` omitted because `zcode 0.18.4` rejects it, harvesting `modelId` from `turn.started`/`session.updated`), and `hermes` (`--model` flag; effort/mode rely on manager/CLI defaults); `unsupported` for `pi`. |
| `usage_cost` | `supported` for `agy`, `claude_code` (includes cache tokens + `total_cost_usd`), `zcode` (camelCase `inputTokens` + `cacheReadTokens` + `cacheWriteTokens`, `outputTokens`, `costUsd`/`totalCostUsd`, plus legacy snake_case), `hermes`; `partial` for `codex` (tokens on `turn.completed`; `cost_usd` depends on CLI output); `unsupported` for `pi`. |
| `plan_checkpoint` | `supported` for `agy`, `claude_code` (`plan_update` / `todo` / `checkpoint` collected into `turn_results.plan_json`); `partial` for `codex`, `zcode`, `hermes` (normalized when emitted by CLI); `unsupported` for `pi`. |
| `subagent_background` | `supported` for `agy`, `claude_code` (`subagent_event` / `background_task` collected into `turn_results.subagents_json`); `partial` for `codex`, `zcode`, `hermes` (normalized when emitted by CLI); `unsupported` for `pi`. |
| `per_turn_diff` | `supported` for `agy`, `claude_code`, `codex`, `zcode`, `hermes` (bounded git diff with explicit `capture_state` stored per turn); `unsupported` for `pi`. |
| `file_broker` | `partial` for `agy` because the adapter serves workspace-contained read-only ACP `fs/read_text_file`; `unsupported` for the other five engines. The general managed file/terminal broker remains disabled. |
| `terminal_broker` | `supported` across installed engines when the node-owned bounded interactive PTY broker (`internal/node/terminal`, `terminal_broker_enabled: true`) is enabled (`"Node-owned bounded interactive PTY broker enabled"`, max 4 terminals/node, 64 KiB scrollback, workspace-contained); `unsupported` when disabled (`"Managed file/terminal capability broker is not enabled; execution delegates to local CLI sandbox"`). |
| `capture_quality` | `partial` for `agy`, `claude_code`, `codex`, `zcode`, `hermes` (live ACP/stream-json/JSONL turns capture full streamed output, whereas SQLite/JSONL/rollout session discovery uses bounded summaries); `unsupported` for `pi`. |

---

## 4. `v6.8.0`–`v6.8.14` Capability & Hardening Addendum (2026-12-16)

- **AGY Permissions, Input, ACP, Clipboard Paste & Quota Cooldown Hardening (`v6.8.9`–`v6.8.14`)**:
  - `internal/node/agents/agy_profile.go` removes fake `SSH_CONNECTION` injection (`127.0.0.1 0 127.0.0.1 0`) — preserving any genuine parent `SSH_CONNECTION` while enforcing file-based isolated token storage via `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`, isolated `HOME`/`GEMINI_HOME`/`XDG_*`, and `antigravity-keyring-unavailable` — so `agy`'s `terminal_info_manager` no longer misclassifies local terminals as `ssh=true` and restores local clipboard image/file paste (`Cmd+V`/`Ctrl+V`/`Alt+V`). It also seeds unified input mode (`altScreenMode: "always"`, conflict-free `ctrl+z` undo / `alt+v` paste keybindings filtering whitespace-only entries), migrates permissions `v2 -> v3` removing invalid `unsandboxed(*)` rules (leaving the 7 valid wildcard rules) while preserving custom user rules, and `agy_acp.go` adds open model-name matching and hardened `allow_once` option selection rejecting negative/`disapprove` fallbacks.
  - `agy_quota.go` + `sync.go` add `RefreshAGYQuotaAutoWithCooldown` and `Syncer.periodicAGYQuotaCooldown` (80% of `quota_probe_interval_minutes` via `quota-cache.json` `UpdatedAt`, bypassing cooldown on manual refresh and fast sub-minute test intervals) so WS reconnects and daemon restarts do not trigger redundant probes.
- **Hub Reconciliation, Daemon Keepalive & Windows Runtime (`v6.8.10`, `v6.8.13`)**:
  - `internal/hub/store/sessions.go` + `internal/hub/app.go` add `ReconcileStaleCommands` (`staleCommandCutoff = 2h`) transitioning stuck `pending`/`dispatched`/`running` commands and linked `session_message_operations` to `failed`/`stale_timeout` before `ReconcileStaleRunningSessions` in `runMaintenanceOnce`.
  - `internal/node/daemon/daemon.go` sends RFC 6455 WebSocket `conn.Ping` keepalives every `20s` (`10s` timeout) alongside heartbeats; `v6.8.10` adds Windows interactive console & Job Object signal handling and `ProbeEngineVersion` TTL caching.

- **ZCode `0.18.4` `--output-format stream-json` Alignment (`v6.8.8`)**: `internal/node/agents/zcode.go` switches ZCode CLI execution from `--json` to `--output-format stream-json` (`--cwd`, `--mode` mapped to `yolo|build|edit|plan|guarded`, `--resume`, `-p`, omitting `--model` which `zcode 0.18.4` rejects), tracks `sessionId`/`turnId`, harvests `modelId` and silent intermediate usage from `turn.started`/`session.updated`, maps `model.streaming`, `tool.updated`, `turn.failed`, `turn.completed`, and `result` (including camelCase usage deduplication and fallback assistant message emission), and retains legacy JSONL and desktop bridge compatibility.

- **Bounded Interactive PTY `terminal_broker` (`v6.8.0`)**: Implemented in `internal/node/terminal` (`manager.go`, `pty_unix.go`, `pty_windows.go`) and `internal/hub/api/terminal_handlers.go` with lazy `xterm` UI loading (`web/src/components/workspace/SessionTerminalPane.tsx`), capped at 4 concurrent terminals/node, 64 KiB scrollback ring, 16 KiB input frames, and 16 ms / 8 KiB coalesced SSE output.
- **Git Workbench & Turn Checkpoints (`v6.8.0`, `v6.8.5`)**: `internal/node/agents/checkpoint.go` snapshots pre-revert/per-turn trees into `refs/agf/checkpoints/*` and `refs/agf/safety-backups/*` using isolated `GIT_INDEX_FILE` without mutating `.git/index` or `HEAD`; `git_workbench.go` and `git_handlers.go` add workspace-contained Git status, checkout, commit, push, and checkpoint revert.
- **Multi-Engine Quota Board (`v6.8.0`)**: `internal/node/agents/engine_usage.go` and `web/src/components/usage/NodeEngineQuotaBoard.tsx` surface read-only local quota/usage summaries for `agy`, `codex`, and `claude_code`.
- **AGY Anti-Risk Hardening, Quarantine & Default Permissions (`v6.8.0`–`v6.8.7`)**:
  - Per-slot `auth_method` (`oauth-personal`, `oauth-business`, `gemini-api-key`, `agent-platform`), write-only API key, and per-slot `proxy_url` isolation (`agy_slot_config.go`), plus `AGYPolicySummary` concurrency cap and probe jitter.
  - Default `full-access` permissions (`always-proceed`, `agf agy permissions show|apply`, `NewSessionModal` defaulting AGY mode to `full-access`).
  - Unified `installation_id` synchronization (`cliDir > acpDir > usageHome`), `RefreshAGYQuotaAuto` circuit breaker skipping `ineligible`/`auth_failed` slots, `SlotExplicit` disambiguation so Slot 0 refresh (`RefreshAGYQuotaSlot(ctx, 0)`) probes only Slot 0, `TOS_DISABLED` quarantine preservation across `agy usage --json` HTTP 200 probes (cleared only on logout/login or a successful real generation turn), and `AGYControlMatrix` badges (`ToS 封禁` + appeal link, `需身份验证`).
- **Windows Service/Upgrade & Hub Session Sync Hardening (`v6.8.2`–`v6.8.7`)**: Hidden Windows subprocess spawning (`procutil`), `daemon-launcher.vbs` Task Scheduler launcher + `daemon_lock_windows.go`, `AGF_WINDOWS_SUPERVISED=1` `.upgrade-done` handoff in `swap_windows.go`, `UpsertDiscoveredSession` `StatusError` stale-idle protection (`internal/hub/store/sessions.go`), and `tencent-lh` Hub deployment alignment.

---

## 5. Evidence Boundary

### 5.1 Historical Coverage and Current Verification Entry Points

The following suites originated with the Go v6.5 work and remain verification entry points. Their presence and historical results do not establish a fresh pass for a later release candidate; dated fresh commands/results and matching-head CI are tracked in [Testing](../testing/README.md):

- **Go Static & Unit Suites (`internal/protocol`, `internal/hub/store`, `internal/node/agents`, `internal/node/daemon`, `internal/node/cli`, `internal/hub/api`)**:
  - `go vet ./...` and `go test -count=1 ./...` across the full Go module (`CGO_ENABLED=0` compatible).
- **SQLite Schema v6 Migration & Turn Immutability (`internal/hub/store/v65_test.go`, `migrations/006_v65_t3_turn_timeline.sql`)**:
  - Fresh and v5-upgraded SQLite migrations (`TestV65MigrationFreshAndFromV5`), `(session_id, command_id)` uniqueness & immutability (`TestV65SaveTurnResultImmutabilityByCommandID`), and discovery metadata persistence (`TestV65UpsertDiscoveredSessionPersistsModelAndMode`).
- **P0 Cross-Node WebSocket Security & Monotonic Command State (`internal/hub/api/v65_t3_test.go`, `internal/hub/store/v65_test.go`)**:
  - Rejects spoofed cross-node `FrameCommandAck`, `FrameCommandResult`, `FrameTurnResult`, `FrameApprovalRequest`, `FrameQuestionRequest`, and `FrameStreamEvent` frames (`TestV65NodeOwnershipEnforcementAndLateAck`), and guards `UpdateCommandStatusForNode` against late non-terminal rollbacks (`TestV65UpdateCommandStatusForNodeOwnershipAndTerminalGuards`).
- **Isolated Subprocess Bidirectional Control & Daemon WS Pipeline (`internal/node/agents/v65_t3_test.go`, `internal/node/daemon/v65_t3_daemon_test.go`)**:
  - Bidirectional `question_answer` and `AskUserQuestion` handling (`TestV65GenericUserQuestionAndAskUserQuestion`), live `active_steer` vs truthful `queue_fallback` (`TestV65LiveActiveSteerAndHonestFallback`), per-turn timeline/diff collector (`TestV65PerTurnTimelineCollectorAndCaptureTurnDiffState`), capability probing (`TestV65CapabilityLedgerTruthfulnessAndVersionProbe`), and end-to-end daemon WSS framing (`TestV65DaemonCapabilitiesQuestionSteerAndTurnTimelineWS`).
- **Concurrent 2-Slot AGY Isolation & Windows ACL/Reparse Hardening (`internal/node/agents/v65_t3_test.go`)**:
  - Concurrent `slot-1` + `slot-2` isolated `HOME` execution plus Windows reparse-point/symlink rejection and owner-only NTFS ACL (`icacls`) enforcement (`TestV65AGYIsolationHardeningAndConcurrentSlots`).
- **Frontend Build & Playwright Chromium E2E (`web/`)**:
  - `npm run build` (TypeScript + Vite bundle, including `ClarifyQuestionCard`, `AgentTaskChecklist`, and `NodeCapabilityMatrix`) and `npm run test:e2e` (Playwright Chromium E2E suite).

### 5.2 Pending User-Triggered Real Acceptance (Explicitly NOT Claimed by CI / Fixtures)

CI suites, mock/helper subprocesses, and Playwright fixtures **do not** prove real external vendor behavior. The following remain explicitly pending direct acceptance on the relevant installed node/account:

1. **Real Google OAuth Login & Logout**: Real browser/device OAuth flows against the currently installed `agy` versions on `win-local` and `mac-local` (the `win-local` `1.5.27` handshake is historical read-only evidence, not an installed-version claim) verifying default account non-contamination.
2. **Real Google Model Streaming & Multi-Account Quota Exhaustion**: Real upstream model streaming, long-context `steer`/`question`/`cancel`, and quota/account binding across live Google accounts. A quota failure must not replay the prompt on another account.
3. **Live Production Post-Upgrade Rollout Verification**: Post-cutover health, signed `agf upgrade`, live node capability telemetry from `win-local` and `mac-local`, and real end-to-end operator session verification on production Hub. Use the executable [installed-node acceptance checklist](../testing/README.md#installed-node-acceptance-macos-and-windows) and retain the installed binary/version, exact commands, and redacted logs; CI and fixture results cannot close this gate.
