"""Strict, unsupported probe for an existing Claude stream-json binding.

Print/resume flags and replayed user messages do not prove acknowledgement of
one input on one exact native turn. No schema/version pair has that independent
proof yet. This facade therefore owns no transport, process, input lane or
receipt ledger, and cannot start, resume, write to or cancel a Claude session.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
    validate_interrupt_payload,
    validate_steering_payload,
)
from tools.providers.runtime_input import RuntimeBinding

_VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z')
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
# Enabling a native writer requires a separately reviewed implementation and
# independent protocol evidence. CLI help and caller-supplied bits add nothing.
_REVIEWED_SCHEMAS: frozenset[tuple[str, str]] = frozenset()


@dataclass(frozen=True)
class ClaudeStreamProbe:
    version: str
    schema_digest: str
    supports_ack_identity: bool
    supports_exact_turn: bool
    supports_interrupt: bool

    def __post_init__(self):
        if (not isinstance(self.version, str) or not 1 <= len(self.version) <= 128
                or _VERSION.fullmatch(self.version) is None
                or not isinstance(self.schema_digest, str)
                or self.schema_digest != '' and _DIGEST.fullmatch(self.schema_digest) is None
                or any(type(value) is not bool for value in (self.supports_ack_identity,
                    self.supports_exact_turn, self.supports_interrupt))):
            raise RuntimeInputError('invalid_runtime_input_probe')

    def capabilities(self):
        """No reviewed schema is eligible; claims never create wire support."""
        if (self.version, self.schema_digest) not in _REVIEWED_SCHEMAS:
            return frozenset()
        # A future schema review alone is insufficient to implement a writer.
        return frozenset()


class ClaudeStreamAdapter:
    """Read-only rejection facade around a caller-owned existing binding."""
    def __init__(self, probe, *, binding, enabled=False):
        if type(enabled) is not bool:
            raise RuntimeInputError('invalid_runtime_input_gate')
        if not isinstance(probe, ClaudeStreamProbe) or not isinstance(binding, RuntimeBinding):
            raise RuntimeInputError('invalid_runtime_binding')
        self._probe, self._binding, self._enabled = probe, binding, enabled

    @property
    def active_handle(self):
        return None

    def capabilities(self, session_id):
        return frozenset()

    def steer(self, session_id, turn_handle, request_id, text):
        payload = validate_steering_payload({'request_id': request_id, 'text': text,
            'expected_runtime_generation': self._binding.runtime_generation})
        reason = 'unsupported_version' if session_id == self._binding.session_id else 'source_unavailable'
        return SteeringOutcome(payload['request_id'], 'rejected', reason)

    def interrupt(self, session_id, turn_handle, request_id):
        payload = validate_interrupt_payload({'request_id': request_id,
            'expected_runtime_generation': self._binding.runtime_generation})
        reason = 'unsupported_version' if session_id == self._binding.session_id else 'source_unavailable'
        return InterruptOutcome(payload['request_id'], 'rejected', reason, False)

    def reconcile(self, session_id, request_id):
        validate_interrupt_payload({'request_id': request_id,
            'expected_runtime_generation': self._binding.runtime_generation})
        raise RuntimeInputError('source_unavailable', 409)
