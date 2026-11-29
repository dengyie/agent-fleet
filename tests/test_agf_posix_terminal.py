"""Real PTY fixtures; no provider executable or model is used."""
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='POSIX PTY')
if os.name != 'nt':
    from tools.interactive.posix_terminal import PosixTerminalSession, MAX_CHUNK


class PipeInput:
    def __init__(self, fd): self.fd = fd
    def fileno(self): return self.fd
    def isatty(self): return False


def launch(tmp_path, program, *, stdin=None, output=None):
    terminal = PosixTerminalSession(stdin=stdin if stdin is not None else io.BytesIO(),
        stdout=output if output is not None else io.BytesIO())
    terminal.spawn([sys.executable, '-c', program], tmp_path,
        {'PATH': os.environ['PATH'], 'PYTHONIOENCODING': 'utf-8'}, size=(97, 31))
    return terminal


def test_fixture_has_real_controlling_terminal(tmp_path):
    terminal = launch(tmp_path, "import os; f=os.open('/dev/tty',os.O_RDWR); print('中文 tty',os.isatty(0),os.tcgetpgrp(0)==os.getpgrp(),flush=True); os.close(f)")
    try:
        assert terminal.pump() == 0
        assert '中文 tty True True' in terminal.stdout.getvalue().decode()
    finally: terminal.close()


def test_missing_executable_and_invalid_size_reap_setup_resources(tmp_path):
    from tools.interactive.terminal import TerminalError
    for command, size in [(['/no/such/agf-fixture'], (80, 24)), ([sys.executable], (0, 24))]:
        terminal = PosixTerminalSession(stdin=io.BytesIO(), stdout=io.BytesIO())
        with pytest.raises(TerminalError):
            terminal.spawn(command, tmp_path, {}, size=size)
        assert terminal.master is None
        assert terminal.child is None or terminal.child.poll() is not None
        assert terminal.cleanup_verified


def test_input_forwarding_resize_and_utf8(tmp_path):
    reader, writer = os.pipe()
    terminal = launch(tmp_path, "import os; print(input(),flush=True); print(os.get_terminal_size(0),flush=True)", stdin=PipeInput(reader))
    try:
        terminal.resize((113, 37))
        os.write(writer, '你好 世界\n'.encode())
        os.close(writer)
        assert terminal.pump() == 0
        assert '你好 世界' in terminal.stdout.getvalue().decode()
        assert 'columns=113, lines=37' in terminal.stdout.getvalue().decode()
    finally:
        terminal.close()
        os.close(reader)


def test_ctrl_c_byte_reaches_only_owned_foreground_group(tmp_path):
    reader, writer = os.pipe()
    ready = threading.Event()
    terminal = launch(tmp_path, "import signal,time; signal.signal(signal.SIGINT,lambda *_:exit(42)); print('ready',flush=True); time.sleep(10)", stdin=PipeInput(reader))
    terminal.on_output = lambda data: ready.set() if b'ready' in data else None
    sender = threading.Thread(target=lambda: (ready.wait(3), os.write(writer,b'\x03')))
    sender.start()
    try:
        assert terminal.pump() == 42
    finally:
        terminal.close(); sender.join(3); os.close(reader); os.close(writer)


def test_output_callback_failure_is_reported_and_terminal_restored(tmp_path):
    terminal = launch(tmp_path, "print('ready',flush=True)")
    def fail(data): raise OSError('private path should not escape')
    terminal.on_output = fail
    try:
        assert terminal.pump() == 0
        assert terminal.capture_error == 'capture_failed'
    finally: terminal.close()


def test_close_reaps_descendants_even_when_leader_exited(tmp_path):
    from fleet_core.process.process_group import posix_group_alive, posix_group_only_zombies
    terminal = launch(tmp_path, "import os,time,signal; signal.signal(signal.SIGHUP,signal.SIG_IGN); p=os.fork(); time.sleep(20) if p==0 else None")
    pid = terminal.child.pid
    try:
        # Child inherits PTY. Parent's exit cannot leave an unbounded drain.
        assert terminal.pump() == 0
        terminal.close()
        assert not posix_group_alive(pid) or posix_group_only_zombies(pid)
    finally: terminal.close()


def test_write_all_handles_short_writes(tmp_path):
    class ShortOutput:
        def __init__(self): self.value = bytearray()
        def write(self, data): self.value.extend(data[:7]); return min(7,len(data))
        def flush(self): pass
    output = ShortOutput()
    terminal = launch(tmp_path, "print('a'*200000,flush=True)", output=output)
    chunks = []
    terminal.on_output = chunks.append
    try:
        assert terminal.pump() == 0
        assert output.value.count(b'a') == 200000
        assert all(len(c) <= MAX_CHUNK for c in chunks)
    finally: terminal.close()


def test_terminal_settings_restored_after_pump_failure(tmp_path, monkeypatch):
    import pty, termios
    reader, writer = pty.openpty()
    original = termios.tcgetattr(writer)
    stream = os.fdopen(os.dup(writer), 'rb', buffering=0)
    terminal = launch(tmp_path, 'import time; time.sleep(20)', stdin=stream)
    import tools.interactive.posix_terminal as module
    monkeypatch.setattr(module.select, 'select', lambda *a: (_ for _ in ()).throw(RuntimeError('fixture')))
    try:
        with pytest.raises(RuntimeError): terminal.pump()
        restored = termios.tcgetattr(writer)
        # Darwin sets PENDIN when canonical input is re-enabled; it is a
        # transient kernel retype marker, not a changed terminal setting.
        restored[3] &= ~getattr(termios, 'PENDIN', 0)
        original[3] &= ~getattr(termios, 'PENDIN', 0)
        assert restored == original
    finally:
        terminal.close(); stream.close(); os.close(reader); os.close(writer)
