# DAG Isolation Registration Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement approved tasks one at a time. Root authorized only this plan, one new pure domain module and its new tests. Root owns shared-interface approval, integration review and commits. Do not spawn, stage or commit. Proposed storage and composition changes below require a separate root approval.

**Goal:** Bind a DAG isolation catalog reference to an exact trusted owner/workspace/target and a bounded canonical observation of the physical directory resource, rejecting alias, overlap and uncomparable-resource assumptions before future concurrent writer admission.

**Architecture:** Keep the existing platform catalog, registered Workflow target and original Workflow transaction as their respective authorities. Introduce immutable internal resource facts without an execution-grant API. Trusted composition may eventually persist observations through a separately inspected same-platform additive migration. Current directory/native/remote execution remains unsupported for live DAG writer isolation because no reviewed implementation pins and confines the physical write boundary through dispatch and recovery.

**Tech Stack:** Existing Python 3.10+, frozen slotted dataclasses, original `CatalogRef`/Workflow validators/canonical JSON, SQLite platform database, original full-platform backup and pytest. No dependency, HTTP registration, graph-provided path, second scheduler or second lease authority.

## Global Constraints

- Work only in the existing isolated `codex/agent-workbench-prompt-queue` branch. Preserve unrelated edits and protected main.
- All produced documents and code use UTF-8 without a BOM.
- Before root approves shared seams, write only the three authorized new files in the file map. In particular, do not edit the frozen D2b files, existing `workflow_dag_records.py`, `fleet_core/workflow/dag.py`, schema, config or composition.
- D2c1 records facts; construction, parsing, a digest, a stat result and successful registration authenticate nobody and grant no execution permission.
- `CatalogRef.revision` is an exact positive integer. The existing workspace catalog SHA and native policy SHA are different identities; never coerce either hash into a revision or treat it as physical proof.
- Every observation binds the exact owner, workspace, isolation reference/revision, isolation mode, backend, registered target key, adapter reference/revision, policy reference/revision, current workspace catalog digest and frozen target digest.
- Canonical resource identity excludes owner/workspace/catalog aliases so a new logical name or revision cannot make the same physical root distinct. Host/namespace identities must come from trusted deployment authority, not an HTTP field, graph DTO, node capability bit or process display name.
- Missing physical evidence, unsupported platforms, missing trusted namespace binding, uncertain mount topology and a path-only backend remain unsupported. Two different machines or namespaces do not prove different storage; they may share a filesystem.
- The initial pure facts support POSIX directory observations only. Windows, remote authenticated observations and shared/network filesystem qualification require their own reviewed physical identity implementations.
- Canonical roots and complete ancestor object lineages are private internal facts. Do not return paths, inodes, SQL, conflicting owners or registry contents in public error text.
- Root aliases, physical ancestor overlap, same-path identity changes, uncomparable namespaces and incomplete lineages fail closed in the future concurrent-root check. Distinct observed roots alone do not establish process confinement, hardlink independence, Git common-directory independence or live isolation.
- Do not write DAG readiness, edges, root budgets, reservations, writer leases, dispatches, outbox commands, acceptance or delivery in this slice.
- Preserve global overlapping lock order S→T→platform. Physical probes and network calls occur outside a platform writer. A platform transaction may compare frozen trusted facts but must never enter S/T or probe a remote machine while holding its writer lock.
- No live isolated-writer support is enabled by this plan. All registration/migration wiring remains default-off until separately approved and implemented.

## 1. Verified Baseline

| Existing source | Verified fact | Consequence |
|---|---|---|
| `fleet_core/workflow/dag.py` | D1 declares `read_only`, `isolated_writer(workspace_ref)` and `serial_writer(writer_ref)`. It rejects incomparable isolated writers using the same logical workspace ID. | A declaration is not registration or physical authorization. Different IDs may still alias. |
| `hub/infrastructure/platform_db_catalog.py` | Workspace upsert uses a SHA CAS but permits the same owner/workspace ID to change `root_path`, backend and default node. There is no integer immutable root revision. | Reuse the original workspace row/digest as a required binding, not as proof of a stable physical resource. HTTP workspace creation must not mint isolation authority. |
| `hub/application/settings_service.py` | The operator-facing workspace API accepts absolute root paths. | Do not introduce a path field on the DAG or isolation HTTP surface. |
| `hub/composition/native_registration.py` | Trusted manifest resolution binds enabled workspace, local conversation, model/config, adapter `native@1`, policy and target. `RegisteredRunTarget` has no physical resource reference. | Reuse its exact frozen target identity; require a separate trusted resource observation and do not infer isolation from a native target. |
| `hub/application/native_target_registry.py` | Registry freezes owner-scoped `(machine, project)` policy and installation freshness. Its contract explicitly never exposes runner paths or grants execution. | It cannot supply the missing local or remote physical identity. Native policy SHA is not `CatalogRef.revision`. |
| `tools/runner_config.py`, `tools/worktree.py` | Runner-local operator config owns actual project paths. Task worktrees and trusted Git-directory tracking are local to that runner. | Hub host/project allowlists do not prove physical identity. Do not parse runner paths from observations or reuse Task cleanup/creation as DAG registration. |
| `tools/supervisor/queue_evidence.py` | A native continuation fingerprint includes project/worktree path and device/inode for its exact session/attempt/account. | Session-scoped continuation evidence is not a global DAG namespace/resource registration and does not close a later path race. |
| `hub/infrastructure/workflow_setup.py` | Create-only local setup resolves an existing root path and compares it on replay. | Canonical path text alone does not pin directory identity through execution. |
| `fleet_core/backends/directory.py`, `sandbox.py` | Directory construction resolves a path and creates it; path access uses later resolution. Sandbox uses a configured launcher. Neither constructor provides a reviewed durable root-handle/namespace confinement contract. | Do not instantiate these backends during read-only registration. Do not mark their writer isolation supported from constructor success or distinct roots. |
| `hub/infrastructure/workflow_dag_schema.py` | D2a declarations are exact; the live writer index is scoped to logical `(owner, workspace, writer_ref_id)`, excluding revision. D2b/routing reader marker is 18. | Keep D2a SQL frozen. Future admission needs global physical conflict closure across aliases, owners and workspaces, in addition to the existing same-ref revision lock. |
| `hub/infrastructure/platform_backup.py` | Original backup/restore owns the database plus artifact tree and validates optional schema and workflow closure. | New persisted registrations need their own inspected additive migration and the same backup/restore release, never an unvalidated side database. |

## 2. File Map and Ownership

| Status | File | Responsibility |
|---|---|---|
| Authorized new | `hub/domain/workflow_isolation.py` | Exact immutable directory object/resource facts, exact registered-target binding, canonical bytes/digests and conservative root comparison. No I/O, parser from HTTP, permit, backend or repository mutation. |
| Authorized new | `tests/test_workflow_isolation.py` | RED/GREEN for malformed values, immutable closure, exact binding, stable digests, same-root aliases, ancestors, replacement, unknown namespaces and collection bounds. |
| Authorized new | `docs/superpowers/plans/2026-12-03-dag-isolation-registry.md` | This baseline, interface proposal, explicit support boundary and verification record. |
| Proposed new; approval required | `hub/infrastructure/workflow_isolation_registry.py` | Trusted fixed target/resource observation loading and immutable exact-reference registration lookup. No dynamic import, plugin, self-registration or executable grant. |
| Proposed new; approval required | `hub/infrastructure/workflow_isolation_schema.py` | Independent exact optional schema inspector and explicit additive prebackup migration. No edits to D2a DDL. |
| Proposed shared seam; no current edit | `hub/composition/native_registration.py`, `hub/composition/workflow_registration.py` | Derive the original trusted target binding from existing registered targets. Any new manifest accepts opaque registered references only; paths remain with existing deployment authority. |
| Proposed shared seam; no current edit | `hub/composition/workflows.py`, `hub/config.py` | Inject the fixed trusted registry when separately enabled; absence remains unsupported. Reuse the existing Workflow bootstrap and introduce no new bootstrap authority. |
| Proposed shared seam; no current edit | `hub/infrastructure/workflow_schema.py`, `hub/infrastructure/workflow_dag_schema.py`, `hub/infrastructure/workflow_routing_schema.py` | Recognize a new minimum-reader marker only with the exact new optional declarations installed. Preserve all existing v1/D2a SQL and disabled initialization behavior. |
| Proposed shared seam; no current edit | `hub/infrastructure/platform_backup.py` | Validate all immutable registration rows, digests, target/workspace binding and exact optional schema during offline backup/restore. Never re-probe historical paths during restore. |
| Proposed tests; not created in this slice | `tests/test_workflow_isolation_schema.py`, `tests/test_workflow_isolation_registry.py` | Real SQLite migration/rollback, old-reader rejection, replay conflicts, changed workspace/target, global aliases, backup closure and default-off tests. |
| Root-owned documentation seam | Existing DAG plan and `docs/development/agent-workbench/{README,subsystems,delivery,references}.md` | Add the new plan to existing authority/navigation and accurately record implementation/support status. Do not edit concurrently in this slice. |

The proposed migration/config/composition rows are a review proposal, not an authorization to change existing files. D2c1 deliberately has no modification to original admission or execution APIs.

## 3. Pure Domain Contract

```python
DirectoryObjectIdentity(device, inode)

DirectoryResourceIdentity(host_ref, namespace_ref, canonical_root, lineage)

IsolationTargetBinding(owner_id, workspace_id, isolation_ref, mode, backend,
    target_key, adapter_ref, policy_ref, workspace_catalog_digest, target_digest)

IsolationRegistration(binding, resource)

compare_directory_resources(left, right) -> str
require_distinct_directory_roots(resources) -> None
```

- All dataclasses are frozen/slotted and validate exact types at construction. Public comparison, registration construction and snapshot/digest/resource-key boundaries revalidate the complete nested values, so a frozen object forged with `object.__new__`/`object.__setattr__` cannot rely on `True == 1`, missing constructor checks or a malformed lineage. Nested values are exact dataclasses and tuples; lists, mappings, subclasses, bool-as-int, floats, negative/overflow counters and invalid Unicode reject. These structural checks do not authenticate the producer.
- `DirectoryObjectIdentity` uses bounded exact nonnegative device and positive inode numbers. Values outside the safe integer bound are unsupported rather than rounded/coerced.
- `DirectoryResourceIdentity` carries one trusted host reference, one trusted physical namespace reference, an already-canonical absolute POSIX root and a complete ordered tuple of directory-object observations from `/` through that root. Root `/` is not a qualifying worktree resource. The root has at most 64 components and 4096 UTF-8 bytes; a component cannot be empty, `.`, `..` or contain control characters. The tuple has exactly component-count + 1 members; duplicate physical objects in one lineage reject as unsupported topology.
- Canonical text is validated without silently normalizing. Filesystem normalization/case-folding is not implemented by pure code. A future trusted probe must open and verify the canonical component walk and retain the needed actual handle/namespace binding; `Path.resolve()` alone cannot supply that claim.
- `resource_key` hashes only the trusted host/namespace and root object identity. It excludes canonical path, logical owner/workspace, target and catalog reference/revision, so same-root aliases cannot acquire distinct physical keys by renaming or revision bumps.
- `snapshot`/`digest` preserve the entire canonical root and lineage. Changing an ancestor, path spelling, trusted namespace, target, policy, backend, owner/workspace or revision changes the registration snapshot/digest.
- `IsolationTargetBinding` accepts only modes `isolated_writer`/`serial_writer` and current backend `directory`; adapter, policy and isolation values use original exact `CatalogRef` IDs and positive integer revisions. There is no caller-provided `supported` or `authorized` field.
- `compare_directory_resources` returns `same_root` when the scoped root object matches, `overlap` when either root appears in the other's lineage or canonical roots are equal/nested, `separate_roots` only for non-overlapping roots in the same trusted host/namespace, and `uncomparable` across host/namespace or when a shared canonical ancestor has inconsistent physical identity. The same path with different objects is treated as overlap/replacement, never separate. Different inode values do not prove separate roots when lexical containment still exists. Merely sharing a physical parent is normal and does not make sibling roots overlap.
- `require_distinct_directory_roots` examines at most 32 already-validated resources and raises a bounded reason for same-root aliases, overlap or uncomparable resources. A successful result means only that these observed root facts do not conflict. It does not authorize admission or prove live write isolation, disjoint hardlinks, mount independence or Git metadata isolation.
- These APIs accept internal already-trusted facts. No JSON registration parser, public DTO serializer, path resolver, callable verifier, I/O probe, lease, clock, capability registry or `execute` method is added.

## 4. Proposed Trusted Registration and Storage Seam

### 4.1 Trusted source and exact identity

The original Workflow composition resolves an actual current `RegisteredRunTarget`/fixed coding target and original enabled workspace row. An internal fixed adapter constructs `IsolationTargetBinding` from those resolved sources; the binding cannot come from graph/HTTP JSON. The workspace SHA binds current `backend`, `root_path`, node and enabled catalog state. The target SHA binds its original immutable config snapshot and exact adapter/policy/target/conversation identity. Existing catalog/target readers remain the source of those facts.

Physical observation is a separate trusted local implementation. It must prove the trusted deployment host/namespace, root and complete physical ancestor walk without creating directories. A remote machine/project policy, claimed capability, path, stat pair or session continuation hash is insufficient. The initial reviewed executable registry stays empty. Recording an observation never changes that support state.

Future registry lookup is an internal exact operation:

```python
WorkflowIsolationRegistry.resolve(connection, *, binding)
    -> IsolationRegistration | None
```

Lookup matches every binding field and the current trusted composition snapshot, original enabled workspace SHA and target SHA; it never picks the newest revision on behalf of a graph. Missing/changed registration yields unsupported. A new catalog revision cannot erase the old physical identity or release a future live writer. Alias/overlap checks are global across retained current/live resources, not scoped only to the requesting owner/workspace. Public errors expose no conflicting principal or path.

### 4.2 Additive schema proposal

Use independent `workflow_isolation_schema_meta` and `workflow_isolation_registrations` tables. Avoid names containing `workflow_dag` because the D2a inspector deliberately rejects unknown declarations in that namespace. Registration rows are immutable and keyed by exact `(owner_id, workspace_id, isolation_ref_id, isolation_ref_revision)`; store mode/backend/target, exact adapter/policy references, workspace SHA, target SHA, canonical resource snapshot, resource SHA, root physical key and canonical complete registration snapshot/digest. Add a foreign key to the original owner/workspace row. Exact replay returns the original row; a changed value under the same identity conflicts. Do not silently upsert/rebind a physical resource or keep a mutable `supported` flag.

There is no separate current-head table: trusted composition selects the exact currently allowed references, while historical immutable rows remain inspectable for backup and future live-resource reconciliation. Removed configuration cannot gain authority from a retained row. The storage format preserves unknown/unsupported as absence of executable support; it does not persist an optimistic grant.

Reserve reader version 19 for review because existing routing uses 18; root must assign/approve the actual marker before implementation. New and old optional schema inspectors must agree on the marker and exact installation closure. Unknown columns, indexes, triggers, malformed types/digests, partial installation and unknown versions reject. Do not rewrite D2a table definitions or existing data.

### 4.3 Migration and backup closure

Migration is explicit/default-off. Under the existing artifact snapshot barrier and an original platform `BEGIN IMMEDIATE`, inspect the complete source schema and optional installed variants, take and verify the original whole-platform database/artifact prebackup, then create only the additive declarations and advance the original minimum-reader marker. Inspect the result before commit; any error rolls back all declarations/markers. No schema repair, replacement table, path creation or runtime registration occurs during migration. No new S/T lock or remote physical probe may occur under the platform writer.

Original platform backup/restore gains the same release's optional schema/row validation. A valid row must re-encode to identical canonical bytes, validate all exact nested values, and match its recorded digests/key and original owner/workspace relationship. Offline validation must not require paths to exist on the restoring machine and must never reinterpret a historical observation as a current physical authorization. Restoring bytes does not reactivate removed composition registrations. Corrupt registry rows or unknown optional schema fail the complete backup/restore before publishing a usable destination.

## 5. TOCTOU and Execution Boundary

Observation followed by SQLite commit followed by a later `SandboxBackend(Path(...))` construction does not pin the same directory. A rename/symlink replacement, mount namespace change, inode reuse, shared hardlink or shared Git metadata can invalidate a path-only separation claim. A second stat immediately before dispatch narrows a race but does not close it.

A future executable isolated-writer implementation must reuse a concrete reviewed backend that keeps the actual root/namespace authority from observation through execution, confines all writes and auxiliary Git/sandbox directories, checks exact trusted target identity, and retains resource occupancy until authoritative stop/recovery evidence. Serial writer protection must use the original platform transaction and reconcile aliases across owners/workspaces; an in-memory `ResourceLease` or the current scoped logical writer index is insufficient. These are D2d/D2e prerequisites, not claimed implementations in D2c1.

Until that implementation and evidence are accepted, current local native, Task worktree and remote registrations remain unsupported for live DAG writers. `read_only` also relies on original target authorization and any required real backend restrictions; this plan does not upgrade its declaration into enforcement.

## 6. Staged Tasks and Verification

- [x] **D2c1.1 Inspect authority.** Verify existing workspace/target policy, actual runner path ownership, native evidence scope, original migration/backup and D2a physical-lock gap. Record concrete sources above without probing user workspaces or credentials.
- [x] **D2c1.2 Write plan and proposal.** Create this independent plan; send root the file map, pure signatures, exact binding fields, no-execution support boundary and proposed additive migration marker. Shared seams remain unmodified pending approval.
- [x] **D2c1.3 RED exact pure values.** New tests fail on the missing new module. Cover strict scalar/nested types, bounded canonical POSIX lineages, exact `CatalogRef`, all binding fields, immutable closure, root-key alias stability and private bounded errors.
- [x] **D2c1.4 GREEN pure comparison.** Implement only the new pure domain file. Cover aliases at different canonical paths, nested roots, mount-style alias lineages, root replacement, same spelling/different namespace, separate roots and 32-resource bound. A separate root result is explicitly not an executable permit.
- [x] **D2c1.5 Verify slice.** Run fresh targeted pytest, full Ruff for the two new Python files, Python 3.10 AST parsing, UTF-8/no-BOM, relative documentation links and `git diff --check`. Record exact output and owned-file hashes for root. Do not rerun root's full D2b matrix or alter its frozen manifest.
- [x] **D2c1.6 Root review.** Root independently reviews pure semantics and the storage/composition proposal. Only a subsequent explicit root authorization permits shared files, migration or persistence implementation.
- [ ] **D2c2 Independent storage release.** After approval, implement exact migration/inspection, trusted composition lookup and original backup closure with real SQLite/default-off/replay/conflict tests. Preserve no-execution scope; separately review any physically enforced backend before admitting a writer.

Verification commands for the authorized pure slice:

```bash
python3 -m pytest -q tests/test_workflow_isolation.py
ruff check hub/domain/workflow_isolation.py tests/test_workflow_isolation.py
git diff --check
```

Python 3.10 AST, encoding/link validation and owned-file hashes are recorded when the exact files exist. Test fixtures provide synthetic trusted observations; their success is not live filesystem, OS confinement, remote node or production isolation evidence.

## 7. Related Authority and Recording

- Parent design: [DAG implementation plan](2026-12-02-workflow-dag.md), especially D2c/D2d boundaries and the D2b implementation record.
- Product specification: [Agent 工作台入口](../../development/agent-workbench/README.md), [总体架构](../../development/agent-workbench/architecture.md) and [子系统规格](../../development/agent-workbench/subsystems.md).
- Delivery/source recording: [交付登记表](../../development/agent-workbench/delivery.md) and [源码证据](../../development/agent-workbench/references.md).
- Existing platform: [Workflow platform](../../platform/workflow-platform/README.md).

The root-owned authority documents receive navigation and verified status after review. No Obsidian note is created or changed by this isolated implementation slice.

## 8. D2c1 Pure Slice Implementation Record — 2026-12-03

Only the three authorized new files were written. The pure module reuses original Workflow ID/integer/reference validation and canonical JSON, and introduces no filesystem, clock, network, schema or execution dependency. Two RED observations were run: collection failed on the missing `hub.domain.workflow_isolation` module, then the expanded tests failed on the missing resource `snapshot` property. The completed targeted suite reports **39 passed**. Full Ruff for both new Python files reports **All checks passed**. Both Python files parse with `ast.parse(..., feature_version=(3, 10))`; all three files decode as strict UTF-8 without a BOM; all seven relative documentation links resolve; `git diff --check` exits zero.

The tests exercise exact scalar/subclass rejection, complete immutable lineage, canonical UTF-8 snapshots, binding digest sensitivity, physical-key stability across logical aliases, lexical and physical overlap, changed shared ancestors, cross-host/namespace uncertainty, final-pair checking at the exact 32-resource bound, and the absence of public execution/grant fields. Root requested a subsequent boundary audit: eight new cases first produced **8 failed, 39 passed**, including accepted forged nested catalog revisions, accepted malformed resources and a raw `AttributeError` from a forged dictionary leaf. Revalidation was then added at registration construction and public comparison/key/snapshot boundaries; the targeted suite now reports **47 passed**. They use synthetic internal observations and provide no live backend or filesystem isolation evidence.

Storage/composition/backup changes and reader-marker assignment remain a proposal under root review. No registration repository, migration, default-on gate, physical probe, live isolated backend, DAG admission, root budget, edge pin, lease or dispatch was implemented. The pure slice does not change D2b status or release scope.

### Cross-review missing-slot repair / 2026-12-03

Root authorized a second worker to repair only this new domain module, its new tests and this plan after read-only cross-review reproduced five missing frozen-slot failures. Before repair the full targeted suite was **5 failed, 47 passed in 3.07s**: a missing resource host at resource-key access, missing canonical root during comparison, missing registration binding at snapshot access, missing nested CatalogRef.id and missing leaf inode all leaked raw AttributeError. Frozen construction alone was not a complete consumption boundary.

The repair adds a bounded required-field read at each exact nested value validator, validates directory leaves before reading them, and validates the complete resource before resource-key fields are evaluated. Missing fields now raise only WorkflowValidationError("invalid_isolation"). Physical identity/key scope, alias/overlap/uncomparable semantics, canonical bytes and the absence of execution authority are unchanged. No schema, registry, shared inspector or runtime file was edited.

Fresh targeted GREEN: **52 passed in 0.24s**. Full D1 compatibility and D3a projection/resolver with the isolation suite: **467 passed, 30 subtests passed in 13.71s**, followed by full Ruff **All checks passed**:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_isolation.py tests/test_workflow_dag.py tests/test_workflow_contract.py tests/test_workflow_identity.py tests/test_workflow_state.py tests/test_workflow_repository.py tests/test_workflow_input_resolver.py tests/test_workflow_protocol_boundary.py tests/test_collaboration_workbench.py tests/test_workflow_dag_projection.py tests/test_workflow_dag_resolver.py -q -p no:cacheprovider --tb=short
ruff check hub/domain/workflow_isolation.py tests/test_workflow_isolation.py
```

The cross-review repair is a pure data-error normalization change. Synthetic observations still provide no actual filesystem confinement, persisted authority, backend qualification or production writer permit. Root receives the three-file replacement SHA256 manifest after Python 3.10 AST, UTF-8/no-BOM, relative-link and exact-file whitespace validation.

Root independently reviewed the repaired pure boundaries and reran the complete D1.4 compatibility command plus D3a projection/resolver and isolation: **467 passed, 30 subtests passed in 15.77s**, zero skips/failures. Full Ruff for the two Python files also passed. Missing frozen fields now normalize to the same bounded `invalid_isolation` code without changing the comparison/resource-key semantics. Root accepts this pure slice for a separate checkpoint; the storage proposal below remains unimplemented.

## 9. D2c2 Storage Contract — Reader 19 Implementation Approved

Root accepted reader 19 and formally approved this exact storage slice on 2026-12-03. This section supersedes the tentative marker assignment in §4.2. D2c2 is a persisted observation registry only; physical observations remain separate from live execution authority.

**Approved exclusive file map:** create only `hub/infrastructure/workflow_isolation_schema.py`, `hub/infrastructure/workflow_isolation_registry.py`, `tests/test_workflow_isolation_schema.py` and `tests/test_workflow_isolation_registry.py`; edit only original `workflow_schema.py`, `workflow_dag_schema.py` and `workflow_routing_schema.py` for exact successor/closure without changing their reader-17/18 DDL, `platform_backup.py` for the optional snapshot validator, `workflow_repository.py` for one `migrate_workflow_isolation` entry point, and this plan. Root owns staging and commits. D2b DAG repository, D2d1 facts/readers, all S/T/Q/N execution paths, public routes/callers, automatic registration and production activation are outside this authorization. Follow §9.6 throughout. Run real RED before implementation, then real SQLite/restore/compatibility/history/forged/corruption/limits/concurrency and migration-phase fault tests. Root independently reviews the exact manifest and fresh verification before integration.

### 9.1 New files and exact API

| File | Proposed contents |
|---|---|
| `hub/infrastructure/workflow_isolation_schema.py` | `READER_VERSION=19`, exact `DDL`/`INDEXES`, bounded `WorkflowIsolationSchemaError`, `inspect_optional_schema(connection, *, _catalog=None) -> bool`, `validate_snapshot(connection) -> bool`, private `_execute(connection, sql, parameters=())`, and `migrate(repository, *, enabled=False, artifact_root=None, backup_root=None) -> bool`. Inspection never installs or probes paths. |
| `hub/infrastructure/workflow_isolation_registry.py` | `WorkflowIsolationRegistry(repository, *, registration_enabled=False)` with exact-bool gate; `register(registration: IsolationRegistration) -> IsolationRegistration` owns the original platform writer, `resolve(connection, *, binding: IsolationTargetBinding) -> IsolationRegistration | None` reads an exact trusted target binding, and `resolve_distinct(connection, *, bindings: tuple[IsolationTargetBinding, ...]) -> tuple[IsolationRegistration, ...]` resolves 1–32 exact selected bindings and applies the existing conservative root comparison. No route, JSON capability parser, backend, import callback, physical probe or permit. |
| `tests/test_workflow_isolation_schema.py` | Reader-18 predecessor, additive atomic migration, whole-platform prebackup, exact installed declaration/marker inspection, old-reader refusal, disabled gate, retry/no-op, corruption and fault-injection tests. |
| `tests/test_workflow_isolation_registry.py` | Real SQLite scoped exact registration/replay/conflict; current workspace SHA binding; changed/missing target binding; 32-reference bound; aliases/overlap/uncomparable roots; canonical resource/registration closure; historical-row backup/restore without live paths. |

`register` is an internal trusted-composition method and persists observations only. The default false gate rejects writes with `workflow_isolation_registration_disabled`; it never initializes or migrates schema. `resolve` validates the complete binding before equality and queries every exact stored identity field. It also reads the original enabled workspace row and compares the original `catalog_digest`; a changed/disabled workspace returns no current registration. The expected target digest must be supplied by the original trusted target registration at the call site, never recomputed from request JSON. The original in-memory target authority stays with composition; persisted rows cannot manufacture a new target.

Exact replay under the same `(owner, workspace, isolation id, isolation revision)` requires identical canonical registration bytes/digest and all indexed columns; otherwise it raises `workflow_isolation_registration_conflict`. No update, delete, newest-revision fallback or mutable current-head row exists. Historical revisions and logical aliases may coexist as immutable facts: a nonunique physical-key index preserves their common identity. `resolve_distinct` rejects selected alias/overlap/uncomparable roots even if their owners/workspaces/revisions differ; it never interprets separate observed roots as a write permit. The eventual global live-writer occupancy check remains D2d, under the original platform transaction and the real backend boundary.

### 9.2 Exact proposed SQLite declarations

These are the literal proposed declarations. Any implementation changing them must update this proposal before review. Text byte limits and domain validators are both enforced when reading rows; SQLite length checks alone do not replace Unicode/type validation.

```sql
CREATE TABLE workflow_isolation_schema_meta (
    singleton INTEGER NOT NULL PRIMARY KEY
        CHECK(typeof(singleton)='integer' AND singleton=1),
    schema_version INTEGER NOT NULL
        CHECK(typeof(schema_version)='integer' AND schema_version=1),
    minimum_reader_version INTEGER NOT NULL
        CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version=19)
);

CREATE TABLE workflow_isolation_registrations (
    owner_id TEXT NOT NULL
        CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND 128),
    workspace_id TEXT NOT NULL
        CHECK(typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND 128),
    isolation_ref_id TEXT NOT NULL
        CHECK(typeof(isolation_ref_id)='text' AND length(CAST(isolation_ref_id AS BLOB)) BETWEEN 1 AND 128),
    isolation_ref_revision INTEGER NOT NULL
        CHECK(typeof(isolation_ref_revision)='integer' AND isolation_ref_revision BETWEEN 1 AND 9007199254740991),
    mode TEXT NOT NULL
        CHECK(typeof(mode)='text' AND mode IN ('isolated_writer','serial_writer')),
    backend TEXT NOT NULL
        CHECK(typeof(backend)='text' AND backend='directory'),
    target_key TEXT NOT NULL
        CHECK(typeof(target_key)='text' AND length(CAST(target_key AS BLOB)) BETWEEN 1 AND 128),
    adapter_ref_id TEXT NOT NULL
        CHECK(typeof(adapter_ref_id)='text' AND length(CAST(adapter_ref_id AS BLOB)) BETWEEN 1 AND 128),
    adapter_ref_revision INTEGER NOT NULL
        CHECK(typeof(adapter_ref_revision)='integer' AND adapter_ref_revision BETWEEN 1 AND 9007199254740991),
    policy_ref_id TEXT NOT NULL
        CHECK(typeof(policy_ref_id)='text' AND length(CAST(policy_ref_id AS BLOB)) BETWEEN 1 AND 128),
    policy_ref_revision INTEGER NOT NULL
        CHECK(typeof(policy_ref_revision)='integer' AND policy_ref_revision BETWEEN 1 AND 9007199254740991),
    workspace_catalog_digest TEXT NOT NULL
        CHECK(typeof(workspace_catalog_digest)='text' AND length(workspace_catalog_digest)=64
            AND workspace_catalog_digest NOT GLOB '*[^0-9a-f]*'),
    target_digest TEXT NOT NULL
        CHECK(typeof(target_digest)='text' AND length(target_digest)=64
            AND target_digest NOT GLOB '*[^0-9a-f]*'),
    resource_key TEXT NOT NULL
        CHECK(typeof(resource_key)='text' AND length(resource_key)=64
            AND resource_key NOT GLOB '*[^0-9a-f]*'),
    resource_snapshot BLOB NOT NULL
        CHECK(typeof(resource_snapshot)='blob' AND length(resource_snapshot) BETWEEN 1 AND 16384),
    resource_digest TEXT NOT NULL
        CHECK(typeof(resource_digest)='text' AND length(resource_digest)=64
            AND resource_digest NOT GLOB '*[^0-9a-f]*'),
    registration_snapshot BLOB NOT NULL
        CHECK(typeof(registration_snapshot)='blob' AND length(registration_snapshot) BETWEEN 1 AND 32768),
    registration_digest TEXT NOT NULL
        CHECK(typeof(registration_digest)='text' AND length(registration_digest)=64
            AND registration_digest NOT GLOB '*[^0-9a-f]*'),
    PRIMARY KEY(owner_id,workspace_id,isolation_ref_id,isolation_ref_revision),
    FOREIGN KEY(owner_id,workspace_id) REFERENCES workspaces(owner_id,workspace_id)
);

CREATE INDEX workflow_isolation_resource
    ON workflow_isolation_registrations(resource_key,owner_id,workspace_id,isolation_ref_id,isolation_ref_revision);
```

The 16 KiB physical snapshot and 32 KiB registration snapshot limits cover the pure maximum of a 4096-byte root plus 65 exact directory identities and the bounded binding fields. They remain below the original 64 KiB canonical encoder bound. The row stores no timestamp, path-only grant, supported flag or executable implementation name. JSON stored inside the two private BLOB snapshots is an exact internal canonical representation, not an accepted public registration schema. Unknown fields, duplicate JSON keys, wrong scalar types, noncanonical bytes and trailing input must reject before producing pure values.

The exact optional inventory is two tables, one explicit index and their SQLite autoindexes. Inspection rejects unknown table/view/index/trigger names or objects whose `tbl_name` falls in `workflow_isolation`, and compares all explicit declarations using the existing literal-preserving normalization pattern. `PRAGMA table_xinfo`/index/FK inspection must not accept hidden/generated/extra columns or weaker constraints. The meta table must have one exact `(1,1,19)` row. No mutability-prevention trigger is proposed: immutability is the repository append-only API contract, while offline validators detect row/snapshot inconsistency. This is not a tamperproof database or signed physical attestation.

### 9.3 All existing inspector closure at marker 19

| Original inspector | Required reader-19 behavior; existing validation retained |
|---|---|
| `workflow_schema.inspect_schema` | Set the original code reader ceiling to 19. Read one fresh `SchemaCatalog` per call and keep the early future-reader rejection. Call the new optional inspector with the same call-local catalog. Marker 19 requires complete D2a, routing and isolation schema; installed isolation objects with any lower marker reject. Marker 18 with no isolation objects keeps its old behavior. No module/connection/global cache. |
| `workflow_dag_schema.inspect_optional_schema` | Preserve exact original `DDL`, `INDEXES`, step declaration/index checks, D2a meta `(1,1,1)`, and its `READER_VERSION=17` migration semantics. Extend only the allowed original marker set to `{17,18,19}`; markers 18 and 19 require the routing inspector. Marker 19 therefore reaches the new leaf isolation check through routing. Unknown 20+, unknown objects and incomplete closure reject. |
| `workflow_routing_schema.inspect_optional_schema` | Keep `META_DDL`, `INDEXES`, `_VERSION_COLUMN`, own meta `(1,1,18)` and routing migration `17→18` byte-for-byte unchanged. Accept original main marker 18 or 19; 19 additionally requires a true result from the new optional isolation inspector with the same catalog. Absence of routing at marker 19 still rejects. |
| `capability_schema.inspect_capability_schema` | Existing lower-bound reader check already accepts 19. No DDL, marker, namespace or existing column semantics need widening. Test direct calls with/without optional capability schema at 18 and 19; original unsupported schema versions still reject. |
| `engine_health_schema.inspect_optional_schema` | Its independent own meta remains `(1,1,1,sequence)`; original explicit DDL/index checks stay exact. Existing health/capability authority relationship remains checked by original Workflow inspection. No own reader marker change. |
| `integration_identity_schema.inspect_integration_schema` | Existing original-reader lower bound accepts 19. Preserve exact table/column/index checks, own `(1,1,1)`, and default-off discovery. No DDL change. |
| `workflow_external_schema.inspect_external_schema` | Existing original-reader lower bound accepts 19. Preserve every own schema version 1–4 and corresponding request column/version checks. No DDL change. |
| `workflow_summary_schema.inspect_summary_schema` | Existing original-reader lower bounds accept 19. Preserve own normal/generated meta and exact existing table/column checks. No DDL change. |

The new `inspect_optional_schema` is a leaf: it validates its exact inventory, own metadata and original main marker without calling original Workflow/DAG/routing inspectors, preventing the `Workflow→DAG→routing→isolation→Workflow` recursion. Original aggregate inspection supplies the full predecessor closure. Direct DAG inspection at 19 supplies routing and isolation closure; direct routing inspection supplies isolation closure. Independent old optional inspectors retain their original narrower responsibilities, and do not become aggregate migration authorities.

No installed isolation objects plus marker <19 returns false from the leaf; no objects plus marker 19 raises `incomplete_workflow_isolation_schema`. Objects plus marker !=19 raises `invalid_workflow_isolation_reader`; partial/unknown declarations raise a bounded schema error. Marker 20 is never accepted by broad `>=19` logic. A reader-18 binary rejects a marker-19 database before initialization, dispatch or DDL; restoring a verified pre-isolation backup is the supported downgrade.

### 9.4 Reader-18 predecessor, explicit migration and backup

`migrate(..., enabled=False)` validates installed state even while disabled, performs no DDL and returns false on a valid absent/present schema. Non-bool gates reject. Enabled installation requires an existing original platform database with the complete reader-18 D2a+routing state, no isolation objects, valid original row/reference closure and no unknown declarations. Reader 1–17 must first complete the existing approved migrations; this migration never skips the 18 predecessor. An already valid 19 installation returns false after inspection, independently of runtime gate values.

For a new install: take the original artifact snapshot barrier, open the original platform database read/write with foreign keys enabled, acquire its original `BEGIN IMMEDIATE`, and re-inspect the 18 predecessor before backup. Additive DDL needs no foreign-key disable/rebuild. Call the original `PlatformBackupService()._create_backup_under_barrier(...)` and verify its complete database/artifact output before any new DDL. This records the exact pre-19 reader-18 bytes, all unrelated tables, artifacts, original identity metadata and retained history. A failed backup leaves no new tables or marker.

Create the two declarations and index, insert exact `(1,1,19)`, then conditionally update original main marker `18→19` and require one affected row. Run complete aggregate inspection and `PRAGMA foreign_key_check` before commit. Roll back all new objects/meta/marker on any fault, including after index creation or marker update. Migration creates an empty observation registry only: no root probe, directory creation, target loading, registration seeding, root budget, edge, lease, dispatch, outbox, S/T acquisition or network call runs inside this transaction.

The new `validate_snapshot` first inspects exact optional declarations, then keyset-pages original registry rowids in batches of 128; it validates every strict bound and original workspace FK, reconstructs all nested pure values, re-encodes exact resource and registration bytes, and compares all digests/key and duplicated indexed columns. Per-row `bytes(...)` coercion must not turn text/integers into acceptable BLOBs; inspect exact stored types before decoding. One malformed historical row fails the complete offline backup/restore before publication.

Historical workspace/target SHAs need not equal today's mutable catalog: validate their canonical recorded binding, while current `resolve` separately requires the current exact catalog/target facts. A historical row remains restorable after a catalog edit or disabled workspace. Offline validation must never need its recorded root to exist, recompute a live stat, call composition, contact a node or reactivate a removed target. Deleted referenced workspaces remain blocked by the original FK; the registry owns no independent principal lifecycle.

Extend original `platform_backup._workflow_contract` with the new optional snapshot validator in the same release, alongside its existing DAG/routing validators and bounded error translation. Existing database/artifact manifest format stays unchanged because the whole original database already contains the additive rows. Test plain/encrypted backup, verified restore, disabled-feature readers, non-existing recorded paths, corrupt historical row/snapshot/digest/key, foreign-key break and unknown optional declarations. A restored registry is historical observation data; a true lookup still needs trusted current composition and no live writer is enabled.

### 9.5 Approval checklist before D2c2 implementation

- [x] Root approves this exact new file/API/DDL map and the narrow existing seams: original aggregate/DAG/routing inspector compatibility plus original backup closure, and the approved migration entry point.
- [x] Root assigns exclusive ownership of the four new files, five narrow existing seams and this plan to this worker until freeze; root owns staging/commits.
- [x] Root explicitly defers the production trusted composition caller. No new HTTP registration path, config default-on flag, live probe, dynamic adapter or executable registry is part of the storage release. The internal register/read/replay APIs and original backup consumer are implemented and verified below; production registration remains disabled.
- [x] RED tests use the real 18 predecessor and original database/artifact backups. Failure hooks cover every install phase and prove all pre-existing rows and D2a/routing SQL remain identical.
- [x] GREEN tests validate reader 17/18 backward compatibility, exact 19 closure from each entry point, old-reader refusal, call-local catalogs, strict forged nested values, canonical replay/conflict, history/offline restore and alias/overlap rejection.
- [x] Root independently reviews fresh evidence and the D2a frozen SQL before authorizing a storage checkpoint. Actual execution remains a separate D2d/D2e/backend review.

### 9.6 Connection and trusted-caller boundary required before implementation

The proposed registry must reject external connections unless they are the original platform main database, in the caller-owned original transaction with foreign keys enabled, no attached databases and no TEMP objects that could shadow authority. Its checks may not alter transaction state, connection properties or lazily initialize TEMP on a clean connection. It owns and closes only its own cursors. Migration owns its original writer and validates the same main-store identity; it does not expose a general participant that can write an arbitrary connection.

Exact dataclass shape, a registration gate or matching digests do not authenticate a caller. A future internal composition must obtain current workspace and target facts from the original trusted registration before selecting a binding; a JSON body cannot provide that authority. Offline history validation remains independent of live composition. Fault tests must separately cover before/after prebackup publication, each DDL/index/meta/reader update, complete postinspection and commit/restore boundaries, while preserving all predecessor bytes.

### 9.7 D2c2 worker implementation and fresh evidence / 2026-12-03

The approved four new files and five original seams are implemented; no additional production seam was edited. Before implementation, the two new test modules produced **two collection errors in 0.09s** because the schema and registry modules did not exist. After implementation the basic new matrix passed 9 tests, and the original DAG/schema/routing/Workflow/plain-backup regression passed **170 tests in 19.58s**. Later expanded verification supersedes those initial counts.

The delivered storage slice contains working internal operations, beyond declarations: `register` opens the original platform writer, checks the exact current workspace catalog, appends one immutable canonical observation and returns an exact replay or bounded conflict; `resolve` validates a trusted complete binding and reads it under the caller's unchanged original transaction; `resolve_distinct` resolves 1–32 selected observations then rejects physical alias, overlap and uncomparable roots. Original backup/restore now consumes and validates every installed row. Tests create real domain snapshots and exercise these operations through real SQLite transactions, including concurrent original writers; no test gives observations execution authority.

There is deliberately **no production registration caller** in this release. This is the separately approved internal observation-storage API needed by the later backend/composition slice. `registration_enabled` is an exact bool, false by default, and normal startup/migration never registers observations. An enabled internal object still does not authenticate its caller or probe/qualify a backend. Future trusted composition must obtain the real current target and workspace facts before choosing its input and must receive separate approval before wiring this API. Consequently the delivered API/backup functionality does not claim a runnable isolation backend, scheduling permission, physical attestation or production writer admission.

Batch resolution performs one original transaction/connection guard and one aggregate schema inspection for the whole call. All input bindings are recursively validated before equality/lookup; private same-call lookups then read each exact current workspace and registration without repeating aggregate inspection. The 32-binding test counts **one fresh `SchemaCatalog` read**, independent of batch size. The next public call takes a new inventory; there is no object, module, connection or cross-call schema cache. Aggregate Workflow/DAG/routing closure remains intact and the new inspector is a leaf, avoiding a recursive inspector cycle.

The focused final worker command passed **167 tests in 8.96s**, including the 106 new storage tests, the 52-case frozen pure contract and root's nine reader-19 compatibility tests:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_isolation_schema.py tests/test_workflow_isolation_registry.py tests/test_workflow_isolation.py tests/test_workflow_dag_isolation_compatibility.py -q -p no:cacheprovider --tb=short
```

Fresh broad verification passed **1073 tests in 44.22s**, zero skips/failures. Log: `/tmp/agent-fleet-d2c2-broad-worker.log`.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_isolation_schema.py tests/test_workflow_isolation_registry.py tests/test_workflow_isolation.py tests/test_workflow_dag_isolation_compatibility.py tests/test_workflow_dag_schema.py tests/test_workflow_dag_migration.py tests/test_workflow_dag_routing.py tests/test_workflow_dag_repository.py tests/test_workflow_dag_execution_facts.py tests/test_workflow_dag_execution_reader.py tests/test_workflow_dag_code_publications.py tests/test_workflow_dag_execution_adapter.py tests/test_workflow_repository.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py tests/test_engine_health_workflow_schema.py tests/test_engine_health_repository.py tests/test_capability_reservations.py tests/test_integration_identity.py tests/test_workflow_summary.py tests/test_workflow_summary_generation.py -q -rs -p no:cacheprovider --tb=short
```

New tests cover exact literal plan SQL, table/index/FK/column closure, future/partial/unknown namespace rejection, 17/18 predecessors and old-reader refusal of 19, every original optional inspector at 18/19, one fresh aggregate inventory per call, strict gates, original connection/transaction/FK/ATTACH/TEMP rejection with unchanged caller state, every target-binding dimension, forged frozen/missing fields, original current workspace changes, canonical BLOB types/limits/duplicate keys/noncanonical bytes and duplicated indexed fields. Faults run after each table/index/meta/reader write, before/after backup publication and verification, at complete postinspection and before/after commit. A failure before commit restores the exact predecessor; a simulated lost response after commit leaves a valid 19 store whose retry is a no-op.

Physical tests cover logical revisions and cross-owner aliases, path/lineage overlap, uncomparable namespaces, missing selected bindings, the 32-reference maximum, and 130 historical rows with sparse/negative rowids across 128-row keyset pages, including corruption on the last page. Historical canonical observations survive disabled/changed current catalogs and absent recorded paths through both plain and encrypted whole-pair restore. Corrupt history prevents a new backup or restore publication even after repairing the outer database SHA; a corrupt restore destination stays absent. None of these paths performs a live recorded-root observation.

Full Ruff passes for the four new Python files. Delta Ruff reports zero diagnostics in all changed ranges of the five original files; existing unrelated findings remain in original `platform_backup.py` (nine) and `workflow_repository.py` (seven). All nine Python files parse under Python 3.10 grammar and are UTF-8 without BOM, final-LF and trailing-whitespace clean. AST comparison confirms original DAG-17/routing-18 DDL, indexes, own reader constants and routing discriminator declarations are unchanged. The only original WorkflowRepository change is its one migration entry point. Root separately owns the already integrated DAG repository/execution reader successor compatibility; this worker did not edit those files. Exact-file diff, document links and the final ten-file SHA256 manifest are supplied to root at freeze; no staging or commit is performed by this worker.

### 9.8 Root integration review / 2026-12-03

Root verified all ten frozen SHA entries and independently inspected the exact original-connection guard, strict declarations/row reconstruction, same-call batch lookup, migration/prebackup ordering and offline restore closure. The same 21-module command above produced **1073 passed in 43.55s**, zero skips/failures, in `/tmp/agent-fleet-d2c2-root-20261203.log`. Root's full Ruff passed for the four new files; full-Ruff diagnostic multisets for all five original files match HEAD exactly (0/0/0/9/7). Nine Python files pass Python-3.10 AST and UTF-8/no-BOM/LF checks. Original DAG/routing DDL, indexes, own reader constants and frozen helper bodies, plus base/control/coordinator Workflow SQL, remain AST-identical.

Root separately reproduced **7 failed, 2 passed** before extending the DAG create/replay/receipt and execution-facts reader to the exact supported marker set `{18,19}`. The nine regression tests cover 1/9/32-node original receipts, creation with explicit gate, unchanged original transactions/topology, no execution rows, incomplete schema and future-marker refusal. They passed **9 tests in 1.44s**; the ten-module DAG/facts/reader compatibility matrix passed **679 tests in 11.94s**. This compatibility repair is `d7be799c`; it does not accept arbitrary future readers or replace aggregate schema validation.

Root accepts this internal observation-storage checkpoint. Migration and registration remain default-off, with no live filesystem observation, production registration caller, executable backend, DAG admission or runtime dispatch. Synthetic physical observations and successful backup/restore are not actual filesystem confinement evidence.
