"""Adversarial checks of private Muse proof migration and original authority."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import sqlite3
import stat
from threading import Barrier

from cryptography.fernet import Fernet
import pytest

from hub.infrastructure.muse_repository import MuseRepository
from hub.infrastructure.muse_workbench_receipts import (
    MuseReceiptBinding, inspect_muse_workbench_receipts,
)
from hub.integrations.muse.client import MuseError

OWNER, ACCOUNT = 'owner@example.test', 'account-1'
BINDING = 'wmb_' + 'a' * 32


@pytest.fixture
def original(tmp_path):
    repository = MuseRepository(tmp_path / 'muse')
    repository.import_login(OWNER, [{'name': 'hatch_sess', 'value': 'fixture-private-login'}], ACCOUNT, 'Public')
    return repository


@pytest.fixture
def migrated(original, tmp_path):
    original.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    return original


def proof(token='client-token', protocol='muse_send_v1', **changes):
    return replace(MuseReceiptBinding(BINDING, protocol, hashlib.sha256(token.encode()).hexdigest(),
                                     hashlib.sha256(b'payload').hexdigest()), **changes)


def claim(repository, binding=None, *, request='source-1', action='send', payload=None):
    return repository.claim(OWNER, request, action, payload or {'message': 'hello'}, ACCOUNT, '1',
                            workbench_receipt_binding=binding or proof())


def lookup(repository, binding=None):
    binding = binding or proof()
    return repository.workbench_receipt_readonly(OWNER, ACCOUNT, '1', binding.binding_id,
        binding.protocol, binding.token_digest, binding.payload_digest)


def snapshot(path):
    with sqlite3.connect(path) as connection:
        return connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall()


def test_missing_optional_private_store_is_not_initialized_even_for_explicit_migration(tmp_path, monkeypatch):
    repository = MuseRepository(tmp_path / 'missing' / 'muse')
    monkeypatch.setattr(repository, '_connect', lambda: pytest.fail('lazy credential/store initializer'))
    assert repository.inspect_workbench_receipts() is False
    with pytest.raises(MuseError) as failure:
        repository.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    assert failure.value.status == 503
    assert not repository.directory.parent.exists() and not (tmp_path / 'backup').exists()


def test_disabled_or_missing_backup_preserves_private_store_exactly(original, tmp_path):
    before = snapshot(original.path), original.path.read_bytes(), (original.directory / 'credentials.key').read_bytes()
    with pytest.raises(MuseError, match='暂时无法核实') as failure:
        original.migrate_workbench_receipts(backup_root=tmp_path / 'backup')
    assert failure.value.code == 'muse_migration_disabled'
    with pytest.raises(MuseError) as failure:
        original.migrate_workbench_receipts(enabled=True)
    assert failure.value.code == 'muse_backup_required'
    assert before == (snapshot(original.path), original.path.read_bytes(), (original.directory / 'credentials.key').read_bytes())
    assert not (tmp_path / 'backup').exists()


def test_prebackup_is_writer_frozen_private_and_really_decryptable(original, tmp_path, monkeypatch):
    backup = tmp_path / 'backup'
    run_backup = original._workbench_backup
    calls = []
    def capture(target):
        with sqlite3.connect(original.path, timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                other.execute('UPDATE accounts SET revision=revision')
        run_backup(target)
        calls.append(target)
    monkeypatch.setattr(original, '_workbench_backup', capture)
    assert original.migrate_workbench_receipts(enabled=True, backup_root=backup) is True
    assert original.migrate_workbench_receipts(enabled=True, backup_root=backup) is False
    assert calls == [backup]
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    manifest = json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))
    assert set(manifest) == {'schema_version', 'sha256'}
    for name in ('muse.db', 'credentials.key', 'manifest.json'):
        assert stat.S_IMODE((backup / name).stat().st_mode) == 0o600
    with sqlite3.connect(backup / 'muse.db') as connection:
        assert inspect_muse_workbench_receipts(connection, allow_missing=True) is False
        encrypted = connection.execute('SELECT login FROM accounts WHERE owner=? AND account_id=?', (OWNER, ACCOUNT)).fetchone()[0]
        cookies = json.loads(Fernet((backup / 'credentials.key').read_bytes()).decrypt(encrypted))
        assert cookies == [{'name': 'hatch_sess', 'value': 'fixture-private-login'}]
    for name in ('muse.db', 'credentials.key'):
        assert manifest['sha256'][name] == hashlib.sha256((backup / name).read_bytes()).hexdigest()
    assert b'fixture-private-login' not in (backup / 'manifest.json').read_bytes()


def test_failed_backup_prevents_any_private_domain_ddl(original, tmp_path, monkeypatch):
    before = snapshot(original.path)
    def fail(target):
        raise OSError('PRIVATE_PATH_OR_CREDENTIAL')
    monkeypatch.setattr(original, '_workbench_backup', fail)
    with pytest.raises(MuseError) as failure:
        original.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    assert failure.value.status == 503 and 'PRIVATE' not in str(failure.value)
    assert snapshot(original.path) == before


def test_mid_ddl_failure_rolls_back_every_proof_object_and_keeps_restore_point(original, tmp_path, monkeypatch):
    run_connect = sqlite3.connect
    class FaultingConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            result = super().execute(sql, *args, **kwargs)
            if sql.startswith('CREATE INDEX idx_muse_workbench_proof_source'):
                raise sqlite3.OperationalError('PRIVATE_PATH')
            return result
    def connect(database, *args, **kwargs):
        if isinstance(database, str) and database.endswith('?mode=rw'):
            kwargs['factory'] = FaultingConnection
        return run_connect(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', connect)
    with pytest.raises(MuseError) as failure:
        original.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    assert failure.value.code == 'muse_migration_failed'
    with run_connect(original.path) as connection:
        assert inspect_muse_workbench_receipts(connection, allow_missing=True) is False
    with run_connect(tmp_path / 'backup' / 'muse.db') as connection:
        assert inspect_muse_workbench_receipts(connection, allow_missing=True) is False


def test_migration_rechecks_future_schema_after_preflight_before_backup(original, tmp_path, monkeypatch):
    run_connect = sqlite3.connect
    raced = []
    def connect(database, *args, **kwargs):
        if isinstance(database, str) and database.endswith('?mode=rw') and not raced:
            with run_connect(original.path) as other:
                other.execute('CREATE TABLE muse_workbench_future(private TEXT)')
            raced.append(True)
        return run_connect(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', connect)
    with pytest.raises(MuseError) as failure:
        original.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    assert failure.value.code == 'muse_schema_unsupported' and raced == [True]
    assert not (tmp_path / 'backup').exists()


@pytest.mark.parametrize('marker', ['future_object', 'partial_marker'])
def test_legacy_private_initializer_rejects_future_domain_before_its_baseline_ddl(tmp_path, marker):
    path = tmp_path / 'muse.db'
    with sqlite3.connect(path) as connection:
        if marker == 'future_object':
            connection.execute('CREATE TABLE muse_workbench_future(private TEXT)')
        else:
            connection.execute('CREATE TABLE muse_workbench_receipt_meta(singleton INTEGER PRIMARY KEY,'
                               'schema_version INTEGER NOT NULL,minimum_reader_version INTEGER NOT NULL)')
            connection.execute('INSERT INTO muse_workbench_receipt_meta VALUES(1,1,2)')
        connection.commit()
        statements = []
        connection.set_trace_callback(statements.append)
        with pytest.raises(MuseError) as failure:
            MuseRepository._init_schema(connection)
        assert failure.value.code == 'muse_schema_unsupported'
        assert not any(sql.lstrip().upper().startswith(('CREATE', 'ALTER', 'INSERT', 'UPDATE', 'DELETE')) for sql in statements)
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='accounts'").fetchone() is None


def test_receipt_lookup_and_metadata_work_without_key_or_decryption(migrated, monkeypatch):
    claim(migrated)
    migrated.finish(OWNER, 'source-1', 'confirmed', {'private': 'source-result'}, ACCOUNT, 1)
    key = migrated.directory / 'credentials.key'
    key.rename(migrated.directory / 'credentials.key.saved')
    fresh = MuseRepository(migrated.directory)
    monkeypatch.setattr(fresh, '_connect', lambda: pytest.fail('lazy RW or decryption path'))
    monkeypatch.setattr(Fernet, 'decrypt', lambda *a, **k: pytest.fail('credential decryption'))
    assert fresh._cipher is None
    assert fresh.inspect_workbench_receipts() is True
    assert fresh.account_metadata_readonly(OWNER, ACCOUNT) == {'account_id': ACCOUNT, 'revision': '1', 'label': 'Public'}
    assert lookup(fresh) == {'state': 'confirmed', 'recovery_state': 'confirmed'}
    assert not key.exists() and fresh._cipher is None


@pytest.mark.parametrize('mode', ['symlink_db', 'public_db', 'public_directory', 'symlink_key', 'public_key'])
def test_private_file_contract_is_enforced_before_backup(migrated, tmp_path, mode):
    repository = MuseRepository(migrated.directory)
    key = migrated.directory / 'credentials.key'
    if mode == 'symlink_db':
        migrated.path.rename(migrated.directory / 'database.saved')
        migrated.path.symlink_to(migrated.directory / 'database.saved')
    elif mode == 'public_db':
        migrated.path.chmod(0o644)
    elif mode == 'public_directory':
        migrated.directory.chmod(0o755)
    elif mode == 'symlink_key':
        key.rename(migrated.directory / 'key.saved')
        key.symlink_to(migrated.directory / 'key.saved')
    elif mode == 'public_key':
        key.chmod(0o644)
    with pytest.raises(MuseError):
        repository._workbench_backup(tmp_path / 'unsafe-backup')
    assert not (tmp_path / 'unsafe-backup').exists()


@pytest.mark.parametrize('key_bytes', [b'!' * 44, Fernet.generate_key()])
def test_migration_requires_backup_key_that_decrypts_existing_login(original, tmp_path, key_bytes):
    # A complete backup with an unusable key cannot be a migration restore point.
    (original.directory / 'credentials.key').write_bytes(key_bytes)
    with pytest.raises(MuseError) as failure:
        original.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    assert failure.value.status == 503
    with sqlite3.connect(original.path) as connection:
        assert inspect_muse_workbench_receipts(connection, allow_missing=True) is False


def test_retained_approval_proof_blocks_new_token_after_original_evidence_loss(migrated):
    first = proof(protocol='muse_decision_v1')
    assert claim(migrated, first, request='approval:native:0', action='approval', payload={'decision': 'deny'}) is None
    migrated.finish(OWNER, 'approval:native:0', 'confirmed', {}, ACCOUNT, 1)
    with sqlite3.connect(migrated.path) as connection:
        # Simulate source receipt+tombstone compaction; immutable proof remains.
        connection.execute('DELETE FROM receipts WHERE owner=? AND account_id=?', (OWNER, ACCOUNT))
        connection.execute('DELETE FROM receipt_tombstones WHERE owner=? AND account_id=?', (OWNER, ACCOUNT))
    second = proof('another-external-token', protocol='muse_decision_v1', payload_digest='b' * 64)
    with pytest.raises(MuseError) as failure:
        claim(migrated, second, request='approval:native:0', action='approval', payload={'decision': 'deny'})
    assert failure.value.status == 410
    with sqlite3.connect(migrated.path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] == 0
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 1


def test_concurrent_same_proof_uses_one_original_receipt(migrated):
    barrier = Barrier(2)
    def run():
        repository = MuseRepository(migrated.directory)
        repository._DISPATCH_WAIT_SECONDS = 0
        barrier.wait(timeout=5)
        return claim(repository)
    with ThreadPoolExecutor(max_workers=2) as executor:
        values = list(executor.map(lambda _: run(), range(2)))
    assert values.count(None) == 1
    assert [value for value in values if value is not None] == [{'request_id': 'source-1', 'state': 'dispatching', 'result': {}}]
    with sqlite3.connect(migrated.path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] == 1
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 1


def test_existing_legacy_callers_need_no_proof_migration(original):
    assert original.inspect_workbench_receipts() is False
    assert original.claim(OWNER, 'legacy-1', 'send', {'message': 'hello'}, ACCOUNT, '1') is None
    original.finish(OWNER, 'legacy-1', 'confirmed', {'ok': True}, ACCOUNT, 1)
    result = original.claim(OWNER, 'legacy-1', 'send', {'message': 'hello'}, ACCOUNT, '1')
    assert result == {'request_id': 'legacy-1', 'state': 'confirmed', 'result': {'ok': True}}
    assert original.inspect_workbench_receipts() is False


def test_new_approval_token_cannot_rebind_original_source_to_different_session_binding(migrated):
    first = proof(protocol='muse_decision_v1')
    claim(migrated, first, request='approval:native:0', action='approval', payload={'decision': 'deny'})
    migrated.finish(OWNER, 'approval:native:0', 'confirmed', {}, ACCOUNT, 1)
    alternate_binding = proof('different-client-token', protocol='muse_decision_v1', binding_id='wmb_' + 'b' * 32)
    with pytest.raises(MuseError) as failure:
        claim(migrated, alternate_binding, request='approval:native:0', action='approval', payload={'decision': 'deny'})
    assert failure.value.status == 409
    with sqlite3.connect(migrated.path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 1


def test_approval_fanin_replays_original_tombstone_and_never_dispatches_twice(migrated):
    first = proof(protocol='muse_decision_v1')
    claim(migrated, first, request='approval:native:0', action='approval', payload={'decision': 'deny'})
    migrated.finish(OWNER, 'approval:native:0', 'confirmed', {}, ACCOUNT, 1)
    with sqlite3.connect(migrated.path) as connection:
        connection.execute('UPDATE receipts SET created=0')
    second = proof('second-client-token', protocol='muse_decision_v1', payload_digest='c' * 64)
    assert claim(migrated, second, request='approval:native:0', action='approval', payload={'decision': 'deny'})['state'] == 'confirmed'
    assert lookup(migrated, second)['state'] == 'confirmed'
    with sqlite3.connect(migrated.path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] == 0
        assert connection.execute('SELECT COUNT(*) FROM receipt_tombstones').fetchone()[0] == 1
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 2


def test_concurrent_approval_tokens_share_one_original_dispatch(migrated):
    barrier = Barrier(2)
    def run(token):
        repository = MuseRepository(migrated.directory)
        repository._DISPATCH_WAIT_SECONDS = 0
        barrier.wait(timeout=5)
        return claim(repository, proof(token, protocol='muse_decision_v1'), request='approval:native:0',
                     action='approval', payload={'decision': 'deny'})
    with ThreadPoolExecutor(max_workers=2) as executor:
        values = list(executor.map(run, ('one', 'two')))
    assert values.count(None) == 1
    assert [value for value in values if value is not None][0]['state'] == 'dispatching'
    with sqlite3.connect(migrated.path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] == 1
        assert connection.execute('SELECT COUNT(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 2


def test_proof_capacity_spans_connection_revisions_and_does_not_evict(migrated, monkeypatch):
    import hub.infrastructure.muse_workbench_receipts as module
    monkeypatch.setattr(module, 'MAX_PROOFS_PER_ACCOUNT', 1)
    claim(migrated)
    migrated.finish(OWNER, 'source-1', 'confirmed', {}, ACCOUNT, 1)
    migrated.import_login(OWNER, [{'name': 'hatch_sess', 'value': 'new-login'}], ACCOUNT, 'New')
    with pytest.raises(MuseError) as failure:
        migrated.claim(OWNER, 'source-2', 'send', {'message': 'new'}, ACCOUNT, '2',
                       workbench_receipt_binding=proof('second-client-token'))
    assert failure.value.status == 503
    with sqlite3.connect(migrated.path) as connection:
        assert connection.execute('SELECT connection_revision,source_request_id FROM workbench_muse_receipt_bindings').fetchall() == [(1, 'source-1')]
        assert connection.execute('SELECT request_id FROM receipts').fetchall() == [('source-1',)]


@pytest.mark.parametrize('mutation', [
    'UPDATE muse_workbench_receipt_meta SET minimum_reader_version=2',
    'UPDATE muse_workbench_receipt_meta SET schema_version=2',
    'DELETE FROM muse_workbench_receipt_meta',
    'DROP INDEX idx_muse_workbench_proof_source',
    'DROP TRIGGER muse_workbench_proof_no_delete',
])
def test_installed_private_drift_rejected_by_metadata_and_migration_before_backup(migrated, tmp_path, mutation):
    with sqlite3.connect(migrated.path) as connection:
        connection.execute(mutation)
    fresh = MuseRepository(migrated.directory)
    with pytest.raises(MuseError) as failure:
        fresh.inspect_workbench_receipts()
    assert failure.value.code == 'muse_schema_unsupported'
    with pytest.raises(MuseError) as failure:
        fresh.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'must-not-backup')
    assert failure.value.code == 'muse_schema_unsupported'
    assert not (tmp_path / 'must-not-backup').exists()
