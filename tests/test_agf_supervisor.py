"""Interactive ownership exercises only fixture processes, never Agent CLIs."""
import io
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tools.supervisor.supervisor import Supervisor
from tools.supervisor.group_ops import GroupError


def terminal():
    if os.name == 'nt':
        pytest.skip('POSIX ownership fixture; ConPTY has its own real-platform suite')
    from tools.interactive.posix_terminal import PosixTerminalSession
    return PosixTerminalSession(stdin=io.BytesIO(), stdout=io.BytesIO())


def launch(sv, tmp_path, *, sid='runner_cli_fixture', command=None, term=None):
    term = term or terminal()
    manifest = sv.launch_interactive(agent='codex',
        command=command or [sys.executable, '-c', 'import time; time.sleep(30)'],
        cwd=str(tmp_path), env_allowlist={'PATH': os.environ.get('PATH', '')},
        session_id=sid, terminal=term)
    return manifest, term


def test_duplicate_request_owns_one_child_and_conflicting_request_refused(tmp_path):
    sv = Supervisor(tmp_path / 'manifests', 'fixture')
    m, term = launch(sv, tmp_path)
    other = terminal()
    try:
        again, _ = launch(sv, tmp_path, term=other)
        assert again.process_group_id == m.process_group_id
        assert other.child is None
        with pytest.raises((ValueError, GroupError), match='session_id_conflict'):
            launch(sv, tmp_path, command=[sys.executable, '-c', 'print(1)'], term=other)
        assert sv.append_user_turn(m.session_id, 'must not enter stdin') == 'session_busy'
    finally:
        term.close()


def test_recovered_instance_controls_only_verified_owner(tmp_path):
    sv = Supervisor(tmp_path / 'manifests', 'fixture')
    m, term = launch(sv, tmp_path)
    try:
        recovered = Supervisor(tmp_path / 'manifests', 'fixture')
        recovered.recover()
        assert recovered.interactive_state(m.session_id) == 'active'
        assert recovered.terminate_session(m.session_id, .1) in {'terminated', 'terminated_forced'}
        term.close()
        assert sv.complete_interactive(m.session_id, 0) != 'completed'
        assert sv.get(m.session_id).reason != 'completed'
    finally:
        term.close()


def test_stale_completion_manifest_cannot_overwrite_other_controller_fence(tmp_path):
    from tools.supervisor.model import ManagedSessionManifest
    first = Supervisor(tmp_path / 'manifests', 'fixture')
    manifest, term = launch(first, tmp_path)
    stale = ManagedSessionManifest.from_json(manifest.to_json())
    try:
        other = Supervisor(tmp_path / 'manifests', 'fixture')
        other.recover()
        assert other.terminate_session(manifest.session_id, .1) in {'terminated', 'terminated_forced'}
        stale.state, stale.reason = 'terminated', 'completed'
        first._persist(stale)
        assert stale.reason in {'terminated', 'terminated_forced'}
        assert first._read_disk_manifest(manifest.session_id).reason == stale.reason
    finally:
        term.close()


def test_persistence_failure_reaps_started_process(tmp_path, monkeypatch):
    sv = Supervisor(tmp_path / 'manifests', 'fixture')
    term = terminal()
    monkeypatch.setattr(sv, '_write_owner', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('private fixture')))
    with pytest.raises((GroupError, OSError)):
        launch(sv, tmp_path, term=term)
    assert term.child is None or term.child.poll() is not None


def test_reservation_callback_failure_does_not_spawn(tmp_path):
    sv = Supervisor(tmp_path / 'manifests', 'fixture')
    term = terminal()
    seen = []
    def fail_capture(manifest):
        seen.append(manifest.session_id)
        assert sv._read_disk_manifest(manifest.session_id).state == 'launching'
        raise OSError('fixture spool unavailable')
    with pytest.raises(OSError, match='fixture spool unavailable'):
        sv.launch_interactive(agent='codex', command=[sys.executable, '-c', 'print(1)'],
            cwd=str(tmp_path), env_allowlist={}, session_id='runner_cli_reservation',
            terminal=term, on_reserved=fail_capture)
    assert seen == ['runner_cli_reservation']
    assert term.child is None
    assert sv._read_disk_manifest(seen[0]).reason == 'control_failed'


def test_concurrent_launches_reserve_one_owned_child(tmp_path):
    supervisors = [Supervisor(tmp_path / 'manifests', 'fixture') for _ in range(2)]
    terms = [terminal(), terminal()]
    barrier = Barrier(2)
    def submit(index):
        barrier.wait(timeout=5)
        return launch(supervisors[index], tmp_path, term=terms[index])[0]
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            manifests = list(workers.map(submit, range(2)))
        assert manifests[0].process_group_id == manifests[1].process_group_id
        assert sum(term.child is not None for term in terms) == 1
        assert len(list((tmp_path / 'manifests' / 'owners').glob('*.launch.json'))) == 1
    finally:
        for term in terms:
            term.close()


def test_windows_supervisor_borrows_terminal_job_until_terminal_closes():
    from tools.supervisor.group_ops import WindowsGroupOps
    from tools.supervisor.handles import _Bound
    from types import SimpleNamespace
    class FixtureJob:
        active = 1
        terminated = released = closed = 0
        def active_processes(self): return self.active
        def terminate(self):
            self.terminated += 1
            self.active = 0
            return True
        def release(self): self.released += 1
        def close(self): self.closed += 1
    ops = WindowsGroupOps()
    job = FixtureJob()
    proc = SimpleNamespace(pid=4242, _handle=777, stdout=None, poll=lambda: 0, wait=lambda timeout=None: 0)
    handle = _Bound(proc=proc, _job=job, _job_terminal_owned=True)
    assert ops.group_reap(handle, timeout=.1)
    ops.close(handle)
    assert handle._job_reaped
    assert job.terminated == 1
    assert job.released == 0 and job.closed == 0
    assert handle._job is job


def test_custom_wrapper_identity_never_advertises_native_resume():
    from tools.supervisor.native_resume import interactive_resume_recipe
    assert not interactive_resume_recipe('codex', [sys.executable, 'fixture.py'])
    assert not interactive_resume_recipe('codex', ['/opt/wrapper', 'codex'])
    assert interactive_resume_recipe('codex', ['codex', '--no-alt-screen'])
    assert not interactive_resume_recipe('claude_code', ['node', '/tmp/unknown.js'])


def test_unbound_closed_session_never_probes_cli_or_resumes(tmp_path, monkeypatch):
    sv = Supervisor(tmp_path / 'manifests', 'fixture')
    m, term = launch(sv, tmp_path)
    term.terminate()
    term.close()
    assert sv.complete_interactive(m.session_id, 0) == 'completed'
    monkeypatch.setattr('tools.session.probe.probe_agent', lambda *a, **kw: pytest.fail('real Agent probe forbidden'))
    assert sv.append_user_turn(m.session_id, 'hello') == 'native_session_unbound'
    assert sv.get(m.session_id).capability_manifest['native_identity_state'] == 'pending'


@pytest.mark.parametrize('sid', ['../escape', 's\nvalue', 's.json', '/tmp/path'])
def test_invalid_identity_refused_before_spawn(tmp_path, sid):
    sv = Supervisor(tmp_path / 'manifests', 'fixture')
    term = terminal()
    with pytest.raises(ValueError):
        launch(sv, tmp_path, sid=sid, term=term)
    assert term.child is None


def test_real_python_wrapper_keeps_verified_identity_but_resume_disabled(tmp_path):
    import json
    from tools.interactive.native_identity import new_identity
    identity, options = new_identity('claude_code', tmp_path, {'HOME': str(tmp_path)})
    native = __import__('pathlib').Path(identity['native_file_path'])
    native.parent.mkdir(parents=True, exist_ok=True)
    native.write_text(json.dumps({'sessionId': identity['resume_token'], 'cwd': str(tmp_path)}) + '\n')
    script = tmp_path / 'fixture.py'
    script.write_text('import time; time.sleep(.1)\n', encoding='utf-8')
    term = terminal()
    supervisor = Supervisor(tmp_path / 'manifests', 'fixture')
    try:
        manifest = supervisor.launch_interactive(agent='claude_code',
            command=[sys.executable, str(script), *options], cwd=str(tmp_path),
            env_allowlist={}, terminal=term)
        code = term.pump()
        term.close()
        assert supervisor.complete_interactive(manifest.session_id, code, identity) == 'completed'
        assert manifest.capability_manifest['native_identity_state'] == 'verified'
        assert manifest.capability_manifest['resume'] is False
        assert not supervisor.continuation_ready(manifest.session_id)
        restored = Supervisor(tmp_path / 'manifests', 'fixture')
        restored.recover()
        assert not restored.continuation_ready(manifest.session_id)
        assert restored.append_user_turn(manifest.session_id, 'never invoke python as claude') == 'native_session_unbound'
    finally:
        term.close()


@pytest.mark.parametrize('family,argv,expected', [
    ('claude_code', ['/opt/claude', '--session-id', 'native-id', '--model', 'fixture'], True),
    ('claude_code', ['/opt/claude', 'wrapper-subcommand', '--session-id', 'native-id'], False),
    ('claude_code', ['/usr/bin/node', '/opt/node_modules/@anthropic-ai/claude-code/cli.js', '--session-id', 'native-id'], True),
    ('claude_code', ['/usr/bin/node', '/opt/custom-wrapper.js', '--session-id', 'native-id'], False),
    ('pi', ['C:\\node.exe', 'C:\\npm\\node_modules\\@mariozechner\\pi-coding-agent\\dist\\cli.js', '--session', 'exact.jsonl'], True),
    ('pi', ['pi', '--session', 'exact.jsonl', '--thinking', 'high'], True),
    ('codex', ['codex', '--full-auto'], False),
])
def test_interactive_recipe_only_accepts_reconstructible_native_options(family, argv, expected):
    from tools.supervisor.native_resume import interactive_resume_recipe
    assert interactive_resume_recipe(family, argv) is expected
