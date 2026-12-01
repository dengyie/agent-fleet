"""Private binding identity and one cooperative queue/steer/interrupt lane."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import threading

import pytest

from fleet_core.identity import ProcessIdentity
from fleet_core.locking import LockBusy, OwnedLock
from fleet_core.runtime_input import InterruptOutcome, RuntimeInputError, SteeringOutcome
from tools.providers.runtime_input import NativeChildRegistry, RuntimeBindingRegistry, SessionInputLane

ACCOUNT = 'a' * 64
WORKSPACE = 'b' * 64


@pytest.fixture
def registry():
    return RuntimeBindingRegistry()


def release_test_writers(lane):
    # Fixture teardown owns these handles; production has no force-release API.
    for entry in lane._entries.values():
        entry.writer.release()


def bind(registry, **changes):
    return registry.bind('session-1', native_identity='private-native-session',
        account_digest=ACCOUNT, workspace_digest=WORKSPACE, epoch=4,
        native_turn='private-active-turn', runtime_protocol='fixture', protocol_version='1.0', **changes)


def claim(tmp_path, registry):
    binding = bind(registry)
    lane = SessionInputLane(registry, enabled=True)
    writer = OwnedLock(tmp_path / 'shared-native-writer.lock', purpose='fixture-native-writer')
    lane.claim(binding, writer_lock=writer)
    return binding, lane, writer


def test_identical_binding_is_stable_but_active_turn_replacement_rotates(registry):
    first = bind(registry)
    assert bind(registry) == first
    second = registry.replace_turn('session-1', 'private-turn-2', expected_generation=first.runtime_generation)
    assert first.runtime_generation != second.runtime_generation
    assert registry.check('session-1', first.runtime_generation) == 'stale_runtime_generation'
    assert registry.check('session-1', second.runtime_generation, epoch=4) is None
    assert registry.check('session-1', second.runtime_generation, epoch=5) == 'stale_runtime_generation'
    with pytest.raises(RuntimeInputError, match='stale_runtime_generation'):
        registry.replace_turn('session-1', 'private-turn-3', expected_generation=first.runtime_generation)


@pytest.mark.parametrize('field,value', [('native_identity', 'replacement'),
    ('account_digest', 'c' * 64), ('workspace_digest', 'd' * 64), ('epoch', 5),
    ('runtime_protocol', 'other'), ('protocol_version', '2.0')])
def test_each_exact_binding_dimension_rotates_generation(registry, field, value):
    old = bind(registry)
    values = {'native_identity': old.native_identity, 'account_digest': ACCOUNT,
        'workspace_digest': WORKSPACE, 'epoch': 4, 'native_turn': old.native_turn,
        'runtime_protocol': 'fixture', 'protocol_version': '1.0', field: value}
    new = registry.bind('session-1', **values)
    assert old.runtime_generation != new.runtime_generation
    assert registry.check('session-1', old.runtime_generation) == 'stale_runtime_generation'


def test_registry_incarnation_is_new_and_native_fields_have_no_public_serializer(registry):
    one = bind(registry)
    two = bind(RuntimeBindingRegistry())
    assert one.worker_incarnation != two.worker_incarnation
    assert one.runtime_generation != two.runtime_generation
    assert 'private-native' not in repr(one) and 'private-active' not in repr(one)
    assert not hasattr(one, 'to_dict') and not hasattr(one, 'as_dict')
    assert set(one.reference()) == {'session_id', 'runtime_generation', 'worker_incarnation'}


@pytest.mark.parametrize('changes', [{'epoch': True}, {'epoch': -1}, {'account_digest': 'A' * 64},
    {'workspace_digest': ''}, {'native_identity': ''}, {'native_turn': '\ud800'},
    {'runtime_protocol': '../protocol'}, {'protocol_version': []}])
def test_invalid_binding_never_registers(registry, changes):
    values = {'native_identity': 'private-native', 'account_digest': ACCOUNT,
        'workspace_digest': WORKSPACE, 'epoch': 4, 'native_turn': 'turn-1',
        'runtime_protocol': 'fixture', 'protocol_version': '1.0', **changes}
    with pytest.raises(RuntimeInputError, match='invalid_runtime_binding'):
        registry.bind('session-1', **values)
    assert registry.check('session-1', 'rig_' + 'a' * 64) == 'source_unavailable'


def test_liveness_uses_exact_process_identity_and_fails_closed(registry, monkeypatch):
    binding = bind(registry)
    monkeypatch.setattr(ProcessIdentity, 'alive', lambda _: None)
    assert registry.check(binding.session_id, binding.runtime_generation) == 'source_unavailable'


def test_lane_defaults_off_without_creating_writer_lock(tmp_path, registry):
    binding = bind(registry)
    lane = SessionInputLane(registry)
    path = tmp_path / 'writer.lock'
    with pytest.raises(RuntimeInputError, match='unsupported_version'):
        lane.claim(binding, writer_lock=OwnedLock(path, purpose='fixture'))
    assert not path.exists()


def test_lane_requires_existing_writer_lock_seam_and_blocks_other_instances(tmp_path, registry):
    binding, lane, writer = claim(tmp_path, registry)
    try:
        assert lane.check(binding) is None and lane.writer_held(binding.session_id)
        competing = OwnedLock(writer.path, purpose='same-cooperative-writer')
        with pytest.raises(LockBusy):
            competing.acquire()
        assert lane.check_queue(binding.session_id) == 'writer_busy'
        with pytest.raises(RuntimeInputError, match='invalid_writer_lock'):
            SessionInputLane(registry, enabled=True).claim(binding, writer_lock=Path(writer.path))
    finally:
        release_test_writers(lane)


def test_interrupt_staging_blocks_steer_and_ack_does_not_release_writer(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    try:
        assert lane.stage(binding, 'interrupt_native_turn', 'ri_stop') is None
        assert lane.stage(binding, 'steer_native_turn', 'ri_later') == 'writer_busy'
        lane.finish(binding, 'interrupt_native_turn', InterruptOutcome('ri_stop', 'accepted', 'native_ack', False))
        assert lane.check_queue(binding.session_id) == 'native_interrupt_pending'
        assert lane.writer_held(binding.session_id)
        assert lane.stage(binding, 'steer_native_turn', 'ri_later') == 'writer_busy'
        assert lane.release_writer(binding, completion_observed=False, children_complete=True) is False
        assert lane.writer_held(binding.session_id)
    finally:
        release_test_writers(lane)


def test_unknown_steer_only_allows_explicit_interrupt_of_original_turn(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    try:
        assert lane.stage(binding, 'steer_native_turn', 'ri_input') is None
        original = SteeringOutcome('ri_input', 'unknown', 'native_input_unknown')
        lane.finish(binding, 'steer_native_turn', original)
        assert lane.check_queue(binding.session_id) == 'native_input_unknown'
        assert lane.stage(binding, 'steer_native_turn', 'ri_retry') == 'native_input_unknown'
        assert lane.stage(binding, 'interrupt_native_turn', 'ri_stop') is None
        lane.finish(binding, 'interrupt_native_turn', InterruptOutcome('ri_stop', 'accepted', 'native_ack', False))
        assert lane.outcome(binding.session_id, 'ri_input') == original
        assert lane.release_writer(binding, completion_observed=True, children_complete=False) is False
        assert lane.release_writer(binding, completion_observed=True, children_complete=True) is False
        assert lane.check_queue(binding.session_id) == 'native_interrupt_pending'
        assert lane.outcome(binding.session_id, 'ri_input') == original
    finally:
        release_test_writers(lane)


def test_stale_binding_or_forged_native_identity_cannot_stage(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    try:
        forged = replace(binding, native_turn='different-private-turn')
        assert lane.stage(forged, 'steer_native_turn', 'ri_1') == 'stale_runtime_generation'
        replacement = registry.replace_turn(binding.session_id, 'new-turn', expected_generation=binding.runtime_generation)
        assert lane.stage(binding, 'steer_native_turn', 'ri_1') == 'stale_runtime_generation'
        assert lane.stage(replacement, 'steer_native_turn', 'ri_1') == 'stale_runtime_generation'
    finally:
        release_test_writers(lane)


def test_turn_transition_keeps_the_same_writer_and_requires_exact_previous_binding(tmp_path, registry):
    binding, lane, writer = claim(tmp_path, registry)
    try:
        replacement = registry.replace_turn(binding.session_id, 'next-turn', expected_generation=binding.runtime_generation)
        lane.advance_turn(binding, replacement)
        assert writer.held and lane.check(replacement) is None
        assert lane.stage(binding, 'steer_native_turn', 'ri_stale') == 'stale_runtime_generation'
        assert lane.stage(replacement, 'steer_native_turn', 'ri_next') is None
    finally:
        release_test_writers(lane)


def test_unknown_turn_cannot_handoff_writer_to_replacement_generation(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    try:
        lane.stage(binding, 'steer_native_turn', 'ri_unknown')
        lane.finish(binding, 'steer_native_turn', SteeringOutcome('ri_unknown', 'unknown', 'native_input_unknown'))
        replacement = registry.replace_turn(binding.session_id, 'next-turn', expected_generation=binding.runtime_generation)
        with pytest.raises(RuntimeInputError, match='writer_busy'):
            lane.advance_turn(binding, replacement)
        assert lane.writer_held(binding.session_id)
        assert lane.check_queue(binding.session_id) == 'native_input_unknown'
    finally:
        release_test_writers(lane)


def test_lane_serializes_simultaneous_steer_interrupt_without_two_inflight_writes(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    barrier = threading.Barrier(2)
    def stage(action):
        barrier.wait(timeout=5)
        return lane.stage(binding, action, action)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(stage, ['steer_native_turn', 'interrupt_native_turn']))
        assert results.count(None) == 1 and results.count('writer_busy') == 1
    finally:
        release_test_writers(lane)


def test_receipt_is_immutable_and_aborted_before_write_can_be_retried(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    try:
        assert lane.stage(binding, 'steer_native_turn', 'ri_1') is None
        lane.abort_before_write(binding, 'steer_native_turn', 'ri_1')
        assert lane.stage(binding, 'steer_native_turn', 'ri_1') is None
        first = SteeringOutcome('ri_1', 'accepted', 'native_ack')
        lane.finish(binding, 'steer_native_turn', first)
        with pytest.raises(RuntimeInputError, match='runtime_input_receipt_conflict'):
            lane.finish(binding, 'steer_native_turn', SteeringOutcome('ri_1', 'rejected', 'native_error'))
        assert lane.outcome(binding.session_id, 'ri_1') == first
        assert lane.stage(binding, 'steer_native_turn', 'ri_2') is None
    finally:
        release_test_writers(lane)


def test_child_handles_are_opaque_owner_scoped_and_keep_parent_writer(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    children = NativeChildRegistry(registry, lane)
    try:
        handle = children.register(binding.session_id, 'private-child-123', binding.runtime_generation)
        assert children.register(binding.session_id, 'private-child-123', binding.runtime_generation) == handle
        assert handle.startswith('nch_') and len(handle) == 36
        assert children.list_children(binding.session_id) == ({'handle': handle, 'state': 'active'},)
        assert 'private-child' not in repr(children.list_children(binding.session_id))
        assert lane.release_writer(binding, completion_observed=True, children_complete=True) is False
        with pytest.raises(RuntimeInputError, match='source_unavailable'):
            children.stop_child('other-session', handle, binding.runtime_generation)
        with pytest.raises(RuntimeInputError, match='unsupported_version'):
            children.stop_child(binding.session_id, handle, binding.runtime_generation)
        children.observe_completed(binding.session_id, handle, binding.runtime_generation)
        with pytest.raises(RuntimeInputError, match='no_active_turn'):
            children.stop_child(binding.session_id, handle, binding.runtime_generation)
        assert lane.release_writer(binding, completion_observed=True, children_complete=True) is False
    finally:
        release_test_writers(lane)


def test_child_interrupt_ack_never_releases_child_writer(tmp_path, registry):
    binding, lane, _ = claim(tmp_path, registry)
    writes = []
    def stop(current, native_child):
        writes.append((current, native_child))
        return lambda: InterruptOutcome('ri_child_stop', 'accepted', 'native_ack', False)
    children = NativeChildRegistry(registry, lane, stop=stop)
    try:
        handle = children.register(binding.session_id, 'private-child-123', binding.runtime_generation)
        assert children.stop_child(binding.session_id, handle, binding.runtime_generation).completion_observed is False
        assert children.stop_child(binding.session_id, handle, binding.runtime_generation).completion_observed is False
        assert len(writes) == 1
        assert lane.release_writer(binding, completion_observed=True, children_complete=True) is False
        children.observe_completed(binding.session_id, handle, binding.runtime_generation)
        assert lane.release_writer(binding, completion_observed=True, children_complete=True) is False
    finally:
        release_test_writers(lane)


def test_writer_release_requires_owned_opaque_proof_and_explicit_verifier(tmp_path, registry):
    binding = bind(registry)
    proof = object()
    verified = []
    def verify(current, supplied):
        verified.append((current, supplied))
        return current == binding and supplied is proof
    lane = SessionInputLane(registry, enabled=True, release_verifier=verify)
    writer = OwnedLock(tmp_path / 'same-writer.lock', purpose='fixture')
    lane.claim(binding, writer_lock=writer)
    try:
        assert lane.release_writer(binding, completion_observed=True, children_complete=True) is False
        assert lane.release_writer(binding, completion_observed=True, children_complete=True, proof=True) is False
        assert lane.writer_held(binding.session_id)
        assert lane.release_writer(binding, completion_observed=True, children_complete=True, proof=proof) is True
        assert verified == [(binding, True), (binding, proof)]
        assert lane.check_queue(binding.session_id) is None
    finally:
        release_test_writers(lane)
