"""Real fixture terminal -> spool -> Flask API, with no vendor/model calls."""
import io
import json
import os
import sys
from dataclasses import replace

import pytest

from tests.test_review_node_sync import _cfg, _client
from tools.interactive.capture import open_capture
from tools.interactive.launcher import LaunchRequest, launch
from tools.session.runner_capture import replay_pending, session_prefix
from tools.session.sync import sync_file
from tools.supervisor.supervisor import Supervisor

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='real POSIX launcher integration; ConPTY has native tests')


def setup(tmp_path, monkeypatch, *, family='claude_code', exit_code=0):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('AGENT_FLEET_SUPERVISOR_CREDENTIAL', 'NEVER_PASS_THIS')
    script = tmp_path / 'fixture.py'
    script.write_text('''import json,os,re,sys
from pathlib import Path
assert not any(k.startswith('AGENT_FLEET_') for k in os.environ)
if '--session-id' in sys.argv:
    token = sys.argv[sys.argv.index('--session-id') + 1]
    path = Path.home()/'.claude/projects'/re.sub(r'[^a-zA-Z0-9]', '-', os.getcwd())/(token+'.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {'type':'assistant','sessionId':token,'cwd':os.getcwd(),
           'version':'fixture-v1','message':{'id':'native-msg-1','model':'fixture-model',
           'content':[{'type':'text','text':'原生回答'}]}}
    path.write_text(json.dumps(row)+'\\n', encoding='utf-8')
print('终端输出', flush=True)
sys.exit(''' + str(exit_code) + ')\n', encoding='utf-8')
    cfg = _cfg(tmp_path)
    cfg.projects = {'project': tmp_path}
    cfg.supervisor_enabled = True
    cfg.supervisor_manifest_dir = tmp_path / 'manifests'
    cfg.agents = {family: {'interactive_command': [sys.executable, str(script)]}}
    from tools.interactive.posix_terminal import PosixTerminalSession
    terminal = PosixTerminalSession(stdin=io.BytesIO(), stdout=io.BytesIO())
    request = LaunchRequest(family, (), tmp_path, 'project', 'managed', None, tmp_path / 'unused')
    return cfg, request, terminal, Supervisor(cfg.supervisor_manifest_dir, cfg.machine)


def sender(client, *, lose=False):
    def send(cfg, path, events):
        response = client.post(path, json=events, headers={'X-Runner-Credential': 'pxed:secret'})
        assert response.status_code == 200, response.get_json()
        if lose:
            raise OSError('fixture: response lost after committed upload')
        return response.status_code, response.get_json()
    return send


def factory(cfg, request, send):
    return lambda sid, gid: open_capture(request, cfg=cfg, session_id=sid,
        process_group_id=gid, terminal_kind='pty', send=send)


def events(client, sid):
    response = client.get('/api/sessions/' + sid + '/events?limit=500&include_source=1')
    assert response.status_code == 200
    return response.get_json()['events']


def test_native_binding_upload_and_archive_sync_share_one_session(tmp_path, monkeypatch):
    cfg, req, term, supervisor = setup(tmp_path, monkeypatch)
    client = _client(tmp_path)
    send = sender(client)
    started = []
    receipt = launch(req, cfg=cfg, terminal=term, supervisor=supervisor,
                     capture=factory(cfg, req, send), on_started=started.append)
    assert receipt.exit_code == 0 and receipt.capture == 'native_bound'
    assert receipt.session_id.startswith(session_prefix(cfg.machine) + 'cli_')
    assert len(started) == 1 and started[0].exit_code is None
    assert '终端输出' in term.stdout.getvalue().decode()
    original = events(client, receipt.session_id)
    assert len([e for e in original if e['kind'] == 'session_start']) == 1
    assert any(e['kind'] == 'assistant_message' and e['payload']['text'] == '原生回答' for e in original)
    assert not any(e['kind'] == 'assistant_message' and '终端' in e['payload']['text'] for e in original)
    assert any(e['kind'] == 'source_record' and '终端输出' in e['payload']['text'] for e in original)
    assert supervisor.get(receipt.session_id).capability_manifest['native_identity_state'] == 'verified'
    record = cfg.cache_dir / 'conversations' / (receipt.session_id + '.json')
    path = json.loads(record.read_text())['native_binding']['native_file_path']
    assert sync_file(cfg, req.family, path, send) == 0
    assert events(client, receipt.session_id) == original
    assert len(list((cfg.cache_dir / 'conversations').glob('runner_*.json'))) == 1


def test_response_loss_replays_original_sequences_without_duplicate_events(tmp_path, monkeypatch):
    cfg, req, term, supervisor = setup(tmp_path, monkeypatch, family='codex')
    client = _client(tmp_path)
    receipt = launch(req, cfg=cfg, terminal=term, supervisor=supervisor,
                     capture=factory(cfg, req, sender(client, lose=True)))
    assert receipt.exit_code == 74 and receipt.reason == 'capture_pending'
    original = events(client, receipt.session_id)
    replay_pending(cfg, sender(client))
    assert events(client, receipt.session_id) == original
    assert supervisor.append_user_turn(receipt.session_id, 'no implicit adoption') == 'native_session_unbound'


def test_capture_admission_failure_prevents_process_spawn(tmp_path, monkeypatch):
    cfg, req, term, supervisor = setup(tmp_path, monkeypatch)
    def fail(*args):
        raise OSError('fixture disk unavailable')
    with pytest.raises(OSError):
        launch(req, cfg=cfg, terminal=term, supervisor=supervisor, capture=fail)
    assert term.child is None


def test_nonzero_agent_status_survives_upload_failure(tmp_path, monkeypatch):
    cfg, req, term, supervisor = setup(tmp_path, monkeypatch, family='codex', exit_code=23)
    receipt = launch(req, cfg=cfg, terminal=term, supervisor=supervisor,
        capture=factory(cfg, req, lambda *args: (503, {})))
    assert receipt.exit_code == 23 and receipt.reason == 'capture_pending'


def test_local_only_creates_no_manifests_spool_or_native_binding(tmp_path, monkeypatch):
    cfg, req, term, _ = setup(tmp_path, monkeypatch, family='codex')
    req = replace(req, mode='local-only')
    receipt = launch(req, cfg=cfg, terminal=term, supervisor=None, capture=None)
    assert receipt.exit_code == 0 and receipt.session_id is None
    assert not (cfg.cache_dir / 'conversations').exists()


def test_unregistered_project_and_unsafe_resume_fail_without_spawn(tmp_path, monkeypatch):
    cfg, req, term, supervisor = setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='project_mismatch'):
        launch(replace(req, cwd=tmp_path.parent), cfg=cfg, terminal=term,
               supervisor=supervisor, capture=lambda *args: None)
    with pytest.raises(ValueError, match='native_session_unbound'):
        launch(replace(req, session_id='runner_cli_any'), cfg=cfg, terminal=term,
               supervisor=supervisor, capture=lambda *args: None)
    assert term.child is None


def test_split_unicode_and_secret_are_redacted_before_terminal_persistence(tmp_path, monkeypatch):
    cfg, req, _, _ = setup(tmp_path, monkeypatch)
    client = _client(tmp_path)
    sid = session_prefix(cfg.machine) + 'cli_' + 'a' * 32
    cap = open_capture(req, cfg=cfg, session_id=sid, process_group_id='group_fixture',
                       terminal_kind='pty', send=sender(client))
    try:
        raw = ('中文 Authorization: Bearer ' + 'secretvalue' * 8 + '\n').encode()
        for byte in raw:
            assert cap.emit_terminal(bytes([byte]))
        cap.finish(0)
        serialized = json.dumps(events(client, sid), ensure_ascii=False)
        assert '中文' in serialized and '�' not in serialized
        assert 'secretvalue' not in serialized
    finally:
        cap.close()


@pytest.mark.parametrize('split,closed', [(False, True), (True, True), (True, False)])
@pytest.mark.parametrize('header_padding', [0, 20000])
def test_multiline_private_key_never_enters_spool(tmp_path, monkeypatch, split, closed, header_padding):
    cfg, req, _, _ = setup(tmp_path, monkeypatch)
    client = _client(tmp_path)
    sid = session_prefix(cfg.machine) + 'cli_' + 'b' * 32
    cap = open_capture(req, cfg=cfg, session_id=sid, process_group_id='group_fixture',
                       terminal_kind='pty', send=sender(client))
    try:
        raw = ('-----BEGIN PRIVATE KEY-----' + ' ' * header_padding + '\n'
               + 'privatefixturesentinel\n' + 'privatefixturesentinel' * 1000 + '\n'
               + ('-----END PRIVATE KEY-----\n' if closed else '')).encode()
        for chunk in ([bytes([v]) for v in raw] if split else [raw]):
            cap.emit_terminal(chunk)
        cap.finish(0)
        assert 'privatefixturesentinel' not in json.dumps(events(client, sid))
    finally:
        cap.close()


def test_invalid_private_identity_cwd_is_bounded(tmp_path):
    from tools.interactive.native_identity import verify_identity
    identity = {'family': 'claude_code', 'cwd': 'invalid\0cwd',
                'native_file_path': str(tmp_path / 'fixture.jsonl'), 'resume_token': 'fixture'}
    assert verify_identity(identity, family='claude_code', cwd=tmp_path) is None


def bound_capture(tmp_path, monkeypatch):
    from tools.interactive.native_identity import new_identity
    cfg, req, _, _ = setup(tmp_path, monkeypatch)
    client = _client(tmp_path)
    sid = session_prefix(cfg.machine) + 'cli_' + 'c' * 32
    cap = open_capture(req, cfg=cfg, session_id=sid, process_group_id='group_fixture',
                       terminal_kind='pty', send=sender(client))
    from tools.supervisor.model import ManagedSessionManifest
    manifest = ManagedSessionManifest(session_id=sid, machine_id=cfg.machine,
        agent=req.family, process_group_id='group_fixture',
        attempt_id=sid[len(session_prefix(cfg.machine)):],
        capability_manifest={'launch_origin': 'agf'})
    cfg.supervisor_manifest_dir.mkdir(exist_ok=True)
    (cfg.supervisor_manifest_dir / (sid + '.json')).write_text(manifest.to_json(), encoding='utf-8')
    identity, _ = new_identity(req.family, req.cwd, {'HOME': str(tmp_path / 'home')})
    cap.prepare_native(identity)
    from pathlib import Path
    native = Path(identity['native_file_path'])
    native.parent.mkdir(parents=True, exist_ok=True)
    row = {'type': 'assistant', 'sessionId': identity['resume_token'], 'cwd': str(req.cwd),
           'message': {'content': [{'type': 'text', 'text': '唯一正文'},
                {'type': 'tool_use', 'id': 'tool_1', 'name': 'read', 'input': {'path': 'fixture'}}]}}
    native.write_text(json.dumps(row) + '\n', encoding='utf-8')
    return cfg, req, cap, client, native


def test_native_checkpoint_failure_replays_same_public_events_and_contiguous_ack(tmp_path, monkeypatch):
    from tools.session import interactive_binding as binding
    cfg, req, cap, client, native = bound_capture(tmp_path, monkeypatch)
    save = binding.atomic_private_json
    def fail_checkpoint(path, data):
        if str(path).endswith('.cursor'):
            raise OSError('fixture rename failed')
        return save(path, data)
    monkeypatch.setattr(binding, 'atomic_private_json', fail_checkpoint)
    with pytest.raises(OSError):
        binding.sync_bound_capture(cap.capture)
    cap.capture.flush()
    original = events(client, cap.capture.session_id)
    cap.close()
    monkeypatch.setattr(binding, 'atomic_private_json', save)
    assert sync_file(cfg, req.family, native, sender(client)) == 1
    after = events(client, cap.capture.session_id)
    for kind in ('assistant_message', 'tool_call', 'source_record'):
        assert [e for e in after if e['kind'] == kind] == [e for e in original if e['kind'] == kind]


def test_native_bound_web_turns_use_one_message_source_with_late_archive_replay(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from tools.supervisor import continuation_capture
    cfg, req, cap, client, native = bound_capture(tmp_path, monkeypatch)
    sid = cap.capture.session_id
    record = cap.capture.record
    identity = json.loads(record.read_text())['native_binding']
    cap.finish(0, resumable=True)
    cap.close()
    send = sender(client)
    monkeypatch.setattr(continuation_capture, 'post', send)
    manifest = SimpleNamespace(state='terminated', reason='completed', process_group_id='group_fixture',
        capability_manifest={'launch_origin': 'agf'})
    turns = []
    class FixtureSupervisor:
        def get(self, _sid): return manifest
        def continuation_ready(self, _sid): return True
        def append_user_turn(self, _sid, text):
            turns.append(text)
            manifest.state = 'running'
            return 'appended'
        def wait_session(self, _sid, timeout_s, on_line):
            user = {'type': 'user', 'sessionId': identity['resume_token'], 'cwd': str(req.cwd),
                    'message': {'role': 'user', 'content': turns[-1]}}
            answer = {'type': 'assistant', 'sessionId': identity['resume_token'], 'cwd': str(req.cwd),
                      'message': {'content': [{'type': 'text', 'text': 'same legitimate answer'},
                          {'type': 'tool_use', 'id': 'tool_' + str(len(turns)), 'name': 'read', 'input': {}}]}}
            with native.open('a', encoding='utf-8') as stream:
                for row in (user, answer):
                    line = json.dumps(row)
                    stream.write(line + '\n')
                    on_line(line)
            manifest.state = 'terminated'
            return SimpleNamespace(exit_code=0, aborted=False)
        def terminate_session(self, *_a, **_kw): pytest.fail('capture must not kill healthy fixture')
    controller = continuation_capture.ContinuationCapture(cfg, FixtureSupervisor())
    for _ in range(2):
        assert controller.send(sid, 'same legitimate user', command_id='cmd_' + str(len(turns))) == 'appended'
        deadline = time.monotonic() + 5
        while controller.active and time.monotonic() < deadline:
            time.sleep(.01)
        assert not controller.active
        sync_file(cfg, req.family, native, send)
    before = events(client, sid)
    assert [e['payload']['text'] for e in before if e['kind'] in {'assistant_message', 'user_message'}] == [
        '唯一正文', 'same legitimate user', 'same legitimate answer', 'same legitimate user', 'same legitimate answer']
    assert len([e for e in before if e['kind'] == 'tool_call']) == 3
    replay_pending(cfg, send)
    sync_file(cfg, req.family, native, send)
    assert events(client, sid) == before


def test_oversized_native_row_never_imports_json_suffix_after_checkpoint_restart(tmp_path, monkeypatch):
    from tools.session.interactive_binding import sync_bound_capture
    from tools.session.sync import MAX_LINE_BYTES
    cfg, req, cap, client, native = bound_capture(tmp_path, monkeypatch)
    sid = cap.capture.session_id
    with native.open('ab') as stream:
        stream.write(b'x' * (MAX_LINE_BYTES + 1))
        stream.write(json.dumps({'kind': 'assistant_message', 'payload': {'text': 'invalid row suffix'}}).encode() + b'\n')
        stream.write(json.dumps({'kind': 'assistant_message', 'payload': {'text': 'valid next row'}}).encode() + b'\n')
    sync_bound_capture(cap.capture)
    cap.capture.flush()
    cap.close()
    # Restart at the durable offset, which may be a bounded discard position.
    sync_file(cfg, req.family, native, sender(client))
    messages = [e['payload']['text'] for e in events(client, sid) if e['kind'] == 'assistant_message']
    assert messages == ['唯一正文', 'valid next row']


@pytest.mark.parametrize('failure', ['native', 'close_append'])
def test_close_intent_recovers_after_source_or_event_failure(tmp_path, monkeypatch, failure):
    from tools.session import interactive_binding as binding
    cfg, _, cap, client, _ = bound_capture(tmp_path, monkeypatch)
    sid = cap.capture.session_id
    if failure == 'native':
        with monkeypatch.context() as patch:
            patch.setattr(binding, 'sync_bound_capture', lambda *_: (_ for _ in ()).throw(OSError('fixture read failed')))
            cap.finish(0)
        assert any(e['kind'] == 'session_close' for e in events(client, sid))
    else:
        ingest = cap.bridge.ingest_one
        def fail_close(row, **kwargs):
            if isinstance(row, dict) and row.get('kind') == 'session_close':
                raise OSError('fixture disk failed')
            return ingest(row, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(cap.bridge, 'ingest_one', fail_close)
            cap.finish(0)
        assert not any(e['kind'] == 'session_close' for e in events(client, sid))
    assert cap.failed
    cap.close()
    replay_pending(cfg, sender(client))
    rows = events(client, sid)
    assert sum(e['kind'] == 'process_exit' for e in rows) == 1
    assert sum(e['kind'] == 'session_close' for e in rows) == 1
    assert json.loads(cap.capture.record.read_text())['closed'] is True


def test_oversized_native_line_does_not_strand_following_history(tmp_path, monkeypatch):
    from tools.session import sync
    from tools.session.interactive_binding import sync_bound_capture
    _, _, cap, client, native = bound_capture(tmp_path, monkeypatch)
    try:
        # Same production skip policy at a smaller fixture limit; first prove
        # a >1MiB record is accepted using the real 16MiB production limit.
        with native.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'ignored': 'x' * ((1 << 20) + 1)}) + '\n')
        assert sync_bound_capture(cap.capture) == 2
        monkeypatch.setattr(sync, 'MAX_LINE_BYTES', 1024)
        with native.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'ignored': 'y' * 2048}) + '\n')
            stream.write(json.dumps({'kind': 'assistant_message', 'payload': {'text': 'after overflow'}}) + '\n')
        assert sync_bound_capture(cap.capture) == 1
        cap.capture.flush()
        assert any(e['kind'] == 'assistant_message' and e['payload']['text'] == 'after overflow'
                   for e in events(client, cap.capture.session_id))
    finally:
        cap.close()
