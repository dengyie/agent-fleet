# AgentFleet v6 Architecture

This document is the canonical architectural reference for **AgentFleet v6** (`github.com/dengyie/agent-fleet`). It covers the technology stack, engine matrix, zero-trust node security, storage layout, Hub subsystems, and Shadow Instance v5-to-v6 cutover SOP.

For the pre-v6 Python AGF/AGY review and migration handoff, see [`AGF / AGY CLI: Python ACP Review and v6 T3 Capability Handoff`](reviews/2026-12-10-agf-agy-t3code-cli-review.md). Its findings are pinned to historical commits. The current adapter contract is in [`Go v6.5 T3 Capability Matrix & Evidence Ledger`](reviews/2026-12-10-go-v6-t3-capability-matrix.md); its filename records the ledger's origin, not the current release.

> **Current Baseline (`v6.8.0`–`v6.8.14`, 2026-12-16):** Mainline `main` advances through `v6.8.14` on **core schema 12 / cache schema 2** (`012_turn_checkpoints.sql`), with the `tencent-lh` Hub deployment running the `v6.8.x` line while installed node rollouts remain independently versioned via `agf upgrade`. Key additions since v6.7.x:
> - **Node-Owned Bounded Interactive PTY `terminal_broker`** (`internal/node/terminal`, `internal/hub/api/terminal_handlers.go`, lazy-loaded `xterm` chunk in `SessionTerminalPane.tsx`): up to 4 active terminals/node, 64 KiB scrollback, 16 KiB input cap, 16 ms / 8 KiB coalesced `terminal.output` frames, and workspace containment.
> - **Turn Checkpoints & Git Workbench** (`internal/node/agents/checkpoint.go`, `git_workbench.go`, `internal/hub/api/git_handlers.go`): immutable `refs/agf/checkpoints/*` and `refs/agf/safety-backups/*` via isolated `GIT_INDEX_FILE`, `POST /api/v1/sessions/{id}/turns/{turnId}/revert`, and Git status/checkout/commit/push/revert-ref controls.
> - **Multi-Engine Quota Board** (`internal/node/agents/engine_usage.go`, `NodeEngineQuotaBoard.tsx`): read-only local quota/usage summaries for `agy`, `codex`, and `claude_code` via `/api/v1/usage/summary`.
> - **AGY Anti-Risk Hardening, Per-Slot Proxies & Default Full-Access Permissions** (`agy_slot_config.go`, `agy_quota.go`, `agy_profile.go`, `agy_acp.go`, `agy_turn_outcome.go`, `internal/node/cli/agy.go`): per-slot auth methods (`oauth-personal`, `oauth-business`, `gemini-api-key`, `agent-platform`) and `proxy_url` isolation, `AGYPolicySummary` concurrency/jitter/auto-probe controls, unified `installation_id` across `cliDir`/`acpDir`/`usageHome`, auto-probe circuit breaker (`RefreshAGYQuotaAuto`), cross-restart/cross-reconnect quota probe cooldown (`RefreshAGYQuotaAutoWithCooldown` at 80% of `quota_probe_interval_minutes` via `quota-cache.json` `UpdatedAt`), explicit `slot_explicit` handling for Slot 0 (`RefreshAGYQuotaSlot`), `TOS_DISABLED`/`VALIDATION_REQUIRED` quarantine preservation across `agy usage --json` HTTP 200 probes (cleared only on logout/login or a successful real generation turn), default `full-access` / `always-proceed` permissions (`v3` removing invalid `unsandboxed(*)` while preserving custom rules), unified input mode (`altScreenMode: "always"` and conflict-free `ctrl+z`/`alt+v` keybindings with whitespace filtering), open model-name matching, hardened ACP permission fallback rejecting negative/`disapprove` options, and file-based isolated token storage via `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` + `antigravity-keyring-unavailable` without fake `SSH_CONNECTION` injection (preserving genuine parent `SSH_CONNECTION` while restoring local `Cmd+V`/`Ctrl+V`/`Alt+V` clipboard image/file paste).
> - **Hub Reconciliation, Daemon Keepalive & Windows Lifecycle (`v6.8.2`–`v6.8.13`)** (`internal/hub/app.go`, `internal/hub/store/sessions.go`, `internal/node/daemon/daemon.go`, `internal/node/procutil`, `internal/node/cli/install.go`, `daemon_lock_windows.go`, `internal/node/updater/swap_windows.go`): `UpsertDiscoveredSession` preserves `StatusError` against stale/equal-timestamp `StatusIdle` discovery; Hub `ReconcileStaleCommands` (`staleCommandCutoff = 2h`) marks stuck `pending`/`dispatched`/`running` commands and linked `session_message_operations` as `failed`/`stale_timeout` immediately before `ReconcileStaleRunningSessions`; Daemon runs RFC 6455 WebSocket `conn.Ping` keepalive (`20s` interval / `10s` timeout); `ProbeEngineVersion` caches binary version probes; Windows hides background subprocesses (`CREATE_NO_WINDOW`), hardens interactive console & Job Object signal handling, uses `daemon-launcher.vbs` under Task Scheduler with a single-instance daemon lock, and coordinates supervised self-upgrade via `AGF_WINDOWS_SUPERVISED=1` and `.upgrade-done`.
> - **ZCode `0.18.4` `--output-format stream-json` CLI Alignment (`v6.8.8`)** (`internal/node/agents/zcode.go`): switches headless CLI invocation from `--json` to `--output-format stream-json` (`--cwd`, `--mode`, `--resume`, `-p`, omitting `--model`), parses `turn.started`, `session.updated`, `model.streaming`, `tool.updated`, `turn.failed`, `turn.completed`, and `result` with camelCase `usage` deduplication and fallback message handling, while preserving legacy JSONL and `integrations/zcode` desktop bridge support.

*Historical checkpoint (2026-12-12):* As of 2026-12-12, the reviewed main code baseline was `2969f74b`, merged from PR #216. Matching-head [CI48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) passed all four product jobs; PR #217 later synchronized documentation. That checkpoint included migration 011 and core schema 11/cache schema 2.

Recorded production remains **v6.7.4 at `1740bbe7`**, **core 10/cache 2**. The target **v6.7.5** release has not been deployed. The latest acceptance found queue continuation, native-history identity, cancelled terminal input, and legacy updater redirect gaps; PR #215 fixes all four, and PR #216 adds queue/release boundary hardening. Matching-head CI48927528600 is green. The follow-up candidate `80a953760488966b4aa882ed363ffff61b9bd3e6` adds discovery/wait-state protection, disabled-queue terminal publication, bounded release staging verification, and updater-aligned optional signature handling; candidate CI [48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) passed all four product jobs for that exact SHA. The implementation is merged into `main` but is not deployed. Schema-11 shadow/stop-write rollback, package publication, production cutover and installed-vendor acceptance remain separate release gates. See [the plan comparison](superpowers/plans/2026-12-10-v6-backend-adaptation.md#current-plan-conformance-and-boundaries-2026-12-12) and [Testing](testing/README.md) for evidence and release gates. PR212 `90a7c9d9` remains a historical ACP runtime checkpoint.

---

## 1. Technology Stack

AgentFleet v6 standardizes on two zero-CGO single-binary Go executables and a modern React frontend:

| Layer | Technology | Purpose |
| --- | --- | --- |
| **Language & Runtime** | Go (`go.mod` toolchain, `CGO_ENABLED=0`) | Cross-platform static binaries for `fleet-hub` and `agf` (Linux, macOS, Windows) |
| **Database** | `modernc.org/sqlite` | Pure-Go embedded SQLite (WAL mode, FTS5) with zero C compiler dependency |
| **Transport** | `github.com/coder/websocket` + `net/http` SSE | Outbound WSS node tunnel (`/api/v1/node/ws`) and Hub-to-browser SSE (`/api/v1/stream`) |
| **CLI Framework** | `github.com/spf13/cobra` + `gopkg.in/yaml.v3` | Unified `fleet-hub` and `agf` subcommands and YAML configuration |
| **Cryptography** | `crypto/ed25519`, `crypto/sha256`, `Noise_XX_25519_AESGCM_SHA256` | Node identity, signed commands/releases, content-addressed artifacts, encrypted settings (`KeyRing`), and Muse Noise XX transport |
| **Frontend** | React 19 + TypeScript + `awesome-ui` | Single-page application under `web/`, built to `web/dist` and served by `fleet-hub` |

The current frontend adaptation and interaction plan is documented in [`docs/superpowers/plans/2026-12-10-v6-frontend-adaptation.md`](superpowers/plans/2026-12-10-v6-frontend-adaptation.md). It is the implementation checklist for restoring the verified workbench theme/settings overlay and completing session creation, AGY selection and live feedback against the v6 API.

---

## 2. Engine Matrix & Node Lifecycle

### Published v6.7.4 Engine Adapters and T3code Alignment

Web users can inspect transcripts, send prompts, queue/steer messages, interrupt/stop, and approve actions across five native engines:

| Engine ID | Published v6.7.4 mode | Contract and boundary |
| --- | --- | --- |
| `claude_code` | Native CLI + rollout discovery | Preserve the current adapter; harden Hub ownership checks, safe DTOs and durable event/message receipts without moving execution off-node. |
| `codex` | Native CLI + rollout discovery | Preserve the current adapter; app-server protocol changes require a separate provider contract and acceptance. |
| `zcode` | CLI (`--output-format stream-json` NDJSON) + `integrations/zcode` desktop bridge | Use `zcode 0.18.4` `--output-format stream-json` (`--cwd`, `--mode`, `--resume`, `-p`, omitting `--model`) and desktop bridge; report capability and capture evidence per source. |
| `hermes` | Native adapter | Preserve current execution and history reading; do not infer unsupported controls. |
| `agy` | Official node-owned ACP adapter; shared native profile `0`, isolated profiles `1`–`10` | Interactive sessions use the persistent, per-session `agy acp` runtime, exact native session identity, selected-profile authentication, and bounded control. Login remains user initiated. See [Native Session API](native-session-api.md) and [the adaptation plan](superpowers/plans/2026-12-10-v6-backend-adaptation.md). |

PR214 preserves the node-owned ACP runtime developed through PR210–PR212. Workspace containment, exact filesystem error codes, asynchronous steer, inactivity watchdog, loopback callback forwarding, and web/terminal login controls follow the t3code contract. The runtime keeps one ACP child per session/profile and resumes the exact native ID only when ACP resume is negotiated; quota failure never authorizes replay to another account. Post-turn AGY quota refreshes are drained before the daemon exits. Existing AGY history remains readable, while installed-binary compatibility and exact legacy-session resume still require user-driven macOS/Windows acceptance. The production node rollout is separate from the Hub release.

PR214 also preserves the low-intrusion local CLI split: `agf agy` launches the native TUI through the existing passthrough path, while controlled chat uses the official T3-style ACP path. Fleet does not inject remote control into the native TUI. Profile `0` shares the user's native AGY state; only profiles `1`–`10` receive Fleet isolation.

Main `3f9730eb` preserves explicit `account_slot: 0` across create/send/runtime updates, durable queues and replay, restart and assistant dispatch. Its compatibility contract uses `HelloPayload.ProtocolCapabilities["session_account_slot_presence"]` from the authenticated daemon connection. An explicit-zero command must be rejected before sending when that connection has not advertised support; AGY vendor version strings are not a substitute. PR #215 adds the queue fix that restores idle, publishes the lifecycle update, and resumes draining after a deterministic pre-send rejection; focused, repository and matching-head CI gates pass.

The post-merge boundary audit also preserves `waiting_input` during native-session discovery and resolves a queued operation whose operator was disabled after acceptance. The rejected queue head is marked with a terminal `rejected` receipt and published as a `queue.updated` event before the next queued operation is selected, so it cannot starve later work or remain stale in browser snapshots.

### Truthful T3 Capability Ledger, Bidirectional Control & Slot Hardening (introduced in v6.5)

- **17-Dimension Truthful Capability Ledger**: `internal/node/agents/capabilities.go` probes real CLI binaries (`ProbeEngineVersion` with a `2s` timeout and path/secret sanitization) and populates `NodeTelemetry.EngineCapabilities` via `BuildEngineCapabilityEntryWithBroker`. The Hub exposes the per-node ledger at `GET /api/v1/nodes/{id}/capabilities` with explicit `supported` / `partial` / `unsupported` / `unknown` evidence per dimension. Since `v6.8.0`, `terminal_broker` reports `supported` across installed engines when the node-owned bounded interactive PTY broker (`internal/node/terminal`, `terminal_broker_enabled: true`) is active, and `unsupported` when disabled. AGY `file_broker` remains `partial` for workspace-contained read-only ACP file reads, while general unrestricted file brokerage remains disabled.
- **Generic User Questions & Active Steer**:
  - Nodes emit `FrameQuestionRequest` frames (`internal/protocol/envelope.go`), transitioning sessions to `StatusWaitingInput` (`waiting_input`), surfaced via `GET /api/v1/sessions/{id}/questions` and answered via `POST /api/v1/sessions/{id}/answer` with `client_token` idempotency and secret redaction.
  - `POST /api/v1/sessions/{id}/steer` truthfully distinguishes live ACP prompt/session steering for AGY and `live_stdin` (`dispatched` mid-turn injection on other bidirectional provider sessions) from `queue_fallback` (`queued_priority` priority queue insertion when offline, non-interactive, or explicitly requested).
  - `PATCH /api/v1/sessions/{id}/runtime` updates session `account_slot`, `rotation_group`, `model`, `effort`, and `mode`.
- **Windows Native AGY Numbered-Slot Hardening (`1`–`10`)**: `agy_isolation_windows.go` and `agy_isolation_unix.go` walk every path component to reject symlinks and Windows reparse points (`FILE_ATTRIBUTE_REPARSE_POINT`), and enforce owner-only NTFS ACLs (`icacls /inheritance:r /grant:r *<SID>:(OI)(CI)F` with `.acl-owner-v1` owner verification) on Windows or `0700` permissions on Unix.

### Working Directory Policy & Lean Process Sandbox

- **Default Working Directory**: Sessions execute directly in the **original project directory** (`ProjectRef.Path`) so existing toolchains, caches, and dirty trees work naturally, with optional `git worktree` isolation (`use_worktree: true`). AGY ACP filesystem tools additionally enforce canonical workspace containment and reject symlink/reparse escapes.
- **Lean Sandbox (`internal/node/sandbox`)**: Executes bounded node commands with workdir validation, configurable `Timeout` (default `5m`), `MaxOutputBytes` caps (default `256 KiB`), secret redaction on captured output, and OS-level process isolation (`sandbox_linux.go` / `sandbox_windows.go`).

Main `3f9730eb` treats the `agy-native` discovery marker plus an exact native ID as a route to the owning node's native history reader. It clears the supplied workspace for that read. The marker is not a project allowlist entry or workspace authorization; file search, new execution and ACP filesystem access keep their existing workspace checks. PR #215 confines history reads to the selected account slot and requires an exact JSONL filename stem. Discovery may enumerate slots, but a history read may not fall back to another account. Installed-vendor acceptance remains separate.

### Node CLI, OS Service Installer & Signed Upgrade

- **Enrollment & Daemon**: `agf node init` enrolls via `/api/v1/nodes/enroll`, generates an Ed25519 keypair, and writes `node.yaml` / `node.key`; `agf daemon` maintains the single outbound WSS tunnel; `agf heartbeat --once` supports cron fallbacks.
- **OS User Service Installer (`agf node install` / `uninstall`)**:
  - **macOS (`darwin`)**: Installs `~/Library/LaunchAgents/com.agentfleet.agf.plist` with explicit `PATH` (`EnvironmentVariables`), `RunAtLoad`, `KeepAlive`, and logs in `~/Library/Logs/agent-fleet/{stdout,stderr}.log` via `launchctl bootstrap/bootout`.
  - **Linux (`linux`)**: Installs `~/.config/systemd/user/agf-daemon.service` (`Restart=always`, `RestartSec=5`, `WantedBy=default.target`) via `systemctl --user`.
  - **Windows (`windows`)**: Registers `AgentFleetDaemon` via `schtasks /Create ... /SC ONLOGON /RL LIMITED /F` launching `~/.local/share/agent-fleet/daemon-launcher.vbs` (`wscript.exe //B //Nologo`) so the background daemon runs hidden (`AGF_WINDOWS_SUPERVISED=1`) alongside a single-instance daemon lock (`daemon_lock_windows.go`) and `CREATE_NO_WINDOW` child spawning (`internal/node/procutil`).
  - Supports `--dry-run` across all targets for safe previewing.
- **Signed Self-Upgrade (`agf upgrade`)**: Fetches `/api/v1/releases/agf/{target}/manifest.json` and binary from `releases_dir`, verifies Hub Ed25519 signature (`signature_v2` / `signature`) and SHA-256 digest before replacing the `agf` executable (`internal/node/updater`). On Windows the running process copies itself to a detached `agf` helper with the hidden `__upgrade-helper` command; the helper waits for the parent to exit, performs the `.prev` backup and replacement, and removes the helper. When running under the supervised Task Scheduler launcher (`AGF_WINDOWS_SUPERVISED=1`), the helper writes `.upgrade-done` and lets the supervisor restart the daemon; otherwise a standalone daemon is relaunched directly, while a one-shot `agf upgrade` exits after installation. A real installed Windows upgrade remains an operational acceptance gate.
- **Installed-node rollout boundary**: A Hub cutover does not update an installed node. The canary sequence is signed manifest and hash verification, backup of the executable/config/key/profile, `agf upgrade --check`, `agf upgrade`, service restart/reconnect, telemetry and capability verification, and one real operator turn before fleet rollout. Keep the `.prev` executable and rollback evidence until the canary is accepted; first bootstrap still requires a controlled binary and manifest channel before `agf node init`.

Main `3f9730eb` adds `signature_v2`, which binds `download_url`, while retaining the existing `signature` and its canonical bytes so installed older AGF nodes can upgrade. New verification must use v2 when present and must not fall back after v2 failure. PR #215 rejects redirects for legacy-only binary downloads so the configured endpoint cannot grant unsigned authority through HTTP redirection. Focused, repository and matching-head CI gates pass; package publication and installed upgrade acceptance remain separate.

### Explicitly Dropped from v6

Legacy v5 components removed in v6: `browser-worker`, `dag_fixed_test`, `Delegation G`, and `pi_rpc`. The current v6.7.4 AGY adapter uses the official node-owned ACP runtime; old stream-json/print fallback is not part of the default interactive path.

---

## 3. Zero-Trust Node Security

1. **Outbound WSS Only**: `agf daemon` initiates a single outbound connection to `/api/v1/node/ws`; nodes require zero inbound ports.
2. **Ed25519 Signed Commands (`SignedCommand`)**: Every Hub-to-Node command carries `command_id`, `node_id`, `session_id`, `action`, `args`, `nonce`, `issued_at`, `expires_at`, and an Ed25519 signature verified against the pinned `hub_public_key` with clock-skew (`60s`) and bounded nonce replay protection (`10m` / `10,000` nonces).
3. **Two-phase Ack & Result**: Nodes emit `CommandAck` (`accepted` / `rejected`) and `CommandResult` (`succeeded` / `failed` / `cancelled` / `rejected`).
4. **P0 Zero-Trust Node Ownership & Monotonic State Guards**: WSS ingestion (`internal/hub/api/node_ws.go`) rejects cross-node `FrameCommandAck`, `FrameCommandResult`, `FrameTurnResult`, `FrameApprovalRequest`, `FrameQuestionRequest`, and `FrameStreamEvent` frames when the authenticated `node_id` does not own the target command or session. `Store.UpdateCommandStatusForNode` atomically verifies `node_id` ownership and rejects late non-terminal updates once a command reaches a terminal status (`succeeded`, `failed`, `cancelled`, `rejected`).
5. **Pre-flight Secret Redaction**: `RedactText` / `RedactJSON` in `internal/protocol` masks PEM keys, `sk-*`, `ghp_`/`github_pat_`, `AKIA`/`ASIA`, `Bearer` tokens, and `API_KEY`/`SECRET`/`TOKEN`/`PASSWORD` assignments before leaving the node.

---

## 4. Storage, Cache & Content-Addressed Artifacts

Hub storage inside `data_dir` separates authoritative state, bounded hot cache, releases, and immutable artifacts:

```text
<data_dir>/
├── fleet.db               # Authoritative SQLite DB (WAL: nodes, sessions, workflows, assistant, monitor, usage, users)
├── transcript_cache.db    # Disposable SQLite cache + FTS5 search index (bounded & evictable)
├── releases/              # Optional releases_dir: fixed-name agf binaries; manifests are dynamic
└── artifacts/             # Optional artifacts_dir: content-addressed <sha256> immutable blobs
```

- **Schema baseline (`v6.8.x`)**: Current `main` uses **core schema 12 / cache schema 2**. Migration `011_session_account_slot_presence.sql` adds durable `sessions.account_slot_explicit` (preserving historical zero vs explicit Slot 0), and `012_turn_checkpoints.sql` adds `checkpoint_ref`, `checkpoint_tree`, and `checkpoint_state` to `turn_results`. Historical v6.7.4 ran core 10/cache 2 before `v6.8.x` rollout to `tencent-lh`.
- **Release staging**: `releases_dir` contains only the five fixed-name AGF binaries (`agf-linux-amd64`, `agf-linux-arm64`, `agf-darwin-arm64`, `agf-darwin-amd64`, and `agf-windows-amd64.exe`). `GET /api/v1/releases/agf/{target}/manifest.json` computes size, SHA-256, and v1/v2 signatures dynamically from the staged file; a hand-written `manifest.json` is neither read nor trusted. `deploy/release_stage.py --self-check` validates the fixed target set, while normal mode atomically stages a new sibling directory and verifies live manifests/binaries. It never switches the active `releases_dir`; cutover is a separate operator step.
- **Schema-11 rollback boundary**: The schema-10 binary rejects schema 11. A rollback must stop writes, preserve the migrated database and any later writes, and restore a verified, controlled pre-upgrade snapshot only after those later writes have a safe recovery/reconciliation path. Do not run the old binary on schema 11, lower `user_version`, or discard post-snapshot writes. Snapshot, shadow and rollback rehearsal are pending for this candidate.
- **Bounded `transcript_cache.db`**: Defaults to `cache_retention_days: 3`, `cache_max_events_per_session: 100`, `cache_max_bytes: 268435456` (256 MiB), with SQLite `FTS5` search.
- **Schema v6 Immutable Per-Turn Timeline (`006_v65_t3_turn_timeline.sql`)**: `turn_results` enforces `(session_id, command_id)` uniqueness (`idx_turn_results_session_command`, returning the existing immutable row on duplicate uploads) and stores `native_turn_id`, `model`, `account_slot`, `capture_state`, `plan_json`, `test_summary_json`, and `subagents_json`.
- **Cold History RPC**: Full transcripts remain on the originating node; scrolling past cached events triggers `ReadHistoryRequest` / `ReadHistoryResponse` over WSS.
- **Content-Addressed Artifacts (`internal/hub/artifacts`)**: Immutable deduplicated blobs stored by SHA-256 under `artifacts_dir/<sha256>` and served via `/api/v1/artifacts/{id}/{preview,download}`.

---

## 5. Hub Subsystems

### Hub Assistant (`internal/hub/assistant`)

- Encrypted LLM model profiles (`SettingsKeyModels`, `openai` and `anthropic` providers) managed via `/api/v1/settings/models`.
- Streaming SSE assistant chat (`/api/v1/assistant/sessions/*`) with multi-step tool execution (`internal/hub/assistant/tools.go`).
- Persistent operator memories (`/api/v1/memories`) and cron scheduler (`/api/v1/schedules`) capable of triggering assistant prompts, workflows, or signed node commands.

### Unified Workflow & DAG Engine (`internal/hub/workflow`)

- Supports single `task`, `preset` (`dev-review-test-accept`), and custom multi-node `dag` dependency graphs (`/api/v1/workflows/*`).
- Dispatches `workflow.run_step` commands, streams `workflow.updated` SSE events, and enforces operator gates (`accept`, `reject`, `cancel`, `retry`).

### Go Native Muse (`internal/hub/muse`)

- Implements `Noise_XX_25519_AESGCM_SHA256` handshake/transport and protobuf base-128 varint framing in pure Go (`internal/hub/muse/noise.go`).
- Supports remote Muse accounts, confidential-VM recovery keys, session messaging, approval decisions, and browser screenshot inspection (`/api/v1/muse/*`).

### 4D Service Monitoring, Alerts & Komari (`internal/hub/monitor`)

- Evaluates services across four dimensions (`host_reachability`, `process_state`, `application_health`, `external_availability`) into `overall_status` (`healthy`, `degraded`, `unhealthy`, `unknown`).
- Opens and auto-resolves incidents using consecutive failure/recovery thresholds (`3` failures / `2` recoveries by default), dispatches encrypted alert notifications (`/api/v1/settings/notifications`), and polls read-only Komari node summaries (`/api/v1/monitor/komari/summary`).

### Read-Only MCP Server & Usage Analytics (`internal/hub/mcp`, `internal/hub/store/usage.go`)

- Exposes a read-only JSON-RPC 2.0 MCP server (`MCPProtocolVersion = "2024-11-05"`, `agent-fleet-mcp`) at `POST /api/v1/mcp` plus encrypted external MCP connector management and probing (`/api/v1/mcp/connectors/*`).
- Aggregates token/cost/session usage metrics via `/api/v1/usage/summary`.

---

## 6. Five Web UI Pillars & Shadow Instance Cutover

Session API compatibility, safe public DTOs, bounded history cursors, durable receipts/outbox recovery, and the default node-owned AGY ACP runtime are specified in [Native Session API](native-session-api.md). The staged implementation and current acceptance gates are in the [v6 backend adaptation plan](superpowers/plans/2026-12-10-v6-backend-adaptation.md). Those documents distinguish the current `main` baseline from installed-vendor, node-package, rollback, and production release evidence.

The allowlisted session DTO keeps a deprecated `work_dir` JSON alias containing only the safe project display label, so the current web client's `@file` gate continues to work without receiving the node path. A follow-up frontend change should switch to `file_search_available` and `project`, then the alias can be removed. The current web client persists pending message tokens in `sessionStorage`, consumes directory/event cursors, and handles `410 cursor_expired`; live operator validation of the alias-removal migration remains a separate release gate.

Main `3f9730eb` added the scoped SSE reconnect repair under `web/`: invalidate questions, approvals and queue snapshots along with existing session/turn/history refreshes so REST restores state missed outside the replay ring. This reconnect E2E is covered by main CI48927528600. The current four-fix iteration changes no frontend product code; live acceptance remains separate.

The `web/` SPA (`React 19` + `TypeScript` + `awesome-ui`) organizes operator workflows into five top-level pillars:
1. **Workspace**: Live multi-session supervision, FTS5 transcript search, cold history pagination, review comments/queueing, diff & artifact preview, turn checkpoint revert & Git workbench (`GitWorkbenchPanel`), lazy-loaded interactive PTY terminal (`SessionTerminalPane`), and engine/worktree launcher (AGY defaulting to `full-access`).
2. **Workflows**: Task, preset, and DAG pipeline creation, step progress tracking, and accept/reject/retry controls.
3. **Fleet & Ops**: Node inventory, host telemetry, engine availability, compact AGY slot pills, 4D service health/incidents, Komari summary, and usage analytics.
4. **Muse**: Go-native Noise XX Muse supervision, approvals, and Hub Assistant chat/memories/schedules.
5. **Settings**: Enrollment tokens, Ed25519 key info, AGY `0` & `1`–`10` control matrix (anti-risk policy, per-slot auth/proxy modal, ToS/verification quarantine status, explicit Slot 0 refresh), multi-engine quota board (`NodeEngineQuotaBoard`), LLM model profiles, notification channels, Komari, and MCP connectors.

### Historical v5-to-v6 Shadow Cutover (`deploy/shadow-cutover.sh` & `deploy/rollback.sh`)

This describes the original v5-to-v6 transition. It is not a schema-11 downgrade procedure; use the candidate rollback boundary above and the operator runbook for a future v6.7.5 release.

These scripts do not implement the v6.7.5 schema-11 release gates: they do not snapshot or restore `fleet.db`, verify WAL/headroom or later-write reconciliation, validate signed node packages, or call `InvalidateCursorsAfterRestore`. Those checks remain a manual/operator-runbook gate; `rollback.sh` only switches the Nginx upstream and optionally stops the v6 service.

1. **Stage & Migrate**: `deploy/shadow-cutover.sh` stages `/opt/agent-fleet-v6`, runs `fleet-hub migrate-v5 --dry-run` followed by live import from the v5 database.
2. **Shadow Bring-Up**: Deploys `fleet-hub-v6.service` (`MemoryMax=512M`) on `127.0.0.1:8791` alongside legacy v5 (`:8790`) and verifies `/healthz`, SPA `/`, and process RSS.
3. **Atomic Nginx Switch**: Backs up the active Nginx config, switches upstream `127.0.0.1:8790` -> `127.0.0.1:8791`, runs `nginx -t && systemctl reload nginx`.
4. **Instant Rollback**: `deploy/rollback.sh` verifies `:8790` health, restores the backed-up Nginx config, reloads Nginx, and re-verifies `:8790`.
