"""Fixture-only single physical dispatch ownership; no production permit."""
from __future__ import annotations

import hashlib
import inspect
from dataclasses import asdict, fields
from pathlib import Path
from threading import Event, Lock, Thread, get_ident

import pytest

from fleet_core.delegation import MAX_SAFE_INTEGER, DelegationError
from fleet_core.delegation_request_boundary import (
    BoundaryFact,
    BoundaryResult,
    CommittedDispatchIntent,
    CommittedExecutionStart,
    CommittedPhysicalAdmission,
    FactAppendReceipt,
    PhysicalRequestBoundary,
    PhysicalRequestIntent,
    PhysicalRequestSpec,
    RequestOwnerBinding,
    TransportObservation,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json


def digest(value, *omit):
    payload = asdict(value) if not isinstance(value, dict) else dict(value)
    if type(payload.get('binding')) is RequestOwnerBinding:
        payload['binding'] = asdict(payload['binding'])
    return canonical_digest({'schema_version': 1,
        **{key: item for key, item in payload.items() if key not in omit}})


def binding():
    return RequestOwnerBinding(execution_ref='execution', operation_ref='operation',
        owner_id='owner@example.test', workspace_id='workspace', parent_task_ref='parent',
        source_attempt_ref='source-attempt', child_task_ref='child', attempt_ref='attempt',
        machine_id='fixture-machine', adapter_ref='fixture-adapter', adapter_revision=1,
        implementation_digest='a' * 64, owner_instance_ref='fixture-owner')


def start(cap_ms=1001):
    original = binding()
    values = {'binding': original, 'binding_digest': digest(original), 'local_active_cap_ms': cap_ms,
        'time_hold_seconds': (cap_ms + 999) // 1000, 'time_reservation_ref': 'fixture-time'}
    return CommittedExecutionStart(**values, start_receipt_digest=digest(values))


def spec(tokens=7, request_limit_ms=1000):
    return PhysicalRequestSpec(target_ref='fixture-target', body=b'private-request-body',
        conservative_total_tokens=tokens, request_limit_ms=request_limit_ms)


MISSING = object()


def forge(value, field, item):
    """Malformed frozen snapshot without trusting past construction."""
    result = object.__new__(type(value))
    for declared in fields(value):
        if declared.name != field:
            object.__setattr__(result, declared.name, getattr(value, declared.name))
    if item is not MISSING:
        object.__setattr__(result, field, item)
    return result


class Clock:
    def __init__(self, now=10_000_000_000):
        self.now = now

    def __call__(self):
        return self.now


class Ledger:
    """Explicit fixture commits/holds/replay; not a production store."""

    def __init__(self, original, clock, events):
        self.original, self.clock, self.events = original, clock, events
        self.intents, self.admissions, self.claims, self.facts = {}, {}, {}, {}
        self.append_attempts = []
        self.tokens = self.requests = 0
        self.time_hold_seconds = original.time_hold_seconds
        self.fail = None
        self.reserve_hook = self.claim_hook = self.append_hook = None
        self.admission_mutation = self.claim_mutation = self.receipt_mutation = None

    def reserve(self, intent):
        self.events.append('reserve.begin')
        if self.fail == 'reserve.before':
            raise OSError('private-ledger-error')
        if intent.request_ref in self.admissions:
            return self.admissions[intent.request_ref]
        self.intents[intent.request_ref] = intent
        values = {'execution_ref': self.original.binding.execution_ref,
            'binding_digest': intent.binding_digest, 'owner_instance_ref': intent.owner_instance_ref,
            'request_ref': intent.request_ref, 'ordinal': intent.ordinal, 'intent_digest': intent.intent_digest,
            'conservative_total_tokens': intent.conservative_total_tokens, 'request_count': 1,
            'time_reservation_ref': self.original.time_reservation_ref,
            'admission_ref': 'fixture-admission-' + str(intent.ordinal)}
        admission = CommittedPhysicalAdmission(**values, admission_digest=digest(values))
        self.admissions[intent.request_ref] = admission
        self.tokens += intent.conservative_total_tokens
        self.requests += 1
        self.events.append('reserve.commit')
        if self.reserve_hook:
            self.reserve_hook()
        if self.fail == 'reserve.after':
            raise OSError('private-ledger-error')
        return self.admission_mutation(admission) if self.admission_mutation else admission

    def claim_dispatch(self, admission):
        self.events.append('claim.begin')
        values = {'execution_ref': admission.execution_ref, 'request_ref': admission.request_ref,
            'admission_digest': admission.admission_digest,
            'dispatch_fact_ref': 'fixture-dispatch-' + str(admission.ordinal)}
        if self.fail == 'claim.before':
            raise OSError('private-ledger-error')
        replay = admission.request_ref in self.claims
        claim = CommittedDispatchIntent(**values, dispatch_fact_digest=digest(values),
            disposition='replay' if replay else 'claimed')
        self.claims[admission.request_ref] = claim
        self.events.append('claim.commit')
        if self.claim_hook:
            self.claim_hook()
        if self.fail == 'claim.after':
            raise OSError('private-ledger-error')
        return self.claim_mutation(claim) if self.claim_mutation else claim

    def append(self, fact):
        self.events.append('append.begin')
        frozen = canonical_json({'schema_version': 1, **asdict(fact)})
        self.append_attempts.append((fact.fact_ref, frozen))
        if self.append_hook:
            self.append_hook(fact)
        if self.fail == 'append.before':
            raise OSError('private-append-error')
        previous = self.facts.get(fact.fact_ref)
        if previous is None:
            self.facts[fact.fact_ref] = fact
            if fact.kind == 'no_send':
                self.tokens -= self.admissions[fact.request_ref].conservative_total_tokens
                self.requests -= 1
        else:
            assert canonical_json({'schema_version': 1, **asdict(previous)}) == frozen
        self.events.append('append.commit')
        if self.fail == 'append.after':
            raise OSError('private-append-error')
        receipt = FactAppendReceipt(execution_ref=fact.execution_ref, fact_ref=fact.fact_ref,
            fact_digest=digest(fact), disposition='replay' if previous else 'appended', incident_ref=None)
        return self.receipt_mutation(receipt) if self.receipt_mutation else receipt


class Transport:
    def __init__(self, clock, events):
        self.clock, self.events = clock, events
        self.calls = []
        self.closed_count = 0
        self.hook = self.error = None
        self.observation = TransportObservation(end_reason='response_closed', status_code=200, body=b'{}')

    def send_once(self, request, intent, *, absolute_deadline_ns, cancel_event):
        self.calls.append((request, intent, absolute_deadline_ns, cancel_event))
        self.events.append('send.once')
        try:
            if self.hook:
                self.hook(cancel_event)
            if self.error:
                raise self.error
            return self.observation
        finally:
            self.closed_count += 1
            self.events.append('response.close')


def owner(cap_ms=1001, clock=None):
    clock = Clock() if clock is None else clock
    original, events = start(cap_ms), []
    ledger, transport = Ledger(original, clock, events), Transport(clock, events)
    boundary = PhysicalRequestBoundary(start=original, ledger=ledger, transport=transport, clock_ns=clock)
    return boundary, ledger, transport, clock


def assert_refuses(boundary, code=None):
    with pytest.raises(DelegationError) as caught:
        boundary.dispatch(spec())
    if code:
        assert caught.value.code == code
    assert 'private-' not in str(caught.value)


def test_reserve_and_claim_commit_before_one_transport_entry():
    boundary, ledger, transport, _ = owner()
    result = boundary.dispatch(spec())
    assert ledger.events == ['reserve.begin', 'reserve.commit', 'claim.begin', 'claim.commit',
        'send.once', 'response.close', 'append.begin', 'append.commit']
    assert len(transport.calls) == transport.closed_count == 1
    assert result.disposition == 'response_closed' and result.observation.body == b'{}'
    assert result.persisted_fact_ref in ledger.facts
    assert ledger.tokens == 7 and ledger.requests == 1 and ledger.time_hold_seconds == 2
    intent = next(iter(ledger.intents.values()))
    assert intent.request_ref.startswith('dpr_') and intent.ordinal == 1
    assert intent.body_sha256 == hashlib.sha256(spec().body).hexdigest()
    assert intent.intent_digest == digest(intent, 'intent_digest')
    assert {fact.kind for fact in ledger.facts.values()} == {'response_closed'}


@pytest.mark.parametrize('failure', ['reserve.before', 'reserve.after', 'claim.before', 'claim.after'])
def test_ambiguous_reserve_or_claim_ack_never_sends(failure):
    boundary, ledger, transport, _ = owner()
    ledger.fail = failure
    result = boundary.dispatch(spec())
    assert result.disposition == 'commit_unknown'
    assert result.observation is result.persisted_fact_ref is None
    assert not transport.calls
    assert len(ledger.admissions) == (0 if failure == 'reserve.before' else 1)
    assert len(ledger.claims) == (1 if failure == 'claim.after' else 0)
    assert_refuses(boundary)


@pytest.mark.parametrize('field,value', [
    ('execution_ref', 'other'), ('binding_digest', 'b' * 64), ('owner_instance_ref', 'other'),
    ('request_ref', 'other'), ('ordinal', 2), ('intent_digest', 'b' * 64),
    ('conservative_total_tokens', 8), ('request_count', 0), ('time_reservation_ref', 'other'),
    ('admission_ref', MISSING), ('admission_digest', 'b' * 64),
])
def test_admission_receipt_mismatch_fences_before_send(field, value):
    boundary, ledger, transport, _ = owner()
    ledger.admission_mutation = lambda receipt: forge(receipt, field, value)
    assert boundary.dispatch(spec()).disposition == 'commit_unknown'
    assert not transport.calls
    assert_refuses(boundary)


@pytest.mark.parametrize('field,value', [
    ('execution_ref', 'other'), ('request_ref', 'other'), ('admission_digest', 'b' * 64),
    ('dispatch_fact_ref', MISSING), ('dispatch_fact_digest', 'b' * 64), ('disposition', 'replay'),
])
def test_claim_receipt_mismatch_or_replay_never_enters_transport(field, value):
    boundary, ledger, transport, _ = owner()
    ledger.claim_mutation = lambda receipt: forge(receipt, field, value)
    assert boundary.dispatch(spec()).disposition == 'commit_unknown'
    assert not transport.calls
    assert_refuses(boundary)


class Integer(int):
    pass


class Text(str):
    pass


class HostileEquality:
    def __eq__(self, other):
        raise AssertionError('custom equality must not run')


@pytest.mark.parametrize('field,value', [
    ('target_ref', Text('target')), ('target_ref', '\ud800'), ('target_ref', HostileEquality()),
    ('body', bytearray(b'body')), ('body', b'x' * 65537), ('body', MISSING),
    ('conservative_total_tokens', True), ('conservative_total_tokens', 1.0),
    ('conservative_total_tokens', Integer(1)), ('conservative_total_tokens', 2 ** 10000),
    ('request_limit_ms', 0), ('request_limit_ms', 1002),
])
def test_exact_spec_revalidated_before_port_side_effect(field, value):
    boundary, ledger, transport, _ = owner()
    with pytest.raises(DelegationError):
        boundary.dispatch(forge(spec(), field, value))
    assert not ledger.events and not transport.calls
    assert boundary.dispatch(spec()).disposition == 'response_closed'


@pytest.mark.parametrize('field,value', [
    ('adapter_revision', True), ('machine_id', 'bad/machine'),
    ('owner_id', '\ud800'), ('implementation_digest', 'A' * 64), ('attempt_ref', MISSING),
])
def test_nested_start_revalidated_at_consumption(field, value):
    boundary, ledger, transport, _ = owner()
    object.__setattr__(ledger.original, 'binding', forge(ledger.original.binding, field, value))
    assert_refuses(boundary)
    assert not ledger.events and not transport.calls


@pytest.mark.parametrize('phase', ['reserve', 'claim'])
@pytest.mark.parametrize('reason', ['cancel', 'deadline'])
def test_cancel_or_deadline_before_transport_appends_no_send(phase, reason):
    boundary, ledger, transport, clock = owner()
    def interrupt():
        if reason == 'cancel':
            boundary.request_cancel()
        else:
            clock.now += 1_001_000_000
    setattr(ledger, phase + '_hook', interrupt)
    result = boundary.dispatch(spec())
    assert result.disposition == 'not_entered' and not transport.calls
    fact = ledger.facts[result.persisted_fact_ref]
    assert fact.kind == 'no_send' and fact.observation_digest is None
    assert fact.code == ('cancelled_before_transport' if reason == 'cancel' else 'deadline_before_transport')
    assert ledger.tokens == ledger.requests == 0 and ledger.time_hold_seconds == 2
    assert_refuses(boundary)


@pytest.mark.parametrize('failure', [OSError('private-dns'), ConnectionError('private-tls'),
    TimeoutError('private-timeout'), ValueError('private-malformed')])
def test_every_entered_exception_is_unknown_and_never_retried(failure):
    boundary, ledger, transport, _ = owner()
    transport.error = failure
    assert boundary.dispatch(spec()).disposition == 'send_unknown'
    assert len(transport.calls) == transport.closed_count == 1
    assert {fact.kind for fact in ledger.facts.values()} == {'transport_unknown'}
    assert ledger.tokens == 7 and ledger.requests == 1
    assert 'private-' not in repr(tuple(ledger.facts.values()))
    assert_refuses(boundary)


@pytest.mark.parametrize('reason', ['io_error', 'deadline', 'cancelled', 'body_limit'])
def test_nonterminal_transport_observation_keeps_full_hold(reason):
    boundary, ledger, transport, _ = owner()
    transport.observation = TransportObservation(end_reason=reason, status_code=None, body=b'')
    assert boundary.dispatch(spec()).disposition == 'send_unknown'
    assert ledger.tokens == 7 and ledger.requests == 1
    assert_refuses(boundary)


@pytest.mark.parametrize('field,value', [('body', b'x' * 65537), ('body', MISSING),
    ('status_code', True), ('status_code', 600), ('end_reason', HostileEquality())])
def test_invalid_observation_is_unknown_not_no_send(field, value):
    boundary, ledger, transport, _ = owner()
    transport.observation = forge(transport.observation, field, value)
    assert boundary.dispatch(spec()).disposition == 'send_unknown'
    assert len(transport.calls) == 1 and ledger.tokens == 7
    assert next(iter(ledger.facts.values())).code == 'invalid_transport_observation'


@pytest.mark.parametrize('status', [301, 307, 400, 429, 500, 503])
def test_status_and_error_body_never_retry_or_become_final_usage(status):
    boundary, ledger, transport, _ = owner()
    transport.observation = TransportObservation(end_reason='response_closed', status_code=status,
        body=b'{"usage":{"total_tokens":0},"error":"private-provider"}')
    assert boundary.dispatch(spec()).disposition == 'response_closed'
    assert len(transport.calls) == 1 and ledger.tokens == 7 and ledger.requests == 1
    assert {fact.kind for fact in ledger.facts.values()} == {'response_closed'}
    assert 'private-provider' not in repr(tuple(ledger.facts.values()))


def test_one_absolute_deadline_covers_ports_and_sequential_requests():
    boundary, ledger, transport, clock = owner()
    origin = clock.now
    ledger.reserve_hook = lambda: setattr(clock, 'now', clock.now + 100_000_000)
    ledger.claim_hook = lambda: setattr(clock, 'now', clock.now + 100_000_000)
    transport.hook = lambda event: setattr(clock, 'now', clock.now + 50_000_000)
    boundary.dispatch(spec(request_limit_ms=500))
    boundary.dispatch(spec(request_limit_ms=1000))
    assert [call[2] for call in transport.calls] == [origin + 700_000_000, origin + 1_001_000_000]
    assert [call[1].ordinal for call in transport.calls] == [1, 2]
    assert transport.calls[0][3] is transport.calls[1][3]
    assert type(transport.calls[0][3]) is Event
    assert ledger.time_hold_seconds == 2
    clock.now = origin + 1_001_000_000
    assert_refuses(boundary)
    assert len(transport.calls) == 2


@pytest.mark.parametrize('elapsed', [0, 1, 999_999_999, 1_000_000_000, 1_000_000_001])
def test_cumulative_active_nanoseconds_preserved_without_per_request_rounding(elapsed):
    boundary, ledger, transport, clock = owner(cap_ms=2001)
    origin = clock.now
    transport.hook = lambda event: setattr(clock, 'now', origin + elapsed)
    boundary.dispatch(spec())
    fact = next(iter(ledger.facts.values()))
    assert fact.cumulative_active_ns == elapsed and ledger.time_hold_seconds == 3
    receipt = boundary.close()
    assert ledger.facts[receipt.fact_ref].cumulative_active_ns == elapsed


@pytest.mark.parametrize('clock_value', [True, 1.0, Integer(1), -1, 2 ** 63,
    (2 ** 63) - 1 - 100_000_000])
def test_clock_type_and_absolute_deadline_overflow_reject_at_construction(clock_value):
    with pytest.raises(DelegationError):
        owner(clock=Clock(clock_value))


@pytest.mark.parametrize('violation', ['regress', 'huge', 'bool', 'cumulative_overflow'])
def test_clock_violation_fences_before_new_reservation(violation):
    boundary, ledger, transport, clock = owner()
    clock.now = {'regress': clock.now - 1, 'huge': 2 ** 63,
        'bool': True, 'cumulative_overflow': clock.now + MAX_SAFE_INTEGER + 1}[violation]
    assert_refuses(boundary)
    assert not ledger.events and not transport.calls


def test_clock_exception_at_later_boundary_is_bounded_and_no_send():
    clock = Clock()
    boundary, ledger, transport, _ = owner(clock=clock)
    def broken():
        raise OSError('private-clock')
    clock.__class__ = type('BrokenClock', (Clock,), {'__call__': lambda self: broken()})
    assert_refuses(boundary)
    assert not ledger.events and not transport.calls


def test_clock_violation_after_transport_preserves_last_trusted_sample_and_unknown():
    boundary, ledger, transport, clock = owner()
    transport.hook = lambda event: setattr(clock, 'now', clock.now - 1)
    assert boundary.dispatch(spec()).disposition == 'send_unknown'
    fact = next(iter(ledger.facts.values()))
    assert fact.kind == 'transport_unknown' and fact.code == 'clock_invalid'
    assert fact.cumulative_active_ns == 0 and ledger.tokens == 7


def test_clock_regression_remains_fenced_after_clock_recovers():
    boundary, ledger, transport, clock = owner()
    origin = clock.now
    clock.now -= 1
    assert_refuses(boundary)
    clock.now = origin + 1
    assert_refuses(boundary)
    assert not ledger.events and not transport.calls


@pytest.mark.parametrize('method', ['dispatch', 'request_cancel', 'flush_pending_fact', 'close'])
def test_pid_fork_rejects_before_any_port_or_lock(monkeypatch, method):
    boundary, ledger, transport, _ = owner()
    import fleet_core.delegation_request_boundary as module
    real = module.os.getpid()
    monkeypatch.setattr(module.os, 'getpid', lambda: real + 1)
    with pytest.raises(DelegationError):
        getattr(boundary, method)(spec()) if method == 'dispatch' else getattr(boundary, method)()
    assert not ledger.events and not transport.calls


@pytest.mark.parametrize('failure', ['append.before', 'append.after'])
def test_unacknowledged_fact_only_allows_exact_fact_replay(failure):
    boundary, ledger, transport, _ = owner()
    ledger.fail = failure
    assert boundary.dispatch(spec()).disposition == 'evidence_unacknowledged'
    assert_refuses(boundary)
    with pytest.raises(DelegationError):
        boundary.close()
    ledger.fail = None
    receipt = boundary.flush_pending_fact()
    assert receipt.disposition == ('replay' if failure == 'append.after' else 'appended')
    assert len(transport.calls) == 1
    assert ledger.append_attempts[0] == ledger.append_attempts[1]
    assert boundary.flush_pending_fact() is None
    assert_refuses(boundary)
    assert boundary.close() is not None


def test_pending_fact_tamper_refuses_before_replay_side_effect():
    boundary, ledger, transport, _ = owner()
    ledger.fail = 'append.after'
    assert boundary.dispatch(spec()).disposition == 'evidence_unacknowledged'
    fact = next(iter(ledger.facts.values()))
    object.__setattr__(fact, 'cumulative_active_ns', 1)
    ledger.fail = None
    attempts = len(ledger.append_attempts)
    with pytest.raises(DelegationError) as caught:
        boundary.flush_pending_fact()
    assert caught.value.code == 'delegation_evidence_conflict'
    assert len(ledger.append_attempts) == attempts and len(transport.calls) == 1


def test_close_ack_loss_flushes_same_fact_and_then_close_is_idempotent():
    boundary, ledger, transport, _ = owner()
    ledger.fail = 'append.after'
    with pytest.raises(DelegationError):
        boundary.close()
    ledger.fail = None
    receipt = boundary.flush_pending_fact()
    assert receipt.disposition == 'replay'
    assert boundary.close() is receipt
    assert len(ledger.facts) == 1 and ledger.append_attempts[0] == ledger.append_attempts[1]
    assert not transport.calls


@pytest.mark.parametrize('field,value', [('execution_ref', 'other'), ('fact_ref', 'other'),
    ('fact_digest', 'b' * 64), ('disposition', HostileEquality()), ('incident_ref', MISSING)])
def test_invalid_append_receipt_preserves_immutable_pending(field, value):
    boundary, ledger, transport, _ = owner()
    ledger.receipt_mutation = lambda receipt: forge(receipt, field, value)
    assert boundary.dispatch(spec()).disposition == 'evidence_unacknowledged'
    ledger.receipt_mutation = None
    assert boundary.flush_pending_fact().disposition == 'replay'
    assert len(transport.calls) == 1 and ledger.append_attempts[0] == ledger.append_attempts[1]


def test_concurrent_and_reentrant_dispatch_refuse_before_reserve():
    boundary, ledger, transport, _ = owner()
    entered, release = Event(), Event()
    results, errors = [], []
    def hold(event):
        assert_refuses(boundary, 'delegation_request_busy')
        entered.set()
        assert release.wait(2)
    transport.hook = hold
    def run():
        try:
            results.append(boundary.dispatch(spec()))
        except RuntimeError as exc:
            errors.append(exc)
    thread = Thread(target=run)
    thread.start()
    try:
        assert entered.wait(2)
        assert_refuses(boundary, 'delegation_request_busy')
        assert len(ledger.admissions) == 1
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive() and not errors
    assert results[0].disposition == 'response_closed' and len(transport.calls) == 1


def test_close_signals_same_event_waits_for_owner_and_is_idempotent():
    boundary, ledger, transport, _ = owner()
    entered, finish, closed = Event(), Event(), Event()
    errors, receipts = [], []
    def wait_cancel(cancel_event):
        entered.set()
        assert cancel_event.wait(2)
        assert finish.wait(2)
    transport.hook = wait_cancel
    transport.observation = TransportObservation(end_reason='cancelled', status_code=None, body=b'')
    def send():
        try:
            boundary.dispatch(spec())
        except RuntimeError as exc:
            errors.append(exc)
    def close():
        try:
            receipts.append(boundary.close())
        except RuntimeError as exc:
            errors.append(exc)
        finally:
            closed.set()
    sender, closer = Thread(target=send), Thread(target=close)
    sender.start()
    try:
        assert entered.wait(2)
        closer.start()
        assert transport.calls[0][3].wait(2)
        assert not closed.is_set()
    finally:
        finish.set()
        sender.join(3)
        if closer.ident:
            closer.join(3)
    assert not sender.is_alive() and not closer.is_alive() and not errors
    receipt = receipts[0]
    assert boundary.close() is receipt
    assert ledger.facts[receipt.fact_ref].kind == 'local_egress_closed'
    assert len(transport.calls) == 1 and transport.closed_count == 1
    assert {fact.kind for fact in ledger.facts.values()} == {'transport_unknown', 'local_egress_closed'}
    assert_refuses(boundary)


def test_reentrant_close_fails_finitely_instead_of_deadlocking():
    boundary, _ledger, transport, _ = owner()
    def reenter(event):
        with pytest.raises(DelegationError) as caught:
            boundary.close()
        assert caught.value.code == 'delegation_request_busy'
    transport.hook = reenter
    boundary.dispatch(spec())
    assert len(transport.calls) == 1


def _join_reentrant_probe(thread, boundary):
    """Keep a pre-fix deadlock probe bounded and clean up its held fixture lock."""
    thread.join(0.35)
    finished = not thread.is_alive()
    if not finished:
        # The pre-fix implementation has no owner guard, so release its test-only
        # primitive lock after the bounded join to let the daemon probe unwind.
        boundary._lock.release()
        thread.join(0.35)
    assert not thread.is_alive()
    assert finished, 'reentrant callback exceeded the bounded owner wait'


def test_close_append_callback_reentrant_close_is_bounded():
    boundary, ledger, transport, _ = owner()
    nested = []
    outcome = []

    def append_hook(_fact):
        try:
            boundary.close()
        except DelegationError as exc:
            nested.append(exc.code)
        else:
            nested.append('returned')

    ledger.append_hook = append_hook

    def run():
        try:
            outcome.append(('receipt', boundary.close()))
        except BaseException as exc:  # noqa: BLE001 - surface bounded probe failures
            outcome.append(('error', type(exc).__name__, getattr(exc, 'code', None)))

    worker = Thread(target=run, daemon=True)
    worker.start()
    _join_reentrant_probe(worker, boundary)
    assert outcome and outcome[0][0] == 'receipt'
    assert nested == ['delegation_request_busy']
    assert boundary.close() is outcome[0][1]
    assert len(ledger.append_attempts) == len(ledger.facts) == 1
    assert not transport.calls and boundary._fenced


def test_close_clock_callback_reentrant_close_is_bounded():
    boundary, ledger, transport, clock = owner()
    nested = []
    invoked = False

    def clock_callback():
        nonlocal invoked
        if not invoked:
            invoked = True
            try:
                boundary.close()
            except DelegationError as exc:
                nested.append(exc.code)
            else:
                nested.append('returned')
        return clock.now

    boundary._clock_ns = clock_callback
    outcome = []

    def run():
        try:
            outcome.append(('receipt', boundary.close()))
        except BaseException as exc:  # noqa: BLE001 - surface bounded probe failures
            outcome.append(('error', type(exc).__name__, getattr(exc, 'code', None)))

    worker = Thread(target=run, daemon=True)
    worker.start()
    _join_reentrant_probe(worker, boundary)
    assert outcome and outcome[0][0] == 'receipt'
    assert nested == ['delegation_request_busy']
    assert boundary.close() is outcome[0][1]
    assert len(ledger.append_attempts) == len(ledger.facts) == 1
    assert not transport.calls and boundary._fenced


def test_flush_append_callback_reentrant_close_and_flush_are_bounded():
    boundary, ledger, transport, _ = owner()
    ledger.fail = 'append.before'
    assert boundary.dispatch(spec()).disposition == 'evidence_unacknowledged'
    pending = boundary._pending_fact
    payload = boundary._pending_payload
    ledger.fail = None
    nested = []
    outcome = []

    def append_hook(fact):
        assert fact is pending and boundary._pending_fact is pending
        assert boundary._pending_payload == payload
        # The hook runs once for the outer flush. Disable it before probing both
        # reentrant methods so pre-fix cleanup cannot recurse indefinitely.
        ledger.append_hook = None
        for operation in (boundary.close, boundary.flush_pending_fact):
            try:
                operation()
            except DelegationError as exc:
                nested.append(exc.code)
            else:
                nested.append('returned')

    ledger.append_hook = append_hook

    def run():
        try:
            outcome.append(('receipt', boundary.flush_pending_fact()))
        except BaseException as exc:  # noqa: BLE001 - surface bounded probe failures
            outcome.append(('error', type(exc).__name__, getattr(exc, 'code', None)))

    worker = Thread(target=run, daemon=True)
    worker.start()
    _join_reentrant_probe(worker, boundary)
    assert outcome and outcome[0][0] == 'receipt'
    assert nested == ['delegation_request_busy', 'delegation_request_busy']
    assert len(ledger.append_attempts) == 2
    assert ledger.append_attempts[0] == ledger.append_attempts[1]
    assert len(transport.calls) == 1 and boundary._fenced
    assert boundary.flush_pending_fact() is None


def test_request_cancel_before_dispatch_is_idempotent_and_never_reserves():
    boundary, ledger, transport, _ = owner()
    boundary.request_cancel()
    boundary.request_cancel()
    assert_refuses(boundary)
    assert not ledger.events and not transport.calls
    assert boundary.close() is not None


def test_fixed_uuid_claim_replay_is_never_a_second_send(monkeypatch):
    boundary, ledger, transport, clock = owner()
    import fleet_core.delegation_request_boundary as module
    class FixedUUID:
        hex = 'b' * 32
    monkeypatch.setattr(module.uuid, 'uuid4', lambda: FixedUUID())
    boundary.dispatch(spec())
    replacement = PhysicalRequestBoundary(start=ledger.original, ledger=ledger,
        transport=transport, clock_ns=clock)
    assert replacement.dispatch(spec()).disposition == 'commit_unknown'
    assert len(transport.calls) == 1 and len(ledger.admissions) == 1
    assert_refuses(replacement)


def test_no_production_factory_registry_or_support_flag():
    import fleet_core.delegation_request_boundary as module
    source = Path(inspect.getfile(module)).read_text(encoding='utf-8')
    assert 'hub.' not in source
    assert not hasattr(module, 'supported') and not hasattr(module, 'supports')
    assert not hasattr(module, 'register') and not hasattr(module, 'production_factory')
    assert not any(hasattr(PhysicalRequestBoundary, name)
        for name in ('resume', 'dispatch_existing', 'load_admission'))
    for kind in (RequestOwnerBinding, CommittedExecutionStart, PhysicalRequestSpec,
            PhysicalRequestIntent, CommittedPhysicalAdmission, CommittedDispatchIntent,
            BoundaryFact, FactAppendReceipt, TransportObservation, BoundaryResult):
        assert kind.__dataclass_params__.frozen and '__slots__' in kind.__dict__
        assert all(parameter.kind is inspect.Parameter.KEYWORD_ONLY
            for parameter in inspect.signature(kind).parameters.values())


@pytest.mark.parametrize('signal_type', [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('phase', ['reserve', 'claim', 'transport', 'append', 'close', 'flush'])
def test_control_exception_fences_and_preserves_exact_pending(phase, when, signal_type):
    boundary, ledger, transport, _ = owner()
    signal = signal_type('fixture-control-exit')
    pending_before = None
    if phase == 'flush':
        ledger.fail = 'append.before'
        assert boundary.dispatch(spec()).disposition == 'evidence_unacknowledged'
        ledger.fail = None
        pending_before = boundary._pending_fact

    target = transport if phase == 'transport' else ledger
    method = {'reserve': 'reserve', 'claim': 'claim_dispatch', 'transport': 'send_once',
        'append': 'append', 'close': 'append', 'flush': 'append'}[phase]
    original = getattr(target, method)

    def interrupt(*args, **kwargs):
        if phase == 'transport' and when == 'before':
            transport.error = signal
            return original(*args, **kwargs)
        if when == 'before':
            raise signal
        if when == 'after':
            original(*args, **kwargs)
        raise signal

    setattr(target, method, interrupt)
    action = {'close': boundary.close, 'flush': boundary.flush_pending_fact}.get(
        phase, lambda: boundary.dispatch(spec()))
    with pytest.raises(signal_type) as caught:
        action()
    assert caught.value is signal
    pending = boundary._pending_fact
    if phase in {'append', 'close', 'flush'}:
        assert type(pending) is BoundaryFact
        if pending_before is not None:
            assert pending is pending_before
        payload = canonical_json({'schema_version': 1, **asdict(pending)})
        assert boundary._pending_payload == payload
    assert boundary._fenced
    calls = len(transport.calls)
    assert calls == (1 if phase in {'transport', 'append', 'flush'} else 0)
    assert_refuses(boundary)
    assert len(transport.calls) == calls

    if phase in {'append', 'close', 'flush'}:
        assert pending.kind == ('local_egress_closed' if phase == 'close' else 'response_closed')
        setattr(target, method, original)
        receipt = boundary.flush_pending_fact()
        assert receipt.fact_ref == pending.fact_ref
        assert ledger.append_attempts[-1] == (pending.fact_ref, payload)
        assert boundary.flush_pending_fact() is None
        assert len(transport.calls) == calls
        assert_refuses(boundary)
        if phase == 'close':
            assert boundary.close() is receipt


@pytest.mark.parametrize('cancel_method', ['request_cancel', 'close'])
@pytest.mark.parametrize('first', ['cancel', 'entry'])
def test_cancel_and_transport_entry_have_one_linearization_order(cancel_method, first):
    boundary, ledger, transport, _ = owner()
    before_gate = Event()
    entry_gate_done = Event()
    release_entry = Event()
    release_transport = Event()
    results, errors, receipts = [], [], []

    class ScheduledGate:
        """Pause around the real short lock; no port runs while it is held."""

        def __init__(self):
            self.lock = Lock()

        def __enter__(self):
            if get_ident() == sender.ident and first == 'cancel':
                before_gate.set()
                assert release_entry.wait(2)
            self.lock.acquire()
            return self

        def __exit__(self, *_):
            self.lock.release()
            if get_ident() == sender.ident and first == 'entry':
                entry_gate_done.set()
                assert release_transport.wait(2)

    boundary._entry_gate = ScheduledGate()

    def observe_entry(event):
        assert release_transport.is_set()
        assert event.is_set()

    transport.hook = observe_entry

    def send():
        try:
            results.append(boundary.dispatch(spec()))
        except BaseException as exc:  # noqa: BLE001 - surface thread failures in the parent
            errors.append(exc)

    def cancel():
        try:
            receipt = getattr(boundary, cancel_method)()
            if receipt is not None:
                receipts.append(receipt)
        except BaseException as exc:  # noqa: BLE001 - surface thread failures in the parent
            errors.append(exc)

    sender = Thread(target=send)
    canceller = Thread(target=cancel)
    sender.start()
    try:
        if first == 'cancel':
            assert before_gate.wait(2)
            canceller.start()
            assert boundary._cancel_event.wait(2)
            release_entry.set()
        else:
            assert entry_gate_done.wait(2)
            canceller.start()
            assert boundary._cancel_event.wait(2)
            release_transport.set()
    finally:
        release_entry.set()
        release_transport.set()
        sender.join(3)
        if canceller.ident is not None:
            canceller.join(3)
    assert not sender.is_alive() and not canceller.is_alive() and not errors
    if first == 'cancel':
        assert results[0].disposition == 'not_entered'
        assert not transport.calls
        assert next(fact for fact in ledger.facts.values() if fact.kind != 'local_egress_closed').kind == 'no_send'
    else:
        assert results[0].disposition == 'response_closed'
        assert len(transport.calls) == transport.closed_count == 1
        assert transport.calls[0][3] is boundary._cancel_event
    assert_refuses(boundary)
    if cancel_method == 'close':
        assert len(receipts) == 1 and boundary.close() is receipts[0]
