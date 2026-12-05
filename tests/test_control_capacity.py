"""Real signed outbox replay must survive capacity busy without consuming nonce."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import time

import pytest

from fleet_core.control import canonical_json_bytes, generate_ed25519_keypair, sign_payload
from hub.application.supervisor_service import SupervisorService
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tools.supervisor.control_client import ControlClient, NonceStore
from tools.supervisor.execution_capacity import CapacityKey, ExecutionCapacity
from tools.supervisor.model import ManagedSessionManifest
from tools.supervisor.supervisor import Supervisor


def signed_command(private, session: str, action: str, *, number: int = 1, payload=None) -> dict:
    now = time.time()
    iso = lambda stamp: datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')
    body = {'command_id': f'cmd_{number:032x}', 'action': action,
        'target': {'machine_id': 'mac-local', 'session_id': session, 'attempt_id': None},
        'issued_at': iso(now), 'expires_at': iso(now + 300),
        'nonce': f'nonce-{number}', 'reason_code': 'operator_requested'}
    if payload is not None:
        body['payload'] = payload
    body['signature'] = sign_payload(private, canonical_json_bytes(body))
    return body


@pytest.mark.skipif(os.name == 'nt', reason='Hub outbox requires POSIX private-store ownership')
def test_busy_continuation_replays_same_wire_then_executes_once(tmp_path: Path) -> None:
    private, public = generate_ed25519_keypair()
    clock = [time.time()]
    repository = SupervisorCommandRepository(tmp_path / 'hub' / 'commands.db')
    repository.init()
    service = SupervisorService(signing_key=private, command_repository=repository, now_fn=lambda: clock[0],
                                append_user_turn_enabled=True)
    supervisor = Supervisor(tmp_path / 'sessions', 'mac-local')
    session = 'runner_fixture_a'
    manifest = ManagedSessionManifest(session, 'mac-local', 'group-original', agent='agy',
        state='terminated', reason='completed', capability_manifest={'resume': True})
    supervisor._persist(manifest)
    pool = ExecutionCapacity(tmp_path / 'capacity', 1)
    busy = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'already-running')
    nonce_store = NonceStore(tmp_path / 'nonces')
    executed, receipts = [], []

    class Continuation:
        def send(self, sid, text, command_id=None, *, capacity_lease=None, start_deadline=None):
            assert capacity_lease is not None
            executed.append((sid, text, command_id))
            assert capacity_lease.release()
            return 'appended'

    def transport(path, data, headers):
        receipts.append(data)
        service.receipt(data['command_id'], data['status'], data['reason'], machine='mac-local')
        return 200, {'ok': True}

    client = ControlClient(hub_url='https://fixture.invalid', machine_id='mac-local', credential='fixture',
        hub_public_key=public, public_supervisor=supervisor, nonce_store=nonce_store,
        transport=transport, continuation=Continuation(), execution_capacity=pool)
    wire = service.enqueue('mac-local', session, None, 'append_user_turn', 'operator', payload={'text': 'next'})
    delivered = service.poll('mac-local')[0]
    client._handle_command(delivered)
    assert not executed and not receipts
    assert not nonce_store.used(delivered['nonce'])
    assert service.command_status(wire['command_id']) == 'delivered'
    assert busy.release()
    clock[0] += service._delivery_lease_s + 1
    again = service.poll('mac-local')[0]
    assert again == delivered
    client._handle_command(again)
    client._handle_command(again)
    assert executed == [(session, 'next', wire['command_id'])]
    assert nonce_store.used(delivered['nonce'])
    assert len(receipts) == 2 and receipts[0] == receipts[1]
    assert pool.snapshot()['active'] == 0


@pytest.mark.skipif(os.name == 'nt', reason='Hub outbox requires POSIX private-store ownership')
def test_full_capacity_still_delivers_control_behind_large_turn_backlog(tmp_path: Path) -> None:
    private, _ = generate_ed25519_keypair()
    repository = SupervisorCommandRepository(tmp_path / 'hub' / 'commands.db')
    repository.init()
    service = SupervisorService(signing_key=private, command_repository=repository, append_user_turn_enabled=True)
    for index in range(25):
        service.enqueue('mac-local', f'runner_{index}', None, 'append_user_turn', 'operator', payload={'text': 'next'})
    cancel = service.enqueue('mac-local', 'runner_active', None, 'cancel_attempt', 'operator')
    answer = service.enqueue('mac-local', 'runner_waiting', None, 'answer_native_request', 'operator',
                             payload={'request_id': 'agy_' + 'a' * 32, 'selected': 'option_0'})
    delivered = service.poll('mac-local', execution_schema=1, accept_turns=False)
    assert {item['command_id'] for item in delivered} == {cancel['command_id'], answer['command_id']}
    assert len(service.poll('mac-local', execution_schema=1, accept_turns=True)) == 20


@pytest.mark.skipif(os.name == 'nt', reason='Hub outbox requires POSIX private-store ownership')
def test_capacity_poll_redelivers_original_command_after_short_backoff(tmp_path):
    private, _ = generate_ed25519_keypair()
    clock = [time.time()]
    repo = SupervisorCommandRepository(tmp_path / 'commands.db')
    repo.init()
    service = SupervisorService(signing_key=private, command_repository=repo,
        now_fn=lambda: clock[0], append_user_turn_enabled=True)
    service.enqueue('mac', 'runner_busy', None, 'append_user_turn', 'operator', payload={'text': 'next'})
    original = service.poll('mac', execution_schema=1)
    assert len(original) == 1
    assert service.poll('mac', execution_schema=1) == []
    clock[0] += 2.01
    assert service.poll('mac', execution_schema=1) == original


def test_slow_continuation_does_not_block_control_poll_or_duplicate_nonce(tmp_path, monkeypatch):
    import threading
    private, public = generate_ed25519_keypair()
    supervisor = Supervisor(tmp_path / 'sessions', 'mac-local')
    for sid in ('runner_slow', 'runner_other'):
        supervisor._persist(ManagedSessionManifest(sid, 'mac-local', sid + '-group', agent='agy',
            state='terminated', reason='completed', capability_manifest={'resume': True}))
    started, release = threading.Event(), threading.Event()
    calls, receipts = [], []
    pool = ExecutionCapacity(tmp_path / 'capacity', 2)

    class Continuation:
        active = False

        def send(self, sid, text, command_id=None, *, capacity_lease=None, start_deadline=None):
            calls.append(command_id)
            started.set()
            assert release.wait(5)
            capacity_lease.release()
            return 'appended'

    batches = []

    def transport(path, data, headers):
        if path.endswith('/poll'):
            return 200, {'ok': True, 'commands': batches.pop(0), 'execution_schema': 1}
        receipts.append(data)
        return 200, {'ok': True}

    client = ControlClient(hub_url='https://fixture.invalid', machine_id='mac-local', credential='fixture',
        hub_public_key=public, public_supervisor=supervisor, nonce_store=NonceStore(tmp_path / 'nonces'),
        transport=transport, continuation=Continuation(), execution_capacity=pool, async_turns=True)
    turn = signed_command(private, 'runner_slow', 'append_user_turn', payload={'text': 'next'})
    cancel = signed_command(private, 'runner_other', 'cancel_attempt', number=2)
    batches.extend([[turn], [turn, cancel]])
    monkeypatch.setattr(client, '_execute', lambda *args: ('succeeded', 'terminated'))
    try:
        assert client.poll_once()['ok']
        assert started.wait(1)
        assert client.active
        assert client.poll_once()['ok']
        assert len(calls) == 1
        assert [row['command_id'] for row in receipts] == [cancel['command_id']]
    finally:
        release.set()
        client.close()
    assert len(receipts) == 2
    assert pool.snapshot()['active'] == 0


def test_unconfirmed_stop_is_bounded_and_never_reports_success(tmp_path, monkeypatch):
    from tools.supervisor import control_client as module
    private, public = generate_ed25519_keypair()
    supervisor = Supervisor(tmp_path / 'sessions', 'mac-local')
    supervisor._persist(ManagedSessionManifest('runner_unknown', 'mac-local', 'group-original',
        agent='agy', state='launching', execution_id='exec-unconfirmed'))
    receipts = []
    def transport(path, data, headers):
        if path.endswith('/poll'):
            return 200, {'ok': True, 'commands': [], 'execution_schema': 1}
        receipts.append(data)
        return 200, {'ok': True}
    client = ControlClient(hub_url='https://fixture.invalid', machine_id='mac-local', credential='fixture',
        hub_public_key=public, public_supervisor=supervisor, nonce_store=NonceStore(tmp_path / 'nonces'),
        transport=transport, execution_capacity=ExecutionCapacity(tmp_path / 'capacity', 1))
    monkeypatch.setattr(client, '_execute', lambda *args: ('failed', 'control_pending'))
    cancel = signed_command(private, 'runner_unknown', 'cancel_attempt')
    clock = [100.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    client._handle_command(cancel)
    assert not receipts and client.active
    clock[0] += 31
    client.poll_once()
    assert not client.active
    assert [(row['status'], row['reason']) for row in receipts] == [('failed', 'execution_unknown')]


def test_once_drains_active_turns_and_keeps_polling_controls(monkeypatch):
    from types import SimpleNamespace
    from tools.supervisor import control_client_cli as cli
    flags = []
    class Client:
        draining = False
        active = False
        adoption_recovery_complete = True
        def poll_once(self):
            flags.append(self.draining)
            self.active = len(flags) < 3
            return {'ok': True, 'commands': 1}
    monkeypatch.setattr(cli, '_pump_bridges', lambda *args: None)
    monkeypatch.setattr(cli.client_runtime, 'announce', lambda *args: None)
    monkeypatch.setattr(cli.time, 'sleep', lambda *args: None)
    assert cli._run(Client(), SimpleNamespace(once=True), 1) == 0
    assert flags == [False, True, True]
