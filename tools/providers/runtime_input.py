"""Node-private binding and writer arbitration, with no enabled consumers.

Callers must hold the Supervisor entry control lock before entering the lane.
The lane never invents a writer key: integration must supply the same
OwnedLock that queue_evidence.writer_lock uses for the original native session.
"""
from __future__ import annotations

import re
import secrets
import threading
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Protocol

from fleet_core.identity import ProcessIdentity
from fleet_core.locking import LockBusy, OwnedLock
from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputCapability,
    RuntimeInputError,
    SteeringOutcome,
)

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_INCARNATION = re.compile(r'[a-f0-9]{32}\Z')
_ACTIONS = frozenset({'steer_native_turn', 'interrupt_native_turn'})


class LiveInputAdapter(Protocol):
    """Private adapter interface; constructing primitives registers no adapter."""
    def capabilities(self, session_id: str) -> frozenset[str]: ...
    def steer(self, session_id: str, turn_handle: str, request_id: str, text: str) -> SteeringOutcome: ...
    def interrupt(self, session_id: str, turn_handle: str, request_id: str) -> InterruptOutcome: ...
    def reconcile(self, session_id: str, request_id: str) -> Mapping[str, object]: ...


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _native(value, *, nullable=False):
    if nullable and value is None:
        return True
    try:
        return isinstance(value, str) and 1 <= len(value.encode('utf-8')) <= 1024 and '\x00' not in value
    except UnicodeError:
        return False


@dataclass(frozen=True, repr=False)
class RuntimeBinding:
    session_id: str
    runtime_generation: str
    worker_incarnation: str
    owner: ProcessIdentity
    native_identity: str
    native_turn: str | None
    account_digest: str
    workspace_digest: str
    epoch: int
    runtime_protocol: str
    protocol_version: str

    def reference(self):
        """Node-local opaque reference; native identity and paths stay private."""
        return {key: getattr(self, key) for key in
                ('session_id', 'runtime_generation', 'worker_incarnation')}


class RuntimeBindingRegistry:
    def __init__(self):
        self.owner = ProcessIdentity.current()
        self.worker_incarnation = secrets.token_hex(16)
        self._bindings = {}
        self._lock = threading.RLock()

    def bind(self, session_id, *, native_identity, account_digest, workspace_digest, epoch,
             native_turn=None, runtime_protocol='unbound', protocol_version='0'):
        generation = 'rig_' + secrets.token_hex(32)
        if (not _match(_ID, session_id) or not _native(native_identity)
                or not _native(native_turn, nullable=True) or not _match(_HEX, account_digest)
                or not _match(_HEX, workspace_digest) or type(epoch) is not int or not 0 <= epoch <= 2**53
                or self.owner.alive() is not True or not _match(_INCARNATION, self.worker_incarnation)):
            raise RuntimeInputError('invalid_runtime_binding')
        try:
            RuntimeInputCapability(False, False, runtime_protocol, protocol_version, generation)
        except RuntimeInputError:
            raise RuntimeInputError('invalid_runtime_binding') from None
        binding = RuntimeBinding(session_id, generation, self.worker_incarnation, self.owner,
            native_identity, native_turn, account_digest, workspace_digest, epoch,
            runtime_protocol, protocol_version)
        with self._lock:
            previous = self._bindings.get(session_id)
            if previous is not None and replace(binding, runtime_generation=previous.runtime_generation) == previous:
                return previous
            self._bindings[session_id] = binding
            return binding

    def current(self, session_id):
        with self._lock:
            return self._bindings.get(session_id)

    def check(self, session_id, runtime_generation, *, epoch=None):
        with self._lock:
            current = self._bindings.get(session_id)
            if current is None or current.owner.alive() is not True:
                return 'source_unavailable'
            if (current.runtime_generation != runtime_generation
                    or epoch is not None and (type(epoch) is not int or epoch != current.epoch)):
                return 'stale_runtime_generation'
            return None

    def check_binding(self, binding):
        with self._lock:
            if not isinstance(binding, RuntimeBinding):
                return 'stale_runtime_generation'
            reason = self.check(binding.session_id, binding.runtime_generation, epoch=binding.epoch)
            return reason or (None if self._bindings.get(binding.session_id) == binding else 'stale_runtime_generation')

    @contextmanager
    def locked(self, binding):
        """Pin exact binding over the short native write, never an RPC wait."""
        with self._lock:
            reason = self.check_binding(binding)
            if reason:
                raise RuntimeInputError(reason, 409)
            yield binding

    def replace_turn(self, session_id, native_turn, *, expected_generation=None):
        if not _native(native_turn, nullable=True):
            raise RuntimeInputError('invalid_runtime_binding')
        with self._lock:
            current = self._bindings.get(session_id)
            if current is None:
                raise RuntimeInputError('source_unavailable', 409)
            reason = self.check(session_id, current.runtime_generation if expected_generation is None else expected_generation)
            if reason:
                raise RuntimeInputError(reason, 409)
            replacement = replace(current, native_turn=native_turn,
                                  runtime_generation='rig_' + secrets.token_hex(32))
            self._bindings[session_id] = replacement
            return replacement


@dataclass(repr=False)
class _LaneEntry:
    binding: RuntimeBinding
    writer: OwnedLock
    pending: tuple[str, str] | None = None
    interrupt_staged: bool = False
    unknown_steer: bool = False
    outcomes: dict = field(default_factory=dict)
    children: set = field(default_factory=set)


class SessionInputLane:
    def __init__(self, registry, *, enabled=False, release_verifier=None):
        if type(enabled) is not bool:
            raise RuntimeInputError('invalid_runtime_input_gate')
        self.registry, self.enabled = registry, enabled
        self._release_verifier = release_verifier
        self._entries = {}
        self._lock = threading.RLock()

    @contextmanager
    def locked(self):
        with self._lock:
            yield

    def claim(self, binding, *, writer_lock):
        if not self.enabled:
            raise RuntimeInputError('unsupported_version', 409)
        if not isinstance(writer_lock, OwnedLock) or writer_lock.held:
            raise RuntimeInputError('invalid_writer_lock')
        with self._lock:
            reason = self.registry.check_binding(binding)
            if reason or binding.owner != ProcessIdentity.current():
                raise RuntimeInputError(reason or 'source_unavailable', 409)
            existing = self._entries.get(binding.session_id)
            if existing and existing.writer.held:
                raise RuntimeInputError('writer_busy', 409)
            try:
                writer_lock.acquire()
            except LockBusy:
                raise RuntimeInputError('writer_busy', 409) from None
            self._entries[binding.session_id] = _LaneEntry(binding, writer_lock)

    def check(self, binding):
        with self._lock:
            if not self.enabled:
                return 'unsupported_version'
            reason = self.registry.check_binding(binding)
            if reason:
                return reason
            entry = self._entries.get(binding.session_id)
            if entry is None or entry.binding != binding:
                return 'stale_runtime_generation'
            if not entry.writer.held:
                return 'source_unavailable'
            return None

    def advance_turn(self, previous, replacement, *, persist=None):
        """Advance only the same private runtime while retaining its writer.

        Persistence runs before the in-memory transition. An uncertain replace
        leaves the old lane stale against the registry and therefore blocked.
        The mailbox owner supplies persist; standalone lane fixtures omit it.
        """
        with self._lock, self.registry.locked(replacement):
            entry = self._entries.get(previous.session_id)
            if (entry is None or entry.binding != previous or not entry.writer.held
                    or previous.owner != ProcessIdentity.current()
                    or replacement.native_turn is None
                    or replace(previous, runtime_generation=replacement.runtime_generation,
                               native_turn=replacement.native_turn) != replacement):
                raise RuntimeInputError('stale_runtime_generation', 409)
            if entry.pending or entry.unknown_steer or entry.interrupt_staged or entry.children:
                raise RuntimeInputError('writer_busy', 409)
            if persist is not None:
                persist()
            entry.binding = replacement

    def writer_held(self, session_id):
        with self._lock:
            entry = self._entries.get(session_id)
            return bool(entry and entry.writer.held)

    def check_queue(self, session_id):
        with self._lock:
            entry = self._entries.get(session_id)
            if entry is None or not entry.writer.held:
                return None
            if entry.interrupt_staged:
                return 'native_interrupt_pending'
            return 'native_input_unknown' if entry.unknown_steer else 'writer_busy'

    def stage(self, binding, action, request_id):
        if not isinstance(action, str) or action not in _ACTIONS or not _match(_ID, request_id):
            raise RuntimeInputError('invalid_runtime_input_command')
        with self._lock:
            reason = self.check(binding)
            if reason:
                return reason
            entry = self._entries[binding.session_id]
            if entry.pending is not None or entry.interrupt_staged:
                return 'writer_busy'
            if entry.unknown_steer and action != 'interrupt_native_turn':
                return 'native_input_unknown'
            if binding.native_turn is None:
                return 'no_active_turn'
            if request_id in entry.outcomes:
                return 'native_input_unknown'
            entry.pending = (action, request_id)
            if action == 'interrupt_native_turn':
                entry.interrupt_staged = True
            return None

    def check_staged(self, binding, action, request_id):
        """Read-only proof that this exact mailbox item owns the write slot.

        Adapters call this at their native-write boundary after the mailbox has
        durably staged the command. It exposes no lane entry or mutable state.
        """
        if not isinstance(action, str) or action not in _ACTIONS or not _match(_ID, request_id):
            return 'invalid_runtime_input_command'
        with self._lock:
            reason = self.check(binding)
            if reason:
                return reason
            entry = self._entries.get(binding.session_id)
            if entry is None or not entry.writer.held:
                return 'source_unavailable'
            if entry.pending == (action, request_id):
                return None
            return 'writer_busy' if entry.pending is not None else 'source_unavailable'

    def abort_before_write(self, binding, action, request_id):
        with self._lock:
            entry = self._entries.get(binding.session_id)
            if not entry or entry.binding != binding or entry.pending != (action, request_id):
                raise RuntimeInputError('stale_runtime_generation', 409)
            entry.pending = None
            if action == 'interrupt_native_turn':
                entry.interrupt_staged = False

    def finish(self, binding, action, outcome):
        expected = InterruptOutcome if action == 'interrupt_native_turn' else SteeringOutcome
        if not isinstance(action, str) or action not in _ACTIONS or not isinstance(outcome, expected):
            raise RuntimeInputError('invalid_runtime_input_outcome')
        with self._lock:
            entry = self._entries.get(binding.session_id)
            if not entry or entry.binding != binding:
                raise RuntimeInputError('stale_runtime_generation', 409)
            previous = entry.outcomes.get(outcome.request_id)
            if previous is not None:
                if previous != outcome:
                    raise RuntimeInputError('runtime_input_receipt_conflict', 409)
                return
            if entry.pending != (action, outcome.request_id):
                raise RuntimeInputError('runtime_input_receipt_conflict', 409)
            entry.outcomes[outcome.request_id] = outcome
            entry.pending = None
            if action == 'steer_native_turn' and outcome.state == 'unknown':
                entry.unknown_steer = True
            if action == 'interrupt_native_turn' and outcome.state == 'rejected':
                entry.interrupt_staged = False

    def outcome(self, session_id, request_id):
        with self._lock:
            entry = self._entries.get(session_id)
            return entry.outcomes.get(request_id) if entry else None

    def release_writer(self, binding, *, completion_observed, children_complete, proof=None):
        """Release only with later family/owner proof; bare booleans never suffice.

        The default has no verifier and always keeps the writer held. N3/N8
        integration must verify exact turn, children and ownership evidence;
        native ack, process exit or a caller's boolean cannot provide proof.
        """
        if type(completion_observed) is not bool or type(children_complete) is not bool:
            raise RuntimeInputError('invalid_runtime_input_outcome')
        with self._lock:
            if self.check(binding):
                return False
            entry = self._entries[binding.session_id]
            if not completion_observed or not children_complete or entry.pending or entry.children:
                return False
            if proof is None or self._release_verifier is None:
                return False
            try:
                if self._release_verifier(binding, proof) is not True:
                    return False
            except Exception:
                return False
            entry.writer.release()
            return True


class NativeChildRegistry:
    """Opaque node-local child handles; no PID search or implicit cancellation."""
    def __init__(self, registry, lane, *, stop: Callable | None = None):
        self.registry, self.lane, self._stop = registry, lane, stop
        self._children = {}
        self._stop_outcomes = {}

    def register(self, session_id, native_child, runtime_generation):
        if not _native(native_child):
            raise RuntimeInputError('invalid_runtime_binding')
        with self.lane.locked():
            binding = self.registry.current(session_id)
            if not binding or binding.runtime_generation != runtime_generation or self.lane.check(binding):
                raise RuntimeInputError('stale_runtime_generation', 409)
            entry = self.lane._entries[session_id]
            existing = next((handle for handle, row in self._children.items()
                if row == (binding, native_child, 'active')), None)
            if existing:
                return existing
            if len(entry.children) >= 32:
                raise RuntimeInputError('writer_busy', 409)
            handle = 'nch_' + secrets.token_hex(16)
            self._children[handle] = (binding, native_child, 'active')
            entry.children.add(handle)
            return handle

    def list_children(self, session_id, limit=32):
        if type(limit) is not int or not 1 <= limit <= 32:
            raise RuntimeInputError('invalid_runtime_binding')
        with self.lane.locked():
            return tuple({'handle': handle, 'state': state}
                for handle, (binding, _, state) in self._children.items()
                if binding.session_id == session_id)[:limit]

    def _exact(self, session_id, handle, runtime_generation):
        row = self._children.get(handle)
        if row is None or row[0].session_id != session_id:
            raise RuntimeInputError('source_unavailable', 409)
        binding = row[0]
        if binding.runtime_generation != runtime_generation or self.registry.check_binding(binding):
            raise RuntimeInputError('stale_runtime_generation', 409)
        return row

    def observe_completed(self, session_id, handle, runtime_generation):
        with self.lane.locked():
            binding, native_child, _ = self._exact(session_id, handle, runtime_generation)
            self._children[handle] = (binding, native_child, 'completed')
            self.lane._entries[session_id].children.discard(handle)

    def stop_child(self, session_id, handle, expected_runtime_generation):
        with self.lane.locked():
            binding, native_child, state = self._exact(session_id, handle, expected_runtime_generation)
            previous = self._stop_outcomes.get(handle)
            if previous is not None:
                return previous
            if state == 'completed':
                raise RuntimeInputError('no_active_turn', 409)
            if self._stop is None:
                raise RuntimeInputError('unsupported_version', 409)
            if state == 'stopping':
                raise RuntimeInputError('writer_busy', 409)
            self._children[handle] = (binding, native_child, 'stopping')
            try:
                waiter = self._stop(binding, native_child)
            except Exception:
                waiter = lambda: InterruptOutcome(handle, 'unknown', 'native_input_unknown', False)
        try:
            outcome = waiter()
            if not isinstance(outcome, InterruptOutcome):
                raise ValueError('invalid_receipt')
        except Exception:
            outcome = InterruptOutcome(handle, 'unknown', 'native_input_unknown', False)
        with self.lane.locked():
            self._stop_outcomes[handle] = outcome
        return outcome
