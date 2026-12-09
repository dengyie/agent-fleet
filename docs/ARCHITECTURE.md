# AgentFleet v6 Architecture

This document is the canonical architectural reference for **AgentFleet v6** (`github.com/dengyie/agent-fleet`). It covers the technology stack, engine matrix, zero-trust node security, storage layout, Hub subsystems, and Shadow Instance v5-to-v6 cutover SOP.

For the pre-v6 Python AGF/AGY review and the migration-oriented T3 capability comparison against Go v6, see [`AGF / AGY CLI: Python ACP Review and v6 T3 Capability Handoff`](reviews/2026-12-10-agf-agy-t3code-cli-review.md). Python findings are pinned to their source commit and are not Go v6 findings.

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

### Supported Engines (Web Bidirectional Control)

Web users can inspect transcripts, send prompts, queue/steer messages, interrupt/stop, and approve actions across five native engines:

| Engine ID | Mode | Notes |
| --- | --- | --- |
| `claude_code` | Native CLI + rollout discovery | Bidirectional session start/resume and live transcript streaming |
| `codex` | Native CLI + rollout discovery | Bidirectional session start/resume and live transcript streaming |
| `zcode` | CLI + `integrations/zcode` desktop bridge | Supports CLI sessions and live ZCode desktop conversations via `integrations/zcode/plugins/agent-fleet-bridge` (`extension.mjs`, `bridge.mjs`, `ctx.sessions.sendToSession`) |
| `hermes` | Native adapter | Bidirectional session supervision and transcript streaming |
| `agy` | Native adapter (slots `1`–`10`) | Isolated account homes (`slot-1`..`slot-10`), `agf agy -1..-10` / `login` / `accounts`; runs natively without ACP |

### Working Directory Policy & Lean Process Sandbox

- **Default Working Directory**: Sessions execute directly in the **original project directory** (`ProjectRef.Path`) so existing toolchains, caches, and dirty trees work naturally, with optional `git worktree` isolation (`use_worktree: true`).
- **Lean Sandbox (`internal/node/sandbox`)**: Executes bounded node commands with workdir validation, configurable `Timeout` (default `5m`), `MaxOutputBytes` caps (default `256 KiB`), secret redaction on captured output, and OS-level process isolation (`sandbox_linux.go` / `sandbox_windows.go`).

### Node CLI, OS Service Installer & Signed Upgrade

- **Enrollment & Daemon**: `agf node init` enrolls via `/api/v1/nodes/enroll`, generates an Ed25519 keypair, and writes `node.yaml` / `node.key`; `agf daemon` maintains the single outbound WSS tunnel; `agf heartbeat --once` supports cron fallbacks.
- **OS User Service Installer (`agf node install` / `uninstall`)**:
  - **macOS (`darwin`)**: Installs `~/Library/LaunchAgents/com.agentfleet.agf.plist` with explicit `PATH` (`EnvironmentVariables`), `RunAtLoad`, `KeepAlive`, and logs in `~/Library/Logs/agent-fleet/{stdout,stderr}.log` via `launchctl bootstrap/bootout`.
  - **Linux (`linux`)**: Installs `~/.config/systemd/user/agf-daemon.service` (`Restart=always`, `RestartSec=5`, `WantedBy=default.target`) via `systemctl --user`.
  - **Windows (`windows`)**: Registers `AgentFleetDaemon` via `schtasks /Create ... /SC ONLOGON /RL LIMITED /F`.
  - Supports `--dry-run` across all targets for safe previewing.
- **Signed Self-Upgrade (`agf upgrade`)**: Fetches `/api/v1/releases/agf/{target}/manifest.json` and binary from `releases_dir`, verifies Hub Ed25519 signature and SHA-256 digest before replacing the `agf` executable (`internal/node/updater`).

### Explicitly Dropped from v6

Legacy v5 components removed in v6: `browser-worker`, `dag_fixed_test`, `Delegation G`, `pi_rpc`, and ACP wrapping for `agy`.

---

## 3. Zero-Trust Node Security

1. **Outbound WSS Only**: `agf daemon` initiates a single outbound connection to `/api/v1/node/ws`; nodes require zero inbound ports.
2. **Ed25519 Signed Commands (`SignedCommand`)**: Every Hub-to-Node command carries `command_id`, `node_id`, `session_id`, `action`, `args`, `nonce`, `issued_at`, `expires_at`, and an Ed25519 signature verified against the pinned `hub_public_key` with clock-skew (`60s`) and bounded nonce replay protection (`10m` / `10,000` nonces).
3. **Two-phase Ack & Result**: Nodes emit `CommandAck` (`accepted` / `rejected`) and `CommandResult` (`succeeded` / `failed` / `cancelled` / `rejected`).
4. **Pre-flight Secret Redaction**: `RedactText` / `RedactJSON` in `internal/protocol` masks PEM keys, `sk-*`, `ghp_`/`github_pat_`, `AKIA`/`ASIA`, `Bearer` tokens, and `API_KEY`/`SECRET`/`TOKEN`/`PASSWORD` assignments before leaving the node.

---

## 4. Storage, Cache & Content-Addressed Artifacts

Hub storage inside `data_dir` separates authoritative state, bounded hot cache, releases, and immutable artifacts:

```text
<data_dir>/
├── fleet.db               # Authoritative SQLite DB (WAL: nodes, sessions, workflows, assistant, monitor, usage, users)
├── transcript_cache.db    # Disposable SQLite cache + FTS5 search index (bounded & evictable)
├── releases/              # Optional releases_dir: signed agf release manifests & binaries
└── artifacts/             # Optional artifacts_dir: content-addressed <sha256> immutable blobs
```

- **Bounded `transcript_cache.db`**: Defaults to `cache_retention_days: 3`, `cache_max_events_per_session: 100`, `cache_max_bytes: 268435456` (256 MiB), with SQLite `FTS5` search.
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

The `web/` SPA (`React 19` + `TypeScript` + `awesome-ui`) organizes operator workflows into five top-level pillars:
1. **Workspace**: Live multi-session supervision, FTS5 transcript search, cold history pagination, review comments/queueing, diff & artifact preview, and engine/worktree launcher.
2. **Workflows**: Task, preset, and DAG pipeline creation, step progress tracking, and accept/reject/retry controls.
3. **Fleet & Ops**: Node inventory, host telemetry, engine availability, AGY slot (`1`–`10`) status, 4D service health/incidents, Komari summary, and usage analytics.
4. **Muse**: Go-native Noise XX Muse supervision, approvals, and Hub Assistant chat/memories/schedules.
5. **Settings**: Enrollment tokens, Ed25519 key info, LLM model profiles, notification channels, Komari, and MCP connectors.

### Shadow Instance Cutover (`deploy/shadow-cutover.sh` & `deploy/rollback.sh`)

1. **Stage & Migrate**: `deploy/shadow-cutover.sh` stages `/opt/agent-fleet-v6`, runs `fleet-hub migrate-v5 --dry-run` followed by live import from the v5 database.
2. **Shadow Bring-Up**: Deploys `fleet-hub-v6.service` (`MemoryMax=512M`) on `127.0.0.1:8791` alongside legacy v5 (`:8790`) and verifies `/healthz`, SPA `/`, and process RSS.
3. **Atomic Nginx Switch**: Backs up the active Nginx config, switches upstream `127.0.0.1:8790` -> `127.0.0.1:8791`, runs `nginx -t && systemctl reload nginx`.
4. **Instant Rollback**: `deploy/rollback.sh` verifies `:8790` health, restores the backed-up Nginx config, reloads Nginx, and re-verifies `:8790`.
