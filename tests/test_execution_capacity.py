"""Independent processes must share admission before any provider is spawned."""
from __future__ import annotations

import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.supervisor.execution_capacity import CapacityError, CapacityKey, ExecutionCapacity


def key(number: int) -> CapacityKey:
    return CapacityKey('mac-local', 'agy', 'pa_' + f'{number:032x}')


def contend(root: str, number: int, ready, start, release, result) -> None:
    pool = ExecutionCapacity(Path(root), 1)
    ready.set()
    assert start.wait(15)
    lease = pool.try_acquire(key(number), f'op-{number}')
    result.send(lease is not None)
    if lease is not None:
        assert release.wait(15)
        assert lease.release()
    result.close()


def crash(root: str, armed: bool, result) -> None:
    pool = ExecutionCapacity(Path(root), 1)
    lease = pool.try_acquire(key(1), 'crashed')
    assert lease is not None
    if armed:
        lease.arm('session-a', 'group-a')
    result.send(True)
    result.close()
    os._exit(0)


def test_two_accounts_share_capacity_and_same_account_never_overlaps(tmp_path: Path) -> None:
    pool = ExecutionCapacity(tmp_path / 'capacity', 2)
    with pool.try_acquire(key(1), 'a'):
        assert pool.try_acquire(key(1), 'a2') is None
        assert pool.try_acquire(key(2), 'a') is None
        with pool.try_acquire(key(2), 'b'):
            assert pool.try_acquire(key(3), 'c') is None
            assert pool.snapshot() == {
                'limit': 2, 'active': 2, 'available': 0,
                'busy_accounts': [key(1).account_id, key(2).account_id],
                'native_default_busy': False, 'exclusive_busy': False,
                'unconfirmed': 0,
            }
    assert pool.snapshot()['active'] == 0


@pytest.mark.parametrize('missing', [False, True])
def test_release_cannot_confirm_missing_or_foreign_reservation(tmp_path, missing):
    pool = ExecutionCapacity(tmp_path / 'capacity', 1)
    lease = pool.try_acquire(key(1), 'a')
    with pool._guard():
        state = pool._read()
        if missing:
            state['slots'].clear()
        else:
            state['slots']['0']['nonce'] = 'f' * 32
        pool._write(state)
    with pytest.raises(CapacityError, match='execution_lease_conflict'):
        lease.release()
    assert lease.release() is False


def test_independent_processes_cannot_both_take_last_slot(tmp_path: Path) -> None:
    context = multiprocessing.get_context('spawn')
    start, release = context.Event(), context.Event()
    ready = [context.Event(), context.Event()]
    pipes = [context.Pipe(duplex=False), context.Pipe(duplex=False)]
    children = [context.Process(target=contend, args=(str(tmp_path / 'capacity'),
        i + 1, ready[i], start, release, pipes[i][1])) for i in range(2)]
    try:
        for child in children:
            child.start()
        assert all(event.wait(15) for event in ready)
        start.set()
        assert all(pair[0].poll(15) for pair in pipes)
        assert sorted(pair[0].recv() for pair in pipes) == [False, True]
    finally:
        release.set()
        for child in children:
            child.join(15)
            if child.is_alive():
                child.kill()
                child.join(5)
        for pair in pipes:
            for connection in pair:
                connection.close()
    assert all(child.exitcode == 0 for child in children)
    assert ExecutionCapacity(tmp_path / 'capacity', 1).snapshot()['active'] == 0


@pytest.mark.parametrize('armed', [False, True])
def test_crash_recovery_requires_proof_after_spawn_boundary(tmp_path: Path, armed: bool) -> None:
    context = multiprocessing.get_context('spawn')
    receive, send = context.Pipe(duplex=False)
    root = tmp_path / 'capacity'
    child = context.Process(target=crash, args=(str(root), armed, send))
    child.start()
    try:
        assert receive.poll(15) and receive.recv()
        child.join(15)
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.kill()
            child.join(5)
        receive.close()
        send.close()
    pool = ExecutionCapacity(root, 1)
    snapshot = pool.snapshot()
    assert snapshot['active'] == int(armed)
    assert snapshot['unconfirmed'] == int(armed)
    if armed:
        assert pool.try_acquire(key(2), 'b') is None
        proofs = []

        def finished(session_id: str, group_id: str) -> bool:
            proofs.append((session_id, group_id))
            return session_id == 'session-a' and group_id == 'group-a'

        recovered = ExecutionCapacity(root, 1, is_finished=finished)
        with recovered.try_acquire(key(2), 'b'):
            assert proofs == [('session-a', 'group-a')]
    else:
        with pool.try_acquire(key(2), 'b'):
            assert pool.snapshot()['active'] == 1


def test_live_slot_cannot_be_reaped_by_terminal_old_manifest(tmp_path: Path) -> None:
    root = tmp_path / 'capacity'
    original = ExecutionCapacity(root, 1)
    lease = original.try_acquire(key(1), 'a')
    lease.arm('session-a', 'group-a')
    contender = ExecutionCapacity(root, 1, is_finished=lambda *_: True)
    assert contender.try_acquire(key(2), 'b') is None
    assert not lease.release()
    assert contender.snapshot()['active'] == 0


def test_release_does_not_drop_unknown_process_tree(tmp_path: Path) -> None:
    done = False
    pool = ExecutionCapacity(tmp_path / 'capacity', 2, is_finished=lambda *_: done)
    lease = pool.try_acquire(key(1), 'a')
    lease.arm('session-a', 'group-a')
    assert not lease.release()
    assert pool.snapshot()['unconfirmed'] == 1
    assert pool.try_acquire(key(1), 'b') is None
    with pool.try_acquire(key(2), 'b'):
        assert pool.snapshot()['active'] == 2
    done = True
    assert pool.snapshot()['active'] == 0


def test_released_lease_cannot_release_successor(tmp_path: Path) -> None:
    pool = ExecutionCapacity(tmp_path / 'capacity', 1)
    first = pool.try_acquire(key(1), 'a')
    assert first.release()
    second = pool.try_acquire(key(1), 'b')
    assert first.release()
    assert pool.snapshot()['active'] == 1
    assert second.release()


def test_native_default_and_non_agy_exclusivity(tmp_path: Path) -> None:
    pool = ExecutionCapacity(tmp_path / 'capacity', 2)
    default = CapacityKey('mac-local', 'agy', None)
    other = CapacityKey('mac-local', 'codex', None)
    with pool.try_acquire(default, 'default'):
        assert pool.snapshot()['native_default_busy']
        assert pool.try_acquire(default, 'default2') is None
        assert pool.try_acquire(other, 'legacy') is None
        with pool.try_acquire(key(1), 'a'):
            assert pool.snapshot()['active'] == 2
    with pool.try_acquire(other, 'legacy'):
        assert pool.snapshot()['exclusive_busy']
        assert pool.try_acquire(key(1), 'a') is None


@pytest.mark.parametrize('limit', [True, False, 0, -1, 9, 1.0, '2', None])
def test_invalid_capacity_rejected_before_io(tmp_path: Path, limit) -> None:
    with pytest.raises(CapacityError, match='invalid_execution_capacity'):
        ExecutionCapacity(tmp_path / 'new', limit)
    assert not (tmp_path / 'new').exists()


def test_config_mismatch_fails_closed_while_any_slot_is_occupied(tmp_path: Path) -> None:
    root = tmp_path / 'capacity'
    pool = ExecutionCapacity(root, 2)
    with pool.try_acquire(key(1), 'a'):
        with pytest.raises(CapacityError, match='execution_capacity_mismatch'):
            ExecutionCapacity(root, 1).snapshot()
    assert ExecutionCapacity(root, 1).snapshot()['limit'] == 1


def test_unsafe_state_is_never_overwritten(tmp_path: Path) -> None:
    root = tmp_path / 'capacity'
    pool = ExecutionCapacity(root, 1)
    with pool.try_acquire(key(1), 'a'):
        path = root / 'capacity.json'
        original = path.read_bytes()
        path.write_bytes(b'{' + b'x' * 65536)
        with pytest.raises(CapacityError, match='execution_capacity_store'):
            pool.snapshot()
        path.write_bytes(original)
    state = json.loads(path.read_text(encoding='utf-8'))
    state['schema'] = 2
    path.write_text(json.dumps(state), encoding='utf-8')
    with pytest.raises(CapacityError, match='execution_capacity_store'):
        pool.snapshot()
    assert json.loads(path.read_text(encoding='utf-8'))['schema'] == 2


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink fixture')
def test_rejects_symlink_lock_without_touching_target(tmp_path: Path) -> None:
    root = tmp_path / 'capacity'
    pool = ExecutionCapacity(root, 1)
    target = tmp_path / 'unrelated'
    target.write_text('keep', encoding='utf-8')
    (root / 'admission.lock').symlink_to(target)
    with pytest.raises(CapacityError, match='execution_capacity_store'):
        pool.try_acquire(key(1), 'a')
    assert target.read_text(encoding='utf-8') == 'keep'


def test_real_supervisor_proof_preserves_running_group_then_reclaims(tmp_path: Path) -> None:
    from tools.supervisor.supervisor import Supervisor
    supervisor = Supervisor(manifest_dir=tmp_path / 'manifests', machine_id='mac-local')
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(key(1), 'a')
    # The process never contacts a provider.
    manifest = supervisor.launch(agent='agy', command=[sys.executable, '-c',
        'import time; time.sleep(30)'], cwd=str(tmp_path), env_allowlist=dict(os.environ),
        session_id='session-a', capacity_lease=lease)
    try:
        assert not lease.release()
        assert pool.snapshot()['active'] == 1
        assert not supervisor.execution_finished('session-a', 'wrong-incarnation')
        assert not supervisor.execution_finished('missing', manifest.process_group_id)
    finally:
        supervisor.terminate_session('session-a', grace_s=.1)
    fresh = Supervisor(manifest_dir=tmp_path / 'manifests', machine_id='mac-local')
    recovered = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=fresh.execution_finished)
    assert recovered.snapshot()['active'] == 0


@pytest.mark.skipif(os.name == 'nt', reason='POSIX orphan process group fixture')
def test_dead_owner_with_live_child_keeps_slot(tmp_path: Path) -> None:
    from tools.supervisor.supervisor import Supervisor
    from fleet_core.process.process_group import posix_group_alive
    root = tmp_path / 'capacity'
    manifests = tmp_path / 'manifests'
    # The owner exits without cleanup after handing its sleeping child to a
    # second Supervisor. Capacity must survive the owner's kernel-lock release.
    script = '''
import json, os, sys
from pathlib import Path
from tools.supervisor.execution_capacity import CapacityKey, ExecutionCapacity
from tools.supervisor.supervisor import Supervisor
pool = ExecutionCapacity(Path(sys.argv[1]), 1)
lease = pool.try_acquire(CapacityKey('mac-local', 'agy', 'pa_' + '1' * 32), 'a')
supervisor = Supervisor(manifest_dir=Path(sys.argv[2]), machine_id='mac-local')
m = supervisor.launch(agent='agy', command=[sys.executable, '-c', 'import time; time.sleep(30)'],
    cwd=sys.argv[3], env_allowlist=dict(os.environ), session_id='session-a', capacity_lease=lease)
print(json.dumps(supervisor._ops.owner_identity(supervisor._entries[m.session_id].handle)), flush=True)
os._exit(0)
'''
    result = subprocess.run([sys.executable, '-c', script, str(root), str(manifests), str(tmp_path)],
                            capture_output=True, text=True, timeout=15, check=True)
    identity = json.loads(result.stdout)
    supervisor = Supervisor(manifest_dir=manifests, machine_id='mac-local')
    pool = ExecutionCapacity(root, 1, is_finished=supervisor.execution_finished)
    try:
        assert posix_group_alive(identity['pgid'])
        assert pool.snapshot()['unconfirmed'] == 1
        assert pool.try_acquire(key(2), 'b') is None
    finally:
        supervisor.get('session-a')
        supervisor.terminate_session('session-a', grace_s=.1)
    assert not posix_group_alive(identity['pgid'])
    assert pool.snapshot()['active'] == 0


def test_corrupt_missing_registry_cannot_free_still_held_slot(tmp_path: Path) -> None:
    root = tmp_path / 'capacity'
    pool = ExecutionCapacity(root, 2)
    first = pool.try_acquire(key(1), 'a')
    second = pool.try_acquire(key(2), 'b')
    assert first.release()
    path = root / 'capacity.json'
    retained = root / 'retained.json'
    path.rename(retained)
    try:
        with pytest.raises(CapacityError, match='execution_capacity_store'):
            pool.try_acquire(key(2), 'duplicate')
    finally:
        retained.rename(path)
        assert second.release()


def test_confirmed_slots_do_not_accumulate_per_operation_files(tmp_path: Path) -> None:
    root = tmp_path / 'capacity'
    pool = ExecutionCapacity(root, 2)
    for number in range(100):
        with pool.try_acquire(key(1), f'op-{number}'):
            assert pool.snapshot()['active'] == 1
    assert sorted(path.name for path in root.iterdir()) == [
        'admission.lock', 'capacity.json', 'slot-0.lock']
    assert (root / 'capacity.json').stat().st_size < 100
