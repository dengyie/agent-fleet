"""Read-only capability projection for an already-owned, real ACP runtime.

The existing permission mailbox remains its only interactive input path. ACP
prompt/resume and a cancel notification establish neither exact-turn steering
nor completed cancellation. This facade creates no binding, generation, input
lane, mailbox, transport, native command or receipt ledger.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)
from tools.providers.acp_mailbox import AcpMailbox
from tools.providers.acp_transport import AcpTransport
from tools.providers.agy_runtime import AgyRuntime, native_identity

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_INCARNATION = re.compile(r'[a-f0-9]{32}\Z')
_TOOL_STATES = frozenset({'pending', 'in_progress', 'completed', 'failed'})


def _public_id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _validate_request(request_id):
    """Keep N1 syntax bounds without inventing an ACP runtime generation."""
    if not _public_id(request_id):
        raise RuntimeInputError('invalid_payload')


def _validate_text(text):
    try:
        valid = type(text) is str and 1 <= len(text) <= 2000 and len(text.encode('utf-8')) <= 8000
    except UnicodeError:
        valid = False
    if not valid:
        raise RuntimeInputError('invalid_payload')


def _owner_identity(owner):
    if (type(owner) is not dict or owner.get('state') != 'active'
            or not _public_id(owner.get('session_id'))
            or type(owner.get('pid')) is not int or owner['pid'] != os.getpid()
            or type(owner.get('incarnation')) is not str
            or _INCARNATION.fullmatch(owner['incarnation']) is None
            or type(owner.get('start_identity')) is not str
            or not 1 <= len(owner['start_identity']) <= 256):
        return None
    return tuple(owner[key] for key in ('session_id', 'pid', 'start_identity', 'incarnation'))


@dataclass(frozen=True)
class AgyRuntimeInputSnapshot:
    """Bounded observations only; zero pending work is no release proof."""
    pending_permissions: int
    client_inflight: int
    pending_background: int
    pending_tools: int
    transport_available: bool
    cancel_requested: bool


class AgyRuntimeInputAdapter:
    """Reference the original runtime without adding native input authority."""
    def __init__(self, runtime, *, session_id, enabled=False):
        if type(enabled) is not bool:
            raise RuntimeInputError('invalid_runtime_input_gate')
        if type(runtime) is not AgyRuntime or not _public_id(session_id):
            raise RuntimeInputError('invalid_runtime_binding')
        self._runtime, self._public_session, self._enabled = runtime, session_id, enabled
        with runtime._lock:
            self._native_session, self._invocation = runtime.session_id, runtime.invocation
            self._transport, self._process = runtime.transport, runtime.process
            self._workspace, self._control_dir = runtime.cwd, runtime.control_dir
        try:
            self._root = Path(self._control_dir).resolve() if isinstance(self._control_dir, (str, Path)) else None
            self._owner = _owner_identity(AcpMailbox.live_owner(self._root)) if self._root else None
        except (OSError, ValueError, TypeError):
            self._root, self._owner = None, None

    @property
    def active_handle(self):
        return None

    @property
    def session_capabilities(self):
        try:
            if not self.snapshot(self._public_session).transport_available:
                return frozenset()
        except RuntimeInputError:
            return frozenset()
        return frozenset({'interactive_questions'})

    def capabilities(self, session_id):
        return frozenset()

    def snapshot(self, session_id):
        """Observe original counters without exposing IDs, paths or content."""
        if (not _public_id(session_id) or session_id != self._public_session
                or self._root is None or self._owner is None
                or self._owner[0] != self._public_session):
            raise RuntimeInputError('source_unavailable', 409)
        runtime = self._runtime
        try:
            owner = _owner_identity(AcpMailbox.live_owner(self._root))
            with runtime._lock:
                if (owner != self._owner or type(runtime.session_id) is not str
                        or native_identity(runtime.session_id) is None
                        or runtime.session_id != self._native_session
                        or type(runtime.invocation) is not str
                        or _INCARNATION.fullmatch(runtime.invocation) is None
                        or runtime.invocation != self._invocation
                        or type(runtime.cwd) is not str or runtime.cwd != self._workspace
                        or type(runtime.control_dir) is not type(self._control_dir)
                        or runtime.control_dir != self._control_dir
                        or Path(runtime.control_dir).resolve() != self._root
                        or runtime.transport is not self._transport or type(runtime.transport) is not AcpTransport
                        or runtime.process is not self._process or runtime.transport.process is not self._process
                        or type(runtime.permissions) is not dict or len(runtime.permissions) > 16
                        or type(runtime.background_pending) is not set or len(runtime.background_pending) > 256
                        or type(runtime.tools) is not dict or len(runtime.tools) > 256
                        or type(runtime._cancelled) is not bool):
                    raise RuntimeInputError('source_unavailable', 409)
                active_tools = 0
                for tool in runtime.tools.values():
                    if (type(tool) is not dict or type(tool.get('status')) is not str
                            or tool['status'] not in _TOOL_STATES):
                        raise RuntimeInputError('source_unavailable', 409)
                    active_tools += tool['status'] in {'pending', 'in_progress'}
                inflight, error = runtime.transport.client_inflight, runtime.transport.error
                if (type(inflight) is not int or not 0 <= inflight <= 16
                        or error is not None and type(error) is not str):
                    raise RuntimeInputError('source_unavailable', 409)
                return AgyRuntimeInputSnapshot(len(runtime.permissions), inflight,
                    len(runtime.background_pending), active_tools,
                    error is None and runtime.process.poll() is None, runtime._cancelled)
        except (OSError, ValueError, TypeError, AttributeError):
            raise RuntimeInputError('source_unavailable', 409) from None

    def _rejection_reason(self, session_id):
        try:
            return 'unsupported_version' if self.snapshot(session_id).transport_available else 'source_unavailable'
        except RuntimeInputError:
            return 'source_unavailable'

    def steer(self, session_id, turn_handle, request_id, text):
        _validate_request(request_id)
        _validate_text(text)
        return SteeringOutcome(request_id, 'rejected', self._rejection_reason(session_id))

    def interrupt(self, session_id, turn_handle, request_id):
        _validate_request(request_id)
        return InterruptOutcome(request_id, 'rejected', self._rejection_reason(session_id), False)

    def reconcile(self, session_id, request_id):
        _validate_request(request_id)
        raise RuntimeInputError('source_unavailable', 409)

    def writer_released(self):
        """This read-only facade never possesses a verified release proof."""
        return False
