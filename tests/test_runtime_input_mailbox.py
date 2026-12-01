"""Literal worker and private records prove crash-safe, non-replaying input."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import base64
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import stat
import threading
import time

import pytest

from fleet_core.locking import OwnedLock
from fleet_core.runtime_input import InterruptOutcome, RuntimeInputError, SteeringOutcome
from tools.providers.runtime_input import RuntimeBindingRegistry, SessionInputLane
from tools.providers.runtime_input_mailbox import RuntimeInputMailbox


def release_test_writers(lane):
    # Fixture teardown owns these handles; production has no force-release API.
    for entry in lane._entries.values():
        entry.writer.release()


def command(binding, *, command_id='cmd_1', request_id='ri_1', action='steer_native_turn', text='继续'):
    payload = {'request_id': request_id, 'expected_runtime_generation': binding.runtime_generation}
    if action == 'steer_native_turn':
        payload['text'] = text
    return {'command_id': command_id, 'action': action, 'session_id': binding.session_id,
        'worker_incarnation': binding.worker_incarnation, 'payload': payload}


def setup(root):
    registry = RuntimeBindingRegistry()
    binding = registry.bind('session-1', native_identity='private-native', account_digest='a' * 64,
        workspace_digest='b' * 64, epoch=4, native_turn='private-turn',
        runtime_protocol='fixture', protocol_version='1.0')
    lane = SessionInputLane(registry, enabled=True)
    lane.claim(binding, writer_lock=OwnedLock(root.parent / (root.name + '-writer.lock'), purpose='fixture'))
    owner = RuntimeInputMailbox.begin(root, binding, enabled=True)
    return registry, binding, lane, owner


@pytest.fixture
def stack(tmp_path):
    values = setup(tmp_path / 'mailbox')
    try:
        yield values
    finally:
        release_test_writers(values[2])


def record_path(root, command_id='cmd_1'):
    return root / 'commands' / (hashlib.sha256(command_id.encode()).hexdigest() + '.json')


def wait_staged(root, command_id='cmd_1'):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        path = record_path(root, command_id)
        if path.exists():
            return path
        time.sleep(.005)
    raise AssertionError('worker command was not staged')


def run_once(stack, *, value=None, dispatch=None):
    registry, binding, lane, owner = stack
    value = value or command(binding)
    client = RuntimeInputMailbox(owner.root, session_id=binding.session_id, enabled=True)
    if dispatch is None:
        def dispatch(binding, action, payload):
            return lambda: SteeringOutcome(payload['request_id'], 'accepted', 'native_ack')
    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(client.submit, value, timeout=2)
        wait_staged(owner.root, value['command_id'])
        assert owner.process_pending(registry, lane, dispatch) == 1
        return submitted.result(timeout=3)


def test_default_off_does_not_create_mailbox(tmp_path):
    root = tmp_path / 'off'
    mailbox = RuntimeInputMailbox(root, session_id='session-1')
    with pytest.raises(RuntimeInputError, match='unsupported_version'):
        mailbox.submit({'anything': True})
    assert not root.exists()


def test_dispatch_is_durable_before_native_write_and_waiter_runs_without_lane_lock(stack):
    registry, binding, lane, owner = stack
    writes = []
    def dispatch(current, action, payload):
        raw = json.loads(record_path(owner.root).read_bytes())
        assert raw['state'] == 'dispatching' and raw['receipt'] is None
        assert base64.b64decode(raw['payload']['text_b64'], validate=True).decode('utf-8') == '继续'
        writes.append((current, action, payload))
        def wait():
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(lane.check_queue, binding.session_id).result(timeout=1) == 'writer_busy'
            return SteeringOutcome(payload['request_id'], 'accepted', 'native_ack')
        return wait
    result = run_once(stack, dispatch=dispatch)
    assert result == SteeringOutcome('ri_1', 'accepted', 'native_ack')
    assert len(writes) == 1
    client = RuntimeInputMailbox(owner.root, session_id=binding.session_id, enabled=True)
    assert client.submit(command(binding)) == result
    assert owner.process_pending(registry, lane, dispatch) == 0
    assert client.lookup('cmd_1') == asdict(result)


def test_duplicate_command_or_request_changed_payload_never_rewrites(stack):
    run_once(stack)
    _, binding, _, owner = stack
    before = record_path(owner.root).read_bytes()
    for value in (command(binding, text='changed'), command(binding, command_id='cmd_2')):
        with pytest.raises(RuntimeInputError, match='runtime_input_(command|request)_conflict'):
            owner.submit(value)
    assert record_path(owner.root).read_bytes() == before


@pytest.mark.parametrize('changes', [{'worker_incarnation': 'a' * 32},
    {'payload': {'request_id': 'ri_1', 'text': 'x', 'expected_runtime_generation': 'rig_' + 'b' * 64}},
    {'session_id': 'session-2'}])
def test_wrong_owner_incarnation_generation_or_session_refuses_before_write(stack, changes):
    _, binding, _, owner = stack
    with pytest.raises(RuntimeInputError):
        owner.submit({**command(binding), **changes})
    assert not record_path(owner.root).exists()


@pytest.mark.parametrize('extra', ['pid', 'cwd', 'method', 'native_identity', 'signature', 'owner'])
def test_internal_envelope_is_exact_and_not_arbitrary_rpc(stack, extra):
    _, binding, _, owner = stack
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_command'):
        owner.submit({**command(binding), extra: 'forged'})
    assert not record_path(owner.root).exists()


def test_max_utf8_payload_fits_private_16k_record_without_ascii_expansion(stack):
    result = run_once(stack, value=command(stack[1], text='🌲' * 2000))
    assert result.state == 'accepted'
    path = record_path(stack[3].root)
    assert path.stat().st_size <= 16384
    raw = json.loads(path.read_bytes())
    assert len(base64.b64decode(raw['payload']['text_b64'], validate=True)) == 8000


def test_private_modes_and_exact_owner_schema(stack):
    _, binding, _, owner = stack
    run_once(stack)
    raw = json.loads((owner.root / 'owner.json').read_bytes())
    assert raw['schema_version'] == 1 and raw['worker_incarnation'] == binding.worker_incarnation
    assert raw['pid'] == os.getpid() and raw['start_identity']
    assert 'private-native' not in repr(raw) and 'private-turn' not in repr(raw)
    for path in (owner.root, owner.root / 'commands'):
        if os.name != 'nt':
            assert stat.S_IMODE(path.stat().st_mode) == 0o700
    for path in (owner.root / 'owner.json', record_path(owner.root), owner.root / '.mailbox.lock'):
        if os.name != 'nt':
            assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize('mutation', ['extra', 'wrong-start', 'wrong-incarnation', 'nan', 'duplicate-key', 'bom', 'invalid-utf8', 'large'])
def test_malformed_or_unproven_owner_record_fails_closed(stack, mutation):
    _, binding, _, owner = stack
    path = owner.root / 'owner.json'
    value = json.loads(path.read_bytes())
    if mutation == 'extra': value['native_path'] = '/private/secret'
    if mutation == 'wrong-start': value['start_identity'] = 'wrong-process-start'
    if mutation == 'wrong-incarnation': value['worker_incarnation'] = 'f' * 32
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    if mutation == 'nan': raw = raw.replace(b'"epoch":4', b'"epoch":NaN')
    if mutation == 'duplicate-key': raw = b'{"schema_version":1,' + raw[1:]
    if mutation == 'bom': raw = b'\xef\xbb\xbf' + raw
    if mutation == 'invalid-utf8': raw = b'\xff'
    if mutation == 'large': raw = b'x' * 16385
    path.write_bytes(raw)
    with pytest.raises(RuntimeInputError):
        owner.submit(command(binding))
    assert not record_path(owner.root).exists()


@pytest.mark.parametrize('target', ['root', 'commands', 'owner', 'lock', 'lock-owner', 'record'])
def test_symlink_surfaces_are_rejected_without_touching_destination(stack, tmp_path, target):
    _, binding, _, owner = stack
    outside = tmp_path / 'outside'
    outside.mkdir()
    sentinel = outside / 'sentinel'
    sentinel.write_bytes(b'untouched')
    selected = {'root': owner.root, 'commands': owner.root / 'commands',
        'owner': owner.root / 'owner.json', 'lock': owner.root / '.mailbox.lock',
        'lock-owner': owner.root / '.mailbox.lock.owner.json', 'record': record_path(owner.root)}[target]
    if selected.exists():
        selected.rename(selected.with_name(selected.name + '-retained'))
    destination = outside if target in {'root', 'commands'} else sentinel
    try:
        selected.symlink_to(destination, target_is_directory=target in {'root', 'commands'})
    except OSError:
        pytest.skip('symlink unavailable')
    with pytest.raises(RuntimeInputError):
        owner.submit(command(binding))
    assert sentinel.read_bytes() == b'untouched'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permission bits')
@pytest.mark.parametrize('target', ['root', 'commands', 'owner', 'record', 'lock'])
def test_permissive_existing_modes_reject_instead_of_silently_repairing(stack, target):
    _, binding, _, owner = stack
    if target == 'record':
        run_once(stack)
    path = {'root': owner.root, 'commands': owner.root / 'commands', 'owner': owner.root / 'owner.json',
        'record': record_path(owner.root), 'lock': owner.root / '.mailbox.lock'}[target]
    path.chmod(0o755 if path.is_dir() else 0o644)
    with pytest.raises(RuntimeInputError):
        owner.submit(command(binding))
    assert stat.S_IMODE(path.stat().st_mode) == (0o755 if path.is_dir() else 0o644)


def test_failed_dispatching_persistence_never_touches_native_pipe(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    registry, binding, lane, owner = stack
    original = module.atomic_private_json
    writes = []
    def fail_dispatch(path, value):
        if value.get('state') == 'dispatching':
            raise OSError('fixture-private-write-failure')
        return original(path, value)
    monkeypatch.setattr(module, 'atomic_private_json', fail_dispatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(owner.submit, command(binding), timeout=.5)
        wait_staged(owner.root)
        with pytest.raises(RuntimeInputError, match='runtime_input_storage_unavailable'):
            owner.process_pending(registry, lane, lambda *args: writes.append(args))
        assert result.result(timeout=2).state == 'rejected'
    assert writes == []


def test_receipt_persistence_failure_retains_dispatching_unknown_and_no_replay(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    registry, binding, lane, owner = stack
    original = module.atomic_private_json
    writes = []
    def fail_receipt(path, value):
        if value.get('receipt') is not None:
            raise OSError('fixture-receipt-failure')
        return original(path, value)
    monkeypatch.setattr(module, 'atomic_private_json', fail_receipt)
    def dispatch(*args):
        writes.append(args)
        return lambda: SteeringOutcome('ri_1', 'accepted', 'native_ack')
    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(owner.submit, command(binding), timeout=.15)
        wait_staged(owner.root)
        assert owner.process_pending(registry, lane, dispatch) == 1
        assert submitted.result(timeout=2).state == 'unknown'
    assert owner.lookup('cmd_1')['state'] == 'unknown'
    assert owner.process_pending(registry, lane, dispatch) == 0 and len(writes) == 1
    assert lane.check_queue(binding.session_id) == 'native_input_unknown'


def test_timeout_before_dispatch_is_rejected_and_cannot_be_written_later(stack):
    registry, binding, lane, owner = stack
    result = owner.submit(command(binding), timeout=0)
    assert result == SteeringOutcome('ri_1', 'rejected', 'source_unavailable')
    writes = []
    assert owner.process_pending(registry, lane, lambda *args: writes.append(args)) == 0
    assert writes == [] and owner.lookup('cmd_1') == asdict(result)


def test_unknown_steer_accepts_only_explicit_same_owner_turn_interrupt(stack):
    def unknown_dispatch(binding, action, payload):
        return lambda: SteeringOutcome(payload['request_id'], 'unknown', 'native_input_unknown')
    first = run_once(stack, dispatch=unknown_dispatch)
    _, binding, lane, owner = stack
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        owner.submit(command(binding, command_id='cmd_retry', request_id='ri_retry'))
    stop = command(binding, command_id='cmd_stop', request_id='ri_stop', action='interrupt_native_turn')
    def interrupt_dispatch(binding, action, payload):
        assert action == 'interrupt_native_turn'
        return lambda: InterruptOutcome(payload['request_id'], 'accepted', 'native_ack', False)
    result = run_once(stack, value=stop, dispatch=interrupt_dispatch)
    assert result.state == 'accepted' and result.completion_observed is False
    assert owner.lookup('cmd_1') == asdict(first)
    assert lane.check_queue(binding.session_id) == 'native_interrupt_pending'
    assert lane.writer_held(binding.session_id)


def test_late_ack_is_evidence_and_cannot_replace_first_unknown_receipt(stack):
    registry, binding, lane, owner = stack
    written, release = threading.Event(), threading.Event()
    writes = []
    def dispatch(*args):
        writes.append(args)
        written.set()
        def wait():
            assert release.wait(3)
            return SteeringOutcome('ri_1', 'accepted', 'native_ack')
        return wait
    with ThreadPoolExecutor(max_workers=2) as pool:
        submitted = pool.submit(owner.submit, command(binding), timeout=.15)
        wait_staged(owner.root)
        processed = pool.submit(owner.process_pending, registry, lane, dispatch)
        assert written.wait(2)
        first = submitted.result(timeout=2)
        assert first == SteeringOutcome('ri_1', 'unknown', 'native_input_unknown')
        original_receipt = json.loads(record_path(owner.root).read_bytes())['receipt']
        release.set()
        assert processed.result(timeout=2) == 1
    retained = json.loads(record_path(owner.root).read_bytes())
    assert retained['receipt'] == original_receipt == asdict(first)
    assert retained['late_receipt'] == asdict(SteeringOutcome('ri_1', 'accepted', 'native_ack'))
    assert owner.lookup('cmd_1') == asdict(first)
    assert owner.submit(command(binding)) == first and len(writes) == 1
    assert lane.check_queue(binding.session_id) == 'native_input_unknown'


def test_concurrent_same_command_clients_dispatch_once(stack):
    registry, binding, lane, owner = stack
    barrier = threading.Barrier(3)
    writes = []
    def submit():
        barrier.wait(timeout=3)
        return RuntimeInputMailbox(owner.root, session_id=binding.session_id, enabled=True).submit(command(binding), timeout=2)
    def dispatch(*args):
        writes.append(args)
        return lambda: SteeringOutcome('ri_1', 'accepted', 'native_ack')
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(submit), pool.submit(submit)
        barrier.wait(timeout=3)
        wait_staged(owner.root)
        assert owner.process_pending(registry, lane, dispatch) == 1
        assert first.result(timeout=3) == second.result(timeout=3) == SteeringOutcome('ri_1', 'accepted', 'native_ack')
    assert len(writes) == 1


def test_generation_rotation_between_submit_and_write_rejects_without_native_touch(stack):
    registry, binding, lane, owner = stack
    writes = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(owner.submit, command(binding), timeout=.2)
        wait_staged(owner.root)
        registry.replace_turn(binding.session_id, 'replacement-turn', expected_generation=binding.runtime_generation)
        with pytest.raises(RuntimeInputError, match='stale_runtime_generation'):
            owner.process_pending(registry, lane, lambda *args: writes.append(args))
        assert submitted.result(timeout=2).state == 'rejected'
    assert writes == []


def test_owner_turn_advance_persists_new_generation_without_releasing_writer(stack):
    registry, binding, lane, owner = stack
    run_once(stack)
    replacement = registry.replace_turn(binding.session_id, 'next-private-turn', expected_generation=binding.runtime_generation)
    owner.advance_turn(registry, lane, binding, replacement)
    assert lane.check(replacement) is None and lane.writer_held(binding.session_id)
    raw = json.loads((owner.root / 'owner.json').read_bytes())
    assert raw['runtime_generation'] == replacement.runtime_generation
    assert 'next-private-turn' not in repr(raw)
    with pytest.raises(RuntimeInputError, match='stale_runtime_generation'):
        owner.submit(command(binding, command_id='cmd_old', request_id='ri_old'))
    def dispatch(binding, action, payload):
        return lambda: SteeringOutcome(payload['request_id'], 'accepted', 'native_ack')
    value = command(replacement, command_id='cmd_new', request_id='ri_new')
    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(owner.submit, value, timeout=2)
        wait_staged(owner.root, 'cmd_new')
        assert owner.process_pending(registry, lane, dispatch) == 1
        assert submitted.result(timeout=3).state == 'accepted'


def test_failed_owner_turn_advance_keeps_original_lane_and_evidence(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    registry, binding, lane, owner = stack
    before = (owner.root / 'owner.json').read_bytes()
    replacement = registry.replace_turn(binding.session_id, 'next-turn', expected_generation=binding.runtime_generation)
    monkeypatch.setattr(module, 'atomic_private_json', lambda *args: (_ for _ in ()).throw(OSError('failure')))
    with pytest.raises(RuntimeInputError, match='runtime_input_storage_unavailable'):
        owner.advance_turn(registry, lane, binding, replacement)
    assert (owner.root / 'owner.json').read_bytes() == before
    assert lane._entries[binding.session_id].binding == binding
    assert lane.writer_held(binding.session_id)
    assert lane.stage(replacement, 'steer_native_turn', 'ri_new') == 'stale_runtime_generation'


def test_owner_replace_succeeded_but_directory_sync_failure_stays_blocked(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    registry, binding, lane, owner = stack
    replacement = registry.replace_turn(binding.session_id, 'next-turn', expected_generation=binding.runtime_generation)
    original = module.atomic_private_json
    def replace_then_fail(path, value):
        original(path, value)
        raise OSError('fixture-after-atomic-replace-before-confirmed-dir-sync')
    monkeypatch.setattr(module, 'atomic_private_json', replace_then_fail)
    with pytest.raises(RuntimeInputError, match='runtime_input_storage_unavailable'):
        owner.advance_turn(registry, lane, binding, replacement)
    assert json.loads((owner.root / 'owner.json').read_bytes())['runtime_generation'] == replacement.runtime_generation
    assert lane._entries[binding.session_id].binding == binding
    assert lane.stage(binding, 'steer_native_turn', 'ri_old') == 'stale_runtime_generation'
    assert lane.stage(replacement, 'steer_native_turn', 'ri_new') == 'stale_runtime_generation'
    assert lane.writer_held(binding.session_id)


def test_concurrent_atomic_replacement_during_private_read_retries_only_new_inode(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    run_once(stack)
    owner = stack[3]
    original = module.private_read
    replaced = [False]
    def replace_during_read(path, limit):
        if path == record_path(owner.root) and not replaced[0]:
            value = json.loads(path.read_bytes())
            module.atomic_private_json(path, value)
            replaced[0] = True
            raise module.SourceUploadError('invalid_source_cache')
        return original(path, limit)
    monkeypatch.setattr(module, 'private_read', replace_during_read)
    assert owner.lookup('cmd_1')['state'] == 'accepted'
    assert replaced[0] is True


def test_late_ack_after_client_unknown_write_failure_still_preserves_unknown(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    registry, binding, lane, owner = stack
    original = module.atomic_private_json
    fail_unknown = [True]
    release, written = threading.Event(), threading.Event()
    def save(path, value):
        if value.get('state') == 'unknown' and fail_unknown[0]:
            raise OSError('fixture-first-unknown-write-failure')
        return original(path, value)
    monkeypatch.setattr(module, 'atomic_private_json', save)
    def dispatch(*args):
        written.set()
        def wait():
            release.wait(3)
            return SteeringOutcome('ri_1', 'accepted', 'native_ack')
        return wait
    with ThreadPoolExecutor(max_workers=2) as pool:
        submitted = pool.submit(owner.submit, command(binding), timeout=.15)
        wait_staged(owner.root)
        processed = pool.submit(owner.process_pending, registry, lane, dispatch)
        assert written.wait(2)
        first = submitted.result(timeout=2)
        assert first.state == 'unknown'
        assert json.loads(record_path(owner.root).read_bytes())['state'] == 'dispatching'
        fail_unknown[0] = False
        release.set()
        assert processed.result(timeout=2) == 1
    assert owner.lookup('cmd_1') == asdict(first)
    assert json.loads(record_path(owner.root).read_bytes())['late_receipt']['state'] == 'accepted'


def test_only_exact_owner_process_may_dispatch(stack, monkeypatch):
    from fleet_core.identity import ProcessIdentity
    registry, _, lane, owner = stack
    monkeypatch.setattr(ProcessIdentity, 'current', classmethod(lambda cls: ProcessIdentity(1, 'other-start')))
    with pytest.raises(RuntimeInputError, match='source_unavailable'):
        owner.process_pending(registry, lane, lambda *args: pytest.fail('foreign process wrote'))


@pytest.mark.parametrize('mutate', [
    lambda row: {**row, 'extra': 'forged'},
    lambda row: {**row, 'schema_version': True},
    lambda row: {**row, 'state': []},
    lambda row: {**row, 'command_digest': 'f' * 64},
    lambda row: {**row, 'payload': {**row['payload'], 'text_b64': '%%%'}},
    lambda row: {**row, 'receipt': {'request_id': 'other', 'state': 'accepted', 'reason_code': 'native_ack'}},
])
def test_retained_record_corruption_never_replays_or_returns_forged_receipt(stack, mutate):
    run_once(stack)
    _, binding, _, owner = stack
    path = record_path(owner.root)
    value = mutate(json.loads(path.read_bytes()))
    path.write_bytes(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode())
    with pytest.raises(RuntimeInputError):
        owner.submit(command(binding))
    with pytest.raises(RuntimeInputError):
        owner.lookup('cmd_1')


def test_hardlinked_owner_record_rejected(stack, tmp_path):
    _, binding, _, owner = stack
    link = tmp_path / 'retained-owner-hardlink'
    os.link(owner.root / 'owner.json', link)
    with pytest.raises(RuntimeInputError):
        owner.submit(command(binding))
    assert not record_path(owner.root).exists()


def test_failed_stage_persistence_cannot_create_dispatchable_command(stack, monkeypatch):
    import tools.providers.runtime_input_mailbox as module
    registry, binding, lane, owner = stack
    def fail(*args):
        raise OSError('fixture-stage-failure')
    monkeypatch.setattr(module, 'atomic_private_json', fail)
    with pytest.raises(RuntimeInputError, match='runtime_input_storage_unavailable'):
        owner.submit(command(binding))
    assert not record_path(owner.root).exists()
    assert owner.process_pending(registry, lane, lambda *args: pytest.fail('write after failed stage')) == 0


@pytest.mark.parametrize('timeout', [True, -1, 5.01, float('nan'), float('inf'), '1'])
def test_timeout_is_strict_bounded_and_does_not_stage(stack, timeout):
    _, binding, _, owner = stack
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_timeout'):
        owner.submit(command(binding), timeout=timeout)
    assert not record_path(owner.root).exists()


def literal_worker(root, ready, written, release):
    registry, binding, lane, owner = setup(Path(root))
    ready.put(binding.reference())
    def dispatch(current, action, payload):
        path = record_path(owner.root)
        raw = json.loads(path.read_bytes())
        if raw['state'] != 'dispatching':
            raise AssertionError('literal peer saw write without durable dispatching')
        written.put({'request_id': payload['request_id'], 'text': payload.get('text')})
        def wait():
            if release.poll(5):
                release.recv()
            if action == 'interrupt_native_turn':
                return InterruptOutcome(payload['request_id'], 'accepted', 'native_ack', False)
            return SteeringOutcome(payload['request_id'], 'accepted', 'native_ack')
        return wait
    try:
        while True:
            owner.process_pending(registry, lane, dispatch)
            time.sleep(.005)
    finally:
        release_test_writers(lane)


def test_independent_worker_crash_after_write_is_lookup_only_unknown(tmp_path):
    context = multiprocessing.get_context('spawn')
    ready, written = context.Queue(), context.Queue()
    release, release_sender = context.Pipe(duplex=False)
    root = tmp_path / 'cross-process'
    worker = context.Process(target=literal_worker, args=(str(root), ready, written, release))
    worker.start()
    try:
        ref = ready.get(timeout=10)
        client = RuntimeInputMailbox(root, session_id=ref['session_id'], enabled=True)
        value = {'command_id': 'cmd_1', 'action': 'steer_native_turn', 'session_id': ref['session_id'],
            'worker_incarnation': ref['worker_incarnation'], 'payload': {'request_id': 'ri_1',
                'expected_runtime_generation': ref['runtime_generation'], 'text': 'once'}}
        with ThreadPoolExecutor(max_workers=1) as pool:
            submitted = pool.submit(client.submit, value, timeout=.5)
            assert written.get(timeout=10) == {'request_id': 'ri_1', 'text': 'once'}
            worker.terminate()
            worker.join(timeout=5)
            result = submitted.result(timeout=5)
        assert result == SteeringOutcome('ri_1', 'unknown', 'native_input_unknown')
        before = record_path(root).read_bytes()
        assert client.lookup('cmd_1') == asdict(result)
        assert client.submit(value) == result
        assert record_path(root).read_bytes() == before
        assert client.lookup('missing') is None
    finally:
        if worker.is_alive():
            worker.terminate()
        worker.join(timeout=5)
        release.close(); release_sender.close()
        ready.close(); written.close()
