"""Shell-free POSIX controlling terminal, bounded IO and owned group cleanup."""
from __future__ import annotations

import errno
import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import tty
from pathlib import Path

from fleet_core.process.local_process import popen as popen_local
from fleet_core.process.process_group import posix_group_alive, posix_group_only_zombies
from .terminal import TerminalError

MAX_CHUNK = 16 << 10


class PosixTerminalSession:
    kind = 'pty'

    def __init__(self, *, stdin=None, stdout=None, isatty=None, on_output=None):
        self.stdin = stdin if stdin is not None else sys.stdin.buffer
        self.stdout = stdout if stdout is not None else sys.stdout.buffer
        self._isatty = isatty or (lambda stream: bool(getattr(stream, 'isatty', lambda: False)()))
        self.on_output = on_output
        self.master = None
        self.child = None
        self._old_termios = None
        self._signals = {}
        self._closed = False
        self._last_status = None
        self.capture_error = None
        self.cleanup_verified = False

    def spawn(self, argv, cwd, env, *, size=(80, 24)):
        if not argv or not all(isinstance(v, str) and v and '\0' not in v for v in argv):
            raise TerminalError('invalid_command')
        if self.child is not None or self._closed:
            raise TerminalError('terminal_already_started')
        master = slave = read_fd = write_fd = None
        try:
            master, slave = pty.openpty()
            self.master = master
            self._set_winsize(slave, size)
            read_fd, write_fd = os.pipe()
            helper = str(Path(__file__).with_name('posix_child.py'))
            self.child = popen_local([sys.executable, '-I', helper, str(write_fd), *argv], cwd=str(cwd),
                env=dict(env), stdin=slave, stdout=slave, stderr=slave,
                start_new_session=True, close_fds=True, pass_fds=(write_fd,), shell=False)
            os.close(slave)
            slave = None
            os.close(write_fd)
            write_fd = None
            ready, _, _ = select.select([read_fd], [], [], 3)
            if not ready or os.read(read_fd, 64):
                raise TerminalError('terminal_spawn_failed')
            os.set_blocking(master, False)
            return self
        except TerminalError as exc:
            try:
                self.close()
            except Exception:
                pass
            raise exc
        except (OSError, ValueError):
            try:
                self.close()
            except Exception:
                pass
            raise TerminalError('terminal_spawn_failed') from None
        finally:
            if slave is not None: os.close(slave)
            if read_fd is not None: os.close(read_fd)
            if write_fd is not None: os.close(write_fd)

    @staticmethod
    def _set_winsize(fd, size):
        if (len(size) != 2 or any(type(v) is not int or not 1 <= v <= 1000 for v in size)):
            raise TerminalError('invalid_terminal_size')
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', size[1], size[0], 0, 0))

    def _prepare_parent_terminal(self):
        if threading.current_thread() is not threading.main_thread():
            if self._isatty(self.stdin): raise TerminalError('terminal_foreground_required')
            return
        try:
            if self._isatty(self.stdin):
                self._old_termios = termios.tcgetattr(self.stdin.fileno())
                tty.setraw(self.stdin.fileno())
            for sig, handler in ((signal.SIGWINCH, self._on_winch),
                                 (signal.SIGINT, lambda *_: self.interrupt()),
                                 (signal.SIGTERM, lambda *_: self.terminate()),
                                 (signal.SIGHUP, lambda *_: self.terminate())):
                self._signals[sig] = signal.getsignal(sig)
                signal.signal(sig, handler)
        except (OSError, ValueError):
            self._restore_parent_terminal()
            raise TerminalError('terminal_setup_failed') from None

    def _restore_parent_terminal(self):
        failed = False
        try:
            if self._old_termios is not None:
                try: termios.tcsetattr(self.stdin.fileno(), termios.TCSANOW, self._old_termios)
                except (OSError, ValueError): failed = True
                else: self._old_termios = None
        finally:
            for sig, handler in self._signals.items(): signal.signal(sig, handler)
            self._signals.clear()
        if failed:
            raise TerminalError('terminal_restore_failed')

    def _on_winch(self, *_):
        try:
            size = os.get_terminal_size(self.stdin.fileno())
            self.resize((size.columns, size.lines))
        except (OSError, ValueError, TerminalError): pass

    def _write_output(self, data):
        if callable(self.on_output):
            try:
                if self.on_output(data) is False: self.capture_error = 'capture_failed'
            except Exception:
                self.capture_error = 'capture_failed'
        remaining = memoryview(data)
        while remaining:
            try:
                count = self.stdout.write(remaining)
                if count is None: count = len(remaining)
                if count <= 0: raise OSError('closed output')
                remaining = remaining[count:]
            except (BrokenPipeError, OSError):
                raise TerminalError('terminal_write_failed') from None
        self.stdout.flush()

    def _read_output(self):
        try: data = os.read(self.master, MAX_CHUNK)
        except BlockingIOError: return False
        except OSError as exc:
            if exc.errno == errno.EIO: return False
            raise TerminalError('terminal_read_failed') from None
        if data: self._write_output(data)
        return bool(data)

    def pump(self):
        if self.child is None or self.master is None:
            raise TerminalError('terminal_not_started')
        try:
            self._prepare_parent_terminal()
            try: input_fd = self.stdin.fileno()
            except (AttributeError, OSError, ValueError): input_fd = None
            pending = b''
            exited_at = None
            while True:
                status = self.child.poll()
                if status is not None:
                    exited_at = exited_at or time.monotonic()
                    # Bounded post-exit drain: a descendant may retain the PTY.
                    if time.monotonic() - exited_at > .25:
                        self._last_status = status
                        return status
                readers = [self.master]
                if input_fd is not None and not pending: readers.append(input_fd)
                readable, writable, _ = select.select(readers, [self.master] if pending else [], [], .05)
                if self.master in readable:
                    if not self._read_output() and status is not None:
                        self._last_status = status
                        return status
                if input_fd is not None and input_fd in readable:
                    pending = os.read(input_fd, MAX_CHUNK)
                    if not pending:
                        input_fd = None
                        pending = b'\x04'  # canonical terminal EOF, delivered once
                if self.master in writable:
                    try: pending = pending[os.write(self.master, pending):]
                    except BlockingIOError: pass
                    except OSError:
                        if self.child.poll() is None: raise TerminalError('terminal_write_failed') from None
                        pending = b''
        finally:
            self._restore_parent_terminal()

    def resize(self, size):
        if self.master is None: raise TerminalError('terminal_not_started')
        self._set_winsize(self.master, size)

    def _signal(self, sig):
        if self.child is not None:
            try: os.killpg(self.child.pid, sig)
            except (ProcessLookupError, PermissionError): pass

    def interrupt(self): self._signal(signal.SIGINT)
    def terminate(self): self._signal(signal.SIGTERM)

    def _group_alive(self):
        return posix_group_alive(self.child.pid) and not posix_group_only_zombies(self.child.pid)

    def close(self):
        if self._closed: return self._last_status if self._last_status is not None else 0
        try:
            if self.child is not None:
                # Even a naturally exited leader may leave children behind.
                if self._group_alive(): self.terminate()
                try: status = self.child.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    self._signal(signal.SIGKILL)
                    status = self.child.wait(timeout=2)
                if self._last_status is None: self._last_status = status
                if self._group_alive(): self._signal(signal.SIGKILL)
                until = time.monotonic() + 1
                while self._group_alive() and time.monotonic() < until:
                    time.sleep(.02)
                if self._group_alive(): raise TerminalError('terminal_cleanup_failed')
        finally:
            try:
                self._restore_parent_terminal()
            finally:
                if self.master is not None:
                    os.close(self.master)
                    self.master = None
        self._closed = True
        self.cleanup_verified = True
        return self._last_status if self._last_status is not None else 0

    def __enter__(self): return self
    def __exit__(self, *_): self.close()
