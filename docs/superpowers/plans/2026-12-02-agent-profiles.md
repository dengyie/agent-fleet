# Native Agent Profiles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task by task. The user has authorized subagent delegation; the parent agent owns integration, reviews each delivery, and controls shared-file changes. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver owner-scoped native launch profiles with CAS, durable operation receipts, and immutable snapshots committed atomically with existing Fleet tasks.

**Architecture:** A profile is a preference over server-registered native targets, never an authorization grant or capability claim. The existing `state/fleet.db` stores profiles, operation receipts, tasks, and frozen snapshots; a provider-account admission fence is acquired before the task writer transaction. A server-side adapter wraps the existing task project policy, while launch revalidates current authorization, registry revision, executable installation, and any exact AGY account binding.

**Tech Stack:** Existing Python/Flask, stdlib dataclasses and SQLite WAL, `SqliteTaskRepository`, `TaskService`, `ProviderAccountService`, pytest. No new database, external dependency, provider engine, worker, or upstream source copy.

## Execution status / 2026-12-02

Backend checkpoint: `a6a9449 feat(profiles): launch native tasks with immutable account-bound snapshots`. The domain/repository, registered target adapter, application service, separate transport/composition, exact account-revision admission/delivery, retention and backup/restore changes are in that commit. Frontend profile page, strict DTOs, operation journal and launch recovery are locally implemented and passed the parent's fresh frontend integration run: 236 passed, 2 subtests, 0 failed in 102.24s (session 6578). This frontend work is checkpointed in `454954b feat(workbench): integrate profile panes inbox and verified recovery`. All new profile gates default off; no real model or production deployment is recorded. The complete production snapshot still lacks verified available space.

The tables below pin the actual implementation contracts rather than the older illustrative W2 file map. Existing tests provide L1/L2 coverage; this update does not invent a fresh W2 suite count. Chronological red-run or exact verification steps stay unchecked when this document has no corresponding captured evidence. Overall status is maintained in the [delivery register](../../development/agent-workbench/delivery.md#交付登记表), with research versus implementation evidence in [references](../../development/agent-workbench/references.md#实现阶段证据与限制2026-12-02).

- [x] Backend: owner-scoped strict profile domain, canonical request digests, CAS and permanent receipt namespace checkpointed.
- [x] Backend: one task DB transaction commits new task/audit, frozen snapshot and launch receipt; callback participation and rollback failure tests present.
- [x] Backend: exact AGY account/revision fence precedes task lock; delivery and node preserve frozen revision without fallback.
- [x] Backend: explicit whole-task-DB prebackup migration, optional reader validation, retention exclusion and release fingerprint/restore tests present.
- [x] Backend: separate default-off profile transport/composition with owner isolation and admin-only account-mode authority.
- [ ] Frontend: parent final combined regression, review and exact-file checkpoint completed.
- [ ] Release: verified complete production snapshot, CI/release acceptance and production gate enablement completed.

## Global Constraints

- This plan refines [Task W2](2026-12-02-agent-workbench.md#task-w2-native-only-agentprofile-and-frozen-task-snapshot); read the [architecture](../../development/agent-workbench/architecture.md) and [subsystem specification](../../development/agent-workbench/subsystems.md) first. The new module `hub/domain/agent_profiles.py` is unrelated to root `agent_profiles.py`, the existing family/adapter registry.
- Work only in the existing feature worktree/branch after checking `git status --short --branch` and `git worktree list --porcelain`. Do not alter unrelated work. All output is UTF-8 without BOM.
- Keep `workbench_profiles_enabled=False` and `workbench_profile_migrations_enabled=False` by default. Both are independent of W1. Off means no profile route, repository construction, table creation, migration, or startup worker.
- Preserve `/api/tasks`, `/api/machines/<machine>/task-targets`, legacy task bridge, task DTO fields, task token semantics, retry/continue/confirm behavior, account selection, and root family registry meanings.
- Never infer installation, resume, model override, account readiness, or permission from a profile. Native launch requires current `installed is True` for an executable family; unknown evidence fails closed on the new surface while old `/api/tasks` admission remains unchanged.
- Non-null launch `model_profile_id`, or a stored non-null profile model reference, returns `profile_model_unsupported` (409) before task creation. The snapshot always states `execution_mode="native_only"`, `model_profile_id=null`.
- Personal AGY account binding is an exact `(owner, machine, account_id, account_revision)` reference. An account change cannot cause provider/account fallback. AGY profiles require an explicit account pair; non-AGY profiles require both account fields to be null. Existing AGY tasks without a bound account retain legacy behavior outside W2.
- Account-mode profile routes remain admin-only. In operator/token mode retain `require_operator`; service authorization runs again per operation. Do not add native/profile/workflow surfaces to `USER_BLUEPRINTS`.
- Registry/public profile DTOs contain registered references and display identifiers only: no filesystem path, command, argv, environment, endpoint, credential, authorization URL, native session token, or transcript content.
- Receipts are durable. Replaying a successful operation returns its original receipt, before mutable launch admission, and never starts another task. Retention must not turn a used token into a new launch.
- No cross-database atomicity claim: only task, profile read/CAS, frozen snapshot, audit, and launch receipt share the task DB transaction. Provider-account admission is fenced in its own database; authorization/observation reads are point-in-time checks.
- Do not commit, deploy, change production gates, execute a real model, or send messages outside this agent team without the parent’s instruction.

## Audit evidence and corrected assumptions

Audit baseline: `141363a` plus the active W1 integration changes on `codex/agent-workbench-prompt-queue`, 2026-12-02. Recheck function names and signatures before changing shared files.

| Real source | Observed behavior | Required W2 consequence |
|---|---|---|
| `hub/application/task_service.py:TaskHostPolicy` | Policy is a machine → project-name whitelist or `hosts.yaml` projection. It has no opaque registration IDs, owner field, or revision. | Add a read-only server adapter; do not describe this as an existing owner-aware registry. |
| `TaskService.targets` | Returns machine/project names, timestamp, and nullable installation hints; not an authorization or registry contract. | Leave it unchanged; expose a distinct owner-scoped W2 registered-target endpoint. |
| `TaskService.create` | Finds a matching task receipt before live admission; only explicit installation absence rejects old tasks. | Preserve that behavior. W2 has stricter fresh executable evidence and its own receipt path. |
| `hub/infrastructure/task_repository.py:create_task` | Owns `_connect()` and `BEGIN IMMEDIATE`; no caller connection is accepted. | Introduce strict transaction participation before enabling launch; calling create then inserting a snapshot is forbidden. |
| `ProviderAccountService.assert_ready` | Checks owner, machine, active admin, current provider support/readiness; accepts a provider DB connection but no expected account revision. | Add exact revision-aware admission under a provider writer fence. A task DB connection cannot be passed here. |
| `ProviderAccountRepository.task_delivery` and `RunnerService.poll` | Provider commands DB writer fence is held before task DB leasing. | Keep lock order `provider commands DB → fleet task DB`, never the reverse. |
| `hub/infrastructure/platform_retention.py:TASK_CHILD_TABLES` | Task children are explicitly deleted; task evidence guard protects workflow/source/cancel receipts. | Add snapshots to the child inventory and protect tasks referenced by permanent profile launch receipts before `LIMIT`. |
| `deploy/auto_release.py:backup_databases` | SQLite online backup copies whole configured DB files, already including `state/fleet.db`. | Do not invent a per-table deployment backup inventory. Add an assertion that profile tables and receipts survive the existing full-file backup. |
| `deploy/auto_release.py:database_schema_fingerprint` | Includes SQL schema plus selected domain metadata, but not task profile meta rows. | Include only version/reader task-profile meta keys so a metadata-only reader bump is detected; ordinary row changes must not force restore. |
| `SqliteTaskRepository.init` | Integrity failure can quarantine/rebuild corrupt task DBs. | Profile migration must validate and fail without invoking corruption rebuild or silently creating a new DB. |
| W1 integration compatibility correction | Platform base schema versions 4/5 are already used by MCP catalog features; promoting W1 to global version 4 causes `incomplete_mcp_catalog_schema` on restart. | W1 now uses independent `workbench_schema_meta(singleton,schema_version,minimum_reader_version)` at version 1 and preserves the existing base version. W2 follows its task-domain meta strategy; W3/W5 must also use independent domain markers rather than reserving global 5/6. |
| Tests | `test_task_service.py`, `test_task_repository.py`, and `test_task_routes.py` do not exist. | Use actual `test_task_api.py`, `test_task_store.py`, `test_task_schema_migration.py`, `test_task_database_initialization.py`, and provider binding tests. |

## Locked interfaces and ownership

The parent reviews and lands shared-file patches. Only agent A edits the four new core files until explicitly granted more paths.

| Owner | Files | Independently reviewable deliverable |
|---|---|---|
| A: profile core | Create `hub/domain/agent_profiles.py`, `hub/infrastructure/agent_profile_repository.py`, `tests/test_agent_profile_contract.py`, `tests/test_agent_profile_repository.py` | Strict domain objects; explicit backup-gated migration; owner/CAS/receipts; atomic launch with an injected task insertion callback; missing participation fails before invoking callback. |
| B: task/provider integration | Modify `hub/infrastructure/task_repository.py`, `hub/application/task_service.py`, `hub/infrastructure/provider_account_repository.py`, `hub/application/provider_account_service.py`; tests in new `tests/test_agent_profile_admission.py` and existing binding/store tests | Caller-owned task transaction and exact revision account fence, with old task compatibility. |
| C: registry/service/transport | Create `hub/application/workbench_profile_service.py`, `hub/application/native_target_registry.py`, `hub/http/workbench_profile_routes.py`, `tests/test_workbench_profiles.py`, `tests/test_native_target_registry.py` | Server-derived registrations, fresh native admission, owner profile APIs and receipt lookup. |
| Parent: gates/retention/rollout | Modify `hub/config.py`, `hub/composition/app_config.py`, `hub/composition/workbench.py`, `hub/composition/routes.py`, `hub/infrastructure/platform_retention.py`, `deploy/auto_release.py`; extend existing config/accounts/deploy/retention tests and W2 source plan | Independent default-off gate, explicit migration wiring, compatible retention/backup, complete integration verification. |

### Domain and repository contracts

```python
@dataclass(frozen=True)
class NativeProjectRegistration:
    project_id: str
    owner_id: str
    revision: str                 # full canonical SHA-256 policy revision
    machine_id: str
    project_name: str

@dataclass(frozen=True)
class ProfileDefinition:
    display_name: str
    registration: NativeProjectRegistration
    family: str
    provider_account_id: str | None = None
    provider_account_revision: int | None = None
    model_profile_id: str | None = None
    enabled: bool = True

@dataclass(frozen=True)
class AgentProfile:
    profile_id: str
    owner_id: str
    revision: int
    definition: ProfileDefinition
    created_at: str
    updated_at: str

@dataclass(frozen=True)
class ProfileLaunch:
    profile_id: str
    expected_profile_revision: int
    instruction: str
    client_token: str
    model_profile_id: str | None = None

def profile_definition(actor: str, payload: Mapping[str, object],
                       registration: NativeProjectRegistration) -> ProfileDefinition: ...
def profile_launch(profile_id: str, payload: Mapping[str, object]) -> ProfileLaunch: ...

class AgentProfileRepository:
    def __init__(self, db_path, *, clock=time.time): ...  # no I/O or schema writes
    def migrate(self, *, enabled=False, backup_root=None) -> bool: ...
    def list(self, actor: str, *, limit=100) -> tuple[AgentProfile, ...]: ...
    def get(self, actor: str, profile_id: str) -> AgentProfile: ...
    def create(self, actor: str, request_id: str,
               definition: ProfileDefinition, *, submission_digest=None) -> tuple[AgentProfile, bool]: ...
    def mutate(self, actor: str, profile_id: str, request_id: str,
               expected_revision: int,
               definition: ProfileDefinition, *, submission_digest=None) -> tuple[AgentProfile, bool]: ...
    def lookup_profile_mutation(self, actor: str, operation: str, request_id: str,
                                submission_digest: str) -> AgentProfile | None: ...
    def lookup_launch(self, actor: str, request: ProfileLaunch) -> dict | None: ...
    def launch_receipt(self, actor: str, profile_id: str, client_token: str) -> dict | None: ...
    def launch(self, actor: str, request: ProfileLaunch, *,
               create_task, validate_profile) -> dict: ...
    def snapshot(self, actor: str, task_id: str) -> dict: ...
```

`ProfileDefinition` is immutable but not an authorization result. Repository validates its shape and actor/registration owner; the service re-resolves the registration and account. `validate_profile(profile)` runs after the profile is reread under the task transaction; it may compare already held account admission and recheck authorization/registry/observation, but must not acquire a provider writer lock. It returns no capability or DTO.

### Strict validation and public shape

- IDs: profiles `ap_` plus 32 lowercase hex; projects `rproj_` plus 64 lowercase hex. Account IDs use existing `pa_` plus 32 hex. Machine/project names retain the existing task regex, max 64 characters; no raw paths are accepted.
- Revision inputs use exact `type(value) is int`, `1..2**53-1`; booleans and the JavaScript-unsafe boundary `2**53` are rejected. Repository mutation at the maximum fails with `profile_revision_exhausted` without changing rows. Registry revision is 64 lowercase hex.
- Display name: trimmed `1..80`, no C0/DEL control characters; unique per owner with binary case-sensitive comparison. Profile count is at most 100 per owner, including disabled profiles. List reads at most 100 rows, sorted by `(created_at, profile_id)`.
- All actor/name/token/instruction strings reject Unicode lone surrogates before UTF-8 encoding or SQLite binding. Display-name raw input is bounded at 256 characters, then safely trimmed before the 80-character stored limit; controls remain rejected before trim.
- Request/client tokens: URL-safe ASCII matching `[A-Za-z0-9][A-Za-z0-9._~-]{0,127}`. Reject slash, backslash, percent escapes, whitespace, Unicode and dot-only segments before any write so every accepted launch token is recoverable through the single-segment GET route and the existing `apiPath` helper. UUID client tokens remain valid. Persist SHA-256 token digests in receipts, never return tokens in DTOs. Request digest is SHA-256 of canonical UTF-8 JSON (`sort_keys=True`, compact separators, `ensure_ascii=False`, `allow_nan=False`).
- Profile input permits exactly `display_name`, `registered_project_id`, `registered_project_revision`, `family`, optional `model_profile_id`, `provider_account_id`, `provider_account_revision`, `enabled`. Machine, project name, and registration owner come only from the server registration object. Unknown keys reject with `invalid_profile` (400).
- Mutation body is exactly `{request_id, expected_revision, patch}`. A patch is nonempty and permits the same mutable profile fields; the service merges with a currently owned profile, resolves the effective registration, and gives the complete definition to repository CAS. Missing/null registration revision cannot bypass target CAS.
- Launch body is exactly `{expected_profile_revision, instruction, client_token}` plus optional null `model_profile_id`. Instruction is `1..2000` characters and is not silently truncated. Unknown fields reject; supplied machine/project/family/account overrides reject.
- Public profile shape is the flattened domain shape: `profile_id`, `owner_id`, `revision`, `display_name`, `machine_id`, `registered_project_id`, `registered_project_owner_id`, `registered_project_revision`, `registered_project_name`, `family`, model/account references and revisions, `enabled`, `created_at`, `updated_at`.

### Task DB schema and durability

`task_repository_meta` adds exact string values `agent_profile_schema=1`, `task_profile_snapshot_schema=1`, `agent_profile_minimum_reader=1`. A partially present key set, unknown value, table-without-meta, meta-without-table, malformed columns/checks/FKs/indexes/triggers, or preexisting conflicting object is an error. Do not repair malformed schemas automatically. Both migration units are applied together in one transaction.

```sql
CREATE TABLE agent_profiles (
  owner_id TEXT NOT NULL, profile_id TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK(revision>=1),
  display_name TEXT NOT NULL, definition_json TEXT NOT NULL,
  enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY(owner_id,profile_id), UNIQUE(owner_id,display_name)
);
CREATE INDEX idx_agent_profiles_owner_created
  ON agent_profiles(owner_id,created_at,profile_id);
CREATE TABLE agent_profile_mutations (
  owner_id TEXT NOT NULL,
  operation TEXT NOT NULL CHECK(operation IN ('create','mutate','launch')),
  request_digest TEXT NOT NULL, request_id_digest TEXT NOT NULL,
  profile_id TEXT NOT NULL, resulting_revision INTEGER NOT NULL,
  receipt_json TEXT NOT NULL, task_id TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY(owner_id,operation,request_id_digest),
  FOREIGN KEY(owner_id,profile_id) REFERENCES agent_profiles(owner_id,profile_id),
  FOREIGN KEY(task_id) REFERENCES tasks(task_id),
  CHECK((operation='launch' AND task_id IS NOT NULL) OR
        (operation IN ('create','mutate') AND task_id IS NULL))
);
CREATE INDEX idx_agent_profile_receipts_task ON agent_profile_mutations(task_id);
CREATE TABLE task_profile_snapshots (
  task_id TEXT PRIMARY KEY REFERENCES tasks(task_id),
  owner_id TEXT NOT NULL, profile_id TEXT NOT NULL,
  profile_revision INTEGER NOT NULL CHECK(profile_revision>=1),
  snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL,
  FOREIGN KEY(owner_id,profile_id) REFERENCES agent_profiles(owner_id,profile_id)
);
CREATE INDEX idx_task_profile_owner_revision
  ON task_profile_snapshots(owner_id,profile_id,profile_revision);
CREATE TRIGGER immutable_task_profile_snapshot_update
  BEFORE UPDATE ON task_profile_snapshots
  BEGIN SELECT RAISE(ABORT,'immutable_profile_snapshot'); END;
CREATE TRIGGER immutable_task_profile_snapshot_delete
  BEFORE DELETE ON task_profile_snapshots
  BEGIN SELECT RAISE(ABORT,'immutable_profile_snapshot'); END;
```

Definition/reference fields remain canonical JSON to avoid duplicating mutable field authorities; explicit owner/name/revision/enabled columns are checked against the decoded definition on every row read. Do not store arbitrary JSON payloads or account rows. Snapshot schema is a strict allowlist: `schema_version=1`, `execution_mode="native_only"`, owner/profile/revision, registry ID/owner/revision, machine/project display identifier, family, nullable account ID/revision, `model_profile_id=null`, creation time. It excludes display name, instruction, authorization URLs, secrets, and installation claims.

Receipts use `(owner_id, operation, SHA256(request_id))`. Reusing a token in another operation is a separate namespace; using it for a different profile/payload within an operation returns `profile_submission_conflict` (409). Store the exact original profile result for create/mutate and task identity/snapshot for launch. Replay does not return the later mutated profile as the original result. A profile is disabled through CAS; W2 has no hard-delete endpoint.

The application digests the strict normalized original create/mutation payload before resolving current target/account state or merging a partial patch. The digest binds actor, operation, URL profile ID, expected revision and raw allowlisted payload; `lookup_profile_mutation` recovers the original result first. The repository accepts only 64 lowercase hex application digests; omitted digests preserve its direct-call definition-based behavior. A later profile mutation or removed registry target cannot make a valid replay fail live admission or reconstruct a different request.

The selected retention policy is permanent launch receipts with retained referenced tasks and snapshots. Extend the indexed task-evidence guard to exclude `agent_profile_mutations` rows where `operation='launch'` and `task_id=t.task_id`; the guard must run before batch `LIMIT`. No receipt TTL is introduced. Future receipt compaction requires durable tombstones returning 410 and a separate reviewed migration. Until then, no compactor deletes these rows.

### Registration adapter and freshness

`NativeTargetRegistry` accepts existing `TaskHostPolicy`, observation repository, `native_authorized(actor)`, and clock. It builds an immutable canonical list of valid machine/project pairs from the actual effective policy (explicit whitelist takes precedence), validates names using existing task regexes, rejects duplicate/conflicting source entries, and does not copy runner paths. Freeze this effective mapping at construction; policy reload constructs a new adapter.

For each actor, derive `project_id = "rproj_" + SHA256(canonical_json(["native-target-v1", actor, machine, project]))`; derive `revision = SHA256(canonical_json(["native-policy-v1", sorted_effective_pairs, sorted_executable_families]))`. The opaque ID is a server-issued identifier, not a secret or authorization credential. `resolve(actor,id,expected_revision)` regenerates entries from current server policy, checks active native authorization first, verifies owner-scoped ID and exact revision, and returns the registration. A copied reference from another actor is `registered_project_not_found` (404); changed current revision is `registered_project_revision_conflict` (409). The public DTO never includes a path.

Native installation check requires a reachable current observation, a parseable UTC observation `timestamp`, age `0..max(120, 3*configured_poll_interval_s)` seconds, no error on that family, and exact `installed is True`. Invalid/future/missing/stale evidence gives `profile_target_unavailable` (409); `family not in EXECUTABLE_AGENT_TYPES` is rejected without capability guessing. Family registry membership alone is insufficient. Return the read timestamp for explanation only; it is not a transactional runtime reservation or proof the executable will still exist at execution time.

### Atomic launch sequence and lock order

1. Authorize the actor and validate the strict launch request, including unsupported model rejection. Look up its owner-scoped launch receipt; matching replay returns original result before profile/target/account readiness checks. A conflict never acquires launch admission.
2. Read owned profile and require requested revision/enabled. Resolve registry and fresh installed executable. For AGY acquire `ProviderAccountService.task_admission(identifier,machine,actor,expected_revision=...)` outer context; for other families use `nullcontext(None)`.
3. Provider admission holds provider repository `BEGIN IMMEDIATE`, active admin recheck, exact owner/machine/account/revision/enabled/ready checks, and current account-schema support. It yields only an immutable `{account_id, owner_id, machine, revision}` binding. Keep this lock until the task transaction commits or rolls back. Do not expose its connection to profile code.
4. `AgentProfileRepository.launch` opens its known task DB with `mode=rw`, foreign keys on, `BEGIN IMMEDIATE`; verifies schema; repeats receipt lookup; re-reads profile and exact revision/enabled/model; runs `validate_profile(profile)` to compare held account binding and recheck registry/actor/fresh observation.
5. Call the strict injected task callback with `connection=conn`, immutable task fields and owner. Derive an internal task client token `profile_ + SHA256(canonical_json([actor, request.client_token]))`, avoiding collisions with raw caller tokens and fitting the old 128-character limit. The domain request digest binds the external token operation to profile/revision/instruction/model, so changed payload cannot reuse it.
6. A callback lacking an explicit `connection` parameter fails `profile_task_atomicity_unavailable` (503) before it is called. Caller-owned `create_task` validates SQLite connection, open transaction, and resolved `main` filename equality. It uses a savepoint, never commits/closes the caller, and preserves the old self-owned path byte-for-byte. Reject a preexisting internal task without the matching profile receipt/snapshot; never adopt an unrelated task.
7. Validate the returned task matches owner/token/machine/family/project/instruction/account and was newly created in this transaction. Insert frozen snapshot and launch receipt. Commit once. Any task/snapshot/receipt/check failure rolls back all new rows and audit. Only after commit may service emit the existing `task_queued` event.
8. Return `{ok: true, created, task: existing_public_task, profile_snapshot: strict_snapshot}` through W2 only. Old task DTOs remain unchanged. A lost response is recovered by `GET /api/workbench/agent-profiles/<id>/launch-receipts/<token>` or repeated identical POST; browser recovery uses GET first and never automatic business POST.

The core insertion scope uses a connection subclass plus SQLite authorizer to reject accidental `commit`, `rollback`, `close`, `executescript`, SQL transaction statements, autocommit changes, attachments, and writes into profile tables during the callback; SAVEPOINT/ROLLBACK TO/RELEASE remain allowed. This is defense against mistakes in trusted repository integration, not a Python sandbox: a malicious callback could open another database or deliberately bypass the wrapper. The production callback must therefore be the independently reviewed `SqliteTaskRepository.create_task(connection=...)` path with same-file validation. Never accept an arbitrary runtime/plugin callback as launch authority.

Do not obtain provider admission after opening task storage. Do not call `TaskService.create` inside the transaction: it owns admission plus task insert/event behavior and currently opens an independent transaction. W2 implements its strict native checks in `NativeTargetRegistry.assert_installed` and `WorkbenchProfileService._launch_admission`; existing `TaskService.create` defaults remain unchanged. Keep provider admission outside the task lock.

## Task A1: Strict profile domain and operation contracts

**Files:** create `hub/domain/agent_profiles.py`, `tests/test_agent_profile_contract.py`.

**Consumes:** Existing family IDs and task name regexes. **Produces:** frozen types and parsers above; canonical serialization and snapshot builder; fixed `ProfileError(code,status)`.

- [ ] Write parametrized failing tests for bool revisions, empty/overlong/control tokens/names, unknown fields, raw path/project overrides, copied owner registration, null/missing account pairs, account bound to non-AGY, unknown family, non-null launch model, and mutation of frozen objects.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_profile_contract.py -q -p no:cacheprovider`; expect missing `hub.domain.agent_profiles` or symbols.
- [x] Implement strict parsing; e.g. numeric validation is exactly `type(value) is int and 1 <= value <= 2**53-1`, never `isinstance(value,int)`. Canonical JSON uses the fixed serializer specified above. Public serialization explicitly constructs its allowlist.
- [ ] Add an immutable snapshot fixture with `model_profile_id is None`, `execution_mode == "native_only"`, exact registry/account revisions, and no forbidden key substrings. Run the file and require all tests to pass.

Example mandatory contract assertion:

```python
with pytest.raises(ProfileError) as failure:
    profile_launch("ap_" + "a" * 32, {
        "expected_profile_revision": True,
        "instruction": "inspect", "client_token": "launch-1"})
assert failure.value.code == "invalid_profile_revision"
```

## Task A2: Backup-gated schema, owner/CAS and receipts

**Files:** create `hub/infrastructure/agent_profile_repository.py`, `tests/test_agent_profile_repository.py`.

**Consumes:** A1 domain; existing initialized task DB. **Produces:** repository API above and no implicit schema writes.

- [x] Write tests where constructing a repository or `migrate(enabled=False)` leaves the exact database bytes/schema/file inventory unchanged and does not create a missing DB.
- [ ] Write migration tests for unsupported/partial meta, malformed columns/indexes/triggers, DB integrity failure, preexisting backup destination, backup failure, interrupted DDL, repeated valid migration, and existing task/audit/account-binding preservation. Compare full pre/post fingerprints and `PRAGMA foreign_key_check`.
- [ ] Run the focused repository file and record the missing repository failure before implementing it.
- [x] Implement `migrate(enabled=True, backup_root=unique_absent_dir)`: require existing regular non-symlink task DB; open `mode=rw`; validate base `tasks`; acquire `BEGIN IMMEDIATE`; validate old/optional schema without modification. While holding writer admission, use a separate read-only connection’s SQLite `backup()` to create `backup_root/fleet.db`, verify `integrity_check`, foreign keys, size and SHA-256, and write `manifest.json`. Then apply all SQL and meta in the existing transaction. Never call task `init`, quarantine, delete, or rebuild. Preserve backup artifacts after any failure.
- [x] Implement read/create/mutate using `BEGIN IMMEDIATE` for mutations, owner predicates on every lookup, canonical request digests, receipt-before-CAS replay, one revision increment, unique owner/name, cap 100, no hard delete. Duplicate-name/cap errors are stable 409s; unknown owner/profile is the same 404.
- [x] Test restart, owner token isolation, duplicate identical create/mutate receipt, changed payload/profile token conflict, stale CAS, receipt replay after later mutation, concurrent mutation with a barrier (one success/one revision conflict), no secret/path public fields, and bounded indexed list query.
- [ ] Run contract/repository files; require green. Send parent changed-file list, exact command/output count, migration artifacts, and any contract deviation. Parent reviews before shared-file integration.

## Task A3: Atomic launch core with fail-closed task participation

**Files:** the same two new core files and two new test files; no old task file writes by A until parent authorization.

**Consumes:** required callback `create_task(*, connection, machine, agent_type, project, instruction, requested_by, client_token, provider_account_id)` and guard `validate_profile(profile)`; B supplies the production callback. **Produces:** one task/snapshot/launch receipt transaction, durable lookup, immutable snapshot.

- [ ] Write a connection-aware fixture that inserts into the existing fixture task table using only the supplied connection and returns `(task_row, True)`. Add independent failure injection after task insert, snapshot insert, and receipt insert; after every error assert zero new tasks/snapshots/receipts/audit and no queued event.
- [ ] Write a legacy callback without `connection`; assert `profile_task_atomicity_unavailable`, callback invocation count zero, and unchanged DB. Add callback-mismatched task fields, wrong database, early commit, preexisting token, malformed receipt/snapshot, and disabled/stale profile failures.
- [ ] Run the new launch tests; require a concrete failure for each missing invariant, not merely successful collection.
- [x] Implement receipt-first launch; validate callback signature before any callback; begin task writer transaction; reread profile/CAS and call guard; generate scoped internal token; invoke insertion; check same transaction remains active; verify inserted task row; insert frozen snapshot and receipt; commit once. Use immutable SQL triggers to reject update/delete of snapshot content.
- [x] Test profile mutation after launch, repeated launch after profile/account/target becomes unavailable, cross-owner receipt lookup, changed instruction/model/revision conflict, repeated simultaneous launch with one task, restart recovery, immutable SQL update/delete, strict snapshot allowlist, and no task when guard rejects.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_profile_contract.py tests/test_agent_profile_repository.py -q -p no:cacheprovider`; require green and a UTF-8/no-BOM plus `git diff --check` pass.

## Task B1: Existing task repository transaction participation

**Files:** modify `hub/infrastructure/task_repository.py`; extend `tests/test_task_store.py`, `tests/test_task_schema_migration.py`; new `tests/test_agent_profile_admission.py`.

**Consumes:** existing `create_task` behavior and A3 callback contract. **Produces:** the same function with additive `connection=None`, same return type.

- [ ] First add a failing test that opens fleet DB `BEGIN IMMEDIATE`, calls `create_task(connection=conn,...)`, verifies `conn.in_transaction`, inserts a sentinel, rolls back, and confirms task/audit/sentinel absent from another connection.
- [ ] Add wrong-file, unbegun, non-connection, nested savepoint failure, existing token replay, confirm gate, handoff, legacy-origin and account-binding tests. All failures must leave a caller’s preexisting sentinel intact and transaction usable.
- [x] Extract only the current insertion body into `_create_task(conn,...)`; leave old validation/truncation/UUID/timestamps and `_find_task_submission` semantics intact. Validate caller `main` path against `self.db_path.resolve()` and use savepoint rollback/release for the external branch. Never commit or close a caller connection.
- [ ] Run `tests/test_task_store.py tests/test_task_api.py tests/test_task_schema_migration.py tests/test_task_database_initialization.py tests/test_provider_account_binding.py tests/test_agent_profile_admission.py` with `-q -p no:cacheprovider`; require old assertions unchanged.

## Task B2: Exact account admission fence and native checks

**Files:** modify provider service/repository and `hub/application/task_service.py`; extend `tests/test_provider_account_binding.py`, `tests/test_provider_accounts.py`; add `tests/test_agent_profile_admission.py` cases.

**Consumes:** profile account pair and A3 guard. **Produces:** `ProviderAccountService.task_admission(identifier,machine,actor,*,expected_revision)` context and a reusable task admission method retaining legacy defaults.

- [ ] Add failing tests for wrong owner/machine, bool/stale revision, disabled/not-ready/missing account, auth revoked, missing provider support, and forced disable/logout racing launch. Require exact fixed failure before any task insert and no alternate account lookup.
- [x] Implement provider repository `task_admission` under its own existing writer context; get owned account, compare exact revision and readiness, call current authorizer, yield only the four selected binding fields. Service additionally calls `_supported(machine)` while the fence is held. No task DB handle enters provider repository.
- [x] Implement strict W2 native admission using `NativeTargetRegistry.assert_installed` plus `WorkbenchProfileService._launch_admission`, without changing `TaskService.create` defaults or its receipt-first recovery path. The A3 guard rechecks current registry/authority/installation and held exact account binding; provider lookup stays outside the task lock.
- [x] Use two real SQLite connections and threads/barriers to prove account disable waits while profile task/snapshot/receipt commits, and a launch after disable is rejected. Set bounded thread join/timeouts; never rely on sleep-only race evidence. Add lock-order event trace assertions `provider_enter → task_begin → task_commit → provider_exit`.
- [ ] Run focused provider/task/native-session regression tests. Replaying an old ordinary task receipt after account disable still returns it, and no model/account fallback path is introduced.

## Task C1: Registered target view and profile application service

**Files:** create `hub/application/native_target_registry.py`, `hub/application/workbench_profile_service.py`, `tests/test_native_target_registry.py`, `tests/test_workbench_profiles.py`.

**Consumes:** A1–A3/B1–B2 APIs; parent provides current authorization callbacks. **Produces:** service `targets(actor)`, `list/create/mutate/launch`, `launch_receipt(actor,profile_id,token)`.

- [ ] Write failing registry tests for explicit-whitelist precedence, actor-scoped stable IDs, policy reorder canonicalization, policy removal/revision change, duplicate/malformed policy names, no path DTOs, current role revocation, stale/missing/future observation timestamps, and installed `False`/`None`/error.
- [x] Implement the adapter and freshness bound as specified. The ID/revision computation uses server-derived canonical policy, not client-supplied name hashes or platform workspace/node references.
- [x] Write service tests for create/mutate reference resolution, authoritative account revision storage, stale profile CAS, receipt-first replay after target/account/profile changes, model rejection, no account fallback, unsupported transaction callback, and no event on failed commit.
- [x] Implement new launch by the ordered sequence above. Emit `task_queued` once after successful new commit; replay emits none. A callback must not emit events from inside an uncommitted transaction.
- [x] Public launch receipt lookup authenticates actor, uses request token only to look up the original receipt, checks URL profile match, returns original snapshot/task identity, and never calls task creation. Missing receipt gives `profile_launch_not_found` (404); corrupted/missing retained task is `profile_launch_unavailable` (410), never a fresh launch.
  The repository's token-only lookup reconstructs the original launch digest from the retained task instruction plus receipt profile/revision and compares it before returning the stored receipt; the client does not resend instruction to perform recovery.
- [ ] Run both new service/registry files and all core/admission files; require green before transport registration.

## Task C2: Separate admin-only profile transport

**Files:** create `hub/http/workbench_profile_routes.py`; extend `tests/test_workbench_profiles.py`, `tests/test_accounts.py` as parent approves.

**Produces:** blueprint `workbench_profiles` at `/api/workbench`, not a change to W1 blanket authorization.

| Method | Route | Body/result |
|---|---|---|
| GET | `/registered-targets` | Bounded server registrations, native executable facts/status; never paths |
| GET | `/agent-profiles` | Owned profile list, at most 100 |
| POST | `/agent-profiles` | `{client_token, profile: strict_payload}`; 201 new / 200 replay |
| GET | `/agent-profile-capabilities` | Exact `{enabled:true}` for the current authorized operator/admin; independent W2 gate; `no-store`; navigation never reads profile bodies to discover availability |
| POST | `/agent-profiles/<id>/mutations` | `{request_id,expected_revision,patch}`; 200 with original result/replayed marker |
| POST | `/agent-profiles/<id>/launch` | strict launch payload; 201 new / 200 replay |
| GET | `/agent-profiles/<id>/launch-receipts/<token>` | Recovery lookup only; `Cache-Control: no-store` |

- [ ] Add HTTP failures for unknown/multiple query arguments, malformed JSON/type/content type, raw path and control fields, cross-owner IDs, role revocation, invalid Origin in account mode, and unsupported model. Assert all routes absent with the profile gate off, including when W1 itself is on.
- [x] Implement thin request parsing, `require_operator`, strict serializer, and stable `ProfileError` to `ApplicationError` mapping. All responses are `no-store`. Do not include raw error details, account login URL, SQL, or credentials.
- [x] Verify ordinary users get 403 for all profile/target/receipt endpoints while their W1 owner-scoped platform GET continues to work; admins remain owner-isolated. Gate-off old HTTP bodies and status codes remain unchanged.

## Task P1: Gates, retention, backup fingerprint and rollout

**Files:** parent-owned shared composition/config/retention/deploy files; extend `tests/test_data_retention_indexes.py`, `tests/test_workflow_retention.py`, `tests/test_review_store_auto_release_rollback.py`, `tests/test_auto_deploy.py`; update the W2 parent-plan status only after evidence.

- [x] Add independent config fields/env names `AGENT_FLEET_WORKBENCH_PROFILES_ENABLED`, `AGENT_FLEET_WORKBENCH_PROFILE_MIGRATIONS_ENABLED`; defaults are false and invalid values fail closed according to existing config conventions. No enabled profile launch without existing task service/store and compatible profile schema.
- [x] Composition only constructs the profile repository/service when its gate or explicit migration gate needs them. Migration-only mode runs the verified backup migration but registers no profile routes. Enabled-without-migrated schema fails profile initialization clearly, never auto-migrates or degrades old observation routes.
- [x] Ensure migration backup path is unique under `state/workbench-migrations/task-profiles-v1-<random>`. The prebackup unit includes the whole existing fleet DB, manifest/hash/schema inventory, SQLite integrity/FK results, no secrets printed. Never pass a platform artifact backup helper as a substitute for fleet DB backup.
- [x] Extend retention’s child inventory with snapshots and add the indexed permanent launch-receipt task exclusion. Add a foreign-key child-inventory assertion for every table referencing tasks. Old terminal ordinary tasks still prune in bounded batches; profile-launched task/snapshot/receipt/audit remain recoverable past the horizon.
- [x] Extend deployment schema fingerprint with only `agent_profile_schema`, `task_profile_snapshot_schema`, `agent_profile_minimum_reader` rows from `task_repository_meta`. Test metadata-only version/reader bump restoration; normal profile/receipt/account metadata updates must not erase business writes through unnecessary restore.
- [x] Back up a migrated fleet DB through existing `backup_databases`; reopen backup and assert profiles, all operation receipts, tasks, exact frozen snapshots, audit, and foreign keys. Simulate release verification failure with changed optional schema; require old code/database restoration and failed-release DB/WAL files preserved aside.
- [ ] Run complete focused command below. Record counts, skip reasons, platform-specific limitations, changed files, and evidence paths. Parent independently reviews task atomicity, lock order, capability/auth boundary, backups, and feature-off behavior before enabling any gate.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_agent_profile_contract.py tests/test_agent_profile_repository.py \
  tests/test_agent_profile_admission.py tests/test_native_target_registry.py \
  tests/test_workbench_profiles.py tests/test_workbench_service.py \
  tests/test_workbench_http.py tests/test_workbench_repository.py \
  tests/test_task_api.py tests/test_task_store.py tests/test_task_schema_migration.py \
  tests/test_task_database_initialization.py tests/test_provider_account_binding.py \
  tests/test_provider_accounts.py tests/test_provider_account_e2e.py \
  tests/test_data_retention_indexes.py tests/test_workflow_retention.py \
  tests/test_review_store_auto_release_rollback.py tests/test_auto_deploy.py \
  tests/test_accounts.py tests/test_review_hubapp_accounts.py -q -p no:cacheprovider
git diff --check
```

## Failure evidence and acceptance matrix

Each row requires a test that first fails for the specific missing behavior, then passes with the minimal implementation. Do not mark an invariant proven by a fake service that skips the storage/authorization boundary being tested.

| Failure to inject | Required evidence |
|---|---|
| Task inserted, snapshot insertion raises | Both rows and launch receipt absent after rollback; old task rows unchanged |
| Snapshot inserted, receipt insertion raises | Task, snapshot, receipt, audit all absent; event count zero |
| Missing `connection` callback | Fixed 503 and callback invocation count zero |
| Callback commits early or points at another DB | Fixed error, no supported runtime path; real production callback tests prove commit ownership and path validation |
| Same owner/token, changed instruction/profile/revision | Fixed 409; exactly one original task and frozen snapshot |
| Same launch twice concurrently | One task, one snapshot, one receipt, one queued event; second result replays |
| Profile CAS two writers | One revision increment; losing writer gets 409 and cannot leave a receipt |
| Account disable while launch holds admission | Disable serializes after task commit; future launch rejects; exact original binding retained |
| Owner/registration/account mismatch | Uniform 404 or authorization 403 before task insertion, no alternate account search |
| Model override in body or saved profile | Fixed 409 before task insertion; native-only snapshot model remains null |
| Stale/unknown installation | New profile launch rejects; existing ordinary task behavior stays unchanged |
| Partial/future/malformed schema, interrupted migration | Original fingerprint and rows preserved; verified backup kept; no quarantine/rebuild |
| Task history retention beyond horizon | Profile task/receipt/snapshot remain; ordinary terminal rows still prune with FK check clean |
| Startup gate off | No profile blueprint/service/repository/table/worker; old API baseline unchanged |
| Backup and rollback | Whole fleet backup reopens with receipts/snapshots; failed migrated DB retained aside; restored schema works |

## Operational migration and rollback

1. Keep profile launch gate off. Check current release/branch and task/provider stores; record task DB resolved path and schema fingerprint. Existing task runner activity can continue only if the bounded migration obtains task writer admission within its timeout; do not kill writers to force migration.
2. Enable the migration gate for the controlled initialization with explicit unique backup directory. If lock timeout, integrity/FK failure, backup failure, unsupported schema, or interrupted migration occurs, leave launch off and preserve source plus backup artifacts. The migration returns an error, not a rebuilt empty store.
3. Reopen the database in read-only mode, verify exact schema keys/shape, existing row counts, snapshot/receipt integrity, backup manifest hashes, and old task API regression. Disable the migration gate after successful application; do not leave it as implicit startup migration permission.
4. Enable profile routes only after parent review and focused verification. No worker is needed. First operational launch must use an authorized registered target and exact AGY account if applicable; a failed admission never switches target/provider/account.
5. Routine rollback is `workbench_profiles_enabled=false`; retain profile/snapshot/receipt tables and keep existing task routes/runners intact. Disabling W1 does not delete W2 data and vice versa.
6. Schema downgrade requires freezing all writers to `fleet.db` and stopping the relevant runtime first. Verify the exact pre-migration backup manifest/hash/integrity. Use existing deployment restore mechanics to preserve current DB and WAL/SHM aside, restore the whole pre-migration DB, and then start the compatible release. Restoring a pre-migration DB excludes later task writes from live state; preserved failed DB is required for manual recovery. Never drop profile tables or delete receipts to make old code start.

## Definition of done

- [ ] All locked interfaces match implementation, old task behavior is unchanged, and registry/account/installation rechecks use real authority.
- [ ] All atomicity, idempotency, owner/CAS, account race, migration, retention, backup/restore, and default-off tests pass with fresh command output.
- [ ] Parent independently reviewed every shared-file change and source-diff scope; no runtime capability is described as proven without the corresponding real evidence.
- [ ] Source plan W2 links to this concrete plan and records actual results; no orphan vault note is created by the core agent, whose write authorization is limited to the specified repository files.
