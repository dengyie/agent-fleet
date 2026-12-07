# AgentFleet v6

**Multi-machine AI Agent Fleet Control Plane / 跨节点 AI 编码助手统一调度与远程控制台**

AgentFleet v6 provides a lightweight, zero-trust control plane for supervising and interacting with local AI coding agents across servers, workstations, and laptops from a single Web console.

- **Single-binary Go Hub (`fleet-hub`)**: Serves the Web UI, SSE live stream, REST API, SQLite state (`fleet.db` + `transcript_cache.db`), content-addressed artifacts, and node WebSocket gateway.
- **Single-binary Node Agent & CLI (`agf`)**: Runs on each managed machine (`agf daemon`) with outbound-only WebSocket connectivity, native agent adapters, local rollout/session discovery, and pre-flight secret redaction.
- **React 19 + TypeScript + `awesome-ui` Frontend (`web/`)**: Responsive 5-pillar control plane (**Workspace**, **Workflows**, **Fleet & Ops**, **Muse**, **Settings**).

---

## Architecture / 架构概览

```text
+-----------------------------------------------------------------------+
|  Browser (React 19 + TypeScript + awesome-ui)                         |
|  [ Workspace | Workflows | Fleet & Ops | Muse | Settings ]            |
+-------------------+-----------------------------------+---------------+
                    | HTTPS / REST                      ^ SSE (/api/v1/stream)
                    v                                   |
+-----------------------------------------------------------------------+
|  Hub: fleet-hub (Single Go Binary, CGO_ENABLED=0)                     |
|  - Auth & Ed25519 Command Signer    - Artifact Store (artifacts/<sha>) |
|  - fleet.db (WAL, authoritative)    - transcript_cache.db (FTS5, LRU)  |
+---------------------------------------^-------------------------------+
                                        |
           Outbound WSS ONLY            |  Push-only Zero-Trust
           /api/v1/node/ws              |  Ed25519 Signed Commands + Nonce
           (No inbound node ports)      |  Pre-flight Secret Redaction
                                        |
+---------------------------------------+-------------------------------+
|  Managed Node: agf (Single Go Binary, Linux / macOS / Windows)        |
|  - agf daemon (1 process, 1 WSS)  |  optional cron: agf heartbeat --once
|  - Adapters: claude_code | codex | zcode (CLI + desktop bridge)       |
|              hermes | agy (1-10 isolated slots, native)               |
|  - Local Transcripts & Cold History RPC (on-demand pagination)        |
+-----------------------------------------------------------------------+
```

### Core Design Highlights / 核心特性

- **Push-only Zero-Trust / 零信任出向连接**: Nodes open a single outbound `WSS` connection to `/api/v1/node/ws`; no inbound SSH or agent listening port is required.
- **Ed25519 Signed Commands / Ed25519 指令签名**: Every Hub-to-Node command carries `command_id`, `nonce`, `issued_at`, `expires_at`, and an Ed25519 signature verified by the node before execution.
- **Pre-flight Secret Redaction / 上传前脱敏**: Telemetry and transcript streams pass through secret pattern redaction before leaving the node.
- **Bounded Hub Cache + Cold History RPC / 有界缓存与按需冷历史**: Hub keeps a disposable `transcript_cache.db` (default: 3 days, 100 events/session, 256 MiB max, FTS5 indexed); full historical turns remain on nodes and load on demand.
- **Original Project Directory Default / 默认原项目目录**: Agents work directly in the original workspace path by default, with optional `git worktree` isolation per session.

---

## Quick Start / 快速开始

### 1. Build Frontend (`web/`)

```bash
cd web
npm ci
npx tsc --noEmit
npm run build
cd ..
```

### 2. Start Hub (`fleet-hub serve`)

```bash
# Copy and customize deploy/config.example.yaml -> config.yaml
cp deploy/config.example.yaml config.yaml

# Run Hub (serves API, /api/v1/node/ws, /api/v1/stream, and web/dist)
go run ./cmd/fleet-hub serve --config config.yaml
```

### 3. Enroll & Run Node (`agf node init` & `agf daemon`)

```bash
# On each managed machine, enroll with a Hub-issued one-time token
go run ./cmd/agf node init \
  --hub https://fleet.example.com \
  --token "<enrollment-token>" \
  --name "dev-workstation"

# Start the single-process node daemon (outbound WSS + local adapters)
go run ./cmd/agf daemon
```

Optional lightweight heartbeat fallback for cron/scheduled environments:

```bash
agf heartbeat --once
```

### 4. Production Deployment / 生产部署

Reference templates are provided in `deploy/`:
- [`deploy/config.example.yaml`](deploy/config.example.yaml) — Hub YAML configuration
- [`deploy/fleet-hub.service`](deploy/fleet-hub.service) — systemd service unit (`MemoryMax=512M`, `Restart=on-failure`)
- [`deploy/nginx.conf.example`](deploy/nginx.conf.example) — Nginx TLS reverse proxy (SSE `proxy_buffering off`, WSS upgrade, immutable `/assets/`, `no-cache` `index.html`)

---

## Roadmap / 开发路线图 (Phase 0–4)

| Phase | Focus / 目标 | Key Deliverables / 核心交付 |
| --- | --- | --- |
| **Phase 0** | Foundation & Protocol / 底座与协议 | `internal/protocol` (WSS frames, Ed25519 signing/nonce replay guard, secret redaction), Hub/Node CLI skeletons, docs, deploy templates, GitHub Actions CI |
| **Phase 1** | Hub Core & Node Daemon / Hub 核心与节点守护 | `fleet.db` + `transcript_cache.db` (FTS5), enrollment & `/api/v1/node/ws`, `agf daemon`, SSE `/api/v1/stream`, basic Workspace UI |
| **Phase 2** | Bidirectional Agent Control / 双向 Agent 控制 | Adapters for `claude_code`, `codex`, `zcode` (CLI + `integrations/zcode` desktop bridge), `hermes`, native `agy` (slots 1–10), Cold History RPC |
| **Phase 3** | Workflows, Muse & Artifacts / 工作流、Muse 与产物 | Multi-step Workflows DAG/pipelines, Muse persistent assistant, content-addressed `artifacts/<sha256>`, diff review & approvals |
| **Phase 4** | Fleet & Ops Polish / 运维与影子迁移 | Fleet telemetry & health dashboards, Settings & key rotation, Shadow Instance side-by-side migration & cutover |

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full architectural specification and locked decisions.
