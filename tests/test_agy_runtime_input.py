"""The original ACP runtime cannot turn permissions/cancel into live input."""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import FrozenInstanceError, asdict

import pytest

from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)
from tools.providers.acp_mailbox import AcpMailbox
from tools.providers.acp_transport import AcpTransport
from tools.providers.agy_runtime import AgyRuntime
from tools.providers.runtime_input import RuntimeBindingRegistry

pytest_plugins = ('tests.test_acp_lifecycle_races',)


def active_adapter(peer, *, enabled=False):
    from tools.providers.agy_runtime_input import AgyRuntimeInputAdapter
    peer.runner.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        pending = AcpMailbox._read(peer.root / 'pending.json')
        with peer.runtime._lock:
            ready = bool(pending and peer.runtime.permissions and peer.runtime.transport.client_inflight)
        if ready:
            return AgyRuntimeInputAdapter(peer.runtime, session_id='runner_fixture', enabled=enabled)
        time.sleep(.005)
    pytest.fail('original ACP runtime did not reach its native permission wait')


def deny_new_writes(peer, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail('read-only ACP facade attempted another native command or owner')

    def original_owner_only(original):
        def guarded(*args, **kwargs):
            # The existing runner may still settle/cancel during fixture
            # teardown. Only that already-running owner retains its path.
            if threading.current_thread() is peer.runner:
                return original(*args, **kwargs)
            return unexpected(*args, **kwargs)
        return guarded

    for target, names in ((peer.runtime, ('run', 'cancel', '_settle')),
                          (peer.runtime.transport, ('request', 'notify'))):
        for name in names:
            monkeypatch.setattr(target, name, original_owner_only(getattr(target, name)))
    # live_owner may legitimately run the platform's read-only process probe.
    # Forbid new native ACP owners/transports without blocking that OS read.
    monkeypatch.setattr(AgyRuntime, '__init__', unexpected)
    monkeypatch.setattr(AcpTransport, '__init__', unexpected)
    monkeypatch.setattr(AcpMailbox, 'begin', unexpected)
    monkeypatch.setattr(AcpMailbox, 'publish', unexpected)
    monkeypatch.setattr(AcpMailbox, 'answer', unexpected)
    monkeypatch.setattr(AcpMailbox, 'cancel', unexpected)
    monkeypatch.setattr(RuntimeBindingRegistry, 'bind', unexpected)


@pytest.mark.parametrize('enabled', [False, True])
def test_real_permission_runtime_has_no_steer_or_native_interrupt(
        acp_peer_runtime, monkeypatch, enabled):
    peer = acp_peer_runtime
    adapter = active_adapter(peer, enabled=enabled)
    original = (peer.runtime.session_id, peer.runtime.invocation, peer.runtime.transport)
    wire_path = peer.root.parent / 'wire.jsonl'
    before = wire_path.read_bytes()
    deny_new_writes(peer, monkeypatch)
    assert adapter.session_capabilities == frozenset({'interactive_questions'})
    assert adapter.active_handle is None
    assert adapter.capabilities('runner_fixture') == frozenset()
    assert adapter.steer('runner_fixture', None, 'ri_steer', '补充 🌲') == (
        SteeringOutcome('ri_steer', 'rejected', 'unsupported_version'))
    assert adapter.interrupt('runner_fixture', None, 'ri_stop') == (
        InterruptOutcome('ri_stop', 'rejected', 'unsupported_version', False))
    assert adapter.writer_released() is False
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        adapter.reconcile('runner_fixture', 'ri_steer')
    assert wire_path.read_bytes() == before
    assert (peer.runtime.session_id, peer.runtime.invocation, peer.runtime.transport) == original
    assert 'agy_native_fixture' not in repr(adapter)


def test_snapshot_is_frozen_bounded_and_exposes_no_identity_or_content(acp_peer_runtime):
    adapter = active_adapter(acp_peer_runtime)
    snapshot = adapter.snapshot('runner_fixture')
    assert snapshot.pending_permissions == 1
    assert snapshot.client_inflight == 1
    assert snapshot.pending_background == 0
    assert snapshot.pending_tools == 0
    assert snapshot.transport_available is True
    assert snapshot.cancel_requested is False
    with pytest.raises(FrozenInstanceError):
        snapshot.pending_permissions = 0
    assert set(asdict(snapshot)) == {'pending_permissions', 'client_inflight',
        'pending_background', 'pending_tools', 'transport_available', 'cancel_requested'}
    encoded = json.dumps(asdict(snapshot))
    for private in (acp_peer_runtime.runtime.session_id, acp_peer_runtime.runtime.invocation,
                    str(acp_peer_runtime.root), 'Run fixture tests?', 'native_permission_1'):
        assert private not in encoded


@pytest.mark.parametrize('pending', ['background', 'tool', 'permission', 'client', 'none'])
def test_empty_or_busy_sets_never_prove_writer_release(acp_peer_runtime, pending):
    peer = acp_peer_runtime
    adapter = active_adapter(peer)
    with peer.runtime._lock, peer.runtime.transport._client_lock:
        peer.runtime.background_pending.clear()
        peer.runtime.tools.clear()
        peer.runtime.permissions.clear()
        peer.runtime.transport._client_inflight = 0
        if pending == 'background':
            peer.runtime.background_pending.add('private-background')
        elif pending == 'tool':
            peer.runtime.tools['private-tool'] = {'status': 'in_progress', 'result': 'PRIVATE_RESULT'}
        elif pending == 'permission':
            peer.runtime.permissions['private-permission'] = 'private-native-request'
        elif pending == 'client':
            peer.runtime.transport._client_inflight = 1
    try:
        snapshot = adapter.snapshot('runner_fixture')
        assert (snapshot.pending_background, snapshot.pending_tools,
            snapshot.pending_permissions, snapshot.client_inflight) == (
                int(pending == 'background'), int(pending == 'tool'),
                int(pending == 'permission'), int(pending == 'client'))
        assert adapter.writer_released() is False
        assert adapter.capabilities('runner_fixture') == frozenset()
    finally:
        # The original permission callback still owns its in-flight slot.
        with peer.runtime.transport._client_lock:
            peer.runtime.transport._client_inflight = 1


def test_existing_cancel_notification_is_not_exact_turn_completion(acp_peer_runtime, monkeypatch):
    peer = acp_peer_runtime
    adapter = active_adapter(peer)
    peer.runtime.cancel()
    assert peer.runtime._cancelled is True
    deadline = time.monotonic() + 1
    wire_path = peer.root.parent / 'wire.jsonl'
    while time.monotonic() < deadline:
        wire = [json.loads(line) for line in wire_path.read_text(encoding='utf-8').splitlines()]
        if any(row.get('method') == 'session/cancel' for row in wire):
            break
        time.sleep(.005)
    assert sum(row.get('method') == 'session/cancel' for row in wire) == 1
    before = wire_path.read_bytes()
    deny_new_writes(peer, monkeypatch)
    assert adapter.snapshot('runner_fixture').cancel_requested is True
    outcome = adapter.interrupt('runner_fixture', None, 'ri_1')
    assert outcome == InterruptOutcome('ri_1', 'rejected', 'unsupported_version', False)
    assert adapter.writer_released() is False
    assert wire_path.read_bytes() == before


@pytest.mark.parametrize('drift', ['foreign_session', 'native_session', 'invocation',
    'owner_pid', 'owner_start', 'owner_incarnation', 'owner_session', 'owner_state', 'workspace'])
def test_wrong_session_owner_or_runtime_never_writes(acp_peer_runtime, monkeypatch, drift):
    peer = acp_peer_runtime
    adapter = active_adapter(peer)
    target = 'runner_fixture'
    original_runtime = peer.runtime.session_id, peer.runtime.invocation, peer.runtime.cwd
    owner_path = peer.root / 'owner.json'
    raw_owner = owner_path.read_bytes()
    owner = json.loads(raw_owner)
    if drift == 'foreign_session':
        target = 'foreign-session'
    elif drift == 'native_session':
        peer.runtime.session_id = 'different-private-session'
    elif drift == 'invocation':
        peer.runtime.invocation = 'c' * 32
    elif drift == 'workspace':
        peer.runtime.cwd = '/different/private/workspace'
    else:
        key, value = {'owner_pid': ('pid', os.getpid() + 1000000),
            'owner_start': ('start_identity', 'different-private-start'),
            'owner_incarnation': ('incarnation', 'f' * 32),
            'owner_session': ('session_id', 'different-public-session'),
            'owner_state': ('state', 'completed')}[drift]
        owner[key] = value
        owner_path.write_text(json.dumps(owner), encoding='utf-8')
    deny_new_writes(peer, monkeypatch)
    try:
        assert adapter.capabilities(target) == frozenset()
        assert adapter.steer(target, None, 'ri_1', 'text').reason_code == 'source_unavailable'
        assert adapter.interrupt(target, None, 'ri_2').reason_code == 'source_unavailable'
        assert adapter.writer_released() is False
        with pytest.raises(RuntimeInputError, match='source_unavailable'):
            adapter.snapshot(target)
        with pytest.raises(RuntimeInputError, match='source_unavailable'):
            adapter.reconcile(target, 'ri_1')
    finally:
        peer.runtime.session_id, peer.runtime.invocation, peer.runtime.cwd = original_runtime
        owner_path.write_bytes(raw_owner)


@pytest.mark.parametrize('text', ['', None, True, 'x' * 2001, '🌲' * 2001, '\ud800'],
    ids=['empty', 'null', 'bool', 'too-many-characters', 'too-many-bytes', 'surrogate'])
def test_unsupported_steer_keeps_text_bounds(acp_peer_runtime, text):
    adapter = active_adapter(acp_peer_runtime)
    with pytest.raises(RuntimeInputError, match='invalid_payload'):
        adapter.steer('runner_fixture', None, 'ri_1', text)


@pytest.mark.parametrize('request_id', ['', None, True, 'a' * 129, 'ri/invalid', '\ud800'])
def test_unsupported_requests_require_bounded_public_request_ids(acp_peer_runtime, request_id):
    adapter = active_adapter(acp_peer_runtime)
    for invoke in (
        lambda: adapter.steer('runner_fixture', None, request_id, 'text'),
        lambda: adapter.interrupt('runner_fixture', None, request_id),
        lambda: adapter.reconcile('runner_fixture', request_id),
    ):
        with pytest.raises(RuntimeInputError, match='invalid_payload'):
            invoke()


@pytest.mark.parametrize('enabled', [0, 1, None, 'true'])
def test_gate_rejects_non_boolean_before_any_runtime_action(acp_peer_runtime, enabled):
    from tools.providers.agy_runtime_input import AgyRuntimeInputAdapter
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_gate'):
        AgyRuntimeInputAdapter(acp_peer_runtime.runtime, session_id='runner_fixture', enabled=enabled)


@pytest.mark.parametrize('field,value', [('permissions', []), ('background_pending', {}),
    ('tools', []), ('_cancelled', 1), ('_cancelled', float('nan')),
    ('client_inflight', True), ('client_inflight', float('nan')), ('client_inflight', -1),
    ('client_inflight', 17), ('tools', {'private': {'status': True}})],
    ids=['permission-list', 'background-dict', 'tools-list', 'cancel-integer', 'cancel-nan',
         'client-bool', 'client-nan', 'client-negative', 'client-overflow', 'tool-bool'])
def test_polluted_runtime_state_cannot_project_a_snapshot_or_write(
        acp_peer_runtime, monkeypatch, field, value):
    peer = acp_peer_runtime
    adapter = active_adapter(peer)
    target = peer.runtime.transport if field == 'client_inflight' else peer.runtime
    attr = '_client_inflight' if field == 'client_inflight' else field
    original = getattr(target, attr)
    setattr(target, attr, value)
    deny_new_writes(peer, monkeypatch)
    try:
        with pytest.raises(RuntimeInputError, match='source_unavailable'):
            adapter.snapshot('runner_fixture')
        assert adapter.capabilities('runner_fixture') == frozenset()
        assert adapter.writer_released() is False
    finally:
        setattr(target, attr, original)


@pytest.mark.parametrize('session_id', ['', None, True, 's' * 129, 'public/private'])
def test_constructor_requires_bounded_existing_public_session(acp_peer_runtime, session_id):
    from tools.providers.agy_runtime_input import AgyRuntimeInputAdapter
    with pytest.raises(RuntimeInputError, match='invalid_runtime_binding'):
        AgyRuntimeInputAdapter(acp_peer_runtime.runtime, session_id=session_id)


def test_constructor_rejects_a_duck_typed_parallel_runtime():
    from types import SimpleNamespace

    from tools.providers.agy_runtime_input import AgyRuntimeInputAdapter
    with pytest.raises(RuntimeInputError, match='invalid_runtime_binding'):
        AgyRuntimeInputAdapter(SimpleNamespace(session_id='private-native'),
            session_id='runner_fixture')
