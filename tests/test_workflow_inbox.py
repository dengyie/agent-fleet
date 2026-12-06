"""Workflow-source inbox evidence, shared delivery policy and bounded reads."""
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from test_workflow_control import control
from test_workflow_coordinator import make_setup
from test_workflow_repository import OWNER

from hub.domain.workbench_inbox import InboxError
from hub.domain.workflow_operator import WorkflowAcceptanceRequest
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.workflow_inbox import (
    WorkflowInboxObserver,
    apply_workflow_inbox_schema,
    inspect_workflow_inbox_schema,
)
from hub.infrastructure.workflow_operator_repository import WorkflowOperatorRepository
from hub.infrastructure.workflow_repository import WorkflowRepositoryError

ENTRY = 'workflow_workbench_state_entries'
META = 'workflow_workbench_inbox_meta'
OTHER = 'other@example.test'


def setup_source(tmp_path, *, migrated=True, **kwargs):
    setup = make_setup(tmp_path, **kwargs)
    if migrated:
        artifacts = tmp_path / 'artifacts'
        artifacts.mkdir(exist_ok=True)
        PlatformBackupService().create_backup(setup.repository.db_path, artifacts, tmp_path / 'pre-workflow-inbox')
        with setup.repository.transaction() as conn:
            apply_workflow_inbox_schema(conn)
    return setup


def observer(setup, *, allowed=lambda actor: True):
    operator = WorkflowOperatorRepository(setup.repository, None)
    return WorkflowInboxObserver(operator, authorize_actor=allowed)


def running(setup):
    for _ in range(3):
        setup.tick()


def terminal(setup, state):
    setup.platform.set_run_state(OWNER, setup.run_id(), state, now=setup.clock())
    setup.tick()


def entries(setup):
    with setup.repository.transaction(write=False) as conn:
        return [dict(row) for row in conn.execute(f'SELECT * FROM {ENTRY} ORDER BY state_entry_event_sequence')]


def test_absent_extension_keeps_old_workflow_writers_and_does_not_automigrate(tmp_path):
    setup = setup_source(tmp_path, migrated=False)
    running(setup)
    terminal(setup, 'failed')
    with setup.repository.transaction(write=False) as conn:
        assert inspect_workflow_inbox_schema(conn, allow_missing=True) is False
    page = observer(setup).observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'unavailable' and not page.occurrences


def test_migration_no_fabricated_entry_and_rollback_preserves_base_schema(tmp_path):
    setup = setup_source(tmp_path, migrated=False)
    with pytest.raises(RuntimeError, match='interrupt'), setup.repository.transaction() as conn:
        apply_workflow_inbox_schema(conn)
        raise RuntimeError('interrupt')
    with setup.repository.transaction(write=False) as conn:
        assert inspect_workflow_inbox_schema(conn, allow_missing=True) is False
    with setup.repository.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='failed'")
        conn.execute("UPDATE workflow_runs SET execution_state='failed'")
        apply_workflow_inbox_schema(conn)
        assert tuple(conn.execute(f'SELECT * FROM {META}').fetchone()) == (1, 1, 1)
    page = observer(setup).observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and not page.occurrences
    assert entries(setup) == []


def test_real_state_entry_binds_exact_source_event_and_reason_noise_keeps_identity(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'unknown')
    source = observer(setup)
    first = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    with setup.repository.transaction() as conn:
        original = conn.execute('SELECT state_entry_event_sequence FROM workflow_steps').fetchone()[0]
        event = conn.execute('SELECT kind FROM workflow_events WHERE sequence=?', (original,)).fetchone()
        assert event[0] == 'step.observed'
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.reconciliation_requested', {}, setup.clock())
        conn.execute('UPDATE workflow_runs SET revision=revision+1')
    second = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert first.key == second.key and first.evidence_digest == second.evidence_digest
    assert first.source_revision != second.source_revision
    assert entries(setup)[-1]['state_entry_event_sequence'] == original


def test_new_generation_is_not_resolution_for_old_failed_step(tmp_path):
    setup = setup_source(tmp_path)
    setup.registrations = tuple(replace(item, reserve_tokens=20, reserve_requests=0) for item in setup.registrations)
    running(setup)
    terminal(setup, 'failed')
    source = observer(setup)
    failed = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    control(setup, 'retry', step='develop')
    assert source.inspect_occurrence(OWNER, failed).resolutions == ()
    running(setup)
    assert source.inspect_occurrence(OWNER, failed).resolutions == ()


def test_waiting_acceptance_uses_exact_shared_digest_and_same_digest_acceptance_resolves(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'succeeded')
    source = observer(setup)
    operator = source.operator
    detail = operator.detail(OWNER, 'workflow-a')
    page = source.observe(OWNER, after_cursor=None, limit=32)
    item = page.occurrences[0]
    assert item.notice_class == 'workflow_waiting_acceptance'
    assert item.occurrence_revision == detail['delivery_digest']
    with setup.repository.transaction() as conn:
        conn.execute('UPDATE workflow_runs SET revision=revision+1')
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.usage_projected', {}, setup.clock())
    noisy = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert noisy.key == item.key and noisy.occurred_at == item.occurred_at
    detail = operator.detail(OWNER, 'workflow-a')
    request = WorkflowAcceptanceRequest(OWNER, 'workflow-a', 'accepted', detail['delivery_digest'],
                                        detail['revision'], 'accept-once')
    operator.acceptance(request, now=setup.clock())
    resolved = source.inspect_occurrence(OWNER, item)
    assert resolved.source_status == 'ok' and len(resolved.resolutions) == 1
    assert resolved.resolutions[0].evidence_kind == 'delivery_accepted'
    assert resolved.resolutions[0].evidence_digest == item.evidence_digest


def test_role_owner_revocation_and_authorization_fault_have_distinct_semantics(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'failed')
    allowed = {'enabled': True}
    source = observer(setup, allowed=lambda actor: allowed['enabled'])
    item = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert source.authorize_item(OWNER, item)
    assert source.authorize_item(OTHER, item) is False
    allowed['enabled'] = False
    assert source.authorize_item(OWNER, item) is False
    def unavailable(actor):
        raise OSError('account store unavailable')
    source = observer(setup, allowed=unavailable)
    with pytest.raises(InboxError, match='unavailable'):
        source.authorize_item(OWNER, item)
    assert source.observe(OWNER, after_cursor=None, limit=32).source_status == 'unavailable'


@pytest.mark.parametrize('limit', [0, -1, True, None, '3', 33])
def test_invalid_budget_rejected_before_authorization_or_source(tmp_path, limit):
    setup = setup_source(tmp_path)
    def forbidden(actor):
        pytest.fail('invalid budget reached authorization')
    with pytest.raises(InboxError):
        observer(setup, allowed=forbidden).observe(OWNER, after_cursor=None, limit=limit)


def test_source_reads_never_hydrate_definition_detail_or_event_body(tmp_path, monkeypatch):
    setup = setup_source(tmp_path, count=9)
    with setup.repository.transaction() as conn:
        # A real source writer event is required; raw rows are not evidence.
        for row in conn.execute('SELECT workflow_id FROM workflow_runs').fetchall():
            conn.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=?", (row[0],))
            conn.execute("UPDATE workflow_runs SET execution_state='failed' WHERE workflow_id=?", (row[0],))
            setup.repository._event(conn, OWNER, row[0], 'step.dispatch_rejected', {}, 101,
                state_changes=(('develop', 1, 'pending'),))
    source = observer(setup)
    monkeypatch.setattr(source.operator, '_detail', lambda *args: pytest.fail('observer called detail'))
    monkeypatch.setattr(setup.repository, '_snapshots', lambda *args: pytest.fail('observer hydrated snapshot'))
    original = source._source_connect
    traced = []
    def connect():
        conn = original()
        conn.set_trace_callback(traced.append)
        def authorize(action, name, column, database, trigger):
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ and column in {'definition_snapshot', 'resolved_snapshot', 'payload'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        conn.set_authorizer(authorize)
        return conn
    monkeypatch.setattr(source, '_source_connect', connect)
    page = source.observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and 1 <= len(page.occurrences) <= 32
    query = next(sql for sql in traced if 'MATERIALIZED' in sql)
    with closing(original()) as conn:
        plan = ' '.join(row[3] for row in conn.execute('EXPLAIN QUERY PLAN ' + query))
    assert 'idx_workflow_workbench_inbox_candidates' in plan and 'SEARCH' in plan
    assert 'SCAN workflow_runs' not in plan
    assert 'SELECT *' not in '\n'.join(traced)


def test_same_generation_authoritative_reconciliation_resolves_exact_unknown(tmp_path):
    from hub.domain.workflow_execution import ExecutionObservation

    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'unknown')
    source = observer(setup)
    item = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert source.inspect_occurrence(OWNER, item).resolutions == ()
    async def stopped(binding):
        return ExecutionObservation(binding, 'failed', reason_code='verified_exit')
    setup.executor.inspect = stopped
    control(setup, 'reconcile', step='develop')
    setup.tick()
    page = source.inspect_occurrence(OWNER, item)
    assert page.source_status == 'ok' and len(page.resolutions) == 1
    assert page.resolutions[0].evidence_kind == 'step_transition'
    assert page.resolutions[0].evidence_digest == item.evidence_digest
    replacement = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert replacement.notice_class == 'workflow_failed' and replacement.key != item.key
    assert setup.platform.get_run(OWNER, setup.run_id())['state'] == 'unknown'


@pytest.mark.parametrize('decision', ['accepted', 'rejected'])
def test_acceptance_resolution_requires_original_delivery_digest(tmp_path, decision):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'succeeded')
    source = observer(setup)
    item = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    detail = source.operator.detail(OWNER, 'workflow-a')
    source.operator.acceptance(WorkflowAcceptanceRequest(OWNER, 'workflow-a', decision,
        detail['delivery_digest'], detail['revision'], 'decide-once'), now=setup.clock())
    page = source.inspect_occurrence(OWNER, item)
    assert page.resolutions[0].evidence_kind == 'delivery_' + decision
    assert page.resolutions[0].evidence_digest == item.evidence_digest
    forged = replace(item, evidence_digest='0' * 64)
    assert source.inspect_occurrence(OWNER, forged).source_status == 'partial'
    assert source.inspect_occurrence(OWNER, forged).resolutions == ()


def test_digest_invalidation_creates_new_notice_and_resolves_only_old_digest(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'succeeded')
    source = observer(setup)
    original = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    with setup.repository.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET subject_digest=?', ('a' * 64,))
        conn.execute('UPDATE workflow_runs SET revision=revision+1')
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.delivery_recorded', {}, setup.clock())
    replacement = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert replacement.key != original.key
    page = source.inspect_occurrence(OWNER, original)
    assert page.resolutions[0].evidence_kind == 'delivery_invalidated'
    assert page.resolutions[0].evidence_digest == original.evidence_digest
    assert source.inspect_occurrence(OWNER, replacement).resolutions == ()


def test_raw_sql_digest_drift_and_usage_noise_do_not_create_or_resolve_evidence(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'succeeded')
    source = observer(setup)
    original = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    with setup.repository.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET subject_digest=?', ('a' * 64,))
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.usage_projected', {}, setup.clock())
    page = source.observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and page.occurrences == ()
    assert source.inspect_occurrence(OWNER, original).source_status == 'partial'
    assert source.inspect_occurrence(OWNER, original).resolutions == ()


@pytest.mark.parametrize('corrupt', [b'{', b'{}', b'{"validator_refs":{},"output_specs":[]}',
    b'{"validator_refs":[],"output_specs":[{"output_key":"report","required":"yes"}]}',
    b'{"validator_refs":[],"output_specs":' + b'[{}' + b',{}' * 16 + b']}',
    b' ' * 16385])
def test_corrupt_or_over_budget_contract_metadata_is_partial_without_delivery(tmp_path, corrupt):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'succeeded')
    source = observer(setup)
    item = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    with setup.repository.transaction() as conn:
        conn.execute('PRAGMA ignore_check_constraints=ON')
        conn.execute('UPDATE workflow_steps SET contract_snapshot=?', (corrupt,))
    page = source.observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and page.occurrences == () and page.resolutions == ()
    assert source.inspect_occurrence(OWNER, item).source_status == 'partial'


def test_preexisting_legacy_delivery_is_not_backfilled_by_usage_noise(tmp_path):
    setup = setup_source(tmp_path, migrated=False)
    running(setup)
    terminal(setup, 'succeeded')
    with setup.repository.transaction() as conn:
        apply_workflow_inbox_schema(conn)
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.usage_projected', {}, setup.clock())
    page = observer(setup).observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and page.occurrences == ()


def test_small_page_continuation_preserves_each_step_notice(tmp_path):
    setup = setup_source(tmp_path, steps=3)
    with setup.repository.transaction() as conn:
        keys = [row[0] for row in conn.execute('SELECT step_key FROM workflow_steps ORDER BY position')]
        conn.execute("UPDATE workflow_steps SET state='failed'")
        conn.execute("UPDATE workflow_runs SET execution_state='failed'")
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.dispatch_rejected', {}, setup.clock(),
            state_changes=tuple((key, 1, 'pending') for key in keys))
    source = observer(setup)
    cursor, found = None, []
    for _ in range(4):
        page = source.observe(OWNER, after_cursor=cursor, limit=1)
        found.extend(page.occurrences)
        cursor = page.next_scan_cursor
        if cursor is None:
            break
    assert len(found) == 3 and len({item.key for item in found}) == 3
    assert cursor is None


@pytest.mark.parametrize('change', [
    "UPDATE workflow_workbench_inbox_meta SET minimum_reader_version=2",
    "DROP INDEX idx_workflow_workbench_inbox_candidates",
    "CREATE TABLE workflow_workbench_unknown(fragment INTEGER)",
    "CREATE TRIGGER workflow_workbench_forgery AFTER UPDATE ON workflow_steps BEGIN SELECT 1; END",
])
def test_future_partial_and_unknown_schema_rejected_without_repairs(tmp_path, change):
    setup = setup_source(tmp_path)
    with setup.repository.transaction() as conn:
        conn.execute(change)
        with pytest.raises(WorkflowRepositoryError, match='workflow_inbox_schema'):
            inspect_workflow_inbox_schema(conn, allow_missing=True)
    page = observer(setup).observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'unavailable'


def test_state_and_business_event_roll_back_when_entry_evidence_write_fails(tmp_path, monkeypatch):
    from hub.infrastructure import workflow_inbox

    setup = setup_source(tmp_path)
    before = entries(setup)
    original = workflow_inbox._stamp
    def fail(value):
        raise WorkflowRepositoryError('workflow_inbox_evidence')
    monkeypatch.setattr(workflow_inbox, '_stamp', fail)
    with pytest.raises(WorkflowRepositoryError), setup.repository.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='unknown'")
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.dispatch_unknown', {}, setup.clock(),
            state_changes=(('develop', 1, 'pending'),))
    monkeypatch.setattr(workflow_inbox, '_stamp', original)
    assert entries(setup) == before
    with setup.repository.transaction(write=False) as conn:
        assert conn.execute('SELECT state FROM workflow_steps').fetchone()[0] == 'pending'
        assert conn.execute('SELECT event_sequence FROM workflow_runs').fetchone()[0] == 1


def test_schema_application_requires_original_writer_transaction(tmp_path):
    setup = setup_source(tmp_path, migrated=False)
    with (closing(sqlite3.connect(setup.repository.db_path, isolation_level=None)) as conn,
          pytest.raises(WorkflowRepositoryError, match='transaction_required')):
        apply_workflow_inbox_schema(conn)


def test_real_inbox_reconciliation_keeps_read_marker_and_consumes_exact_resolution(tmp_path):
    from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository

    setup = setup_source(tmp_path)
    repo = WorkbenchInboxRepository(setup.repository.db_path, clock=setup.clock)
    repo.migrate(enabled=True, artifact_root=tmp_path / 'artifacts', backup_root=tmp_path / 'inbox-backup')
    running(setup)
    terminal(setup, 'succeeded')
    source = observer(setup)
    page = source.observe(OWNER, after_cursor=None, limit=32)
    repo.reconcile_page(OWNER, 'workflow', page, expected_scan_revision=0)
    stored = repo.page(OWNER)['items'][0]
    repo.mark_read(OWNER, stored.item_id, 'workflow-read-once', now='2026-12-02T02:00:00Z')
    assert repo.get(OWNER, stored.item_id).resolved_at is None
    detail = source.operator.detail(OWNER, 'workflow-a')
    source.operator.acceptance(WorkflowAcceptanceRequest(OWNER, 'workflow-a', 'accepted',
        detail['delivery_digest'], detail['revision'], 'accept-inbox'), now=setup.clock())
    resolution = source.inspect_occurrence(OWNER, stored.occurrence)
    state = repo.projection_state(OWNER, 'workflow')
    repo.reconcile_page(OWNER, 'workflow', resolution, expected_scan_revision=state['revision'])
    final = repo.get(OWNER, stored.item_id)
    assert final.read_at == '2026-12-02T02:00:00Z' and final.resolved_at is not None
    assert final.item_id == stored.item_id and final.inbox_cursor == stored.inbox_cursor


def test_owner_role_and_invalid_cursor_checks_do_not_hide_source_faults(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'failed')
    source = observer(setup)
    item = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    with pytest.raises(InboxError, match='inbox_item_not_found'):
        source.inspect_occurrence(OTHER, item)
    with pytest.raises(InboxError, match='inbox_item_not_found'):
        observer(setup, allowed=lambda actor: False).inspect_occurrence(OWNER, item)
    def unavailable(actor):
        raise RuntimeError('private authorization failure')
    assert observer(setup, allowed=unavailable).inspect_occurrence(OWNER, item).source_status == 'unavailable'
    for cursor in ('bad', 'wf1.W10', 'wf1.' + 'a' * 2048):
        with pytest.raises(InboxError, match='invalid_inbox_cursor'):
            source.observe(OWNER, after_cursor=cursor, limit=32)
    assert source.observe(OTHER, after_cursor=None, limit=32).occurrences == ()


def test_same_state_reason_change_retains_step_entry_and_source_timestamp(tmp_path):
    setup = setup_source(tmp_path)
    running(setup)
    terminal(setup, 'unknown')
    source = observer(setup)
    first = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    before = entries(setup)
    with setup.repository.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET reason_code='new_reason',updated_at=900")
        conn.execute('UPDATE workflow_runs SET revision=revision+1')
        setup.repository._event(conn, OWNER, 'workflow-a', 'step.observed', {}, setup.clock(),
            state_changes=(('develop', 1, 'unknown'),))
    second = source.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert entries(setup) == before
    assert second.key == first.key and second.occurred_at == first.occurred_at
    assert second.evidence_digest == first.evidence_digest and second.source_revision != first.source_revision
