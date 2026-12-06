# Durable Qualification Admission Integration

> **For agentic workers:** Execute the reviewed plan in the current feature worktree and verify each original-authority boundary.

入口：[总体开发计划](2026-12-05-tarobird-deep-development.md)、[开发文档](../../development/agent-workbench/README.md)。

**Goal:** Make the original fixed-test admission and signed dispatch writer consume the persisted reader-23 registration and authenticated Node observation in their own transaction before creating any occupancy or Command.

**Architecture:** Extend the existing `WorkflowFixedTestAdmission` constructor with an explicit qualification repository and expected issuer. A reader-23 database requires that authority; older development fixtures retain their declared boundary. Select only the latest scoped observation fingerprint, then let the original qualification repository validate complete history, current credentials, registration lifecycle, enabled scope, Node boot, policy and time. Compare the returned policy to the admission's exact pinned qualification. Never derive Node boot from the Hub capability process. The production controller/composition gates remain closed until actual runtime confinement and settlement are verified.

**Tech Stack:** Python, SQLite, original Workflow/Capability writer, Ed25519 Command signing, pytest.

## Files and ownership

- Root: `hub/infrastructure/workflow_fixed_test_admission.py`, `workflow_fixed_test_reader21.py`, `workflow_fixed_test_dispatch_reader.py`, `workflow_fixed_test_dispatch_writer.py` and `tests/test_workflow_fixed_test_qualification_admission.py`.
- Qualification agent: repository, administrator/Node services and HTTP. Root does not change those APIs without coordinating.
- Node and receipt agents retain their current owned files.

## Required behavior and evidence

- [x] RED: reader 23 refuses DTO-only admission without changing original execution tables.
- [x] Positive: real preparation/receive, official backed-up migrations, administrator registration and authenticated observation produce one signed Command through the original dispatch writer.
- [x] Same transaction: qualification reads use the original writer; no new connection, provider, network or filesystem artifact reads.
- [x] Missing observation, revoked/replaced policy, credential rotation, Node/Workspace disabled, issuer/boot/policy drift, future/expired observation and corrupt history refuse before occupancy.
- [x] Caller rollback and injected downstream write failure leave no Command, outbox, budget, capability or lease delta.
- [x] The original reader-21 association/dispatch consumers recognize verified aggregate reader 22/23 successors; older code still rejects future catalogs through its original aggregate reader version fence.
- [x] Recovery of an already dispatched Command remains lookup-only when qualification is revoked or expires; qualification failure never authorizes duplicate dispatch or release.
- [x] Run focused qualification/admission/dispatch regressions and existing recovery contracts; verify UTF-8 without BOM, compilation, Ruff and scoped diff.

This task creates no new scheduler, settlement ledger, or Linux qualification claim. Administrator policy plus credential-authenticated observation establishes the durable registration boundary; actual physical execution still requires the retained Node controller and its separately verified runtime gate.

## Root verification checkpoint (2026-12-05)

The initial RED reproduced DTO-only admission and the absent constructor seam.
The admission/atomic/dispatch/reader/recovery union passed **299 tests in 371.07s**;
the latest focused admission suite passed **23 tests in 30.53s**. After scoped
revocation support was added to the repository, root's eight-module
qualification migration/backup/authority/admission + receipt/closure/offline
backup/lineage regression passed **186 tests in 189.06s**. The selections overlap.
UTF-8/no-BOM, in-memory Python compilation, scoped Ruff error/unused-import checks
and `git diff --check` pass. HTTP authentication, Node runtime evidence transport,
physical-stop/provider-zero settlement, live Linux qualification and production
release remain separate open work.
