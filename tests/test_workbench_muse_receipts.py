"""Original Muse receipts own W5 proof; recovery is strictly local and read-only."""
import hashlib
import json
import os
import sqlite3
from dataclasses import replace

import pytest

from hub.infrastructure.muse_repository import MuseRepository
from hub.integrations.muse.client import MuseError


@pytest.fixture
def repository(tmp_path):
    repo = MuseRepository(tmp_path / 'muse')
    repo.import_login('owner', [{'name': 'hatch_sess', 'value': 'PRIVATE'}], 'a', 'Public')
    repo.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    return repo


def binding(**changes):
    from hub.infrastructure.muse_workbench_receipts import MuseReceiptBinding
    return replace(MuseReceiptBinding('wmb_' + 'a' * 32, 'muse_send_v1',
                                     hashlib.sha256(b'token').hexdigest(),
                                     hashlib.sha256(b'payload').hexdigest()), **changes)


def claim(repo, proof=None, request='w5_request', values=None):
    return repo.claim('owner', request, 'send', values or {'message': 'hello'}, 'a', '1',
                      workbench_receipt_binding=proof or binding())


def lookup(repo, proof=None, **changes):
    proof = proof or binding()
    values = dict(owner='owner', account_id='a', revision='1', binding_id=proof.binding_id,
                  protocol=proof.protocol, token_digest=proof.token_digest, payload_digest=proof.payload_digest)
    return repo.workbench_receipt_readonly(**(values | changes))


def test_missing_readonly_store_never_initializes(tmp_path, monkeypatch):
    repo = MuseRepository(tmp_path / 'missing')
    monkeypatch.setattr(repo, '_connect', lambda: pytest.fail('lazy RW opener'))
    with pytest.raises(MuseError) as error:
        lookup(repo)
    assert error.value.status == 503
    assert not repo.directory.exists()


def test_source_claim_and_proof_rollback_together(repository):
    import hub.infrastructure.muse_workbench_receipts as module
    original = module.claim_workbench_proof

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('injected after proof')

    from unittest.mock import patch
    with patch.object(module, 'claim_workbench_proof', fail), pytest.raises(RuntimeError):
        claim(repository)
    with sqlite3.connect(repository.path) as conn:
        assert conn.execute('SELECT count(*) FROM receipts').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 0
    assert claim(repository) is None
    repository.finish('owner', 'w5_request', 'confirmed', {'PRIVATE': 'never public'}, 'a', 1)
    assert lookup(repository) == {'state': 'confirmed', 'recovery_state': 'confirmed'}


def test_proof_replay_conflict_and_retained_evidence_loss(repository):
    claim(repository)
    repository.finish('owner', 'w5_request', 'confirmed', {}, 'a', 1)
    assert claim(repository)['state'] == 'confirmed'
    for changed in (binding(payload_digest='b' * 64), binding(binding_id='wmb_' + 'b' * 32)):
        with pytest.raises(MuseError) as error:
            claim(repository, changed)
        assert error.value.status == 409
    with sqlite3.connect(repository.path) as conn:
        conn.execute('DELETE FROM receipts')
    with pytest.raises(MuseError) as error:
        claim(repository)
    assert error.value.status == 410
    with pytest.raises(MuseError) as error:
        lookup(repository)
    assert error.value.status == 410


def test_strict_ro_uses_no_control_or_secret_and_changes_no_rows(repository, monkeypatch):
    claim(repository)
    with sqlite3.connect(repository.path) as conn:
        conn.execute('UPDATE receipts SET created=0')
    before = repository.path.read_bytes()
    calls, statements = [], []
    original = sqlite3.connect

    def connect(path, *args, **kwargs):
        assert isinstance(path, str) and path.endswith('?mode=ro') and kwargs.get('uri') is True
        conn = original(path, *args, **kwargs)
        conn.set_trace_callback(statements.append)
        calls.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, 'connect', connect)
    for name in ('_connect', '_init_schema', 'audit', 'claim', 'finish', '_prune_receipts', 'account_lease'):
        monkeypatch.setattr(repository, name, lambda *a, **k: pytest.fail('forbidden recovery authority'))
    assert lookup(repository) == {'state': 'unknown', 'recovery_state': 'unknown'}
    assert repository.account_metadata_readonly('owner', 'a') == {'account_id': 'a', 'revision': '1', 'label': 'Public'}
    assert repository.list_account_metadata_readonly('owner', limit=100) == {
        'accounts': [{'account_id': 'a', 'revision': '1', 'label': 'Public'}], 'has_more': False}
    assert calls and any(s == 'PRAGMA query_only=ON' for s in statements)
    assert all(s.split()[0].upper() in ('PRAGMA', 'BEGIN', 'SELECT', 'ROLLBACK') for s in statements)
    assert not any('LOGIN' in s.upper() for s in statements)
    assert repository.path.read_bytes() == before
    assert repository._cipher is not None  # existing instance; recovery never needs to decrypt it


@pytest.mark.parametrize('change,status', [({'owner': 'foreign'}, 409), ({'revision': '2'}, 409),
    ({'payload_digest': 'b' * 64}, 409), ({'binding_id': 'wmb_' + 'b' * 32}, 409),
    ({'token_digest': 'b' * 64}, 404)])
def test_exact_owner_revision_and_proof_before_public_recovery(repository, change, status):
    claim(repository)
    with pytest.raises(MuseError) as error:
        lookup(repository, **change)
    assert error.value.status == status


def test_original_approval_request_allows_multiple_tokens_one_source_receipt(repository):
    proof = binding(protocol='muse_decision_v1')
    other = replace(proof, token_digest='b' * 64, payload_digest='c' * 64)
    for item in (proof, other):
        result = repository.claim('owner', 'approval:native:0', 'approval', {'decision': 'deny'}, 'a', '1',
                                  workbench_receipt_binding=item)
        if result is None:
            repository.finish('owner', 'approval:native:0', 'confirmed', {}, 'a', 1)
        else:
            assert result['state'] == 'confirmed'
    with sqlite3.connect(repository.path) as conn:
        assert conn.execute('SELECT count(*) FROM receipts').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 2
    assert lookup(repository, other)['recovery_state'] == 'confirmed'


def test_proof_rows_are_permanent_and_capacity_rejects_new(repository, monkeypatch):
    import hub.infrastructure.muse_workbench_receipts as module
    monkeypatch.setattr(module, 'MAX_PROOFS_PER_ACCOUNT', 1)
    claim(repository)
    with sqlite3.connect(repository.path) as conn:
        for command in ('DELETE FROM workbench_muse_receipt_bindings',
                        'UPDATE workbench_muse_receipt_bindings SET payload_digest=payload_digest'):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(command)
    with pytest.raises(MuseError) as error:
        claim(repository, binding(token_digest='b' * 64), request='second')
    assert error.value.status == 503


def test_readonly_does_not_load_missing_key_or_accept_world_readable_store(repository):
    os.chmod(repository.path, 0o644)
    with pytest.raises(MuseError) as error:
        lookup(repository)
    assert error.value.status == 503


def test_private_backup_contains_prechange_database_and_original_key(repository):
    backup = repository.directory.parent / 'backup'
    assert backup.stat().st_mode & 0o777 == 0o700
    for name in ('muse.db', 'credentials.key', 'manifest.json'):
        assert (backup / name).stat().st_mode & 0o777 == 0o600
    manifest = json.loads((backup / 'manifest.json').read_text())
    for name in ('muse.db', 'credentials.key'):
        assert manifest['sha256'][name] == hashlib.sha256((backup / name).read_bytes()).hexdigest()
    with sqlite3.connect(backup / 'muse.db') as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='muse_workbench_receipt_meta'").fetchone() is None
        from cryptography.fernet import Fernet
        secret = conn.execute('SELECT login FROM accounts').fetchone()[0]
        assert 'PRIVATE' in Fernet((backup / 'credentials.key').read_bytes()).decrypt(secret).decode()
