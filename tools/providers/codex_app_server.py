"""Default-off input for an already-owned, privately proven app-server turn.

This attachment primitive does not create/resume a thread, start a turn, log in,
read an account, register a handler or publish a capability. The trusted owner
must supply independent current identity evidence; copying the expected binding
does not prove the actual native account. Native identifiers remain in memory.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import queue
import secrets
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
    validate_interrupt_payload,
    validate_steering_payload,
)
from tools.providers.codex_app_server_codec import (
    CodexAppServerError,
    CodexAppServerTransport,
)
from tools.providers.runtime_input import NativeChildRegistry, RuntimeBinding

_ACTIONS = frozenset({'steer_native_turn', 'interrupt_native_turn'})
_EVENTS = frozenset({'turn/started', 'turn/completed', 'item/started', 'item/completed', 'account/updated'})
_TERMINAL = frozenset({'completed', 'interrupted', 'failed'})
_MAX_REQUESTS = 256
_MAX_EVENTS = 128
_MAX_EVENT_BYTES = 1 << 20
_MAX_EVENT_ITEMS = 128
_MAX_EVENT_ID = 128
_INERT_ITEMS = frozenset({'userMessage', 'hookPrompt', 'agentMessage', 'functionCallOutput',
    'plan', 'reasoning', 'webSearch', 'imageView', 'sleep', 'imageGeneration',
    'enteredReviewMode', 'exitedReviewMode', 'contextCompaction'})


@dataclass(frozen=True, repr=False)
class CodexAttachmentIdentity:
    """Node-private observation from the trusted runtime owner, never a DTO."""
    thread_id: str
    turn_id: str | None
    account_digest: str
    workspace_digest: str
    protocol_version: str
    worker_incarnation: str
    runtime_generation: str

    @classmethod
    def from_binding(cls, binding):
        """Build an expected value for comparison; this is not an account probe."""
        return cls(binding.native_identity, binding.native_turn, binding.account_digest,
            binding.workspace_digest, binding.protocol_version, binding.worker_incarnation,
            binding.runtime_generation)


@dataclass(frozen=True, repr=False)
class _CompletionProof:
    binding: RuntimeBinding
    status: str


class CodexCompletionLedger:
    """Opaque exact-generation proof verifier for the original writer seam."""
    def __init__(self, registry):
        self.registry = registry
        self._proofs = {}

    def _observe(self, binding, status):
        if status not in _TERMINAL or self.registry.check_binding(binding):
            return None
        if binding.runtime_generation not in self._proofs:
            if len(self._proofs) >= _MAX_REQUESTS:
                return None
            self._proofs[binding.runtime_generation] = _CompletionProof(binding, status)
        proof = self._proofs[binding.runtime_generation]
        return proof if proof.binding == binding and proof.status == status else None

    def verify_release(self, binding, proof):
        return (isinstance(proof, _CompletionProof) and proof.binding == binding
            and self.registry.check_binding(binding) is None
            and self._proofs.get(binding.runtime_generation) is proof)

    def proof_digest(self, binding, status):
        """Stable digest for an already verified completion fact.

        The digest deliberately contains only opaque binding digests and the
        terminal status.  It never serializes the native thread/turn handle.
        """
        proof = self._proofs.get(binding.runtime_generation)
        if proof is None or proof.binding != binding or proof.status != status:
            return None
        raw = '\x00'.join((binding.session_id, binding.runtime_generation,
            binding.account_digest, binding.workspace_digest, status))
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()


@dataclass(repr=False)
class _Request:
    binding: RuntimeBinding
    fingerprint: bytes
    action: str
    request_id: str
    waiter: Callable | None = None
    outcome: SteeringOutcome | InterruptOutcome | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


def _outcome(action, request_id, state, reason):
    if action == 'interrupt_native_turn':
        return InterruptOutcome(request_id, state, reason, False)
    return SteeringOutcome(request_id, state, reason)


class CodexAppServerAdapter:
    """One owned native turn, sharing N2's lane and immutable first receipts."""
    def __init__(self, transport, *, registry, lane, binding, completion_ledger,
                 identity_probe=None, enabled=False):
        if (type(enabled) is not bool or not isinstance(transport, CodexAppServerTransport)
                or not isinstance(binding, RuntimeBinding)
                or completion_ledger.registry is not registry or lane.registry is not registry
                or identity_probe is not None and not callable(identity_probe)):
            raise RuntimeInputError('invalid_runtime_binding')
        self.transport, self.registry, self.lane = transport, registry, lane
        self.binding, self.completion_ledger = binding, completion_ledger
        self.identity_probe, self.enabled = identity_probe, enabled
        self.active_handle = 'nth_' + secrets.token_hex(16)
        self._requests = {}
        self._receipt_key = secrets.token_bytes(32)
        self._events = queue.Queue(maxsize=_MAX_EVENTS)
        self._event_bytes = 0
        self._event_lock = threading.Lock()
        self._children = NativeChildRegistry(registry, lane)
        self._child_handles = {}
        self._completion = None
        self._observation_failed = False
        self._lock = threading.RLock()
        transport.set_notification_sink(self._enqueue_notification)

    def _enqueue_notification(self, method, params):
        # Runs on the codec's separate notifier, never its reader. No lane,
        # registry, account probe or RPC is entered here. Overflow fails closed
        # in the codec and therefore cannot silently discard release evidence.
        if method not in _EVENTS:
            return
        event = self._sanitize_event(method, params)
        encoded_size = len(json.dumps(event, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        with self._event_lock:
            if self._event_bytes + encoded_size > _MAX_EVENT_BYTES:
                raise RuntimeInputError('runtime_input_record_limit', 409)
            self._events.put_nowait((method, event, encoded_size))
            self._event_bytes += encoded_size

    @staticmethod
    def _event_text(value):
        return isinstance(value, str) and 1 <= len(value.encode('utf-8')) <= _MAX_EVENT_ID

    @classmethod
    def _sanitize_event(cls, method, params):
        """Retain only bounded identity/status fields, never command text/paths."""
        if not isinstance(params, dict):
            raise TypeError('invalid_notification')
        if method == 'account/updated':
            return {}
        thread = params.get('threadId')
        if not cls._event_text(thread):
            raise TypeError('invalid_notification')
        if method == 'turn/started':
            turn = params.get('turn')
            if not isinstance(turn, dict) or not cls._event_text(turn.get('id')):
                raise TypeError('invalid_notification')
            return {'threadId': thread, 'turn': {'id': turn['id']}}
        if method == 'turn/completed':
            turn = params.get('turn')
            if (not isinstance(turn, dict) or not cls._event_text(turn.get('id'))
                    or not isinstance(turn.get('status'), str)
                    or turn['status'] not in _TERMINAL | {'inProgress'}
                    or not isinstance(turn.get('items'), list) or len(turn['items']) > _MAX_EVENT_ITEMS):
                raise TypeError('invalid_notification')
            items = [cls._sanitize_item(item) for item in turn['items']]
            result = {'threadId': thread, 'turn': {'id': turn['id'], 'status': turn['status'], 'items': items}}
            if 'itemsView' in turn:
                result['turn']['itemsView'] = turn['itemsView']
            return result
        turn_id = params.get('turnId')
        item = cls._sanitize_item(params.get('item'))
        if not cls._event_text(turn_id):
            raise TypeError('invalid_notification')
        return {'threadId': thread, 'turnId': turn_id, 'item': item}

    @classmethod
    def _sanitize_item(cls, item):
        if not isinstance(item, dict) or not cls._event_text(item.get('type')):
            raise TypeError('invalid_notification')
        kind = item['type']
        if kind in {'collabAgentToolCall', 'subAgentActivity'}:
            return {'type': kind}
        if kind != 'commandExecution':
            return {'type': kind}
        if not cls._event_text(item.get('id')) or not isinstance(item.get('status'), str):
            raise TypeError('invalid_notification')
        if item['status'] not in {'inProgress', 'completed', 'failed', 'declined'}:
            raise TypeError('invalid_notification')
        result = {'type': kind, 'id': item['id'], 'status': item['status']}
        if 'exitCode' in item:
            value = item['exitCode']
            if value is not None and type(value) is not int:
                raise TypeError('invalid_notification')
            result['exitCode'] = value
        return result

    def _eligibility(self, binding):
        if (not self.enabled or binding.runtime_protocol != 'codex-app-server'
                or binding.protocol_version != '0.160.0'):
            return 'unsupported_version'
        reason = self.registry.check_binding(binding)
        if reason:
            return reason
        reason = self.lane.check(binding)
        if reason:
            return reason
        if not self.transport.ready or self._observation_failed:
            return 'source_unavailable'
        if binding.native_turn is None or self._completion is not None:
            return 'no_active_turn'
        try:
            proof = self.identity_probe() if self.identity_probe is not None else None
        except (RuntimeError, TypeError, ValueError):  # Fail closed around caller-owned, bounded identity probes.
            proof = None
        if (not isinstance(proof, CodexAttachmentIdentity)
                or proof != CodexAttachmentIdentity.from_binding(binding)):
            return 'account_binding_unverified'
        return None

    def capabilities(self, session_id):
        with self.lane.locked(), self._lock:
            if session_id != self.binding.session_id or self._eligibility(self.binding):
                return frozenset()
            return _ACTIONS

    def _fingerprint(self, binding, action, payload):
        # Request identity records retain no plaintext. Generation and action
        # are part of the binding, so a reused request cannot target a new turn.
        raw = '\x00'.join((binding.runtime_generation, action, payload.get('text', '')))
        return hmac.new(self._receipt_key, raw.encode('utf-8'), hashlib.sha256).digest()

    def _previous(self, binding, action, payload):
        request = self._requests.get(payload['request_id'])
        if request is not None and (request.binding != binding or request.action != action
                or request.fingerprint != self._fingerprint(binding, action, payload)):
            raise RuntimeInputError('runtime_input_receipt_conflict', 409)
        return request

    def begin_dispatch(self, binding, action, payload):
        """N2 dispatch callback: bounded write now, no RPC wait under lane locks.

        The mailbox has durably recorded dispatching and staged the lane before
        entering this method. Direct callers must use steer/interrupt instead.
        """
        if action not in _ACTIONS:
            raise RuntimeInputError('invalid_runtime_input_command')
        validator = validate_steering_payload if action == 'steer_native_turn' else validate_interrupt_payload
        payload = validator(payload)
        with self.lane.locked(), self._lock:
            previous = self._previous(binding, action, payload)
            if previous is not None:
                return lambda: self._wait(previous)
            staged = self.lane.check_staged(binding, action, payload['request_id'])
            if staged:
                raise RuntimeInputError(staged, 409)
            request = _Request(binding, self._fingerprint(binding, action, payload), action, payload['request_id'])
            if binding != self.binding or payload['expected_runtime_generation'] != binding.runtime_generation:
                reason = 'stale_runtime_generation'
            else:
                reason = self._eligibility(binding)
            if len(self._requests) >= _MAX_REQUESTS:
                return lambda: _outcome(action, payload['request_id'], 'rejected', 'writer_busy')
            self._requests[request.request_id] = request
            if reason:
                request.outcome = _outcome(action, request.request_id, 'rejected', reason)
                return lambda: self._wait(request)
            try:
                with self.registry.locked(binding):
                    if action == 'steer_native_turn':
                        request.waiter = self.transport.begin_steer(binding.native_identity,
                            binding.native_turn, payload['text'])
                    else:
                        request.waiter = self.transport.begin_interrupt(binding.native_identity, binding.native_turn)
            except RuntimeInputError as exc:
                request.outcome = _outcome(action, request.request_id, 'rejected', exc.code)
            except CodexAppServerError as exc:
                # Only a proven zero-byte pre-write failure is a rejection.
                # Generic native errors may not prove non-application.
                before = exc.phase == 'before_write' and exc.bytes_written == 0
                request.outcome = _outcome(action, request.request_id,
                    'rejected' if before else 'unknown',
                    'source_unavailable' if before else 'native_input_unknown')
            return lambda: self._wait(request)

    def _wait(self, request):
        with request.lock:
            if request.outcome is None:
                try:
                    request.waiter()
                    result = _outcome(request.action, request.request_id, 'accepted', 'native_ack')
                except CodexAppServerError:
                    result = _outcome(request.action, request.request_id, 'unknown', 'native_input_unknown')
                except (RuntimeError, TypeError, ValueError):  # A malformed waiter cannot prove native non-application.
                    result = _outcome(request.action, request.request_id, 'unknown', 'native_input_unknown')
                request.outcome = result
            return request.outcome

    def _first_receipt(self, request):
        # A mailbox deadline can durably choose unknown while a native ACK is
        # still in flight. Its original lane receipt wins over a later ACK.
        return self.lane.outcome(request.binding.session_id, request.request_id) or request.outcome

    def _input(self, session_id, turn_handle, request_id, *, action, text=None):
        binding = self.binding
        payload = {'request_id': request_id, 'expected_runtime_generation': binding.runtime_generation}
        if action == 'steer_native_turn':
            payload['text'] = text
            validate_steering_payload(payload)
        else:
            validate_interrupt_payload(payload)
        with self.lane.locked(), self._lock:
            if session_id != binding.session_id:
                return _outcome(action, request_id, 'rejected', 'source_unavailable')
            if turn_handle != self.active_handle:
                return _outcome(action, request_id, 'rejected', 'stale_turn')
            previous = self._previous(binding, action, payload)
            if previous is None:
                reason = self._eligibility(binding)
                if reason:
                    return _outcome(action, request_id, 'rejected', reason)
                reason = self.lane.stage(binding, action, request_id)
                if reason:
                    return _outcome(action, request_id, 'rejected', reason)
            waiter = self.begin_dispatch(binding, action, payload)
        outcome = waiter()
        with self.lane.locked():
            original = self.lane.outcome(binding.session_id, request_id)
            if original is None:
                self.lane.finish(binding, action, outcome)
            return original or outcome

    def steer(self, session_id, turn_handle, request_id, text):
        return self._input(session_id, turn_handle, request_id, action='steer_native_turn', text=text)

    def interrupt(self, session_id, turn_handle, request_id):
        return self._input(session_id, turn_handle, request_id, action='interrupt_native_turn')

    def _observe_item(self, item, completed):
        if not isinstance(item, dict):
            raise TypeError('invalid_notification')
        if item.get('type') not in _INERT_ITEMS | {'commandExecution'}:
            # There is no proven child-thread lifecycle in this slice. Do not
            # confuse a collab tool-call ACK with the spawned child's exit.
            self._observation_failed = True
            return
        if item.get('type') != 'commandExecution':
            return
        native = item.get('id')
        if not isinstance(native, str) or not native or len(native.encode('utf-8')) > 1024:
            raise TypeError('invalid_notification')
        handle = self._child_handles.get(native)
        if handle is None:
            handle = self._children.register(self.binding.session_id, native, self.binding.runtime_generation)
            self._child_handles[native] = handle
        # A displayed final command item without an exit code is not exact
        # underlying completion proof (for example a background PTY handle).
        if completed and item.get('status') in {'completed', 'failed'} and type(item.get('exitCode')) is int:
            self._children.observe_completed(self.binding.session_id, handle, self.binding.runtime_generation)

    def _observe(self, method, params):
        binding = self.binding
        if method == 'account/updated':
            self.registry.replace_turn(binding.session_id, binding.native_turn,
                expected_generation=binding.runtime_generation)
            self._observation_failed = True
            return
        if params.get('threadId') != binding.native_identity:
            return
        if method in {'item/started', 'item/completed'}:
            if params.get('turnId') == binding.native_turn:
                self._observe_item(params.get('item'), method == 'item/completed')
            return
        turn = params.get('turn')
        if not isinstance(turn, dict):
            raise TypeError()
        if turn.get('id') != binding.native_turn:
            if method == 'turn/started':
                # A newly observed active turn must invalidate the old
                # generation; the lane stays blocked until durable adoption.
                self.registry.replace_turn(binding.session_id, turn.get('id'),
                    expected_generation=binding.runtime_generation)
                self._observation_failed = True
            return
        if method == 'turn/completed':
            if (turn.get('status') not in _TERMINAL or not isinstance(turn.get('items'), list)
                    or turn.get('itemsView', 'full') != 'full'):
                raise ValueError()
            for item in turn['items']:
                self._observe_item(item, True)
            status = turn['status']
            if self._completion is not None and self._completion != status:
                raise ValueError()
            self._completion = status

    def poll_events(self):
        """Consume bounded private evidence outside the codec's reader thread."""
        observed = 0
        with self.lane.locked(), self._lock:
            while observed < _MAX_EVENTS:
                try:
                    method, params, encoded_size = self._events.get_nowait()
                except queue.Empty:
                    break
                observed += 1
                try:
                    if self.registry.check_binding(self.binding) is None:
                        self._observe(method, params)
                except (RuntimeError, TypeError, ValueError):  # Malformed, stale or conflicting evidence cannot release a writer.
                    self._observation_failed = True
                finally:
                    with self._event_lock:
                        self._event_bytes = max(0, self._event_bytes - encoded_size)
                    self._events.task_done()
            if self._completion and not self._observation_failed and self.transport.ready:
                proof = self.completion_ledger._observe(self.binding, self._completion)
                self.lane.release_writer(self.binding, completion_observed=True,
                    children_complete=all(row['state'] == 'completed' for row in self.list_children()), proof=proof)
        return observed

    def list_children(self):
        return self._children.list_children(self.binding.session_id)

    def reconcile(self, session_id, request_id):
        """Read only original receipt/evidence; never dispatch, retry or fallback."""
        with self.lane.locked(), self._lock:
            request = self._requests.get(request_id)
            if session_id != self.binding.session_id or request is None or request.outcome is None:
                raise RuntimeInputError('source_unavailable', 409)
            exact = request.binding == self.binding and not self._observation_failed
            return {'receipt': asdict(self._first_receipt(request)),
                'completion_observed': bool(exact and self._completion),
                'completion_status': self._completion if exact else None,
                'writer_released': not self.lane.writer_held(session_id)}

    def completion_snapshot(self, session_id, request_id):
        """Read-only exact completion fact for the owner publisher.

        This does not consume notifications or call ``_observe``.  A proof is
        returned only after the original ledger verified the exact generation,
        foreground terminal event, all children, and writer release.
        """
        with self.lane.locked(), self._lock:
            binding = self.binding
            status = self._completion
            request = self._requests.get(request_id)
            entry = self.lane._entries.get(session_id)
            if (session_id != binding.session_id or request is None
                    or request.binding != binding or entry is None
                    or entry.binding != binding or entry.pending or entry.children
                    or type(self.completion_ledger) is not CodexCompletionLedger
                    or self.completion_ledger.registry is not self.registry
                    or self.lane.registry is not self.registry
                    or self._children.registry is not self.registry or self._children.lane is not self.lane
                    or status not in _TERMINAL or self._observation_failed
                    or self.registry.check_binding(binding)
                    or self.completion_ledger.verify_release(
                        binding, self.completion_ledger._proofs.get(binding.runtime_generation)) is not True):
                return None
            children = self.list_children()
            if any(row['state'] != 'completed' for row in children):
                return None
            if self.lane.writer_held(binding.session_id):
                return None
            digest = self.completion_ledger.proof_digest(binding, status)
            if digest is None:
                return None
            return {'status': status, 'proof_digest': digest,
                'foreground_ended': True, 'writer_released': True,
                'children_released': True}
