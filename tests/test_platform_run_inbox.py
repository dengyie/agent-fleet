"""Platform-owned transition evidence, bounded observation and backup safety."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.platform_db import PlatformRepository, PlatformRepositoryError
from hub.infrastructure.platform_run_inbox import (
    PlatformRunInboxMixin,
    PlatformRunInboxObserver,
    apply_platform_run_inbox_schema,
    inspect_platform_run_inbox_schema,
)
from hub.platform.artifacts import ArtifactStore

OWNER = 'platform-inbox@example.test'
OTHER = 'other@example.test'
TABLE = 'platform_workbench_run_state_entries'
META = 'platform_workbench_run_state_meta'


def repository(tmp_path, *, migrated=True):
    repo = PlatformRepository(tmp_path / 'platform.db')
    repo.init()
    if migrated:
        migrate(repo, tmp_path)
    return repo


def migrate(repo, tmp_path, **changes):
    (tmp_path / 'artifacts').mkdir(exist_ok=True)
    return PlatformRunInboxMixin.migrate_platform_run_inbox(repo, **{
        'enabled': True, 'artifact_root': tmp_path / 'artifacts',
        'backup_root': tmp_path / 'pre-run-inbox', **changes})


def queued(repo, name='one', *, owner=OWNER, initial=None):
    repo.create_conversation(owner, 'conv-' + name, title='PRIVATE TITLE', workspace_id=None)
    repo.append_turn(owner, 'conv-' + name, 'msg-' + name, 'run-' + name,
        text='PRIVATE BODY', client_token='token-' + name, config_snapshot={}, now=1)
    if initial is not None:
        with repo._connect() as conn:
            conn.execute('UPDATE runs SET state=? WHERE run_id=?', (initial, 'run-' + name))
    return 'run-' + name


def entries(repo, run='run-one'):
    with repo._connect() as conn:
        return [dict(row) for row in conn.execute(
            f'SELECT * FROM {TABLE} WHERE run_id=? ORDER BY state_transition_sequence', (run,))]


def claim(repo, *, now=2):
    return repo.claim_run(OWNER, worker_id='worker', now=now, lease_s=10)


def test_migration_disabled_and_absent_schema_preserve_old_writers(tmp_path):
    repo = repository(tmp_path, migrated=False)
    with pytest.raises(PlatformRepositoryError, match='migration_disabled'):
        migrate(repo, tmp_path, enabled=False)
    run = queued(repo)
    leased = claim(repo)
    assert repo.requeue_claimed_run(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', now=3)
    repo.set_run_state(OWNER, run, 'failed', now=4)
    with repo._connect() as conn:
        assert inspect_platform_run_inbox_schema(conn, allow_missing=True) is False
    assert not (tmp_path / 'pre-run-inbox').exists()


def test_explicit_migration_keeps_global_version_and_has_no_fabricated_history(tmp_path):
    repo = repository(tmp_path, migrated=False)
    queued(repo, initial='failed')
    with repo._connect() as conn:
        before = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert migrate(repo, tmp_path)['applied'] is True
    assert migrate(repo, tmp_path)['applied'] is False
    with repo._connect() as conn:
        assert inspect_platform_run_inbox_schema(conn) is True
        assert tuple(conn.execute(f'SELECT * FROM {META}').fetchone()) == (1, 1, 1)
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == before
        assert conn.execute(f'SELECT COUNT(*) FROM {TABLE}').fetchone()[0] == 0
    observed = PlatformRunInboxObserver(repo).observe(OWNER, after_cursor=None, limit=32)
    assert observed.occurrences == () and observed.source_status == 'partial'
    assert observed.warning_code == 'evidence_unavailable'


@pytest.mark.parametrize('initial', ['failed', 'unknown', 'waiting_approval'])
def test_new_initial_notice_and_same_state_update_never_invent_entry(tmp_path, initial):
    repo = repository(tmp_path)
    run = queued(repo, initial=initial)
    repo.set_run_state(OWNER, run, initial, now=8, result_text='PRIVATE RESULT')
    assert entries(repo) == []
    page = PlatformRunInboxObserver(repo).observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and not page.occurrences and not page.resolutions


def test_only_real_state_changes_create_occurrences_and_exact_resolutions(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    observer = PlatformRunInboxObserver(repo)
    repo.set_run_state(OWNER, run, 'waiting_approval', now=2)
    first = observer.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    repo.append_run_event(OWNER, run, 'provider_request_started', {'private': 'PRIVATE EVENT'}, now=3)
    repo.set_run_state(OWNER, run, 'waiting_approval', now=4, result_text='PRIVATE RESULT')
    noisy = observer.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert noisy.key == first.key and len(entries(repo)) == 1
    assert noisy.source_revision != first.source_revision
    assert observer.inspect_occurrence(OWNER, first).resolutions == ()
    repo.set_run_state(OWNER, run, 'running', now=5)
    resolved = observer.inspect_occurrence(OWNER, first)
    assert len(resolved.resolutions) == 1 and resolved.source_status == 'ok'
    repo.set_run_state(OWNER, run, 'waiting_approval', now=6)
    second = observer.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert second.key != first.key
    assert [row['state_transition_sequence'] for row in entries(repo)] == [1, 2, 3]
    assert len(observer.inspect_occurrence(OWNER, first).resolutions) == 1
    assert observer.inspect_occurrence(OWNER, second).resolutions == ()


def test_claim_requeue_cancel_finish_and_recovery_record_in_original_transactions(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    leased = claim(repo)
    assert entries(repo)[-1]['attempt'] == 1
    assert repo.renew_run_lease(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', now=3)
    assert len(entries(repo)) == 1
    assert repo.requeue_claimed_run(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', now=4)
    assert entries(repo)[-1]['state'] == 'queued'
    assert entries(repo)[-1]['attempt'] == 0
    leased = claim(repo, now=5)
    repo.cancel_run(OWNER, run, now=6)
    repo.cancel_run(OWNER, run, now=7)
    repo.finish_run(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', state='succeeded', now=8)
    assert [row['state'] for row in entries(repo)] == ['running', 'queued', 'running', 'cancelling', 'cancelled']
    run = queued(repo, 'recovery')
    claim(repo, now=20)
    repo.append_run_event(OWNER, run, 'run_started', {}, now=21)
    assert claim(repo, now=31)['state'] == 'unknown'
    assert [row['state'] for row in entries(repo, run)] == ['running', 'unknown']


def test_native_wait_and_same_running_attempt_reclaim_sequence(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    leased = claim(repo)
    checkpoint = {'version': 1, 'phase': 'ready', 'step': 1, 'transcript': [],
        'usage': {key: 0 for key in ('input_tokens', 'output_tokens', 'total_tokens', 'provider_requests')}}
    repo.save_runtime_checkpoint(OWNER, run, checkpoint, lease_id=leased['lease_id'], worker_id='worker', now=3)
    reclaimed = claim(repo, now=13)
    assert reclaimed['attempt'] == 2 and len(entries(repo)) == 1
    repo.suspend_native_run(OWNER, run, lease_id=reclaimed['lease_id'], worker_id='worker', now=14)
    assert [row['state'] for row in entries(repo)] == ['running', 'waiting_node']
    assert entries(repo)[-1]['attempt'] == 2


def test_legacy_wait_projection_and_noise_are_source_owned(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    repo.enqueue_legacy_task(OWNER, run, {'text': 'PRIVATE TASK'}, now=2)
    repo.enqueue_legacy_task(OWNER, run, {'text': 'PRIVATE TASK'}, now=3)
    repo.apply_legacy_task_projection(OWNER, run, {'bridge_state': 'linked', 'summary': 'PRIVATE'}, now=4)
    assert [row['state'] for row in entries(repo)] == ['waiting_task']
    repo.apply_legacy_task_projection(OWNER, run, {'bridge_state': 'failed'}, now=5)
    repo.apply_legacy_task_projection(OWNER, run, {'bridge_state': 'failed', 'summary': 'new reason'}, now=6)
    assert [row['state'] for row in entries(repo)] == ['waiting_task', 'failed']


def test_metadata_observation_is_bounded_indexed_and_owner_authorized(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    for index in range(36):
        run = queued(repo, f'{index:03}')
        repo.set_run_state(OWNER, run, 'failed', now=2)
    other = queued(repo, 'other', owner=OTHER)
    repo.set_run_state(OTHER, other, 'unknown', now=3)
    traced, actions = [], []
    writes = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
              sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE,
              sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE,
              sqlite3.SQLITE_ALTER_TABLE}
    observer = PlatformRunInboxObserver(repo)
    source_connect = observer._source_connect
    def connect():
        conn = source_connect()
        conn.set_trace_callback(traced.append)
        def authorize(action, arg1, arg2, database, trigger):
            actions.append(action)
            return sqlite3.SQLITE_DENY if action in writes else sqlite3.SQLITE_OK
        conn.set_authorizer(authorize)
        return conn
    monkeypatch.setattr(observer, '_source_connect', connect)
    page = observer.observe(OWNER, after_cursor=None, limit=32)
    assert len(page.occurrences) == 32 and page.source_status == 'partial'
    assert page.warning_code == 'scan_incomplete' and page.next_scan_cursor
    tail = observer.observe(OWNER, after_cursor=page.next_scan_cursor, limit=32)
    assert len(tail.occurrences) == 4 and tail.source_status == 'ok'
    assert not ({row.key for row in page.occurrences} & {row.key for row in tail.occurrences})
    assert all(row.owner_id == OWNER for row in page.occurrences + tail.occurrences)
    for sql in traced:
        assert not any(value in sql.lower() for value in ('select *', 'result_text', 'config_snapshot', 'run_events', 'message', 'payload', 'browser_submit_approvals'))
    assert any('MATERIALIZED' in sql and 'LIMIT 32' in sql for sql in traced)
    candidate = next(sql for sql in traced if 'MATERIALIZED' in sql)
    with repo._connect() as conn:
        plan = ' '.join(row[3] for row in conn.execute('EXPLAIN QUERY PLAN ' + candidate))
    assert 'idx_platform_workbench_run_candidates' in plan and 'SEARCH' in plan
    assert 'SCAN runs' not in plan and 'USE TEMP B-TREE' not in plan
    assert 'PRIVATE' not in repr(page)
    assert not (set(actions) & writes)


def test_fresh_authority_revocation_missing_source_and_wrong_attempt_never_resolve(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    repo.set_run_state(OWNER, run, 'failed', now=2)
    observer = PlatformRunInboxObserver(repo)
    item = observer.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    assert observer.authorize_item(OWNER, item) is True
    assert observer.authorize_item(OTHER, item) is False
    with repo._connect() as conn:
        conn.execute('UPDATE runs SET attempt=attempt+1 WHERE run_id=?', (run,))
    repo.set_run_state(OWNER, run, 'succeeded', now=3)
    assert observer.inspect_occurrence(OWNER, item).resolutions == ()
    manufactured = replace(item, occurrence_revision='attempt-0:transition-999')
    assert observer.inspect_occurrence(OWNER, manufactured).source_status == 'partial'
    with repo._connect() as conn:
        conn.execute('UPDATE conversations SET owner_id=? WHERE conversation_id=?', (OTHER, 'conv-one'))
    assert observer.authorize_item(OWNER, item) is False
    with pytest.raises(InboxError, match='not_found'):
        observer.inspect_occurrence(OWNER, item)


@pytest.mark.parametrize('limit', [0, -1, 33, True, '2', None])
def test_observer_rejects_invalid_budget_before_opening_database(tmp_path, monkeypatch, limit):
    repo = repository(tmp_path)
    monkeypatch.setattr(repo, '_connect', lambda: pytest.fail('invalid budget opened DB'))
    with pytest.raises(InboxError):
        PlatformRunInboxObserver(repo).observe(OWNER, after_cursor=None, limit=limit)


@pytest.mark.parametrize('corrupt', ['future', 'index', 'trigger', 'partial'])
def test_installed_schema_corruption_fails_closed_without_repair(tmp_path, corrupt):
    repo = repository(tmp_path)
    with repo._connect() as conn:
        if corrupt == 'future':
            conn.execute(f'UPDATE {META} SET minimum_reader_version=2')
        elif corrupt == 'index':
            conn.execute('DROP INDEX idx_platform_workbench_run_owner_state_sequence')
            conn.execute(f'CREATE INDEX idx_platform_workbench_run_owner_state_sequence ON {TABLE}(state,owner_id,state_transition_sequence)')
        elif corrupt == 'trigger':
            conn.execute(f'CREATE TRIGGER unexpected_run_entry AFTER INSERT ON {TABLE} BEGIN SELECT 1; END')
        else:
            conn.execute(f'DROP TABLE {META}')
        before = conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        with pytest.raises(PlatformRepositoryError):
            inspect_platform_run_inbox_schema(conn, allow_missing=True)
        after = conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
    with pytest.raises(PlatformRepositoryError):
        migrate(repo, tmp_path)


def test_two_connection_migration_revalidates_after_prebackup(tmp_path, monkeypatch):
    repo = repository(tmp_path, migrated=False)
    create = PlatformBackupService.create_backup
    def race(service, *args, **kwargs):
        result = create(service, *args, **kwargs)
        with sqlite3.connect(repo.db_path) as conn:
            conn.execute(f'CREATE TABLE {META}(singleton INTEGER PRIMARY KEY,schema_version INTEGER,minimum_reader_version INTEGER)')
            conn.execute(f'INSERT INTO {META} VALUES(1,9,9)')
        return result
    monkeypatch.setattr(PlatformBackupService, 'create_backup', race)
    with pytest.raises(PlatformRepositoryError):
        migrate(repo, tmp_path)
    with repo._connect() as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone() is None
        assert tuple(conn.execute(f'SELECT * FROM {META}').fetchone()) == (1, 9, 9)


def test_schema_fault_and_entry_fault_roll_back_source_transaction(tmp_path, monkeypatch):
    repo = repository(tmp_path, migrated=False)
    with repo._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        apply_platform_run_inbox_schema(conn)
        conn.execute('ROLLBACK')
        assert inspect_platform_run_inbox_schema(conn, allow_missing=True) is False
    migrate(repo, tmp_path)
    run = queued(repo)
    import hub.infrastructure.platform_db_runs as writers
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('injected evidence write fault')
    monkeypatch.setattr(writers, 'record_run_transition_in_transaction', fail)
    with pytest.raises(PlatformRepositoryError):
        repo.set_run_state(OWNER, run, 'failed', now=2)
    assert repo.get_run(OWNER, run)['state'] == 'queued' and entries(repo) == []


def test_concurrent_same_state_transitions_have_one_entry(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: repo.set_run_state(OWNER, run, 'waiting_approval', now=2), range(2)))
    assert all(row['state'] == 'waiting_approval' for row in results)
    assert len(entries(repo)) == 1


def test_prechange_platform_pair_backup_restores_artifacts_and_no_extension(tmp_path):
    repo = repository(tmp_path, migrated=False)
    repo.upsert_workspace(OWNER, {'workspace_id': 'home', 'backend': 'directory', 'root_path': str(tmp_path)})
    report = tmp_path / 'report.txt'
    report.write_text('preserved artifact', encoding='utf-8')
    artifact = ArtifactStore(tmp_path / 'artifacts').put_file(OWNER, 'home', report)
    queued(repo)
    migrate(repo, tmp_path)
    repo.set_run_state(OWNER, 'run-one', 'failed', now=2)
    restored = tmp_path / 'restored'
    PlatformBackupService().restore_backup(tmp_path / 'pre-run-inbox', restored)
    old = PlatformRepository(restored / 'platform.db')
    with old._connect() as conn:
        assert inspect_platform_run_inbox_schema(conn, allow_missing=True) is False
    assert old.get_run(OWNER, 'run-one')['state'] == 'queued'
    assert ArtifactStore(restored / 'artifacts').read(OWNER, 'home', artifact['artifact_id']) == b'preserved artifact'
    assert repo.get_run(OWNER, 'run-one')['state'] == 'failed'
    assert json.loads((tmp_path / 'pre-run-inbox/backup.json').read_text())['database']['filename'] == 'platform.db'


def test_real_inbox_reconcile_keeps_read_marker_and_applies_exact_resolution(tmp_path):
    from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository
    repo = repository(tmp_path)
    inbox = WorkbenchInboxRepository(repo.db_path)
    assert inbox.migrate(enabled=True, artifact_root=tmp_path / 'artifacts',
                         backup_root=tmp_path / 'pre-projection')
    run = queued(repo)
    observer = PlatformRunInboxObserver(repo)
    repo.set_run_state(OWNER, run, 'waiting_approval', now=2)
    observed = observer.observe(OWNER, after_cursor=None, limit=32)
    assert observed.source_status == 'ok'
    inbox.reconcile_page(OWNER, 'platform', observed)
    item = inbox.page(OWNER)['items'][0]
    inbox.mark_read(OWNER, item.item_id, 'read-once')
    repo.set_run_state(OWNER, run, 'succeeded', now=3)
    resolution = observer.inspect_occurrence(OWNER, item.occurrence)
    assert resolution.resolutions[0].evidence_digest == item.occurrence.evidence_digest
    inbox.reconcile_page(OWNER, 'platform', resolution, expected_scan_revision=1)
    resolved = inbox.get(OWNER, item.item_id)
    assert resolved.inbox_cursor == item.inbox_cursor
    assert resolved.read_at is not None and resolved.resolved_at is not None
    inbox.reconcile_page(OWNER, 'platform', resolution, expected_scan_revision=2)
    assert inbox.get(OWNER, item.item_id) == resolved


def test_all_observer_methods_use_readonly_query_only_snapshot(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    run = queued(repo)
    repo.set_run_state(OWNER, run, 'waiting_approval', now=2)
    observer = PlatformRunInboxObserver(repo)
    item = observer.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    monkeypatch.setattr(repo, '_connect', lambda: pytest.fail('observer opened a writer connection'))
    original = observer._source_connect
    attempted = []
    def connect():
        conn = original()
        assert conn.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            conn.execute('UPDATE runs SET updated_at=99')
        def authorize(action, arg1, arg2, database, trigger):
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                          sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_DROP_TABLE}:
                attempted.append((action, arg1))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        conn.set_authorizer(authorize)
        return conn
    monkeypatch.setattr(observer, '_source_connect', connect)
    assert observer.observe(OWNER, after_cursor=None, limit=32).source_status == 'ok'
    assert observer.authorize_item(OWNER, item)
    assert observer.inspect_occurrence(OWNER, item).source_status == 'ok'
    assert attempted == []


def test_restored_live_checkpoint_writes_unknown_proof_only_in_restored_copy(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    leased = claim(repo)
    checkpoint = {'version': 1, 'phase': 'ready', 'step': 1, 'transcript': [],
        'usage': {key: 0 for key in ('input_tokens', 'output_tokens', 'total_tokens', 'provider_requests')}}
    repo.save_runtime_checkpoint(OWNER, run, checkpoint,
        lease_id=leased['lease_id'], worker_id='worker', now=3)
    backup = tmp_path / 'checkpoint-backup'
    PlatformBackupService().create_backup(repo.db_path, tmp_path / 'artifacts', backup)
    target = tmp_path / 'checkpoint-restored'
    PlatformBackupService().restore_backup(backup, target)
    restored = PlatformRepository(target / 'platform.db')
    assert restored.get_run(OWNER, run)['state'] == 'unknown'
    assert [row['state'] for row in entries(restored)] == ['running', 'unknown']
    assert [row['state'] for row in entries(repo)] == ['running']
    page = PlatformRunInboxObserver(restored).observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'ok' and page.occurrences[0].notice_class == 'platform_unknown'


def test_raw_sql_state_drift_is_partial_and_never_resolution_proof(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    observer = PlatformRunInboxObserver(repo)
    repo.set_run_state(OWNER, run, 'failed', now=2)
    item = observer.observe(OWNER, after_cursor=None, limit=32).occurrences[0]
    with repo._connect() as conn:
        conn.execute("UPDATE runs SET state='succeeded',updated_at=999 WHERE run_id=?", (run,))
    inspected = observer.inspect_occurrence(OWNER, item)
    assert inspected.source_status == 'partial' and inspected.resolutions == ()
    with repo._connect() as conn:
        conn.execute("UPDATE runs SET state='unknown',updated_at=1000 WHERE run_id=?", (run,))
    observed = observer.observe(OWNER, after_cursor=None, limit=32)
    assert observed.source_status == 'partial' and not observed.occurrences
    assert observed.warning_code == 'evidence_unavailable'
    repo.set_run_state(OWNER, run, 'running', now=1001)
    assert observer.inspect_occurrence(OWNER, item).resolutions
    repo.set_run_state(OWNER, run, 'unknown', now=1002)
    assert observer.observe(OWNER, after_cursor=None, limit=32).source_status == 'ok'


@pytest.mark.parametrize('cursor', ['', 'pr1.invalid', 'wrong-prefix', 3, 'pr1.' + 'a' * 2045])
def test_bad_scan_cursor_is_rejected_before_source_read(tmp_path, monkeypatch, cursor):
    observer = PlatformRunInboxObserver(repository(tmp_path))
    monkeypatch.setattr(observer, '_source_connect', lambda: pytest.fail('bad cursor opened source'))
    with pytest.raises(InboxError, match='invalid_inbox_cursor'):
        observer.observe(OWNER, after_cursor=cursor, limit=32)


def test_scan_cursor_is_bound_to_actor_and_cross_actor_evidence_is_hidden(tmp_path):
    repo = repository(tmp_path)
    run = queued(repo)
    repo.set_run_state(OWNER, run, 'failed', now=2)
    observer = PlatformRunInboxObserver(repo)
    cursor = observer.observe(OWNER, after_cursor=None, limit=1).next_scan_cursor
    with pytest.raises(InboxError, match='invalid_inbox_cursor'):
        observer.observe(OTHER, after_cursor=cursor, limit=32)
    with repo._connect() as conn:
        conn.execute('UPDATE runs SET owner_id=? WHERE run_id=?', (OTHER, run))
        conn.execute('UPDATE conversations SET owner_id=? WHERE conversation_id=?', (OTHER, 'conv-one'))
    page = observer.observe(OTHER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and not page.occurrences


@pytest.mark.parametrize('operation,module', [
    ('claim', 'hub.infrastructure.platform_db_runs'),
    ('requeue', 'hub.infrastructure.platform_db_runs'),
    ('cancel', 'hub.infrastructure.platform_db_runs'),
    ('finish', 'hub.infrastructure.platform_db_runs'),
    ('legacy', 'hub.infrastructure.platform_db_legacy_tasks'),
    ('suspend', 'hub.infrastructure.runtime_checkpoint'),
])
def test_evidence_failure_rolls_back_each_original_writer(tmp_path, monkeypatch, operation, module):
    import importlib
    repo = repository(tmp_path)
    run = queued(repo)
    leased = claim(repo) if operation in {'requeue', 'finish', 'suspend'} else None
    before = repo.get_run(OWNER, run)
    original = entries(repo)
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('injected evidence write fault')
    monkeypatch.setattr(importlib.import_module(module), 'record_run_transition_in_transaction', fail)
    with pytest.raises(PlatformRepositoryError):
        if operation == 'claim':
            claim(repo)
        elif operation == 'requeue':
            repo.requeue_claimed_run(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', now=3)
        elif operation == 'cancel':
            repo.cancel_run(OWNER, run, now=3)
        elif operation == 'finish':
            repo.finish_run(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', state='succeeded', now=3)
        elif operation == 'legacy':
            repo.enqueue_legacy_task(OWNER, run, {'text': 'private'}, now=3)
        else:
            repo.suspend_native_run(OWNER, run, lease_id=leased['lease_id'], worker_id='worker', now=3)
    assert repo.get_run(OWNER, run) == before and entries(repo) == original
    if operation == 'legacy':
        assert repo.get_legacy_task_link(OWNER, run) is None


def test_restore_evidence_fault_never_publishes_or_changes_live_source(tmp_path, monkeypatch):
    from hub.infrastructure import platform_run_inbox
    from hub.infrastructure.platform_backup import BackupError
    repo = repository(tmp_path)
    run = queued(repo)
    leased = claim(repo)
    checkpoint = {'version': 1, 'phase': 'ready', 'step': 1, 'transcript': [],
        'usage': {key: 0 for key in ('input_tokens', 'output_tokens', 'total_tokens', 'provider_requests')}}
    repo.save_runtime_checkpoint(OWNER, run, checkpoint,
        lease_id=leased['lease_id'], worker_id='worker', now=3)
    backup, target = tmp_path / 'fault-backup', tmp_path / 'fault-restored'
    PlatformBackupService().create_backup(repo.db_path, tmp_path / 'artifacts', backup)
    before = repo.get_run(OWNER, run)
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('restore evidence fault')
    monkeypatch.setattr(platform_run_inbox, 'record_run_transition_in_transaction', fail)
    with pytest.raises(BackupError, match='restore_failed'):
        PlatformBackupService().restore_backup(backup, target)
    assert not target.exists() and not list(tmp_path.glob('.fault-restored.*'))
    assert repo.get_run(OWNER, run) == before
