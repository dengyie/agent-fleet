"""Isolated Pi 1.1.0 JSONL evidence; Fleet controls remain unsupported.

This codec is not a runtime owner, launcher, account probe or registered input
adapter. Its raw command acknowledgements prove neither an exact turn nor task,
child-process or writer completion. Pi lacks expected-turn compare-and-swap and
awaits extensible input handlers before queueing a steer. A preceding state read
or an observed agent_end cannot eliminate that race. No version is enabled.

Only trusted node code may supply subprocess argv. Fixtures exercise the wire
without starting a real Pi session or contacting an account or model. This is
an independent implementation, not a reuse of ACP or app-server framing.
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from fleet_core.process import local_process
from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)

MAX_FRAME_BYTES = 1 << 20
MAX_INFLIGHT = 128
MAX_NOTIFICATIONS = 128
MAX_NOTIFICATION_BYTES = 1 << 20
MAX_REQUEST_IDS = 512
MAX_WRITE_CHUNK = 4096
CLIENT_COMMANDS = frozenset({"steer", "abort", "get_state"})
PI_RPC_ENABLE_ALLOWLIST = frozenset()
PI_RPC_OBSERVED_VERSION = "1.1.0"
# Actual pi symlink selected @earendil-works/pi-coding-agent, not the nested hxf
# package. These hashes document the local source inspected on 2026-12-02; they
# are evidence identifiers, never an eligibility or trusted-account allowlist.
PI_RPC_SOURCE_SHA256 = {
    "package.json": "c662a36f8bc47843393a60dc8616a34dfcc8376e8fcc96dbc2f1020c60e38e2a",
    "docs/rpc.md": "37a03d180115460a0a275022f4aeabef1e5345458df6a9b6e8a6de18474de720",
    "docs/rpc-commands.md": "4deeee367852f4633ef594bc079f9e9fb14640a4e3ba8a69b7c89b6f54740838",
    "dist/modes/rpc/rpc-mode.js": "631697cd35928fc827f4a423538c43ff227b8cbf63c2a2f11060616f55eba6db",
    "dist/modes/rpc/rpc-types.js": "bda239004694b7a087b3d9984e417d1cb4decf0da4483f1604881385240ff374",
    "dist/modes/rpc/rpc-types.d.ts": "68b6dc2e47a3969c09c961a40d0462473407b6786f3bd02715fa035e816e2af1",
    "dist/core/agent-session.js": "0ba5c847b4fd2fd838f71ea84885b9f3a4f15d9bf4b5493e2e88a41d1507e20b",
}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
_SESSION_EVENTS = frozenset({
    "agent_start", "agent_end", "agent_settled", "turn_start", "turn_end",
    "message_start", "message_update", "message_end", "tool_execution_start",
    "tool_execution_update", "tool_execution_end", "queue_update", "entry_appended",
    "session_info_changed", "thinking_level_changed", "compaction_start", "compaction_end",
    "auto_retry_start", "auto_retry_end", "summarization_retry_scheduled",
    "summarization_retry_attempt_start", "summarization_retry_finished", "extension_error",
})
_STATE_REQUIRED = frozenset({
    "thinkingLevel", "isStreaming", "isCompacting", "steeringMode", "followUpMode",
    "sessionId", "autoCompactionEnabled", "messageCount", "pendingMessageCount",
})
_STATE_OPTIONAL = frozenset({"model", "sessionFile", "sessionName"})


class PiRpcError(RuntimeError):
    """Fixed local code; errors never include wire data, argv, paths or input."""
    def __init__(self, code, *, phase="protocol", bytes_written=0):
        self.code, self.phase, self.bytes_written = code, phase, bytes_written
        super().__init__(code)


def _request_id(value):
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise PiRpcError("invalid_request_id", phase="before_write")
    return value


def _text(value, *, maximum=MAX_FRAME_BYTES):
    try:
        valid = isinstance(value, str) and 1 <= len(value.encode("utf-8")) <= maximum
    except UnicodeError:
        valid = False
    if not valid:
        raise PiRpcError("invalid_params", phase="before_write")
    return value


def _command(request_id, command, params=None):
    _request_id(request_id)
    if not isinstance(command, str) or command not in CLIENT_COMMANDS:
        raise PiRpcError("unsupported_command", phase="before_write")
    params = {} if params is None else params
    expected = {"message"} if command == "steer" else set()
    if not isinstance(params, Mapping) or set(params) != expected:
        raise PiRpcError("invalid_params", phase="before_write")
    result = {"id": request_id, "type": command}
    if command == "steer":
        result["message"] = _text(params["message"])
    return result


def steer_command(request_id, text):
    return _command(request_id, "steer", {"message": text})


def abort_command(request_id):
    return _command(request_id, "abort")


def state_command(request_id):
    return _command(request_id, "get_state")


def encode_command(request_id, command, params=None):
    row = _command(request_id, command, params)
    frame = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    if len(frame) > MAX_FRAME_BYTES:
        raise PiRpcError("frame_too_large", phase="before_write")
    return frame


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError


def _strict_value(value, depth=0):
    if depth > 64:
        raise ValueError
    if isinstance(value, str):
        value.encode("utf-8", errors="strict")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError
    elif isinstance(value, dict):
        for key, child in value.items():
            _strict_value(key, depth + 1)
            _strict_value(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _strict_value(child, depth + 1)


def decode_frame(frame):
    """Decode one bounded LF-terminated UTF-8 object, preserving U+2028/2029."""
    if not isinstance(frame, bytes):
        raise PiRpcError("invalid_frame")
    if len(frame) > MAX_FRAME_BYTES:
        raise PiRpcError("frame_too_large")
    if not frame.endswith(b"\n") or b"\n" in frame[:-1] or frame.startswith(b"\xef\xbb\xbf"):
        raise PiRpcError("invalid_frame")
    record = frame[:-1]
    if record.endswith(b"\r"):
        record = record[:-1]
    try:
        value = json.loads(record.decode("utf-8", errors="strict"), object_pairs_hook=_unique_object,
                           parse_constant=_reject_constant)
        if not isinstance(value, dict):
            raise TypeError
        _strict_value(value)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise PiRpcError("invalid_frame") from None
    return value


@dataclass(frozen=True, repr=False)
class PiRpcState:
    """Read-only summary, deliberately omitting native session/path/model data."""
    is_streaming: bool
    is_compacting: bool
    message_count: int
    pending_message_count: int


@dataclass(frozen=True, repr=False)
class PiRpcReply:
    """Wire receipt only; a handled/queued steer may never reach a model."""
    request_id: str
    command: str
    state: str
    reason_code: str
    disposition: str | None = None
    snapshot: PiRpcState | None = None
    completion_observed: bool = field(default=False, init=False)
    writer_released: bool = field(default=False, init=False)


@dataclass(frozen=True, repr=False)
class PiRpcEvent:
    """Inert event-kind observation; no request or exact-turn attribution."""
    kind: str
    completion_observed: bool = field(default=False, init=False)


def _state_snapshot(data):
    if (not isinstance(data, dict) or not _STATE_REQUIRED <= set(data)
            or set(data) - (_STATE_REQUIRED | _STATE_OPTIONAL)):
        raise PiRpcError("invalid_response", phase="unknown")
    if (any(type(data[name]) is not bool for name in ("isStreaming", "isCompacting", "autoCompactionEnabled"))
            or any(type(data[name]) is not int or not 0 <= data[name] <= 2 ** 53
                   for name in ("messageCount", "pendingMessageCount"))
            or not isinstance(data["thinkingLevel"], str)
            or data["thinkingLevel"] not in {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
            or any(not isinstance(data[name], str) or data[name] not in {"all", "one-at-a-time"}
                   for name in ("steeringMode", "followUpMode"))
            or not isinstance(data["sessionId"], str) or not 1 <= len(data["sessionId"].encode("utf-8")) <= 1024
            or any(name in data and (not isinstance(data[name], str) or len(data[name].encode("utf-8")) > 4096)
                   for name in ("sessionFile", "sessionName"))
            or "model" in data and not isinstance(data["model"], dict)):
        raise PiRpcError("invalid_response", phase="unknown")
    return PiRpcState(data["isStreaming"], data["isCompacting"], data["messageCount"], data["pendingMessageCount"])


def _reply(row, command):
    if (row.get("command") != command or type(row.get("success")) is not bool
            or set(row) - {"id", "type", "command", "success", "data", "error"}):
        raise PiRpcError("invalid_response", phase="unknown")
    if not row["success"]:
        if (set(row) != {"id", "type", "command", "success", "error"}
                or not isinstance(row["error"], str)):
            raise PiRpcError("invalid_response", phase="unknown")
        return PiRpcReply(row["id"], command, "rejected", "native_error")
    if "error" in row:
        raise PiRpcError("invalid_response", phase="unknown")
    if command == "abort":
        if set(row) != {"id", "type", "command", "success"}:
            raise PiRpcError("invalid_response", phase="unknown")
        return PiRpcReply(row["id"], command, "accepted", "native_ack")
    if set(row) != {"id", "type", "command", "success", "data"}:
        raise PiRpcError("invalid_response", phase="unknown")
    if command == "get_state":
        return PiRpcReply(row["id"], command, "accepted", "native_ack", snapshot=_state_snapshot(row["data"]))
    data = row["data"]
    if (not isinstance(data, dict) or set(data) != {"disposition"}
            or not isinstance(data["disposition"], str) or data["disposition"] not in {"queued", "handled"}):
        raise PiRpcError("invalid_response", phase="unknown")
    return PiRpcReply(row["id"], command, "accepted", "native_ack", disposition=data["disposition"])


@dataclass(repr=False)
class _Write:
    frame: bytes
    done: threading.Event = field(default_factory=threading.Event)
    bytes_written: int = 0
    attempted: bool = False
    error: PiRpcError | None = None


@dataclass(repr=False)
class _Pending:
    command: str
    write: _Write
    deadline: float
    done: threading.Event = field(default_factory=threading.Event)
    reply: PiRpcReply | None = None
    error: PiRpcError | None = None


class PiRpcTransport:
    """Bounded node-private stdio codec, with no native-runtime authority.

    The sole writer finishes its bounded write before returning a read-only
    waiter. Request IDs never repeat in one transport. An unresolved request
    becomes unknown after any possible write; it is never replayed. Stderr is
    discarded and never interpreted as protocol or included in local errors.
    """
    def __init__(self, command_argv: Sequence[str], *, request_timeout=5.0, write_timeout=2.0,
                 close_timeout=1.0, notification_sink: Callable[[PiRpcEvent], None] | None = None):
        try:
            valid = (not isinstance(command_argv, (str, bytes)) and isinstance(command_argv, Sequence)
                and 1 <= len(command_argv) <= 128
                and all(isinstance(arg, str) and 1 <= len(arg.encode("utf-8")) <= 4096 and "\x00" not in arg
                        for arg in command_argv))
        except UnicodeError:
            valid = False
        if not valid:
            raise PiRpcError("invalid_command", phase="before_write")
        if notification_sink is not None and not callable(notification_sink):
            raise PiRpcError("invalid_notification_sink", phase="before_write")
        self._argv = tuple(command_argv)
        self._request_timeout = self._timeout(request_timeout)
        self._write_timeout = self._timeout(write_timeout)
        self._close_timeout = self._timeout(close_timeout)
        self._sink = notification_sink
        self._lock = threading.RLock()
        self._close_lock = threading.Lock()
        self._stop = threading.Event()
        self._pending = {}
        self._seen = set()
        self._outgoing = queue.Queue(maxsize=MAX_INFLIGHT)
        self._notifications = queue.Queue(maxsize=MAX_NOTIFICATIONS)
        self._notification_bytes = 0
        self._notification_count = 0
        self._active_write = None
        self._process = None
        self._writer = self._reader = self._notifier = None
        self._started = self._closed = False
        self._failure = None

    @staticmethod
    def _timeout(value):
        if (type(value) not in (int, float) or value < 0.01 or value > 60 or not math.isfinite(value)):
            raise PiRpcError("invalid_timeout", phase="before_write")
        return float(value)

    @property
    def ready(self):
        with self._lock:
            return self._started and not self._closed and self._failure is None

    def start(self):
        with self._lock:
            if self._started or self._closed:
                raise PiRpcError("already_started", phase="before_write")
            self._started = True
            try:
                self._process = local_process.popen(self._argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0, close_fds=True, shell=False)
            except (OSError, ValueError, subprocess.SubprocessError):
                self._fail(PiRpcError("spawn_failed", phase="before_write"))
                raise PiRpcError("spawn_failed", phase="before_write") from None
            self._writer = threading.Thread(target=self._write_loop, name="pi-rpc-stdin", daemon=True)
            self._reader = threading.Thread(target=self._read_loop, name="pi-rpc-stdout", daemon=True)
            self._writer.start()
            self._reader.start()
            if self._sink is not None:
                self._notifier = threading.Thread(target=self._notification_loop, name="pi-rpc-events", daemon=True)
                self._notifier.start()

    def steer(self, request_id, text):
        """Raw wire acknowledgement only; Fleet adapter never calls this."""
        return self.begin_request(request_id, "steer", {"message": text})()

    def abort(self, request_id):
        """ACK waits native idle, but proves no exact-turn/child completion."""
        return self.begin_request(request_id, "abort")()

    def get_state(self, request_id):
        """Read a sanitized snapshot; never reconcile an input from this."""
        return self.begin_request(request_id, "get_state")()

    def begin_request(self, request_id, command, params=None):
        frame = encode_command(request_id, command, params)
        deadline = time.monotonic() + self._request_timeout
        with self._lock:
            if any(not pending.done.is_set() and time.monotonic() >= pending.deadline
                   for pending in self._pending.values()):
                self._fail(PiRpcError("request_timeout", phase="unknown"))
            if not self.ready:
                code = "transport_closed" if self._failure is None else self._failure.code
                raise PiRpcError(code, phase="before_write")
            if request_id in self._seen:
                raise PiRpcError("duplicate_request_id", phase="before_write")
            if len(self._seen) >= MAX_REQUEST_IDS:
                raise PiRpcError("request_limit", phase="before_write")
            if len(self._pending) >= MAX_INFLIGHT:
                raise PiRpcError("inflight_limit", phase="before_write")
            item = _Write(frame)
            pending = _Pending(command, item, deadline)
            try:
                self._outgoing.put_nowait(item)
            except queue.Full:
                raise PiRpcError("write_queue_full", phase="before_write") from None
            self._pending[request_id] = pending
            self._seen.add(request_id)
        if not item.done.wait(min(self._write_timeout, max(0, deadline - time.monotonic()))):
            error = self._write_error("write_timeout", item)
            self._fail(error)
            with self._lock:
                self._pending.pop(request_id, None)
            raise error
        with self._lock:
            if item.error is not None and pending.reply is None:
                self._pending.pop(request_id, None)
                raise PiRpcError(item.error.code, phase=item.error.phase, bytes_written=item.error.bytes_written)
        wait_lock, retained = threading.Lock(), []
        def wait():
            with wait_lock:
                if not retained:
                    try:
                        retained.append(self._await_reply(request_id, pending, deadline))
                    except PiRpcError as error:
                        retained.append(error)
                value = retained[0]
                if isinstance(value, PiRpcError):
                    raise PiRpcError(value.code, phase=value.phase, bytes_written=value.bytes_written)
                return value
        return wait

    def _await_reply(self, request_id, pending, deadline):
        remaining = max(0, deadline - time.monotonic())
        if not pending.done.wait(remaining):
            with self._lock:
                if not pending.done.is_set():
                    pending.error = PiRpcError("request_timeout", phase="unknown",
                        bytes_written=pending.write.bytes_written)
                    pending.done.set()
                    self._fail(pending.error)
        with self._lock:
            self._pending.pop(request_id, None)
            if pending.reply is not None:
                return pending.reply
            error = pending.error or PiRpcError("missing_response", phase="unknown")
            raise PiRpcError(error.code, phase=error.phase, bytes_written=error.bytes_written)

    @staticmethod
    def _write_error(code, item):
        phase = ("before_write" if not item.attempted else
                 "partial_write" if 0 < item.bytes_written < len(item.frame) else "unknown")
        return PiRpcError(code, phase=phase, bytes_written=item.bytes_written)

    def _write_loop(self):
        while not self._stop.is_set():
            try:
                item = self._outgoing.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                with self._lock:
                    self._active_write = item
                    if self._stop.is_set():
                        raise OSError
                descriptor = self._process.stdin.fileno()
                view = memoryview(item.frame)
                while view and not self._stop.is_set():
                    item.attempted = True
                    written = os.write(descriptor, view[:MAX_WRITE_CHUNK])
                    if written <= 0:
                        raise OSError
                    item.bytes_written += written
                    view = view[written:]
                if view:
                    raise OSError
            except (OSError, ValueError):
                if item.error is None:
                    item.error = self._write_error("write_failed", item)
                self._fail(item.error)
            finally:
                with self._lock:
                    if self._active_write is item:
                        self._active_write = None
                    item.done.set()
                self._outgoing.task_done()

    def _read_loop(self):
        buffer = bytearray()
        try:
            while not self._stop.is_set():
                chunk = self._process.stdout.read(65536)
                if not chunk:
                    raise PiRpcError("partial_frame" if buffer else "disconnected", phase="unknown")
                start = 0
                while start < len(chunk):
                    newline = chunk.find(b"\n", start)
                    end = newline + 1 if newline >= 0 else len(chunk)
                    if len(buffer) + end - start > MAX_FRAME_BYTES:
                        raise PiRpcError("frame_too_large", phase="unknown")
                    buffer.extend(chunk[start:end])
                    if newline >= 0:
                        row = decode_frame(bytes(buffer))
                        size = len(buffer)
                        buffer.clear()
                        self._handle_record(row, size)
                        if self._stop.is_set():
                            return
                    start = end
        except PiRpcError as error:
            self._fail(PiRpcError(error.code, phase="unknown"))
        except (OSError, ValueError, RecursionError):
            self._fail(PiRpcError("disconnected", phase="unknown"))

    def _handle_record(self, row, size):
        kind = row.get("type")
        if kind == "response":
            request_id = row.get("id")
            if not isinstance(request_id, str) or _ID.fullmatch(request_id) is None:
                raise PiRpcError("invalid_response", phase="unknown")
            with self._lock:
                pending = self._pending.get(request_id)
                if pending is None or pending.done.is_set():
                    code = "duplicate_response" if request_id in self._seen else "unknown_response"
                    raise PiRpcError(code, phase="unknown")
                if time.monotonic() >= pending.deadline:
                    raise PiRpcError("request_timeout", phase="unknown")
                reply = _reply(row, pending.command)
                pending.reply = reply
                pending.done.set()
            return
        if not isinstance(kind, str) or kind not in _SESSION_EVENTS:
            # In particular, no extension-UI answer, approval, arbitrary RPC,
            # prompt echo or reverse command is ever generated here.
            raise PiRpcError("unsupported_server_record", phase="unknown")
        if self._sink is None:
            return
        with self._lock:
            if (self._notification_count >= MAX_NOTIFICATIONS
                    or self._notification_bytes + size > MAX_NOTIFICATION_BYTES):
                raise PiRpcError("notification_overflow", phase="unknown")
            try:
                self._notifications.put_nowait((PiRpcEvent(kind), size))
            except queue.Full:
                raise PiRpcError("notification_overflow", phase="unknown") from None
            self._notification_bytes += size
            self._notification_count += 1

    def _notification_loop(self):
        while not self._stop.is_set():
            try:
                event, size = self._notifications.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                self._sink(event)
            except Exception:  # noqa: BLE001 - private observer errors must not leak native content.
                self._fail(PiRpcError("notification_delivery_failed", phase="unknown"))
            finally:
                with self._lock:
                    self._notification_bytes = max(0, self._notification_bytes - size)
                    self._notification_count = max(0, self._notification_count - 1)
                self._notifications.task_done()

    def _fail(self, error):
        with self._lock:
            if self._failure is None:
                self._failure = error
            self._stop.set()
            for pending in self._pending.values():
                if pending.reply is None and pending.error is None:
                    pending.error = self._write_error(error.code, pending.write)
                    pending.done.set()
            active = self._active_write
            if active is not None and not active.done.is_set():
                if active.error is None:
                    active.error = self._write_error(error.code, active)
                active.done.set()
            while True:
                try:
                    item = self._outgoing.get_nowait()
                except queue.Empty:
                    break
                item.error = self._write_error(error.code, item)
                item.done.set()
                self._outgoing.task_done()
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def close(self):
        """Stop/reap this owned transport; never release a native writer."""
        with self._close_lock:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
            deadline = time.monotonic() + self._close_timeout
            self._fail(PiRpcError("transport_closed", phase="unknown"))
            process = self._process
            if process is not None:
                try:
                    process.wait(timeout=max(0, (deadline - time.monotonic()) / 2))
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except OSError:
                        pass
                    try:
                        process.wait(timeout=max(0, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        pass
                for pipe in (process.stdin, process.stdout, process.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
            for worker in (self._writer, self._reader, self._notifier):
                if worker is not None and worker is not threading.current_thread():
                    worker.join(timeout=max(0, deadline - time.monotonic()))

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, _type, _value, _traceback):
        self.close()


@dataclass(frozen=True, repr=False)
class PiRpcProbe:
    protocol_version: str
    rpc_mode_observed: bool
    exact_turn_eligible: bool = field(default=False, init=False)
    steer: bool = field(default=False, init=False)
    interrupt: bool = field(default=False, init=False)


def probe_pi_rpc(version, help_text):
    """Recognize an RPC help token, without advertising live-input support.

    Even matching 1.1.0 source hashes cannot prove account, writer, current
    turn, queue consumption or child settlement. There is no enable path.
    """
    safe_version = version if isinstance(version, str) and _VERSION.fullmatch(version) else "unknown"
    observed = False
    if isinstance(help_text, str):
        for line in help_text.split("\n"):
            if (re.search(r"(?<![\w-])--mode(?=$|[\s=<])", line)
                    and re.search(r"(?<![\w.-])rpc(?=$|[\s,;)])", line)):
                observed = True
                break
    return PiRpcProbe(safe_version, observed)


class PiRpcAdapter:
    """Fail-closed Fleet facade; does not claim/register N2 or touch transport.

    A future implementation needs a native exact-turn protocol plus separately
    bound owner/account evidence and agent_settled AND tracked-child proof.
    Abort's idle acknowledgement, agent_end, echo or get_state cannot substitute.
    """
    def __init__(self, transport, *, probe=None):
        if probe is not None and not isinstance(probe, PiRpcProbe):
            raise RuntimeInputError("invalid_runtime_binding")
        self._transport = transport
        self.probe = probe or PiRpcProbe("unknown", False)
        self.active_handle = "nth_" + secrets.token_hex(16)

    def capabilities(self, session_id):
        return frozenset()

    def steer(self, session_id, turn_handle, request_id, text):
        return SteeringOutcome(request_id, "rejected", "unsupported_version")

    def interrupt(self, session_id, turn_handle, request_id):
        return InterruptOutcome(request_id, "rejected", "unsupported_version", False)

    def reconcile(self, session_id, request_id):
        result = SteeringOutcome(request_id, "rejected", "unsupported_version")
        return {"request_id": result.request_id, "state": result.state, "reason_code": result.reason_code}

    def completion_observed(self, request_id):
        return False

    def writer_released(self):
        return False
