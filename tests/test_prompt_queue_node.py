"""Node queue admission: trusted bindings and real per-command end evidence."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def binding_fixture(tmp_path):
    from tools.supervisor.model import ManagedSessionManifest
    from tools.session.runner_capture import session_prefix
    project = tmp_path / 'project'
    project.mkdir()
    cwd = tmp_path / 'project.fleet-worktrees' / 'task_1'
    cwd.mkdir(parents=True)
    account = 'pa_' + 'a' * 32
    owner = 'b' * 64
    cfg = SimpleNamespace(machine='node_1', cache_dir=tmp_path / 'cache',
        supervisor_manifest_dir=tmp_path / 'supervisor', projects={'registered': project})
    task = {'task_id': 'task_1', 'attempt_id': 'attempt_1', 'agent_type': 'agy',
        'project': 'registered', 'provider_account_id': account}
    manifest = ManagedSessionManifest(session_id=session_prefix(cfg.machine) + 'attempt_1',
        machine_id=cfg.machine, attempt_id='attempt_1', process_group_id='grp_1',
        agent='agy', state='terminated', reason='completed',
        capability_manifest={'resume': True, 'provider_account_id': account})
    identity = {'session_id': manifest.session_id, 'machine_id': cfg.machine, 'agent': 'agy',
        'cwd': str(cwd), 'exe_path': sys.executable, 'env': {}, 'resume_token': 'exact-native-id',
        'resume_options': [str(Path('tools/providers/agy_worker.py').resolve()),
            '--vendor-command', '["agy","acp"]', '--account-root',
            str(cfg.supervisor_manifest_dir / 'provider-accounts'), '--account-id', account,
            '--account-owner', owner, '--account-generation', '1'], 'model_config': None}
    account_state = {'state': 'ready', 'logged_in': True, 'owner_digest': owner, 'generation': 1}
    return cfg, task, manifest, identity, account_state


def test_capability_requires_original_account_exact_workspace_and_observed_identity(tmp_path, monkeypatch):
    from tools.supervisor import queue_evidence as queue
    cfg, task, manifest, identity, account = binding_fixture(tmp_path)
    monkeypatch.setattr(queue, '_account_state', lambda *_: account)
    value = queue.prove_binding(cfg, task, manifest, identity)
    assert value['version'] == 1 and value['provider_account_id'] == task['provider_account_id']
    assert len(value['native_binding_revision']) == len(value['workspace_registration_identity']) == 64
    assert 'exact-native-id' not in json.dumps(value) and str(tmp_path) not in json.dumps(value)
    assert queue.prove_binding(cfg, task, manifest, identity) == value
    for changes in ({'resume_token': ''}, {'cwd': str(tmp_path)}, {'model_config': {'mode': 'catalog'}},
                    {'env': {'HOME': 'different'}}):
        changed = {**identity, **changes}
        if changes.keys() == {'env'}:
            assert queue.prove_binding(cfg, task, manifest, changed)['native_binding_revision'] != value['native_binding_revision']
        else:
            assert queue.prove_binding(cfg, task, manifest, changed) is None
    for changes in ({'launch_origin': 'agf'}, {'provider_account_id': 'pa_' + 'c' * 32},
                    {'attempt_id': ''}, {'task_id': ''}):
        assert queue.prove_binding(cfg, {**task, **changes}, manifest, identity) is None
    manifest.capability_manifest = {'resume': True, 'desktop_bridge': True}
    assert queue.prove_binding(cfg, task, manifest, identity) is None


def test_account_generation_or_owner_change_invalidates_frozen_binding(tmp_path, monkeypatch):
    from tools.supervisor import queue_evidence as queue
    cfg, task, manifest, identity, account = binding_fixture(tmp_path)
    monkeypatch.setattr(queue, '_account_state', lambda *_: account)
    frozen = queue.prove_binding(cfg, task, manifest, identity)
    assert frozen is not None
    account['generation'] += 1
    assert queue.prove_binding(cfg, task, manifest, identity) is None
    account['owner_digest'] = 'd' * 64
    assert queue.prove_binding(cfg, task, manifest, identity) is None
    account.update(owner_digest='b' * 64, state='disabled')
    assert queue.prove_binding(cfg, task, manifest, identity) is None


def test_legacy_and_adopted_identity_never_gain_queue_capability(tmp_path, monkeypatch):
    from tools.supervisor import queue_evidence as queue
    cfg, task, manifest, identity, account = binding_fixture(tmp_path)
    monkeypatch.setattr(queue, '_account_state', lambda *_: account)
    for family in ('codex', 'claude_code', 'pi', 'zcode', 'hermes'):
        manifest.agent = family
        assert queue.prove_binding(cfg, {**task, 'agent_type': family}, manifest,
            {**identity, 'agent': family}) is None
    manifest.agent = 'agy'
    manifest.capability_manifest['resume'] = False
    assert queue.prove_binding(cfg, task, manifest, identity) is None


def test_missing_or_ambiguous_launch_generation_never_gains_queue_proof(tmp_path, monkeypatch):
    from tools.supervisor import queue_evidence as queue
    cfg, task, manifest, identity, account = binding_fixture(tmp_path)
    monkeypatch.setattr(queue, '_account_state', lambda *_: account)
    options = identity['resume_options'][:-2]
    for changed in (options, [*options, '--account-generation', '01'],
            [*options, '--account-generation', '1', '--account-generation', '1']):
        assert queue.prove_binding(cfg, task, manifest, {**identity, 'resume_options': changed}) is None


def test_completion_schema_requires_exact_binding_and_end_observation():
    from fleet_core.continuation_result import validate_result
    from tests.test_continuation_results import result
    completion = {'version': 1, 'machine_id': 'node_1', 'attempt_id': 'attempt_1',
        'process_group_id': 'grp_1', 'native_binding_revision': 'a' * 64,
        'node_boot_id': 'boot_' + 'b' * 32, 'end_observed': True}
    assert validate_result(result(completion=completion))['completion'] == completion
    for field, invalid in (('end_observed', False), ('attempt_id', ''),
            ('native_binding_revision', 'private-native-id'), ('version', True)):
        with pytest.raises(ValueError, match='invalid_continuation_result'):
            validate_result(result(completion={**completion, field: invalid}))


@pytest.fixture
def queue_runtime(tmp_path, monkeypatch, request):
    """Real ACP worker, private account and original task worktree; no vendor API."""
    from tools.adapters.agy import AgyAdapter
    from tools.providers.agy_accounts import AgyAccounts
    from tools.runner_config import RunnerConfig
    from tools.session.runner_capture import RunnerCapture, session_prefix
    from tools.supervisor.supervisor import Supervisor
    from tools.supervisor.continuation_capture import ContinuationCapture
    from tools.supervisor import continuation_capture
    root = tmp_path / 'registered'
    root.mkdir()
    cwd = tmp_path / 'registered.fleet-worktrees' / 'task_queue'
    cwd.mkdir(parents=True)
    cfg = RunnerConfig(hub='https://fixture.invalid', machine='fixture-node', credential='test',
        runner_id='fixture-node', projects={'registered': root}, agents={}, cache_dir=tmp_path / 'cache',
        supervisor_manifest_dir=tmp_path / 'supervisor')
    account, owner = 'pa_' + 'a' * 32, 'b' * 64
    accounts = AgyAccounts(cfg.supervisor_manifest_dir / 'provider-accounts')
    accounts.apply(account, 'create', 1, owner_digest=owner)
    accounts.apply(account, 'login', 2, owner_digest=owner)
    accounts.set_state(account, 2, 'ready')
    trace = tmp_path / 'wire.jsonl'
    release = Path(str(trace) + '.release')
    release.write_text('release initial turn', encoding='utf-8')
    peer = Path(__file__).parent / 'fixtures/providers/agy_acp_peer.py'
    adapter = AgyAdapter(command=[sys.executable, str(peer.resolve()), 'stream_barrier', str(trace)])
    adapter.bind_account(accounts.root, account, owner, generation=accounts.read(account)['generation'])
    argv = adapter.build_argv('initial')
    argv[2:2] = ['--request-timeout', '3', '--settle-gap', '.05']
    task = {'task_id': 'task_queue', 'attempt_id': 'attempt_queue', 'agent_type': 'agy',
        'instruction': 'initial', 'provider_account_id': account, 'project': 'registered'}
    supervisor = Supervisor(cfg.supervisor_manifest_dir, cfg.machine)
    sid = session_prefix(cfg.machine) + task['attempt_id']
    manifest = supervisor.launch(agent='agy', command=argv, cwd=str(cwd), env_allowlist={},
        session_id=sid, attempt_id=task['attempt_id'], capability_manifest={'provider_account_id': account})
    uploaded = []
    def post(cfg, path, value):
        if path == '/api/runner-continuation-results':
            uploaded.append(copy.deepcopy(value))
            return 503, {}
        events = value.get('events', [])
        return 200, {'ok': True, 'ack_sequence': max((event['sequence'] for event in events), default=0)}
    monkeypatch.setattr(continuation_capture, 'post', post)
    capture = RunnerCapture(cfg, task, post, process_group_id=manifest.process_group_id)
    result = supervisor.wait_session(sid, timeout_s=6, on_line=capture.line)
    assert result.exit_code == 0
    if getattr(request, 'param', None) == 'rotate_before_first_finish':
        # A completed process can no longer observe cancellation. Its retained
        # native identity must not gain proof for a subsequent account login.
        accounts.apply(account, 'logout', 3, owner_digest=owner)
        accounts.apply(account, 'login', 4, owner_digest=owner)
        accounts.set_state(account, 4, 'ready')
    capture.finish(0, resumable=supervisor.continuation_ready(sid))
    release.unlink()  # Exact temporary fixture barrier, created above and regenerated below.
    controller = ContinuationCapture(cfg, supervisor)
    try:
        yield SimpleNamespace(cfg=cfg, controller=controller, supervisor=supervisor, sid=sid,
            capture=capture, release=release, trace=trace, uploaded=uploaded, account=account,
            accounts=accounts)
    finally:
        release.write_text('finish fixture', encoding='utf-8')
        for thread in controller._threads.values():
            thread.join(8)
        if controller._replay_worker:
            controller._replay_worker.join(3)
        supervisor.terminate_session(sid, grace_s=1)


def observation(controller, sid):
    for _ in range(3):
        rows = controller.queue_observations()
        match = next((row for row in rows if row['session_id'] == sid), None)
        if match is not None:
            return match
    return None


def test_observation_scan_rotates_beyond_32_sessions_with_nontarget_noise(tmp_path, monkeypatch):
    from tools.runner_source import atomic_private_json
    from tools.session.runner_capture import session_prefix
    from tools.supervisor.continuation_capture import ContinuationCapture
    from tools.supervisor import queue_evidence
    cfg = SimpleNamespace(machine='fixture-node', cache_dir=tmp_path / 'cache')
    root = cfg.cache_dir / 'conversations'
    root.mkdir(parents=True)
    prefix = session_prefix(cfg.machine)
    manifests = {}
    observed_proofs = []
    for index in range(97):
        (root / f'noise-{index}.txt').write_text('nontarget', encoding='utf-8')
    def retain(index):
        sid = prefix + f'attempt_{index}'
        frozen = {'version': 1, 'machine_id': cfg.machine, 'session_id': sid,
            'attempt_id': f'attempt_{index}', 'provider_account_id': 'pa_'+'a'*32,
            'workspace_registration_identity': 'b'*64, 'native_binding_revision': 'c'*64}
        atomic_private_json(root / (sid + '.json'), {'queue_protocol_version': 1,
            'queue_binding': frozen, 'closed': True, 'queue_end': {
                'process_group_id': f'grp_{index}', 'native_binding_revision': 'c'*64}})
        manifests[sid] = SimpleNamespace(state='terminated', reason='completed',
            process_group_id=f'grp_{index}')
        return sid
    expected = {retain(index) for index in range(75)}
    monkeypatch.setattr(queue_evidence, 'load_identity', lambda *_: {})
    def prove(_cfg, task, manifest, identity):
        observed_proofs.append(task['queue_binding']['session_id'])
        return task['queue_binding']
    monkeypatch.setattr(queue_evidence, 'prove_binding', prove)
    monkeypatch.setattr(queue_evidence, 'writer_lock', lambda *_:
        SimpleNamespace(acquire=lambda **_: None, release=lambda: None))
    controller = ContinuationCapture(cfg, SimpleNamespace(get=manifests.__getitem__))
    rows = []
    counts = {}
    for _ in range(18):
        before = len(observed_proofs)
        batch = controller.queue_observations()
        assert len(batch) <= 32 and len(observed_proofs) - before <= 32
        assert len({row['session_id'] for row in batch}) == len(batch)
        rows.extend(batch)
        for row in batch:
            counts[row['session_id']] = counts.get(row['session_id'], 0) + 1
    assert set(counts) == expected and min(counts.values()) >= 2
    assert [row['observation_sequence'] for row in rows] == list(range(1, len(rows) + 1))
    added = retain(75)
    refreshed = set()
    for _ in range(12):
        refreshed.update(row['session_id'] for row in controller.queue_observations())
    assert expected | {added} == refreshed
    if controller._queue_scan is not None:
        controller._queue_scan.close()


def test_controller_restart_rotates_boot_and_samples_original_binding(queue_runtime):
    from tools.supervisor.continuation_capture import ContinuationCapture
    r = queue_runtime
    first = observation(r.controller, r.sid)
    again = observation(r.controller, r.sid)
    assert again['node_boot_id'] == first['node_boot_id']
    assert again['observation_sequence'] > first['observation_sequence']
    restarted = ContinuationCapture(r.cfg, r.supervisor)
    fresh = observation(restarted, r.sid)
    assert fresh['node_boot_id'] != first['node_boot_id']
    assert fresh['observation_sequence'] == 1
    for key in ('session_id', 'attempt_id', 'process_group_id', 'native_binding_revision'):
        assert fresh[key] == first[key]


@pytest.mark.parametrize('queue_runtime', ['rotate_before_first_finish'], indirect=True)
def test_initial_capture_cannot_rebind_completed_native_identity_to_new_account_generation(queue_runtime):
    r = queue_runtime
    task = json.loads(r.capture.record.read_text(encoding='utf-8'))
    assert task.get('queue_binding') is None
    assert task.get('queue_end') is None
    assert observation(r.controller, r.sid) is None
    wire = r.trace.read_bytes()
    assert r.controller.send(r.sid, 'must never resume a changed account', 'cmd_initial_rotated',
        require_queue=True) == 'native_session_unbound'
    assert r.trace.read_bytes() == wire


@pytest.mark.parametrize('rotate_account', [False, True])
def test_managed_cli_runner_freezes_initial_account_generation(queue_runtime, monkeypatch, rotate_account):
    from tests.test_provider_account_binding import load_runner
    from tools.supervisor.queue_evidence import load_identity
    from tools.session.runner_capture import session_prefix
    r = queue_runtime
    runner = load_runner()
    task = {'task_id': 'task_cli', 'attempt_id': 'attempt_cli', 'nonce': 'nonce_cli',
        'agent_type': 'agy', 'instruction': 'initial CLI fixture', 'project': 'registered',
        'provider_account_id': r.account, 'provider_account_owner': 'b'*64}
    project = r.cfg.projects['registered']
    cwd = project.parent / (project.name + '.fleet-worktrees') / task['task_id']
    cwd.mkdir()
    peer = Path(__file__).parent / 'fixtures/providers/agy_acp_peer.py'
    r.cfg.agents = {'agy': {'command': [sys.executable, str(peer.resolve()), 'echo',
        str(r.trace.with_name('cli-wire.jsonl'))], 'timeout_s': 6}}
    initial_generation = r.accounts.read(r.account)['generation']
    monkeypatch.setattr(runner.worktree, 'create_worktree', lambda *_: cwd)
    monkeypatch.setattr(runner.worktree, 'cleanup_worktree', lambda *_: None)
    monkeypatch.setattr(runner, '_collect_outputs', lambda *_:
        {'diff': '', 'files': [], 'patch': '', 'summary': ''})
    monkeypatch.setattr(runner, '_submit_result', lambda *_, **__: None)
    monkeypatch.setattr(runner, 'post_json', lambda *_: (503, {}))
    wait = r.supervisor.wait_session
    def completed(*args, **kwargs):
        result = wait(*args, **kwargs)
        assert result.outcome == 'finished' and result.exit_code == 0
        if rotate_account:
            r.accounts.apply(r.account, 'logout', 3, owner_digest='b'*64)
            r.accounts.apply(r.account, 'login', 4, owner_digest='b'*64)
            r.accounts.set_state(r.account, 4, 'ready')
        return result
    monkeypatch.setattr(r.supervisor, 'wait_session', completed)
    assert runner.run_task_managed(r.cfg, task, r.supervisor) == {'exit_code': 0}
    sid = session_prefix(r.cfg.machine) + task['attempt_id']
    recipe = load_identity(r.cfg, sid)['resume_options']
    assert recipe.count('--account-generation') == 1
    assert recipe[recipe.index('--account-generation') + 1] == str(initial_generation)
    retained = json.loads((r.cfg.cache_dir / 'conversations' / (sid + '.json')).read_text(encoding='utf-8'))
    if rotate_account:
        assert retained.get('queue_binding') is None and retained.get('queue_end') is None
        assert observation(r.controller, sid) is None
    else:
        assert retained['queue_binding']['account_generation'] == initial_generation
        assert observation(r.controller, sid)['state'] == 'idle'


def test_appended_is_live_until_exact_command_end_and_retries_never_respawn(queue_runtime):
    import time
    r = queue_runtime
    initial = observation(r.controller, r.sid)
    assert initial['state'] == 'idle' and initial['end_observed'] is True
    assert initial['queued_followup_v1'] is True
    assert r.controller.send(r.sid, 'queued one', 'cmd_queue_1', require_queue=True) == 'appended'
    busy = observation(r.controller, r.sid)
    assert busy['state'] == 'busy' and busy['end_observed'] is False
    assert busy['node_boot_id'] == initial['node_boot_id']
    assert busy['observation_sequence'] > initial['observation_sequence']
    assert not r.controller.results.retained('cmd_queue_1')
    assert r.controller.send(r.sid, 'queued two', 'cmd_queue_2', require_queue=True) == 'session_busy'
    r.release.write_text('finish first queued turn', encoding='utf-8')
    deadline = time.monotonic() + 8
    while r.controller.active and time.monotonic() < deadline:
        time.sleep(.02)
    assert not r.controller.active
    stored = r.controller.results._read(r.controller.results.root / 'cmd_queue_1.json')['result']
    assert stored['execution_state'] == 'succeeded'
    assert stored['completion'] == {'version': 1, 'machine_id': r.cfg.machine,
        'attempt_id': 'attempt_queue', 'process_group_id': initial['process_group_id'],
        'native_binding_revision': initial['native_binding_revision'],
        'node_boot_id': initial['node_boot_id'], 'end_observed': True}
    wire = r.trace.read_text(encoding='utf-8')
    for _ in range(3):
        r.controller.results.replay()
    assert r.trace.read_text(encoding='utf-8') == wire
    assert r.uploaded and all(row == stored for row in r.uploaded)
    requests = [json.loads(line) for line in wire.splitlines()]
    assert sum(row.get('method') == 'session/new' for row in requests) == 1
    resumed = [row for row in requests if row.get('method') == 'session/resume']
    assert len(resumed) == 1 and resumed[0]['params']['sessionId'] == 'agy_native_fixture'


def test_external_writer_and_changed_account_fail_before_native_launch(queue_runtime):
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    with writer_lock(r.cfg, identity):
        wire = r.trace.read_bytes()
        assert r.controller.send(r.sid, 'blocked', 'cmd_blocked', require_queue=True) == 'session_busy'
        assert r.trace.read_bytes() == wire
    r.accounts.apply(r.account, 'logout', 3, owner_digest='b' * 64)
    assert r.controller.send(r.sid, 'wrong account', 'cmd_wrong', require_queue=True) == 'native_session_unbound'
    assert r.trace.read_bytes() == wire
    revoked = observation(r.controller, r.sid)
    assert revoked['state'] == 'unsupported' and revoked['queued_followup_v1'] is False


def test_native_writer_process_death_releases_kernel_lock(queue_runtime):
    import subprocess
    from fleet_core.locking import LockBusy
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    child = subprocess.Popen([sys.executable, '-c', '''
import json, sys
from types import SimpleNamespace
from tools.supervisor.queue_evidence import writer_lock
lock = writer_lock(SimpleNamespace(supervisor_manifest_dir=sys.argv[1]), json.loads(sys.argv[2]))
lock.acquire(timeout=0)
print('locked', flush=True)
sys.stdin.buffer.read(1)
''', str(r.cfg.supervisor_manifest_dir), json.dumps(identity)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=Path(__file__).resolve().parents[1])
    try:
        assert child.stdout.readline().rstrip(b'\r\n') == b'locked'
        with pytest.raises(LockBusy):
            writer_lock(r.cfg, identity).acquire(timeout=0)
        child.kill()
        child.wait(timeout=3)
        with writer_lock(r.cfg, identity):
            pass
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
        child.stdin.close()
        child.stdout.close()
        child.stderr.close()


def test_historical_index_without_new_end_proof_cannot_advertise(queue_runtime):
    from tools.runner_source import atomic_private_json
    r = queue_runtime
    task = json.loads(r.capture.record.read_text(encoding='utf-8'))
    task.pop('queue_end')
    atomic_private_json(r.capture.record, task)
    value = observation(r.controller, r.sid)
    assert value['state'] == 'unsupported'
    wire = r.trace.read_bytes()
    assert r.controller.send(r.sid, 'missing end', 'cmd_no_end', require_queue=True) == 'native_session_unbound'
    assert r.trace.read_bytes() == wire
    task.pop('queue_protocol_version')
    atomic_private_json(r.capture.record, task)
    assert observation(r.controller, r.sid) is None


def test_queue_observation_validator_rejects_unbounded_and_fabricated_idle(queue_runtime):
    from fleet_core.prompt_queue_node import validate_queue_observations
    r = queue_runtime
    value = observation(r.controller, r.sid)
    assert validate_queue_observations([value]) == [value]
    for raw in ([value] * 33, [value, value], [{**value, 'end_observed': False}],
            [{**value, 'observation_sequence': True}], [{**value, 'cwd': '/private'}],
            [{**value, 'native_binding_revision': 'native-id'}]):
        with pytest.raises(ValueError, match='invalid_queue_observations'):
            validate_queue_observations(raw)


def test_durable_ended_draft_recovers_exact_original_command_without_model_replay(queue_runtime, monkeypatch):
    import time
    from tools.supervisor.continuation_capture import ContinuationCapture
    r = queue_runtime
    first = observation(r.controller, r.sid)
    def unavailable(*args, **kwargs):
        raise OSError('fixture result storage interrupted after durable end')
    monkeypatch.setattr(r.controller, '_store_result', unavailable)
    assert r.controller.send(r.sid, 'recover ended', 'cmd_ended', require_queue=True) == 'appended'
    r.release.write_text('finish interrupted turn', encoding='utf-8')
    deadline = time.monotonic() + 8
    while r.controller.active and time.monotonic() < deadline:
        time.sleep(.02)
    assert not r.controller.active
    draft = r.controller.results.drafts(session_id=r.sid)[0]
    assert draft['phase'] == 'ended'
    assert draft['end_result']['completion']['node_boot_id'] == first['node_boot_id']
    assert not r.controller.results.retained('cmd_ended')
    wire = r.trace.read_bytes()
    restarted = ContinuationCapture(r.cfg, r.supervisor)
    assert restarted.node_boot_id != first['node_boot_id']
    restarted._recover_results()
    recovered = restarted.results._read(restarted.results.root / 'cmd_ended.json')['result']
    assert recovered == draft['end_result']
    assert recovered['execution_state'] == 'succeeded'
    assert recovered['completion']['node_boot_id'] == first['node_boot_id']
    assert r.trace.read_bytes() == wire


def test_worker_checks_original_account_generation_before_vendor_process(queue_runtime):
    import subprocess
    from tools.supervisor.queue_evidence import load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    generation = r.accounts.read(r.account)['generation']
    options = list(identity['resume_options'])
    assert options.count('--account-generation') == 1
    options[options.index('--account-generation') + 1] = str(generation + 1)
    wire = r.trace.read_bytes()
    invoked = subprocess.run([identity['exe_path'], *options,
        '--resume-session', identity['resume_token'], '--instruction=must never reach vendor'], cwd=identity['cwd'],
        capture_output=True, text=True, encoding='utf-8', timeout=5)
    assert invoked.returncode == 127
    assert 'provider_unavailable' in invoked.stdout and not invoked.stderr
    assert r.trace.read_bytes() == wire


def test_control_poll_carries_only_validated_observations_and_requires_queue_preflight(tmp_path):
    from tools.supervisor.control_client import ControlClient, NonceStore
    from tools.supervisor.model import ManagedSessionManifest
    seen, sends = [], []
    manifest = ManagedSessionManifest(session_id='runner_fixture', machine_id='m1',
        process_group_id='grp_1', attempt_id='att_1', state='terminated', reason='completed')
    supervisor = SimpleNamespace(get=lambda _: manifest)
    value = {'version': 1, 'machine_id': 'm1', 'session_id': 'runner_fixture',
        'attempt_id': 'att_1', 'process_group_id': 'grp_1', 'provider_account_id': 'pa_' + 'a'*32,
        'workspace_registration_identity': 'b'*64, 'native_binding_revision': 'c'*64,
        'queued_followup_v1': True, 'native_identity_state': 'verified', 'state': 'idle',
        'end_observed': True, 'node_boot_id': 'boot_1', 'observation_sequence': 1}
    continuation = SimpleNamespace(queue_observations=lambda: [value],
        send=lambda *args, **kwargs: sends.append((args, kwargs)) or 'appended')
    def transport(path, body, headers):
        seen.append((path, body))
        return 200, {'ok': True, 'commands': []}
    client = ControlClient(hub_url='', machine_id='m1', credential='test', hub_public_key=b'x',
        public_supervisor=supervisor, transport=transport, continuation=continuation,
        nonce_store=NonceStore(tmp_path / 'nonces'))
    assert client.poll_once() == {'ok': True, 'commands': 0}
    assert seen[-1] == ('/api/supervisor/poll', {'queue_observations': [value]})
    assert client._execute_payload('append_user_turn', 'cmd_queue', 'runner_fixture',
        {'text': 'hello'}, require_queue=True) == ('succeeded', 'appended')
    assert sends == [(('runner_fixture', 'hello'), {'command_id': 'cmd_queue', 'require_queue': True})]
    client.continuation = None
    assert client._execute_payload('append_user_turn', 'cmd_queue', 'runner_fixture',
        {'text': 'hello'}, require_queue=True) == ('rejected', 'native_session_unbound')


def test_native_preflight_refuses_restored_identity_drift_before_spawn(queue_runtime, monkeypatch):
    r = queue_runtime
    original = r.supervisor._continuations.restore
    def drift(entry):
        restored = original(entry)
        entry.resume_token = 'different-native-identity'
        return restored
    monkeypatch.setattr(r.supervisor._continuations, 'restore', drift)
    wire = r.trace.read_bytes()
    assert r.controller.send(r.sid, 'must not fork', 'cmd_drift', require_queue=True) == 'native_session_unbound'
    assert r.trace.read_bytes() == wire


def test_second_controller_never_finalizes_live_owner_draft_unknown(queue_runtime):
    from tools.supervisor.continuation_capture import ContinuationCapture
    r = queue_runtime
    assert r.controller.send(r.sid, 'one owner', 'cmd_owned', require_queue=True) == 'appended'
    peer = ContinuationCapture(r.cfg, r.supervisor)
    peer._recover_results()
    assert not peer.results.retained('cmd_owned')
    assert peer.results.drafts(session_id=r.sid)[0]['phase'] == 'dispatched'


def test_capture_setup_failure_holds_native_writer_until_child_cleanup(queue_runtime, monkeypatch):
    from fleet_core.locking import LockBusy
    from tools.session.runner_capture import RunnerCapture
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    owned_during_stop = []
    terminate = r.supervisor.terminate_session
    def stop(*args, **kwargs):
        probe = writer_lock(r.cfg, identity)
        try:
            probe.acquire(timeout=0)
        except LockBusy:
            owned_during_stop.append(True)
        else:
            owned_during_stop.append(False)
            probe.release()
        return terminate(*args, **kwargs)
    monkeypatch.setattr(r.supervisor, 'terminate_session', stop)
    monkeypatch.setattr(RunnerCapture, 'begin_turn', lambda *args, **kwargs:
        (_ for _ in ()).throw(RuntimeError('fixture capture setup failed after spawn')))
    with pytest.raises(RuntimeError, match='fixture capture setup failed'):
        r.controller.send(r.sid, 'one failed setup', 'cmd_setup_failed', require_queue=True)
    assert owned_during_stop == [True]
    assert r.supervisor.get(r.sid).state != 'running'
    with writer_lock(r.cfg, identity):
        pass  # A stopped child releases its cooperative writer for recovery.


def test_escape_unverified_outcome_keeps_native_writer_fenced(queue_runtime, monkeypatch):
    from fleet_core.locking import LockBusy
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    create = r.supervisor._ops.create
    group_kill = r.supervisor._ops.group_kill
    group_reap = r.supervisor._ops.group_reap
    spawned = []
    def race_create(*args, **kwargs):
        handle = create(*args, **kwargs)
        spawned.append(handle)
        r.supervisor._entries[r.sid].control_epoch += 1
        return handle
    monkeypatch.setattr(r.supervisor._ops, 'create', race_create)
    monkeypatch.setattr(r.supervisor._ops, 'group_kill', lambda *_: False)
    monkeypatch.setattr(r.supervisor, '_wait_gone', lambda *_, **__: False)
    monkeypatch.setattr(r.supervisor._ops, 'group_reap', lambda *_, **__: False)
    try:
        assert r.controller.send(r.sid, 'uncertain child', 'cmd_escape_unverified', require_queue=True) == 'escape_unverified'
        assert len(spawned) == 1
        assert r.supervisor.get(r.sid).reason == 'escape_unverified'
        probe = writer_lock(r.cfg, identity)
        with pytest.raises(LockBusy):
            probe.acquire(timeout=0)
        draft = r.controller.results.drafts(session_id=r.sid)[0]
        assert draft['command_id'] == 'cmd_escape_unverified'
        assert draft['phase'] == 'prepared'
        assert r.controller.send(r.sid, 'second uncertain child', 'cmd_escape_unverified_2', require_queue=True) == 'session_busy'
        r.controller._release_queue_writer(r.sid, after_spawn=True)
        with pytest.raises(LockBusy):
            writer_lock(r.cfg, identity).acquire(timeout=0)
    finally:
        for handle in spawned:
            group_kill(handle, 9)
            assert group_reap(handle, timeout=3)
            r.supervisor._ops.close(handle)


@pytest.mark.parametrize('cleanup', ['unknown', 'raises'])
def test_append_persist_failure_after_spawn_keeps_writer_fenced_and_draft(queue_runtime, monkeypatch, cleanup):
    from fleet_core.locking import LockBusy
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    original_persist = r.supervisor._persist

    def interrupted(manifest):
        if manifest.reason == 'appended':
            raise OSError('fixture disk write interrupted after child spawn')
        return original_persist(manifest)

    monkeypatch.setattr(r.supervisor, '_persist', interrupted)
    terminate = r.supervisor.terminate_session
    def unconfirmed(*_, **__):
        if cleanup == 'raises':
            raise RuntimeError('fixture cleanup interrupted')
        return 'liveness_unknown'
    monkeypatch.setattr(r.supervisor, 'terminate_session', unconfirmed)
    try:
        with pytest.raises(OSError, match='interrupted after child spawn'):
            r.controller.send(r.sid, 'persist interrupted', 'cmd_persist_interrupted', require_queue=True)
        probe = writer_lock(r.cfg, identity)
        with pytest.raises(LockBusy):
            probe.acquire(timeout=0)
        assert r.supervisor._handle_of(r.sid) is not None
        draft = r.controller.results.drafts(session_id=r.sid)[0]
        assert draft['command_id'] == 'cmd_persist_interrupted'
        assert draft['phase'] == 'prepared'
        assert r.controller.send(r.sid, 'second persist turn', 'cmd_persist_second', require_queue=True) == 'session_busy'
        r.controller._recover_results(session_id=r.sid)
        assert not r.controller.results.retained('cmd_persist_interrupted')
        assert r.controller.results.drafts(session_id=r.sid)[0] == draft
    finally:
        monkeypatch.setattr(r.supervisor, 'terminate_session', terminate)
        terminate(r.sid, grace_s=1)
        r.controller._release_queue_writer(r.sid, after_spawn=True)


def test_append_persist_failure_cleans_child_before_releasing_native_writer(queue_runtime, monkeypatch):
    from fleet_core.locking import LockBusy
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    original_persist = r.supervisor._persist
    terminated = []
    terminate = r.supervisor.terminate_session
    def interrupted(manifest):
        if manifest.reason == 'appended':
            raise OSError('fixture disk write interrupted after child spawn')
        return original_persist(manifest)
    def stop(*args, **kwargs):
        with pytest.raises(LockBusy):
            writer_lock(r.cfg, identity).acquire(timeout=0)
        terminated.append(r.supervisor._handle_of(r.sid))
        return terminate(*args, **kwargs)
    monkeypatch.setattr(r.supervisor, '_persist', interrupted)
    monkeypatch.setattr(r.supervisor, 'terminate_session', stop)
    with pytest.raises(OSError, match='interrupted after child spawn'):
        r.controller.send(r.sid, 'persist cleanup', 'cmd_persist_cleanup', require_queue=True)
    monkeypatch.setattr(r.supervisor, 'terminate_session', terminate)
    assert len(terminated) == 1 and terminated[0] is not None
    assert not r.supervisor._ops.group_alive(terminated[0])
    assert r.supervisor._handle_of(r.sid) is None
    with writer_lock(r.cfg, identity):
        pass
    r.controller._recover_results(session_id=r.sid)
    result = r.controller.results._read(r.controller.results.root / 'cmd_persist_cleanup.json')['result']
    assert result['execution_state'] == 'unknown' and 'completion' not in result


def test_second_send_cannot_release_fence_when_append_left_startup_manifest(queue_runtime, monkeypatch):
    from fleet_core.locking import LockBusy
    from tools.supervisor import queue_evidence
    r = queue_runtime
    identity = queue_evidence.load_identity(r.cfg, r.sid)
    def interrupted(*_):
        raise OSError('fixture append outcome unavailable')
    monkeypatch.setattr(r.supervisor, 'append_user_turn', interrupted)
    with pytest.raises(OSError, match='append outcome unavailable'):
        r.controller.send(r.sid, 'unknown append', 'cmd_append_unknown', require_queue=True)
    held = r.controller._queue_writers[r.sid]
    calls = []
    def identity_unavailable(*_):
        calls.append('identity')
        raise OSError('fixture identity unavailable')
    monkeypatch.setattr(queue_evidence, 'load_identity', identity_unavailable)
    try:
        assert r.controller.send(r.sid, 'must stay fenced', 'cmd_append_unknown_2', require_queue=True) == 'session_busy'
        assert calls == []
        with pytest.raises(LockBusy):
            queue_evidence.writer_lock(r.cfg, identity).acquire(timeout=0)
        assert r.controller.results.drafts(session_id=r.sid)[0]['command_id'] == 'cmd_append_unknown'
    finally:
        held.release()


@pytest.mark.parametrize('failing_cleanup', ['stop_upload', 'close'])
def test_capture_cleanup_failure_preserves_original_error_and_native_fence(queue_runtime, monkeypatch, failing_cleanup):
    from fleet_core.locking import LockBusy
    from tools.session.runner_capture import RunnerCapture
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    cleanups = []
    def begin(capture, *_args, **_kwargs):
        owner = capture if failing_cleanup == 'stop_upload' else capture.bridge
        original = getattr(owner, failing_cleanup)
        cleanups.append(original)
        monkeypatch.setattr(owner, failing_cleanup, lambda: (_ for _ in ()).throw(RuntimeError('fixture cleanup error')))
        raise OSError('fixture original setup error')
    monkeypatch.setattr(RunnerCapture, 'begin_turn', begin)
    try:
        with pytest.raises(OSError, match='fixture original setup error'):
            r.controller.send(r.sid, 'cleanup failure', 'cmd_cleanup_failure', require_queue=True)
        assert r.supervisor._handle_of(r.sid) is None
        with pytest.raises(LockBusy):
            writer_lock(r.cfg, identity).acquire(timeout=0)
        assert r.controller.results.drafts(session_id=r.sid)[0]['command_id'] == 'cmd_cleanup_failure'
    finally:
        for cleanup in cleanups:
            cleanup()
        r.controller._release_queue_writer(r.sid, after_spawn=True)


@pytest.mark.parametrize('cleanup', ['unknown', 'raises'])
def test_finish_failure_keeps_unknown_child_draft_recoverable(queue_runtime, monkeypatch, cleanup):
    from fleet_core.locking import LockBusy
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    terminate = r.supervisor.terminate_session
    def unavailable(*_, **__):
        raise OSError('fixture wait interrupted')
    def unconfirmed(*_, **__):
        if cleanup == 'raises':
            raise RuntimeError('fixture cleanup interrupted')
        return 'liveness_unknown'
    monkeypatch.setattr(r.supervisor, 'wait_session', unavailable)
    monkeypatch.setattr(r.supervisor, 'terminate_session', unconfirmed)
    try:
        assert r.controller.send(r.sid, 'finish unknown child', 'cmd_finish_unknown', require_queue=True) == 'appended'
        r.controller._threads[r.sid].join(3)
        assert not r.controller.active
        assert r.supervisor._handle_of(r.sid) is not None
        with pytest.raises(LockBusy):
            writer_lock(r.cfg, identity).acquire(timeout=0)
        assert not r.controller.results.retained('cmd_finish_unknown')
        draft = r.controller.results.drafts(session_id=r.sid)[0]
        assert draft['phase'] == 'dispatched' and draft['command_id'] == 'cmd_finish_unknown'
        r.controller._recover_results(session_id=r.sid)
        assert not r.controller.results.retained('cmd_finish_unknown')
    finally:
        monkeypatch.setattr(r.supervisor, 'terminate_session', terminate)
        terminate(r.sid, grace_s=1)
        r.controller._release_queue_writer(r.sid, after_spawn=True)


def test_unconfirmed_capture_setup_cleanup_keeps_native_writer_closed(queue_runtime, monkeypatch):
    from fleet_core.locking import LockBusy
    from tools.session.runner_capture import RunnerCapture
    from tools.supervisor.queue_evidence import writer_lock, load_identity
    r = queue_runtime
    identity = load_identity(r.cfg, r.sid)
    terminate = r.supervisor.terminate_session
    monkeypatch.setattr(r.supervisor, 'terminate_session', lambda *_, **__: 'liveness_unknown')
    monkeypatch.setattr(RunnerCapture, 'begin_turn', lambda *_, **__:
        (_ for _ in ()).throw(RuntimeError('fixture capture setup failed')))
    try:
        with pytest.raises(RuntimeError, match='fixture capture setup failed'):
            r.controller.send(r.sid, 'unconfirmed child', 'cmd_setup_unknown', require_queue=True)
        with pytest.raises(LockBusy):
            writer_lock(r.cfg, identity).acquire(timeout=0)
        assert r.controller.send(r.sid, 'second child', 'cmd_setup_second',
            require_queue=True) == 'session_busy'
    finally:
        terminate(r.sid, grace_s=1)
        r.controller._release_queue_writer(r.sid, after_spawn=True)
    with writer_lock(r.cfg, identity):
        pass


def test_metadata_keeps_only_opaque_queue_binding_fields():
    from session_schema import validate_event
    event = {'schema_version': 1, 'event_id': 'event_queue', 'stream_id': 'stream_queue',
        'machine_id': 'node_1', 'session_id': 'runner_queue', 'attempt_id': 'att_1',
        'process_group_id': 'grp_1', 'sequence': 1, 'emitted_at': '2026-12-01T01:02:03Z',
        'kind': 'session_metadata', 'capture_quality': 'structured', 'payload': {
            'queued_followup_v1': True, 'native_identity_state': 'verified',
            'provider_account_id': 'pa_'+'a'*32, 'workspace_registration_identity': 'b'*64,
            'native_binding_revision': 'c'*64, 'native_session_id': 'PRIVATE', 'cwd': '/private'}}
    clean = validate_event(event)['payload']
    assert clean['queued_followup_v1'] is True and clean['native_binding_revision'] == 'c'*64
    assert 'native_session_id' not in clean and 'cwd' not in clean
    for change in ({'queued_followup_v1': 'yes'}, {'native_binding_revision': 'PRIVATE'}):
        with pytest.raises(ValueError):
            validate_event({**event, 'payload': {**event['payload'], **change}})


def test_client_release_recursively_contains_queue_node_dependency_closure():
    from fleet_core.client_release import iter_client_files
    files = iter_client_files(Path(__file__).resolve().parents[1])
    assert {'fleet_core/prompt_queue_node.py', 'fleet_core/continuation_result.py',
        'tools/supervisor/queue_evidence.py', 'tools/providers/agy_worker.py',
        'session_schema.py'} <= set(files)
