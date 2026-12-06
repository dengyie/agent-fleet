# Fixed-Test Qualification Authority Implementation Plan

> **For agentic workers:** Execute this plan task by task. The owner has explicitly authorized inline implementation in the current feature worktree. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a persistent, same-database trusted registration and authenticated Node qualification-observation authority for fixed tests, without connecting it to production admission or enabling any execution gate.

**Architecture:** An explicit trusted administrator operation stores the exact canonical `RegisteredDagFixedTest`, an expected issuer, and an exact `NodeSandboxQualification` policy in a registration row. After the existing Node credential authentication route supplies its authenticated credential fingerprint, a Node observation writer stores an immutable observation only when it matches that policy and `node_credential_is_current()` succeeds in the original Platform/Workflow database transaction. A read-only same-writer reader rechecks current registration lifecycle, enabled Workspace/Node, current credential, boot, all qualification fields, digest and validity before returning the retained authority facts.

**Tech Stack:** Python 3, SQLite, frozen dataclasses, the existing `RegisteredDagFixedTest` and `NodeSandboxQualification` contracts, `PlatformRepository.node_credential_is_current`, pytest.

**Root integration checkpoint (2026-12-05):** Reader-23 additive schema, original
whole-pair backup migration, predecessor compatibility, frozen plain/encrypted
restore and original admission consumption are now implemented. The eight-module
qualification/receipt/closure/backup/lineage selection including admission passed
**186 tests in 189.06s**. Scoped Ruff and in-memory compilation passed on the 33
Python checkpoint files. `revoke` additionally accepts optional `owner_id` and
`workspace_id` filters for authenticated transport scoping. The HTTP surface is
still under implementation and has not completed its authentication matrix;
live Linux and production execution/settlement remain open. See the
[admission plan](2026-12-05-fixed-test-durable-admission.md),
[HTTP plan](2026-12-05-fixed-test-qualification-http-composition.md) and
[current stage evidence](../../development/agent-workbench/references.md#2026-12-05-root-stage-summary).

## Global Constraints

- This implementation slice owns only `hub/infrastructure/workflow_fixed_test_qualification_repository.py`, `tests/test_workflow_fixed_test_qualification_authority.py`, and this plan. Root owns the qualification schema, global migration, Workflow aggregate reader, and backup/restore wiring.
- Do not modify `workflow_schema.py`, `platform_backup.py`, receipt, admission, HTTP authentication/composition, production gates, or other agent-owned files; root owns those integration points.
- The new repository must refuse reads and writes when the qualification leaf schema is absent, partial, or unsupported. It must not self-migrate or issue DDL from an ordinary repository operation.
- The leaf migration is connected to the global Workflow reader marker and the original whole-database backup barrier through the root-owned migration module. Authority tests invoke `WorkflowRepository.migrate_workflow_fixed_test_qualification(...)`; they do not install the leaf directly or seed reader markers.
- Node boot identity is the exact boot reported through the existing authenticated Node request path. `CapabilityRepository.boot_id` is Hub process provenance and must never populate or substitute for `node_boot_id`.
- Only an authenticated route may call the observation writer with the credential fingerprint from its authentication context. `actor_id` on administrator writes is audit provenance; HTTP/admin authorization is supplied by root's later composition work.
- Registration and observation snapshots are canonical, bounded, digest checked, and scoped to the original owner/workspace/node. Qualification observations never alter or extend the administrator's expected policy or its validity interval.
- Expired, revoked, replaced, boot-drifted, credential-rotated, disabled-Node, disabled-Workspace, malformed, or cross-scope facts fail closed. Historical rows remain available for backup and audit; they are never fallback authority.
- All produced files use UTF-8 without BOM. No live Linux qualification is performed or claimed.

## Frozen Data Contract

The leaf schema uses `platform_fixed_test_qualification_schema_meta(singleton=1, schema_version=1, minimum_reader_version=23)`, `platform_fixed_test_sandbox_registrations`, and `platform_fixed_test_qualification_observations`. Reader 23 is the planned aggregate Workflow reader marker after root installs this leaf; the module keeps the leaf marker separate from the existing fixed-test reader-22 marker.

`platform_fixed_test_sandbox_registrations` stores the registration ID, exact owner/workspace/node scope, bounded canonical `RegisteredDagFixedTest` bytes and digest, expected issuer ID, exact canonical `NodeSandboxQualification` policy bytes and digest, trusted actor ID, creation time, lifecycle (`active`, `revoked`, `replaced`), retirement actor/time/reason, and optional replacement registration ID. The immutable canonical fields never change. Replacing requires one explicit atomic operation that retires the prior active row and inserts a new policy row; registration ID reuse with changed bytes is a conflict.

`platform_fixed_test_qualification_observations` is append-only. Each row stores owner/workspace/registration ID, monotonically allocated observation sequence, issuer ID, Node ID and boot ID, credential fingerprint, exact qualification snapshot/digest, and authenticated observation time. A unique key over registration, issuer, boot, credential fingerprint and policy digest makes exact replay idempotent while allowing credential rotation to record a new authenticated observation. Readers select the highest sequence only; they never fall back to older rows when the newest one is stale or invalid.

The exact repository interface is:

```python
class WorkflowFixedTestQualificationRepository:
    def register_admin_policy(
        self, registration: RegisteredDagFixedTest, *, qualification_policy: NodeSandboxQualification,
        expected_issuer: str, actor_id: str, now: float,
        replace_registration_id: str | None = None,
    ) -> RegisteredFixedTestQualification: ...

    def revoke(self, registration_id: str, *, actor_id: str, reason: str, now: float) -> None: ...

    def record_node_observation(
        self, connection: sqlite3.Connection, *, registration_id: str, issuer_id: str,
        owner_id: str, workspace_id: str, node_id: str, node_boot_id: str,
        qualification: NodeSandboxQualification, credential_fingerprint: str, now: float,
    ) -> QualificationObservationRecord: ...

    def read_current_in_writer(
        self, connection: sqlite3.Connection, *, registration: RegisteredDagFixedTest,
        expected_issuer: str, owner_id: str, workspace_id: str, node_id: str,
        node_boot_id: str, credential_fingerprint: str, source_alias: str, now: float,
    ) -> RegisteredFixedTestQualification: ...
```

`WorkflowFixedTestQualificationRepository` accepts only the exact `WorkflowRepository` type. `register_admin_policy()` owns a short explicit repository writer transaction but performs no migration. `record_node_observation()` and `read_current_in_writer()` require an active transaction on the configured same database and open no connection. Both enforce main-database path identity, foreign keys on, query-only off, and no attached database. `read_current_in_writer()` does not set an `execution_authorized` flag: it returns the retained canonical registration, policy and observation provenance for a later admission writer to re-read and compare.

## File Map

- Root-owned `hub/infrastructure/workflow_fixed_test_qualification_schema.py` and `hub/infrastructure/workflow_fixed_test_qualification_migration.py` provide exact leaf DDL, aggregate marker transition, original whole-database backup barrier, and bounded snapshot/lineage validation.
- Create `hub/infrastructure/workflow_fixed_test_qualification_repository.py`: explicit administrator registration/revocation, authenticated Node observation write, and original-transaction current authority reader. Reuse only the existing read-only `node_credential_is_current()` helper.
- Create `tests/test_workflow_fixed_test_qualification_authority.py`: real PlatformRepository/WorkflowRepository setup, official reader-23 migration, Node enrollment/authentication, then repository behavior tests. No hand-written authority marker or fake credential fingerprint.
- Create this plan: frozen contract, task order, exact commands, and evidence boundary.

## Task 1: Add and inspect the additive qualification leaf schema

**Files:**

- Create: `hub/infrastructure/workflow_fixed_test_qualification_schema.py`
- Test: `tests/test_workflow_fixed_test_qualification_authority.py`

**Interfaces:**

- Consumes: `workflow_fixed_test_schema_meta` at reader 22, `workspaces`, `nodes`, and `node_credentials` from the original database, plus the canonical domain DTOs.
- Produces: `DDL`, `READER_VERSION = 23`, `WorkflowFixedTestQualificationSchemaError`, `inspect_optional_schema(connection, *, repository=None) -> bool`, and `_install_in_writer(connection) -> None` for root's global migration owner.

- [ ] Define exactly the three `platform_fixed_test_*` tables and their unique/index declarations described above. Use CHECK constraints for bounded UTF-8 identifiers, canonical snapshot byte sizes, lowercase 64-character digests, safe integer sequences and finite timestamps.
- [ ] Make the registration primary key include owner/workspace/registration ID. Add source foreign keys to `workspaces` and `nodes`; add observation foreign keys to the registration primary key. Do not cascade delete historical authority.
- [ ] Implement `inspect_optional_schema(connection, *, _catalog=None)` and `validate_snapshot(connection)` that accept a fully absent leaf only while the parent reader marker is 22, require the exact leaf and declarations at marker 23, and reject partial tables, extra objects, bad marker versions, malformed metadata, missing indexes or foreign-key drift.
- [ ] Implement `_install_in_writer(connection)` that requires an active `BEGIN IMMEDIATE` transaction, foreign keys enabled, the exact main database, existing reader-22 fixed-test closure schema, and no preexisting partial leaf. It installs only the leaf DDL and leaf marker; it does not update `workflow_schema_meta` or claim backup completion. Expose the requested `migrate(...)` signature as the explicit migration entrypoint used by root's integration; require both artifact and backup roots and both original fixed-test public keys, and fail closed until the root-owned aggregate marker/backup migration owner is present.
- [ ] Verify schema inspection is read-only with SQLite trace and `total_changes`, and installer failure rolls back without leftover leaf objects.

## Task 2: Implement trusted administrator registration and lifecycle

**Files:**

- Create: `hub/infrastructure/workflow_fixed_test_qualification_repository.py`
- Test: `tests/test_workflow_fixed_test_qualification_authority.py`

**Interfaces:**

- Consumes: Task 1 schema contract; exact `RegisteredDagFixedTest` and `NodeSandboxQualification` parsers; the Platform database's enabled Workspace and Node rows.
- Produces: `WorkflowFixedTestQualificationRepository(workflows)` and `register_admin_policy(...)`, `revoke(...)` as specified above.

- [ ] Require exact DTO types, reparse canonical bytes, verify registration and qualification Node IDs match, registration owner/workspace match the policy scope, source alias is in the registration, and qualification validity is bounded and ordered.
- [ ] Insert a new immutable active row and audit actor/time inside the repository's original database transaction. An exact replay for the same registration ID returns the stored record without changing rows; same ID with changed registration, issuer, or qualification policy fails with a bounded conflict.
- [ ] When `replace_registration_id` is supplied, require the old row to be active and in the same owner/workspace/node scope, retire it as `replaced`, and insert the new row atomically. Any failure preserves the old active row.
- [ ] Revoke only the exact active row with bounded reason, actor and time. Repeated identical revoke is idempotent; replacement/revocation cannot be reversed or silently reactivate old qualifications.
- [ ] Require a currently enabled Workspace and Node during registration. Do not infer administrator identity from an arbitrary node credential or Hub process boot ID.

## Task 3: Implement authenticated observation and same-writer read

**Files:**

- Modify: `hub/infrastructure/workflow_fixed_test_qualification_repository.py`
- Test: `tests/test_workflow_fixed_test_qualification_authority.py`

**Interfaces:**

- Consumes: Task 2 active registration row; Node HTTP's authenticated credential fingerprint; `node_credential_is_current(connection, owner=..., node=..., fingerprint=...)`.
- Produces: `record_node_observation(connection, ...) -> QualificationObservationRecord` and `read_current_in_writer(connection, ...) -> RegisteredFixedTestQualification`.

- [ ] Validate the caller-owned connection once before SQL: exact configured database, active transaction, only `main`, `foreign_keys=1`, `query_only=0`.
- [ ] Before observation insert, reread the active registration and enabled Workspace/Node rows; reparse and digest-check both registration and policy snapshots; compare exact owner/workspace/node/issuer/boot and the entire observed qualification canonical bytes to the immutable policy; recheck current credential fingerprint using the existing helper; require `qualified_at <= now < valid_until`.
- [ ] Allocate the next observation sequence under the same transaction. Exact duplicate tuple returns the existing immutable observation; any conflicting row or sequence inconsistency fails closed. Never accept self-reported evidence that differs from policy and never use `CapabilityRepository.boot_id`.
- [ ] In `read_current_in_writer`, repeat the same registration, workspace, node, credential and policy checks, select exactly the highest observation sequence, validate all stored bytes/digests and source alias, and compare the current supplied boot/fingerprint with that observation. Missing, stale, expired, revoked, replaced, rotated, drifted or malformed facts produce bounded errors.
- [ ] Ensure both methods perform no filesystem, artifact, network or second-connection operations and make no writes from the read path.

## Task 4: Add real-authority tests and verify

**Files:**

- Create: `tests/test_workflow_fixed_test_qualification_authority.py`

**Fixtures and evidence:**

- Initialize `PlatformRepository` and `WorkflowRepository` on one SQLite file. Create an enabled workspace and Node, enroll/provision a real Node credential through `PlatformRepository`, authenticate it through `authenticate_node_credential()`, and use only the returned `credential_fingerprint` for observation.
- Install the leaf with the schema module's migration-owner helper during explicit test setup after the existing reader-22 migration. The test does not hand-create a schema marker, seed a credential row, or treat a caller boolean as authority.
- Keep all tests local and offline. They prove persistence/authentication/read semantics only, not live Linux namespace/cgroup qualification or production admission.

- [x] Add success and exact replay tests proving one active registration, a persisted authenticated observation, correct canonical digests and a read result from the original transaction.
- [x] Add wrong owner/workspace/node/issuer/boot/policy/source alias and forged credential fingerprint refusals; assert no observation write and all existing holds/history unchanged.
- [x] Add registration ID content conflict, duplicate replacement, replacement lifecycle, explicit revocation, and old-observation rejection tests.
- [x] Rotate the Node credential through `provision_node_credential`; prove the old fingerprint fails current-read, then authenticate the new credential, record a new observation and prove only the newest exact observation reads current.
- [x] Add disabled Node/workspace, expired/before-validity, bool/NaN/infinite/oversized timestamp, invalid digest/canonical snapshot, and stale boot rejection tests.
- [x] Add transaction purity tests: same-database caller transaction reuse, no writes from reader, atomic rollback, and bounded errors for attached DB/read-only/wrong-path calls.
- [x] Run the authority suite: 23 passed in 8.60s.
- [x] Run `py_compile`, UTF-8/no-BOM validation, and `git diff --check`; Ruff was unavailable in the configured Python environment.
- [x] Report results only for the authority persistence slice. Do not mark global migration, backup/restore, authenticated HTTP composition, same-writer admission consumption, live Linux qualification, provider execution, settlement or production gate complete.

## Task 5: Handoff to root for global integration

- [ ] Give root the exact DDL/reader marker contract, public repository signatures, migration installer call boundary, and backup-barrier requirements.
- [ ] Root adds the qualification leaf to aggregate Workflow schema inspection and backup/restore validation, installs it only after a verified whole-database backup in the original migration owner, and wires the authenticated Node/admin composition.
- [ ] Freeze this slice after review. Do not commit or change the production gate.
