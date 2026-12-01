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
            '--account-owner', owner], 'model_config': None}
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
    account['generation'] += 1
    assert queue.prove_binding(cfg, task, manifest, identity)['native_binding_revision'] != frozen['native_binding_revision']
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
def queue_runtime(tmp_path, monkeypatch):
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
    adapter.bind_account(accounts.root, account, owner)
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
    wire = r.trace.read_bytes()
    invoked = subprocess.run([identity['exe_path'], *identity['resume_options'],
        '--resume-session', identity['resume_token'], '--instruction=must never reach vendor',
        '--account-generation', str(generation + 1)], cwd=identity['cwd'],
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
