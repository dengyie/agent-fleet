"""Capacity filtering is a restriction on existing account/lease authority."""
from __future__ import annotations

import pytest
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from fleet_core.execution_admission import ExecutionAvailability
from test_provider_account_binding import ACCOUNT, OTHER, OWNER, create, repository


def availability(**changes) -> ExecutionAvailability:
    return ExecutionAvailability.from_wire({'schema': 1, 'limit': 2, 'active': 1,
        'busy_accounts': [ACCOUNT], 'native_default_busy': False, 'exclusive_busy': False, **changes})


def test_busy_account_does_not_block_other_account_or_consume_attempt(tmp_path):
    repo = repository(tmp_path)
    first, _ = create(repo, client_token='account-a')
    second, _ = create(repo, client_token='account-b', provider_account_id=OTHER)
    task = repo.lease_task(machine='mac-local', runner_id='runner',
        provider_account_bindings=[(ACCOUNT, OWNER), (OTHER, OWNER)], execution=availability())
    assert task['task_id'] == second['task_id']
    untouched = repo.get_task(first['task_id'])
    assert untouched['state'] == 'queued' and untouched['attempt_id'] == first['attempt_id']


def test_capacity_hint_cannot_grant_account_owner_or_machine(tmp_path):
    repo = repository(tmp_path)
    first, _ = create(repo, provider_account_id=OTHER)
    for bindings in ([], [(OTHER, 'wrong-owner')], [(ACCOUNT, OWNER)]):
        assert repo.lease_task(machine='mac-local', runner_id='runner',
            provider_account_bindings=bindings, execution=availability()) is None
    assert repo.lease_task(machine='other-machine', runner_id='runner',
        provider_account_bindings=[(OTHER, OWNER)], execution=availability()) is None
    assert repo.get_task(first['task_id'])['state'] == 'queued'


def test_non_agy_stays_exclusive_and_native_default_has_separate_key(tmp_path):
    repo = repository(tmp_path)
    first, _ = create(repo, client_token='codex', agent_type='codex', provider_account_id=None)
    second, _ = create(repo, client_token='native', provider_account_id=None)
    state = availability(native_default_busy=True, busy_accounts=[])
    assert repo.lease_task(machine='mac-local', runner_id='runner', execution=state) is None
    selected = repo.lease_task(machine='mac-local', runner_id='runner', execution=availability())
    assert selected['task_id'] == second['task_id']
    assert repo.get_task(first['task_id'])['state'] == 'queued'


@pytest.mark.parametrize('state', [
    {'active': 2, 'busy_accounts': [ACCOUNT, OTHER]},
    {'exclusive_busy': True, 'busy_accounts': []},
])
def test_full_or_exclusive_capacity_never_leases(tmp_path, state):
    repo = repository(tmp_path)
    create(repo, provider_account_id=None)
    assert repo.lease_task(machine='mac-local', runner_id='runner', execution=availability(**state)) is None


@pytest.mark.parametrize('changes', [
    {'schema': True}, {'schema': 2}, {'limit': 0}, {'limit': 9}, {'active': -1},
    {'active': 3}, {'active': True}, {'native_default_busy': 1}, {'exclusive_busy': None},
    {'busy_accounts': [ACCOUNT, ACCOUNT]}, {'busy_accounts': ['../profile']},
    {'busy_accounts': 'pa_'}, {'active': 0}, {'unknown': 1},
])
def test_admission_wire_is_strict_and_bounded(changes):
    with pytest.raises(ValueError, match='invalid_execution_admission'):
        availability(**changes)


def test_wire_round_trip_has_no_paths_owner_or_process_identity():
    value = availability()
    assert value.available == 1
    assert ExecutionAvailability.from_wire(value.to_wire()) == value
    assert set(value.to_wire()) == {'schema', 'limit', 'active', 'busy_accounts',
                                    'native_default_busy', 'exclusive_busy'}


def dispatcher_config(tmp_path):
    return SimpleNamespace(machine='mac-local', max_parallel_turns=2,
        supervisor_manifest_dir=tmp_path / 'supervisor', heartbeat_interval_s=1,
        agents={'agy': {'timeout_s': 5}}, transport=None)


def test_dispatch_runs_two_accounts_concurrently_and_drains(tmp_path):
    from tools.runner_dispatch import RunnerDispatch
    cfg = dispatcher_config(tmp_path)
    entered = [threading.Event(), threading.Event()]
    release = threading.Event()
    configs = []

    def run(config, task, supervisor, *, capacity_lease):
        configs.append(config)
        entered[task['number']].set()
        assert release.wait(5)
        return {'exit_code': 0}

    dispatcher = RunnerDispatch(cfg, run, lambda *args: (200, {'ok': True}))
    try:
        dispatcher.observe_protocol({'execution_schema': 1})
        for number, account in enumerate((ACCOUNT, OTHER)):
            dispatcher.submit({'number': number, 'task_id': f't-{number}', 'attempt_id': f'a-{number}',
                'nonce': f'n-{number}', 'agent_type': 'agy', 'provider_account_id': account})
        assert all(event.wait(5) for event in entered)
        assert dispatcher.active == 2
        assert dispatcher.poll_availability() is None
        assert all(config is not cfg for config in configs) and configs[0] is not configs[1]
    finally:
        release.set()
        dispatcher.close()
    assert dispatcher.active == 0
    assert dispatcher.capacity.snapshot()['active'] == 0


def test_claim_capacity_race_waits_with_original_identity_without_running(tmp_path):
    from tools.runner_dispatch import RunnerDispatch
    from tools.supervisor.execution_capacity import CapacityKey
    cfg = dispatcher_config(tmp_path)
    entered = threading.Event()
    heartbeats = []
    dispatcher = RunnerDispatch(cfg, lambda *args, **kwargs: entered.set(),
        lambda config, path, body: (heartbeats.append((path, body)) or (200, {'ok': True})))
    busy = dispatcher.capacity.try_acquire(CapacityKey('mac-local', 'agy', ACCOUNT), 'other-process')
    try:
        dispatcher.observe_protocol({'execution_schema': 1})
        dispatcher.submit({'task_id': 't-a', 'attempt_id': 'a-original', 'nonce': 'n-original',
            'agent_type': 'agy', 'provider_account_id': ACCOUNT})
        assert not entered.wait(.2)
        assert busy.release()
        assert entered.wait(5)
    finally:
        busy.release()
        dispatcher.close()
    assert heartbeats and all(path == '/api/commands/a-original/heartbeat'
                              and body['nonce'] == 'n-original' for path, body in heartbeats)


def test_old_hub_only_allows_one_turn_and_unknown_lease_never_spawns(tmp_path):
    from tools.runner_dispatch import RunnerDispatch
    cfg = dispatcher_config(tmp_path)
    executed = []
    dispatcher = RunnerDispatch(cfg, lambda *args, **kwargs: executed.append(True),
                                lambda *args: (409, {'ok': False}))
    try:
        dispatcher.observe_protocol({'ok': True})
        assert dispatcher.parallel_limit == 1
        dispatcher.submit({'task_id': 't-a', 'attempt_id': 'a-a', 'nonce': 'n-a', 'agent_type': 'agy'})
    finally:
        dispatcher.close()
    assert not executed


@pytest.mark.skipif(os.name == 'nt', reason='POSIX SIGTERM; Windows drain uses updater protocol')
def test_sigterm_drains_both_children_while_retaining_single_instance_lock(tmp_path):
    from fleet_core.locking import LockBusy, OwnedLock
    root = tmp_path.resolve()
    script = r'''
import json, pathlib, subprocess, sys, time
from types import SimpleNamespace
from tests.test_provider_account_binding import load_runner
from tools.session import runner_capture
root = pathlib.Path(sys.argv[1])
runner = load_runner()
cfg = SimpleNamespace(machine='fixture', max_parallel_turns=2,
    supervisor_manifest_dir=root / 'supervisor', heartbeat_interval_s=1, transport=None)
ACCOUNT, OTHER = 'pa_' + 'a' * 32, 'pa_' + 'b' * 32
cfg.cache_dir, cfg.poll_interval_s, cfg.managed_enabled = root, 1, True
runner.runner_config.load_config = lambda path: cfg
runner._setup_logging = lambda *args, **kwargs: None
runner.client_runtime.announce = lambda *args: None
runner.client_runtime.drain_requested = lambda *args: False
runner_capture.ConversationReplay = lambda *args: SimpleNamespace(start=lambda: None, close=lambda: None)
runner.post_json = lambda *args: (200, {'ok': True})
submitted = 0
def poll(config, *, dispatcher):
    global submitted
    dispatcher.observe_protocol({'execution_schema': 1})
    if submitted == 2:
        return False
    number = submitted
    submitted += 1
    dispatcher.submit({'number': number, 'attempt_id': f'a-{number}', 'nonce': f'n-{number}',
        'agent_type': 'agy', 'provider_account_id': (ACCOUNT, OTHER)[number]})
    return True
runner.poll_once = poll
def execute(config, task, supervisor, **kwargs):
    number = task['number']
    child_code = 'import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); end=time.monotonic()+20\nwhile not p.exists() and time.monotonic()<end: time.sleep(.02)'
    with subprocess.Popen([sys.executable, '-c', child_code, str(root / f'release-{number}')]) as child:
        (root / f'child-{number}.json').write_text(json.dumps({'pid': child.pid}))
        assert child.wait(timeout=22) == 0
    (root / f'finished-{number}').write_text('finished')
runner.run_task_managed = execute
raise SystemExit(runner.main([]))
'''
    process = subprocess.Popen([sys.executable, '-c', script, str(root)],
        cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def wait_for(predicate):
        deadline = time.monotonic() + 8
        while not predicate() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert predicate(), process.communicate(timeout=1) if process.poll() is not None else 'deadline'

    try:
        wait_for(lambda: all((root / f'child-{i}.json').exists() for i in (0, 1)))
        process.send_signal(signal.SIGTERM)
        time.sleep(.1)
        assert process.poll() is None
        with pytest.raises(LockBusy):
            OwnedLock(root / 'runner.lock', 'fixture-contender').acquire()
        (root / 'release-0').write_text('release')
        wait_for(lambda: (root / 'finished-0').exists())
        assert process.poll() is None
        with pytest.raises(LockBusy):
            OwnedLock(root / 'runner.lock', 'fixture-contender').acquire()
        (root / 'release-1').write_text('release')
        output, error = process.communicate(timeout=8)
        assert process.returncode == 0, (output, error)
        lock = OwnedLock(root / 'runner.lock', 'fixture-successor').acquire()
        lock.release()
        for number in (0, 1):
            pid = json.loads((root / f'child-{number}.json').read_text())['pid']
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        for number in (0, 1):
            (root / f'release-{number}').write_text('release')
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
