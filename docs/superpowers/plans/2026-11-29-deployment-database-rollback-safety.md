# Deployment Database Rollback Safety Implementation Plan

> **For agentic workers:** This plan is executed inline in the current isolated worktree.

**Goal:** Prevent production rollback from overlooking enabled persistent databases while keeping the large transcript database out of full per-deploy snapshots.

**Architecture:** Separate databases that require a full rollback snapshot from explicitly backward-compatible databases. Validate both inventories before deployment, snapshot the Muse database, and verify the old release after retaining transcript schema/data.

**Tech Stack:** Python 3.10+, SQLite backup API, pytest, the existing systemd deployment receiver.

## Global Constraints

- Preserve the production Hub and current database contents during implementation.
- Do not copy or integrity-scan the 14 GB live transcript database during this task.
- Keep the existing maintenance, backup, rollback and fail-closed transaction semantics.
- Update the installed AWS receiver and root-owned configuration only after tests pass.

---

### Task 1: Reproduce the missing database inventory

**Files:**
- Modify: `tests/test_auto_deploy.py`
- Modify: `deploy/auto-deploy.example.json`

- [x] Assert Muse is in the full snapshot list and transcripts are explicitly listed as rollback-compatible.
- [x] Run the focused test and confirm it fails against the current configuration.

### Task 2: Implement inventory validation and compatible-database rollback

**Files:**
- Modify: `deploy/auto_release.py`
- Modify: `tests/test_auto_deploy.py`

- [x] Validate all configured paths before downtime and reject missing, duplicate, symlinked or escaping paths.
- [x] Capture compatible database schema fingerprints before activation.
- [x] On rollback, preserve compatible databases, record changed paths and require the old release health check to pass.
- [x] Test successful snapshot, failed deployment with compatible schema change, and invalid inventory rejection.

### Task 3: Synchronize production receiver and validate live service

**Files:**
- Modify: `deploy/auto-deploy.md`
- Modify: `/etc/agent-fleet-deploy.json` on AWS
- Modify: `/usr/local/lib/agent-fleet-deploy/auto_release.py` on AWS

- [ ] Document the two database policies and transcript size tradeoff.
- [ ] Install receiver and configuration atomically while the current service remains running.
- [ ] Verify receiver/config permissions, active service health, public SHA and node heartbeats.
