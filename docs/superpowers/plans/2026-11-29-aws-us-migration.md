# AWS US Production Migration Implementation Plan

> **For agentic workers:** Execute in this session with explicit verification checkpoints. This is an operations migration; application behavior and schemas remain unchanged.

**Goal:** Move the complete agent-fleet production service and future GitHub deployments from Hong Kong to the existing Oregon Lightsail instance.

**Architecture:** Preserve the production release, absolute runtime paths, signing material, SQLite databases, transcripts and node identities. Prepare an inactive destination, seed data, stop source writes, synchronize and verify the final snapshot, then activate a single destination Hub. Publish through a dedicated Cloudflare Tunnel and preserve the Hong Kong origin as a forwarding endpoint and recovery snapshot.

**Tech Stack:** Debian 12, Docker, Python, SQLite, Nginx, Cloudflare Tunnel, GitHub Actions.

## Global Constraints

- Preserve existing AWS services and ports 80/443.
- No concurrent production Hubs or duplicate execution.
- Do not delete production history or existing rollback evidence.
- Preserve UTF-8 without BOM; credentials stay outside Git and logs.
- Evidence directory: `/Users/mango/.cache/agent-fleet/verification/aws-us-migration-20261129`.

### Task 1: Inventory and recovery preparation

- [x] Verify source release, active tasks, database inventory, container and launcher configuration.
- [x] Save source deployment config, Nginx, credentials and cloud routing privately.
- [x] Create a read-only temporary transfer identity and retain the original source unchanged.

### Task 2: Inactive destination

- [x] Transfer the existing runtime image and seed complete application/context data.
- [x] Install Nginx on a separate loopback/mesh port; configure a dedicated connector without switching DNS.
- [x] Install the exact receiver and deployment configuration; preflight imports without starting a second Hub.

### Task 3: Consistent cutover

- [x] Hold the source deployment lock, enter maintenance, recheck idle state and stop only the source Hub/guardian.
- [x] Final-sync data and record all application file hashes, core database integrity and existing historical database exceptions privately.
- [x] Start the destination Hub/guardian through a persistent systemd unit and verify accounts/readiness.
- [x] Switch Cloudflare DNS and source compatibility forwarding only after destination checks pass.
- [x] Update GitHub production SSH host, user and pinned host key; verify restricted deployment check mode.

### Task 4: Independent acceptance and handover

- [x] Verify public release assets, login/session continuity, transcript reads, Mac/Windows heartbeats and tool details.
- [x] Verify single-Hub topology, post-cutover storage/PSI and pre-existing AWS services.
- [x] Exercise the production deployment path and independently verify its receipt and resource versions.
- [x] Remove the exact temporary transfer authorization/key after verifying durable recovery copies.
- [x] Record the new topology and recovery procedure in the canonical runbook and linked indexes.

## Cutover evidence

- Source writes stopped before final synchronization; 6,342 application files (15,591,194,193 bytes), symlinks, ownership and modes matched exactly.
- Current core SQLite databases passed integrity and foreign-key checks. The historical root `cache.db` already fails reads on the source and was preserved unchanged. The extensionless transcript database matched byte-for-byte; its expensive deep/quick scans were stopped and have no passing result.
- The destination's installed receiver passed account/readiness/process verification and restricted `check` using the last production run's artifact.
- Public DNS now points to the dedicated Oregon tunnel. Hong Kong forwards stale DNS traffic to the sole AWS Hub and retains its frozen recovery tree.
- The pre-migration login cookie, all 100 baseline directory entries, and two histories per Mac/Windows node remained readable. Both clients reconnected; the AWS self-report is separately named `aws-oregon`.
- Independent Chrome checked 36 desktop/mobile pages, tool and reasoning-summary cards, settings dismissal and SSE. Main assistant loaded 7 models and 6 workspaces, with no business write. Existing disabled-memory API 404 remains an expected degraded feature.
- The production environment's SSH target and pinned host key now point to AWS; the dedicated key's forced command remains restricted. Main `b952891e187b3b9a13a07a3b15d889c2e6822a33` passed CI46263412585, deployed/succeeded to AWS and created its local rollback snapshot. Independent comparison matched 1,399 backend files and 114 public resources. The two Linux execution Nodes were moved from the old mesh TLS address to AWS; fresh heartbeats and successful polls were verified.

Operational topology and recovery constraints are documented in [the migration runbook](../../../deploy/aws-production-migration.md). Final CI/receipt and acceptance evidence belongs in the private evidence directory and the canonical operations runbook; an in-progress check is never a passing receipt.

The old CI key and the exact temporary read-only transfer authorization have been removed from the source, retaining every unrelated SSH identity. The original source maintenance marker remains; the deployment freeze lock is released only after retirement of those identities.

Final acceptance re-read all 100 baseline IDs in the live 1,000-row directory sample: none missing. The AWS release was rechecked in 36 desktop/mobile pages after deployment. Temporary transfer private key removal and the old restart barrier were verified; the source deployment freeze service exited successfully. Canonical host, tunnel, execution-node and project indexes were updated in place on the vault master branch; `doc-check --quick` passed all three checks.
