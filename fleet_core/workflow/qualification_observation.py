"""Caller-owned, read-only qualification observation boundary.

This module deliberately defines an observation contract rather than a
qualification registry.  A source owner must retain and attest the current
Node/workspace/runtime facts; the reader never derives qualification from
engine health, slot DTOs, process exit, leases, or serialized input.  The
returned value is immutable evidence with ``execution_authorized=False``.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from fleet_core.capability import CapabilityError, identifier
from fleet_core.workflow.errors import WorkflowValidationError

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_TIMESTAMP = 253402300799.0


class QualificationObservationError(WorkflowValidationError):
    """A missing, stale, copied, or incomparable source observation."""


def _fail(code: str) -> None:
    raise QualificationObservationError(code)


def _id(value: object) -> str:
    try:
        return identifier(value)
    except (CapabilityError, TypeError, ValueError) as exc:
        raise QualificationObservationError("qualification_identity_invalid") from exc


def _digest(value: object) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _fail("qualification_digest_invalid")
    return value


def _time(value: object) -> float:
    if (type(value) not in (int, float) or type(value) is bool
            or not 0 <= value <= _MAX_TIMESTAMP or not math.isfinite(value)):
        _fail("qualification_time_invalid")
    return float(value)


def _validate_observation(value: object) -> QualificationObservation:
    if type(value) is not QualificationObservation:
        _fail("qualification_observation_invalid")
    try:
        value.__post_init__()
    except QualificationObservationError:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise QualificationObservationError("qualification_observation_invalid") from exc
    return value


def _validate_binding(value: object) -> QualificationObservationBinding:
    if type(value) is not QualificationObservationBinding:
        _fail("qualification_binding_invalid")
    try:
        value.__post_init__()
    except QualificationObservationError:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise QualificationObservationError("qualification_binding_invalid") from exc
    return value


@dataclass(frozen=True, slots=True)
class QualificationObservationBinding:
    """Current request scope supplied by the original caller-owned writer."""

    owner_id: str
    workspace_id: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    profile_digest: str
    runtime_digest: str
    launcher_digest: str
    namespace_digest: str
    credential_fingerprint: str
    source_alias: str
    now: float

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.node_id, self.node_boot_id,
                      self.source_alias):
            _id(value)
        for value in (self.physical_resource_key, self.profile_digest, self.runtime_digest,
                      self.launcher_digest, self.namespace_digest, self.credential_fingerprint):
            _digest(value)
        _time(self.now)


@dataclass(frozen=True, slots=True)
class QualificationObservation:
    """Immutable source observation; it never grants execution authority."""

    owner_id: str
    workspace_id: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    profile_digest: str
    runtime_digest: str
    launcher_digest: str
    namespace_digest: str
    credential_fingerprint: str
    source_alias: str
    qualified_at: float
    valid_until: float
    revoked: bool

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.node_id, self.node_boot_id,
                      self.source_alias):
            _id(value)
        for value in (self.physical_resource_key, self.profile_digest, self.runtime_digest,
                      self.launcher_digest, self.namespace_digest, self.credential_fingerprint):
            _digest(value)
        qualified_at, valid_until = _time(self.qualified_at), _time(self.valid_until)
        if valid_until <= qualified_at or type(self.revoked) is not bool:
            _fail("qualification_observation_invalid")

    @property
    def execution_authorized(self) -> bool:
        """Observation-only marker; a reader can never turn it into authority."""
        return False

    def matches(self, binding: QualificationObservationBinding) -> bool:
        _validate_observation(self)
        _validate_binding(binding)
        return (
            self.owner_id == binding.owner_id
            and self.workspace_id == binding.workspace_id
            and self.node_id == binding.node_id
            and self.node_boot_id == binding.node_boot_id
            and self.physical_resource_key == binding.physical_resource_key
            and self.profile_digest == binding.profile_digest
            and self.runtime_digest == binding.runtime_digest
            and self.launcher_digest == binding.launcher_digest
            and self.namespace_digest == binding.namespace_digest
            and self.credential_fingerprint == binding.credential_fingerprint
            and self.source_alias == binding.source_alias
            and not self.revoked
            and self.qualified_at <= binding.now < self.valid_until
        )


@runtime_checkable
class QualificationObservationSource(Protocol):
    """Original owner port; implementation owns the current attestation."""

    def read_qualification_observation_readonly(
        self, requested: QualificationObservationBinding,
    ) -> QualificationObservation:
        ...


class QualificationObservationReader:
    """Read one source-owned observation without creating a registry or lease."""

    def __init__(self, source: QualificationObservationSource | None, *, enabled: bool = False):
        if type(enabled) is not bool:
            _fail("qualification_reader_policy_invalid")
        self.source = source
        self.enabled = enabled

    def _read_source(self, binding: QualificationObservationBinding) -> QualificationObservation:
        if not self.enabled:
            _fail("qualification_reader_disabled")
        if self.source is None or not isinstance(self.source, QualificationObservationSource):
            _fail("qualification_source_unavailable")
        try:
            value = self.source.read_qualification_observation_readonly(binding)
        except Exception:  # noqa: BLE001 -- source authority failures fail closed
            raise QualificationObservationError("qualification_source_unavailable") from None
        value = _validate_observation(value)
        if not value.matches(binding):
            _fail("qualification_observation_unavailable")
        return value

    def read(
        self,
        binding: QualificationObservationBinding,
        *,
        expected: QualificationObservation | None = None,
    ) -> QualificationObservation:
        _validate_binding(binding)
        value = self._read_source(binding)
        if expected is not None:
            expected = _validate_observation(expected)
            if value is not expected:
                _fail("qualification_observation_identity_conflict")
        return value

    def revalidate(
        self,
        binding: QualificationObservationBinding,
        retained: QualificationObservation,
    ) -> QualificationObservation:
        retained = _validate_observation(retained)
        value = self.read(binding)
        if value is not retained:
            _fail("qualification_observation_identity_conflict")
        return value


__all__ = [
    "QualificationObservation",
    "QualificationObservationBinding",
    "QualificationObservationError",
    "QualificationObservationReader",
    "QualificationObservationSource",
]
