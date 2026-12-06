"""Short-lived authorization permits for native runtime input dispatch.

This module is intentionally a pure wire contract.  It does not issue a
command, open a database, contact a node, or decide whether a runtime is
eligible.  A Hub may use the helpers after its normal authorization checks;
the node must still compare the permit with its current private binding before
writing to a native process.
"""
from __future__ import annotations

import base64
import binascii
import math
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fleet_core.control import canonical_json_bytes, sign_payload, verify_payload

PERMIT_TTL_S = 2.0
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_GENERATION = re.compile(r"rig_[a-f0-9]{64}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_REVISION = re.compile(r"[1-9][0-9]{0,15}\Z")
_NONCE = re.compile(r"[a-f0-9]{32}\Z")
_ACTIONS = frozenset({"steer_native_turn", "interrupt_native_turn"})
_FIELDS = frozenset({
    "schema_version", "permit_id", "command_id", "request_id", "action",
    "session_id", "machine_id", "target_digest", "runtime_generation",
    "authority_revision", "issued_at", "expires_at", "nonce", "signature",
})


class RuntimeInputPermitError(ValueError):
    """Fixed, secret-free permit validation error."""


def _text(pattern: re.Pattern[str], value: Any) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _time(value: Any) -> bool:
    return (type(value) in (int, float) and 0 <= value < 2 ** 53
            and math.isfinite(value))


def _signature(value: Any) -> bool:
    if type(value) is not str or len(value) != 88:
        return False
    try:
        decoded = base64.b64decode(value, validate=True)
        return len(decoded) == 64 and base64.b64encode(decoded).decode('ascii') == value
    except (binascii.Error, ValueError):
        return False


def _unsigned_wire(body: Mapping[str, Any]) -> bytes:
    return canonical_json_bytes(dict(body))


@dataclass(frozen=True)
class RuntimeInputPermit:
    """A signed two-second authorization envelope.

    The permit contains only public command scope and digests.  Native turn,
    account and workspace identifiers remain node-private and are never part
    of this wire object.
    """

    permit_id: str
    command_id: str
    request_id: str
    action: str
    session_id: str
    machine_id: str
    target_digest: str
    runtime_generation: str
    authority_revision: str
    issued_at: float
    expires_at: float
    nonce: str
    signature: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        if (type(self.schema_version) is not int or self.schema_version != 1
                or not _text(_ID, self.permit_id)
                or not _text(_ID, self.command_id)
                or not _text(_ID, self.request_id)
                or type(self.action) is not str or self.action not in _ACTIONS
                or not _text(_ID, self.session_id)
                or not _text(_ID, self.machine_id)
                or not _text(_DIGEST, self.target_digest)
                or not _text(_GENERATION, self.runtime_generation)
                or not _text(_REVISION, self.authority_revision)
                or int(self.authority_revision) >= 2 ** 53
                or not _time(self.issued_at) or not _time(self.expires_at)
                or self.expires_at <= self.issued_at
                or self.expires_at - self.issued_at > PERMIT_TTL_S
                or not _text(_NONCE, self.nonce)
                or not _signature(self.signature)):
            raise RuntimeInputPermitError("invalid_runtime_input_permit")

    def unsigned(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "permit_id": self.permit_id,
            "command_id": self.command_id,
            "request_id": self.request_id,
            "action": self.action,
            "session_id": self.session_id,
            "machine_id": self.machine_id,
            "target_digest": self.target_digest,
            "runtime_generation": self.runtime_generation,
            "authority_revision": self.authority_revision,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "nonce": self.nonce,
        }

    def wire(self) -> dict[str, Any]:
        return {**self.unsigned(), "signature": self.signature}

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> RuntimeInputPermit:
        if not isinstance(raw, Mapping) or set(raw) != _FIELDS:
            raise RuntimeInputPermitError("invalid_runtime_input_permit")
        try:
            return cls(**dict(raw))
        except (TypeError, ValueError, RuntimeInputPermitError):
            raise RuntimeInputPermitError("invalid_runtime_input_permit") from None


def issue_runtime_input_permit(private_key: bytes, *, command_id: str,
                               request_id: str, action: str, session_id: str,
                               machine_id: str, target_digest: str,
                               runtime_generation: str, authority_revision: str,
                               issued_at: float, command_expires_at: float,
                               expires_at: float | None = None,
                               permit_id: str | None = None,
                               nonce: str | None = None) -> RuntimeInputPermit:
    """Create a permit after the caller has completed admission checks."""
    if (not _time(issued_at) or not _time(command_expires_at)
            or command_expires_at <= issued_at):
        raise RuntimeInputPermitError('invalid_runtime_input_permit')
    expires = min(issued_at + PERMIT_TTL_S, command_expires_at) if expires_at is None else expires_at
    if not _time(expires) or expires > command_expires_at:
        raise RuntimeInputPermitError('invalid_runtime_input_permit')
    body = {
        "schema_version": 1,
        "permit_id": 'rip_' + secrets.token_hex(16) if permit_id is None else permit_id,
        "command_id": command_id, "request_id": request_id, "action": action,
        "session_id": session_id, "machine_id": machine_id,
        "target_digest": target_digest, "runtime_generation": runtime_generation,
        "authority_revision": authority_revision, "issued_at": issued_at,
        "expires_at": expires, "nonce": secrets.token_hex(16) if nonce is None else nonce,
    }
    try:
        signature = sign_payload(private_key, _unsigned_wire(body))
    except (TypeError, ValueError):
        raise RuntimeInputPermitError("invalid_runtime_input_permit") from None
    return RuntimeInputPermit(**body, signature=signature)


def verify_runtime_input_permit(public_key: bytes, permit: RuntimeInputPermit | Mapping[str, Any],
                                *, now: float, command_id: str,
                                request_id: str, action: str,
                                session_id: str, machine_id: str,
                                target_digest: str, runtime_generation: str,
                                command_expires_at: float) -> bool:
    """Verify signature, freshness, and every expected dispatch scope field.

    The caller remains responsible for a final private binding comparison and
    one-write command ledger. A permit is a bounded lease; revocation after it
    was issued cannot be made atomic with a remote native write.
    """
    try:
        value = RuntimeInputPermit.from_wire(permit.wire() if type(permit) is RuntimeInputPermit else permit)
        if (not _time(now) or not _time(command_expires_at)
                or value.expires_at > command_expires_at
                or not value.issued_at <= now < value.expires_at):
            return False
        expected = {
            "command_id": command_id, "request_id": request_id, "action": action,
            "session_id": session_id, "machine_id": machine_id,
            "target_digest": target_digest, "runtime_generation": runtime_generation,
        }
        if any(type(expected[key]) is not str or getattr(value, key) != expected[key] for key in expected):
            return False
        return verify_payload(public_key, _unsigned_wire(value.unsigned()), value.signature)
    except (RuntimeInputPermitError, TypeError, ValueError, OverflowError):
        return False
