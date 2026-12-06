"""Pure native-input syntax; none of these values grants runtime authority.

An accepted outcome records native acknowledgement, not model completion or
writer release.  Version eligibility, exact native identity, authorization,
and lane ownership belong to the later runtime and service admission layers.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

RUNTIME_INPUT_STATES = frozenset({'accepted', 'rejected', 'unknown'})
RUNTIME_INPUT_REASONS = frozenset({
    'native_ack', 'stale_runtime_generation', 'stale_turn', 'no_active_turn',
    'writer_busy', 'authorization_revoked', 'account_binding_unverified',
    'unsupported_version', 'source_unavailable', 'native_error',
    'native_input_unknown', 'interrupted',
})

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_GENERATION = re.compile(r'rig_[a-f0-9]{64}\Z')
_PROTOCOL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z')


class RuntimeInputError(ValueError):
    """A fixed error code without native details or submitted plaintext."""
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def runtime_target_digest(*, machine_id, session_id, attempt_id, account_digest,
                          workspace_digest):
    """Digest the original runtime scope, independently of queue targets.

    Inputs must come from the independently verified original launch binding;
    hashing caller-supplied values does not establish their provenance.
    """
    fields = {'machine_id': machine_id, 'session_id': session_id,
        'attempt_id': attempt_id, 'account_digest': account_digest,
        'workspace_digest': workspace_digest}
    if (any(type(fields[key]) is not str or not _matches(_ID, fields[key])
            for key in ('machine_id', 'session_id'))
            or attempt_id is not None and (type(attempt_id) is not str or not _matches(_ID, attempt_id))
            or any(type(fields[key]) is not str or re.fullmatch(r'[a-f0-9]{64}', fields[key]) is None
                   for key in ('account_digest', 'workspace_digest'))):
        raise RuntimeInputError('invalid_runtime_input_binding')
    raw = json.dumps(fields, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
        allow_nan=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _input_payload(raw, *, with_text):
    fields = {'request_id', 'expected_runtime_generation'} | ({'text'} if with_text else set())
    if not isinstance(raw, Mapping) or set(raw) != fields:
        raise RuntimeInputError('invalid_payload')
    if (not _matches(_ID, raw['request_id'])
            or not _matches(_GENERATION, raw['expected_runtime_generation'])):
        raise RuntimeInputError('invalid_payload')
    if with_text:
        text = raw['text']
        try:
            valid = isinstance(text, str) and 1 <= len(text) <= 2000 and len(text.encode('utf-8')) <= 8000
        except UnicodeError:
            valid = False
        if not valid:
            raise RuntimeInputError('invalid_payload')
    return dict(raw)


def validate_steering_payload(raw) -> dict:
    """Copy exact bounded steer fields without interpreting native protocol."""
    return _input_payload(raw, with_text=True)


def validate_interrupt_payload(raw) -> dict:
    """Copy exact interrupt identity; arbitrary RPC and native IDs reject."""
    return _input_payload(raw, with_text=False)


@dataclass(frozen=True)
class RuntimeInputCapability:
    """Syntax-only capability evidence for a particular opaque generation.

    Constructing this value does not establish protocol-version eligibility.
    Both flags remain false until the separately gated adapter proves support.
    """
    steer: bool
    interrupt: bool
    runtime_protocol: str
    protocol_version: str
    runtime_generation: str

    def __post_init__(self):
        if (type(self.steer) is not bool or type(self.interrupt) is not bool
                or not _matches(_PROTOCOL, self.runtime_protocol)
                or not _matches(_VERSION, self.protocol_version)
                or not _matches(_GENERATION, self.runtime_generation)):
            raise RuntimeInputError('invalid_runtime_input_capability')


def _validate_outcome(request_id, state, reason_code):
    if (not _matches(_ID, request_id)
            or not isinstance(state, str) or state not in RUNTIME_INPUT_STATES
            or not isinstance(reason_code, str) or reason_code not in RUNTIME_INPUT_REASONS):
        raise RuntimeInputError('invalid_runtime_input_outcome')


@dataclass(frozen=True)
class SteeringOutcome:
    """Immutable first native ack; accepted never asserts task completion."""
    request_id: str
    state: Literal['accepted', 'rejected', 'unknown']
    reason_code: str

    def __post_init__(self):
        _validate_outcome(self.request_id, self.state, self.reason_code)


@dataclass(frozen=True)
class InterruptOutcome:
    """Native interrupt ack with independently observed completion evidence.

    Even completion_observed is not proof that every child or writer released.
    The lane remains responsible for checking those separate runtime facts.
    """
    request_id: str
    state: Literal['accepted', 'rejected', 'unknown']
    reason_code: str
    completion_observed: bool

    def __post_init__(self):
        _validate_outcome(self.request_id, self.state, self.reason_code)
        if type(self.completion_observed) is not bool:
            raise RuntimeInputError('invalid_runtime_input_outcome')


__all__ = [
    'RUNTIME_INPUT_REASONS',
    'RUNTIME_INPUT_STATES',
    'InterruptOutcome',
    'RuntimeInputCapability',
    'RuntimeInputError',
    'SteeringOutcome',
    'runtime_target_digest',
    'validate_interrupt_payload',
    'validate_steering_payload',
]
