"""Spawn-boundary evidence for shared execution capacity."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

from tools.supervisor.execution_capacity import CapacityKey, ExecutionCapacity
from tools.supervisor.supervisor import Supervisor


def test_launch_arms_before_create_and_keeps_unknown_spawn(tmp_path: Path, monkeypatch) -> None:
    supervisor = Supervisor(manifest_dir=tmp_path / 'supervisor', machine_id='mac-local')
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'first')

    def interrupted_create(*args):
        assert pool.snapshot()['active'] == 1
        # The durable incarnation must precede process creation, not merely
        # appear after a normal launch returns.
        assert supervisor._read_disk_manifest('session-a').state == 'launching'
        raise RuntimeError('injected spawn boundary failure')

    monkeypatch.setattr(supervisor._ops, 'create', interrupted_create)
    with pytest.raises(RuntimeError, match='injected spawn'):
        supervisor.launch(agent='agy', command=[sys.executable, '-c', 'print(1)'],
            cwd=str(tmp_path), env_allowlist=dict(os.environ), session_id='session-a', capacity_lease=lease)
    assert not lease.release()
    assert pool.snapshot()['unconfirmed'] == 1


def test_exact_launch_releases_only_after_wait(tmp_path: Path) -> None:
    supervisor = Supervisor(manifest_dir=tmp_path / 'supervisor', machine_id='mac-local')
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'first')
    manifest = supervisor.launch(agent='agy', command=[sys.executable, '-c', 'print(1)'],
        cwd=str(tmp_path), env_allowlist=dict(os.environ), session_id='session-a', capacity_lease=lease)
    result = supervisor.wait_session(manifest.session_id, timeout_s=5)
    assert result.exit_code == 0
    assert lease.release()
    assert pool.snapshot()['active'] == 0


def test_resume_arms_new_incarnation_before_spawn(tmp_path: Path, monkeypatch) -> None:
    from test_supervisor_process import FakeOps
    from tools.supervisor.handles import _ManagedEntry
    from tools.supervisor.model import ManagedSessionManifest
    ops = FakeOps()
    supervisor = Supervisor(manifest_dir=tmp_path / 'supervisor', machine_id='mac-local', ops=ops)
    manifest = ManagedSessionManifest('session-a', 'mac-local', 'group-old', agent='agy',
                                      state='terminated', reason='completed')
    entry = _ManagedEntry(manifest)
    supervisor._entries['session-a'] = entry
    supervisor._persist(manifest)
    monkeypatch.setattr(supervisor, '_prepare_user_turn', lambda *args:
        (manifest, None, [sys.executable, '-c', 'print(1)'], str(tmp_path), {}))
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'next')

    def interrupted_create(*args):
        disk = supervisor._read_disk_manifest('session-a')
        assert disk.execution_id == 'group-next'
        assert disk.process_group_id == 'group-old'
        assert disk.state == 'launching'
        raise RuntimeError('injected failure')

    monkeypatch.setattr(ops, 'create', interrupted_create)
    supervisor.append_user_turn('session-a', 'next', capacity_lease=lease, execution_id='group-next')
    assert not lease.release()
    assert pool.snapshot()['unconfirmed'] == 1


def test_failed_exec_with_proven_absence_releases_capacity(tmp_path: Path) -> None:
    from tools.supervisor.group_ops import GroupError
    supervisor = Supervisor(manifest_dir=tmp_path / 'supervisor', machine_id='mac-local')
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'first')
    with pytest.raises(GroupError, match='spawn_failed'):
        supervisor.launch(agent='agy', command=[str(tmp_path / 'nonexistent-provider')],
            cwd=str(tmp_path), env_allowlist=dict(os.environ), session_id='session-a', capacity_lease=lease)
    assert lease.release()
    assert pool.snapshot()['active'] == 0


def test_cancel_during_create_does_not_prove_capacity_free(tmp_path, monkeypatch):
    import threading
    from tools.supervisor.handles import _ManagedEntry
    from tools.supervisor.model import ManagedSessionManifest
    supervisor = Supervisor(tmp_path / 'supervisor', 'mac-local')
    manifest = ManagedSessionManifest('session-a', 'mac-local', 'group-old', agent='agy',
                                      state='terminated', reason='completed')
    entry = _ManagedEntry(manifest)
    supervisor._entries['session-a'] = entry
    supervisor._persist(manifest)
    monkeypatch.setattr(supervisor, '_prepare_user_turn', lambda *args:
        (entry.manifest, None, [sys.executable, '-c', 'import time; time.sleep(30)'],
         str(tmp_path), dict(os.environ)))
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'next')
    create = supervisor._ops.create
    handles = []
    started, finish = threading.Event(), threading.Event()

    def slow_create(*args):
        started.set()
        assert finish.wait(5)
        handle = create(*args)
        handles.append(handle)
        return handle

    monkeypatch.setattr(supervisor._ops, 'create', slow_create)
    thread = threading.Thread(target=supervisor.append_user_turn, args=('session-a', 'next'),
                              kwargs={'capacity_lease': lease, 'execution_id': 'exec-next'})
    thread.start()
    try:
        assert started.wait(1)
        assert supervisor.cancel_attempt('session-a') == 'control_pending'
        assert not supervisor.execution_finished('session-a', 'exec-next')
    finally:
        finish.set()
        thread.join(5)
        reaped = len(handles) == 1 and supervisor._ops.proc_poll(handles[0]) is not None
        finished = supervisor.execution_finished('session-a', 'exec-next')
        supervisor.terminate_session('session-a', grace_s=.1)
    assert not thread.is_alive()
    assert reaped and finished
    assert lease.release()


def test_cancel_of_idle_managed_turn_fences_delayed_continuation(tmp_path):
    from tools.supervisor.model import ManagedSessionManifest
    supervisor = Supervisor(tmp_path / 'supervisor', 'mac-local')
    manifest = ManagedSessionManifest('session-a', 'mac-local', 'group-old', agent='agy',
        state='terminated', reason='completed', execution_id='exec-previous')
    supervisor._persist(manifest)
    supervisor.get('session-a')
    assert supervisor.cancel_attempt('session-a') == 'terminated'
    assert supervisor.get('session-a').reason == 'terminated'


def test_cross_process_cancel_never_uses_previous_turn_owner(tmp_path, monkeypatch):
    from tools.runner_source import atomic_private_json
    from tools.supervisor import handles
    from tools.supervisor.model import ManagedSessionManifest
    supervisor = Supervisor(tmp_path / 'supervisor', 'mac-local')
    manifest = ManagedSessionManifest('session-a', 'mac-local', 'group', agent='agy',
        state='launching', execution_id='exec-new')
    supervisor._persist(manifest)
    atomic_private_json(supervisor._owner_path('session-a'), {'pid': 123, 'pgid': 123,
        'start': 'previous-start', 'process_group_id': 'group', 'execution_id': 'exec-old'})
    supervisor.get('session-a')
    monkeypatch.setattr(handles, 'pid_alive', lambda pid: False)
    monkeypatch.setattr(handles, 'posix_group_alive', lambda pid: False)
    if os.name == 'nt':
        monkeypatch.setattr(supervisor._ops, 'owner_descendants_alive', lambda pid: False)
    assert supervisor.cancel_attempt('session-a') == 'liveness_unknown'
    assert not supervisor.execution_finished('session-a', 'exec-new')


def test_capacity_proof_does_not_load_private_continuation_or_cache_sessions(tmp_path, monkeypatch):
    from tools.runner_source import atomic_private_json
    from tools.supervisor.model import ManagedSessionManifest
    supervisor = Supervisor(tmp_path / 'supervisor', 'mac-local')
    supervisor._persist(ManagedSessionManifest('session-a', 'mac-local', 'group', agent='agy',
        state='running', execution_id='exec-new'))
    atomic_private_json(supervisor._owner_path('session-a'), {'pid': os.getpid(), 'pgid': os.getpid(),
        'start': 'unverified', 'process_group_id': 'group', 'execution_id': 'exec-new'})
    monkeypatch.setattr(supervisor._continuations, 'restore',
                        lambda *args: pytest.fail('liveness proof loaded private native identity'))
    assert supervisor.execution_finished('session-a', 'exec-new') is False
    assert supervisor._entries == {}


def test_expired_turn_never_enters_native_prepare(tmp_path, monkeypatch):
    import time
    from tools.supervisor.model import ManagedSessionManifest
    supervisor = Supervisor(tmp_path / 'supervisor', 'mac-local')
    supervisor._persist(ManagedSessionManifest('session-a', 'mac-local', 'group-old', agent='agy',
        state='terminated', reason='completed'))
    monkeypatch.setattr(supervisor, '_prepare_user_turn', lambda *args: pytest.fail('expired turn prepared'))
    assert supervisor.append_user_turn('session-a', 'text', start_deadline=time.monotonic() - 1) == 'command_expired'


@pytest.mark.parametrize('resume', [False, True])
def test_owner_publication_failure_reaps_spawned_process(tmp_path, monkeypatch, resume):
    from tools.supervisor.handles import _ManagedEntry
    from tools.supervisor.model import ManagedSessionManifest
    supervisor = Supervisor(tmp_path / 'supervisor', 'mac-local')
    pool = ExecutionCapacity(tmp_path / 'capacity', 1, is_finished=supervisor.execution_finished)
    lease = pool.try_acquire(CapacityKey('mac-local', 'agy', None), 'publication-test')
    command = [sys.executable, '-c', 'import time; time.sleep(30)']
    handles = []
    create = supervisor._ops.create

    def spawn(*args):
        handle = create(*args)
        handles.append(handle)
        return handle

    def fail_owner(*args, **kwargs):
        raise OSError('fixture-owner-disk-full')

    monkeypatch.setattr(supervisor._ops, 'create', spawn)
    monkeypatch.setattr(supervisor, '_write_owner', fail_owner)
    if resume:
        manifest = ManagedSessionManifest('session-a', 'mac-local', 'group-old', agent='agy',
            state='terminated', reason='completed')
        supervisor._entries['session-a'] = _ManagedEntry(manifest)
        supervisor._persist(manifest)
        monkeypatch.setattr(supervisor, '_prepare_user_turn', lambda *args:
            (supervisor._entries['session-a'].manifest, None, command, str(tmp_path), dict(os.environ)))
    try:
        with pytest.raises(OSError, match='fixture-owner-disk-full'):
            if resume:
                supervisor.append_user_turn('session-a', 'next', capacity_lease=lease)
            else:
                supervisor.launch(agent='agy', command=command, cwd=str(tmp_path),
                    env_allowlist=dict(os.environ), session_id='session-a', capacity_lease=lease)
        assert supervisor._ops.proc_poll(handles[0]) is not None
        assert lease.release()
        assert pool.snapshot()['active'] == 0
    finally:
        supervisor.terminate_session('session-a', grace_s=.1)
        lease.release()


def test_real_runner_two_acp_workers_overlap_with_separate_identity_and_worktree(tmp_path: Path, monkeypatch) -> None:
    import json
    import subprocess
    import threading
    from tools.runner_config import RunnerConfig
    from tools.runner_dispatch import RunnerDispatch
    from tools.providers.agy_accounts import AgyAccounts
    from test_provider_account_binding import load_runner, ACCOUNT, OTHER
    from test_provider_account_e2e import eventually
    project = tmp_path / 'project'
    project.mkdir()
    subprocess.run(['git', 'init', str(project)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(project), '-c', 'user.name=Fixture', '-c',
        'user.email=fixture@example.test', 'commit', '--allow-empty', '-m', 'fixture'],
        check=True, capture_output=True)
    peer = Path(__file__).parent / 'fixtures/providers/agy_account_peer.py'
    cfg = RunnerConfig(hub='https://fixture.invalid', machine='mac-local', credential='fixture',
        runner_id='fixture', projects={'fixture': project},
        agents={'agy': {'command': [sys.executable, str(peer)], 'timeout_s': 20}},
        supervisor_enabled=True, supervisor_manifest_dir=tmp_path / 'supervisor',
        cache_dir=tmp_path / 'cache', heartbeat_interval_s=1, max_parallel_turns=2)
    accounts = AgyAccounts(cfg.supervisor_manifest_dir / 'provider-accounts')
    for account in (ACCOUNT, OTHER):
        accounts.apply(account, 'create', 1, owner_digest='a' * 64)
        accounts.apply(account, 'login', 2, owner_digest='a' * 64)
        accounts.set_state(account, 2, 'ready')
        (accounts.profile(account) / 'fixture-credential.json').write_text('fixture', encoding='utf-8')
    runner = load_runner()
    results = {}
    guard = threading.Lock()

    def post(config, path, body, **kwargs):
        if path == '/api/session-events':
            return 200, {'ok': True, 'accepted_through': body[-1]['sequence']}
        if path.endswith('/result'):
            with guard:
                results[path] = body
        return 200, {'ok': True}

    monkeypatch.setattr(runner, 'post_json', post)
    dispatcher = RunnerDispatch(cfg, runner.run_task_managed, post)
    dispatcher.observe_protocol({'execution_schema': 1})
    try:
        for number, account in enumerate((ACCOUNT, OTHER)):
            dispatcher.submit({'task_id': f't-parallel-{number}', 'attempt_id': f'parallel-{number}',
                'nonce': f'n-{number}', 'agent_type': 'agy', 'project': 'fixture', 'instruction': 'barrier',
                'provider_account_id': account, 'provider_account_owner': 'a' * 64})
        paths = [accounts.profile(account) / 'fixture-running.json' for account in (ACCOUNT, OTHER)]
        eventually(lambda: all(path.exists() for path in paths), bool, timeout=10)
        running = [json.loads(path.read_text(encoding='utf-8')) for path in paths]
        assert dispatcher.capacity.snapshot()['active'] == 2
        assert len({row['pid'] for row in running}) == 2
        assert len({row['cwd'] for row in running}) == 2
        assert len({row['native_id'] for row in running}) == 2
        assert len({row['profile'] for row in running}) == 2
        assert not results
    finally:
        for account in (ACCOUNT, OTHER):
            (accounts.profile(account) / 'fixture-release').write_text('release', encoding='utf-8')
        dispatcher.close()
    assert len(results) == 2
    assert all(result['exit_code'] == 0 for result in results.values())
    assert dispatcher.capacity.snapshot()['active'] == 0
