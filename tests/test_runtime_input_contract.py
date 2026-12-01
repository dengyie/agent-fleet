"""Native input syntax is bounded; reserved actions grant no live capability."""
from dataclasses import FrozenInstanceError, asdict
from types import MappingProxyType

import pytest

from fleet_core import control
from fleet_core.runtime_input import (
    InterruptOutcome, RUNTIME_INPUT_REASONS, RUNTIME_INPUT_STATES,
    RuntimeInputCapability, RuntimeInputError, SteeringOutcome,
    validate_interrupt_payload, validate_steering_payload,
)

GENERATION = 'rig_' + 'a' * 64
STEER = {'request_id': 'ri_1', 'text': '继续', 'expected_runtime_generation': GENERATION}
INTERRUPT = {'request_id': 'ri_1', 'expected_runtime_generation': GENERATION}
LEGACY_ACTIONS = frozenset({'pause_session', 'resume_session', 'terminate_session',
    'quarantine_session', 'cancel_attempt', 'adopt', 'detach', 'append_user_turn',
    'apply_local_profile', 'configure_model', 'answer_native_request', 'manage_provider_account'})
LEGACY_PAYLOAD_ACTIONS = frozenset({'append_user_turn', 'apply_local_profile',
    'configure_model', 'answer_native_request', 'manage_provider_account'})


def test_reserved_actions_do_not_expand_legacy_issuance_or_dispatch():
    assert control.RUNTIME_INPUT_ACTIONS == frozenset({'steer_native_turn', 'interrupt_native_turn'})
    assert control.CONTROL_ACTIONS == LEGACY_ACTIONS
    assert control.PAYLOAD_ACTIONS == LEGACY_PAYLOAD_ACTIONS
    assert control.RUNTIME_INPUT_ACTIONS.isdisjoint(control.CONTROL_ACTIONS)
    assert control.RUNTIME_INPUT_ACTIONS.isdisjoint(control.FORBIDDEN_ACTIONS)
    assert control.RECEIPT_STATUSES == frozenset({
        'accepted', 'executing', 'succeeded', 'already_finished', 'failed', 'rejected'})


@pytest.mark.parametrize('action,payload', [('steer_native_turn', STEER), ('interrupt_native_turn', INTERRUPT)])
def test_reserved_payload_validator_is_pure_but_command_gate_stays_closed(action, payload):
    assert control.validated_control_payload(action, payload) == payload
    command = {'command_id': 'cmd_fixture', 'action': action,
        'target': {'machine_id': 'node-a', 'session_id': 'session-a'},
        'issued_at': '2026-12-02T00:00:00Z', 'expires_at': '2026-12-02T00:01:00Z',
        'nonce': 'fixture-nonce', 'reason_code': 'operator_requested', 'payload': payload}
    private, public = control.generate_ed25519_keypair()
    command['signature'] = control.sign_payload(private, control.payload_bytes(command))
    assert control.verify_payload(public, control.payload_bytes(command), command['signature'])
    assert control.validate_command(command, public_key=public, expected_machine='node-a',
        now=1796169600.0, nonce_used=lambda _: False) == (False, 'unsupported_action')
    with pytest.raises(ValueError, match='unsupported action'):
        control.command_from_dict(command)
    command['payload'] = {**payload, 'expected_runtime_generation': 'rig_' + 'b' * 64}
    assert not control.verify_payload(public, control.payload_bytes(command), command['signature'])


@pytest.mark.parametrize('validator,payload', [(validate_steering_payload, STEER),
    (validate_interrupt_payload, INTERRUPT)])
def test_payload_mapping_is_copied_without_mutating_or_normalizing(validator, payload):
    raw = dict(payload)
    result = validator(MappingProxyType(raw))
    assert type(result) is dict and result == raw
    result['request_id'] = 'ri_changed'
    assert raw == payload


@pytest.mark.parametrize('extra', ['method', 'params', 'native_turn_id', 'thread_id',
    'turn_handle', 'pid', 'cwd', 'argv', 'env', 'account_id', 'token', 'session_id',
    'completion_observed', 'schema_version'])
@pytest.mark.parametrize('validator,payload', [(validate_steering_payload, STEER),
    (validate_interrupt_payload, INTERRUPT)])
def test_payload_rejects_arbitrary_rpc_or_identity_fields(validator, payload, extra):
    with pytest.raises(RuntimeInputError, match='^invalid_payload$') as failure:
        validator({**payload, extra: '/private/fixture'})
    assert failure.value.code == 'invalid_payload' and failure.value.status == 400
    assert '/private/' not in str(failure.value)


@pytest.mark.parametrize('raw', [None, [], '', 1, True, {}, {'request_id': 'ri_1'}])
@pytest.mark.parametrize('validator', [validate_steering_payload, validate_interrupt_payload])
def test_payload_requires_exact_mapping_fields(validator, raw):
    with pytest.raises(ValueError, match='^invalid_payload$'):
        validator(raw)


def test_interrupt_cannot_carry_text_and_steer_cannot_omit_it():
    with pytest.raises(ValueError, match='^invalid_payload$'):
        validate_interrupt_payload(STEER)
    with pytest.raises(ValueError, match='^invalid_payload$'):
        validate_steering_payload(INTERRUPT)


@pytest.mark.parametrize('value', [None, True, 1, [], '', 'x' * 129, ' leading',
    'trailing ', '../path', 'ri:1', 'ri/1', 'ri\\1', 'ri\n', '请求', '\ud800'])
@pytest.mark.parametrize('validator,payload', [(validate_steering_payload, STEER),
    (validate_interrupt_payload, INTERRUPT)])
def test_request_identity_is_bounded_ascii_and_exact(validator, payload, value):
    with pytest.raises(ValueError, match='^invalid_payload$'):
        validator({**payload, 'request_id': value})


@pytest.mark.parametrize('value', [None, True, 1, [], '', 'a' * 64, 'rig_' + 'a' * 63,
    'rig_' + 'a' * 65, 'rig_' + 'A' * 64, GENERATION + '\n', 'rig_' + 'g' * 64])
@pytest.mark.parametrize('validator,payload', [(validate_steering_payload, STEER),
    (validate_interrupt_payload, INTERRUPT)])
def test_generation_is_exact_opaque_lower_hex(validator, payload, value):
    with pytest.raises(ValueError, match='^invalid_payload$'):
        validator({**payload, 'expected_runtime_generation': value})


def test_utf8_and_codepoint_boundaries_preserve_text():
    for text in ('继续', '🌲' * 2000, 'x' * 2000, ' line one\n\tline two '):
        assert validate_steering_payload({**STEER, 'text': text})['text'] == text
    assert len(validate_steering_payload({**STEER, 'text': '🌲' * 2000})['text'].encode('utf-8')) == 8000
    assert validate_steering_payload({**STEER, 'request_id': 'x' * 128})['request_id'] == 'x' * 128


@pytest.mark.parametrize('text', ['', 'x' * 2001, '🌲' * 2001, '\ud800', 'x\udfff', None, 1, [], True])
def test_invalid_text_is_rejected_without_echo(text):
    with pytest.raises(RuntimeInputError, match='^invalid_payload$'):
        validate_steering_payload({**STEER, 'text': text})


def test_canonical_payload_is_key_order_independent_and_json_safe():
    original = validate_steering_payload({**STEER, 'text': '🌲继续'})
    reverse = dict(reversed(list(original.items())))
    assert control.canonical_json_bytes(original) == control.canonical_json_bytes(reverse)
    assert b'\\ud83c\\udf32' in control.canonical_json_bytes(original)


def test_runtime_outcome_enums_are_exact_and_do_not_claim_task_completion():
    assert RUNTIME_INPUT_STATES == frozenset({'accepted', 'rejected', 'unknown'})
    assert RUNTIME_INPUT_REASONS == frozenset({'native_ack', 'stale_runtime_generation',
        'stale_turn', 'no_active_turn', 'writer_busy', 'authorization_revoked',
        'account_binding_unverified', 'unsupported_version', 'source_unavailable',
        'native_error', 'native_input_unknown', 'interrupted'})
    assert asdict(SteeringOutcome('ri_1', 'accepted', 'native_ack')) == {
        'request_id': 'ri_1', 'state': 'accepted', 'reason_code': 'native_ack'}
    assert asdict(InterruptOutcome('ri_1', 'accepted', 'native_ack', False)) == {
        'request_id': 'ri_1', 'state': 'accepted', 'reason_code': 'native_ack',
        'completion_observed': False}


@pytest.mark.parametrize('outcome,args', [(SteeringOutcome, ()), (InterruptOutcome, (False,))])
@pytest.mark.parametrize('field,value', [('request_id', ''), ('request_id', '../native'),
    ('request_id', 'x' * 129), ('state', 'completed'), ('state', 'succeeded'),
    ('state', 'dispatching'), ('state', []), ('reason_code', 'arbitrary-detail'),
    ('reason_code', []), ('reason_code', None)])
def test_outcome_identity_state_and_reason_fail_closed(outcome, args, field, value):
    fields = {'request_id': 'ri_1', 'state': 'unknown', 'reason_code': 'native_input_unknown'}
    fields[field] = value
    if args:
        fields['completion_observed'] = args[0]
    with pytest.raises(RuntimeInputError, match='^invalid_runtime_input_outcome$'):
        outcome(**fields)


@pytest.mark.parametrize('completion', [None, 0, 1, '', 'true', [], {}])
def test_interrupt_completion_observed_is_strict_bool(completion):
    with pytest.raises(RuntimeInputError, match='^invalid_runtime_input_outcome$'):
        InterruptOutcome('ri_1', 'accepted', 'native_ack', completion)


def test_outcomes_and_capabilities_are_immutable():
    for value in (SteeringOutcome('ri_1', 'unknown', 'native_input_unknown'),
            InterruptOutcome('ri_1', 'accepted', 'interrupted', True),
            RuntimeInputCapability(False, False, 'codex_app_server', '0.1.0', GENERATION)):
        with pytest.raises(FrozenInstanceError):
            value.runtime_generation = GENERATION


@pytest.mark.parametrize('changes', [{'steer': 1}, {'interrupt': None}, {'runtime_protocol': ''},
    {'runtime_protocol': '/private/protocol'}, {'runtime_protocol': 'x' * 65},
    {'runtime_protocol': []}, {'protocol_version': ''}, {'protocol_version': 'x' * 129},
    {'protocol_version': '1.0\n'}, {'protocol_version': 'native/v1'},
    {'runtime_generation': 'rig_bad'}])
def test_capability_is_syntax_only_strict_and_bounded(changes):
    fields = {'steer': False, 'interrupt': False, 'runtime_protocol': 'codex_app_server',
        'protocol_version': '0.1.0-fixture+schema1', 'runtime_generation': GENERATION}
    with pytest.raises(RuntimeInputError, match='^invalid_runtime_input_capability$'):
        RuntimeInputCapability(**{**fields, **changes})


def test_capability_contains_only_explicit_flags_and_opaque_generation():
    value = RuntimeInputCapability(False, False, 'codex_app_server', '0.1.0-fixture+schema1', GENERATION)
    assert asdict(value) == {'steer': False, 'interrupt': False,
        'runtime_protocol': 'codex_app_server', 'protocol_version': '0.1.0-fixture+schema1',
        'runtime_generation': GENERATION}


def test_unknown_action_and_legacy_payload_boundaries_stay_closed():
    with pytest.raises(ValueError, match='unsupported_action'):
        control.validated_control_payload('native_rpc', STEER)
    assert control.validated_control_payload('append_user_turn', {'text': 'continue'}) == {'text': 'continue'}
    with pytest.raises(ValueError, match='invalid_payload'):
        control.validated_control_payload('append_user_turn', STEER)
