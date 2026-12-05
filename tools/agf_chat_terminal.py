"""One bounded console reader; HTTP workers never touch stdin or terminal mode."""
from __future__ import annotations

import os
import select
import sys
import time
from typing import TextIO

from tools.provider_accounts_cli import AccountCliError


class ChatTerminal:
    def __init__(self, stdin: TextIO | None = None, stdout: TextIO | None = None):
        self.stdin, self.stdout = stdin or sys.stdin, stdout or sys.stdout
        self.buffer = bytearray()
        self.characters: list[str] = []
        self.discarding = False
        self._surrogate: str | None = None
        self._invalid = False
        self._termios = None
        self._windows_input = None

    def __enter__(self):
        if os.name != 'nt' and self.stdin.isatty():
            import termios
            self._termios = termios.tcgetattr(self.stdin.fileno())
            mode = termios.tcgetattr(self.stdin.fileno())
            # Keep ISIG/echo/input translation, remove the OS's 1–4 KiB
            # canonical line cap; our bounded reader validates the whole line.
            mode[3] &= ~termios.ICANON
            mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
            termios.tcsetattr(self.stdin.fileno(), termios.TCSANOW, mode)
        return self

    def __exit__(self, kind, error, trace):
        if self._termios is not None:
            import termios
            termios.tcsetattr(self.stdin.fileno(), termios.TCSANOW, self._termios)
            self._termios = None
        return False

    def reset_input(self) -> None:
        """Discard the line interrupted by Ctrl-C before accepting new text."""
        self.buffer.clear()
        self.characters.clear()
        self.discarding = False
        self._surrogate, self._invalid = None, False
        if self._termios is not None:
            import termios
            termios.tcflush(self.stdin.fileno(), termios.TCIFLUSH)

    def poll(self, timeout: float) -> str | None:
        """None is no line; EOF is explicit. Bound input before decoding it."""
        if os.name == 'nt':
            return self._windows(timeout)
        if b'\n' not in self.buffer:
            if not select.select([self.stdin.fileno()], [], [], timeout)[0]:
                return None
            chunk = os.read(self.stdin.fileno(), 4096)
            if not chunk:
                raise EOFError()
            if b'\x04' in chunk or b'\x1a' in chunk:
                raise EOFError()
            if self._termios is not None and (b'\x7f' in chunk or b'\b' in chunk):
                for byte in chunk:
                    if byte in (8, 127):
                        if self.buffer:
                            while self.buffer and self.buffer[-1] & 0xc0 == 0x80:
                                self.buffer.pop()
                            if self.buffer:
                                self.buffer.pop()
                    else:
                        self.buffer.append(byte)
            else:
                self.buffer.extend(chunk)
        boundary = self.buffer.find(b'\n')
        if boundary < 0:
            if len(self.buffer) > 8192:
                self.buffer.clear()
                self.discarding = True
            return None
        raw = bytes(self.buffer[:boundary])
        del self.buffer[:boundary + 1]
        if self.discarding:
            self.discarding = False
            raise AccountCliError('chat_input_too_long')
        try:
            text = raw.decode('utf-8').rstrip('\r')
        except UnicodeError as exc:
            raise AccountCliError('chat_input_invalid') from exc
        if len(text) > 2000:
            raise AccountCliError('chat_input_too_long')
        return text

    def _windows(self, timeout: float) -> str | None:
        if self._windows_input is None:
            self._windows_input = _WindowsInput()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            char = self._windows_input.read()
            if char is None:
                time.sleep(min(.02, max(0, deadline - time.monotonic())))
                continue
            if not char:
                continue
            if char == '\x03':
                raise KeyboardInterrupt()
            if char in {'\x04', '\x1a'}:
                raise EOFError()
            if char in {'\r', '\n'}:
                value = ''.join(self.characters)
                self.characters.clear()
                print(file=self.stdout, flush=True)
                invalid = self._invalid or self._surrogate is not None
                self._invalid, self._surrogate = False, None
                if self.discarding:
                    self.discarding = False
                    raise AccountCliError('chat_input_too_long')
                if invalid:
                    raise AccountCliError('chat_input_invalid')
                return value
            if char == '\b':
                if self._surrogate is not None:
                    self._surrogate = None
                    continue
                if self.characters:
                    self.characters.pop()
                    print('\b \b', file=self.stdout, end='', flush=True)
                continue
            if ord(char) < 32:
                continue
            if 0xd800 <= ord(char) <= 0xdbff:
                self._invalid |= self._surrogate is not None
                self._surrogate = char
                continue
            if 0xdc00 <= ord(char) <= 0xdfff:
                if self._surrogate is None:
                    self._invalid = True
                    continue
                char = chr(0x10000 + ((ord(self._surrogate) - 0xd800) << 10) + ord(char) - 0xdc00)
                self._surrogate = None
            elif self._surrogate is not None:
                self._invalid, self._surrogate = True, None
            if len(self.characters) >= 2000:
                self.discarding = True
                continue
            self.characters.append(char)
            print(char, file=self.stdout, end='', flush=True)
        return None


class _WindowsInput:
    """Read Unicode console events without CRT narrow/wide input mixing.

    On DBCS consoles, kbhit() can report no input when a Chinese key-up
    precedes Enter. Consume all event kinds with the wide Win32 API instead.
    The console handle is borrowed; repeat counts need one scalar, no queue.
    """

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class Key(ctypes.Structure):
            _fields_ = [('down', wintypes.BOOL), ('repeat', wintypes.WORD),
                ('virtual_key', wintypes.WORD), ('scan', wintypes.WORD),
                ('char', ctypes.c_wchar), ('state', wintypes.DWORD)]

        class Event(ctypes.Union):
            _fields_ = [('key', Key), ('padding', ctypes.c_byte * 16)]

        class Record(ctypes.Structure):
            _fields_ = [('kind', wintypes.WORD), ('event', Event)]

        self._api = ctypes.WinDLL('kernel32', use_last_error=True)
        self._api.GetStdHandle.argtypes = [wintypes.DWORD]
        self._api.GetStdHandle.restype = wintypes.HANDLE
        for name in ('PeekConsoleInputW', 'ReadConsoleInputW'):
            call = getattr(self._api, name)
            call.argtypes = [wintypes.HANDLE, ctypes.POINTER(Record),
                            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
            call.restype = wintypes.BOOL
        self._handle = self._api.GetStdHandle(-10 & 0xffffffff)
        self._record, self._count = Record(), wintypes.DWORD()
        self._ref = ctypes.byref
        self._remaining, self._char = 0, ''

    def read(self) -> str | None:
        if self._remaining:
            self._remaining -= 1
            return self._char
        args = (self._handle, self._ref(self._record), 1, self._ref(self._count))
        if not self._api.PeekConsoleInputW(*args):
            raise AccountCliError('chat_terminal_unavailable')
        if not self._count.value:
            return None
        if not self._api.ReadConsoleInputW(*args) or self._count.value != 1:
            raise AccountCliError('chat_terminal_unavailable')
        key = self._record.event.key
        if self._record.kind != 1 or not key.down or key.char == '\x00':
            return ''
        self._remaining, self._char = max(0, key.repeat - 1), key.char
        return self._char
