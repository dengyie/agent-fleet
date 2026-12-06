"""Owned attachments share exact generation, private mailbox and original writer."""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from fleet_core.locking import OwnedLock
from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)
from tools.providers.codex_app_server import (
    CodexAppServerAdapter,
    CodexAttachmentIdentity,
    CodexCompletionLedger,
)
from tools.providers.codex_app_server_codec import CodexAppServerTransport
from tools.providers.codex_app_server_worker import CodexAppServerWorker
from tools.providers.runtime_input import RuntimeBindingRegistry, SessionInputLane
from tools.providers.runtime_input_mailbox import RuntimeInputMailbox

PEER = Path(__file__).parent / 'fixtures/providers/codex_app_server_runtime_peer.py'
THREAD, TURN = 'private-thread-1', 'private-turn-1'


def stack(tmp_path, mode='accepted', *, enabled=True, identity=True):
    log = tmp_path / 'wire.jsonl'
    registry = RuntimeBindingRegistry()
    binding = registry.bind('session-1', native_identity=THREAD, native_turn=TURN,
        account_digest='a' * 64, workspace_digest='b' * 64, epoch=4,
        runtime_protocol='codex-app-server', protocol_version='0.160.0')
    ledger = CodexCompletionLedger(registry)
    lane = SessionInputLane(registry, enabled=True, release_verifier=ledger.verify_release)
    writer = OwnedLock(tmp_path / 'original-writer.lock', purpose='fixture-original-native')
    lane.claim(binding, writer_lock=writer)
    transport = CodexAppServerTransport([sys.executable, '-u', str(PEER), mode, str(log)],
        request_timeout=.5, write_timeout=.2, close_timeout=.1)
    proof = CodexAttachmentIdentity.from_binding(binding) if identity else None
    adapter = CodexAppServerAdapter(transport, registry=registry, lane=lane,
        binding=binding, completion_ledger=ledger, identity_probe=lambda: proof, enabled=enabled)
    return registry, binding, lane, writer, transport, adapter, log


@pytest.fixture
def attached(tmp_path):
    values = stack(tmp_path)
    values[4].start()
    try:
        yield values
    finally:
        values[4].close()
        values[3].release()


def wire(log):
    return [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]


def controls(log):
    return [row for row in wire(log) if row.get('method') in {'turn/steer', 'turn/interrupt'}]


def wait_for(predicate, limit=1):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError('expected bounded fixture evidence')


def test_exact_attachment_is_private_and_requires_initialized_transport(attached):
    _, binding, _, _, transport, adapter, _ = attached
    assert adapter.capabilities(binding.session_id) == frozenset({'steer_native_turn', 'interrupt_native_turn'})
    assert adapter.capabilities('other-session') == frozenset()
    assert adapter.active_handle.startswith('nth_')
    assert TURN not in adapter.active_handle
    assert THREAD not in repr(CodexAttachmentIdentity.from_binding(binding))
    transport.close()
    assert adapter.capabilities(binding.session_id) == frozenset()


@pytest.mark.parametrize('field,value', [('thread_id', 'wrong-thread'), ('turn_id', 'wrong-turn'),
    ('account_digest', 'c' * 64), ('workspace_digest', 'd' * 64),
    ('protocol_version', '0.159.0'), ('worker_incarnation', 'f' * 32),
    ('runtime_generation', 'rig_' + 'f' * 64)])
def test_each_identity_dimension_refuses_before_native_write(attached, field, value):
    _, binding, _, _, _, adapter, log = attached
    proof = replace(CodexAttachmentIdentity.from_binding(binding), **{field: value})
    adapter.identity_probe = lambda: proof
    result = adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', '补充')
    assert result.state == 'rejected' and result.reason_code == 'account_binding_unverified'
    assert controls(log) == []


@pytest.mark.parametrize('enabled,identity,reason', [(False, True, 'unsupported_version'),
    (True, False, 'account_binding_unverified')])
def test_default_off_or_missing_identity_never_writes(tmp_path, enabled, identity, reason):
    _, binding, _, writer, transport, adapter, log = stack(tmp_path, enabled=enabled, identity=identity)
    transport.start()
    try:
        assert adapter.capabilities(binding.session_id) == frozenset()
        assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x') == SteeringOutcome('ri_1', 'rejected', reason)
        assert controls(log) == []
    finally:
        transport.close()
        writer.release()


def test_steer_exact_cas_accepted_is_immutable_and_never_starts_new_turn(attached):
    _, binding, lane, writer, _, adapter, log = attached
    first = adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', '补充')
    assert first == SteeringOutcome('ri_1', 'accepted', 'native_ack')
    assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', '补充') == first
    assert len(controls(log)) == 1
    assert controls(log)[0]['params'] == {'threadId': THREAD, 'expectedTurnId': TURN,
        'input': [{'type': 'text', 'text': '补充'}]}
    assert not any(row.get('method') in {'turn/start', 'thread/start', 'thread/resume'} for row in wire(log))
    assert writer.held and lane.check_queue(binding.session_id) == 'writer_busy'
    assert adapter.reconcile(binding.session_id, 'ri_1') == {
        'receipt': asdict(first), 'completion_observed': False, 'completion_status': None,
        'writer_released': False}
    with pytest.raises(RuntimeInputError, match='runtime_input_receipt_conflict'):
        adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'changed')


def test_wrong_handle_and_stale_generation_are_rejected_before_write(attached):
    registry, binding, lane, _, _, adapter, log = attached
    assert adapter.steer(binding.session_id, 'nth_' + 'a' * 32, 'ri_wrong', 'x').reason_code == 'stale_turn'
    replacement = registry.replace_turn(binding.session_id, 'private-turn-2',
        expected_generation=binding.runtime_generation)
    lane.advance_turn(binding, replacement)
    assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_old', 'x').reason_code == 'stale_runtime_generation'
    assert controls(log) == []


def test_interrupt_ack_does_not_complete_or_release_writer(attached):
    _, binding, lane, writer, _, adapter, log = attached
    result = adapter.interrupt(binding.session_id, adapter.active_handle, 'ri_stop')
    assert result == InterruptOutcome('ri_stop', 'accepted', 'native_ack', False)
    assert adapter.interrupt(binding.session_id, adapter.active_handle, 'ri_stop') == result
    assert len(controls(log)) == 1 and writer.held
    assert lane.check_queue(binding.session_id) == 'native_interrupt_pending'
    assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_later', 'x').reason_code == 'writer_busy'
    assert adapter.reconcile(binding.session_id, 'ri_stop')['completion_observed'] is False


@pytest.mark.parametrize('mode', ['wrong-thread', 'wrong-turn'])
def test_wrong_completion_cannot_release_original_writer(tmp_path, mode):
    _, binding, _, writer, transport, adapter, _ = stack(tmp_path, mode)
    transport.start()
    try:
        adapter.interrupt(binding.session_id, adapter.active_handle, 'ri_stop')
        time.sleep(.05)
        adapter.poll_events()
        assert writer.held
        assert adapter.reconcile(binding.session_id, 'ri_stop')['completion_observed'] is False
    finally:
        transport.close()
        writer.release()


def test_exact_later_completion_releases_writer_without_rewriting_ack(tmp_path):
    _, binding, lane, writer, transport, adapter, _ = stack(tmp_path, 'completion')
    transport.start()
    try:
        first = adapter.interrupt(binding.session_id, adapter.active_handle, 'ri_stop')
        wait_for(lambda: adapter.poll_events() and not writer.held)
        assert lane.check_queue(binding.session_id) is None
        assert adapter.reconcile(binding.session_id, 'ri_stop') == {'receipt': asdict(first),
            'completion_observed': True, 'completion_status': 'interrupted', 'writer_released': True}
        assert first.completion_observed is False
    finally:
        transport.close()
        writer.release()


def test_child_completion_is_required_after_foreground_completion(tmp_path):
    _, binding, _, writer, transport, adapter, _ = stack(tmp_path, 'child-late')
    transport.start()
    try:
        adapter.interrupt(binding.session_id, adapter.active_handle, 'ri_stop')
        wait_for(lambda: adapter.poll_events() and bool(adapter.list_children()))
        rows = adapter.list_children()
        assert rows[0]['handle'].startswith('nch_') and rows[0]['state'] == 'active'
        assert 'private-child' not in repr(rows)
        assert writer.held
        wait_for(lambda: adapter.poll_events() and not writer.held)
        assert adapter.list_children()[0]['state'] == 'completed'
    finally:
        transport.close()
        writer.release()


@pytest.mark.parametrize('mode,expected', [('lost-response', 'unknown'),
    ('wrong-turn-ack', 'unknown'), ('server-error', 'unknown')])
def test_uncertain_native_reply_is_unknown_and_never_replayed(tmp_path, mode, expected):
    _, binding, lane, writer, transport, adapter, log = stack(tmp_path, mode)
    transport.start()
    try:
        first = adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x')
        assert first.state == expected and first.reason_code == 'native_input_unknown'
        assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x') == first
        for _ in range(3):
            assert adapter.reconcile(binding.session_id, 'ri_1')['receipt'] == asdict(first)
        assert len(controls(log)) == 1 and writer.held
        assert lane.check_queue(binding.session_id) == 'native_input_unknown'
    finally:
        transport.close()
        writer.release()


def test_ack_then_disconnect_keeps_accepted_receipt_and_writer(tmp_path):
    _, binding, _, writer, transport, adapter, log = stack(tmp_path, 'ack-then-disconnect')
    transport.start()
    try:
        first = adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x')
        assert first.state == 'accepted'
        time.sleep(.08)
        adapter.poll_events()
        assert adapter.reconcile(binding.session_id, 'ri_1')['receipt'] == asdict(first)
        assert writer.held and len(controls(log)) == 1
    finally:
        transport.close()
        writer.release()


def test_worker_mailbox_dispatch_writes_before_wait_without_holding_lane(tmp_path):
    registry, binding, lane, writer, _transport, adapter, log = stack(tmp_path, 'delayed-response')
    worker = CodexAppServerWorker(adapter, registry=registry, lane=lane, binding=binding,
        mailbox_root=tmp_path / 'mailbox', enabled=True)
    worker.start()
    command = {'command_id': 'cmd_1', 'action': 'steer_native_turn', 'session_id': binding.session_id,
        'worker_incarnation': binding.worker_incarnation, 'payload': {'request_id': 'ri_1',
            'expected_runtime_generation': binding.runtime_generation, 'text': '补充'}}
    client = RuntimeInputMailbox(tmp_path / 'mailbox', session_id=binding.session_id, enabled=True)
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            submitted = pool.submit(client.submit, command)
            wait_for(lambda: bool(list((tmp_path / 'mailbox/commands').iterdir())))
            processed = pool.submit(worker.run_once)
            wait_for(lambda: len(controls(log)) == 1)
            assert pool.submit(lane.check_queue, binding.session_id).result(timeout=.05) == 'writer_busy'
            assert processed.result(timeout=1) == 1
            assert submitted.result(timeout=1).state == 'accepted'
        assert worker.run_once() == 0 and len(controls(log)) == 1
        assert writer.held
    finally:
        worker.close()
        writer.release()


def test_worker_defaults_off_and_does_not_spawn_or_create_mailbox(tmp_path):
    registry, binding, lane, writer, _, adapter, log = stack(tmp_path)
    worker = CodexAppServerWorker(adapter, registry=registry, lane=lane, binding=binding,
        mailbox_root=tmp_path / 'off')
    try:
        with pytest.raises(RuntimeInputError, match='unsupported_version'):
            worker.start()
        assert not log.exists() and not (tmp_path / 'off').exists()
    finally:
        writer.release()


def test_dispatch_cannot_write_without_the_exact_staged_slot(attached):
    _, binding, lane, _, _, adapter, log = attached
    payload = {'request_id': 'ri_1', 'expected_runtime_generation': binding.runtime_generation, 'text': 'x'}
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        adapter.begin_dispatch(binding, 'steer_native_turn', payload)
    assert lane.stage(binding, 'interrupt_native_turn', 'ri_other') is None
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        adapter.begin_dispatch(binding, 'steer_native_turn', payload)
    assert controls(log) == []


def test_private_observation_retains_only_bounded_identity_fields(attached):
    _, binding, _, _, _, adapter, _ = attached
    adapter._enqueue_notification('item/started', {'threadId': THREAD, 'turnId': TURN,
        'startedAtMs': 1, 'item': {'type': 'commandExecution', 'id': 'private-child',
            'status': 'inProgress', 'command': 'PRIVATE_COMMAND', 'cwd': '/private/path',
            'aggregatedOutput': 'private output' * 1000}})
    _, params, size = adapter._events.queue[0]
    assert size < 256 and 'PRIVATE_COMMAND' not in repr(params) and '/private/path' not in repr(params)
    assert adapter.poll_events() == 1
    assert adapter.list_children()[0]['state'] == 'active'
    assert binding.native_identity not in repr(adapter.list_children())


def test_account_update_blocks_new_writes_and_does_not_release_writer(attached):
    _, binding, _, writer, _, adapter, log = attached
    adapter._enqueue_notification('account/updated', {'account': 'PRIVATE_ACCOUNT'})
    assert adapter.poll_events() == 1
    assert adapter.capabilities(binding.session_id) == frozenset()
    assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x').state == 'rejected'
    assert writer.held and controls(log) == []


def test_observed_new_turn_rotates_generation_and_keeps_old_lane_blocked(attached):
    registry, binding, lane, writer, _, adapter, log = attached
    adapter._enqueue_notification('turn/started', {'threadId': THREAD,
        'turn': {'id': 'private-turn-replacement', 'status': 'inProgress', 'items': []}})
    adapter.poll_events()
    replacement = registry.current(binding.session_id)
    assert replacement.runtime_generation != binding.runtime_generation
    assert registry.check_binding(binding) == 'stale_runtime_generation'
    assert lane.check(replacement) == 'stale_runtime_generation'
    assert adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x').reason_code == 'stale_runtime_generation'
    assert writer.held and controls(log) == []


def test_completion_proof_is_opaque_exact_and_not_a_boolean(attached):
    _, binding, lane, writer, _, adapter, _ = attached
    assert lane.release_writer(binding, completion_observed=True, children_complete=True, proof=True) is False
    assert writer.held
    assert adapter.completion_ledger.verify_release(binding, object()) is False


def test_unsupported_collab_child_cannot_infer_child_completion(attached):
    _, binding, _, writer, _, adapter, _ = attached
    adapter._enqueue_notification('item/started', {'threadId': THREAD, 'turnId': TURN,
        'item': {'type': 'collabAgentToolCall', 'id': 'private-collab', 'tool': 'spawnAgent',
            'status': 'completed', 'receiverThreadIds': ['private-child-thread']}})
    adapter._enqueue_notification('turn/completed', {'threadId': THREAD,
        'turn': {'id': TURN, 'status': 'completed', 'items': []}})
    adapter.poll_events()
    assert writer.held and adapter.capabilities(binding.session_id) == frozenset()


def test_before_write_disconnect_is_rejected_without_native_retry(tmp_path):
    _, binding, _, writer, transport, adapter, log = stack(tmp_path, 'disconnect-before-write')
    transport.start()
    try:
        time.sleep(.05)
        result = adapter.steer(binding.session_id, adapter.active_handle, 'ri_1', 'x')
        assert result == SteeringOutcome('ri_1', 'rejected', 'source_unavailable')
        assert controls(log) == [] and writer.held
    finally:
        transport.close()
        writer.release()
