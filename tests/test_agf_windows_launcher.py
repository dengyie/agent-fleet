"""Real Windows ConPTY -> launcher -> encrypted spool -> ACK transport.

No Hub import, network, provider CLI, login, installed Fleet state, or external
model. All children execute an inert Python script under pytest's temp root.
"""
from __future__ import annotations

import copy
import ctypes
import io
import json
import os
import sys
import threading
import time
from contextlib import contextmanager

import pytest

from tools.interactive.capture import open_capture
from tools.interactive.launcher import LaunchRequest, launch
from tools.interactive.windows_terminal import WindowsTerminalSession
from tools.runner_config import RunnerConfig
from tools.session.runner_capture import RunnerCapture, replay_pending, session_prefix
from tools.supervisor.supervisor import Supervisor

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='real Windows ConPTY/Job launcher integration')


@pytest.fixture
def tmp_path(tmp_path_factory):
    # This suite tests Unicode paths, not an OS-wide long-path policy. Native
    # transcript project slugs repeat cwd, so keep the temp basename short on
    # Windows hosts where Win32's 260-character path limit is still enabled.
    return tmp_path_factory.mktemp('agf')


# This script cannot import any provider, network client or repository code.
# Its transcript imitates only the documented native JSONL envelope.
_SCRIPT = r'''
import json, os, re, signal, subprocess, sys, time
from pathlib import Path
sys.stdout.reconfigure(encoding='utf-8')
if '--fixture-child' in sys.argv:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    Path('descendant.ready').write_text('ready', encoding='utf-8')
    time.sleep(60)
    raise SystemExit(0)
assert not any(key.startswith('AGENT_FLEET_') for key in os.environ)
mode, code = sys.argv[1], int(sys.argv[2])
if '--session-id' in sys.argv:
    token = sys.argv[sys.argv.index('--session-id') + 1]
    root = Path(os.environ['CLAUDE_CONFIG_DIR'])
    project = re.sub(r'[^a-zA-Z0-9]', '-', str(Path.cwd().resolve()))
    transcript = root / 'projects' / project / (token + '.jsonl')
    transcript.parent.mkdir(parents=True, exist_ok=True)
    row = {'type': 'assistant', 'sessionId': token, 'cwd': str(Path.cwd()),
           'version': 'inert-python-fixture',
           'message': {'id': 'fixture-message', 'model': 'fixture-model',
                       'content': [{'type': 'text', 'text': '原生中文回答'}]}}
    transcript.write_text(json.dumps(row, ensure_ascii=False) + '\n', encoding='utf-8')
print('终端中文输出', flush=True)
print('CWD=' + Path.cwd().name, flush=True)
print('TTY=' + str(os.isatty(0)), flush=True)
if mode == 'interrupt':
    signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
    child = subprocess.Popen([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--fixture-child'])
    deadline = time.monotonic() + 8
    while not Path('descendant.ready').exists():
        if child.poll() is not None or time.monotonic() > deadline:
            raise SystemExit(91)
        time.sleep(.01)
    Path('descendant.pid').write_text(str(child.pid), encoding='utf-8')
    print('READY', flush=True)
    time.sleep(60)
raise SystemExit(code)
'''


class AckStub:
    """Records a committed batch before optionally dropping its HTTP response."""

    def __init__(self, *, lose_responses=False):
        self.lose_responses = lose_responses
        self.events = {}
        self.deliveries = []
        self._lock = threading.Lock()

    def __call__(self, cfg, path, events):
        assert cfg.hub == 'https://fixture.invalid'
        assert path == '/api/runner-session-events'
        with self._lock:
            batch = copy.deepcopy(events)
            self.deliveries.append(batch)
            for event in batch:
                key = event['session_id'], event['sequence']
                if key in self.events:
                    assert self.events[key] == event, 'replay changed original durable frame'
                else:
                    self.events[key] = event
            if self.lose_responses:
                raise OSError('fixture response lost after commit')
            return 200, {'accepted_through': max(event['sequence'] for event in batch)}

    def rows(self, session_id):
        with self._lock:
            return [copy.deepcopy(event) for (sid, _), event in sorted(self.events.items()) if sid == session_id]


def setup(tmp_path, monkeypatch, *, family='codex', mode='exit', code=0):
    project = tmp_path / '项目 中文 空格'
    project.mkdir()
    home = tmp_path / '隔离 用户'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setenv('AGENT_FLEET_SUPERVISOR_CREDENTIAL', 'fixture-never-inherit')
    script = project / '终端 fixture.py'
    script.write_text(_SCRIPT, encoding='utf-8')
    config = RunnerConfig(hub='https://fixture.invalid', machine='windows-fixture',
        credential='fixture-runner-only', runner_id='windows-fixture',
        projects={'fixture': project}, agents={family: {
            'interactive_command': [sys.executable, '-X', 'utf8', str(script), mode, str(code)],
            'environment': {'CLAUDE_CONFIG_DIR': str(home / '中文 Claude 配置')},
        }}, cache_dir=tmp_path / '隔离 缓存', supervisor_enabled=True,
        supervisor_manifest_dir=tmp_path / '隔离 manifests')
    request = LaunchRequest(family, (), project, 'fixture', 'managed', None, tmp_path / 'unused.yaml')
    terminal = WindowsTerminalSession(stdin=io.BytesIO(), stdout=io.BytesIO())
    supervisor = Supervisor(config.supervisor_manifest_dir, config.machine)
    captures = []
    return config, request, terminal, supervisor, captures


def factory(cfg, request, transport, captures):
    def create(sid, gid):
        capture = open_capture(request, cfg=cfg, session_id=sid,
            process_group_id=gid, terminal_kind='conpty', send=transport)
        captures.append(capture)
        return capture
    return create


@contextmanager
def watchdog(terminal):
    """Kill only this owned Job if a regression would hang a CI worker."""
    expired = threading.Event()
    def terminate_owned():
        expired.set()
        try:
            terminal.terminate()
        except Exception:  # noqa: BLE001 - Emergency cleanup is checked by expired below.
            return
    timer = threading.Timer(15, terminate_owned)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        terminal.close()
    assert not expired.is_set(), ('fixture exceeded its 15-second owned-process budget: '
                                  + terminal.stdout.getvalue().decode('utf-8')[-4000:])


def reopen_capture(cfg, receipt, transport):
    record = cfg.cache_dir / 'conversations' / (receipt.session_id + '.json')
    task = json.loads(record.read_text(encoding='utf-8'))
    return RunnerCapture(cfg, task, transport, replay=True)


def assert_closed(rows, code):
    assert sum(row['kind'] == 'session_start' for row in rows) == 1
    exits = [row for row in rows if row['kind'] == 'process_exit']
    closes = [row for row in rows if row['kind'] == 'session_close']
    assert len(exits) == len(closes) == 1
    assert exits[0]['payload']['exit_code'] == closes[0]['payload']['exit_code'] == code
    assert rows[0]['payload']['terminal_kind'] == 'conpty'
    assert {row['sequence'] for row in rows} == set(range(1, len(rows) + 1))


def test_windows_launcher_native_chinese_path_output_and_real_spool(tmp_path, monkeypatch):
    cfg, request, terminal, supervisor, captures = setup(tmp_path, monkeypatch, family='claude_code')
    transport = AckStub()
    with watchdog(terminal):
        receipt = launch(request, cfg=cfg, terminal=terminal, supervisor=supervisor,
            capture=factory(cfg, request, transport, captures))
    assert receipt.exit_code == receipt.agent_exit_code == 0, terminal.stdout.getvalue().decode('utf-8')[-4000:]
    assert receipt.capture == 'native_bound'
    assert terminal.cleanup_verified and terminal.child.poll() == 0
    assert receipt.session_id.startswith(session_prefix(cfg.machine) + 'cli_')
    output = terminal.stdout.getvalue().decode('utf-8')
    assert '终端中文输出' in output and 'CWD=项目 中文 空格' in output and 'TTY=True' in output
    rows = transport.rows(receipt.session_id)
    assert_closed(rows, 0)
    assert any(row['kind'] == 'assistant_message' and row['payload']['text'] == '原生中文回答' for row in rows)
    assert any(row['kind'] == 'source_record' and '终端中文输出' in row['payload']['text'] for row in rows)
    assert not any(row['kind'] == 'assistant_message' and '终端中文输出' in row['payload']['text'] for row in rows)
    manifest = supervisor.get(receipt.session_id)
    assert manifest.state == 'terminated' and manifest.reason == 'completed'
    assert manifest.capability_manifest['native_identity_state'] == 'verified'
    recovered = reopen_capture(cfg, receipt, transport)
    try:
        assert recovered.fully_acked()
        assert recovered.bridge.spool.status()['last_sequence'] == len(rows)
    finally:
        recovered.bridge.close()


def test_windows_launcher_preserves_native_nonzero_exit(tmp_path, monkeypatch):
    cfg, request, terminal, supervisor, captures = setup(tmp_path, monkeypatch, code=23)
    transport = AckStub()
    with watchdog(terminal):
        receipt = launch(request, cfg=cfg, terminal=terminal, supervisor=supervisor,
            capture=factory(cfg, request, transport, captures))
    assert receipt.exit_code == receipt.agent_exit_code == terminal.child.poll() == 23
    assert terminal.cleanup_verified
    assert_closed(transport.rows(receipt.session_id), 23)
    assert supervisor.get(receipt.session_id).state == 'terminated'


@pytest.mark.parametrize('code', [0, 23], ids=['success', 'nonzero'])
def test_windows_launcher_lost_response_recovers_exact_durable_frames(tmp_path, monkeypatch, code):
    cfg, request, terminal, supervisor, captures = setup(tmp_path, monkeypatch, code=code)
    transport = AckStub(lose_responses=True)
    with watchdog(terminal):
        receipt = launch(request, cfg=cfg, terminal=terminal, supervisor=supervisor,
            capture=factory(cfg, request, transport, captures))
    assert receipt.capture == 'pending_upload' and receipt.reason == 'capture_pending'
    assert receipt.agent_exit_code == code
    assert receipt.exit_code == (code or 74)
    assert captures[0].pending and terminal.cleanup_verified
    original = transport.rows(receipt.session_id)
    assert_closed(original, code)
    retained = reopen_capture(cfg, receipt, transport)
    try:
        status = retained.bridge.spool.status()
        assert status['ack_sequence'] == 0 and status['last_sequence'] == len(original)
    finally:
        retained.bridge.close()
    first_delivery_count = len(transport.deliveries)
    transport.lose_responses = False
    replay_pending(cfg, transport)
    assert len(transport.deliveries) > first_delivery_count
    assert transport.rows(receipt.session_id) == original
    recovered = reopen_capture(cfg, receipt, transport)
    try:
        assert recovered.fully_acked()
        assert recovered.bridge.spool.status()['last_sequence'] == len(original)
    finally:
        recovered.bridge.close()
    # A second recovery pass is an ACK-only no-op, including lifecycle frames.
    second_delivery_count = len(transport.deliveries)
    replay_pending(cfg, transport)
    assert len(transport.deliveries) == second_delivery_count


def _pid_alive(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258
    finally:
        kernel.CloseHandle(handle)


def test_windows_launcher_ctrl_c_closes_capture_and_reaps_ignoring_descendant(tmp_path, monkeypatch):
    cfg, request, terminal, supervisor, captures = setup(tmp_path, monkeypatch, mode='interrupt')
    transport = AckStub()
    errors, descendants = [], []
    def interrupt_after_ready():
        try:
            pidfile = request.cwd / 'descendant.pid'
            deadline = time.monotonic() + 10
            while not pidfile.exists():
                if time.monotonic() > deadline:
                    raise AssertionError('fixture did not become ready')
                time.sleep(.01)
            # A Windows writer can expose the directory entry before closing
            # its file; retry only this fixture's short PID write.
            while True:
                try:
                    pid = int(pidfile.read_text(encoding='utf-8'))
                    break
                except (OSError, ValueError):
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(.01)
            assert _pid_alive(pid)
            descendants.append(pid)
            terminal.interrupt()
        except Exception as exc:  # noqa: BLE001 - Propagate worker failures to the test thread.
            errors.append(exc)
    sender = threading.Thread(target=interrupt_after_ready, daemon=True)
    with watchdog(terminal):
        try:
            receipt = launch(request, cfg=cfg, terminal=terminal, supervisor=supervisor,
                capture=factory(cfg, request, transport, captures), on_started=lambda _: sender.start())
        finally:
            if sender.ident is not None:
                sender.join(11)
    assert not sender.is_alive() and not errors, repr(errors)
    assert receipt.exit_code == receipt.agent_exit_code == 42
    assert terminal.cleanup_verified and descendants
    assert all(not _pid_alive(pid) for pid in descendants)
    assert_closed(transport.rows(receipt.session_id), 42)
    assert supervisor.get(receipt.session_id).state == 'terminated'
    assert not captures[0].pending
