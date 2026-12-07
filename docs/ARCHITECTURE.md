# AgentFleet v6 Architecture

This document is the canonical architectural reference for **AgentFleet v6** (`github.com/dengyie/agent-fleet`). It codifies the five locked engineering decisions that govern the Hub, Node Agent, Protocol, Storage, and Web UI.

---

## Decision 1: Technology Stack

AgentFleet v6 standardizes on two zero-CGO single-binary Go executables and a modern React frontend:

| Layer | Technology | Purpose |
| --- | --- | --- |
| **Language & Runtime** | Go (`go.mod` toolchain, `CGO_ENABLED=0`) | Cross-platform static binaries for `fleet-hub` and `agf` (Linux, macOS, Windows) |
| **Database** | `modernc.org/sqlite` | Pure-Go embedded SQLite (WAL mode, FTS5) with zero C compiler dependency |
| **Transport** | `github.com/coder/websocket` + `net/http` SSE | Outbound WSS node tunnel (`/api/v1/node/ws`) and Hub-to-browser SSE (`/api/v1/stream`) |
| **CLI Framework** | `github.com/spf13/cobra` + `gopkg.in/yaml.v3` | Unified `fleet-hub` and `agf` subcommands and YAML configuration |
| **Cryptography** | `crypto/ed25519` + `crypto/sha256` | Node identity, signed commands, and content-addressed artifacts |
| **Frontend** | React 19 + TypeScript + `awesome-ui` | Single-page application under `web/`, built to `web/dist` and served by `fleet-hub` |

---

## Decision 2: Feature Scope & Engine Matrix

### Supported Engines (Web Bidirectional Control)

Web users can inspect transcripts, send prompts, steer/queue, interrupt/stop, and approve actions across five engines:

| Engine ID | Mode | Notes |
| --- | --- | --- |
| `claude_code` | Native CLI + rollout discovery | Bidirectional session start/resume and live transcript streaming |
| `codex` | Native CLI + rollout discovery | Bidirectional session start/resume and live transcript streaming |
| `zcode` | CLI + `integrations/zcode` desktop bridge | Supports CLI sessions and live ZCode desktop conversations via the local loopback extension bridge (`zcode_desktop_bridge`, `ctx.sessions.sendToSession`) |
| `hermes` | Native adapter | Bidirectional session supervision and transcript streaming |
| `agy` | Native adapter (slots `1`–`10`) | Supports 1–10 isolated account slots (`account_slot`); runs natively without ACP |

### Working Directory Policy

- **Default**: Sessions execute directly in the **original project directory** (`ProjectRef.Path`) so existing toolchains, caches, and dirty trees work naturally.
- **Optional isolation**: Callers may opt into a `git worktree` per session (`use_worktree: true`) when parallel edits on the same repository need branch/tree isolation.

### Explicitly Dropped from v6

To keep the surface lean, maintainable, and reliable, the following legacy components are **not** carried into v6:
- `browser-worker`
- `dag_fixed_test`
- `Delegation G`
- `pi_rpc`

---

## Decision 3: Node Architecture & Zero-Trust Security

### Single Binary, Single Daemon, Single Outbound WSS

1. **One `agf` binary**: Every node installs a single static `agf` binary (`agf node init`, `agf daemon`, `agf heartbeat --once`, etc.).
2. **One `agf daemon` process**: Manages local engine discovery, adapter lifecycles, transcript tailing, cold history serving, and telemetry collection.
3. **One outbound WSS connection**: `agf daemon` initiates an outbound WebSocket connection to `wss://<hub>/api/v1/node/ws`. Nodes never open inbound listening ports for the Hub.
4. **Optional cron fallback**: Environments without a long-lived supervisor may invoke `agf heartbeat --once` via cron/Task Scheduler to report node liveness and telemetry.

### Ed25519 Identity & Signed Command Verification

- **Enrollment (`EnrollRequest` / `EnrollResponse`)**: `agf node init` generates an Ed25519 keypair, stores the private key locally (`0600` on POSIX), submits its public key with a one-time enrollment token, and pins the Hub's `hub_public_key`.
- **Signed Commands (`SignedCommand`)**: Every command sent from Hub to Node (`CommandPayload` with `command_id`, `node_id`, `session_id`, `action`, `args`, `nonce`, `issued_at`, `expires_at`) is signed with the Hub's Ed25519 private key.
- **Replay & Skew Protection**: The node enforces signature verification against the pinned Hub public key, clock-skew bounds (`DefaultMaxClockSkew = 60s`), command expiration, and a bounded nonce cache (`DefaultNonceTTL = 10m`, `DefaultMaxNonces = 10000`).
- **Two-phase Ack & Result**: Nodes respond immediately with `CommandAck` (`accepted` / `rejected`) and emit `CommandResult` (`succeeded` / `failed` / `cancelled` / `rejected`) upon completion.

### Pre-flight Secret Redaction

All text and JSON payloads emitted from a node pass through `internal/protocol` pre-flight secret redaction (`RedactText` / `RedactJSON`) before transmission. Redacted patterns include PEM private keys, `sk-*` API keys, GitHub tokens (`ghp_`/`github_pat_`), AWS access key IDs (`AKIA`/`ASIA`), `Bearer` tokens, and `API_KEY`/`SECRET`/`TOKEN`/`PASSWORD` key-value assignments, replaced with `[REDACTED]`.

---

## Decision 4: Storage & Cold History Architecture

Hub storage is split cleanly between **authoritative control-plane state**, **disposable bounded transcript cache**, and **immutable artifacts** inside `data_dir`:

```text
<data_dir>/
├── fleet.db               # Authoritative SQLite DB (nodes, sessions, commands, workflows, users)
├── transcript_cache.db    # Disposable SQLite cache + FTS5 search index (bounded & evictable)
└── artifacts/
    └── <sha256>           # Content-addressed immutable blobs (diffs, logs, attachments)
```

### 1. `fleet.db` (Authoritative State)

Stores durable metadata: enrolled nodes and public keys, session registry and capabilities, command audit records, workflow definitions/runs, Muse threads, and Hub configuration/users.

### 2. `transcript_cache.db` (Disposable Bounded Cache + FTS5)

Caches recent hot transcript events for fast Web UI loading and full-text search without turning the Hub into an unbounded log warehouse.

Default limits (configurable via Hub YAML):
- **Retention**: `cache_retention_days: 3`
- **Per-session cap**: `cache_max_events_per_session: 100`
- **Total size cap**: `cache_max_bytes: 268435456` (256 MiB)
- **Search**: SQLite `FTS5` virtual table over cached transcript text; safely rebuildable or droppable at any time without losing session identity.

### 3. On-Demand Cold History RPC

Full historical transcripts live on the originating node (in native engine rollouts or local session logs). When a user scrolls past the Hub's cached tail, the Hub issues a `FrameRPCRequest` (`ReadHistoryRequest` with `session_id`, `native_id`, `engine`, `before_seq`, `limit`) over the node's WSS tunnel and streams `ReadHistoryResponse` pages directly to the UI.

### 4. Content-Addressed `artifacts/<sha256>`

Large outputs, patches, and file attachments are stored once by SHA-256 digest under `<data_dir>/artifacts/<sha256>`, enabling deduplication and cache-friendly retrieval.

---

## Decision 5: Five Web UI Pillars & Shadow Instance Migration

### Five Web UI Pillars

The `web/` application (`React 19` + `TypeScript` + `awesome-ui`) organizes all operator workflows into five top-level pillars:

1. **Workspace**: Live multi-session chat & supervision console, transcript viewer with FTS5 search + cold history pagination, diff review, approval prompts, and engine/worktree launcher.
2. **Workflows**: Multi-step task orchestration pipelines and repeatable automation across nodes and engines.
3. **Fleet & Ops**: Node inventory, live CPU/memory/disk telemetry, available engine matrix (`engines`), `agy` slot health (`1`–`10`), active WSS connection status, and command audit logs.
4. **Muse**: Dedicated supervisory assistant (`SourceMuse`) capable of coordinating sessions, summarizing fleet activity, and drafting workflows.
5. **Settings**: Hub configuration, node enrollment token generation, Ed25519 key fingerprint inspection/rotation, and cache/retention controls.

### Shadow Instance Migration Path

To migrate an existing v5 deployment to v6 without disrupting active agent sessions:

1. **Parallel Bring-Up**: Deploy `fleet-hub` v6 on an isolated host/port (or dedicated `data_dir` and subdomain) alongside the legacy Hub.
2. **Shadow Node Enrollment**: Install `agf` alongside legacy runners and enroll nodes into the v6 Hub (`agf node init`). Because `agf` only initiates an outbound WSS connection and discovers local rollouts non-destructively (and uses `integrations/zcode` bridge queueing for ZCode desktop), both planes can observe the same workstation safely.
3. **Verification**: Validate live telemetry, read-only transcript sync, cold history RPC pagination, and controlled test prompts on non-critical sessions in the v6 Web UI.
4. **Cutover**: Point the production reverse proxy (`nginx.conf.example`) to `fleet-hub` v6, decommission legacy v5 runner services, and retain only `agf daemon` on each managed node.
