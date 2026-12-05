# Transcript Deployment Budget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Allow production deployments to complete bounded full SQLite transcript snapshots while preserving integrity/FK validation, rollback, and disk safeguards.

**Architecture:** Extend the existing root-owned deployment resource budget so the transaction budget is the single source for systemd runtime and per-database verification timeout. Keep the full snapshot and integrity/FK checks unchanged, lower production cache pressure to the measured safe value, and align the GitHub outer timeout and operator documentation with the new bound.

**Tech Stack:** Python 3, SQLite backup API, systemd-run, GitHub Actions, pytest.

## Global Constraints

- Keep complete SQLite `integrity_check` and `foreign_key_check` validation.
- Keep `unsnapshotted_database_code_changed` and rollback protections.
- Do not modify `frontend/` or run real Agent CLI, OAuth, model, or control requests.
- Preserve root-owned receiver validation, bounded cancellation, and exact database inventory.
- All changed files remain UTF-8 without BOM.

### Task 1: Reproduce and fix timeout budget coupling

**Files:**
- Modify: `deploy/auto_release.py`
- Modify: `deploy/auto_deploy_ssh.py`
- Test: `tests/test_auto_deploy.py`

- [ ] Add a regression asserting a large configured deployment budget is accepted, passed to `verify_database_backup`, and used for systemd `RuntimeMaxSec`.
- [ ] Run the focused test before implementation and observe the current 3600-second/ hardcoded verification failure.
- [ ] Raise the finite deployment budget ceiling to 7200 seconds, make `verify_database_backup(path, *, cache_mib, timeout_seconds)` validate/use that timeout, and pass the transaction budget from `backup_databases`/`Deployment.apply`.
- [ ] Keep cancellation behavior and error category unchanged.
- [ ] Run focused deployment tests.

### Task 2: Align production configuration and workflow bounds

**Files:**
- Modify: `deploy/auto-deploy.example.json`
- Modify: `deploy/auto-deploy.md`
- Modify: `.github/workflows/ci.yml`
- Test: `tests/test_auto_deploy.py`

- [ ] Document the 7200-second measured maximum, 120-second startup default, and 120-minute Actions outer bound.
- [ ] Set example cache to 128 MiB and deployment budget to 7200 seconds.
- [ ] Set deploy job timeout to 120 minutes and preserve non-canceling concurrency.
- [ ] Update tests to assert the new finite bounds.

### Task 3: Verify, review, and commit

**Files:**
- Test: affected deployment and release tests plus diff checks.

- [ ] Run focused and relevant full tests, `git diff --check`, and UTF-8/BOM scans.
- [ ] Perform production code review of the diff and resolve findings.
- [ ] Commit and push the branch, then open a PR and wait for Windows/macOS/Linux/package checks.

### Task 4: Archive the rolled-back production attempt safely

**Files:**
- Create: one exact-path allowlisted archive helper outside the repository if needed.
- Modify: canonical operations note only after evidence is collected.

- [ ] Reconfirm `result.json` is `rolled_back`, `last-success.json` is unchanged, and no pending/maintenance marker exists.
- [ ] Stream the exact failed directory `47535548034-3vm7ldpn` to MangoDrive without a second local copy, verify cloud readback and digest, then delete only that exact directory.
- [ ] Verify released disk space and preserve the archive receipt.

### Task 5: Merge, install receiver/config, deploy, and accept

- [ ] Rebase the branch onto latest `origin/main` before merge.
- [ ] Merge the PR into `main` after green checks.
- [ ] Atomically install the receiver/config with 128 MiB cache and 7200-second transaction budget.
- [ ] Track the main deployment and verify health, manifest SHA, last-success, no pending marker, and session/event read APIs.
- [ ] Report concrete commands, results, remaining boundaries, and whether frontend PR #109 remains compatible.
