"""Win32 boundary fault tests everywhere; real ConPTY tests only on Windows.

Every native child is the Python fixture below, never a provider CLI.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.interactive import windows_terminal as wt
from tools.interactive.terminal import TerminalError


class FakeWin32:
    def __init__(self, fail=None):
        self.fail = fail
        self.allocated = []
        self.closed = []
        self.calls = []
        self.alive = True
        self.rc = 0
        self.error = 5
        self.output = bytearray()
        self.input = bytearray()
        self.short_write = 7
        self.console_modes = {}
        self.cp = 936
        self.output_cp = 936
        self.read_sizes = []

    def last_error(self): return self.error
    def stream_handle(self, stream): return getattr(stream, 'win_handle', None)
    def cancel_thread_io(self, worker): pass

    def pipe(self):
        number = len(self.allocated) // 2 + 1
        if self.fail == f'pipe{number}': raise TerminalError('terminal_pipe_failed')
        handles = (10 + len(self.allocated), 11 + len(self.allocated))
        self.allocated.extend(handles)
        return handles

    def close_handle(self, handle):
        if handle is not None:
            assert handle not in self.closed, f'double close {handle}'
            self.closed.append(handle)

    def CreatePseudoConsole(self, size, read, write, flags, result):
        self.calls.append(('conpty', size.X, size.Y))
        if self.fail == 'conpty': return -1
        result._obj.value = 90
        return 0

    def ClosePseudoConsole(self, handle):
        self.calls.append(('close_conpty', handle))

    def InitializeProcThreadAttributeList(self, attrs, count, flags, size):
        if attrs is None:
            size._obj.value = 128
            return False
        self.calls.append(('init_attrs',))
        return self.fail != 'attrs'

    def UpdateProcThreadAttribute(self, attrs, flags, kind, value, size, *_):
        assert value == 90  # HPCON value, NOT address of a temporary HANDLE.
        self.calls.append(('update_attrs',))
        return self.fail != 'update'

    def DeleteProcThreadAttributeList(self, attrs): self.calls.append(('delete_attrs',))

    def CreateProcessW(self, app, command, _sa, _ta, inherit, flags, env, cwd, startup, result):
        self.calls.append(('create', app, command.value, inherit, flags))
        std = startup._obj.StartupInfo
        assert std.dwFlags & 0x100  # Redirected hosts must not bypass ConPTY.
        assert not std.hStdInput and not std.hStdOutput and not std.hStdError
        if self.fail == 'create': return False
        self.allocated.extend((100, 101))
        pi = result._obj
        pi.hProcess, pi.hThread, pi.dwProcessId = 100, 101, 4321
        return True

    def WaitForSingleObject(self, handle, timeout): return 258 if self.alive else 0

    def GetExitCodeProcess(self, handle, result):
        result._obj.value = self.rc
        return True

    def TerminateProcess(self, handle, code):
        self.calls.append(('terminate_process',))
        self.alive = False
        return True

    def PeekNamedPipe(self, handle, _buf, _size, _read, available, _left):
        if self.fail == 'peek': return False
        available._obj.value = len(self.output)
        return True

    def ReadFile(self, handle, buf, size, read, _overlap):
        self.read_sizes.append(size)
        data = bytes(self.output[:size])
        del self.output[:size]
        ctypes.memmove(buf, data, len(data))
        read._obj.value = len(data)
        return True

    def WriteFile(self, handle, buf, size, written, _overlap):
        if self.fail == 'write': return False
        count = min(self.short_write, size)
        self.input.extend(ctypes.string_at(buf, count))
        written._obj.value = count
        return True

    def ResizePseudoConsole(self, handle, size):
        self.calls.append(('resize', size.X, size.Y))
        return -1 if self.fail == 'resize' else 0

    def GetConsoleMode(self, handle, mode):
        if handle not in self.console_modes: return False
        mode._obj.value = self.console_modes[handle]
        return True

    def SetConsoleMode(self, handle, mode):
        self.console_modes[handle] = mode
        return True

    def GetConsoleCP(self): return self.cp
    def GetConsoleOutputCP(self): return self.output_cp
    def SetConsoleCP(self, cp): self.cp = cp; return True
    def SetConsoleOutputCP(self, cp): self.output_cp = cp; return True
    def SetConsoleCtrlHandler(self, handler, ignore):
        assert handler is None and ignore is False
        self.calls.append(('enable_control_events',))
        return self.fail != 'control_events'


class FakeJob:
    def __init__(self, api): self.api = api; self.closed = False

    def start(self, handle):
        self.api.calls.append(('assign_and_resume', handle))
        if self.api.fail == 'job_start': raise OSError('fixture private error')

    def terminate(self):
        self.api.calls.append(('terminate_job',))
        self.api.alive = False
        return True

    def close(self):
        assert not self.closed
        self.closed = True
        self.api.alive = False
        self.api.calls.append(('close_job',))
        if self.api.fail == 'job_close': raise OSError('cannot prove empty')


def fake_session(api=None, **kwargs):
    api = api or FakeWin32()
    def factory(*, kill_on_close):
        assert kill_on_close is True
        return FakeJob(api)
    return wt.WindowsTerminalSession(api=api, job_factory=factory,
        stdin=kwargs.pop('stdin', io.BytesIO()), stdout=kwargs.pop('stdout', io.BytesIO()), **kwargs), api


def wait_for(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate(): return
        time.sleep(.01)
    assert predicate(), 'timed out waiting for fixture'


def test_create_is_shell_free_suspended_unicode_and_resumed_only_in_job():
    terminal, api = fake_session()
    argv = ['C:\\Python space\\python.exe', '', '中 文', 'quoted"tail\\']
    try:
        terminal.spawn(argv, 'C:\\project', {'PATH': 'C:\\Python'}, size=(101, 33))
        call = next(c for c in api.calls if c[0] == 'create')
        assert call[1] == argv[0]
        assert call[2] == subprocess.list2cmdline(argv)
        assert call[3] is False
        assert call[4] & 0x00000004 and call[4] & 0x00000400 and call[4] & 0x00080000
        assert not call[4] & 0x00000200  # NEW_PROCESS_GROUP suppresses Ctrl-C.
        assert api.calls.index(call) < api.calls.index(('assign_and_resume', 100))
        assert api.calls.index(('enable_control_events',)) < api.calls.index(call)
        assert api.calls.count(('assign_and_resume', 100)) == 1
    finally: terminal.close()
    assert terminal.cleanup_verified
    assert terminal.child.poll() == terminal.close() == 0
    assert sorted(api.closed) == sorted(api.allocated)
    assert api.calls.index(('close_conpty', 90)) < api.calls.index(('close_job',))


@pytest.mark.parametrize('failure', ['pipe1', 'pipe2', 'conpty', 'attrs', 'update', 'control_events', 'create', 'job_start'])
def test_each_failed_allocation_releases_all_owned_handles_once(failure):
    terminal, api = fake_session(FakeWin32(failure))
    with pytest.raises(TerminalError): terminal.spawn(['python.exe'], 'C:\\tmp', {})
    assert sorted(api.closed) == sorted(api.allocated)
    assert api.calls.count(('close_job',)) == 1
    assert api.calls.count(('delete_attrs',)) == int(failure in ('update', 'control_events', 'create', 'job_start'))
    assert api.calls.count(('close_conpty', 90)) == int(failure not in ('pipe1', 'pipe2', 'conpty'))
    if failure == 'job_start': assert ('terminate_process',) in api.calls


def test_unavailable_conpty_api_refuses_before_process_creation(monkeypatch):
    monkeypatch.setattr(wt, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *a, **k: SimpleNamespace(), raising=False)
    with pytest.raises(TerminalError, match='terminal_unsupported'): wt._Win32()


@pytest.mark.parametrize('argv', [['x.cmd'], ['x.BAT'], ['x.exe', '\0secret'], ['x.exe', 'x' * 32767], []])
def test_invalid_argv_never_allocates_native_handles(argv):
    terminal, api = fake_session()
    with pytest.raises(TerminalError, match='invalid_command'): terminal.spawn(argv, 'C:\\tmp', {})
    assert not api.allocated


def test_utf8_partial_writes_and_ctrl_c_preserve_all_bytes():
    data = ('你好 escaped " text\\\n' * 3000).encode()
    terminal, api = fake_session(stdin=io.BytesIO(data))
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    terminal._reader = threading.Thread(target=terminal._read_input_loop)
    terminal._reader.start()
    try:
        wait_for(lambda: len(api.input) == len(data))
        terminal.interrupt()
        wait_for(lambda: api.input.endswith(b'\x03'))
        assert api.input == data + b'\x03'
    finally: terminal.close()


def test_input_backpressure_does_not_drop_a_chunk():
    terminal, _ = fake_session()
    for _ in range(64): terminal._input_queue.put(b'existing')
    accepted = []
    thread = threading.Thread(target=lambda: accepted.append(terminal._queue_input(b'new')))
    thread.start()
    time.sleep(.06)
    assert not accepted
    terminal._input_queue.get_nowait()
    thread.join(1)
    assert accepted == [True]
    values = [terminal._input_queue.get_nowait() for _ in range(64)]
    assert values[-1] == b'new'


def test_output_is_bounded_handles_short_writes_and_reports_capture_failure():
    class ShortOutput(io.BytesIO):
        def write(self, data): return super().write(data[:5])
    terminal, api = fake_session(stdout=ShortOutput(), on_output=lambda _: False)
    api.output.extend(('中文' * 30000).encode())
    expected = bytes(api.output)
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    try:
        while terminal._read_output(): pass
        assert terminal.stdout.getvalue() == expected
        assert max(api.read_sizes) <= wt.MAX_CHUNK
        assert terminal.capture_error == 'capture_failed'
    finally: terminal.close()


def test_broken_pipe_is_eof_but_other_pipe_errors_are_bounded():
    terminal, api = fake_session()
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    try:
        api.fail = 'peek'
        with pytest.raises(TerminalError, match='terminal_read_failed'): terminal._read_output()
        api.error = 109
        assert terminal._read_output() is False
    finally: terminal.close()


def test_restore_modes_codepages_and_signal_handlers_on_pump_failure(monkeypatch):
    source, target = io.BytesIO(), io.BytesIO()
    source.win_handle, target.win_handle = 201, 202
    terminal, api = fake_session(stdin=source, stdout=target)
    api.console_modes = {201: 7, 202: 3}
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    monkeypatch.setattr(terminal, '_read_output', lambda **_: (_ for _ in ()).throw(TerminalError('fixture')))
    try:
        with pytest.raises(TerminalError, match='fixture'): terminal.pump()
        assert api.console_modes == {201: 7, 202: 3}
        assert api.cp == api.output_cp == 936
        assert not terminal._signals
    finally: terminal.close()


def test_pump_reads_host_size_from_console_output(monkeypatch):
    class ConsoleOutput(io.BytesIO):
        def fileno(self): return 1
    terminal, api = fake_session(stdout=ConsoleOutput())
    checked = []
    def get_size(fd):
        checked.append(fd)
        assert fd == 1
        return os.terminal_size((113, 37))
    monkeypatch.setattr(wt.os, 'get_terminal_size', get_size)
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    api.alive = False
    try:
        assert terminal.pump() == 0
        assert checked and ('resize', 113, 37) in api.calls
    finally:
        terminal.close()


def test_pump_restores_existing_python_ignored_sigint_handler(monkeypatch):
    handlers = {wt.signal.SIGINT: wt.signal.SIG_IGN, wt.signal.SIGTERM: wt.signal.SIG_DFL}
    original = dict(handlers)
    monkeypatch.setattr(wt.signal, 'getsignal', handlers.__getitem__)
    monkeypatch.setattr(wt.signal, 'signal', handlers.__setitem__)
    terminal, api = fake_session()
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    api.alive = False
    try:
        assert terminal.pump() == 0
        assert handlers == original
    finally:
        terminal.close()


def test_cleanup_failure_never_claims_job_is_empty():
    terminal, _ = fake_session(FakeWin32('job_close'))
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    with pytest.raises(TerminalError, match='terminal_cleanup_failed'): terminal.close()
    assert not terminal.cleanup_verified
    with pytest.raises(TerminalError, match='terminal_cleanup_failed'): terminal.close()
    assert not terminal.cleanup_verified


def test_failed_console_restore_is_reported_and_does_not_claim_cleanup_verified():
    source = io.BytesIO()
    source.win_handle = 201
    terminal, api = fake_session(stdin=source)
    api.console_modes = {201: 7}
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    terminal._prepare_console()
    original = api.SetConsoleMode
    api.SetConsoleMode = lambda handle, mode: False if mode == 7 else original(handle, mode)
    with pytest.raises(TerminalError, match='terminal_cleanup_failed'): terminal.close()
    assert not terminal.cleanup_verified
    assert sorted(api.closed) == sorted(api.allocated)
    with pytest.raises(TerminalError, match='terminal_cleanup_failed'): terminal.close()
    assert not terminal.cleanup_verified
    assert sorted(api.closed) == sorted(api.allocated)


def test_close_drains_while_old_windows_waits_for_pseudoconsole_output():
    terminal, api = fake_session()
    terminal.spawn(['python.exe'], 'C:\\tmp', {})
    api.output.extend(b'final output' * 10000)
    original = api.ClosePseudoConsole
    def blocking_close(handle):
        wait_for(lambda: not api.output)
        original(handle)
    api.ClosePseudoConsole = blocking_close
    terminal.close()
    assert not api.output and terminal.cleanup_verified
    assert ('close_conpty', 90) in api.calls


def test_environment_is_unicode_sorted_case_insensitive_and_rejects_nul():
    block = wt._environment_block({'Path': 'C:\\中 文', 'path': 'override', 'Z': 'last', 'A': 'first'})
    assert block.startswith('A=first\0PATH=override\0') and block.endswith('\0\0')
    assert block.count('PATH=') == 1
    for bad in ({'X=Y': 'z'}, {'X': 'secret\0x'}, {'': 'x'}, {'X': 3}):
        with pytest.raises(TerminalError, match='invalid_environment'): wt._environment_block(bad)


@pytest.mark.parametrize('size', [(0, 24), (80, 1001), (True, 24), ('80', 24), (80,)])
def test_size_validation_is_strict(size):
    with pytest.raises(TerminalError, match='invalid_terminal_size'): wt._validate_size(size)


native_windows = pytest.mark.skipif(os.name != 'nt', reason='real Windows ConPTY and Job Objects required')
FIXTURE = Path(__file__).parent / 'fixtures' / 'interactive' / 'windows_echo_terminal.py'


@native_windows
@pytest.mark.parametrize('ending', [b'\x04', b'\x03'])
@pytest.mark.parametrize('codepage', ['936', '65001'])
def test_native_chat_console_chinese_and_exit(tmp_path, ending, codepage):
    fixture = Path(__file__).parent / 'fixtures/interactive/chat_console.py'
    terminal = wt.WindowsTerminalSession(stdin=io.BytesIO(), stdout=io.BytesIO())
    terminal.spawn([sys.executable, '-X', 'utf8', str(fixture)], tmp_path,
                   dict(os.environ, PYTHONIOENCODING='utf-8', CHAT_INPUT_CP=codepage), size=(97, 31))
    watchdog = threading.Timer(12, terminal.terminate)
    watchdog.daemon = True
    watchdog.start()
    def pump_until(marker):
        def received():
            terminal._read_output()
            return marker in terminal.stdout.getvalue()
        wait_for(received, timeout=8)
    try:
        pump_until(b'CHAT_READY')
        text = '中文' * 1000
        terminal._input_queue.put((text + '\r').encode('utf-8'), timeout=1)
        pump_until(('DIGEST=' + hashlib.sha256(text.encode()).hexdigest()).encode())
        terminal._input_queue.put(ending, timeout=1)
        pump_until(b'CHAT_EOF' if ending == b'\x04' else b'CHAT_INTERRUPT')
    finally:
        watchdog.cancel()
        terminal.close()
    assert terminal.cleanup_verified


def native_session(tmp_path, mode, *args, stdin=None):
    terminal = wt.WindowsTerminalSession(stdin=stdin if stdin is not None else io.BytesIO(), stdout=io.BytesIO())
    terminal.spawn([sys.executable, '-X', 'utf8', str(FIXTURE), mode, *args], tmp_path,
        dict(os.environ, PYTHONIOENCODING='utf-8'), size=(97, 31))
    # A failed Ctrl-C assertion must not hang the Windows CI worker.
    watchdog = threading.Timer(12, terminal.terminate)
    watchdog.daemon = True
    watchdog.start()
    close = terminal.close
    def close_with_watchdog():
        watchdog.cancel()
        return close()
    terminal.close = close_with_watchdog
    return terminal


@native_windows
def test_native_utf8_long_argv_and_real_console(tmp_path):
    argument = '含空格 "quoted" \\ ' + 'long' * 2000
    terminal = native_session(tmp_path, 'argv', argument)
    try:
        assert terminal.pump() == 0
        output = terminal.stdout.getvalue().decode('utf-8')
        assert '中文原生终端' in output and 'TTY=True' in output
        assert 'ARG_SHA256=' + hashlib.sha256(argument.encode('utf-8')).hexdigest() in output
    finally: terminal.close()
    assert terminal.cleanup_verified


@native_windows
def test_native_input_resize_and_ctrl_c(tmp_path):
    # Reproduce the native ignore flag inherited from redirected SSH hosts.
    # The child must receive Ctrl-C even when its launching process had it set.
    api = wt._Win32()
    assert api.SetConsoleCtrlHandler(None, True)
    try:
        terminal = native_session(tmp_path, 'interrupt', stdin=io.BytesIO('你好\r'.encode()))
    finally:
        assert api.SetConsoleCtrlHandler(None, False)
    terminal.resize((113, 37))
    ready = threading.Event()
    terminal.on_output = lambda data: ready.set() if b'READY' in data else None
    sender = threading.Thread(target=lambda: (ready.wait(5), terminal.interrupt()))
    sender.start()
    try:
        assert terminal.pump() == 42, terminal.stdout.getvalue().decode('utf-8')[-4000:]
        output = terminal.stdout.getvalue().decode('utf-8')
        assert '你好' in output and '113x37' in output
    finally:
        terminal.close()
        sender.join(2)


def native_pid_alive(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle: return False
    try: return kernel.WaitForSingleObject(handle, 0) == 258
    finally: kernel.CloseHandle(handle)


@native_windows
def test_native_cleanup_kills_descendant_after_leader_exit(tmp_path):
    pidfile = tmp_path / 'descendant.pid'
    terminal = native_session(tmp_path, 'descendant', str(pidfile))
    try:
        assert terminal.pump() == 0
        pid = int(pidfile.read_text())
        assert native_pid_alive(pid)
        terminal.close()
        wait_for(lambda: not native_pid_alive(pid))
        assert terminal.cleanup_verified
    finally: terminal.close()


@native_windows
def test_native_owner_death_kills_entire_job(tmp_path):
    pidfile = tmp_path / 'child.pid'
    owner = subprocess.Popen([sys.executable, '-X', 'utf8', str(FIXTURE), 'owner', str(pidfile)],
        cwd=str(Path(__file__).resolve().parents[1]), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        wait_for(pidfile.exists, timeout=8)
        grandchild_file = Path(str(pidfile) + '.grandchild')
        wait_for(grandchild_file.exists, timeout=8)
        pid = int(pidfile.read_text())
        grandchild = int(grandchild_file.read_text())
        assert native_pid_alive(pid) and native_pid_alive(grandchild)
        owner.kill()
        owner.wait(timeout=5)
        wait_for(lambda: not native_pid_alive(pid) and not native_pid_alive(grandchild), timeout=5)
    finally:
        if owner.poll() is None: owner.kill()
        owner.communicate(timeout=5)


@native_windows
def test_native_console_modes_and_codepages_are_restored(tmp_path):
    terminal = native_session(tmp_path, 'restoration')
    try:
        assert terminal.pump() == 0
        assert b'RESTORED' in terminal.stdout.getvalue()
    finally: terminal.close()
