"""Signed native input stays on its original process-owned mailbox and lane."""
from __future__ import annotations

import hashlib
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from fleet_core import control
from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
    runtime_target_digest,
)
from fleet_core.runtime_input_permit import issue_runtime_input_permit
from tests.test_runtime_input_supervisor import claim, runtime  # noqa: F401
from tools.providers.codex_app_server_worker import CodexAppServerWorker
from tools.supervisor.control_client import ControlClient, NonceStore


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z')


@pytest.fixture
def seat(request, tmp_path):
    r = request.getfixturevalue('runtime')
    lane = claim(r)
    writes = []

    def dispatch(binding, action, payload):
        writes.append((binding, action, dict(payload)))
        if action == 'interrupt_native_turn':
            return lambda: InterruptOutcome(payload['request_id'], 'accepted', 'native_ack', False)
        return lambda: SteeringOutcome(payload['request_id'], 'accepted', 'native_ack')

    adapter = SimpleNamespace(registry=r.registry, lane=lane, binding=r.binding,
        transport=SimpleNamespace(start=lambda: None, close=lambda: None),
        _eligibility=lambda _: None, poll_events=lambda: None, begin_dispatch=dispatch)
    worker = CodexAppServerWorker(adapter, registry=r.registry, lane=lane,
        binding=r.binding, mailbox_root=tmp_path / 'mailbox', enabled=True)
    worker.start()
    private, public = control.generate_ed25519_keypair()
    s = SimpleNamespace(r=r, lane=lane, worker=worker, writes=writes,
        private=private, public=public, tmp_path=tmp_path, requests=[], receipts=[], outcomes=[],
        permit_change=lambda value: value, authorize_status=200, upload_fail=False,
        after_authorize=lambda: None)

    def transport(path, body, headers):
        s.requests.append((path, body, dict(headers)))
        if path.endswith('/authorize'):
            if s.authorize_status != 200:
                return s.authorize_status, {'error': 'authorization_revoked'}
            command = s.current
            value = issue_runtime_input_permit(private,
                command_id=command['command_id'], request_id=command['payload']['request_id'],
                action=command['action'], session_id=r.binding.session_id, machine_id='node_1',
                target_digest=s.owner.target_digest,
                runtime_generation=r.binding.runtime_generation, authority_revision='1',
                issued_at=time.time(), command_expires_at=time.time() + 20).wire()
            value = s.permit_change(value)
            s.after_authorize()
            return 200, {'permit': value, 'request_id': 'trace_fixture'}
        if path.endswith('/outcomes'):
            s.outcomes.append(body)
            if s.upload_fail:
                raise OSError('fixture offline')
            return 200, {'ok': True}
        if path.endswith('/receipts'):
            s.receipts.append(body)
            return 200, {'ok': True}
        if path.endswith('/poll'):
            return 200, {'ok': True, 'commands': s.commands}
        raise AssertionError(path)

    s.transport = transport
    return s


def command(s, *, action='steer_native_turn', cid='cmd_1', request='ri_1'):
    payload = {'request_id': request,
        'expected_runtime_generation': s.r.binding.runtime_generation}
    if action == 'steer_native_turn':
        payload['text'] = '补充当前轮'
    now = time.time()
    body = {'command_id': cid, 'action': action,
        'target': {'machine_id': 'node_1', 'session_id': s.r.binding.session_id},
        'issued_at': stamp(now), 'expires_at': stamp(now + 60),
        'nonce': cid + '_nonce', 'reason_code': 'operator_requested'}
    if action in control.RUNTIME_INPUT_ACTIONS:
        body['payload'] = payload
    body['signature'] = control.sign_payload(s.private, control.payload_bytes(body))
    s.current = body
    return body


def register(s):
    s.owner = s.r.supervisor.register_runtime_input_owner(s.worker, enabled=True)
    return s.owner


def client(s, **changes):
    return ControlClient(hub_url='https://fixture.invalid', machine_id='node_1',
        credential='fixture-secret', hub_public_key=s.public,
        public_supervisor=s.r.supervisor, transport=s.transport,
        nonce_store=NonceStore(s.tmp_path / 'nonces'),
        **{'native_input_enabled': True, 'codex_app_server_input_enabled': True, **changes})


@contextmanager
def pumping(s, *, allow_stale=False):
    stop, errors = Event(), []

    def run():
        try:
            while not stop.wait(.002):
                s.worker.run_once()
        except Exception as exc:  # noqa: BLE001 - Assert thread errors on joining.
            errors.append(exc)

    thread = Thread(target=run)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(3)
        assert not thread.is_alive()
        assert not errors or allow_stale and all(isinstance(exc, RuntimeInputError)
            and exc.code == 'stale_runtime_generation' for exc in errors)


def test_runtime_actions_are_fixed_payloads_but_gates_default_off(seat):
    s = seat
    assert control.RUNTIME_INPUT_ACTIONS <= control.CONTROL_ACTIONS
    assert control.RUNTIME_INPUT_ACTIONS <= control.PAYLOAD_ACTIONS
    c = ControlClient(hub_url='', machine_id='node_1', credential='x',
        hub_public_key=s.public, public_supervisor=s.r.supervisor,
        transport=s.transport, nonce_store=NonceStore(s.tmp_path / 'nonces'))
    c._handle_command(command(s))
    assert s.receipts[-1]['status'] == 'rejected'
    assert s.receipts[-1]['reason'] == 'unsupported_action'
    assert not s.writes and not s.outcomes
    assert not any(path.endswith('/authorize') for path, *_ in s.requests)
    assert not (s.tmp_path / 'nonces' / 'runtime-input').exists()


@pytest.mark.parametrize('changes', [
    {'codex_app_server_input_enabled': False},
    {'claude_stream_input_enabled': True, 'codex_app_server_input_enabled': False},
    {'pi_rpc_input_enabled': True, 'codex_app_server_input_enabled': False},
    {'agy_acp_input_enabled': True, 'codex_app_server_input_enabled': False},
])
def test_independent_family_gates_never_follow_observations(seat, changes):
    s = seat
    register(s)
    client(s, **changes)._handle_command(command(s))
    assert s.receipts[-1]['status'] == 'rejected'
    assert not s.writes
    assert not any(path.endswith('/authorize') for path, *_ in s.requests)


def test_unregistered_original_owner_fails_closed(seat):
    s = seat
    client(s)._handle_command(command(s))
    assert s.receipts[-1]['reason'] == 'source_unavailable'
    assert not s.writes


def test_exact_owner_mailbox_executes_once_and_uploads_immutable_outcome(seat):
    s = seat
    register(s)
    c, cmd = client(s), command(s)
    with pumping(s):
        c._handle_command(cmd)
        c._handle_command(cmd)
        client(s)._handle_command({**cmd, 'payload': {'bad': 'duplicate cannot replay'}})
    assert len(s.writes) == 1
    assert all(r['status'] == 'succeeded' and r['reason'] == 'native_input_accepted'
               for r in s.receipts)
    assert all(o == {'command_id': 'cmd_1', 'outcome': {
        'request_id': 'ri_1', 'state': 'accepted', 'reason_code': 'native_ack'}} for o in s.outcomes)
    authorizations = [(body, headers) for path, body, headers in s.requests
                      if path.endswith('/authorize')]
    assert len(authorizations) == 1
    assert authorizations[0][0] == {'command_id': 'cmd_1'}
    assert authorizations[0][1]['X-Supervisor-Credential'] == 'node_1:fixture-secret'


@pytest.mark.parametrize('field,value', [
    ('machine_id', 'other'), ('target_digest', 'f' * 64),
    ('runtime_generation', 'rig_' + 'f' * 64), ('request_id', 'ri_other'),
    ('action', 'interrupt_native_turn'), ('signature', 'A' * 88),
])
def test_permit_scope_and_signature_checked_before_native_write(seat, field, value):
    s = seat
    register(s)
    def changed(permit):
        changed = {**permit, field: value}
        if field != 'signature':
            changed['signature'] = control.sign_payload(s.private,
                control.canonical_json_bytes({k: v for k, v in changed.items() if k != 'signature'}))
        return changed

    s.permit_change = changed
    with pumping(s):
        client(s)._handle_command(command(s))
    assert not s.writes
    assert s.receipts[-1]['status'] == 'rejected'


def test_unreachable_authority_does_not_dispatch(seat):
    s = seat
    register(s)
    s.authorize_status = 403
    with pumping(s):
        client(s)._handle_command(command(s))
    assert not s.writes
    assert s.receipts[-1]['reason'] == 'authorization_revoked'


@pytest.mark.parametrize('state', ['paused', 'quarantined', 'terminated'])
def test_state_is_rechecked_after_authorization_at_write(seat, state):
    s = seat
    register(s)

    def revoke():
        s.r.entry.manifest.state = state
        s.r.supervisor._persist(s.r.entry.manifest)

    s.after_authorize = revoke
    with pumping(s):
        client(s)._handle_command(command(s))
    assert not s.writes
    assert s.receipts[-1]['status'] == 'rejected'


def test_changed_private_generation_after_permit_cannot_write(seat):
    s = seat
    register(s)
    s.after_authorize = lambda: s.r.registry.replace_turn(s.r.binding.session_id, 'new_turn')
    with pumping(s, allow_stale=True):
        client(s)._handle_command(command(s))
    assert not s.writes
    assert s.receipts[-1]['status'] == 'rejected'


def test_upload_failure_retries_only_original_outcome(seat):
    s = seat
    register(s)
    s.upload_fail = True
    cmd, c = command(s), client(s)
    with pumping(s):
        c._handle_command(cmd)
    s.upload_fail = False
    s.commands = []
    client(s).poll_once()
    assert len(s.writes) == 1
    assert len(s.outcomes) >= 2 and s.outcomes[0] == s.outcomes[-1]
    assert sum(path.endswith('/authorize') for path, *_ in s.requests) == 1


def test_pending_durable_dispatch_restarts_unknown_without_resend(seat):
    s = seat
    register(s)
    c, cmd = client(s), command(s)
    assert c._native_input_store.begin(cmd)
    client(s)._handle_command(cmd)
    assert not s.writes
    assert s.receipts[-1]['status'] == 'failed'
    assert s.receipts[-1]['reason'] == 'native_input_unknown'
    assert s.outcomes[-1]['outcome']['state'] == 'unknown'
    assert not any(path.endswith('/authorize') for path, *_ in s.requests)


def test_disabling_feature_preserves_read_only_original_recovery(seat):
    s = seat
    register(s)
    c, cmd = client(s), command(s)
    assert c._native_input_store.begin(cmd)
    client(s, native_input_enabled=False)._handle_command(cmd)
    assert not s.writes
    assert s.receipts[-1]['status'] == 'failed'
    assert s.receipts[-1]['reason'] == 'native_input_unknown'
    assert s.outcomes[-1]['outcome']['state'] == 'unknown'


def test_registration_rejects_foreign_supervisor_and_cross_process_owner(seat, tmp_path):
    s = seat
    from tools.supervisor.supervisor import Supervisor
    other = Supervisor(tmp_path / 'foreign', 'node_1')
    with pytest.raises(RuntimeInputError):
        other.register_runtime_input_owner(s.worker, enabled=True)
    s.worker.binding = replace(s.worker.binding,
        owner=replace(s.worker.binding.owner, pid=2**30))
    with pytest.raises(RuntimeInputError):
        s.r.supervisor.register_runtime_input_owner(s.worker, enabled=True)


def test_poll_precedence_preserves_terminate_and_interrupt_before_steer(seat, monkeypatch):
    s = seat
    register(s)
    commands = [command(s, cid='steer', request='ri_steer'),
        command(s, action='interrupt_native_turn', cid='interrupt', request='ri_interrupt'),
        command(s, action='terminate_session', cid='terminate')]
    c, order = client(s), []
    monkeypatch.setattr(c, '_handle_command', lambda cmd: order.append(cmd['action']))
    s.commands = commands
    c.poll_once()
    assert order == ['terminate_session', 'interrupt_native_turn', 'steer_native_turn']


def test_interrupt_ack_keeps_completion_unobserved(seat):
    s = seat
    register(s)
    with pumping(s):
        client(s)._handle_command(command(s, action='interrupt_native_turn'))
    assert len(s.writes) == 1
    assert s.outcomes[-1]['outcome'] == {'request_id': 'ri_1', 'state': 'accepted',
        'reason_code': 'native_ack', 'completion_observed': False}
    assert s.lane.writer_held(s.r.binding.session_id)


def test_valid_permit_expiring_in_mailbox_is_denied_at_actual_write(seat):
    s = seat
    register(s)

    def short(permit):
        unsigned = {k: v for k, v in permit.items() if k != 'signature'}
        unsigned['expires_at'] = unsigned['issued_at'] + .05
        return {**unsigned, 'signature': control.sign_payload(s.private,
            control.canonical_json_bytes(unsigned))}

    s.permit_change = short
    c, cmd = client(s), command(s)
    thread = Thread(target=lambda: c._handle_command(cmd))
    thread.start()
    path = s.tmp_path / 'mailbox' / 'commands' / (hashlib.sha256(b'cmd_1').hexdigest() + '.json')
    deadline = time.monotonic() + 1
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(.002)
    assert path.exists()
    time.sleep(.06)
    s.worker.run_once()
    thread.join(3)
    assert not thread.is_alive()
    assert not s.writes
    assert s.receipts[-1]['reason'] == 'authorization_revoked'


def test_possible_write_failure_and_duplicate_remain_unknown(seat):
    s = seat

    def partial_write(*args):
        s.writes.append(args)
        raise OSError('fixture transport failure after write')

    s.worker.adapter.begin_dispatch = partial_write
    register(s)
    c, cmd = client(s), command(s)
    with pumping(s):
        c._handle_command(cmd)
        client(s)._handle_command(cmd)
    assert len(s.writes) == 1
    assert all(value['status'] == 'failed' and value['reason'] == 'native_input_unknown'
               for value in s.receipts)
    assert s.outcomes[0] == s.outcomes[-1]


def test_persisted_native_ack_is_never_downgraded_by_later_unknown(seat):
    s = seat
    register(s)
    c, cmd = client(s), command(s)
    with pumping(s):
        c._handle_command(cmd)
    c._finish_native_input(cmd, SteeringOutcome('ri_1', 'unknown', 'native_input_unknown'))
    assert s.outcomes[-1] == s.outcomes[0]
    assert s.receipts[-1]['status'] == 'succeeded'


def test_corrupt_dispatch_record_never_becomes_rejected_or_reexecutes(seat):
    s = seat
    register(s)
    c, cmd = client(s), command(s)
    assert c._native_input_store.begin(cmd)
    path = c._native_input_store._path(cmd['command_id'])
    path.write_text('{"broken":true}', encoding='utf-8')
    client(s)._handle_command(cmd)
    assert not s.writes
    assert s.receipts[-1]['status'] == 'failed'
    assert s.receipts[-1]['reason'] == 'native_input_unknown'


def test_original_mailbox_receipt_precedes_new_authority_or_state_checks(seat):
    s = seat
    cmd = command(s)
    envelope = {'command_id': cmd['command_id'], 'action': cmd['action'],
        'session_id': s.r.binding.session_id,
        'worker_incarnation': s.r.binding.worker_incarnation, 'payload': cmd['payload']}
    # Original owner wrote before this control client's local log existed.
    with pumping(s):
        original = s.worker.mailbox.submit(envelope, timeout=1)
    assert original.state == 'accepted'
    register(s)
    s.r.entry.manifest.state = 'terminated'
    s.r.supervisor._persist(s.r.entry.manifest)
    client(s)._handle_command(cmd)
    assert len(s.writes) == 1
    assert s.receipts[-1]['status'] == 'succeeded'
    assert s.outcomes[-1]['outcome']['state'] == 'accepted'
    assert not any(path.endswith('/authorize') for path, *_ in s.requests)


def test_original_mailbox_ack_recovers_crash_before_local_outcome_save(seat):
    s = seat
    cmd, c = command(s), client(s)
    assert c._native_input_store.begin(cmd)
    envelope = {'command_id': cmd['command_id'], 'action': cmd['action'],
        'session_id': s.r.binding.session_id,
        'worker_incarnation': s.r.binding.worker_incarnation, 'payload': cmd['payload']}
    with pumping(s):
        assert s.worker.mailbox.submit(envelope, timeout=1).state == 'accepted'
    register(s)
    client(s)._handle_command(cmd)
    assert len(s.writes) == 1
    assert s.outcomes[-1]['outcome']['state'] == 'accepted'
    assert s.receipts[-1]['status'] == 'succeeded'


def test_foreign_worker_guard_is_rejected(seat):
    s = seat
    s.worker._input_controller = object()
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        s.worker.run_once()
    assert not s.writes


def test_claim_target_digest_uses_original_five_field_scope(seat):
    s = seat
    owner = register(s)
    fields = {'machine_id': 'node_1', 'session_id': s.r.binding.session_id,
        'attempt_id': None, 'account_digest': 'a' * 64, 'workspace_digest': 'b' * 64}
    assert owner.target_digest == hashlib.sha256(control.canonical_json_bytes(fields)).hexdigest()
    assert runtime_target_digest(**fields) == owner.target_digest


@pytest.mark.parametrize('field,value', [('machine_id', ''), ('session_id', '../foreign'),
    ('attempt_id', True), ('account_digest', 'A' * 64), ('workspace_digest', 'b' * 63)])
def test_runtime_target_digest_rejects_noncanonical_scope(field, value):
    fields = {'machine_id': 'node_1', 'session_id': 'session_1', 'attempt_id': None,
        'account_digest': 'a' * 64, 'workspace_digest': 'b' * 64}
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_binding'):
        runtime_target_digest(**{**fields, field: value})
