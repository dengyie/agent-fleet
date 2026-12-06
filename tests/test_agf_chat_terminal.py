"""Real POSIX line discipline and bounded single-reader terminal behavior."""
import os
import subprocess
import sys
from pathlib import Path
import time

import pytest

from tools.agf_chat_terminal import ChatTerminal
from tools.provider_accounts_cli import AccountCliError


@pytest.mark.skipif(os.name == 'nt', reason='POSIX real PTY')
@pytest.mark.parametrize(('typed', 'expected'), [
    ('你好'.encode() + b'\x7f\n', ['你']),
    ('你好'.encode() + b'\b\b\x7f' + '世界\n'.encode(), ['世界']),
    ('第一行\n'.encode() + b'\x7f' + '第二行\n'.encode(), ['第一行', '第二行']),
    ('旧中文'.encode() + b'\x15' + '新\n'.encode(), ['新']),
    ('你好'.encode() + b'\x1b[D\n', ['你好']),
])
def test_real_pty_edits_visible_chinese_and_preserves_line_boundaries(typed, expected):
    import json
    import pty
    import select
    master, slave = pty.openpty()
    script = '''
import json
from tools.agf_chat_terminal import ChatTerminal
with ChatTerminal() as terminal:
    print('READY', flush=True)
    values = []
    while len(values) < COUNT:
        value = terminal.poll(.1)
        if value is not None:
            values.append(value)
    print('VALUES=' + json.dumps(values, ensure_ascii=False), flush=True)
'''.replace('COUNT', str(len(expected)))
    process = subprocess.Popen([sys.executable, '-c', script], stdin=slave, stdout=slave, stderr=slave,
        cwd=Path(__file__).resolve().parents[1])
    output = bytearray()

    def until(marker):
        deadline = time.monotonic() + 5
        while marker not in output and time.monotonic() < deadline:
            if select.select([master], [], [], .1)[0]:
                output.extend(os.read(master, 8192))
        assert marker in output, output.decode(errors='replace')

    try:
        until(b'READY')
        os.write(master, typed)
        until(('VALUES=' + json.dumps(expected, ensure_ascii=False)).encode())
        process.wait(3)
        assert process.returncode == 0
        assert b'^?' not in output and b'^H' not in output
        if expected == ['你']:
            assert '你好\b \b\b \b\r\n'.encode() in output
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(3)
        os.close(master)
        os.close(slave)


def test_windows_surrogate_pairs_are_one_character_and_backspace_is_whole():
    import io
    from types import SimpleNamespace
    from collections import deque
    chars = deque(['\ud83d', '\ude00', '\b'] + ['\ud83d', '\ude00'] * 2000 + ['\r'])
    output = io.TextIOWrapper(io.BytesIO(), encoding='utf-8', errors='strict')
    terminal = ChatTerminal(stdout=output)
    terminal._windows_input = SimpleNamespace(read=lambda: chars.popleft() if chars else None)
    assert terminal._windows(2) == '😀' * 2000


def test_windows_invalid_surrogate_is_rejected_without_poisoning_next_line():
    import io
    from types import SimpleNamespace
    from collections import deque
    chars = deque(['\ud83d', '\r', '', '中', 'à', '\r'])
    terminal = ChatTerminal(stdout=io.StringIO())
    terminal._windows_input = SimpleNamespace(read=lambda: chars.popleft() if chars else None)
    with pytest.raises(AccountCliError, match='chat_input_invalid'):
        terminal._windows(1)
    assert terminal._windows(1) == '中à'


def test_interrupt_reset_removes_all_partial_input():
    import io
    from types import SimpleNamespace
    from collections import deque
    chars = deque(['旧', '\ud83d', '\x03', '新', '\r'])
    terminal = ChatTerminal(stdout=io.StringIO())
    terminal._windows_input = SimpleNamespace(read=lambda: chars.popleft() if chars else None)
    terminal.buffer.extend('旧'.encode())
    with pytest.raises(KeyboardInterrupt):
        terminal._windows(1)
    terminal.reset_input()
    assert not terminal.buffer
    assert terminal._windows(1) == '新'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX real PTY')
def test_tty_split_utf8_invalid_line_limit_and_interrupt_recovery():
    import io
    import pty
    master, slave = pty.openpty()
    output = io.StringIO()
    try:
        with os.fdopen(os.dup(slave), encoding='utf-8') as source, ChatTerminal(source, output) as terminal:
            for piece in ['你'.encode()[:2], '你'.encode()[2:], '好'.encode()[:1]]:
                os.write(master, piece)
                assert terminal.poll(.5) is None
            os.write(master, b'\x7f' + '吗\n'.encode())
            assert terminal.poll(.5) == '你吗'
            assert output.getvalue() == '你吗\n'
            os.write(master, b'\xff\n' + '下一行\n'.encode())
            with pytest.raises(AccountCliError, match='chat_input_invalid'):
                terminal.poll(.5)
            assert terminal.poll(.5) == '下一行'
            for _ in range(80):
                os.write(master, b'x' * 128)
                assert terminal.poll(.5) is None
                assert len(terminal.buffer) <= 8192
            os.write(master, b'\x7f\n' + '保留\n'.encode())
            with pytest.raises(AccountCliError, match='chat_input_too_long'):
                terminal.poll(.5)
            assert terminal.poll(.5) == '保留'
            os.write(master, b'old\nqueued\n')
            assert terminal.poll(.5) == 'old'
            terminal.reset_input()
            os.write(master, '新\n'.encode())
            assert terminal.poll(.5) == '新'
            os.write(master, b'\x04')
            with pytest.raises(EOFError):
                terminal.poll(.5)
    finally:
        os.close(master)
        os.close(slave)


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
        # A real terminal drains echo while sending a paste. Writing all 6 KiB
        # synchronously deadlocks Darwin's small PTY input/output buffers.
        os.set_blocking(master, False)
        pending = ('中' * 2000 + '\n').encode()
        while b'LENGTH=' not in output and process.poll() is None and time.monotonic() < deadline:
            readable, writable, _ = select.select([master], [master] if pending else [], [], .1)
            if readable:
                output.extend(os.read(master, 8192))
            if writable:
                pending = pending[os.write(master, pending):]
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
