"""Fixture-only physical request ordering and exact immutable observations.

Construction authenticates nobody. No production composition, provider parser,
execution restart or hard-budget implementation registration exists here.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from typing import Literal, Protocol

from fleet_core.delegation import (
    MAX_SAFE_INTEGER,
    DelegationError,
    opaque_reference,
    principal_reference,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json

_INT64_MAX = (1 << 63) - 1
_MAX_CAP_MS = 86_400_000
_MAX_BODY = 65_536
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_MACHINE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_UNKNOWN_CODES = frozenset({'transport_error', 'deadline', 'cancelled', 'body_limit',
    'invalid_transport_observation', 'clock_invalid'})


def _error() -> DelegationError:
    return DelegationError('invalid_delegation_request_boundary_value')


def _integer(value, minimum=0, maximum=MAX_SAFE_INTEGER):
    if type(value) is not int or not minimum <= value <= maximum:
        raise _error()


def _reference(value):
    try:
        opaque_reference(value)
    except DelegationError:
        raise _error() from None


def _digest(value):
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise _error()


def _choice(value, choices):
    if type(value) is not str or value not in choices:
        raise _error()


def _snapshot(value, kind):
    if type(value) is not kind:
        raise _error()
    try:
        return {field.name: object.__getattribute__(value, field.name) for field in fields(kind)}
    except AttributeError:
        raise _error() from None


def _hash(value, *omit):
    payload = asdict(value) if type(value) is not dict else dict(value)
    return canonical_digest({'schema_version': 1,
        **{name: item for name, item in payload.items() if name not in omit}})


def _binding(value):
    data = _snapshot(value, RequestOwnerBinding)
    for name in ('execution_ref', 'operation_ref', 'workspace_id', 'parent_task_ref',
            'source_attempt_ref', 'child_task_ref', 'attempt_ref', 'adapter_ref', 'owner_instance_ref'):
        _reference(data[name])
    try:
        principal_reference(data['owner_id'])
    except DelegationError:
        raise _error() from None
    if type(data['machine_id']) is not str or _MACHINE.fullmatch(data['machine_id']) is None:
        raise _error()
    _integer(data['adapter_revision'], 1)
    _digest(data['implementation_digest'])


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestOwnerBinding:
    execution_ref: str
    operation_ref: str
    owner_id: str
    workspace_id: str
    parent_task_ref: str
    source_attempt_ref: str
    child_task_ref: str
    attempt_ref: str
    machine_id: str
    adapter_ref: str
    adapter_revision: int
    implementation_digest: str
    owner_instance_ref: str

    def __post_init__(self):
        _binding(self)


def _start(value):
    data = _snapshot(value, CommittedExecutionStart)
    _binding(data['binding'])
    for name in ('binding_digest', 'start_receipt_digest'):
        _digest(data[name])
    _integer(data['local_active_cap_ms'], 1, _MAX_CAP_MS)
    _integer(data['time_hold_seconds'], 1)
    _reference(data['time_reservation_ref'])
    if (data['time_hold_seconds'] != (data['local_active_cap_ms'] + 999) // 1000
            or data['binding_digest'] != _hash(data['binding'])
            or data['start_receipt_digest'] != _hash(value, 'start_receipt_digest')):
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True)
class CommittedExecutionStart:
    binding: RequestOwnerBinding
    binding_digest: str
    local_active_cap_ms: int
    time_hold_seconds: int
    time_reservation_ref: str
    start_receipt_digest: str

    def __post_init__(self):
        _start(self)


def _spec(value):
    data = _snapshot(value, PhysicalRequestSpec)
    _reference(data['target_ref'])
    if type(data['body']) is not bytes or len(data['body']) > _MAX_BODY:
        raise _error()
    _integer(data['conservative_total_tokens'], 1)
    _integer(data['request_limit_ms'], 1, _MAX_CAP_MS)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class PhysicalRequestSpec:
    target_ref: str
    body: bytes
    conservative_total_tokens: int
    request_limit_ms: int

    def __post_init__(self):
        _spec(self)


def _intent(value):
    data = _snapshot(value, PhysicalRequestIntent)
    for name in ('binding_digest', 'body_sha256', 'intent_digest'):
        _digest(data[name])
    for name in ('owner_instance_ref', 'request_ref', 'target_ref'):
        _reference(data[name])
    _integer(data['ordinal'], 1, 4096)
    _integer(data['body_size'], 0, _MAX_BODY)
    _integer(data['conservative_total_tokens'], 1)
    _integer(data['request_limit_ms'], 1, _MAX_CAP_MS)
    if data['intent_digest'] != _hash(value, 'intent_digest'):
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True)
class PhysicalRequestIntent:
    binding_digest: str
    owner_instance_ref: str
    request_ref: str
    ordinal: int
    target_ref: str
    body_sha256: str
    body_size: int
    conservative_total_tokens: int
    request_limit_ms: int
    intent_digest: str

    def __post_init__(self):
        _intent(self)


def _admission(value):
    data = _snapshot(value, CommittedPhysicalAdmission)
    for name in ('execution_ref', 'owner_instance_ref', 'request_ref',
            'time_reservation_ref', 'admission_ref'):
        _reference(data[name])
    for name in ('binding_digest', 'intent_digest', 'admission_digest'):
        _digest(data[name])
    _integer(data['ordinal'], 1, 4096)
    _integer(data['conservative_total_tokens'], 1)
    _integer(data['request_count'], 1, 1)
    if data['admission_digest'] != _hash(value, 'admission_digest'):
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True)
class CommittedPhysicalAdmission:
    execution_ref: str
    binding_digest: str
    owner_instance_ref: str
    request_ref: str
    ordinal: int
    intent_digest: str
    conservative_total_tokens: int
    request_count: int
    time_reservation_ref: str
    admission_ref: str
    admission_digest: str

    def __post_init__(self):
        _admission(self)


def _claim(value):
    data = _snapshot(value, CommittedDispatchIntent)
    for name in ('execution_ref', 'request_ref', 'dispatch_fact_ref'):
        _reference(data[name])
    for name in ('admission_digest', 'dispatch_fact_digest'):
        _digest(data[name])
    _choice(data['disposition'], {'claimed', 'replay'})
    if data['dispatch_fact_digest'] != _hash(value, 'dispatch_fact_digest', 'disposition'):
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True)
class CommittedDispatchIntent:
    execution_ref: str
    request_ref: str
    admission_digest: str
    dispatch_fact_ref: str
    dispatch_fact_digest: str
    disposition: Literal['claimed', 'replay']

    def __post_init__(self):
        _claim(self)


def _fact(value):
    data = _snapshot(value, BoundaryFact)
    for name in ('execution_ref', 'owner_instance_ref', 'fact_ref'):
        _reference(data[name])
    _digest(data['binding_digest'])
    _integer(data['cumulative_active_ns'])
    _choice(data['kind'], {'no_send', 'response_closed', 'transport_unknown', 'local_egress_closed'})
    if data['kind'] == 'local_egress_closed':
        if any(data[name] is not None for name in ('request_ref', 'admission_digest', 'observation_digest', 'code')):
            raise _error()
    else:
        _reference(data['request_ref'])
        _digest(data['admission_digest'])
        if data['kind'] == 'response_closed':
            _digest(data['observation_digest'])
            if data['code'] is not None:
                raise _error()
        else:
            if data['observation_digest'] is not None:
                raise _error()
            _choice(data['code'], {'cancelled_before_transport', 'deadline_before_transport'}
                if data['kind'] == 'no_send' else _UNKNOWN_CODES)
    if len(canonical_json({'schema_version': 1, **data})) > 16_384:
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True)
class BoundaryFact:
    execution_ref: str
    binding_digest: str
    owner_instance_ref: str
    fact_ref: str
    request_ref: str | None
    admission_digest: str | None
    kind: str
    cumulative_active_ns: int
    observation_digest: str | None
    code: str | None

    def __post_init__(self):
        _fact(self)


def _receipt(value):
    data = _snapshot(value, FactAppendReceipt)
    for name in ('execution_ref', 'fact_ref'):
        _reference(data[name])
    _digest(data['fact_digest'])
    _choice(data['disposition'], {'appended', 'replay', 'incident'})
    if data['disposition'] == 'incident':
        _reference(data['incident_ref'])
    elif data['incident_ref'] is not None:
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True)
class FactAppendReceipt:
    execution_ref: str
    fact_ref: str
    fact_digest: str
    disposition: str
    incident_ref: str | None

    def __post_init__(self):
        _receipt(self)


def _observation(value):
    data = _snapshot(value, TransportObservation)
    _choice(data['end_reason'], {'response_closed', 'io_error', 'deadline', 'cancelled', 'body_limit'})
    if data['status_code'] is not None:
        _integer(data['status_code'], 100, 599)
    if data['end_reason'] == 'response_closed' and data['status_code'] is None:
        raise _error()
    if type(data['body']) is not bytes or len(data['body']) > _MAX_BODY:
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class TransportObservation:
    end_reason: str
    status_code: int | None
    body: bytes

    def __post_init__(self):
        _observation(self)


def _result(value):
    data = _snapshot(value, BoundaryResult)
    _reference(data['request_ref'])
    _choice(data['disposition'], {'not_entered', 'commit_unknown', 'send_unknown',
        'response_closed', 'evidence_unacknowledged'})
    if data['observation'] is not None:
        _observation(data['observation'])
    if data['persisted_fact_ref'] is not None:
        _reference(data['persisted_fact_ref'])
    if data['disposition'] == 'commit_unknown':
        if data['observation'] is not None or data['persisted_fact_ref'] is not None:
            raise _error()
    elif data['disposition'] == 'evidence_unacknowledged':
        if data['persisted_fact_ref'] is not None:
            raise _error()
    elif data['persisted_fact_ref'] is None:
        raise _error()
    if data['disposition'] == 'response_closed':
        if data['observation'] is None or data['observation'].end_reason != 'response_closed':
            raise _error()
    elif data['disposition'] in {'not_entered', 'send_unknown'} and data['observation'] is not None:
        raise _error()


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class BoundaryResult:
    request_ref: str
    disposition: str
    observation: TransportObservation | None
    persisted_fact_ref: str | None

    def __post_init__(self):
        _result(self)


class PhysicalLedgerPort(Protocol):
    def reserve(self, intent: PhysicalRequestIntent) -> CommittedPhysicalAdmission: ...
    def claim_dispatch(self, admission: CommittedPhysicalAdmission) -> CommittedDispatchIntent: ...
    def append(self, fact: BoundaryFact) -> FactAppendReceipt: ...


class SinglePhysicalTransport(Protocol):
    def send_once(self, spec: PhysicalRequestSpec, intent: PhysicalRequestIntent, *,
                  absolute_deadline_ns: int,
                  cancel_event: threading.Event) -> TransportObservation: ...


class PhysicalRequestBoundary:
    """Single live fixture owner; durable authority belongs to its ledger port."""

    def __init__(self, *, start: CommittedExecutionStart, ledger: PhysicalLedgerPort,
                 transport: SinglePhysicalTransport,
                 clock_ns: Callable[[], int] = time.monotonic_ns):
        _start(start)
        self._start, self._ledger, self._transport, self._clock_ns = start, ledger, transport, clock_ns
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._entry_gate = threading.Lock()
        self._cancel_event = threading.Event()
        self._pending_fact: BoundaryFact | None = None
        self._pending_payload: bytes | None = None
        self._close_receipt: FactAppendReceipt | None = None
        self._fenced = False
        self._closed = False
        self._entered = False
        self._dispatch_thread: int | None = None
        self._lock_owner_thread: int | None = None
        self._ordinal = 0
        self._last_ns = self._read_clock()
        cap_ns = start.local_active_cap_ms * 1_000_000
        if cap_ns > _INT64_MAX - self._last_ns:
            raise DelegationError('delegation_clock_invalid')
        self._origin_ns = self._last_ns
        self._deadline_ns = self._last_ns + cap_ns
        self._cumulative_ns = 0

    def _check_pid(self):
        if os.getpid() != self._pid:
            raise DelegationError('delegation_process_changed')

    def _read_clock(self) -> int:
        try:
            value = self._clock_ns()
        except Exception:  # noqa: BLE001 - fixture boundary converts all clock failures to one code
            raise DelegationError('delegation_clock_invalid') from None
        if type(value) is not int or not 0 <= value <= _INT64_MAX:
            raise DelegationError('delegation_clock_invalid')
        return value

    def _sample(self) -> int:
        try:
            value = self._read_clock()
            if value < self._last_ns or value - self._origin_ns > MAX_SAFE_INTEGER:
                raise DelegationError('delegation_clock_invalid')
        except DelegationError:
            self._fenced = True
            raise
        self._last_ns = value
        self._cumulative_ns = value - self._origin_ns
        return value

    def _fence(self, code: str = 'delegation_request_fenced'):
        self._fenced = True
        raise DelegationError(code)

    def _busy_lock(self):
        if self._lock_owner_thread == threading.get_ident():
            raise DelegationError('delegation_request_busy')
        if not self._lock.acquire(blocking=False):
            raise DelegationError('delegation_request_busy')
        self._lock_owner_thread = threading.get_ident()

    def _acquire_lock(self):
        if self._lock_owner_thread == threading.get_ident():
            raise DelegationError('delegation_request_busy')
        self._lock.acquire()
        self._lock_owner_thread = threading.get_ident()

    def _release_lock(self):
        self._lock_owner_thread = None
        self._lock.release()

    def _validate_admission(self, receipt, intent):
        _admission(receipt)
        values = _snapshot(receipt, CommittedPhysicalAdmission)
        expected = {
            'execution_ref': self._start.binding.execution_ref,
            'binding_digest': self._start.binding_digest,
            'owner_instance_ref': self._start.binding.owner_instance_ref,
            'request_ref': intent.request_ref, 'ordinal': intent.ordinal,
            'intent_digest': intent.intent_digest,
            'conservative_total_tokens': intent.conservative_total_tokens,
            'request_count': 1, 'time_reservation_ref': self._start.time_reservation_ref,
        }
        if any(values[name] != value for name, value in expected.items()):
            raise _error()
        return receipt

    def _validate_claim(self, claim, admission):
        _claim(claim)
        values = _snapshot(claim, CommittedDispatchIntent)
        if values['execution_ref'] != admission.execution_ref or values['request_ref'] != admission.request_ref:
            raise _error()
        if values['admission_digest'] != admission.admission_digest or values['disposition'] not in {'claimed', 'replay'}:
            raise _error()
        return claim

    def _validate_receipt(self, receipt, fact):
        _receipt(receipt)
        values = _snapshot(receipt, FactAppendReceipt)
        if (values['execution_ref'] != fact.execution_ref or values['fact_ref'] != fact.fact_ref
                or values['fact_digest'] != _hash(fact) or values['disposition'] not in {'appended', 'replay'}):
            raise _error()
        return receipt

    def _fact(self, *, request_ref, admission_digest, kind, code=None, observation_digest=None):
        fact_ref = 'dpf_' + uuid.uuid4().hex
        return BoundaryFact(execution_ref=self._start.binding.execution_ref,
            binding_digest=self._start.binding_digest,
            owner_instance_ref=self._start.binding.owner_instance_ref,
            fact_ref=fact_ref, request_ref=request_ref, admission_digest=admission_digest,
            kind=kind, cumulative_active_ns=self._cumulative_ns,
            observation_digest=observation_digest, code=code)

    def _append(self, fact, *, observation=None):
        payload = canonical_json({'schema_version': 1, **asdict(fact)})
        self._pending_fact = fact
        self._pending_payload = payload
        try:
            receipt = self._ledger.append(fact)
            self._validate_receipt(receipt, fact)
        except BaseException as exc:  # control exits preserve evidence before propagating
            self._fenced = True
            if not isinstance(exc, Exception):
                raise
            return BoundaryResult(request_ref=fact.request_ref or 'dpr_close',
                disposition='evidence_unacknowledged', observation=observation, persisted_fact_ref=None)
        self._pending_fact = None
        self._pending_payload = None
        return BoundaryResult(request_ref=fact.request_ref or 'dpr_close',
            disposition='response_closed' if fact.kind == 'response_closed' else
                'not_entered' if fact.kind == 'no_send' else 'send_unknown',
            observation=observation if fact.kind == 'response_closed' else None,
            persisted_fact_ref=fact.fact_ref)

    def _require_ready(self, spec):
        self._check_pid()
        try:
            _start(self._start)
        except DelegationError:
            self._fenced = True
            raise
        if type(spec) is not PhysicalRequestSpec:
            raise _error()
        _spec(spec)
        if spec.request_limit_ms > self._start.local_active_cap_ms:
            raise _error()
        if self._closed or self._fenced or self._cancel_event.is_set():
            raise DelegationError('delegation_request_fenced')
        now = self._sample()
        if now >= self._deadline_ns:
            self._fence('delegation_deadline_exceeded')
        if self._pending_fact is not None or self._entered:
            self._fence('delegation_request_fenced')
        return now

    def _unknown(self, intent, admission, code, observation=None):
        self._fenced = True
        fact = self._fact(request_ref=intent.request_ref,
            admission_digest=admission.admission_digest, kind='transport_unknown', code=code)
        return self._append(fact, observation=observation)

    def dispatch(self, spec: PhysicalRequestSpec) -> BoundaryResult:
        self._check_pid()
        self._busy_lock()
        side_effect_started = False
        try:
            self._dispatch_thread = threading.get_ident()
            self._require_ready(spec)
            ordinal = self._ordinal + 1
            if ordinal > 4096:
                self._fence('delegation_request_limit')
            request_ref = 'dpr_' + uuid.uuid4().hex
            body_sha = hashlib.sha256(spec.body).hexdigest()
            intent_values = {'binding_digest': self._start.binding_digest,
                'owner_instance_ref': self._start.binding.owner_instance_ref, 'request_ref': request_ref,
                'ordinal': ordinal, 'target_ref': spec.target_ref, 'body_sha256': body_sha,
                'body_size': len(spec.body), 'conservative_total_tokens': spec.conservative_total_tokens,
                'request_limit_ms': spec.request_limit_ms}
            intent = PhysicalRequestIntent(**intent_values, intent_digest=_hash(intent_values))
            try:
                side_effect_started = True
                admission = self._validate_admission(self._ledger.reserve(intent), intent)
            except Exception:  # noqa: BLE001 - port receipt failure is commit-unknown
                self._fenced = True
                return BoundaryResult(request_ref=request_ref, disposition='commit_unknown',
                    observation=None, persisted_fact_ref=None)
            self._ordinal = ordinal
            try:
                self._sample()
            except DelegationError:
                return self._unknown(intent, admission, 'clock_invalid')
            if self._cancel_event.is_set() or self._last_ns >= self._deadline_ns:
                code = 'cancelled_before_transport' if self._cancel_event.is_set() else 'deadline_before_transport'
                return self._append(self._fact(request_ref=request_ref,
                    admission_digest=admission.admission_digest, kind='no_send', code=code))
            try:
                claim = self._validate_claim(self._ledger.claim_dispatch(admission), admission)
            except Exception:  # noqa: BLE001 - transport failure is potentially sent
                self._fenced = True
                return BoundaryResult(request_ref=request_ref, disposition='commit_unknown',
                    observation=None, persisted_fact_ref=None)
            if claim.disposition == 'replay':
                self._fenced = True
                return BoundaryResult(request_ref=request_ref, disposition='commit_unknown',
                    observation=None, persisted_fact_ref=None)
            try:
                self._sample()
            except DelegationError:
                return self._unknown(intent, admission, 'clock_invalid')
            request_deadline = self._last_ns + spec.request_limit_ms * 1_000_000
            if request_deadline > _INT64_MAX:
                return self._unknown(intent, admission, 'clock_invalid')
            absolute_deadline = min(self._deadline_ns, request_deadline)
            # Only the final cancellation check and entry marker share this gate.
            # No ledger, clock callback or transport call runs while it is held.
            with self._entry_gate:
                if self._cancel_event.is_set() or self._last_ns >= self._deadline_ns:
                    code = ('cancelled_before_transport' if self._cancel_event.is_set()
                        else 'deadline_before_transport')
                else:
                    code = None
                    self._entered = True
            if code is not None:
                return self._append(self._fact(request_ref=request_ref,
                    admission_digest=admission.admission_digest, kind='no_send', code=code))
            try:
                observation = self._transport.send_once(spec, intent,
                    absolute_deadline_ns=absolute_deadline, cancel_event=self._cancel_event)
            except Exception:  # noqa: BLE001 - receipt failure retains immutable pending fact
                return self._unknown(intent, admission, 'transport_error')
            try:
                _observation(observation)
                self._sample()
            except DelegationError as exc:
                code = 'clock_invalid' if exc.code == 'delegation_clock_invalid' else 'invalid_transport_observation'
                return self._unknown(intent, admission, code)
            if observation.end_reason != 'response_closed':
                reason = {'io_error': 'transport_error', 'deadline': 'deadline',
                    'cancelled': 'cancelled', 'body_limit': 'body_limit'}[observation.end_reason]
                return self._unknown(intent, admission, reason)
            if self._last_ns > absolute_deadline:
                return self._unknown(intent, admission, 'deadline')
            payload_digest = _hash({'end_reason': observation.end_reason,
                'status_code': observation.status_code, 'body_sha256': hashlib.sha256(observation.body).hexdigest(),
                'body_size': len(observation.body)})
            result = self._append(self._fact(request_ref=request_ref,
                admission_digest=admission.admission_digest, kind='response_closed',
                observation_digest=payload_digest), observation=observation)
            return result
        except BaseException as exc:
            if side_effect_started or not isinstance(exc, Exception):
                self._fenced = True
            raise
        finally:
            self._entered = False
            self._dispatch_thread = None
            self._release_lock()

    def request_cancel(self) -> None:
        self._check_pid()
        with self._entry_gate:
            self._cancel_event.set()
            self._fenced = True

    def flush_pending_fact(self) -> FactAppendReceipt | None:
        self._check_pid()
        self._busy_lock()
        try:
            if self._pending_fact is None:
                return None
            fact = self._pending_fact
            if (self._pending_payload is None
                    or canonical_json({'schema_version': 1, **asdict(fact)}) != self._pending_payload):
                raise DelegationError('delegation_evidence_conflict')
            try:
                receipt = self._ledger.append(fact)
                self._validate_receipt(receipt, fact)
            except BaseException as exc:  # pending evidence survives control exits
                self._fenced = True
                if not isinstance(exc, Exception):
                    raise
                raise DelegationError('delegation_evidence_unacknowledged') from None
            self._pending_fact = None
            self._pending_payload = None
            if fact.kind == 'local_egress_closed':
                self._close_receipt = receipt
                self._closed = True
                self._fenced = True
            return receipt
        finally:
            self._release_lock()

    def close(self) -> FactAppendReceipt | None:
        self._check_pid()
        self.request_cancel()
        if self._dispatch_thread == threading.get_ident():
            raise DelegationError('delegation_request_busy')
        self._acquire_lock()
        try:
            if self._close_receipt is not None:
                return self._close_receipt
            if self._pending_fact is not None:
                raise DelegationError('delegation_evidence_unacknowledged')
            self._sample()
            fact = self._fact(request_ref=None, admission_digest=None,
                kind='local_egress_closed')
            self._pending_fact = fact
            self._pending_payload = canonical_json({'schema_version': 1, **asdict(fact)})
            try:
                receipt = self._ledger.append(fact)
                self._validate_receipt(receipt, fact)
            except BaseException as exc:  # close evidence survives control exits
                self._fenced = True
                if not isinstance(exc, Exception):
                    raise
                raise DelegationError('delegation_evidence_unacknowledged') from None
            self._pending_fact = None
            self._pending_payload = None
            self._close_receipt = receipt
            self._closed = True
            self._fenced = True
            return receipt
        finally:
            self._release_lock()
