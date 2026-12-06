"""Shared Supervisor/queue writer boundary; no production runtime is enabled."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fleet_core.locking import LockBusy
from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)
from tools.providers.runtime_input import RuntimeBindingRegistry
from tools.providers.runtime_input_mailbox import RuntimeInputMailbox
from tools.supervisor import queue_evidence
from tools.supervisor.handles import _ManagedEntry
from tools.supervisor.model import ManagedSessionManifest
from tools.supervisor.supervisor import CONTROL_ACTIONS, Supervisor

# Reuse the real ACP process/account/task/capture fixture without a vendor API.
pytest_plugins = ('tests.test_prompt_queue_node',)


@pytest.fixture
def runtime(tmp_path):
    cfg = SimpleNamespace(supervisor_manifest_dir=tmp_path / 'supervisor')
    supervisor = Supervisor(cfg.supervisor_manifest_dir, 'node_1')
    cwd = tmp_path / 'worktree'
    cwd.mkdir()
    manifest = ManagedSessionManifest(session_id='session_1', machine_id='node_1',
        process_group_id='grp_1', agent='codex')
    entry = _ManagedEntry(manifest, cwd=str(cwd), env={},
        resume_token='native-original', exe_path=sys.executable, control_epoch=4)
    supervisor._entries[manifest.session_id] = entry
    supervisor._persist(manifest)
    assert supervisor._continuations.save(entry)
    registry = RuntimeBindingRegistry()
    binding = registry.bind(manifest.session_id, native_identity=entry.resume_token,
        native_turn='turn-original', account_digest='a' * 64, workspace_digest='b' * 64,
        epoch=4, runtime_protocol='fixture', protocol_version='1')
    proof = object()
    state = SimpleNamespace(account_verified=True, release_ready=False)

    def binding_verifier(actual, identity):
        # A fixture's independent engine identity; deriving this from a public
        # session id or merely echoing actual would not be a production proof.
        return state.account_verified and actual == binding and identity['env'] == {}

    def release_verifier(actual, supplied):
        return actual == binding and supplied is proof and state.release_ready

    r = SimpleNamespace(cfg=cfg, supervisor=supervisor, entry=entry, registry=registry,
        binding=binding, proof=proof, state=state, verifier=binding_verifier,
        release_verifier=release_verifier, lanes=[])
    yield r
    # Fixture teardown owns these handles; production has no force-release API.
    for lane in r.lanes:
        for row in lane._entries.values():
            row.writer.release()


def claim(r, **changes):
    lane = r.supervisor.claim_runtime_input(r.cfg, r.registry, r.binding,
        **{'enabled': True, 'binding_verifier': r.verifier,
           'release_verifier': r.release_verifier, **changes})
    r.lanes.append(lane)
    return lane


def command(binding, *, command_id, request_id, action='steer_native_turn', text='继续'):
    payload = {'request_id': request_id,
        'expected_runtime_generation': binding.runtime_generation}
    if action == 'steer_native_turn':
        payload['text'] = text
    return {'command_id': command_id, 'action': action,
        'session_id': binding.session_id,
        'worker_incarnation': binding.worker_incarnation, 'payload': payload}


def staged(path, command_id):
    name = hashlib.sha256(command_id.encode()).hexdigest() + '.json'
    target = path / 'commands' / name
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if target.exists():
            return target
        time.sleep(.005)
    raise AssertionError('mailbox did not stage command')


def test_supervisor_runtime_input_defaults_off_without_disk_or_probe(runtime, monkeypatch):
    r = runtime
    monkeypatch.setattr(queue_evidence, 'load_identity',
        lambda *_: pytest.fail('disabled seam read private identity'))
    with pytest.raises(RuntimeInputError, match='unsupported_version'):
        r.supervisor.claim_runtime_input(r.cfg, r.registry, r.binding,
            binding_verifier=lambda *_: pytest.fail('disabled seam probed runtime'))
    assert not (r.cfg.supervisor_manifest_dir / 'native-writers').exists()
    assert {'steer_native_turn', 'interrupt_native_turn'} <= CONTROL_ACTIONS
    assert r.supervisor._runtime_input_owners == {}


def test_runtime_and_queue_compete_for_exact_existing_writer(runtime):
    r = runtime
    identity = queue_evidence.load_identity(r.cfg, r.binding.session_id)
    queue_writer = queue_evidence.writer_lock(r.cfg, identity)
    queue_writer.acquire()
    try:
        with pytest.raises(RuntimeInputError, match='writer_busy'):
            claim(r)
    finally:
        queue_writer.release()
    lane = claim(r)
    assert lane.check_staged(r.binding, 'steer_native_turn', 'ri_1') == 'source_unavailable'
    with pytest.raises(LockBusy):
        queue_writer.acquire()
    assert lane.writer_held(r.binding.session_id)
    assert lane.check(r.binding) is None


def test_missing_original_account_proof_does_not_claim_writer(runtime):
    r = runtime
    with pytest.raises(RuntimeInputError, match='account_binding_unverified'):
        claim(r, binding_verifier=None)
    r.state.account_verified = False
    with pytest.raises(RuntimeInputError, match='account_binding_unverified'):
        claim(r)
    assert not (r.cfg.supervisor_manifest_dir / 'native-writers').exists()


def test_mailbox_write_is_pinned_by_entry_then_lane_and_waiter_runs_unlocked(runtime, tmp_path):
    r = runtime
    lane = claim(r)
    mailbox = RuntimeInputMailbox.begin(tmp_path / 'mailbox', r.binding, enabled=True)
    client = RuntimeInputMailbox(tmp_path / 'mailbox', session_id=r.binding.session_id,
        enabled=True)
    value = command(r.binding, command_id='cmd_1', request_id='ri_1')
    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(client.submit, value, timeout=2)
        staged(mailbox.root, 'cmd_1')
        def dispatch(binding, action, payload):
            assert binding == r.binding and action == 'steer_native_turn'
            assert lane.check_staged(binding, action, payload['request_id']) is None
            assert lane.check_staged(binding, action, 'ri_other') == 'writer_busy'
            def other_thread_can_enter_entry():
                entered = r.entry.control_lock.acquire(blocking=False)
                if entered:
                    r.entry.control_lock.release()
                return entered
            with ThreadPoolExecutor(max_workers=1) as competitor:
                assert competitor.submit(other_thread_can_enter_entry).result(timeout=1) is False
            return lambda: (assert_unlocked(lane, r),
                SteeringOutcome(payload['request_id'], 'accepted', 'native_ack'))[1]
        assert mailbox.process_pending(r.registry, lane, dispatch) == 1
        assert submitted.result(timeout=2) == SteeringOutcome('ri_1', 'accepted', 'native_ack')
    assert lane.check_queue(r.binding.session_id) == 'writer_busy'


def assert_unlocked(lane, runtime):
    # Another thread must be able to pass the same entry->lane fence while the
    # adapter's acknowledgement waiter runs.
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(lane.check, runtime.binding).result(timeout=1) is None


def test_unknown_steer_and_interrupt_ack_retain_queue_writer_until_verified_release(runtime, tmp_path):
    r = runtime
    lane = claim(r)
    mailbox = RuntimeInputMailbox.begin(tmp_path / 'mailbox', r.binding, enabled=True)
    client = RuntimeInputMailbox(tmp_path / 'mailbox', session_id=r.binding.session_id,
        enabled=True)

    def dispatch_unknown(binding, action, payload):
        return lambda: SteeringOutcome(payload['request_id'], 'unknown', 'native_input_unknown')

    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(client.submit,
            command(r.binding, command_id='cmd_1', request_id='ri_1'), timeout=2)
        staged(mailbox.root, 'cmd_1')
        assert mailbox.process_pending(r.registry, lane, dispatch_unknown) == 1
        assert submitted.result(timeout=2).state == 'unknown'
    assert lane.check_queue(r.binding.session_id) == 'native_input_unknown'
    assert lane.stage(r.binding, 'steer_native_turn', 'ri_retry') == 'native_input_unknown'

    def dispatch_interrupt(binding, action, payload):
        return lambda: InterruptOutcome(payload['request_id'], 'accepted', 'native_ack', False)

    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(client.submit, command(r.binding, command_id='cmd_2',
            request_id='ri_stop', action='interrupt_native_turn'), timeout=2)
        staged(mailbox.root, 'cmd_2')
        assert mailbox.process_pending(r.registry, lane, dispatch_interrupt) == 1
        assert submitted.result(timeout=2).state == 'accepted'
    assert lane.check_queue(r.binding.session_id) == 'native_interrupt_pending'
    assert lane.release_writer(r.binding, completion_observed=True,
        children_complete=True, proof=r.proof) is False
    assert lane.writer_held(r.binding.session_id)

    # Only the trusted exact-turn completion verifier can authorize handoff.
    r.state.release_ready = True
    assert lane.release_writer(r.binding, completion_observed=True,
        children_complete=True, proof=r.proof) is True
    assert lane.check_queue(r.binding.session_id) is None
    identity = queue_evidence.load_identity(r.cfg, r.binding.session_id)
    queue_writer = queue_evidence.writer_lock(r.cfg, identity)
    queue_writer.acquire()
    queue_writer.release()


def test_entry_epoch_change_fences_new_write_and_refuses_release(runtime):
    r = runtime
    lane = claim(r)
    r.entry.control_epoch += 1
    assert lane.stage(r.binding, 'steer_native_turn', 'ri_stale') == 'stale_runtime_generation'
    r.state.release_ready = True
    assert lane.release_writer(r.binding, completion_observed=True,
        children_complete=True, proof=r.proof) is False
    assert lane.writer_held(r.binding.session_id)


@pytest.mark.parametrize('field,value', [('native_identity', 'other-native'),
    ('account_digest', 'c' * 64), ('workspace_digest', 'd' * 64), ('epoch', 5)])
def test_forged_original_binding_cannot_claim_writer(runtime, field, value):
    r = runtime
    forged = replace(r.binding, **{field: value})
    with pytest.raises(RuntimeInputError):
        r.supervisor.claim_runtime_input(r.cfg, r.registry, forged, enabled=True,
            binding_verifier=r.verifier)
    assert not (r.cfg.supervisor_manifest_dir / 'native-writers').exists()


def test_manifest_changed_by_independent_supervisor_fences_write(runtime):
    r = runtime
    lane = claim(r)
    other = Supervisor(r.cfg.supervisor_manifest_dir, 'node_1')
    disk = other._read_disk_manifest(r.binding.session_id)
    disk.state, disk.reason = 'terminated', 'terminated'
    other._persist(disk)
    assert r.entry.manifest.state == 'running'
    assert lane.stage(r.binding, 'steer_native_turn', 'ri_stale') == 'source_unavailable'
    r.state.release_ready = True
    assert lane.release_writer(r.binding, completion_observed=True,
        children_complete=True, proof=r.proof) is False
    assert lane.writer_held(r.binding.session_id)


def test_completed_after_stage_refuses_short_native_write_but_allows_proven_release(runtime):
    r = runtime
    lane = claim(r)
    assert lane.stage(r.binding, 'steer_native_turn', 'ri_1') is None
    other = Supervisor(r.cfg.supervisor_manifest_dir, 'node_1')
    disk = other._read_disk_manifest(r.binding.session_id)
    disk.state, disk.reason = 'terminated', 'completed'
    other._persist(disk)
    assert lane.check_staged(r.binding, 'steer_native_turn', 'ri_1') == 'no_active_turn'
    lane.abort_before_write(r.binding, 'steer_native_turn', 'ri_1')
    r.state.release_ready = True
    assert lane.release_writer(r.binding, completion_observed=True,
        children_complete=True, proof=r.proof) is True


def test_real_continuation_capture_observes_runtime_shared_writer(queue_runtime):
    """Actual queue admission is blocked by the Supervisor-claimed exact lock."""
    r = queue_runtime
    supervisor = r.supervisor
    entry = supervisor._entries[r.sid]
    identity = queue_evidence.load_identity(r.cfg, r.sid)
    task = json.loads((r.cfg.cache_dir / 'conversations' / (r.sid + '.json'))
        .read_text(encoding='utf-8'))
    frozen = queue_evidence.prove_binding(r.cfg, task, entry.manifest, identity)
    assert frozen is not None

    # This fixture's child already exited. Move the local fixture manifest
    # through the active-owner state only to exercise the explicit claim
    # boundary, then restore the real completed state before queue admission.
    entry.manifest.state, entry.manifest.reason = 'running', ''
    supervisor._persist(entry.manifest)
    registry = RuntimeBindingRegistry()
    binding = registry.bind(r.sid, native_identity=identity['resume_token'],
        native_turn='fixture-active-turn',
        account_digest=identity['env'].get('FIXTURE_ACCOUNT_DIGEST', 'a' * 64),
        workspace_digest=frozen['workspace_registration_identity'],
        epoch=entry.control_epoch, runtime_protocol='fixture', protocol_version='1')
    release = SimpleNamespace(ready=False)

    def binding_verifier(actual, private_identity):
        return (actual == binding and private_identity == identity
            and queue_evidence.prove_binding(r.cfg, task, entry.manifest,
                private_identity) == frozen)

    def release_verifier(actual, proof):
        return actual == binding and proof is release and release.ready

    lane = supervisor.claim_runtime_input(r.cfg, registry, binding, enabled=True,
        binding_verifier=binding_verifier, release_verifier=release_verifier)
    entry.manifest.state, entry.manifest.reason = 'terminated', 'completed'
    supervisor._persist(entry.manifest)

    # The production capture path loads original task/account/workspace proof,
    # derives queue_evidence.writer_lock, and must see this exact lock busy.
    outcome = r.controller.send(r.sid, 'must wait for runtime completion',
        'cmd_runtime_lock', require_queue=True)
    assert outcome == 'session_busy'
    assert lane.writer_held(r.sid)

    release.ready = True
    assert lane.release_writer(binding, completion_observed=True,
        children_complete=True, proof=release) is True
