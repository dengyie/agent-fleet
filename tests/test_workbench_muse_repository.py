"""Bounded Muse metadata storage is optional, transactional and replay safe."""
import hashlib
import sqlite3

import pytest

from hub.domain.workbench_muse import MuseWorkbenchError
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.platform_db_workbench_muse import (
    WorkbenchMuseRepository,
    inspect_workbench_muse_schema, migrate_platform_muse,
)

OWNER = 'owner@example.test'
OTHER = 'other@example.test'
NOW = 1796169600.0
DIGEST = hashlib.sha256(b'payload').hexdigest()


@pytest.fixture
def store(tmp_path):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    return platform, artifacts, tmp_path / 'backup'


def migrate(store):
    return migrate_platform_muse(store[0], enabled=True, artifact_root=store[1], backup_root=store[2])


@pytest.fixture
def repository(store):
    migrate(store)
    return WorkbenchMuseRepository(store[0].db_path, clock=lambda: NOW)


def observation(*ids, timestamp='2026-12-02T00:00:00Z'):
    return {'items': [{'upstream_session_id': value, 'display_name': 'Public ' + value,
                      'activity_at': None, 'activity_state': 'unknown'} for value in ids],
            'source_status': 'partial', 'warning_codes': ['upstream_pagination_unverified'],
            'observed_at': timestamp, 'complete': False}


def refresh(repository, *ids, account='account-1', revision='1', request='req-1'):
    claim = repository.claim_refresh(OWNER, account, revision, request, DIGEST)
    return repository.complete_refresh(OWNER, account, revision, request, DIGEST,
                                       claim['generation'], observation(*ids))


def test_optional_construction_and_disabled_migration_do_no_io(tmp_path):
    path = tmp_path / 'missing' / 'platform.db'
    repository = WorkbenchMuseRepository(path)
    assert repository.inspect() is False
    with pytest.raises(MuseWorkbenchError, match='muse_migration_disabled'):
        migrate_platform_muse(PlatformRepository(path))
    assert not path.parent.exists()


def test_explicit_migration_freezes_backup_and_is_idempotent(store, monkeypatch):
    seen = []
    original = PlatformBackupService._create_backup_under_barrier

    def backup(service, db, artifacts, target):
        with sqlite3.connect(db, timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                other.execute("UPDATE meta SET value=value WHERE key='schema_version'")
        seen.append(target)
        return original(service, db, artifacts, target)

    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', backup)
    assert migrate(store) is True
    assert migrate(store) is False
    assert seen == [store[2]]
    with sqlite3.connect(store[2] / 'platform.db') as connection:
        assert inspect_workbench_muse_schema(connection, allow_missing=True) is False
    restored = store[2].parent / 'restored'
    PlatformBackupService().restore_backup(store[2], restored)
    with sqlite3.connect(restored / 'platform.db') as connection:
        assert inspect_workbench_muse_schema(connection, allow_missing=True) is False


@pytest.mark.parametrize('damage', [
    'CREATE TABLE workbench_muse_future(secret TEXT)',
    'CREATE TABLE workbench_muse_schema_meta(singleton INTEGER,schema_version INTEGER,minimum_reader_version INTEGER)',
])
def test_partial_future_schema_rejected_before_backup(store, damage):
    with sqlite3.connect(store[0].db_path) as connection:
        connection.execute(damage)
    with pytest.raises(MuseWorkbenchError, match='muse_schema_unsupported'):
        migrate(store)
    assert not store[2].exists()


def test_migration_rechecks_schema_after_writer_admission(store, monkeypatch):
    original = store[0]._connect

    def raced():
        with sqlite3.connect(store[0].db_path) as other:
            other.execute('CREATE TABLE workbench_muse_future(secret TEXT)')
        return original()

    monkeypatch.setattr(store[0], '_connect', raced)
    with pytest.raises(MuseWorkbenchError, match='muse_schema_unsupported'):
        migrate(store)
    assert not store[2].exists()


@pytest.mark.parametrize('fault', ['backup', 'ddl'])
def test_failed_backup_or_interrupted_ddl_preserves_no_partial_domain(store, monkeypatch, fault):
    import hub.infrastructure.platform_db_workbench_muse as module

    def fail_backup(*args):
        raise OSError('PRIVATE_CREDENTIAL')

    def fail_ddl(connection):
        connection.execute('CREATE TABLE workbench_muse_fault(secret TEXT)')
        raise sqlite3.OperationalError('PRIVATE_CREDENTIAL')

    if fault == 'backup':
        monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', fail_backup)
    else:
        monkeypatch.setattr(module, 'apply_workbench_muse_schema', fail_ddl)
    with pytest.raises(MuseWorkbenchError) as error:
        migrate(store)
    assert 'PRIVATE' not in str(error.value)
    with sqlite3.connect(store[0].db_path) as connection:
        assert inspect_workbench_muse_schema(connection, allow_missing=True) is False
    if fault == 'ddl':
        assert PlatformBackupService().inspect_backup(store[2])['platform_schema_version'] == 3


@pytest.mark.parametrize('damage', [
    'DROP INDEX idx_workbench_muse_catalog_owner_account_cursor',
    'DROP TRIGGER workbench_muse_bindings_no_update',
    'UPDATE workbench_muse_schema_meta SET minimum_reader_version=2',
    'DELETE FROM workbench_muse_schema_meta',
    'CREATE TRIGGER unexpected_muse_trigger AFTER INSERT ON workbench_muse_catalog BEGIN SELECT 1; END',
])
def test_inspection_rejects_structural_drift(repository, damage):
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute(damage)
    with pytest.raises(MuseWorkbenchError, match='muse_schema_unsupported'):
        repository.inspect()


def test_binding_is_immutable_owner_and_account_revision_scoped(repository):
    refresh(repository, 'same-upstream')
    refresh(repository, 'same-upstream', account='account-2', request='req-2')
    repository.clock = lambda: NOW + 30
    refresh(repository, 'same-upstream', revision='2', request='req-3')
    first = repository.page(OWNER, 'account-1', '1')['items'][0]
    second = repository.page(OWNER, 'account-2', '1')['items'][0]
    third = repository.page(OWNER, 'account-1', '2')['items'][0]
    assert len({row['binding_id'] for row in (first, second, third)}) == 3
    binding = repository.get_binding(OWNER, first['binding_id'])
    assert binding.account_id == 'account-1' and binding.connection_revision == '1'
    assert repository.get_binding(OTHER, first['binding_id']) is None
    for query, value in [('UPDATE workbench_muse_bindings SET account_id=? WHERE binding_id=?', 'new'),
                         ('DELETE FROM workbench_muse_bindings WHERE owner_id=? AND binding_id=?', OWNER)]:
        with sqlite3.connect(repository.db_path) as connection:
            with pytest.raises(sqlite3.IntegrityError, match='immutable'):
                connection.execute(query, (value, binding.binding_id))


def test_refresh_claim_replay_conflict_and_durable_inflight_limit(repository):
    first = repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)
    assert first == {'generation': 1, 'state': 'refreshing',
                     'request_id_digest': hashlib.sha256(b'req-1').hexdigest(), 'claimed': True}
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST) == {**first, 'claimed': False}
    for account, revision, digest in [('account-1', '1', 'a' * 64), ('account-2', '1', DIGEST), ('account-1', '2', DIGEST)]:
        with pytest.raises(MuseWorkbenchError) as error:
            repository.claim_refresh(OWNER, account, revision, 'req-1', digest)
        assert error.value.status == 409
    with pytest.raises(MuseWorkbenchError) as error:
        WorkbenchMuseRepository(repository.db_path, clock=lambda: NOW + 31).claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)
    assert error.value.status == 409


def test_rate_limit_completion_replay_and_explicit_stale_recovery(repository):
    result = refresh(repository, 's1')
    assert result['state'] == 'partial' and not result['claimed']
    with pytest.raises(MuseWorkbenchError) as error:
        repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)
    assert error.value.status == 429
    repository.clock = lambda: NOW + 30
    second = repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)
    assert second['generation'] == 2
    # RO GET never times out/reaps abandoned refresh evidence.
    repository.clock = lambda: NOW + 121
    repository.page(OWNER, 'account-1', '1')
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)['state'] == 'refreshing'
    recovered = repository.claim_refresh(OWNER, 'account-1', '1', 'req-3', DIGEST)
    assert recovered['generation'] == 3
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)['state'] == 'unavailable'
    stale_completion = repository.complete_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST, 2, observation('late'))
    assert stale_completion['state'] == 'unavailable'
    assert len(repository.page(OWNER, 'account-1', '1')['items']) == 1


def test_metadata_page_snapshot_is_insertion_stable_and_missing_source_never_deletes(repository):
    refresh(repository, *('s' + str(index) for index in range(60)))
    page = repository.page(OWNER, 'account-1', '1', limit=16)
    assert len(page['items']) == 16 and page['has_more']
    assert set(page['items'][0]) == {'binding_id', 'display_name', 'activity_at', 'activity_state', 'source_status'}
    assert 'upstream_pagination_unverified' in page['warning_codes']
    repository.clock = lambda: NOW + 31
    refresh(repository, 'new', request='req-2')
    old = repository.page(OWNER, 'account-1', '1', limit=50, snapshot=page['snapshot'], before=page['next_before'])
    assert len(old['items']) == 44 and not old['has_more']
    assert repository.page(OWNER, 'account-1', '1', limit=50)['snapshot'] > page['snapshot']
    assert repository.page(OTHER, 'account-1', '1')['items'] == []
    repository.clock = lambda: NOW + 100
    assert 'catalog_stale' in repository.page(OWNER, 'account-1', '1')['warning_codes']
    with sqlite3.connect(repository.db_path) as connection:
        plan = str(connection.execute('EXPLAIN QUERY PLAN SELECT catalog_cursor FROM workbench_muse_catalog '
            'INDEXED BY idx_workbench_muse_catalog_owner_account_cursor WHERE owner_id=? AND account_id=? '
            'AND connection_revision=? AND catalog_cursor<=? ORDER BY catalog_cursor DESC LIMIT 50',
            (OWNER, 'account-1', '1', page['snapshot'])).fetchall())
        assert 'idx_workbench_muse_catalog_owner_account_cursor' in plan and 'SEARCH' in plan


@pytest.mark.parametrize('invalid', [
    {'complete': True}, {'source_status': 'ok'}, {'warning_codes': ['PRIVATE_PATH']},
    {'items': [{'upstream_session_id': 's1', 'body': 'secret'}]},
    {'items': [{'upstream_session_id': 's1', 'display_name': 'x', 'activity_at': None, 'activity_state': 'unknown'}] * 201},
])
def test_untrusted_observation_rejected_without_changing_claim(repository, invalid):
    claim = repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)
    with pytest.raises(MuseWorkbenchError):
        repository.complete_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST, 1, {**observation('s1'), **invalid})
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST) == {**claim, 'claimed': False}
    assert repository.page(OWNER, 'account-1', '1')['items'] == []


def test_catalog_and_terminal_receipt_rollback_together_after_fault(repository):
    repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)
    with sqlite3.connect(repository.db_path) as connection:
        # Deliberate data fault without schema drift: poison a valid bounded row.
        connection.execute('INSERT INTO workbench_muse_bindings VALUES(?,?,?,?,?,?,?)',
            ('wmb_' + 'f' * 32, OWNER, 'account-1', '1', 's2', 1, 'invalid-timestamp'))
    with pytest.raises(MuseWorkbenchError):
        repository.complete_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST, 1, observation('s1', 's2'))
    assert repository.page(OWNER, 'account-1', '1')['items'] == []
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)['state'] == 'refreshing'


def test_per_revision_capacity_rejects_atomically_without_eviction(repository):
    refresh(repository, *('s' + str(index) for index in range(200)))
    repository.clock = lambda: NOW + 30
    repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)
    with pytest.raises(MuseWorkbenchError, match='muse_catalog_capacity'):
        repository.complete_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST, 2, observation('new'))
    with sqlite3.connect(repository.db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_bindings').fetchone()[0] == 200
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_catalog').fetchone()[0] == 200
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)['state'] == 'refreshing'


def test_reads_are_real_readonly_and_never_hydrate_private_source_identity(repository, monkeypatch):
    refresh(repository, 'private-upstream')
    original = sqlite3.connect
    seen = []

    def connect(database, *args, **kwargs):
        assert kwargs.get('uri') is True and str(database).endswith('?mode=ro')
        connection = original(database, *args, **kwargs)
        def trace(sql):
            seen.append(sql)
            assert not sql.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE', 'CREATE'))
        connection.set_trace_callback(trace)
        return connection

    monkeypatch.setattr(sqlite3, 'connect', connect)
    assert repository.inspect()
    assert repository.page(OWNER, 'account-1', '1')['items']
    assert any('query_only' in sql.lower() for sql in seen)
    catalog_sql = [sql for sql in seen if 'SELECT' in sql.upper() and 'workbench_muse_catalog' in sql and 'sqlite_master' not in sql]
    assert all('upstream_session_id' not in sql for sql in catalog_sql)


def test_concurrent_claims_share_original_generation_and_only_one_dispatch(repository):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    def claim():
        barrier.wait(timeout=5)
        return WorkbenchMuseRepository(repository.db_path, clock=lambda: NOW).claim_refresh(
            OWNER, 'account-1', '1', 'req-1', DIGEST)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = list(executor.map(lambda _: claim(), range(2)))
    assert first['generation'] == second['generation'] == 1
    assert sorted([first['claimed'], second['claimed']]) == [False, True]
    with sqlite3.connect(repository.db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_refresh_receipts').fetchone()[0] == 1


def test_owner_account_and_receipt_caps_reject_new_claims_but_allow_replay(repository, monkeypatch):
    import hub.infrastructure.platform_db_workbench_muse as module

    monkeypatch.setattr(module, 'MAX_ACCOUNTS_PER_OWNER', 1)
    monkeypatch.setattr(module, 'MAX_REFRESH_RECEIPTS_PER_OWNER', 2)
    refresh(repository, 's1')
    with pytest.raises(MuseWorkbenchError, match='muse_account_capacity'):
        repository.claim_refresh(OWNER, 'account-2', '1', 'req-2', DIGEST)
    repository.clock = lambda: NOW + 30
    refresh(repository, 's2', request='req-2')
    repository.clock = lambda: NOW + 60
    with pytest.raises(MuseWorkbenchError, match='muse_refresh_capacity'):
        repository.claim_refresh(OWNER, 'account-1', '1', 'req-3', DIGEST)
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)['state'] == 'partial'


def test_retained_binding_owner_cap_spans_revisions_and_never_repoints(repository, monkeypatch):
    import hub.infrastructure.platform_db_workbench_muse as module

    monkeypatch.setattr(module, 'MAX_BINDINGS_PER_OWNER', 2)
    refresh(repository, 's1', 's2')
    old = repository.page(OWNER, 'account-1', '1')['items']
    repository.clock = lambda: NOW + 30
    repository.claim_refresh(OWNER, 'account-1', '2', 'req-2', DIGEST)
    with pytest.raises(MuseWorkbenchError, match='muse_catalog_capacity'):
        repository.complete_refresh(OWNER, 'account-1', '2', 'req-2', DIGEST, 1, observation('s1'))
    assert repository.page(OWNER, 'account-1', '1')['items'] == old
    assert repository.page(OWNER, 'account-1', '2')['items'] == []


@pytest.mark.parametrize('value', ['["catalog_stale","catalog_stale"]', ' ["catalog_stale"]', '[[]]', 'x' * 513])
def test_warning_storage_is_canonical_bounded_json_allowlist(repository, value):
    refresh(repository, 's1')
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute('UPDATE workbench_muse_refresh_state SET warning_code=?', (value,))
    with pytest.raises(MuseWorkbenchError, match='muse_record_invalid'):
        repository.page(OWNER, 'account-1', '1')


def test_duplicate_observation_warnings_rejected_without_finalizing_claim(repository):
    repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)
    invalid = {**observation('s1'), 'warning_codes': ['catalog_stale', 'catalog_stale']}
    with pytest.raises(MuseWorkbenchError, match='invalid_muse_observation'):
        repository.complete_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST, 1, invalid)
    assert repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)['state'] == 'refreshing'


def test_missing_inflight_receipt_fails_closed_instead_of_superseding_it(repository):
    repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute('DELETE FROM workbench_muse_refresh_receipts')
    repository.clock = lambda: NOW + 100
    with pytest.raises(MuseWorkbenchError, match='muse_record_invalid'):
        repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)


def test_catalog_cannot_alias_another_owner_binding(repository):
    refresh(repository, 's1')
    with sqlite3.connect(repository.db_path) as connection:
        target = connection.execute('SELECT binding_id FROM workbench_muse_catalog').fetchone()[0]
        connection.execute('INSERT INTO workbench_muse_catalog(binding_id,owner_id,account_id,connection_revision,'
                           'display_name,activity_state,refreshed_at,source_status) VALUES(?,?,?,?,?,?,?,?)',
                           ('wmb_' + 'f' * 32, OTHER, 'account-1', '1', 'foreign', 'unknown', '2026-12-02T00:00:00Z', 'partial'))
        connection.execute('UPDATE workbench_muse_catalog SET owner_id=? WHERE binding_id=?', (OTHER, target))
    with pytest.raises(MuseWorkbenchError, match='muse_record_invalid'):
        repository.page(OTHER, 'account-1', '1')


def test_migration_requires_backup_paths_before_any_schema_write(store):
    with pytest.raises(MuseWorkbenchError, match='muse_backup_required'):
        migrate_platform_muse(store[0], enabled=True)
    with sqlite3.connect(store[0].db_path) as connection:
        assert inspect_workbench_muse_schema(connection, allow_missing=True) is False


def test_actual_mid_completion_write_fault_rolls_back_binding_catalog_and_receipt(repository, monkeypatch):
    repository.claim_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST)
    original = repository._connect
    seen = []
    class FaultingConnection:
        def __init__(self, connection):
            self.connection = connection
        def execute(self, sql, parameters=()):
            cursor = self.connection.execute(sql, parameters)
            if sql.startswith('INSERT INTO workbench_muse_catalog('):
                seen.append('catalog_inserted')
                raise sqlite3.OperationalError('PRIVATE_PATH')
            return cursor
        def __getattr__(self, name):
            return getattr(self.connection, name)
    def connect(*, read_only=False):
        connection = original(read_only=read_only)
        return connection if read_only else FaultingConnection(connection)
    monkeypatch.setattr(repository, '_connect', connect)
    with pytest.raises(MuseWorkbenchError, match='muse_store_unavailable') as error:
        repository.complete_refresh(OWNER, 'account-1', '1', 'req-1', DIGEST, 1, observation('s1'))
    assert 'PRIVATE' not in str(error.value)
    assert seen == ['catalog_inserted']
    with sqlite3.connect(repository.db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_bindings').fetchone()[0] == 0
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_catalog').fetchone()[0] == 0
        assert connection.execute('SELECT state FROM workbench_muse_refresh_receipts').fetchone()[0] == 'refreshing'


def test_unavailable_result_retains_catalog_without_promoting_to_complete(repository):
    refresh(repository, 's1')
    repository.clock = lambda: NOW + 30
    claim = repository.claim_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST)
    result = repository.complete_refresh(OWNER, 'account-1', '1', 'req-2', DIGEST, claim['generation'], {
        'items': [], 'source_status': 'unavailable', 'warning_codes': ['upstream_unavailable'],
        'observed_at': '2026-12-02T00:00:30Z', 'complete': False})
    assert result['state'] == 'unavailable'
    page = repository.page(OWNER, 'account-1', '1')
    assert len(page['items']) == 1 and page['source_status'] == 'unavailable'
    assert page['warning_codes'] == ['upstream_unavailable', 'upstream_pagination_unverified']


@pytest.mark.parametrize('method,args,kwargs', [
    ('page', (OWNER, 'account-1', '1'), {'limit': True}),
    ('page', (OWNER, 'account-1', '1'), {'limit': 51}),
    ('page', (OWNER, 'account-1', '1'), {'before': 1}),
    ('page', (OWNER, 'account-1', '01'), {}),
    ('page', (OWNER, 'account-1', '1'), {'snapshot': True}),
    ('get_binding', (OWNER, 'raw-upstream-id'), {}),
])
def test_invalid_read_arguments_are_rejected_before_sqlite(repository, monkeypatch, method, args, kwargs):
    def no_connect(**options):
        raise AssertionError('invalid arguments reached storage')
    monkeypatch.setattr(repository, '_connect', no_connect)
    with pytest.raises(MuseWorkbenchError):
        getattr(repository, method)(*args, **kwargs)
