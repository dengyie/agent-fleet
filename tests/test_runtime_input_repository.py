"""Real SQLite evidence for optional runtime-input admission and recovery."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
import hashlib
import json
import sqlite3

import pytest

from fleet_core.runtime_input import InterruptOutcome, RuntimeInputError, SteeringOutcome
from hub.domain.runtime_input import (
    RuntimeCompletionEvidence, RuntimeInputScope, RuntimeObservation,
)
from hub.infrastructure import runtime_input_schema as schema
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository


GEN = 'rig_' + 'a' * 64
KEY = bytes(range(32))


def scope(**changes):
    return replace(RuntimeInputScope('owner', 'runner_one', 'm1', 'a1', True, True,
        GEN, 'b' * 64, capabilities=('steer', 'interrupt'),
        account_digest='c' * 64, workspace_digest='d' * 64), **changes)


def observed(**changes):
    return replace(RuntimeObservation(machine_id='m1', session_id='runner_one',
        attempt_id='a1', node_boot_id='boot1', sequence=1, runtime_generation=GEN,
        target_digest='b' * 64, account_digest='c' * 64, workspace_digest='d' * 64,
        capabilities=('steer', 'interrupt'), runtime_protocol='fixture',
        protocol_version='1.0'), **changes)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / 'supervisor' / 'commands.db'
    SupervisorCommandRepository(path).init()
    clock = [1000.]
    repo = RuntimeInputRepository(path, key=KEY, clock=lambda: clock[0])
    repo.migrate(enabled=True, backup_root=tmp_path / 'backup')
    repo.observe('m1', (observed(),))
    return repo, clock


def enqueue(conn, target, operation, payload, request_id):
    command_id = 'cmd_' + request_id
    wire = {'command_id': command_id,
        'action': {'steer': 'steer_native_turn', 'interrupt': 'interrupt_native_turn'}[operation],
        'target': {'machine_id': target.machine_id, 'session_id': target.session_id,
                   'attempt_id': target.attempt_id},
        'payload': dict(payload), 'signature': 'fixture-signature'}
    conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,'
        'action,nonce,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?)',
        (command_id, target.machine_id, target.session_id, target.attempt_id,
         wire['action'], request_id, json.dumps(wire), 1000, 1100, 'queued'))
    return wire


def submit(repo, *, target=None, token='token-1', text='继续 🌲', operation='steer', callback=enqueue):
    return repo.submit(target or scope(), operation, token,
        text if operation == 'steer' else None, GEN, callback)


def test_atomic_outbox_failure_rolls_back_operation_lane_rate_and_command(store):
    repo, _ = store
    def broken(*args):
        enqueue(*args)
        raise RuntimeError('injected before command commit')
    with pytest.raises(RuntimeError, match='injected'):
        submit(repo, callback=broken)
    assert repo.lookup(scope(), 'token-1') is None
    with sqlite3.connect(repo.db_path) as conn:
        for table in ('runtime_input_operations', 'runtime_input_lanes',
                      'runtime_input_rate_windows', 'supervisor_commands'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


def test_missing_store_and_unavailable_key_do_not_create_a_database(tmp_path):
    path = tmp_path / 'absent' / 'commands.db'
    repo = RuntimeInputRepository(path, key=KEY)
    assert repo.migrate() is False
    with pytest.raises(RuntimeInputError):
        repo.migrate(enabled=True, backup_root=tmp_path / 'backup')
    assert not path.exists()
    SupervisorCommandRepository(path).init()
    before = path.read_bytes()
    with pytest.raises(RuntimeInputError, match='runtime_input_key_unavailable'):
        RuntimeInputRepository(path, key=None).migrate(enabled=True,
            backup_root=tmp_path / 'backup')
    assert path.read_bytes() == before


def test_scope_observation_and_evidence_are_strict_frozen_values():
    with pytest.raises(FrozenInstanceError):
        scope().can_control = False
    for changes in ({'can_read': 1}, {'capabilities': ['steer']},
                    {'runtime_generation': 'rig_'+'A'*64}, {'account_digest': 'raw-account'},
                    {'actor': 'bad\nactor'}):
        with pytest.raises(RuntimeInputError):
            scope(**changes)
    for changes in ({'sequence': True}, {'capabilities': ('steer', 'steer')},
                    {'node_boot_id': '/private/native'}, {'protocol_version': 'x\n'},
                    {'runtime_generation': 'private-native-id'}):
        with pytest.raises(RuntimeInputError):
            observed(**changes)
    assert scope(runtime_generation='').runtime_generation == ''


def test_explicit_backup_is_verified_private_and_preserves_existing_versions(tmp_path):
    path = tmp_path / 'original' / 'commands.db'
    SupervisorCommandRepository(path).init()
    repo = RuntimeInputRepository(path, key=KEY, clock=lambda: 1000)
    with pytest.raises(RuntimeInputError, match='runtime_input_backup_required'):
        repo.migrate(enabled=True)
    assert repo.migrate(enabled=True, backup_root=tmp_path / 'backup') is True
    assert repo.migrate(enabled=True) is False
    backup = tmp_path / 'backup' / 'commands.db'
    manifest = json.loads((backup.parent / 'manifest.json').read_text())
    assert manifest['sha256'] == hashlib.sha256(backup.read_bytes()).hexdigest()
    assert manifest['source'] == str(path.resolve())
    assert all(p.stat().st_mode & 0o077 == 0 for p in (backup.parent, backup, backup.parent/'manifest.json'))
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='runtime_input_schema'").fetchone() is None
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    with sqlite3.connect(path) as conn:
        meta = dict(conn.execute('SELECT key,value FROM supervisor_meta'))
        assert meta == {'schema_version': '2', 'dispatch_schema': '1', 'runtime_input_schema': '1'}


@pytest.mark.parametrize('kind', ('partial', 'future', 'partial-index', 'nullable', 'weak-check', 'trigger'))
def test_bad_schema_is_rejected_without_repair(store, kind):
    repo, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        if kind == 'partial':
            conn.execute('CREATE TABLE runtime_input_unknown(value TEXT)')
        elif kind == 'future':
            conn.execute("UPDATE supervisor_meta SET value='2' WHERE key='runtime_input_schema'")
        elif kind == 'partial-index':
            conn.execute('DROP INDEX idx_runtime_input_session_created')
            conn.execute('CREATE INDEX idx_runtime_input_session_created ON '
                         'runtime_input_operations(session_id,created_s,request_id) WHERE operation=\'steer\'')
        elif kind == 'trigger':
            conn.execute('CREATE TRIGGER runtime_input_shadow AFTER INSERT ON runtime_input_operations '
                         'BEGIN SELECT 1; END')
        else:
            conn.execute('PRAGMA writable_schema=ON')
            old = conn.execute("SELECT sql FROM sqlite_master WHERE name='runtime_input_operations'").fetchone()[0]
            changed = old.replace('request_id TEXT NOT NULL PRIMARY KEY', 'request_id TEXT PRIMARY KEY') if kind == 'nullable' else old.replace("operation IN ('steer','interrupt')", "operation IN ('steer','interrupt','shell')")
            assert changed != old
            conn.execute("UPDATE sqlite_master SET sql=? WHERE name='runtime_input_operations'", (changed,))
            conn.execute('PRAGMA schema_version=99')
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        repo.lookup(scope(), 'absent')
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        repo.migrate(enabled=True)


def test_migration_failure_rolls_back_every_new_table_and_retains_backup(tmp_path, monkeypatch):
    path = tmp_path / 'original' / 'commands.db'
    SupervisorCommandRepository(path).init()
    repo = RuntimeInputRepository(path, key=KEY, clock=lambda: 1000)
    def broken(_conn):
        raise sqlite3.DatabaseError('injected inspector failure')
    monkeypatch.setattr(schema, 'validate', broken)
    with pytest.raises(RuntimeInputError):
        repo.migrate(enabled=True, backup_root=tmp_path / 'backup')
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'runtime_input_%'").fetchall() == []
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='runtime_input_schema'").fetchone() is None
    assert (tmp_path / 'backup' / 'manifest.json').is_file()


def test_read_only_recovery_never_uses_lazy_command_connections(store, monkeypatch):
    repo, _ = store
    original = submit(repo)
    monkeypatch.setattr(SupervisorCommandRepository, '_connect', lambda *_: pytest.fail('writable lazy init'))
    recovered = scope(can_control=False, runtime_generation='', capabilities=(),
                      machine_id='', attempt_id='', account_digest='', workspace_digest='')
    assert repo.lookup(recovered, 'token-1')['command_id'] == original['command_id']
    assert repo.command_binding('m1', original['command_id'])['status'] == 'queued'
    with repo._transaction() as conn:
        assert conn.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            conn.execute("DELETE FROM runtime_input_operations")


def test_lane_status_is_readonly_and_retains_prior_generation_barrier(store, monkeypatch):
    repo, _ = store
    assert repo.lane_status(scope()) is None
    saved = submit(repo)
    monkeypatch.setattr(SupervisorCommandRepository, '_connect', lambda *_: pytest.fail('writable lazy init'))
    readonly = RuntimeInputRepository(repo.db_path, key=None)
    value = readonly.lane_status(scope(runtime_generation='rig_'+'e'*64,
        target_digest='f'*64, can_control=False))
    assert value['command_id'] == saved['command_id']
    assert value['runtime_generation'] == GEN
    assert value['state'] == 'pending'
    assert not any('body' in key or 'text' in key for key in value)
    assert readonly.lane_status(scope(session_id='runner_other')) is None
    with pytest.raises(RuntimeInputError):
        readonly.lane_status(scope(can_read=False))


def test_same_token_concurrency_and_restart_return_one_original_command(store):
    repo, _ = store
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: submit(repo), range(8)))
    assert len({row['command_id'] for row in results}) == 1
    assert sum(not row['replayed'] for row in results) == 1
    restarted = RuntimeInputRepository(repo.db_path, key=KEY, clock=lambda: 1000)
    assert restarted.lookup(scope(), 'token-1')['command_id'] == results[0]['command_id']
    assert restarted.migrate(enabled=True) is False
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1
        assert conn.execute('SELECT used FROM runtime_input_rate_windows').fetchone()[0] == 1


@pytest.mark.parametrize('change', ('actor', 'session', 'operation', 'text', 'generation'))
def test_changed_token_binding_conflicts_without_original_body(store, change):
    repo, _ = store
    original = submit(repo)
    target, operation, text, gen = scope(), 'steer', '继续 🌲', GEN
    if change == 'actor':
        target = scope(actor='other')
    elif change == 'session':
        target = scope(session_id='runner_other')
    elif change == 'operation':
        operation, text = 'interrupt', None
    elif change == 'text':
        text = 'changed'
    else:
        gen = 'rig_'+'e'*64
    with pytest.raises(RuntimeInputError, match='^idempotency_conflict$') as error:
        repo.submit(target, operation, 'token-1', text, gen, enqueue)
    assert '继续' not in str(error.value)
    assert repo.lookup(scope(actor='other'), 'token-1') is None
    assert repo.lookup(scope(session_id='runner_other'), 'token-1') is None
    assert repo.lookup(scope(), 'token-1')['request_id'] == original['request_id']


def test_replay_precedes_current_control_generation_and_observation_but_requires_read(store):
    repo, clock = store
    original = submit(repo)
    clock[0] += 100
    recover = scope(can_control=False, runtime_generation='', capabilities=())
    assert submit(repo, target=recover)['command_id'] == original['command_id']
    with pytest.raises(RuntimeInputError, match='runtime_input_not_found'):
        submit(repo, target=scope(can_read=False))
    with pytest.raises(RuntimeInputError, match='control_unavailable'):
        submit(repo, token='new', target=recover)


@pytest.mark.parametrize('kind', ('payload', 'request', 'generation', 'target', 'action', 'returned', 'missing', 'early-commit'))
def test_actual_outbox_binding_is_verified_and_mismatch_rolls_back(store, kind):
    repo, _ = store
    def wrong(conn, target, operation, payload, request_id):
        if kind == 'missing':
            return {'command_id': 'missing'}
        clean = dict(payload)
        if kind == 'payload':
            clean['text'] = 'substituted'
        elif kind == 'request':
            clean['request_id'] = 'ri_'+'f'*32
        elif kind == 'generation':
            clean['expected_runtime_generation'] = 'rig_'+'f'*64
        wire = enqueue(conn, target, operation, clean, request_id)
        if kind in {'target', 'action'}:
            wire['target' if kind == 'target' else 'action'] = {} if kind == 'target' else 'append_user_turn'
            conn.execute('UPDATE supervisor_commands SET wire_json=? WHERE command_id=?',
                         (json.dumps(wire), wire['command_id']))
        if kind == 'returned':
            wire['payload'] = {**wire['payload'], 'text': 'changed-return'}
        if kind == 'early-commit':
            conn.commit()
        return wire
    with pytest.raises(RuntimeInputError):
        submit(repo, callback=wrong)
    assert repo.lookup(scope(), 'token-1') is None
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0


@pytest.mark.parametrize('field', ('request_id', 'expected_runtime_generation', 'text'))
def test_dispatch_binding_rechecks_actual_outbox_payload_and_current_expiry(store, field):
    repo, _ = store
    result = submit(repo)
    binding = repo.command_binding('m1', result['command_id'])
    assert binding['expires_s'] == 1100 and binding['status'] == 'queued'
    assert set(binding).isdisjoint({'wire_json', 'text', 'body_cipher', 'token_digest'})
    assert repo.command_binding('wrong-machine', result['command_id']) is None
    with sqlite3.connect(repo.db_path) as conn:
        wire = json.loads(conn.execute('SELECT wire_json FROM supervisor_commands').fetchone()[0])
        wire['payload'][field] = 'changed' if field == 'text' else (
            'ri_'+'f'*32 if field == 'request_id' else 'rig_'+'f'*64)
        conn.execute('UPDATE supervisor_commands SET wire_json=?,status=\'expired\',expires_s=999',
                     (json.dumps(wire),))
    with pytest.raises(RuntimeInputError, match='runtime_input_command_conflict'):
        repo.command_binding('m1', result['command_id'])


def test_callback_can_use_original_supervisor_nested_savepoint(store):
    repo, _ = store
    def nested(conn, target, operation, payload, request_id):
        conn.execute('SAVEPOINT original_outbox_callback')
        result = enqueue(conn, target, operation, payload, request_id)
        conn.execute('RELEASE original_outbox_callback')
        return result
    assert submit(repo, callback=nested)['state'] == 'pending'


def test_two_connection_distinct_token_admission_serializes_one_session_lane(store):
    repo, _ = store
    def attempt(token):
        independent = RuntimeInputRepository(repo.db_path, key=KEY, clock=lambda: 1000)
        try:
            return submit(independent, token=token)['state']
        except RuntimeInputError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ('one', 'two')))
    assert sorted(outcomes) == ['pending', 'writer_busy']


def test_scope_or_observation_revocation_rejects_new_operations_without_changing_original(store):
    repo, _ = store
    result = submit(repo)
    repo.observe('m1', (observed(sequence=2, capabilities=()),))
    assert submit(repo)['request_id'] == result['request_id']
    with pytest.raises(RuntimeInputError, match='unsupported_version'):
        submit(repo, token='new')
    with pytest.raises(RuntimeInputError, match='control_unavailable'):
        submit(repo, token='new', target=scope(can_control=False))


def test_ciphertext_binds_exact_request_actor_session_and_content(store):
    repo, _ = store
    result = submit(repo)
    with sqlite3.connect(repo.db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute('SELECT * FROM runtime_input_operations').fetchone())
        assert isinstance(row['body_cipher'], bytes)
        assert '继续 🌲'.encode() not in row['body_cipher']
        assert 'token-1' not in json.dumps({k: v for k, v in row.items() if k != 'body_cipher'})
        assert repo._box.decrypt(row['body_cipher'], repo._aad(row)).decode() == '继续 🌲'
        from cryptography.exceptions import InvalidTag
        for key in ('request_id', 'actor_id', 'session_id', 'content_digest', 'binding_digest'):
            with pytest.raises(InvalidTag):
                repo._box.decrypt(row['body_cipher'], repo._aad({**row, key: 'different'}))
    assert set(result).isdisjoint({'text', 'client_token', 'token_digest', 'body_cipher'})


@pytest.mark.parametrize('age,available', ((0, True), (30, True), (30.000001, False), (-0.01, False)))
def test_freshness_hard_thirty_seconds_and_future_fails_closed(store, age, available):
    repo, clock = store
    clock[0] = 1000 + age
    assert (repo.observation(scope()) is not None) is available
    if available:
        assert submit(repo)['state'] == 'pending'
    else:
        with pytest.raises(RuntimeInputError, match='source_unavailable'):
            submit(repo)


def test_observation_retries_do_not_refresh_and_sequences_are_strict(store):
    repo, clock = store
    clock[0] += 20
    assert repo.observe('m1', (observed(),)) == 0
    assert repo.observation(scope())['received_s'] == 1000
    with pytest.raises(RuntimeInputError, match='observation_conflict'):
        repo.observe('m1', (observed(capabilities=()),))
    assert repo.observe('m1', (observed(sequence=2),)) == 1
    with pytest.raises(RuntimeInputError, match='observation_conflict'):
        repo.observe('m1', (observed(),))
    assert repo.observation(scope())['received_s'] == 1020


def test_boot_retirement_is_machine_wide_and_old_other_session_stays_stale(store):
    repo, clock = store
    assert repo.observe('m1', (observed(session_id='runner_other'),)) == 1
    clock[0] += 1
    assert repo.observe('m1', (observed(node_boot_id='boot2'),)) == 1
    assert repo.observation(scope(session_id='runner_other')) is None
    with pytest.raises(RuntimeInputError, match='retired_boot'):
        repo.observe('m1', (observed(session_id='runner_other', sequence=2),))
    assert repo.observation(scope())['node_boot_id'] == 'boot2'
    clock[0] -= 0.5
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        repo.observe('m1', (observed(node_boot_id='boot3'),))
    assert repo.observation(scope()) is None


def test_observation_batch_is_bounded_machine_bound_and_atomic(store):
    repo, _ = store
    for batch in ((observed(),)*33, (observed(machine_id='other'),),
                  (observed(), observed(session_id='s2', node_boot_id='boot2')),
                  [observed()]):
        with pytest.raises(RuntimeInputError, match='invalid_runtime_input_observation'):
            repo.observe('m1', batch)
    with pytest.raises(RuntimeInputError, match='observation_conflict'):
        repo.observe('m1', (observed(session_id='new'), observed(capabilities=())))
    assert repo.observation(scope(session_id='new')) is None


@pytest.mark.parametrize('changes', ({'machine_id': 'm2'}, {'attempt_id': 'a2'},
    {'account_digest': 'e'*64}, {'workspace_digest': 'e'*64}, {'target_digest': 'e'*64}))
def test_new_submission_requires_exact_trusted_observation(store, changes):
    repo, _ = store
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        submit(repo, target=scope(**changes))


def evidence(result, **changes):
    return replace(RuntimeCompletionEvidence(result['request_id'], result['command_id'],
        'm1', 'runner_one', GEN, 'b'*64, True, True, True, 'e'*64), **changes)


def release(repo, result):
    return repo.append_evidence('m1', evidence(result))


@pytest.mark.parametrize('state,reason', (('accepted', 'native_ack'), ('rejected', 'native_error'), ('unknown', 'native_input_unknown')))
def test_first_outcome_is_immutable_and_never_releases_without_independent_proof(store, state, reason):
    repo, _ = store
    result = submit(repo)
    outcome = SteeringOutcome(result['request_id'], state, reason)
    assert repo.record_outcome('m1', result['command_id'], outcome)['state'] == state
    assert repo.record_outcome('m1', result['command_id'], outcome)['replayed'] is True
    with pytest.raises(RuntimeInputError, match='receipt_conflict'):
        repo.record_outcome('m1', result['command_id'], SteeringOutcome(result['request_id'], 'rejected' if state != 'rejected' else 'accepted', 'native_error'))
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        submit(repo, token='new')
    assert release(repo, result) is True
    assert release(repo, result) is False
    assert repo.lookup(scope(), 'token-1')['state'] == state
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is (state == 'rejected')
    # Replaying the original unknown token remains a lookup, never a resend.
    assert submit(repo)['command_id'] == result['command_id']
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1


def test_interrupt_completion_observed_alone_does_not_release_writer(store):
    repo, _ = store
    result = submit(repo, operation='interrupt')
    outcome = InterruptOutcome(result['request_id'], 'accepted', 'interrupted', True)
    assert repo.record_outcome('m1', result['command_id'], outcome)['completion_observed'] is True
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        submit(repo, token='new')
    assert release(repo, result)


@pytest.mark.parametrize('changes', ({'runtime_generation': 'rig_'+'f'*64},
    {'target_digest': 'f'*64}, {'session_id': 'other'}, {'machine_id': 'other'}))
def test_mismatched_completion_proof_cannot_release(store, changes):
    repo, _ = store
    result = submit(repo)
    with pytest.raises(RuntimeInputError, match='evidence_conflict'):
        repo.append_evidence('m1', evidence(result, **changes))
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is True


@pytest.mark.parametrize('field', ('foreground_ended', 'writer_released', 'children_released'))
def test_all_three_completion_proofs_are_required(store, field):
    repo, _ = store
    result = submit(repo)
    assert repo.append_evidence('m1', evidence(result, **{field: False})) is True
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is True
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_evidence'):
        evidence(result, **{field: 1})


def test_accepted_then_transport_unknown_retains_first_receipt_and_lane(store):
    repo, _ = store
    result = submit(repo)
    repo.record_outcome('m1', result['command_id'], SteeringOutcome(result['request_id'], 'accepted', 'native_ack'))
    for _ in range(2):
        unknown = repo.record_transport_unknown('m1', result['command_id'], result['request_id'])
        assert unknown['state'] == 'accepted' and unknown['writer_blocked']
    with repo._transaction() as conn:
        assert repo.lane_guard(conn, 'runner_one')['state'] == 'unknown'
        assert conn.execute('SELECT count(*) FROM runtime_input_evidence').fetchone()[0] == 2
    with pytest.raises(RuntimeInputError, match='runtime_input_not_found'):
        repo.record_transport_unknown('other', result['command_id'], result['request_id'])


def test_completion_proof_arriving_before_rejected_receipt_must_keep_barrier(store):
    repo, _ = store
    result = submit(repo)
    # Native completion evidence may race the first outcome. It is not enough
    # to release until the immutable receipt proves accepted/unknown.
    assert repo.append_evidence('m1', evidence(result)) is True
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is True
    repo.record_outcome('m1', result['command_id'],
        SteeringOutcome(result['request_id'], 'rejected', 'native_error'))
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is True
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        submit(repo, token='new')


def test_completion_proof_before_accepted_receipt_releases_only_after_receipt(store):
    repo, _ = store
    result = submit(repo)
    assert repo.append_evidence('m1', evidence(result)) is True
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is True
    repo.record_outcome('m1', result['command_id'],
        SteeringOutcome(result['request_id'], 'accepted', 'native_ack'))
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is False


def test_transport_unknown_after_completion_release_does_not_recreate_lane(store):
    repo, _ = store
    result = submit(repo)
    repo.record_outcome('m1', result['command_id'],
        SteeringOutcome(result['request_id'], 'accepted', 'native_ack'))
    release(repo, result)
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is False
    assert repo.record_transport_unknown('m1', result['command_id'], result['request_id'])['writer_blocked'] is False
    with repo._transaction() as conn:
        assert repo.lane_guard(conn, 'runner_one') is None


def test_scope_rejects_string_subclasses_and_clock_rejects_bool(store):
    class PollutedString(str):
        pass
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_scope'):
        scope(actor=PollutedString('owner'))
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_scope'):
        scope(session_id=PollutedString('runner_one'))
    class PollutedScope(RuntimeInputScope):
        pass
    repo, _ = store
    polluted = PollutedScope(**{field: getattr(scope(), field) for field in scope().__dataclass_fields__})
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_scope'):
        repo.lookup(polluted, 'missing')
    repo._clock = lambda: True
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        repo._now()


@pytest.mark.parametrize('field', ('foreground_ended', 'writer_released', 'children_released'))
def test_incomplete_proof_before_accepted_cannot_release_and_evidence_is_immutable(store, field):
    repo, _ = store
    result = submit(repo)
    repo.append_evidence('m1', evidence(result, **{field: False}))
    with repo._transaction() as conn:
        original = tuple(conn.execute('SELECT * FROM runtime_input_evidence').fetchone())
    repo.record_outcome('m1', result['command_id'],
        SteeringOutcome(result['request_id'], 'accepted', 'native_ack'))
    assert repo.lookup(scope(), 'token-1')['writer_blocked'] is True
    with repo._transaction() as conn:
        assert tuple(conn.execute('SELECT * FROM runtime_input_evidence').fetchone()) == original


def test_retention_only_clears_safe_terminal_body_and_keeps_token_tombstones(store):
    repo, clock = store
    result = submit(repo)
    repo.record_outcome('m1', result['command_id'], SteeringOutcome(result['request_id'], 'accepted', 'native_ack'))
    clock[0] += 7*86400
    assert repo.maintain() == 0
    release(repo, result)
    assert repo.maintain() == 1
    assert repo.maintain() == 0
    assert submit(repo)['command_id'] == result['command_id']
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT body_cipher FROM runtime_input_operations').fetchone()[0] is None
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 1


def test_unknown_first_outcome_keeps_body_even_after_writer_release(store):
    repo, clock = store
    result = submit(repo)
    repo.record_outcome('m1', result['command_id'], SteeringOutcome(result['request_id'], 'unknown', 'native_input_unknown'))
    release(repo, result)
    clock[0] += 8*86400
    assert repo.maintain() == 0


def test_same_connection_lane_guard_rejects_wrong_database_and_nontransaction(store, tmp_path):
    repo, _ = store
    result = submit(repo)
    with repo._transaction() as conn:
        assert repo.lane_guard(conn, 'runner_one')['command_id'] == result['command_id']
    with sqlite3.connect(repo.db_path) as conn:
        with pytest.raises(RuntimeInputError):
            repo.lane_guard(conn, 'runner_one')
    other = tmp_path / 'other.db'
    SupervisorCommandRepository(other).init()
    with sqlite3.connect(other) as conn:
        conn.execute('BEGIN')
        with pytest.raises(RuntimeInputError):
            repo.lane_guard(conn, 'runner_one')


def test_actor_rate_limit_replay_does_not_charge_and_capacity_never_evicts(store, monkeypatch):
    repo, _ = store
    # Each independent session has one lane; all share the same actor window.
    for index in range(60):
        sid = f'runner_{index}'
        repo.observe('m1', (observed(session_id=sid),))
        submit(repo, target=scope(session_id=sid), token=f'token-{index}')
    repo.observe('m1', (observed(session_id='runner_last'),))
    with pytest.raises(RuntimeInputError, match='rate_limited'):
        submit(repo, target=scope(session_id='runner_last'), token='last')
    assert submit(repo, target=scope(session_id='runner_0'), token='token-0')['replayed']
    import hub.infrastructure.runtime_input_repository as repository_module
    monkeypatch.setattr(repository_module, 'GLOBAL_CAPACITY', 60)
    with pytest.raises(RuntimeInputError, match='runtime_input_capacity'):
        submit(repo, target=scope(session_id='runner_last', actor='another'), token='last')
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 60
