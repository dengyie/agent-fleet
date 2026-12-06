"""Claude flags and user-message echoes cannot establish live-input authority."""
from __future__ import annotations

from dataclasses import FrozenInstanceError, asdict

import pytest

from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)
from tools.providers.runtime_input import RuntimeBindingRegistry


def probe(**changes):
    from tools.providers.claude_stream import ClaudeStreamProbe
    return ClaudeStreamProbe(**{'version': '2.1.318', 'schema_digest': '',
        'supports_ack_identity': False, 'supports_exact_turn': False,
        'supports_interrupt': False, **changes})


@pytest.fixture
def binding():
    return RuntimeBindingRegistry().bind('public-session', native_identity='native-private',
        native_turn='native-turn-private', account_digest='a' * 64,
        workspace_digest='b' * 64, epoch=4,
        runtime_protocol='claude-stream-json', protocol_version='2.1.318')


def test_resume_flag_or_replayed_user_echo_cannot_enable_live_steer():
    from tools.session.probes.claude import match
    flags = match('--print --resume --output-format stream-json --replay-user-messages')
    assert flags['spawn'] and flags['resume'] and flags['structured_stream']
    assert probe().capabilities() == frozenset()
    # Claimed evidence is still ineligible until a reviewed exact native
    # schema/version is in the implementation's explicit allowlist.
    assert probe(schema_digest='c' * 64, supports_ack_identity=True,
        supports_exact_turn=True, supports_interrupt=True).capabilities() == frozenset()


@pytest.mark.parametrize('version', ['', None, True, 2.1, ' 2.1.318', '2.1.318 ',
    '2.1', '2.1.318\n', '2.1.318/private', '2.1.318\x00', '2.' + '1' * 129])
def test_probe_rejects_non_exact_or_unbounded_version(version):
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_probe'):
        probe(version=version)


@pytest.mark.parametrize('value', [None, True, [], 'c' * 63, 'C' * 64,
    'g' * 64, 'c' * 65, 'c' * 64 + '\n', '\ud800'])
def test_probe_rejects_invalid_schema_digest(value):
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_probe'):
        probe(schema_digest=value)


@pytest.mark.parametrize('field', ['supports_ack_identity', 'supports_exact_turn',
    'supports_interrupt'])
@pytest.mark.parametrize('value', [0, 1, 'true', None, []])
def test_probe_evidence_bits_require_real_booleans(field, value):
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_probe'):
        probe(**{field: value})


def test_probe_is_immutable_and_contains_no_resume_or_native_identity():
    value = probe()
    with pytest.raises(FrozenInstanceError):
        value.supports_exact_turn = True
    assert set(asdict(value)) == {'version', 'schema_digest', 'supports_ack_identity',
        'supports_exact_turn', 'supports_interrupt'}


@pytest.mark.parametrize('enabled', [False, True])
def test_adapter_has_no_eligible_wire_and_never_starts_or_writes_native_process(
        binding, monkeypatch, enabled):
    import subprocess

    from tools.providers.claude_stream import ClaudeStreamAdapter
    from tools.providers.runtime_input import RuntimeBindingRegistry

    def unexpected_native_action(*_args, **_kwargs):
        pytest.fail('unsupported Claude facade attempted native startup/write')

    monkeypatch.setattr(subprocess, 'Popen', unexpected_native_action)
    monkeypatch.setattr(RuntimeBindingRegistry, 'bind', unexpected_native_action)
    adapter = ClaudeStreamAdapter(probe(schema_digest='c' * 64,
        supports_ack_identity=True, supports_exact_turn=True, supports_interrupt=True),
        binding=binding, enabled=enabled)
    assert adapter.active_handle is None
    assert adapter.capabilities(binding.session_id) == frozenset()
    steer = adapter.steer(binding.session_id, None, 'ri_steer', '原文 🌲')
    interrupt = adapter.interrupt(binding.session_id, None, 'ri_interrupt')
    assert steer == SteeringOutcome('ri_steer', 'rejected', 'unsupported_version')
    assert interrupt == InterruptOutcome('ri_interrupt', 'rejected', 'unsupported_version', False)
    assert adapter.steer(binding.session_id, None, 'ri_steer', '原文 🌲') == steer
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        adapter.reconcile(binding.session_id, 'ri_steer')
    assert 'native-private' not in repr(adapter)


def test_adapter_refuses_foreign_session_and_does_not_infer_receipts(binding):
    from tools.providers.claude_stream import ClaudeStreamAdapter
    adapter = ClaudeStreamAdapter(probe(), binding=binding)
    assert adapter.capabilities('foreign-session') == frozenset()
    assert adapter.steer('foreign-session', None, 'ri_1', 'text').reason_code == 'source_unavailable'
    assert adapter.interrupt('foreign-session', None, 'ri_2').reason_code == 'source_unavailable'
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        adapter.reconcile('foreign-session', 'ri_1')


@pytest.mark.parametrize('text', ['', None, True, 'x' * 2001, '🌲' * 2001, '\ud800'])
def test_adapter_keeps_n1_text_bounds_even_when_protocol_is_unsupported(binding, text):
    from tools.providers.claude_stream import ClaudeStreamAdapter
    adapter = ClaudeStreamAdapter(probe(), binding=binding)
    with pytest.raises(RuntimeInputError, match='invalid_payload'):
        adapter.steer(binding.session_id, None, 'ri_1', text)


@pytest.mark.parametrize('enabled', [1, 0, None, 'true'])
def test_adapter_requires_strict_boolean_gate(binding, enabled):
    from tools.providers.claude_stream import ClaudeStreamAdapter
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_gate'):
        ClaudeStreamAdapter(probe(), binding=binding, enabled=enabled)
