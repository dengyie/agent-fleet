<div align="center">

# AgentFleet

**Lightweight, Push-Only AI Agent Fleet Telemetry & Orchestration Control Plane**

[![License](https://img.shields.io/badge/license-MIT-green.svg?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10+-3776AB.svg?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.0+-000000.svg?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![Architecture](https://img.shields.io/badge/Architecture-Push--Only%20%7C%20Zero--Trust-orange.svg?style=flat-square)](#core-architecture--highlights)
[![Tests](https://img.shields.io/badge/tests-passing-brightgreen.svg?style=flat-square)]()

[English](./README.md) · [简体中文](./README.zh-CN.md) · [Official Plugins](./docs/platform/official-plugins.md) · [Release Notes](./docs/releases/release-notes.md)

</div>

---

## 最新更新

2026-12-02：原生会话待发队列在明确受管能力下支持持久保存、编辑、暂停、恢复、取消和重排；刷新或丢失回执后按原操作只读找回，未知结果不会自动重放或换账号。补充账号代际、身份切换清理、限流退避和脱敏运行摘要；W1–W5 Agent 工作台实施计划已形成，后续工作包仍按独立 gate 开发。完整历史见 [Release Notes](docs/releases/release-notes.md)。

2026-11-30（Fleet CLI 登录）：`agf login` 支持网页授权与 `--method password`，登录态跨命令复用；`agf whoami/logout` 查看和撤销登录，Agy 命令不再重复询问 Fleet 密码。见 [登录 SOP](docs/native-cli-api.md#fleet-登录先登录一次)。

2026-11-30（统一 CLI 命令）：`agf claude/codex login|status|info|use` 与 `agf agy login|status|accounts|info|use`。Agy 命名账号和任务复用网页现有账号/ACP 链路，支持第二账号隔离与断线回执恢复。见 [CLI 操作说明](docs/native-cli-api.md#登录账号和使用)。

2026-11-30（已部署，Mac/Windows 签名客户端 s45）：新增 [`agf` 本机交互 CLI](docs/native-cli-api.md)，提供终端启动、只读诊断和受管会话停止；复用签名客户端、加密采集及既有网页控制。Claude/Pi 采用精确原生绑定，未绑定的交互会话保持消息只读；Agy 终端入口暂不开放，已有主动登录与 ACP worker 独立保留。范围、生产证据与官方 Agent 待验收边界见 [CLI 验收记录](docs/superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md)。

2026-11-29：新增 Fleet CLI 的 AGY 独立账号管理与[用户主动登录 SOP](docs/native-provider-accounts.md#用户主动登录-sop网页--fleet-cli)。用户可在 CLI 执行 `provider-accounts ... login` 或在网页点击「登录」，自行完成 Google 授权；查看状态、创建 profile 和客户端升级不会发起授权。完整历史见 [Release Notes](docs/releases/release-notes.md)。

## Why Agent Fleet?

When running autonomous AI coding agents (such as Claude Code, Codex CLI, Hermes, and ZCode) across heterogeneous development workstations, edge nodes, and cloud servers, engineers face three major challenges:
1. **Network Ingress & Attack Surface**: Nodes operate behind NATs and firewalls. Direct SSH access from a central plane requires extensive key distribution and open inbound ports, introducing critical security vectors.
2. **Fragmented Runtime Visibility**: No centralized observability into running agent processes, active sessions, system load, or heartbeat telemetry across nodes.
3. **Unsanitized Task Dispatch**: Remote command execution often degrades into arbitrary shell invocation lacking directory allow-lists, lease tracking, or secret redaction.

**Agent Fleet** addresses these challenges through a strict, push-only zero-trust design:

```
┌─ Workstation / VPS / Container Node ────────┐
│  • Probe (Self-Reporting): Agent & System Telemetry │
│  • Runner (Pull-Based Worker): Sandboxed Task Runner│
│  • Outbound HTTPS only — Zero Inbound / Zero Tunnel │
└──────────────────────┬──────────────────────┘
                       │ HTTPS POST /api/ingest (Push-only)
                       │ HTTPS POST /api/commands/poll (Pull-based)
                       ▼
┌─ Hub Control Plane (Web API & Real-Time UI) ────────┐
│  • Unified Dashboard (Sub-Second SSE Push / Web UI)  │
│  • Session Ingestion with Pre-Flight Secret Scrubbing│
│  • Lease-Fenced Idempotent Task Queue & Audit Engine │
└─────────────────────────────────────────────────────┘
```

For complete visual architecture diagrams, state machines, and dispatch lifecycles, see [Visual Architecture](docs/visual-architecture.md) and [UI Visual Evidence](docs/testing/visual-evidence.md).

---

## Core Architecture & Highlights

- **Strict Push-Only Zero-Trust Model**
  - Worker nodes communicate exclusively via outbound requests: Probes push telemetry and Runners pull assigned work.
  - **Zero Central-to-Node Ingress**: No SSH keys on the Hub, no listening inbound ports on nodes, and no reverse tunnels.
- **Pre-Flight Privacy & Credential Scrubbing**
  - Dual allow-lists on node Probes and Hub APIs. Session transcripts redact sensitive keys (`sk-`, `ghp_`, AWS credentials, Bearer tokens, `*_API_KEY=`) locally on the node before egress, with a secondary guard at Hub persistence.
- **Native Multi-Agent Ecosystem**
  - First-class support for **Claude Code**, **Codex CLI**, **ZCode**, **Hermes**, and generic autonomous processes.
  - Automatic detection of lifecycle state, active session concurrency, and hardware resource utilization.
- **Sandboxed Task Orchestration (Command Plane)**
  - Guarded by project directory allow-lists, time-bounded leases, and automatic lease recovery to eliminate shell escape risks.
  - Idempotent execution caching, network reconnection self-healing, bounded diffs, and log snapshot returns.
- **Lightweight, Single-Binary Control Plane**
  - Minimalist Hub architecture (Python 3.10+ and lightweight Flask) with zero external message broker dependencies.
  - Built-in responsive dashboard featuring dark/light modes and real-time Server-Sent Events (SSE).

---

## Quick Start

### 1. Launch the Hub

Deploy the centralized Hub server on a workstation or cloud instance:

```bash
# Clone repository and prepare virtual environment
git clone https://github.com/dengyie/agent-fleet.git
cd agent-fleet
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Export Ingest authentication token and start Hub
export AGENT_FLEET_INGEST_TOKEN='your-secure-random-secret'
python hub/web.py --host 0.0.0.0 --port 8790
```

Access the dashboard at `http://<hub-ip>:8790`.

---

### 2. Deploy Node Probe (Telemetry Collector)

On any machine running AI coding agents:

```bash
# 1. Test telemetry collection in dry-run mode
python3 tools/agent-self-report.py --dry-run --name worker-node-1

# 2. Report state to the Hub
python3 tools/agent-self-report.py \
  --endpoint https://hub.example.com \
  --name worker-node-1 \
  --token "your-secure-random-secret"
```

> **Recommended Cron Setup** (execute every 2 minutes):
> ```cron
> */2 * * * * python3 /path/to/agent-fleet/tools/agent-self-report.py --endpoint https://hub.example.com --name worker-node-1 --token "$AGENT_FLEET_INGEST_TOKEN" >/dev/null 2>&1
> ```

---

### 3. Configure Runner (Optional: Sandboxed Task Dispatch)

To execute controlled AI workflows dispatched from the Web UI:

1. Configure allow-list:
   ```bash
   cp deploy/agent-runner.yaml.example ~/.config/agent-fleet/runner.yaml
   # Edit runner.yaml: Define allowed project paths and agent adapter configurations
   ```
2. Start Runner polling:
   ```bash
   # Single polling run
   python3 tools/agent-runner.py --once
   ```

---

## Local Interactive Agent CLI

The signed node client includes `agf`. From a registered Runner project:

```sh
agf doctor --json
agf claude
agf codex --mode local-only
```

Managed mode records a machine-scoped session through the existing encrypted
capture pipeline. Terminal output remains best-effort source evidence; verified
native transcripts supply conversation messages. Active terminals do not accept
web stdin injection. Exact native continuation remains subject to current
Supervisor and operator authorization.

Install the wrappers and configure the user PATH explicitly using the
[macOS/Windows CLI SOP](docs/native-cli-api.md). `agf agy login --profile second` uses the same isolated account as the website;
`agf agy use` submits an account-bound ACP task. Status and version commands do not
start login. Real OAuth/model acceptance remains an explicit operator action.

## Web & API Reference

| Endpoint | Type | Description |
|---|---|---|
| `GET /` | Web UI | Live fleet overview (machine matrix, system health, real-time event stream) |
| `GET /machine/<name>` | Web UI | Machine inspection view (metrics telemetry, running agents) |
| `GET /api/status` | REST API | Query overall fleet and agent availability |
| `GET /api/stream` | SSE | Low-latency event streaming (auto-reconnect with replay) |
| `POST /api/ingest` | REST API | Node telemetry ingest endpoint (requires `X-Agent-Fleet-Token`) |
| `POST /api/tasks` | REST API | Dispatch sandboxed tasks (allow-list validated with idempotent queue) |

---

## Testing & Quality Assurance

Comprehensive testing and acceptance suites are documented in [Testing & Quality Gates](docs/testing/README.md). Executable journeys are defined in [journeys.json](docs/testing/journeys.json), with assertions and reproducible commands in [Test Chains](docs/testing/test-chains.md).

For release criteria, automated deployment gates, and rollback policies, refer to [Release Acceptance](docs/testing/release-acceptance.md) and [Automated Deployment](deploy/auto-deploy.md).

---

## Muse Workspace

The **Muse** workspace (`/muse`) connects native Muse sessions directly without local browser automation overhead. It supports multi-dialog tabs, sub-sessions, quote replies, automated approval toggles, and tool execution cards. Detailed operational parameters and benchmarks are available in [Muse Workspace](docs/platform/muse-workspace.md).

---

## Advanced Documentation

- [Agent Workbench Development Specification](docs/development/agent-workbench/README.md) — tarobird-informed architecture, prompt queue contracts, subsystem roadmap and acceptance plan; proposed capabilities are marked as pending implementation.
- [ZCode desktop conversation bridge](integrations/zcode/README.md) — send to an existing desktop session and observe its original command receipt.

- [Agent Capability Layers & Extension Guide](docs/agent-capability-architecture.md)
- [Local Agent CLI & macOS/Windows SOP](docs/native-cli-api.md)
- [Agent CLI Acceptance & Remaining Boundaries](docs/superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md)
- [Architecture Specification v3](docs/architecture-v3.md)
- [Control Plane Specification v4](docs/architecture-v4-control-plane.md)
- [Visual Architecture & State Machine](docs/visual-architecture.md)
- [UI Visual Evidence](docs/testing/visual-evidence.md)
- [Frontend Release Layout](deploy/frontend-release-layout.md)
- [VM Workspace Execution Node](docs/platform/workspace-node.md)
- [Handoff & Operations Guide](docs/HANDOFF.md)

---

## License

AgentFleet is released under the [MIT License](LICENSE).
