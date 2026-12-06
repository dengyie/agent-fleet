# Fixed-Test Qualification HTTP and Composition Implementation Plan

> **For agentic workers:** Execute this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose a default-off, authenticated administrator/Node HTTP boundary for the reader-23 fixed-test qualification authority and provide a composition helper that wires the existing repository without migration or execution authority.

**Architecture:** The application service converts only canonical fixed-test DTO payloads, binds administrator actor/owner to `g.operator`, binds Node owner/id/fingerprint to the existing `require_platform_node` context, and delegates persistence to `WorkflowFixedTestQualificationRepository`. Administrator evidence is validated through the existing `ArtifactStore` under `artifact_snapshot_barrier`; the barrier stays held through the short registration/replacement writer commit so deletion and backup cannot interleave between verification and durable reference insertion. Artifact reads finish before the Workflow writer transaction opens. Two independently registerable Flask blueprints provide operator registration/replacement/revocation and Node observation; root-owned composition/routes/config wiring remains outside this slice.

**Tech Stack:** Python 3, Flask, existing `require_operator`/`require_platform_node`, bounded `decode_snapshot`, existing ArtifactStore and snapshot barrier, SQLite WorkflowRepository, frozen fixed-test DTOs, pytest.

## Global Constraints

- Gate name is exactly `PLATFORM_WORKFLOW_FIXED_TEST_QUALIFICATION_ENABLED`; it is independent and default-off.
- Gate-off requests return bounded 404 and perform no service/store/artifact I/O.
- Enabled composition requires the original Workflow gate and reader-23/qualification schema already installed; this helper never migrates.
- Administrator identity and actor are `g.operator`; request bodies cannot supply or override owner/actor authority.
- Node identity and credential fingerprint are `g.platform_node_owner`, `g.platform_node_id`, and `g.platform_node_credential_fingerprint`; Node routes never fall back to operator auth.
- Admin registration/replacement/revocation and Node observation must remain observation/qualification storage only; every successful response includes `execution_authorized: false`.
- Qualification evidence must be real, ready, owner/workspace-scoped artifacts whose manifest and bytes match the referenced hash/size. Validation and byte reads occur under the original ArtifactStore snapshot barrier before entering the Workflow writer transaction; that same barrier remains held until the transaction commits, preserving consistency at registration time. The barrier does not promise permanent artifact retention after registration.
- Bodies are bounded, UTF-8 JSON objects with duplicate-key rejection, unknown-field rejection, exact nested DTO parsing, and no credential/fingerprint/evidence private-path output.
- Root owns `hub/config.py`, `hub/bootstrap.py`, `hub/web.py`, `hub/composition/app_config.py`, `hub/composition/routes.py`, `hub/composition/workflows.py`, and composition tests; this slice does not edit them.
- Do not enable production fixed-test execution, commit, push, merge, or modify schema/migration/backup/admission files.

## File Map

- Create `hub/application/workflow_fixed_test_qualification.py`: service boundary, DTO parsing, artifact evidence barrier validation, bounded public projections, and same-Workflow-transaction observation writes.
- Create `hub/http/workflow_fixed_test_qualification_routes.py`: independently registerable `operator_bp` and `node_bp`, strict gate/auth/body/origin/machine-header boundaries, and bounded service/repository error mapping.
- Create `hub/composition/workflow_fixed_test_qualification.py`: `wire_workflow_fixed_test_qualification(app, config, repository, *, clock)` service wiring and reader-23 preflight; no migration and no route-registry edits.
- Create `tests/test_workflow_fixed_test_qualification_http.py`: RED/GREEN real Flask tests using one Platform/Workflow SQLite database, official reader-23 migration, real Node enrollment/authentication, and real ArtifactStore evidence.
- Create this plan document.

## Frozen Interfaces

```python
class WorkflowFixedTestQualificationService:
    def __init__(self, repository, artifact_store, *, clock): ...
    def register(self, actor_id: str, values: dict[str, object]) -> dict[str, object]: ...
    def replace(self, actor_id: str, old_registration_id: str, values: dict[str, object]) -> dict[str, object]: ...
    def revoke(self, actor_id: str, registration_id: str,
               workspace_id: str, reason: str) -> None: ...
    def observe(self, *, registration_id: str, owner_id: str, node_id: str,
                credential_fingerprint: str, values: dict[str, object]) -> dict[str, object]: ...
```

`values` for `register` and `replace` have exactly `registration`, `qualification_policy`, and `expected_issuer`. The dedicated replace route supplies the old registration ID as its path and rejects body overrides. `values` for `observe` have exactly `registration`, `issuer_id`, and `qualification`, with no owner/node/fingerprint fields. The body registration ID must equal the observation path ID before any writer transaction opens. Revoke takes an explicit `workspace_id` because the durable key is `(owner_id, workspace_id, registration_id)` and registration IDs can repeat across workspaces. DTO values are canonical payload dictionaries parsed through `RegisteredDagFixedTest.parse(canonical_json(...))` and `NodeSandboxQualification.parse(canonical_json(...))`.

Routes export:

```python
operator_bp  # POST /api/platform/v1/workflow-fixed-test-qualifications/registrations
             # POST /api/platform/v1/workflow-fixed-test-qualifications/registrations/<registration_id>/replace
             # POST /api/platform/v1/workflow-fixed-test-qualifications/registrations/<registration_id>/revoke
             # revoke body: exactly workspace_id and reason
node_bp      # POST /api/platform/v1/nodes/fixed-test-qualifications/<registration_id>/observations
```

Composition exports:

```python
def wire_workflow_fixed_test_qualification(app, config, repository, *, clock): ...
```

When enabled, it publishes `app.extensions['fleet']['services']['workflow_fixed_test_qualification']`. It requires an exact `WorkflowRepository`, an installed reader-23 qualification leaf, and `services['platform_artifacts']`; it performs only read preflight and object construction. Root's route registry imports `operator_bp` and `node_bp` and registers them independently.

### Task 1: Write HTTP RED contract tests

**Files:**
- Create: `tests/test_workflow_fixed_test_qualification_http.py`

**Interfaces:**
- Consumes: existing `create_app`/Flask fixtures only for app/auth conventions; imports the not-yet-existing service, route, and composition symbols.
- Produces: concrete route paths, body shapes, status/error mappings, and security assertions for later tasks.

- [x] **Step 1: Add import and contract assertions** for the service constructor, `operator_bp`, `node_bp`, and composition helper.
- [x] **Step 2: Add tests for strict body decoding**: duplicate JSON keys, unknown owner/actor/fingerprint fields, oversized JSON, and non-JSON requests return bounded errors.
- [x] **Step 3: Add tests for gate and auth boundaries**: gate-off returns before service lookup; operator routes reject machine headers and Node credentials; Node routes reject operator-only identity and body authority injection.
- [x] **Step 4: Add real fixture helpers** that initialize reader 22 then official qualification migration, use actual workspace/node rows, enroll and authenticate a real Node credential, publish real ArtifactStore evidence, and build canonical DTOs from contract fixtures. The fixture enters through `create_app` and root-owned composition/routes.
- [x] **Step 5: Run the focused file before implementation.** RED tests reproduced path/body ID mismatch, missing workspace-scoped revoke, evidence I/O misclassification and early barrier release.

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_workflow_fixed_test_qualification_http.py --tb=short`

Expected: FAIL because the new service/routes/composition modules do not yet exist or their contract is incomplete.

### Task 2: Implement the application service

**Files:**
- Create: `hub/application/workflow_fixed_test_qualification.py`
- Test: `tests/test_workflow_fixed_test_qualification_http.py`

**Interfaces:**
- Consumes: exact repository methods `register_admin_policy`, `revoke`, `record_node_observation`; fixed-test DTOs; `ArtifactStore.get/read`; `artifact_snapshot_barrier`.
- Produces: `WorkflowFixedTestQualificationService` with the frozen methods and bounded `WorkflowFixedTestQualificationServiceError`.

- [x] **Step 1: Implement bounded DTO parsing.** Convert nested payload dictionaries with `canonical_json`; reject wrong types, noncanonical values, extra nested keys, and owner/workspace/node mismatches before repository calls.
- [x] **Step 2: Implement evidence validation.** For every `qualification_policy.qualification_evidence` reference, hold `artifact_snapshot_barrier(artifact_store.root)`, call `get(actor_id, registration.workspace_id, artifact_id)`, require matching owner/workspace/hash/size and `read(...)` bytes with the same size/hash, then keep the barrier held through the repository registration transaction. Map missing/scope mismatch to one bounded artifact error and store I/O failures to bounded 503; never expose the filesystem path.
- [x] **Step 3: Implement admin registration and replacement.** Require `registration.owner_id == actor_id`; validate evidence; call `register_admin_policy(... actor_id=actor_id, now=clock(), replace_registration_id=...)`. Dedicated replacement uses the old path ID and same owner/workspace scope; the body cannot override it.
- [x] **Step 4: Implement revoke.** Require a bounded nonempty reason and explicit workspace scope, call repository `revoke(... actor_id=actor_id, owner_id=actor_id, workspace_id=workspace_id, now=clock())`, and return no private row data.
- [x] **Step 5: Implement Node observation.** Require authenticated owner/node/fingerprint arguments from the route, require registration owner equals authenticated owner and registration ID equals path, parse qualification, then open the repository's original `WorkflowRepository.transaction()` and call `record_node_observation` with the authenticated context. No artifact or network I/O is performed in this writer transaction.
- [x] **Step 6: Implement bounded public projections.** Include registration/workspace/node/lifecycle, issuer metadata, qualification digest and validity, observation sequence/time and `execution_authorized: False`; omit fingerprints, raw evidence references/paths, snapshots, and private filesystem data.
- [x] **Step 7: Run focused tests.** Real HTTP auth and service workflows pass.

### Task 3: Implement independently registerable operator and Node blueprints

**Files:**
- Create: `hub/http/workflow_fixed_test_qualification_routes.py`
- Test: `tests/test_workflow_fixed_test_qualification_http.py`

**Interfaces:**
- Consumes: service key `workflow_fixed_test_qualification`, `require_operator`, `require_platform_node`, `decode_snapshot`, `ApplicationError`, and `g.*` identity fields.
- Produces: exported `operator_bp` and `node_bp` with the four frozen endpoints.

- [x] **Step 1: Add shared gate boundary.** Require the exact qualification gate; gate-off returns before service lookup. Reject machine credential headers on operator routes and enforce same-Origin mutation requests.
- [x] **Step 2: Add strict body reader.** Read at most 65,537 bytes, pass bytes to `decode_snapshot`, require exact top-level fields, and bound duplicate-key, oversized, malformed and unknown-field errors.
- [x] **Step 3: Add operator routes.** Decorate only with `@require_operator`; pass `g.operator`; revoke body contains exactly workspace and reason. Never read owner/actor from the body.
- [x] **Step 4: Add Node route.** Decorate only with `@require_platform_node`; pass authenticated Node owner/id/fingerprint and reject body authority fields.
- [x] **Step 5: Add error/status mapping.** Missing/cross-owner/workspace resources return 404; invalid payloads 400; oversize 413; conflicts/stale credentials/inactive records 409; store I/O failures bounded 503. Errors omit credentials and evidence paths.
- [x] **Step 6: Set `Cache-Control: no-store` on both blueprint surfaces and return bounded JSON success envelopes with `execution_authorized: false`.
- [x] **Step 7: Run HTTP tests.** The suite uses the real `create_app`, original operator/Node authentication, official reader-23 migration, real ArtifactStore evidence, credential rotation and same-writer reads.

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_workflow_fixed_test_qualification_http.py --tb=short`

Expected: all route/service tests pass with the root-owned real composition registering both blueprints.

### Task 4: Implement composition helper and reader-23 preflight

**Files:**
- Create: `hub/composition/workflow_fixed_test_qualification.py`
- Test: `tests/test_workflow_fixed_test_qualification_http.py`

**Interfaces:**
- Consumes: `WorkflowRepository`, qualification repository, `app.extensions['fleet']['services']['platform_artifacts']`, `config.platform_workflow_fixed_test_qualification_enabled`, and `clock`.
- Produces: `wire_workflow_fixed_test_qualification(app, config, repository, *, clock)` and service registry entry `workflow_fixed_test_qualification`.

- [x] **Step 1: Validate exact boolean gate and return without I/O when false.**
- [x] **Step 2: Require original workflows gate and exact reader-23 schema in a read-only transaction.** Confirm the qualification leaf is installed with `inspect_optional_schema`; never invoke migration or DDL.
- [x] **Step 3: Require the original ArtifactStore service and construct `WorkflowFixedTestQualificationRepository(repository)` plus `WorkflowFixedTestQualificationService(..., artifacts, clock=clock)`.
- [x] **Step 4: Publish only the service key; route/config/workflow wiring stays in the root-owned composition entry points and execution remains disabled.
- [x] **Step 5: Add tests for disabled, missing reader, missing artifact store, wrong repository type, frozen schema and successful service wiring.

### Task 5: Full verification and root handoff

**Files:**
- Test: `tests/test_workflow_fixed_test_qualification_http.py`
- Verify: newly created modules and plan

- [x] Run focused HTTP/composition tests and the existing qualification authority/backup/integration suites.
- [x] Compile the 11 changed Python files in memory, check UTF-8 without BOM, `git diff --check`, and Ruff safety checks.
- [x] Verify no migration call occurs in the helper and no production execution gate is enabled.
- [x] Root reviewed the frozen interfaces, original repository/ArtifactStore reuse, route/config wiring, barrier lifetime and admission compatibility. Qualification alone does not authorize execution.

### Root verification checkpoint — 2026-12-05

Root reran qualification composition, HTTP and authority alongside the current
Linux controller fixtures: **241 passed in 17.08s** (61 qualification cases and
180 Linux cases). The Linux files are separate ongoing work and are excluded
from this qualification HTTP commit.

The independent adjacent selection below passed **90 tests in 19.62s**:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_config.py tests/test_workflow_http.py \
  tests/test_workflow_fixed_test_qualification_backup.py \
  tests/test_workflow_fixed_test_qualification_integration.py --tb=short
```

The eleven changed/new Python files passed in-memory compilation and UTF-8/no-BOM
checks. Ruff `E9,F63,F7,F82,F401` passed for all eleven. No production gate,
migration, deployment or execution authority is introduced by this checkpoint.
Registration-time artifact consistency is implemented; permanent qualification
evidence retention/GC references remain a later integration requirement.
