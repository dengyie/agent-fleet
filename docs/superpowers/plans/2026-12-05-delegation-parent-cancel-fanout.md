# Delegated parent-cancel fanout and child lifetime fence

> **Status:** Task D passed independent review and root integration acceptance on the isolated `codex/tarobird-deep-development` branch on 2026-12-05. Task C usage settlement and Task E production adapter qualification remain separate work; positive execution gates remain closed.

**Purpose:** Cancel a delegated Task's source-owned descendants through the original Task database and existing Supervisor control outbox, recover safely after crashes, and ensure no old delegated attempt can be revived or receive stale control after an ancestor cancellation.

**Authority:** The original `tasks` table and original Task transaction remain the cancellation and lease authority. The G v2 table records immutable operation-bound intent and bounded post-transaction progress. It is not a second scheduler, execution authority, usage ledger, remote-stop proof, or permission to execute a G child.

## Product lifecycle

Once a durable ancestor-cancel intent exists for a delegated child, that exact Task is permanently fenced from direct retry. `retry_task` returns its existing cancelled row with `changed=False`, retaining the same Task attempt, immutable G relationship, original reservation, and control idempotency key. A new attempt of the same intended work must be created through a new original delegation operation and its ordinary authorization and budget checks.

The root Task can be retried using its existing Task semantics. That does not remove cancellation intents, requeue old descendants, change their frozen attempts, refund an unknown reservation, or establish provider termination. A root retry followed by another root cancellation recovers the old descendant intent and can also add new intents for new child operations. The exact original relationship, owner, root ancestor and Task cancellation audit are revalidated before retry is refused or any pending intent is returned for post-transaction consumption.

Ordinary Tasks retain normal retry behavior. A G child independently cancelled without a parent-cancel intent also retains the existing retry behavior. This scope is exact: the fence is keyed by the one operation's persisted cancellation intent, not by a caller token prefix, DTO, actor string, or mutable child list.

## Transaction and recovery contract

An explicit v1→v2 migration installs the strict cancellation-intent table only after whole-TaskDB integrity and foreign-key checks and a verified pre-migration backup. Normal startup does not create or upgrade the optional schema. Existing G2a held/released receipts remain unchanged.

The original parent `cancel_task` `BEGIN IMMEDIATE` validates the full source-owned trace (at most 16 children, with the 17th read reserved to detect corruption), then changes each eligible descendant Task to `cancelled`, appends the original Task audit record, and records its immutable intent in the same transaction. If any trace, relationship, intent, or child state is inconsistent, the transaction fails without partially cancelling parent or child rows. Queued and paused never-dispatched children may release a reservation only through the original exact no-lease/no-result/no-descendant G2a proof. Any dispatched, stale, unknown, or completed attempt retains its held reservation absent a separate exact evidence and settlement feature.

After T commits, `TaskService` emits the child cancellation notification, acknowledges it in a later original Task transaction only when the publisher accepted it, and calls the original `ControlRouter`/`SupervisorService` with the exact frozen attempt and stable `delegation-cancel:<operation_ref>:<attempt_ref>` idempotency key. The router rereads the original Task and requires state `cancelled` and the same current attempt before it can recover or issue the existing Supervisor command. A command enqueue/lookup failure is persisted as retryable bounded observation and a repeated parent cancellation recovers by the same outbox key. No T transaction is held while entering Supervisor; independent Task writers can proceed from control code.

The original `retry_task` writer checks the exact durable intent under T's `BEGIN IMMEDIATE` before changing a cancelled Task to queued or rotating its attempt. Therefore it serializes with cancellation and closes the read-before-control gap: after an ancestor intent commits, no original retry can replace the target attempt between the router's exact-attempt reread and S command enqueue. No T→S lock overlap is introduced.

The cancellation notification is at-least-once across a process crash between external publication and its Task acknowledgement. The parent cancel endpoint is the implemented recovery entry point; this slice does not add a timer, background worker, lease poll hook, or second scheduler. If the parent endpoint is never called again, an unacknowledged event/control observation may remain pending. The Task remains cancelled either way.

## Bounded states and non-claims

Intent states are `child_cancelled`, `control_pending`, `control_failed`, `unsupported_control`, and `termination_unknown`. `child_cancelled` only means the local Task is cancelled and either never-started release proof succeeded or no control was required. `control_pending` means the original command is persisted, not that it ran. A Supervisor terminal receipt or local process stop still does not prove remote provider termination or final usage.

Unknown and dispatched reservations remain held. The current G runtime catalog remains empty and fixed-deny: G children do not receive a new lease or provider execution through this slice. Task C exact usage evidence/settlement is not implemented here, so a dispatched child will remain held even after cancellation/control receipt until an independently reviewed exact settlement path exists. No path synthesizes zero usage, releases based on timeout/local exit, or revives a cancelled Task from late evidence.

## Files owned by this slice

- `hub/infrastructure/agent_delegation_schema.py`: exact optional schema v2 declarations and strict reader inspection.
- `hub/infrastructure/agent_delegation_repository.py`: explicit backup-gated migration, original relationship/intent participants, and exact retry-intent validation.
- `hub/infrastructure/task_repository.py`: original parent Task atomic cancellation participant, bounded pending-intent reads/acks, old proved-unstarted observation, and original retry lifetime fence.
- `hub/application/task_service.py`: post-commit event/control drain and replay behavior.
- `hub/application/control_router.py`: stable Supervisor outbox lookup/recovery plus exact current Task attempt fence.
- `tests/test_delegation_cancel_fanout.py`: dedicated original-store schema, writer-race, post-commit recovery, retry-lifecycle and exact attempt tests.
- `docs/development/agent-workbench/subsystems.md`: G subsystem contract and link to this plan.
- `docs/superpowers/plans/2026-12-03-delegation-execution-budget.md`: Task D authorization/status and evidence link.

## RED and GREEN evidence

The original implementation was tested against repeatable failure cases before minimal repairs:

- **Paused before dispatch:** a queued child was paused without a lease, then its parent was cancelled. The original broad `paused` classification treated it like an active dispatched attempt and rejected the whole parent transaction with `DelegationError('delegation_store_unavailable')`. The active attempt classifier now treats paused as process-control-required only when the original dispatched attempt is still the child's current attempt; a paused no-lease child uses the original proved-unstarted path. A separate regression proves paused-but-replaced historical attempts are fenced and held.
- **Stale attempt snapshot:** the router originally recovered or issued a control command from a previously persisted session even when the original Task had since become queued with a new attempt. The exact-current-task guard now rejects that snapshot; the regression asserts no idempotent Supervisor command is created for the stale attempt.
- **Retry between Task reread and Supervisor command:** the new interleaving regression wrapped the router's original Task read and executed the original `retry_task` before it returned the old snapshot. Before the lifetime fence, the retry returned `changed=True`, demonstrating the S-command TOCTOU gap. The exact original cancellation-intent guard now returns `changed=False`; the router may safely finish using the same frozen attempt.
- **Notification acknowledgement:** before correction, `safe_emit`'s `None` return on publisher failure was ignored and the durable event-pending flag was cleared. The regression failed with `child_cancel_event_pending == 0` after the first injected publisher failure. The drain now acknowledges only an accepted publication; a repeated parent cancel republishes once and clears the flag after success.

Additional test cases enforce the root's requested lifecycle boundary: ordinary and independently cancelled children can still retry; an ancestor-cancelled child cannot; root retry plus recancel preserves the child's frozen old attempt and held reservation; forged owner/parent/root/path/operation intent facts fail closed before retry; a terminal root's pending intent is also revalidated before any drain; and all 16 legitimate children are handled while a corrupt 17th link rolls the whole writer back.

Fresh worker runs for the final frozen files are recorded below. Root should rerun these commands independently against the received worktree state before accepting it.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_delegation_cancel_fanout.py \
  tests/test_delegation_execution.py \
  tests/test_delegation_execution_admission.py \
  tests/test_agent_delegation_repository.py \
  tests/test_agent_delegation_service.py \
  tests/test_task_cancel_supervisor.py \
  tests/test_task_cancel_races.py \
  tests/test_task_store.py \
  tests/test_services.py \
  -q -p no:cacheprovider --tb=short

PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_agent_profile_admission.py \
  tests/test_agent_profile_repository.py \
  tests/test_agent_profile_account_revision.py \
  tests/test_provider_account_binding.py \
  tests/test_provider_accounts.py \
  tests/test_auth_matrix.py \
  tests/test_agf_auth.py \
  tests/test_task_schema_migration.py \
  tests/test_task_database_initialization.py \
  -q -p no:cacheprovider --tb=short

ruff check --select E9,F63,F7,F82,F401,UP --target-version py310 \
  hub/infrastructure/agent_delegation_schema.py \
  hub/infrastructure/agent_delegation_repository.py \
  hub/infrastructure/task_repository.py \
  hub/application/task_service.py \
  hub/application/control_router.py \
  tests/test_delegation_cancel_fanout.py

PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile \
  hub/infrastructure/agent_delegation_schema.py \
  hub/infrastructure/agent_delegation_repository.py \
  hub/infrastructure/task_repository.py \
  hub/application/task_service.py \
  hub/application/control_router.py \
  tests/test_delegation_cancel_fanout.py
```

### Root integration acceptance — 2026-12-05

Independent read-only review found no blocking correctness issue. Root reviewed the original Task writer, post-commit service/router boundaries, exact schema inspection, explicit backup-gated migration, retry lifetime fence and regression diff. Root independently ran both full commands above against the received implementation: **719 passed in 11.15s** for the original G/Task/cancel selection and **286 passed, 1 skipped in 19.34s** for the adjacent profile/account/auth/schema selection. The skip requires `FLEET_PLAYWRIGHT_MODULE`; it is not browser acceptance. Scoped safety Ruff, in-memory Python compilation, UTF-8/no-BOM and diff checks passed. These selections overlap other historical matrices and must not be added to them.

The accepted scope includes durable parent-cancel fanout and the old-child lifetime fence. Recovery still requires repeating the original parent cancellation endpoint; no background recovery worker was introduced. Provider termination, usage settlement, production adapter qualification and production deployment are not established by this acceptance.

### Worker verification — 2026-12-05

- Focused new-file run: `tests/test_delegation_cancel_fanout.py` passed **37 tests in 1.23s** after exact pending-intent validation and root-lifecycle tests were added.
- Original G/Task/cancel regression command above: **719 passed in 12.45s** on the final production/test implementation. This includes all 37 fanout tests, the actual Task/G original writer tests, existing cancel-supervisor/race/task-service tests, and exact root retry/re-cancel and stale snapshot interleavings.
- Adjacent profile/account/auth/schema command above: **286 passed, 1 skipped in 20.19s**; skip is `tests/test_agf_auth.py:216`, whose browser acceptance requires `FLEET_PLAYWRIGHT_MODULE`.
- Safety Ruff command passed. Full repository Ruff on the changed legacy files reports existing diagnostics in unchanged regions; it is not used to claim a clean full-file lint. Baseline comparison showed the affected TaskRepository and ControlRouter already had unrelated diagnostics before this slice.
- No staging, commit, push, or merge was performed by this worker.

The first expanded run after adding intent validation returned **27 failed, 692 passed**. The failing stack showed that the newly strict pending-intent reader required the root's cancellation audit before `cancel_task` had appended it in the same T transaction. The transaction order was corrected: a new cancellation transition records/cancels/audits first, then reads and validates the pending snapshot; an already-cancelled root validates and returns pending intents without requiring a new audit. The fresh focused and expanded greens above supersede this failure.

The initial original retry interleaving test also failed before the fence: retry between `ControlRouter._get_task` and its return changed the child to queued with a new attempt. With the fence installed, the same deterministic interleaving returns `changed=False`, keeps the old attempt and cancellation state, and lets the router enqueue only that original attempt's idempotent control command.

An intermediate run returned **27 failed, 692 passed** after the pending-intent reader began validating the root audit while the root was still inside its first cancellation T transaction. The root audit is appended later in that same transaction; the fix was to request the pending snapshot after transition/audit for a changed parent, and only read it on the early no-change path for an already-cancelled parent. This preserves atomicity and prevents a first cancellation from self-rejecting its just-created intent. Fresh focused and broad results above are after the correction.
