"""The old generic issuer cannot bypass source-authorized runtime admission."""
import sqlite3

import pytest

from fleet_core.control import generate_ed25519_keypair, validate_command
from fleet_core.runtime_input_permit import verify_runtime_input_permit
from hub.application.supervisor_service import SupervisorService, SupervisorServiceError
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_runtime_input_service import GEN, SID, submit
from tests.test_runtime_input_service import runtime as runtime  # pytest fixture registration


@pytest.fixture
def issuer(runtime):
    service, state, clock, _ = runtime
    private, public = generate_ed25519_keypair()
    supervisor = SupervisorService(signing_key=private,
        command_repository=SupervisorCommandRepository(service.repository.db_path),
        now_fn=lambda: clock[0], native_input_enabled=True, ttl_s=100)
    service.supervisor = supervisor
    return service, state, clock, public


def test_runtime_generic_enqueue_is_always_rejected_even_with_gate(issuer):
    service, _, _, _ = issuer
    with pytest.raises(SupervisorServiceError, match='runtime_input_admission_required'):
        service.supervisor.enqueue('m1', SID, 'a1', 'steer_native_turn', 'operator_requested',
            payload={'request_id': 'ri_' + 'c' * 32, 'text': 'private', 'expected_runtime_generation': GEN})
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0


def test_real_original_outbox_signed_command_and_audited_permit(issuer):
    service, state, clock, public = issuer
    first = submit(service)
    commands = service.supervisor.poll('m1')
    assert len(commands) == 1
    command = commands[0]
    assert command['command_id'] == first['command_id']
    assert validate_command(command, public_key=public, expected_machine='m1', now=clock[0],
                            max_clock_skew_s=0, nonce_used=lambda _: False) == (True, 'allowed')
    permit = service.authorize_dispatch('m1', command['command_id'])
    assert verify_runtime_input_permit(public, permit, now=clock[0],
        command_id=first['command_id'], request_id=first['request_id'], action='steer_native_turn',
        machine_id='m1', session_id=SID, target_digest=state['binding'].target_digest,
        runtime_generation=GEN, command_expires_at=1100)
    audit = service.supervisor.audit_recent()
    permit_rows = [row for row in audit if row['event'] == 'runtime_input_permit']
    assert len(permit_rows) == 1
    assert set(permit_rows[0]) == {'event', 'command_id', 'request_id', 'machine_id',
                                  'authority_revision', 'issued_at', 'expires_at'}
    assert 'private' not in str(audit)


def test_hub_gate_off_advertises_no_native_actions_or_permits(issuer):
    service, _, _, _ = issuer
    private, _ = generate_ed25519_keypair()
    disabled = SupervisorService(signing_key=private)
    assert not {'steer_native_turn', 'interrupt_native_turn'} & disabled.available_actions()
    with pytest.raises(SupervisorServiceError, match='feature_disabled'):
        disabled.issue_runtime_input_permit()
    service.supervisor = disabled
    assert service.capability('owner', SID)['available'] is False


def test_raw_scope_without_live_original_transaction_cannot_issue(issuer):
    service, _, _, _ = issuer
    scope, _ = service._context('owner', SID)
    with sqlite3.connect(service.repository.db_path) as connection:
        with pytest.raises(SupervisorServiceError, match='runtime_input_admission_required'):
            service.supervisor.enqueue_runtime_input(scope, 'steer', {
                'request_id': 'ri_' + 'c' * 32, 'text': 'private', 'expected_runtime_generation': GEN},
                'ri_' + 'c' * 32, connection=connection)


def test_runtime_service_issuer_failure_rolls_back_all_original_tables(issuer, monkeypatch):
    service, _, _, _ = issuer
    original = service.supervisor.enqueue_runtime_input

    def broken(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('injected after original outbox insertion')

    monkeypatch.setattr(service.supervisor, 'enqueue_runtime_input', broken)
    with pytest.raises(RuntimeError, match='injected'):
        submit(service)
    assert service.repository.lookup(service._context('owner', SID)[0], 'token-1') is None
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0
