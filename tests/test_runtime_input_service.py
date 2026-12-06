"""Runtime admission reuses source authority, not a node's self-assertion."""
from dataclasses import replace
from types import SimpleNamespace
import json
import sqlite3

import pytest

from fleet_core.control import generate_ed25519_keypair
from fleet_core.runtime_input import RuntimeInputError, runtime_target_digest
from fleet_core.runtime_input_permit import issue_runtime_input_permit, verify_runtime_input_permit
from hub.application.runtime_input_service import RuntimeInputBinding, RuntimeInputService
from hub.domain.runtime_input import RuntimeObservation, canonical_digest
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository


GEN = 'rig_' + 'a' * 64
SID = 'runner_one'
TARGET = runtime_target_digest(machine_id='m1', session_id=SID, attempt_id='a1',
                              account_digest='c' * 64, workspace_digest='d' * 64)


@pytest.fixture
def runtime(tmp_path):
    clock = [1000.0]
    path = tmp_path / 'commands.db'
    SupervisorCommandRepository(path).init()
    repo = RuntimeInputRepository(path, key=bytes(range(32)), clock=lambda: clock[0])
    repo.migrate(enabled=True, backup_root=tmp_path / 'backup')
    private, public = generate_ed25519_keypair()
    binding = RuntimeInputBinding(session_id=SID, machine_id='m1', attempt_id='a1',
        target_digest=TARGET, account_digest='c' * 64, workspace_digest='d' * 64,
        authority_revision='1', can_control=True)
    row = {'session_id': SID, 'machine_id': 'm1', 'attempt_id': 'a1',
        'agent_family': 'codex', 'managed': True, 'current_state': 'running',
        'native_identity_state': 'verified', 'runtime_protocol': 'app-server'}
    state = {'active': True, 'binding': binding, 'row': row, 'reads': [], 'permits': [], 'audit': []}

    def read(session_id, actor):
        state['reads'].append((session_id, actor))
        if not state['active'] or actor != 'owner' or session_id != SID:
            raise RuntimeInputError('runtime_input_not_found', 404)
        return dict(state['row'])

    def enqueue(machine, session_id, attempt, action, reason_code, *, payload, connection,
                idempotency_key):
        command_id = 'cmd_' + payload['request_id']
        wire = {'command_id': command_id, 'action': action, 'target': {
            'machine_id': machine, 'session_id': session_id, 'attempt_id': attempt},
            'payload': payload, 'signature': 'independent-fixture'}
        connection.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,'
            'attempt_id,action,nonce,wire_json,issued_s,expires_s,status,idempotency_key) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?)', (command_id, machine, session_id, attempt,
                action, payload['request_id'], json.dumps(wire), clock[0], clock[0] + 100,
                'queued', idempotency_key))
        return wire

    def permit(**kwargs):
        state['permits'].append(kwargs)
        return issue_runtime_input_permit(private, **kwargs).wire()

    supervisor = SimpleNamespace(enqueue=enqueue,
        enqueue_runtime_input=lambda scope, operation, payload, request_id, *, connection:
            enqueue(scope.machine_id, scope.session_id, scope.attempt_id,
                {'steer': 'steer_native_turn', 'interrupt': 'interrupt_native_turn'}[operation],
                'operator_requested', payload=payload, connection=connection,
                idempotency_key='runtime-input:' + request_id),
        available_actions=lambda: frozenset({'steer_native_turn', 'interrupt_native_turn'}),
        issue_runtime_input_permit=permit,
        audit_runtime_input_permit=lambda **value: state['audit'].append(value))
    service = RuntimeInputService(repo, SimpleNamespace(inbox_read_context=read), supervisor,
        authorize=lambda actor: state['active'] and actor == 'owner',
        binding_reader=lambda row, actor: state['binding'],
        protocol_versions=frozenset({('codex', 'app-server', '0.160.0')}),
        clock=lambda: clock[0])
    repo.observe('m1', (RuntimeObservation('m1', SID, 'a1', 'boot1', 1, GEN,
        binding.target_digest, binding.account_digest, binding.workspace_digest,
        ('steer', 'interrupt'), 'app-server', '0.160.0'),))
    return service, state, clock, public


def submit(service, **changes):
    return service.submit('owner', SID, 'steer', {'client_token': 'token-1',
        'text': 'private supplement', 'expected_runtime_generation': GEN, **changes})


def deliver(service, command_id):
    with sqlite3.connect(service.repository.db_path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='delivered',dispatched_s=1000 "
                     'WHERE command_id=?', (command_id,))


def test_no_source_or_binding_authority_is_inferred_from_observation(runtime):
    service, state, _, _ = runtime
    state['binding'] = None
    value = service.capability('owner', SID)
    assert value == {'available': False, 'capabilities': [], 'runtime_generation': None,
                     'reason_code': 'account_binding_unverified'}
    with pytest.raises(RuntimeInputError, match='control_unavailable'):
        submit(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0


def test_capability_and_submit_use_exact_current_source_and_original_outbox(runtime):
    service, state, _, _ = runtime
    assert service.capability('owner', SID) == {'available': True,
        'capabilities': ['steer', 'interrupt'], 'runtime_generation': GEN, 'reason_code': 'native_ack'}
    created = submit(service)
    again = submit(service)
    assert created['command_id'] == again['command_id']
    assert again['replayed'] is True
    assert 'private' not in json.dumps(created)
    assert state['reads'] == [(SID, 'owner')] * 4
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1


@pytest.mark.parametrize('extra', ('method', 'params', 'pid', 'thread_id', 'native_turn_id', 'action'))
def test_public_submit_rejects_native_fields_before_authority_reads(runtime, extra):
    service, state, _, _ = runtime
    with pytest.raises(RuntimeInputError, match='invalid_payload'):
        submit(service, **{extra: 'forged'})
    assert state['reads'] == []


def test_recovery_is_readonly_and_does_not_need_current_generation_or_control(runtime, monkeypatch):
    service, state, _, _ = runtime
    first = submit(service)
    state['binding'] = replace(state['binding'], can_control=False)
    monkeypatch.setattr(SupervisorCommandRepository, '_connect',
                        lambda *_: pytest.fail('recovery opened writable store'))
    monkeypatch.setattr(service.supervisor, 'enqueue', lambda *_args, **_kwargs: pytest.fail('replay'))
    found = service.lookup('owner', SID, 'token-1')
    assert found['request_id'] == first['request_id']
    assert found['writer_blocked'] is True


def test_revocation_after_enqueue_before_permit_never_signs(runtime):
    service, state, _, _ = runtime
    first = submit(service)
    deliver(service, first['command_id'])
    state['active'] = False
    with pytest.raises(RuntimeInputError):
        service.authorize_dispatch('m1', first['command_id'])
    assert state['permits'] == []
    assert state['audit'] == []


def test_permit_is_two_second_exact_original_command_lease(runtime):
    service, state, clock, public = runtime
    first = submit(service)
    deliver(service, first['command_id'])
    permit = service.authorize_dispatch('m1', first['command_id'])
    expected = dict(command_id=first['command_id'], request_id=first['request_id'],
        action='steer_native_turn', session_id=SID, machine_id='m1',
        target_digest=state['binding'].target_digest, runtime_generation=GEN,
        command_expires_at=1100.0)
    assert verify_runtime_input_permit(public, permit, now=clock[0], **expected)
    assert not verify_runtime_input_permit(public, permit, now=clock[0] + 2, **expected)
    state['active'] = False
    # The bounded lease does not claim atomic revocation at a remote process.
    assert verify_runtime_input_permit(public, permit, now=clock[0] + 1, **expected)
    assert state['audit'] == [{'command_id': first['command_id'], 'request_id': first['request_id'],
        'machine_id': 'm1', 'authority_revision': '1', 'issued_at': 1000.0, 'expires_at': 1002.0}]


@pytest.mark.parametrize('change', ('machine', 'expiry', 'undelivered', 'generation', 'account', 'workspace', 'target', 'authority'))
def test_dispatch_rechecks_every_original_binding(runtime, change):
    service, state, clock, _ = runtime
    first = submit(service)
    if change != 'undelivered':
        deliver(service, first['command_id'])
    machine = 'm2' if change == 'machine' else 'm1'
    if change == 'expiry':
        clock[0] = 1100.0
    elif change in {'account', 'workspace', 'target'}:
        if change == 'target':
            state['row']['attempt_id'] = 'a2'
        else:
            values = {'account_digest': state['binding'].account_digest,
                      'workspace_digest': state['binding'].workspace_digest,
                      change + '_digest': 'e' * 64}
            state['binding'] = replace(state['binding'], **values,
                target_digest=runtime_target_digest(machine_id='m1', session_id=SID,
                                                    attempt_id='a1', **values))
    elif change == 'authority':
        state['binding'] = replace(state['binding'], can_control=False)
    elif change == 'generation':
        service.repository.observe('m1', (RuntimeObservation('m1', SID, 'a1', 'boot1', 2,
            'rig_' + 'f' * 64, TARGET, 'c' * 64, 'd' * 64,
            ('steer', 'interrupt'), 'app-server', '0.160.0'),))
    with pytest.raises(RuntimeInputError):
        service.authorize_dispatch(machine, first['command_id'])
    assert state['permits'] == []


def test_default_protocol_allowlist_and_authorization_are_closed(runtime):
    original, _, _, _ = runtime
    service = RuntimeInputService(original.repository, original.sessions, original.supervisor)
    with pytest.raises(RuntimeInputError):
        submit(service)
    assert service.capability('owner', SID)['available'] is False


@pytest.mark.parametrize('bad', (None, {}, {'client_token': 'token-1'}, {'client_token': True}))
def test_submit_requires_exact_bounded_fields(runtime, bad):
    service, _, _, _ = runtime
    with pytest.raises(RuntimeInputError):
        service.submit('owner', SID, 'steer', bad)


def test_binding_and_clock_exact_types(runtime):
    service, state, _, _ = runtime
    for changes in ({'can_control': 1}, {'authority_revision': '01'}, {'target_digest': 'native-path'}):
        with pytest.raises(RuntimeInputError):
            replace(state['binding'], **changes)
    first = submit(service)
    deliver(service, first['command_id'])
    service.clock = lambda: True
    with pytest.raises(RuntimeInputError):
        service.authorize_dispatch('m1', first['command_id'])
    assert state['permits'] == []


def test_unverified_binding_result_cannot_be_a_dict(runtime):
    service, state, _, _ = runtime
    state['binding'] = {'target_digest': canonical_digest('attacker')}
    assert service.capability('owner', SID)['available'] is False


def test_source_revocation_during_transaction_rolls_back(runtime):
    service, state, _, _ = runtime
    original = service.binding_reader
    calls = []

    def changing(row, actor):
        calls.append(True)
        if len(calls) == 2:
            state['active'] = False
        return original(row, actor)

    service.binding_reader = changing
    with pytest.raises(RuntimeInputError):
        submit(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 0


def test_foreign_source_and_protocol_cannot_inherit_node_capabilities(runtime):
    service, state, _, _ = runtime
    service.sessions.inbox_read_context = lambda sid, actor: {**state['row'], 'session_id': 'runner_other'}
    with pytest.raises(RuntimeInputError, match='runtime_input_not_found'):
        submit(service)
    service.sessions.inbox_read_context = lambda sid, actor: state['row']
    state['row']['agent_family'] = 'pi'
    assert service.capability('owner', SID)['reason_code'] == 'unsupported_version'
    with pytest.raises(RuntimeInputError):
        submit(service)


def test_machine_outcome_remains_immutable_after_operator_revocation(runtime):
    service, state, _, _ = runtime
    first = submit(service)
    deliver(service, first['command_id'])
    state['active'] = False
    raw = {'command_id': first['command_id'], 'outcome': {
        'request_id': first['request_id'], 'state': 'accepted', 'reason_code': 'native_ack'}}
    result = service.record_outcome('m1', raw)
    assert result['state'] == 'accepted'
    assert result['writer_blocked'] is True
    with pytest.raises(RuntimeInputError, match='runtime_input_receipt_conflict'):
        service.record_outcome('m1', {**raw, 'outcome': {**raw['outcome'], 'state': 'unknown'}})
    with pytest.raises(RuntimeInputError, match='runtime_input_not_found'):
        service.record_outcome('m2', raw)


def test_completed_proof_releases_actual_lane_without_rewriting_ack(runtime):
    service, _, _, _ = runtime
    first = submit(service)
    deliver(service, first['command_id'])
    raw = {'command_id': first['command_id'], 'outcome': {
        'request_id': first['request_id'], 'state': 'accepted', 'reason_code': 'native_ack'},
        'evidence': {'command_id': first['command_id'], 'request_id': first['request_id'],
            'machine_id': 'm1', 'session_id': SID, 'runtime_generation': GEN,
            'target_digest': TARGET, 'foreground_ended': True, 'writer_released': True,
            'children_released': True, 'proof_digest': 'e' * 64}}
    result = service.record_outcome('m1', raw)
    assert result['state'] == 'accepted' and result['writer_blocked'] is False
    assert service.record_outcome('m1', raw)['writer_blocked'] is False
    result = service.lookup('owner', SID, 'token-1')
    assert result['writer_blocked'] is False
    assert result['state'] == 'accepted'


@pytest.mark.parametrize('change', ({'machine_id': 'm2'}, {'target_digest': 'f' * 64}, {'children_released': 1}))
def test_invalid_completion_proof_does_not_partially_persist_outcome(runtime, change):
    service, _, _, _ = runtime
    first = submit(service)
    deliver(service, first['command_id'])
    raw = {'command_id': first['command_id'], 'outcome': {
        'request_id': first['request_id'], 'state': 'accepted', 'reason_code': 'native_ack'},
        'evidence': {'command_id': first['command_id'], 'request_id': first['request_id'],
            'machine_id': 'm1', 'session_id': SID, 'runtime_generation': GEN,
            'target_digest': TARGET, 'foreground_ended': True, 'writer_released': True,
            'children_released': True, 'proof_digest': 'e' * 64, **change}}
    with pytest.raises(RuntimeInputError):
        service.record_outcome('m1', raw)
    assert service.lookup('owner', SID, 'token-1')['state'] == 'pending'


def test_machine_observation_batch_is_strict_and_machine_bound(runtime):
    service, _, _, _ = runtime
    raw = {'machine_id': 'm1', 'session_id': SID, 'attempt_id': 'a1',
        'node_boot_id': 'boot1', 'sequence': 2, 'runtime_generation': GEN,
        'target_digest': TARGET, 'account_digest': 'c' * 64, 'workspace_digest': 'd' * 64,
        'capabilities': ['steer', 'interrupt'], 'runtime_protocol': 'app-server', 'protocol_version': '0.160.0'}
    for invalid in ([{**raw, 'pid': 1}], [{**raw, 'sequence': True}], [raw] * 33):
        with pytest.raises(RuntimeInputError):
            service.ingest_observations('m1', invalid)
    with pytest.raises(RuntimeInputError):
        service.ingest_observations('m2', [raw])
    assert service.ingest_observations('m1', [raw]) == {'accepted': 1}
