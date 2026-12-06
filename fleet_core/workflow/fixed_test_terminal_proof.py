"""Pure fixed-test terminal proof and no-provider zero-usage verifier.

This module validates evidence only. It has no persistence, transport, Node,
provider, or execution authority; callers must still perform the original
same-writer receipt and budget settlement checks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    remote_test_command_id,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from fleet_core.workflow.json import decode_snapshot

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_SAFE_INTEGER = 9007199254740991
_MAX_PROOF_BYTES = 8192
_FIELDS = frozenset({
    "schema_version", "proof_type", "command_id", "args_hash", "workflow_id", "step_key", "generation",
    "dispatch_token", "run_id", "node_id", "node_boot_id", "worker_id", "input_digest", "binding_digest",
    "source_revision_digest", "subject_digest", "recipe_id", "recipe_revision", "report_hash", "junit_sha256",
    "sandbox_profile_digest", "sandbox_scope_id", "sandbox_terminal_digest", "network_policy_digest",
})


class FixedTestProofError(WorkflowValidationError):
    """Typed fail-closed proof contract failure."""


def _invalid(code: str) -> None:
    raise FixedTestProofError(code)


def _ref(value: object, code: str = "invalid_terminal_proof_reference") -> str:
    try:
        return validate_reference(value)  # type: ignore[arg-type]
    except WorkflowValidationError as exc:
        raise FixedTestProofError(code) from exc


def _digest(value: object, code: str = "invalid_terminal_proof_digest") -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _invalid(code)
    return value


def _integer(value: object, *, minimum: int = 0, code: str = "invalid_terminal_proof_integer") -> int:
    if type(value) is not int or not minimum <= value <= _MAX_SAFE_INTEGER:
        _invalid(code)
    return value


def _bytes(value: dict[str, object]) -> bytes:
    try:
        raw = canonical_json(value)
    except WorkflowValidationError as exc:
        raise FixedTestProofError("invalid_terminal_proof_json") from exc
    if len(raw) > _MAX_PROOF_BYTES:
        _invalid("terminal_proof_too_large")
    return raw


def _validate_proof(value: object) -> None:
    if type(value) is not FixedTestTerminalProof:
        _invalid("invalid_terminal_proof")
    try:
        FixedTestTerminalProof.__post_init__(value)
    except FixedTestProofError:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise FixedTestProofError("invalid_terminal_proof") from exc


@dataclass(frozen=True, slots=True)
class FixedTestTerminalProof:
    command_id: str
    args_hash: str
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    run_id: str
    node_id: str
    node_boot_id: str
    worker_id: str
    input_digest: str
    binding_digest: str
    source_revision_digest: str
    subject_digest: str
    recipe_id: str
    recipe_revision: int
    report_hash: str
    junit_sha256: str
    sandbox_profile_digest: str
    sandbox_scope_id: str
    sandbox_terminal_digest: str
    network_policy_digest: str

    def __post_init__(self) -> None:
        for value in (self.command_id, self.workflow_id, self.step_key, self.run_id, self.node_id,
                      self.node_boot_id, self.worker_id, self.sandbox_scope_id):
            _ref(value)
        for value in (self.args_hash, self.dispatch_token, self.input_digest, self.binding_digest,
                      self.source_revision_digest, self.subject_digest, self.report_hash, self.junit_sha256,
                      self.sandbox_profile_digest, self.sandbox_terminal_digest, self.network_policy_digest):
            _digest(value)
        _integer(self.generation, minimum=1)
        if self.recipe_id != REMOTE_TEST_RECIPE or type(self.recipe_id) is not str:
            _invalid("invalid_terminal_proof_recipe")
        if type(self.recipe_revision) is not int or self.recipe_revision != REMOTE_TEST_REVISION:
            _invalid("invalid_terminal_proof_recipe")
        if (self.command_id != remote_test_command_id(self.dispatch_token)
                or self.run_id != "wf-run-" + self.dispatch_token):
            _invalid("terminal_proof_dispatch_conflict")
        _bytes(self._payload())

    def payload(self) -> dict[str, object]:
        _validate_proof(self)
        return self._payload()

    def _payload(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "proof_type": "fixed_test_terminal_no_provider",
            "command_id": self.command_id,
            "args_hash": self.args_hash,
            "workflow_id": self.workflow_id,
            "step_key": self.step_key,
            "generation": self.generation,
            "dispatch_token": self.dispatch_token,
            "run_id": self.run_id,
            "node_id": self.node_id,
            "node_boot_id": self.node_boot_id,
            "worker_id": self.worker_id,
            "input_digest": self.input_digest,
            "binding_digest": self.binding_digest,
            "source_revision_digest": self.source_revision_digest,
            "subject_digest": self.subject_digest,
            "recipe_id": self.recipe_id,
            "recipe_revision": self.recipe_revision,
            "report_hash": self.report_hash,
            "junit_sha256": self.junit_sha256,
            "sandbox_profile_digest": self.sandbox_profile_digest,
            "sandbox_scope_id": self.sandbox_scope_id,
            "sandbox_terminal_digest": self.sandbox_terminal_digest,
            "network_policy_digest": self.network_policy_digest,
        }

    @property
    def canonical_bytes(self) -> bytes:
        _validate_proof(self)
        return _bytes(self.payload())

    @classmethod
    def from_payload(cls, value: object) -> FixedTestTerminalProof:
        if type(value) is not dict or set(value) != _FIELDS:
            _invalid("invalid_terminal_proof_fields")
        if (type(value["schema_version"]) is not int or value["schema_version"] != 1
                or type(value["proof_type"]) is not str
                or value["proof_type"] != "fixed_test_terminal_no_provider"):
            _invalid("invalid_terminal_proof_version")
        try:
            result = cls(**{key: value[key] for key in _FIELDS - {"schema_version", "proof_type"}})
        except (TypeError, KeyError) as exc:
            raise FixedTestProofError("invalid_terminal_proof_fields") from exc
        if result.payload() != value:
            _invalid("noncanonical_terminal_proof")
        return result

    @classmethod
    def from_bytes(cls, raw: bytes) -> FixedTestTerminalProof:
        if type(raw) is not bytes or len(raw) > _MAX_PROOF_BYTES:
            _invalid("terminal_proof_too_large")
        try:
            value = decode_snapshot(raw, max_bytes=_MAX_PROOF_BYTES)
        except WorkflowValidationError as exc:
            raise FixedTestProofError("invalid_terminal_proof_json") from exc
        result = cls.from_payload(value)
        if result.canonical_bytes != raw:
            _invalid("noncanonical_terminal_proof")
        return result


@dataclass(frozen=True, slots=True)
class FixedTestTerminalExpectation:
    proof: FixedTestTerminalProof
    command_state: str
    authenticated_receipt: bool
    report_complete: bool
    resource_closed: bool

    def __post_init__(self) -> None:
        _validate_proof(self.proof)
        if type(self.command_state) is not str or self.command_state not in {"succeeded"} or any(
                type(value) is not bool or not value
                for value in (self.authenticated_receipt, self.report_complete, self.resource_closed)):
            _invalid("terminal_proof_incomplete")


@dataclass(frozen=True, slots=True)
class ProviderEvidence:
    """Authoritative provider ledger facts, where None means unavailable."""
    usage_events: int | None
    pending_reservations: int | None
    provider_tokens: int | None
    provider_requests: int | None

    def __post_init__(self) -> None:
        for value in (self.usage_events, self.pending_reservations, self.provider_tokens, self.provider_requests):
            if value is not None and (type(value) is not int or not 0 <= value <= _MAX_SAFE_INTEGER):
                _invalid("invalid_provider_evidence")


@dataclass(frozen=True, slots=True)
class ZeroUsageVerdict:
    tokens: int
    requests: int
    complete: bool = True

    def __post_init__(self) -> None:
        if (type(self.tokens) is not int or type(self.requests) is not int
                or type(self.complete) is not bool
                or (self.tokens, self.requests, self.complete) != (0, 0, True)):
            _invalid("invalid_zero_usage_verdict")


def verify_fixed_test_zero_usage(
    proof: FixedTestTerminalProof,
    expected: FixedTestTerminalExpectation,
    provider: ProviderEvidence,
) -> ZeroUsageVerdict:
    """Return exact zero only when all local terminal/provider facts are closed."""
    _validate_proof(proof)
    if type(expected) is not FixedTestTerminalExpectation:
        _invalid("invalid_terminal_proof_expectation")
    try:
        FixedTestTerminalExpectation.__post_init__(expected)
    except FixedTestProofError:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise FixedTestProofError("terminal_proof_incomplete") from exc
    if expected.proof != proof:
        _invalid("terminal_proof_identity_mismatch")
    if type(provider) is not ProviderEvidence:
        _invalid("invalid_provider_evidence")
    try:
        ProviderEvidence.__post_init__(provider)
    except FixedTestProofError:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise FixedTestProofError("invalid_provider_evidence") from exc
    for value in (provider.usage_events, provider.pending_reservations,
                  provider.provider_tokens, provider.provider_requests):
        if value is None or value != 0:
            _invalid("provider_usage_not_zero")
    verdict = ZeroUsageVerdict(tokens=0, requests=0, complete=True)
    verdict.__post_init__()
    return verdict


__all__ = [
    "FixedTestProofError", "FixedTestTerminalExpectation", "FixedTestTerminalProof", "ProviderEvidence",
    "ZeroUsageVerdict", "verify_fixed_test_zero_usage",
]
