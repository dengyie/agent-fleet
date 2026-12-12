# AgentFleet v6

**Multi-machine AI Agent Fleet Control Plane / 跨节点 AI 编码助手统一调度与远程控制台**

AgentFleet v6 provides a lightweight, zero-trust control plane for supervising and interacting with local AI coding agents across servers, workstations, and laptops from a single Web console.

- **Single-binary Go Hub (`fleet-hub`)**: Serves the Web UI, SSE live stream, REST API, SQLite state (`fleet.db` + `transcript_cache.db`), content-addressed artifacts, Hub Assistant, Workflow/DAG engine, Go-native Muse (`Noise_XX_25519_AESGCM_SHA256`), 4D service monitor, read-only MCP server, and signed `agf` release distribution.
- **Single-binary Node Agent & CLI (`agf`)**: Runs on each managed machine (`agf daemon`) with outbound-only WebSocket connectivity, native agent adapters, lean OS sandbox execution, local rollout/session discovery, pre-flight secret redaction, self-upgrade (`agf upgrade`), and OS user-service management (`agf node install`).
- **React 19 + TypeScript + `awesome-ui` Frontend (`web/`)**: Responsive 5-pillar control plane (**Workspace**, **Workflows**, **Fleet & Ops**, **Muse**, **Settings**).

---

## Main and production status (2026-12-12)

The reviewed main code baseline is `2969f74b7028549bdee7f48970b4f7506f3df446`, merged by PR #216; matching-head CI [48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) is green across all four jobs. Documentation synchronization followed in PR #217. The recorded production baseline remains `fleet-hub` **v6.7.4** at `1740bbe7`, with core schema 10 and transcript-cache schema 2. Main contains migration 011 and the AGF/AGY contract fixes; these target the **v6.7.5/core 11/cache 2** release, which remains pending production shadow/cutover acceptance.

The current review tracks four contract regressions fixed in PR #215: queue continuation after capability rejection, slot-bound/exact AGY native-history lookup, terminal input isolation after cancellation, and legacy-manifest redirect authority. The post-merge boundary pass also preserves `waiting_input`, drains disabled queue heads, and publishes their terminal queue updates. Their repository-wide CI and release-gate status is recorded in [Testing](docs/testing/README.md); production remains on v6.7.4 until the v6.7.5 shadow, rollback and cutover gates pass.

PR #216 merged the implementation at `2969f74b7028549bdee7f48970b4f7506f3df446`; its implementation baseline is `80a953760488966b4aa882ed363ffff61b9bd3e6`, which aligns optional manifest signature null handling with the Go updater and adds focused verifier tests. Matching main CI [48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) passed all four product jobs. The code is merged into `main`, but is not published as a release package, migrated in production, or deployed; schema-11 shadow/rollback, package publication, active release cutover, and installed AGY/vendor acceptance remain open.

## Architecture & Capabilities / 架构与核心能力

```text
+-----------------------------------------------------------------------+
|  Browser (React 19 + TypeScript + awesome-ui)                         |
|  [ Workspace | Workflows | Fleet & Ops | Muse | Settings ]            |
+-------------------+-----------------------------------+---------------+
                    | HTTPS / REST                      ^ SSE (/api/v1/stream)
                    v                                   |
+-----------------------------------------------------------------------+
|  Hub: fleet-hub (Single Go Binary, CGO_ENABLED=0)                     |
|  - Auth, Ed25519 Signer & KeyRing   - Artifacts (artifacts/<sha256>)  |
|  - fleet.db (WAL, authoritative)    - transcript_cache.db (FTS5, LRU) |
|  - Hub Assistant (OpenAI/Anthropic) - Unified Workflows & DAG Engine  |
|  - Go Native Muse (Noise XX)        - 4D Monitor, Alerts & Komari     |
|  - Read-only MCP & Usage Analytics  - Signed agf Releases             |
+---------------------------------------^-------------------------------+
                                        |
           Outbound WSS ONLY            |  Push-only Zero-Trust
           /api/v1/node/ws              |  Ed25519 Signed Commands + Nonce
           (No inbound node ports)      |  Pre-flight Secret Redaction
                                        |
+---------------------------------------+-------------------------------+
|  Managed Node: agf (Single Go Binary, Linux / macOS / Windows)        |
|  - agf daemon (1 process, 1 WSS)  |  agf node install (launchd/systemd/Task)
           |  - 5 Native Engines: claude_code | codex | zcode (CLI + bridge)       |
           |                      hermes | agy (1-10 isolated slots; ACP runtime) |
|  - Lean Process Sandbox & Cold History RPC (on-demand pagination)     |
+-----------------------------------------------------------------------+
```

### Implemented v6 Capabilities / 已实现的核心能力

- **5 Agent adapters + AGY ACP account slots**: `claude_code`, `codex`, `zcode`, `hermes`, and AGY run through node-owned adapters. AGY interactive sessions use the official ACP protocol; explicit slot 0 selects the shared native profile, while slots 1–10 use isolated profiles (`agf agy -0..-10`, `agf agy login -1..-10`, `agf agy accounts`); the Hub never starts a local Agent process. Installed macOS/Windows AGY acceptance and node rollout remain separate release gates.
- **ZCode Desktop Bridge**: Local extension bridge under `integrations/zcode/plugins/agent-fleet-bridge` (`extension.mjs`, `bridge.mjs`) supporting live ZCode desktop sessions alongside CLI sessions.
- **Hub Assistant (OpenAI/Anthropic SSE + Memory + Cron)**: Configurable encrypted LLM profiles (`openai` / `anthropic`), SSE streaming tool-calling sessions (`/api/v1/assistant/*`), persistent memories (`/api/v1/memories`), and cron-scheduled fleet automation (`/api/v1/schedules`).
- **Unified Workflow/DAG + Lean Sandbox + Content-Addressed Artifacts**: Single-task, preset (`dev-review-test-accept`), and custom DAG multi-step pipelines (`/api/v1/workflows/*`) with operator accept/reject/cancel/retry, bounded OS process sandboxing (`internal/node/sandbox`), and immutable SHA-256 deduplicated artifacts (`artifacts_dir/<sha256>`).
- **Go Native Muse (`Noise_XX_25519_AESGCM_SHA256`)**: Pure-Go Noise XX encrypted transport and protobuf varint framing (`/api/v1/muse/*`) for remote Muse accounts, sessions, approvals, and browser screenshots.
- **4D Service Monitoring & Alerts**: Evaluates `host_reachability`, `process_state`, `application_health`, and `external_availability`, manages incidents with configurable thresholds, exposes read-only Komari summaries, and dispatches encrypted alert notifications.
- **Read-Only MCP & Usage Analytics**: JSON-RPC 2.0 (`2024-11-05`) read-only MCP endpoint (`POST /api/v1/mcp`), external MCP connector management/probing, and token/session usage aggregation (`/api/v1/usage/summary`).
- **Lifecycle, Upgrade & Migration**: Zero-trust Ed25519-signed node self-upgrade (`agf upgrade` via `releases_dir`), cross-platform user-service installer (`agf node install` / `agf node uninstall`), and Shadow Instance v5 migration (`fleet-hub migrate-v5` + `deploy/shadow-cutover.sh` + `deploy/rollback.sh`).

For a v6.7.5 candidate, build all five allowlisted AGF targets with explicit metadata, then stage and verify them against a live Hub before changing `releases_dir`. The `release_stage.py` gate covers only those five node binaries; `fleet-hub` and `web/dist` are a separate Hub deployment bundle and must be versioned, checksummed, configured, and health-checked independently:

```bash
VERSION=v6.7.5
COMMIT=$(git rev-parse HEAD)
BUILD_DATE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
LDFLAGS="-s -w -X main.Version=${VERSION} -X main.Commit=${COMMIT} -X main.BuildDate=${BUILD_DATE}"
mkdir -p dist
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-linux-amd64 ./cmd/agf
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-linux-arm64 ./cmd/agf
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-darwin-arm64 ./cmd/agf
CGO_ENABLED=0 GOOS=darwin GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-darwin-amd64 ./cmd/agf
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/agf-windows-amd64.exe ./cmd/agf
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="${LDFLAGS}" -o dist/fleet-hub-linux-amd64 ./cmd/fleet-hub
python3 deploy/release_stage.py --dist-dir dist --staging-dir /opt/agent-fleet-v6/data/releases-v6.7.5 \
  --version "${VERSION}" --commit "${COMMIT}"
# After a shadow Hub is configured with that staging directory:
python3 deploy/release_stage.py --staging-dir /opt/agent-fleet-v6/data/releases-v6.7.5 \
  --hub-url https://fleet-shadow.example.com --hub-public-key "${HUB_PUBLIC_KEY}" \
  --version "${VERSION}" --commit "${COMMIT}" --verify-live-hub
```

The script first stages only the five fixed-name binaries. `--commit` additionally checks each binary's clean-tree `vcs.revision`/`vcs.modified` metadata; normal/self-check mode checks `dist-dir`, while live verification checks the existing `staging-dir`. `--verify-live-hub` is a separate second step and must point to a Hub already configured to serve that staging directory (normally a shadow Hub); running it against the active Hub will correctly validate whatever the active Hub currently serves. The script refuses to replace an existing directory, atomically renames a same-filesystem temporary directory into place, and in live-verification mode checks each manifest's v2 Ed25519 signature when present, otherwise its legacy v1 signature, version, target, size, SHA-256, and binary response without following redirects. Legacy v1-only manifests are restricted to the configured Hub's fixed binary endpoint. Manifest bodies are bounded to 1 MiB, and local files are hashed and marker-scanned in bounded chunks up to 512 MiB. Use `--self-check` as the no-network fixed-target and build-metadata preflight. The Hub computes manifests dynamically from the five fixed-name binaries in `releases_dir`; it does not read hand-written manifest files. Neither mode changes the active `releases_dir`; perform the documented cutover only after shadow verification succeeds. The Python `cryptography` package is required for live signature verification.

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

# Create initial admin user and start Hub
go run ./cmd/fleet-hub init-admin --config config.yaml --username admin --password "<password>"
go run ./cmd/fleet-hub serve --config config.yaml
```

### 3. Enroll, Install Service & Upgrade Node (`agf`)

```bash
# Enroll with a Hub-issued one-time token
agf node init \
  --hub https://fleet.example.com \
  --token "<enrollment-token>" \
  --name "dev-workstation"

# Preview or install OS user service (launchd on macOS, systemd --user on Linux, Task Scheduler on Windows)
agf node install --dry-run
agf node install

# Or run foreground daemon / one-shot heartbeat / signed self-upgrade
agf daemon
agf heartbeat --once
agf upgrade --check
agf upgrade
```

The [CI test package workflow](.github/workflows/test-package.yml) provides raw, per-target binaries and a Linux Hub+web bundle for computer testing. Verify the archive checksum and package `SHA256SUMS` before extraction; the package is not a `.pkg`/`.msi`/`.deb` installer or a signed production release. For first bootstrap, obtain the binary and its signed manifest/public key from a controlled release channel, keep the previous executable plus `node.yaml`, node key, and AGY profiles for rollback, then run `agf version`, `agf doctor`, `agf node init`, and `agf heartbeat --once`. `agf node install --dry-run` previews a user service; after installation, verify the macOS LaunchAgent or Windows Task Scheduler entry and Hub node telemetry. See the [installed-node acceptance checklist](docs/testing/README.md#installed-node-acceptance-macos-and-windows) for the exact AGY OAuth, slot, ACP, interaction, upgrade, and evidence gates. Hub cutover does not update already-installed nodes: publish and verify the package, complete shadow/rollback checks, upgrade one canary node, verify telemetry and a real operator turn, then roll out to the fleet.

### 4. Production Deployment & Shadow Cutover / 生产部署与影子迁移

Reference templates and SOP scripts are provided in `deploy/`:
- [`deploy/config.example.yaml`](deploy/config.example.yaml) — Hub YAML configuration (`releases_dir`, `artifacts_dir`, `3d / 100 events / 256 MiB` cache policy)
- [`deploy/fleet-hub.service`](deploy/fleet-hub.service) — hardened systemd unit (`WorkingDirectory=/opt/agent-fleet-v6`, `MemoryMax=512M`)
- [`deploy/nginx.conf.example`](deploy/nginx.conf.example) — Nginx TLS reverse proxy (upstream `:8791`, SSE `proxy_buffering off`, WSS upgrade headers)
- [`deploy/shadow-cutover.sh`](deploy/shadow-cutover.sh) — repeatable side-by-side cutover script (`migrate-v5 --dry-run`, live import, `:8791` health + SPA `/` + RSS check, atomic Nginx switch)
- [`deploy/rollback.sh`](deploy/rollback.sh) — instant Nginx rollback (`:8791` -> `:8790`) with `:8790` health verification
- [`deploy/release_stage.py`](deploy/release_stage.py) — v6.7.5 staging gate for all five fixed-name AGF targets; atomically stages a new directory and verifies live Hub manifests, signatures, sizes, and SHA-256 values. It does not switch the active `releases_dir`.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full architectural specification and subsystem details.

For the current-versus-target native session HTTP contract and backend delivery plan, see [`docs/native-session-api.md`](docs/native-session-api.md) and [`docs/superpowers/plans/2026-12-10-v6-backend-adaptation.md`](docs/superpowers/plans/2026-12-10-v6-backend-adaptation.md).
