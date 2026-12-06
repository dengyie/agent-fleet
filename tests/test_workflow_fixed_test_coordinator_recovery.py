"""Original coordinator resumes persisted fixed-test lookups without creation."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from hub.application.workflow_coordinator import WorkflowCoordinator
from test_workflow_fixed_test_coordinator import _setup, _tick
from test_workflow_dag_fixed_test_integration import WORKFLOW


def test_restarted_coordinator_recovers_when_new_dispatch_is_disabled(tmp_path, monkeypatch):
    setup, writer, store, participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    try:
        assert _tick(value, coordinator).failures == ()
        with value.workflows.transaction(write=False) as connection:
            command_id = connection.execute(
                "SELECT command_id FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0]
        restarted = WorkflowCoordinator(value.workflows, worker_id='recovery-only', clock=value.clock,
            dispatch_enabled=False, dag_preparation_enabled=False,
            dag_fixed_test_dispatch_enabled=False,
            dag_preparations=tuple(value.coordinator.dag_preparations.values()),
            dag_fixed_test_dispatchers=(participant,))
        writer.enabled = False
        monkeypatch.setattr(writer, 'dispatch_in_writer',
            lambda *_args, **_kwargs: pytest.fail('recovery entered first dispatch'))
        monkeypatch.setattr(writer.commands, 'enqueue',
            lambda *_args, **_kwargs: pytest.fail('recovery created a command'))
        for _ in range(2):
            result = _tick(value, restarted)
            assert result.failures == ()
            assert len(result.dag_dispatch_recoveries) == 1
            observation, = result.dag_dispatch_recoveries
            assert observation.binding.execution_id == command_id
            assert observation.binding.run_id is None
            assert observation.state == observation.evidence_source == 'unknown'
        with value.workflows.transaction(write=False) as connection:
            assert connection.execute(
                "SELECT count(*) FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0] == 1
            assert connection.execute(
                'SELECT state FROM workflow_dag_writer_leases WHERE workflow_id=?', (WORKFLOW,)).fetchone()[0] == 'held'
    finally:
        value.runtime.close_all()


def _holds(value):
    """Compare business state, excluding ordinary coordinator claim timestamps."""
    with value.workflows.transaction(write=False) as connection:
        return tuple((table, tuple(tuple(row) for row in connection.execute('SELECT * FROM ' + table)))
                     for table in ('workflow_dispatches', 'workflow_fixed_test_contexts',
                                   'workflow_budget_reservations', 'workflow_dag_root_reservations',
                                   'capability_reservations', 'workflow_dag_writer_leases',
                                   'platform_commands', 'platform_command_outbox'))


@pytest.mark.parametrize('mutation', ['missing', 'outbox', 'signature', 'unknown', 'expired'])
def test_recovery_failure_never_recreates_command_or_changes_holds(tmp_path, monkeypatch, mutation):
    setup, writer, _store, _participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    try:
        assert _tick(value, coordinator).failures == ()
        with value.workflows.transaction() as connection:
            command_id = connection.execute(
                "SELECT command_id FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0]
            if mutation in {'missing', 'outbox'}:
                connection.execute('DELETE FROM platform_command_outbox WHERE command_id=?', (command_id,))
            if mutation == 'missing':
                connection.execute('DELETE FROM platform_commands WHERE command_id=?', (command_id,))
            elif mutation == 'signature':
                connection.execute("UPDATE platform_commands SET signature='invalid' WHERE command_id=?", (command_id,))
            elif mutation in {'unknown', 'expired'}:
                connection.execute('UPDATE platform_commands SET status=? WHERE command_id=?', (mutation, command_id))
        before = _holds(value)
        monkeypatch.setattr(writer, 'dispatch_in_writer',
            lambda *_args, **_kwargs: pytest.fail('recovery retried first dispatch'))
        monkeypatch.setattr(writer.commands, 'enqueue',
            lambda *_args, **_kwargs: pytest.fail('recovery created a command'))
        for _ in range(2):
            result = _tick(value, coordinator)
            assert result.dag_dispatch_recoveries == ()
            assert len(result.failures) == 1
            assert result.failures[0].code in {
                'workflow_fixed_test_command_unavailable',
                'workflow_fixed_test_command_state_unverified',
                'workflow_fixed_test_dispatch_recovery_unavailable'}
        assert _holds(value) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize('condition', ['pause', 'cancel', 'drain', 'qualification_expired',
                                     'unknown_step', 'cancelling_step', 'reconciliation'])
def test_stopped_admission_keeps_existing_lookup_visible(tmp_path, condition):
    setup, _writer, _store, _participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    try:
        assert _tick(value, coordinator).failures == ()
        with value.workflows.transaction() as connection:
            if condition in {'pause', 'cancel'}:
                connection.execute('UPDATE workflow_runs SET ' + condition + '_requested=1 WHERE workflow_id=?', (WORKFLOW,))
            elif condition == 'drain':
                connection.execute("UPDATE workflow_schema_meta SET admission_mode='drain'")
            elif condition in {'unknown_step', 'cancelling_step', 'reconciliation'}:
                state = 'cancelling' if condition == 'cancelling_step' else 'unknown'
                connection.execute('UPDATE workflow_steps SET state=? WHERE workflow_id=?', (state, WORKFLOW))
                if condition == 'reconciliation':
                    connection.execute("UPDATE workflow_runs SET execution_state='unknown',"
                        "reason_code='reconciliation_requested' WHERE workflow_id=?", (WORKFLOW,))
        if condition == 'qualification_expired':
            value.clock.now = setup[4].valid_until + 1
        before = _holds(value)
        result = _tick(value, coordinator)
        assert result.failures == ()
        assert len(result.dag_dispatch_recoveries) == 1
        assert result.dag_dispatch_recoveries[0].state == 'unknown'
        assert _holds(value) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize('mutation', ['epoch', 'revision', 'generation', 'registration', 'key', 'frozen'])
def test_recovery_rechecks_current_fence_and_configuration(tmp_path, mutation):
    from dataclasses import replace
    from hub.infrastructure.workflow_repository import WorkflowRepositoryError
    from test_workflow_dag_fixed_test_integration import OWNER, STEP

    setup, writer, store, _participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    try:
        assert _tick(value, coordinator).failures == ()
        claim, = value.workflows.claim_due(OWNER, worker_id='recovery-direct', now=value.clock(), limit=1, lease_seconds=60)
        arguments = dict(registration=setup[3], step_key=STEP, generation=1,
                         expected_revision=value.facts().scope.workflow_revision, now=value.clock())
        if mutation == 'epoch':
            claim = replace(claim, epoch=claim.epoch + 1)
        elif mutation == 'revision':
            arguments['expected_revision'] -= 1
        elif mutation == 'generation':
            arguments['generation'] = 2
        elif mutation == 'registration':
            arguments['registration'] = replace(setup[3], registration_id='another-registration')
        elif mutation == 'key':
            writer.command_public_key = b'0' * 32
        else:
            with value.workflows.transaction() as connection:
                connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
        before = _holds(value)
        with pytest.raises(WorkflowRepositoryError):
            store.recover_existing(claim, **arguments)
        assert _holds(value) == before
    finally:
        value.runtime.close_all()


def test_recovery_uses_one_original_transaction_and_only_reads(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from test_workflow_dag_fixed_test_integration import OWNER, STEP

    setup, _writer, store, _participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    try:
        assert _tick(value, coordinator).failures == ()
        claim, = value.workflows.claim_due(OWNER, worker_id='recovery-direct', now=value.clock(), limit=1, lease_seconds=60)
        revision = value.facts().scope.workflow_revision
        original = value.workflows.transaction
        connections, statements = [], []

        @contextmanager
        def transaction(**kwargs):
            assert connections == []
            with original(**kwargs) as connection:
                connections.append(connection)
                connection.set_trace_callback(statements.append)
                before = connection.total_changes
                yield connection
                assert connection.in_transaction and connection.total_changes == before

        monkeypatch.setattr(value.workflows, 'transaction', transaction)
        result = store.recover_existing(claim, registration=setup[3], step_key=STEP,
            generation=1, expected_revision=revision, now=value.clock())
        assert len(connections) == 1 and result.observation.state == 'unknown'
        assert all(sql.lstrip().upper().startswith(('SELECT', 'PRAGMA', 'COMMIT')) for sql in statements)
    finally:
        value.runtime.close_all()


def test_cancelled_recovery_waits_for_writer_exit_before_releasing_claim(tmp_path, monkeypatch):
    from hub.infrastructure.workflow_fixed_test_dispatch_recovery import FixedTestDispatchRecoveryService

    setup, _writer, _store, _participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    entered, finish, recovered = threading.Event(), threading.Event(), threading.Event()
    releases = []
    original = FixedTestDispatchRecoveryService.recover_in_writer
    original_release = value.workflows.release_claims

    def recover(service, connection, **kwargs):
        assert connection.in_transaction
        entered.set()
        assert finish.wait(timeout=10)
        result = original(service, connection, **kwargs)
        recovered.set()
        return result

    def release(*args, **kwargs):
        releases.append(recovered.is_set())
        # A second writer can enter only after the recovery transaction exits.
        with value.workflows.transaction():
            pass
        return original_release(*args, **kwargs)

    async def scenario():
        task = asyncio.create_task(coordinator.tick(value.clock()))
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            task.cancel()
            await asyncio.sleep(0)
            assert releases == [] and not task.done()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        assert _tick(value, coordinator).failures == ()
        before = _holds(value)
        monkeypatch.setattr(FixedTestDispatchRecoveryService, 'recover_in_writer', recover)
        monkeypatch.setattr(value.workflows, 'release_claims', release)
        asyncio.run(scenario())
        assert releases == [True]
        assert _holds(value) == before
    finally:
        finish.set()
        value.runtime.close_all()


def test_two_coordinators_recover_same_original_binding_without_mutation(tmp_path, monkeypatch):
    setup, writer, _store, participant, first = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    second = WorkflowCoordinator(value.workflows, worker_id='second-recovery', clock=value.clock,
        dag_preparations=tuple(value.coordinator.dag_preparations.values()),
        dag_fixed_test_dispatchers=(participant,))
    start = threading.Barrier(2)

    def tick(coordinator):
        start.wait(timeout=10)
        return asyncio.run(coordinator.tick(value.clock()))

    try:
        assert _tick(value, first).failures == ()
        before = _holds(value)
        monkeypatch.setattr(writer, 'dispatch_in_writer',
            lambda *_args, **_kwargs: pytest.fail('recovery repeated admission'))
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(tick, item) for item in (first, second)]
            results = [future.result(timeout=30) for future in futures]
        assert all(result.failures == () for result in results)
        observations = [item for result in results for item in result.dag_dispatch_recoveries]
        assert observations and all(item == observations[0] for item in observations)
        assert _holds(value) == before
    finally:
        value.runtime.close_all()


def test_missing_recovery_registration_retains_original_holds(tmp_path):
    setup, _writer, _store, _participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    try:
        assert _tick(value, coordinator).failures == ()
        before = _holds(value)
        restarted = WorkflowCoordinator(value.workflows, worker_id='unregistered-recovery', clock=value.clock)
        result = _tick(value, restarted)
        assert result.dag_dispatch_recoveries == ()
        assert len(result.failures) == 1
        assert result.failures[0].code == 'dag_fixed_test_recovery_registration_missing'
        assert _holds(value) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize('mutation', ['scope', 'target', 'generation', 'release', 'outputs', 'malformed'])
def test_participant_rejects_changed_recovery_result(tmp_path, monkeypatch, mutation):
    from hub.domain.workflow_errors import WorkflowPersistenceError
    from test_workflow_dag_fixed_test_integration import OWNER, STEP

    setup, _writer, store, participant, coordinator = _setup(
        tmp_path, dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    original = store.recover_existing

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        if mutation == 'scope':
            object.__setattr__(result, 'workflow_id', 'another-workflow')
        elif mutation == 'target':
            object.__setattr__(result.observation.binding, 'target_key', 'another-node')
        elif mutation == 'generation':
            object.__setattr__(result, 'generation', True)
        elif mutation == 'release':
            object.__setattr__(result, 'release_authorized', True)
        elif mutation == 'outputs':
            object.__setattr__(result.observation, 'external_outputs', object())
        else:
            return object()
        return result

    try:
        assert _tick(value, coordinator).failures == ()
        before = _holds(value)
        claim, = value.workflows.claim_due(OWNER, worker_id='direct-recovery',
            now=value.clock(), limit=1, lease_seconds=60)
        monkeypatch.setattr(store, 'recover_existing', changed)
        with pytest.raises(WorkflowPersistenceError, match='dag_fixed_test_coordinator_result_invalid'):
            asyncio.run(participant.recover_existing(claim, step_key=STEP, generation=1,
                expected_revision=value.facts().scope.workflow_revision, now=value.clock()))
        assert _holds(value) == before
    finally:
        value.runtime.close_all()
