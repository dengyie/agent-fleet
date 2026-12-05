"""Real POSIX line discipline and bounded single-reader terminal behavior."""
import os
import subprocess
import sys
from pathlib import Path
import time

import pytest

from tools.agf_chat_terminal import ChatTerminal
from tools.provider_accounts_cli import AccountCliError


def test_windows_surrogate_pairs_are_one_character_and_backspace_is_whole(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace
    from collections import deque
    chars = deque(['\ud83d', '\ude00', '\b'] + ['\ud83d', '\ude00'] * 2000 + ['\r'])
    monkeypatch.setitem(sys.modules, 'msvcrt', SimpleNamespace(kbhit=lambda: bool(chars), getwch=chars.popleft))
    output = io.TextIOWrapper(io.BytesIO(), encoding='utf-8', errors='strict')
    terminal = ChatTerminal(stdout=output)
    assert terminal._windows(2) == '😀' * 2000


def test_windows_invalid_surrogate_is_rejected_without_poisoning_next_line(monkeypatch):
    import io
    from types import SimpleNamespace
    from collections import deque
    chars = deque(['\ud83d', '\r', '中', '\r'])
    monkeypatch.setitem(sys.modules, 'msvcrt', SimpleNamespace(kbhit=lambda: bool(chars), getwch=chars.popleft))
    terminal = ChatTerminal(stdout=io.StringIO())
    with pytest.raises(AccountCliError, match='chat_input_invalid'):
        terminal._windows(1)
    assert terminal._windows(1) == '中'


def test_interrupt_reset_removes_all_partial_input(monkeypatch):
    import io
    from types import SimpleNamespace
    from collections import deque
    chars = deque(['旧', '\ud83d', '\x03', '新', '\r'])
    monkeypatch.setitem(sys.modules, 'msvcrt', SimpleNamespace(kbhit=lambda: bool(chars), getwch=chars.popleft))
    terminal = ChatTerminal(stdout=io.StringIO())
    terminal.buffer.extend('旧'.encode())
    with pytest.raises(KeyboardInterrupt):
        terminal._windows(1)
    terminal.reset_input()
    assert not terminal.buffer
    assert terminal._windows(1) == '新'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX pipe reader')
def test_paste_lines_and_oversized_line_never_submit_truncated_text():
    reader, writer = os.pipe()
    try:
        with os.fdopen(reader) as source:
            terminal = ChatTerminal(stdin=source)
            os.write(writer, '中文\n第二行\n'.encode())
            assert terminal.poll(.1) == '中文'
            assert terminal.poll(.1) == '第二行'
            os.write(writer, b'x' * 2100 + b'\n')
            with pytest.raises(AccountCliError, match='chat_input_too_long'):
                terminal.poll(.1)
            os.close(writer)
            writer = None
            with pytest.raises(EOFError):
                terminal.poll(.1)
    finally:
        if writer is not None:
            os.close(writer)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX real PTY')
def test_real_pty_preserves_two_thousand_chinese_characters_and_restores_mode():
    import pty
    import select
    import termios
    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    script = '''
import sys
from tools.agf_chat_terminal import ChatTerminal
with ChatTerminal() as terminal:
    print('READY', flush=True)
    while True:
        value = terminal.poll(.1)
        if value is not None:
            print('LENGTH=' + str(len(value)), flush=True)
            break
'''
    process = subprocess.Popen([sys.executable, '-c', script], stdin=slave, stdout=slave, stderr=slave,
        cwd=Path(__file__).resolve().parents[1])
    output = bytearray()
    try:
        deadline = time.monotonic() + 8
        while b'READY' not in output and process.poll() is None and time.monotonic() < deadline:
            if select.select([master], [], [], .1)[0]:
                output.extend(os.read(master, 8192))
        assert b'READY' in output, output.decode(errors='replace')
        os.write(master, ('中' * 2000 + '\n').encode())
        while b'LENGTH=' not in output and process.poll() is None and time.monotonic() < deadline:
            if select.select([master], [], [], .1)[0]:
                output.extend(os.read(master, 8192))
        assert b'LENGTH=2000' in output, output[-500:].decode(errors='replace')
        process.wait(3)
        assert process.returncode == 0
        after = termios.tcgetattr(slave)
        # Darwin sets its transient "retype pending input" flag when switching
        # line discipline; canonical/echo/signal and all control bytes restore.
        after[3] &= ~getattr(termios, 'PENDIN', 0)
        before[3] &= ~getattr(termios, 'PENDIN', 0)
        assert after == before
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(3)
        os.close(master)
        os.close(slave)
