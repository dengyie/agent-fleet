"""Original Supervisor and dispatcher compete with the runtime writer lane."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from types import SimpleNamespace

import pytest

from fleet_core.control import generate_ed25519_keypair
from fleet_core.prompt_queue import QueueError, parse_mutation, parse_submission
from fleet_core.runtime_input import RuntimeInputError, SteeringOutcome, runtime_target_digest
from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
from hub.application.supervisor_service import SupervisorService, SupervisorServiceError
from hub.domain.prompt_queue import CompletionEvidence
from hub.domain.runtime_input import RuntimeCompletionEvidence, RuntimeInputScope, RuntimeObservation
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_prompt_queue_lane import repos, trusted_scope  # noqa: F401 -- imported pytest fixture
from tests.test_runtime_input_repository import enqueue


NOW = 2_000_000_000.
GEN = 'rig_'+'a'*64


def runtime_scope():
    old = trusted_scope()
    digest = runtime_target_digest(machine_id=old.machine_id, session_id=old.session_id,
        attempt_id=old.attempt_id, account_digest='c'*64, workspace_digest='d'*64)
    return RuntimeInputScope('owner', old.session_id, old.machine_id, old.attempt_id,
        True, True, GEN, digest, capabilities=('steer', 'interrupt'),
        account_digest='c'*64, workspace_digest='d'*64)


def install_runtime(path, backup):
    repo = RuntimeInputRepository(path, key=bytes(range(32)), clock=lambda: NOW)
    repo.migrate(enabled=True, backup_root=backup)
    target = runtime_scope()
    repo.observe(target.machine_id, (RuntimeObservation(target.machine_id, target.session_id,
        target.attempt_id, 'runtime_boot', 1, GEN, target.target_digest,
        target.account_digest, target.workspace_digest, ('steer', 'interrupt'), 'fixture', '1.0'),))
    return repo


def native_submit(repo, token='native-one'):
    def durable(conn, target, operation, payload, request_id):
        wire = enqueue(conn, target, operation, payload, request_id)
        conn.execute('UPDATE supervisor_commands SET issued_s=?,expires_s=? WHERE command_id=?',
                     (NOW, NOW+100, wire['command_id']))
        return wire
    return repo.submit(runtime_scope(), 'steer', token, '继续', GEN, durable)


def original_service(commands):
    key, _ = generate_ed25519_keypair()
    service = SupervisorService(signing_key=key, now_fn=lambda: NOW,
        append_user_turn_enabled=True)
    service._repository = commands
    return service


def direct(service, *, key=None):
    target = runtime_scope()
    return service.enqueue(target.machine_id, target.session_id, target.attempt_id,
        'append_user_turn', 'operator_requested', payload={'text': 'next turn'},
        idempotency_key=key)


def dispatcher(queue, service):
    target = trusted_scope()
    idle = CompletionEvidence(target.session_id, None, target.attempt_id, 'idle',
        True, target.target_digest, '')
    def issue(conn, scope, text, item_id):
        return service.enqueue(scope.machine_id, scope.session_id, scope.attempt_id,
            'append_user_turn', 'queued_followup', payload={'text': text}, connection=conn,
            queue_item_id=item_id, idempotency_key='prompt-queue:'+item_id)
    return PromptQueueDispatcher(SimpleNamespace(repository=queue,
        read_evidence=lambda *_: (target, idle), issue=issue), dispatch_enabled=True)


def test_runtime_lane_blocks_real_direct_append_without_prompt_queue_marker(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    native_submit(native)
    with pytest.raises(SupervisorServiceError, match='session_busy'):
        direct(original_service(commands))
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='prompt_queue_schema'").fetchone() is None
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1


def test_direct_outbox_owner_blocks_runtime_submission_without_prompt_queue_marker(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    direct(original_service(commands))
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        native_submit(native)


def test_runtime_lane_blocks_real_dispatcher_promotion_and_keeps_head_pending(repos, tmp_path):
    path, commands, queue, _ = repos
    native = install_runtime(path, tmp_path/'backup')
    prior = queue.submit(trusted_scope(), parse_submission({'client_token': 'q1', 'text': 'queued'}))
    queue.mutate(trusted_scope(), parse_mutation({'request_id': 'cancel-before-native',
        'expected_revision': prior['revision'],
        'action': {'type': 'cancel', 'item_id': prior['item']['item_id']}}))
    native_submit(native)
    with pytest.raises(QueueError, match='writer_busy'):
        queue.submit(trusted_scope(), parse_submission({'client_token': 'q2', 'text': 'new item'}))
    # Older stores could contain both a pending item and runtime lane. Restore
    # that legacy fixture directly to prove promotion still retains its fence.
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE prompt_queue_items SET state='pending',terminal_s=NULL WHERE item_id=?",
                     (prior['item']['item_id'],))
    summary = dispatcher(queue, original_service(commands)).tick()
    assert summary.promoted == 0 and summary.errors == 0
    assert queue.snapshot(trusted_scope())['items'][0]['state'] == 'pending'
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1


@pytest.mark.parametrize('state', ('pending', 'paused', 'blocked', 'unknown'))
def test_queue_mutable_or_unknown_blocks_reverse_runtime_admission(repos, tmp_path, state):
    path, commands, queue, _ = repos
    native = install_runtime(path, tmp_path/'backup')
    queue.submit(trusted_scope(), parse_submission({'client_token': 'q1', 'text': 'queued'}))
    if state == 'unknown':
        assert dispatcher(queue, original_service(commands)).tick().promoted == 1
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE prompt_queue_items SET state='unknown'")
    elif state != 'pending':
        with sqlite3.connect(path) as conn:
            conn.execute('UPDATE prompt_queue_items SET state=?', (state,))
    with pytest.raises(RuntimeInputError, match='queue_pending|writer_busy'):
        native_submit(native)


@pytest.mark.parametrize('proof', ('exact', 'missing', 'wrong_target', 'wrong_attempt', 'unknown'))
def test_completed_original_queue_uses_its_own_digest_before_runtime_admission(repos, tmp_path, proof):
    path, commands, queue, observations = repos
    target = trusted_scope()
    assert target.target_digest != runtime_scope().target_digest
    native = install_runtime(path, tmp_path/'backup')
    queue.submit(target, parse_submission({'client_token': 'q1', 'text': 'queued'}))
    assert dispatcher(queue, original_service(commands)).tick().promoted == 1
    command_id = queue.active_binding(target.session_id)['command_id']
    evidence = CompletionEvidence(target.session_id, command_id, target.attempt_id,
        'succeeded', True, target.target_digest, '')
    if proof != 'missing':
        observations.record_completion(target, evidence)
    queue.reconcile(target, evidence)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='succeeded' WHERE command_id=?", (command_id,))
        if proof == 'wrong_target':
            conn.execute('UPDATE native_followup_completions SET target_digest=?', ('0'*64,))
        elif proof == 'wrong_attempt':
            conn.execute("UPDATE prompt_queue_items SET attempt_id='other_attempt'")
        elif proof == 'unknown':
            conn.execute("UPDATE prompt_queue_items SET state='unknown',terminal_s=NULL")
    if proof == 'exact':
        assert native_submit(native)['command_id'] != command_id
    else:
        with pytest.raises(RuntimeInputError, match='writer_busy'):
            native_submit(native)


def test_runtime_absence_does_not_query_new_tables_or_change_direct_behavior(tmp_path, monkeypatch):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    original = commands._connect
    traces = []
    def traced():
        connection = original()
        connection.set_trace_callback(traces.append)
        return connection
    monkeypatch.setattr(commands, '_connect', traced)
    assert direct(original_service(commands))['command_id']
    assert not any('from runtime_input_' in text.lower() for text in traces)


@pytest.mark.parametrize('kind', ('partial', 'future'))
def test_runtime_partial_or_future_schema_rejects_original_direct(repos, tmp_path, kind):
    path, commands, _, _ = repos
    if kind == 'future':
        install_runtime(path, tmp_path/'backup')
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE supervisor_meta SET value='2' WHERE key='runtime_input_schema'")
    else:
        with sqlite3.connect(path) as conn:
            conn.execute('CREATE TABLE runtime_input_partial(value TEXT)')
    with pytest.raises(SupervisorServiceError, match='command_unavailable'):
        direct(original_service(commands))


def test_original_token_recovery_precedes_runtime_lane_new_admission(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    service = original_service(commands)
    original = direct(service, key='original-token')
    native = install_runtime(path, tmp_path/'backup')
    # Seed an independent real signed runtime operation before replaying the
    # original direct token; this recovery must not create a second command.
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='succeeded'")
        conn.execute('CREATE TABLE native_followup_completions(command_id TEXT PRIMARY KEY,'
                     'execution TEXT,target_digest TEXT,acknowledged INTEGER)')
        conn.execute("INSERT INTO native_followup_completions VALUES(?,'succeeded',?,0)",
                     (original['command_id'], runtime_scope().target_digest))
    native_submit(native)
    assert direct(service, key='original-token')['command_id'] == original['command_id']


def test_real_direct_and_runtime_same_transaction_race_has_one_winner(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    service = original_service(commands)
    def attempt(kind):
        try:
            return direct(service) if kind == 'direct' else native_submit(native)
        except (RuntimeInputError, SupervisorServiceError) as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ('direct', 'native')))
    assert sum(isinstance(result, dict) for result in results) == 1
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1


def test_real_dispatcher_and_runtime_race_respects_already_pending_queue(repos, tmp_path):
    path, commands, queue, _ = repos
    native = install_runtime(path, tmp_path/'backup')
    queue.submit(trusted_scope(), parse_submission({'client_token': 'q1', 'text': 'queued'}))
    worker = dispatcher(queue, original_service(commands))
    def run(kind):
        if kind == 'queue':
            return worker.tick()
        try:
            return native_submit(native)
        except RuntimeInputError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ('queue', 'runtime')))
    assert results[0].promoted == 1 and results[0].errors == 0
    assert results[1] in {'queue_pending', 'writer_busy'}
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 0


def test_runtime_exact_release_allows_next_operation_without_old_outbox_reclaim(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    first = native_submit(native)
    native.record_outcome(runtime_scope().machine_id, first['command_id'],
        SteeringOutcome(first['request_id'], 'accepted', 'native_ack'))
    target = runtime_scope()
    native.append_evidence(target.machine_id, RuntimeCompletionEvidence(first['request_id'],
        first['command_id'], target.machine_id, target.session_id, GEN,
        target.target_digest, True, True, True, 'e'*64))
    assert native_submit(native, 'second')['command_id'] != first['command_id']


def test_runtime_rejected_barrier_still_blocks_original_direct_after_completion(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    first = native_submit(native)
    target = runtime_scope()
    native.record_outcome(target.machine_id, first['command_id'],
        SteeringOutcome(first['request_id'], 'rejected', 'native_error'))
    native.append_evidence(target.machine_id, RuntimeCompletionEvidence(first['request_id'],
        first['command_id'], target.machine_id, target.session_id, GEN,
        target.target_digest, True, True, True, 'e'*64))
    with pytest.raises(SupervisorServiceError, match='session_busy'):
        direct(original_service(commands))


@pytest.mark.parametrize('kind', ('future', 'partial', 'declaration'))
def test_runtime_reverse_admission_rejects_bad_queue_schema(repos, tmp_path, kind):
    path, _, _, _ = repos
    native = install_runtime(path, tmp_path/'backup')
    with sqlite3.connect(path) as conn:
        if kind == 'future':
            conn.execute("UPDATE supervisor_meta SET value='2' WHERE key='prompt_queue_schema'")
        elif kind == 'partial':
            conn.execute('DROP INDEX idx_prompt_queue_pending')
        else:
            conn.execute('DROP INDEX idx_prompt_queue_owner')
            conn.execute('CREATE INDEX idx_prompt_queue_owner ON prompt_queue_items(operator_id)')
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        native_submit(native)


def test_runtime_permit_audit_binds_delivered_original_and_contains_no_payload(tmp_path):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    result = native_submit(native)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='delivered',dispatched_s=?", (NOW,))
    commands.append_runtime_input_permit_audit(command_id=result['command_id'],
        request_id=result['request_id'], machine_id=runtime_scope().machine_id,
        authority_revision='7', issued_at=NOW, expires_at=NOW+2)
    audit = commands.audit_recent()
    assert len(audit) == 1
    assert audit[0] == {'event': 'runtime_input_permit', 'command_id': result['command_id'],
        'request_id': result['request_id'], 'machine_id': runtime_scope().machine_id,
        'authority_revision': '7', 'issued_at': NOW, 'expires_at': NOW+2}
    assert set(audit[0]).isdisjoint({'payload', 'text', 'signature', 'token', 'account_digest'})


@pytest.mark.parametrize('changes', ({'machine_id': 'wrong'}, {'request_id': 'ri_'+'f'*32},
    {'authority_revision': '0'}, {'issued_at': True}, {'expires_at': NOW+101},
    {'expires_at': NOW+3}, {'issued_at': NOW-1}, {'authority_revision': 'secret\nvalue'}))
def test_runtime_permit_audit_rejects_wrong_or_expired_binding(tmp_path, changes):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    result = native_submit(native)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='delivered',dispatched_s=?", (NOW,))
    fields = dict(command_id=result['command_id'], request_id=result['request_id'],
        machine_id=runtime_scope().machine_id, authority_revision='7', issued_at=NOW, expires_at=NOW+2)
    fields.update(changes)
    from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepositoryError
    with pytest.raises(SupervisorCommandRepositoryError):
        commands.append_runtime_input_permit_audit(**fields)
    assert commands.audit_recent() == []


def test_runtime_permit_audit_never_initializes_missing_database(tmp_path):
    commands = SupervisorCommandRepository(tmp_path/'absent'/'commands.db')
    from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepositoryError
    with pytest.raises(SupervisorCommandRepositoryError):
        commands.append_runtime_input_permit_audit(command_id='cmd_x', request_id='ri_'+'a'*32,
            machine_id='m1', authority_revision='1', issued_at=NOW, expires_at=NOW+2)
    assert not commands.db_path.exists()


@pytest.mark.parametrize('mutation', ('queued', 'undispatched', 'wire-request', 'wire-target', 'expired'))
def test_runtime_permit_audit_rereads_delivered_command_and_actual_wire(tmp_path, mutation):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    result = native_submit(native)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='delivered',dispatched_s=?", (NOW,))
        if mutation == 'queued':
            conn.execute("UPDATE supervisor_commands SET status='queued'")
        elif mutation == 'undispatched':
            conn.execute('UPDATE supervisor_commands SET dispatched_s=0')
        elif mutation == 'expired':
            conn.execute('UPDATE supervisor_commands SET expires_s=?', (NOW+1,))
        else:
            wire = json.loads(conn.execute('SELECT wire_json FROM supervisor_commands').fetchone()[0])
            if mutation == 'wire-request':
                wire['payload']['request_id'] = 'ri_'+'f'*32
            else:
                wire['target']['session_id'] = 'runner_other'
            conn.execute('UPDATE supervisor_commands SET wire_json=?', (json.dumps(wire),))
    from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepositoryError
    with pytest.raises(SupervisorCommandRepositoryError):
        commands.append_runtime_input_permit_audit(command_id=result['command_id'],
            request_id=result['request_id'], machine_id=runtime_scope().machine_id,
            authority_revision='7', issued_at=NOW, expires_at=NOW+2)
    assert commands.audit_recent() == []


@pytest.mark.parametrize('stop', ('terminate_session', 'quarantine_session'))
@pytest.mark.parametrize('operation', ('steer', 'interrupt'))
def test_original_repository_atomic_insert_rechecks_stop_after_service_snapshot(tmp_path, monkeypatch, stop, operation):
    path = tmp_path/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    native = install_runtime(path, tmp_path/'backup')
    key, _ = generate_ed25519_keypair()
    service = SupervisorService(signing_key=key, now_fn=lambda: NOW,
        command_repository=commands, native_input_enabled=True)
    target = runtime_scope()
    service.enqueue(target.machine_id, target.session_id, target.attempt_id, stop, 'operator_requested')
    # Reproduce the service snapshot losing a race. The original outbox
    # transaction still must enforce the higher-priority command atomically.
    monkeypatch.setattr(commands, 'target_owner', lambda *_a, **_kw: None)
    request_id = 'ri_'+'a'*32
    payload = {'request_id': request_id, 'expected_runtime_generation': GEN}
    if operation == 'steer':
        payload['text'] = 'supplement'
    with native._transaction(write=True) as conn:
        with pytest.raises(SupervisorServiceError, match='resume_superseded'):
            service.enqueue_runtime_input(target, operation, payload, request_id, connection=conn)
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1
