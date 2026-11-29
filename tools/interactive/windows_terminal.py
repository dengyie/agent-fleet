"""Owned Windows ConPTY terminal; no shell and no untracked fallback.

A child is created suspended and resumed only by WindowsJob.start after Job
assignment. The kill-on-close Job also covers owner death. Terminal input uses
UTF-8 and bounded backpressure; Ctrl-C is an ETX byte into this pseudoconsole,
never a broadcast console control event.

The dedicated interactive host enables inherited native Ctrl-C handling before
spawn. Its existing Python signal handlers, console modes and codepages are
restored after the terminal pump finishes.
"""
from __future__ import annotations

import ctypes
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from ctypes import wintypes

from .terminal import TerminalError

MAX_CHUNK = 16 << 10
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
_BROKEN_PIPE_ERRORS = (109, 232, 233)


class _COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class _Win32:
    """All OS-specific calls stay inside this module."""

    def __init__(self):
        if os.name != "nt":
            raise TerminalError("terminal_unsupported")
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self._bind_calls()
        except AttributeError:
            raise TerminalError("terminal_unsupported") from None

    def _bind_calls(self):
        pointer = ctypes.c_void_p
        self._bind("CreatePipe", [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                                  ctypes.POINTER(_SECURITY_ATTRIBUTES), wintypes.DWORD], wintypes.BOOL)
        self._bind("SetHandleInformation", [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD], wintypes.BOOL)
        self._bind("CreatePseudoConsole", [_COORD, wintypes.HANDLE, wintypes.HANDLE,
                                           wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)], ctypes.c_long)
        self._bind("ResizePseudoConsole", [wintypes.HANDLE, _COORD], ctypes.c_long)
        self._bind("ClosePseudoConsole", [wintypes.HANDLE], None)
        self._bind("InitializeProcThreadAttributeList", [pointer, wintypes.DWORD, wintypes.DWORD,
                                                         ctypes.POINTER(ctypes.c_size_t)], wintypes.BOOL)
        self._bind("UpdateProcThreadAttribute", [pointer, wintypes.DWORD, ctypes.c_size_t,
                                                pointer, ctypes.c_size_t, pointer, pointer], wintypes.BOOL)
        self._bind("DeleteProcThreadAttributeList", [pointer], None)
        self._bind("CreateProcessW", [wintypes.LPCWSTR, wintypes.LPWSTR, pointer,
                                      pointer, wintypes.BOOL, wintypes.DWORD, pointer,
                                      wintypes.LPCWSTR, ctypes.POINTER(_STARTUPINFOEXW),
                                      ctypes.POINTER(_PROCESS_INFORMATION)], wintypes.BOOL)
        self._bind("CloseHandle", [wintypes.HANDLE], wintypes.BOOL)
        self._bind("WaitForSingleObject", [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD)
        self._bind("GetExitCodeProcess", [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL)
        self._bind("TerminateProcess", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL)
        self._bind("PeekNamedPipe", [wintypes.HANDLE, pointer, wintypes.DWORD, pointer,
                                     ctypes.POINTER(wintypes.DWORD), pointer], wintypes.BOOL)
        for name in ("ReadFile", "WriteFile"):
            self._bind(name, [wintypes.HANDLE, pointer, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), pointer], wintypes.BOOL)
        self._bind("GetConsoleMode", [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL)
        self._bind("SetConsoleMode", [wintypes.HANDLE, wintypes.DWORD], wintypes.BOOL)
        self._bind("GetConsoleCP", [], wintypes.UINT)
        self._bind("SetConsoleCP", [wintypes.UINT], wintypes.BOOL)
        self._bind("GetConsoleOutputCP", [], wintypes.UINT)
        self._bind("SetConsoleOutputCP", [wintypes.UINT], wintypes.BOOL)
        self._bind("SetConsoleCtrlHandler", [pointer, wintypes.BOOL], wintypes.BOOL)
        self._bind("OpenThread", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE)
        self._bind("CancelSynchronousIo", [wintypes.HANDLE], wintypes.BOOL)

    def _bind(self, name, argtypes, restype):
        fn = getattr(self.kernel, name)
        fn.argtypes, fn.restype = argtypes, restype
        setattr(self, name, fn)

    @staticmethod
    def last_error():
        return ctypes.get_last_error()

    @staticmethod
    def stream_handle(stream):
        import msvcrt
        try:
            return msvcrt.get_osfhandle(stream.fileno())
        except (AttributeError, OSError, ValueError):
            return None

    def close_handle(self, handle):
        if handle and handle != _INVALID_HANDLE_VALUE:
            self.CloseHandle(handle)

    def pipe(self):
        read_h, write_h = wintypes.HANDLE(), wintypes.HANDLE()
        # The pseudoconsole consumes explicit handles; children inherit none.
        security = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, False)
        if not self.CreatePipe(ctypes.byref(read_h), ctypes.byref(write_h), ctypes.byref(security), 0):
            raise TerminalError("terminal_pipe_failed")
        return read_h.value, write_h.value

    def cancel_thread_io(self, worker):
        if worker and worker.is_alive() and worker.native_id is not None:
            handle = self.OpenThread(0x0001, False, worker.native_id)  # THREAD_TERMINATE
            if handle:
                try:
                    self.CancelSynchronousIo(handle)
                finally:
                    self.close_handle(handle)


class _Process:
    """Minimal Popen-shaped handle for the existing Supervisor."""

    def __init__(self, api, handle, thread_handle, pid):
        self._api, self._handle, self._thread_handle = api, handle, thread_handle
        self.pid = int(pid)
        self.returncode = None
        self.stdin = self.stdout = self.stderr = None  # ConPTY owns the data plane.

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        result = self._api.WaitForSingleObject(self._handle, 0)
        if result == _WAIT_TIMEOUT:
            return None
        if result != _WAIT_OBJECT_0:
            raise TerminalError("terminal_process_query_failed")
        return self._exit_code()

    def _exit_code(self):
        code = wintypes.DWORD()
        if not self._api.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            raise TerminalError("terminal_process_query_failed")
        self.returncode = int(code.value)
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        millis = 0xFFFFFFFF if timeout is None else max(0, min(0xFFFFFFFE, int(timeout * 1000)))
        result = self._api.WaitForSingleObject(self._handle, millis)
        if result == _WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired("agf", timeout)
        if result != _WAIT_OBJECT_0:
            raise TerminalError("terminal_process_query_failed")
        return self._exit_code()

    def terminate(self):
        if self.poll() is None and not self._api.TerminateProcess(self._handle, 1):
            raise TerminalError("terminal_cleanup_failed")

    kill = terminate

    def close(self):
        self._api.close_handle(self._thread_handle)
        self._api.close_handle(self._handle)
        self._thread_handle = self._handle = None


class WindowsTerminalSession:
    """ConPTY data plane and owned Job; pipe buffers never grow without bound."""

    kind = "conpty"

    def __init__(self, *, stdin=None, stdout=None, on_output=None, api=None, job_factory=None):
        self.stdin = sys.stdin.buffer if stdin is None else stdin
        self.stdout = sys.stdout.buffer if stdout is None else stdout
        self.on_output = on_output
        self.capture_error = None
        self.cleanup_verified = False
        self._api, self._job_factory = api, job_factory
        self.child = self.job = None
        self._pseudo_console = self._input_write = self._output_read = None
        self._closed = False
        self._close_failed = False
        self._last_status = None
        self._input_queue = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._writer = self._reader = None
        self._input_error = None
        self._console_in = self._console_out = None
        self._old_input_mode = self._old_output_mode = None
        self._old_input_cp = self._old_output_cp = None
        self._restore_failed = False
        self._signals = {}

    def spawn(self, argv: Sequence[str], cwd, env: Mapping[str, str], *, size=(80, 24)):
        if self.child is not None or self._closed:
            raise TerminalError("terminal_already_started")
        if (not argv or len(argv) > 256 or not argv[0]
                or not all(isinstance(v, str) and "\x00" not in v for v in argv)):
            raise TerminalError("invalid_command")
        command_text = subprocess.list2cmdline(list(argv))
        try:
            command_units = len(command_text.encode("utf-16-le")) // 2
        except UnicodeError:
            raise TerminalError("invalid_command") from None
        if (argv[0].lower().endswith((".cmd", ".bat"))
                or command_units >= 32767
                or "\x00" in str(cwd)):
            raise TerminalError("invalid_command")
        cols, rows = _validate_size(size)
        environment = _environment_block(env)
        api = self._api = self._api or _Win32()
        child_in = child_out = None
        attr_list = None
        attr_initialized = False
        try:
            from fleet_core.process.windows_job import WindowsJob
            self.job = (self._job_factory or WindowsJob)(kill_on_close=True)
            child_in, self._input_write = api.pipe()
            self._output_read, child_out = api.pipe()
            pseudo = wintypes.HANDLE()
            if api.CreatePseudoConsole(_COORD(cols, rows), child_in, child_out, 0, ctypes.byref(pseudo)) < 0:
                raise TerminalError("terminal_unsupported")
            self._pseudo_console = pseudo.value
            api.close_handle(child_in)
            child_in = None
            api.close_handle(child_out)
            child_out = None
            size_bytes = ctypes.c_size_t()
            api.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size_bytes))
            if not size_bytes.value or size_bytes.value > (1 << 20):
                raise TerminalError("terminal_spawn_failed")
            attr_buffer = ctypes.create_string_buffer(size_bytes.value)
            attr_list = ctypes.cast(attr_buffer, ctypes.c_void_p)
            if not api.InitializeProcThreadAttributeList(attr_list, 1, 0, ctypes.byref(size_bytes)):
                raise TerminalError("terminal_spawn_failed")
            attr_initialized = True
            # This attribute takes HPCON itself, not a pointer to an HPCON.
            if not api.UpdateProcThreadAttribute(attr_list, 0, _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                    self._pseudo_console, ctypes.sizeof(wintypes.HANDLE), None, None):
                raise TerminalError("terminal_unsupported")
            startup = _STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
            # With redirected parent stdio (SSH, pytest, or a service), Windows
            # otherwise duplicates those handles even with inherit=False.
            # Explicit null handles force the child onto its pseudoconsole.
            startup.StartupInfo.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
            startup.lpAttributeList = attr_list
            pi = _PROCESS_INFORMATION()
            command_line = ctypes.create_unicode_buffer(command_text)
            environment_buffer = ctypes.create_unicode_buffer(environment)
            flags = _EXTENDED_STARTUPINFO_PRESENT | _CREATE_SUSPENDED | _CREATE_UNICODE_ENVIRONMENT
            # SSH and other redirected hosts can inherit an ignore-CTRL_C
            # flag. Windows also passes it into a new pseudoconsole child,
            # silently disabling ETX even when processed input is enabled.
            # This interactive host owns Ctrl-C handling; normalize that
            # inherited flag before the child is created, without broadcasting
            # a control event or changing any unrelated process.
            if not api.SetConsoleCtrlHandler(None, False):
                raise TerminalError("terminal_setup_failed")
            if not api.CreateProcessW(argv[0], command_line, None, None, False, flags,
                    ctypes.cast(environment_buffer, ctypes.c_void_p), str(cwd),
                    ctypes.byref(startup), ctypes.byref(pi)):
                raise TerminalError("terminal_spawn_failed")
            self.child = _Process(api, pi.hProcess, pi.hThread, pi.dwProcessId)
            try:
                self.job.start(int(pi.hProcess))  # Assign first; NtResumeProcess exactly once.
            except OSError:
                self.child.terminate()  # Assignment may have failed; Job alone cannot reap it.
                raise TerminalError("terminal_ownership_failed") from None
            self._writer = threading.Thread(target=self._write_input_loop, name="agf-conpty-writer", daemon=True)
            self._writer.start()
            return self
        except Exception as exc:
            try:
                self.close()
            except (TerminalError, OSError):
                self.cleanup_verified = False  # Preserve original bounded failure.
            if isinstance(exc, TerminalError):
                raise
            raise TerminalError("terminal_spawn_failed") from None
        finally:
            api.close_handle(child_in)
            api.close_handle(child_out)
            if attr_initialized:
                api.DeleteProcThreadAttributeList(attr_list)

    def _prepare_console(self):
        api = self._api
        try:
            self._console_in = api.stream_handle(self.stdin)
            self._console_out = api.stream_handle(self.stdout)
            mode = wintypes.DWORD()
            if self._console_in and api.GetConsoleMode(self._console_in, ctypes.byref(mode)):
                if threading.current_thread() is not threading.main_thread():
                    raise TerminalError("terminal_foreground_required")
                self._old_input_mode = int(mode.value)
                self._old_input_cp = int(api.GetConsoleCP())
                # Raw keyboard input; VT sequences preserve arrows and function keys.
                if not api.SetConsoleMode(self._console_in, (mode.value & ~0x0007) | 0x0200):
                    raise TerminalError("terminal_setup_failed")
                if not api.SetConsoleCP(65001):
                    raise TerminalError("terminal_setup_failed")
            if self._console_out and api.GetConsoleMode(self._console_out, ctypes.byref(mode)):
                self._old_output_mode = int(mode.value)
                self._old_output_cp = int(api.GetConsoleOutputCP())
                if not api.SetConsoleMode(self._console_out, mode.value | 0x0004):
                    raise TerminalError("terminal_setup_failed")
                if not api.SetConsoleOutputCP(65001):
                    raise TerminalError("terminal_setup_failed")
            if threading.current_thread() is threading.main_thread():
                for sig, handler in ((signal.SIGINT, lambda *_: self.interrupt()),
                                     (signal.SIGTERM, lambda *_: self.terminate())):
                    self._signals[sig] = signal.getsignal(sig)
                    signal.signal(sig, handler)
        except Exception as exc:
            self._restore_console()
            if isinstance(exc, TerminalError):
                raise
            raise TerminalError("terminal_setup_failed") from None

    def _restore_console(self):
        if self._api is None:
            return
        for handle_attr, mode_attr in (("_console_in", "_old_input_mode"), ("_console_out", "_old_output_mode")):
            mode = getattr(self, mode_attr)
            if mode is not None:
                if not self._api.SetConsoleMode(getattr(self, handle_attr), mode):
                    self._restore_failed = True
                setattr(self, mode_attr, None)
        if self._old_input_cp is not None:
            if not self._api.SetConsoleCP(self._old_input_cp):
                self._restore_failed = True
            self._old_input_cp = None
        if self._old_output_cp is not None:
            if not self._api.SetConsoleOutputCP(self._old_output_cp):
                self._restore_failed = True
            self._old_output_cp = None
        for sig, handler in self._signals.items():
            signal.signal(sig, handler)
        self._signals.clear()
        if self._restore_failed:
            raise TerminalError("terminal_restore_failed")

    def _queue_input(self, data):
        while not self._stop.is_set():
            try:
                self._input_queue.put(data, timeout=.05)
                return True
            except queue.Full:
                if self._input_error:
                    return False
        return False

    def _read_input_loop(self):
        try:
            while not self._stop.is_set():
                if self._console_in:
                    buf = ctypes.create_string_buffer(MAX_CHUNK)
                    read = wintypes.DWORD()
                    if not self._api.ReadFile(self._console_in, buf, MAX_CHUNK, ctypes.byref(read), None):
                        if self._api.last_error() in _BROKEN_PIPE_ERRORS or self._stop.is_set():
                            return
                        raise OSError("input read failed")
                    data = buf.raw[:read.value]
                else:
                    data = self.stdin.read(MAX_CHUNK)
                if not data:
                    return
                if not isinstance(data, bytes):
                    raise TypeError("terminal input must be bytes")
                if not self._queue_input(data):
                    return
        except (OSError, ValueError, TypeError, ctypes.ArgumentError):
            if not self._stop.is_set():
                self._input_error = "terminal_read_failed"

    def _write_input_loop(self):
        while not self._stop.is_set():
            try:
                data = self._input_queue.get(timeout=.05)
            except queue.Empty:
                continue
            offset = 0
            try:
                while offset < len(data) and not self._stop.is_set():
                    piece = data[offset:offset + MAX_CHUNK]
                    buf = ctypes.create_string_buffer(piece)
                    written = wintypes.DWORD()
                    if not self._api.WriteFile(self._input_write, buf, len(piece), ctypes.byref(written), None):
                        raise OSError("input write failed")
                    count = int(written.value)
                    if not 0 < count <= len(piece):
                        raise OSError("input write stalled")
                    offset += count
            except (OSError, ValueError, TypeError, ctypes.ArgumentError):
                if not self._stop.is_set():
                    self._input_error = "terminal_write_failed"
                return

    def _write_output(self, data):
        if callable(self.on_output):
            try:
                if self.on_output(data) is False:
                    self.capture_error = "capture_failed"
            except Exception:  # noqa: BLE001 - capture callbacks cannot break terminal display
                self.capture_error = "capture_failed"
        pending = memoryview(data)
        try:
            while pending:
                count = self.stdout.write(pending)
                if count is None:
                    count = len(pending)
                if not 0 < count <= len(pending):
                    raise OSError("output write stalled")
                pending = pending[count:]
            self.stdout.flush()
        except (OSError, ValueError):
            raise TerminalError("terminal_write_failed") from None

    def _read_output(self, *, emit=True):
        if not self._output_read:
            return False
        available = wintypes.DWORD()
        if not self._api.PeekNamedPipe(self._output_read, None, 0, None, ctypes.byref(available), None):
            if self._api.last_error() in _BROKEN_PIPE_ERRORS:
                return False
            raise TerminalError("terminal_read_failed")
        if not available.value:
            return False
        size = min(MAX_CHUNK, int(available.value))
        buf = ctypes.create_string_buffer(size)
        read = wintypes.DWORD()
        if not self._api.ReadFile(self._output_read, buf, size, ctypes.byref(read), None):
            if self._api.last_error() in _BROKEN_PIPE_ERRORS:
                return False
            raise TerminalError("terminal_read_failed")
        if read.value and emit:
            self._write_output(buf.raw[:read.value])
        return bool(read.value)

    def pump(self):
        if self.child is None or self._closed:
            raise TerminalError("terminal_not_started")
        exited_at = None
        last_size = None
        try:
            self._prepare_console()
            self._reader = threading.Thread(target=self._read_input_loop, name="agf-conpty-reader", daemon=True)
            self._reader.start()
            while True:
                status = self.child.poll()
                if status is not None:
                    exited_at = exited_at or time.monotonic()
                    if time.monotonic() - exited_at > .25:
                        self._last_status = status
                        return status
                elif self._input_error:
                    raise TerminalError(self._input_error)
                self._read_output()
                try:
                    # Windows queries the screen buffer, so the descriptor
                    # must reference console output rather than console input.
                    size = tuple(os.get_terminal_size(self.stdout.fileno()))
                    if size != last_size:
                        self.resize(size)
                        last_size = size
                except (AttributeError, OSError, ValueError):
                    pass
                time.sleep(.005)
        finally:
            stopped = self._stop_input()
            self._restore_console()
            if not stopped:
                raise TerminalError("terminal_cleanup_failed")

    def resize(self, size):
        if self._pseudo_console is None:
            raise TerminalError("terminal_not_started")
        cols, rows = _validate_size(size)
        if self._api.ResizePseudoConsole(self._pseudo_console, _COORD(cols, rows)) < 0:
            raise TerminalError("terminal_resize_failed")

    def interrupt(self):
        if self._input_write is not None and not self._stop.is_set():
            try:
                self._input_queue.put(b"\x03", timeout=.1)
            except queue.Full:
                raise TerminalError("terminal_input_busy") from None

    def terminate(self):
        if self.job is not None:
            if not self.job.terminate():
                raise TerminalError("terminal_cleanup_failed")
        elif self.child is not None:
            self.child.terminate()

    def _stop_input(self):
        self._stop.set()
        # A blocked synchronous console/pipe read or write must not outlive us.
        for worker in (self._reader, self._writer):
            if worker is not None:
                for _ in range(10):
                    self._api.cancel_thread_io(worker)
                    worker.join(.02)
                    if not worker.is_alive():
                        break
        return not any(worker is not None and worker.is_alive() for worker in (self._reader, self._writer))

    def _close_pseudoconsole(self):
        if self._pseudo_console is None:
            return
        handle, self._pseudo_console = self._pseudo_console, None
        # Before Windows 11 24H2, ClosePseudoConsole waits for final output.
        # It must run concurrently with draining its output pipe.
        failures = []
        def close_handle():
            try:
                self._api.ClosePseudoConsole(handle)
            except Exception as exc:  # noqa: BLE001 - send worker failure back to owning caller
                failures.append(type(exc).__name__)
        closer = threading.Thread(target=close_handle,
                                  name="agf-conpty-close", daemon=True)
        closer.start()
        deadline = time.monotonic() + 3
        while closer.is_alive() and time.monotonic() < deadline:
            try:
                self._read_output(emit=False)
            except TerminalError:
                break
            closer.join(.005)
        if closer.is_alive() or failures:
            raise TerminalError("terminal_cleanup_failed")

    def close(self):
        if self._closed:
            if self._close_failed:
                raise TerminalError("terminal_cleanup_failed")
            return self._last_status if self._last_status is not None else 0
        self._closed = True
        # Nested owners may call close again after spawn/pump failed. Preserve
        # an unverified cleanup outcome even if an unexpected handle API raises.
        self._close_failed = True
        cleanup_failed = self._restore_failed
        try:
            if not self._stop_input():
                cleanup_failed = True
            if self.child is not None:
                status = self.child.poll()
                if status is None:
                    self.terminate()
                    status = self.child.wait(timeout=3)
                if self._last_status is None:
                    self._last_status = status
            # Reap descendants even when their initial process already exited.
            if self.job is not None and not self.job.terminate():
                cleanup_failed = True
        except Exception:  # noqa: BLE001 - finish independent cleanup before reporting failure
            cleanup_failed = True
        finally:
            try:
                self._restore_console()
            except Exception:  # noqa: BLE001 - still release owned Job and pipe handles
                cleanup_failed = True
            if self._api is not None:
                try:
                    self._close_pseudoconsole()
                except Exception:  # noqa: BLE001 - still release owned Job and pipe handles
                    cleanup_failed = True
                self._api.close_handle(self._input_write)
                self._api.close_handle(self._output_read)
                self._input_write = self._output_read = None
            if self.job is not None:
                try:
                    self.job.close()
                except Exception:  # noqa: BLE001 - report bounded cleanup failure below
                    cleanup_failed = True
                self.job = None
            if self.child is not None:
                self.child.close()
        if cleanup_failed:
            raise TerminalError("terminal_cleanup_failed")
        self.cleanup_verified = self.child is not None and self.child.returncode is not None
        self._close_failed = False
        return self._last_status if self._last_status is not None else 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _validate_size(size):
    if (not isinstance(size, (tuple, list)) or len(size) != 2
            or any(type(v) is not int or not 1 <= v <= 1000 for v in size)):
        raise TerminalError("invalid_terminal_size")
    return tuple(size)


def _environment_block(env):
    if not isinstance(env, Mapping):
        raise TerminalError("invalid_environment")
    normalized = {}
    for key, value in env.items():
        if (not isinstance(key, str) or not key or "=" in key or "\x00" in key
                or not isinstance(value, str) or "\x00" in value):
            raise TerminalError("invalid_environment")
        normalized[key.upper()] = value
    system_root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT")
    if "SYSTEMROOT" not in normalized and system_root:
        normalized["SYSTEMROOT"] = system_root
    return "\x00".join(f"{key}={normalized[key]}" for key in sorted(normalized)) + "\x00\x00"
