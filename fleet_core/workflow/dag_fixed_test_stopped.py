"""Canonical stopped-execution outcome, disjoint from test reports.

The outer NodeJournal command may be ``succeeded`` because this is an
authenticated terminal handoff.  This inner protocol means only that the
original fixed recipe was stopped and its retained controller closure was
confirmed.  It contains no test report or JUnit payload and is never accepted
by :func:`parse_dag_fixed_test_result`.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, fields
from typing import Literal

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest, _check_outer_result
from fleet_core.workflow.dag_fixed_test_contract import (
    DagFixedTestContractError,
    DagFixedTestTerminalProof,
    _artifact,
    _bounded_canonical,
    _digest,
    _identifier,
    _integer,
    _reference,
    _registry_id,
)
from fleet_core.workflow.identity import canonical_json
from fleet_core.workflow.json import decode_snapshot


_PROTOCOL = "dag-fixed-test-stopped"
_MAX_BYTES = 65536
_FIELDS = frozenset({
    "schema_version", "protocol", "command_id", "context_digest", "workflow_id",
    "step_key", "generation", "dispatch_token", "binding_digest", "node_id",
    "node_boot_id", "physical_resource_key", "qualification_digest",
    "producer_pins_digest", "terminal_reason", "terminal_proof",
})


class DagFixedTestStoppedError(DagFixedTestContractError):
    """Malformed or request-mismatched stopped-execution outcome."""


def _invalid(code: str = "invalid_dag_fixed_test_stopped_result") -> None:
    raise DagFixedTestStoppedError(code)


def _validate_request(value: object) -> DagFixedTestRequest:
    if type(value) is not DagFixedTestRequest:
        _invalid("dag_fixed_test_request_required")
    try:
        value.__post_init__()
    except Exception as exc:
        raise DagFixedTestStoppedError("invalid_dag_fixed_test_request") from exc
    return value


def _validate_proof(value: object) -> DagFixedTestTerminalProof:
    if type(value) is not DagFixedTestTerminalProof:
        _invalid("invalid_dag_fixed_test_terminal_proof")
    try:
        for field in fields(DagFixedTestTerminalProof):
            object.__getattribute__(value, field.name)
        DagFixedTestTerminalProof.__post_init__(value)
    except DagFixedTestStoppedError:
        raise
    except Exception as exc:
        raise DagFixedTestStoppedError("invalid_dag_fixed_test_terminal_proof") from exc
    return value


def _validate_payload(method):
    """Decorator matching the bounded contract DTO's public payload guard."""
    from functools import wraps

    @wraps(method)
    def wrapped(self):
        DagFixedTestStoppedResult.__post_init__(self)
        return method(self)
    return wrapped


def stopped_payload_without_proof(request: DagFixedTestRequest, *,
                                  reason: Literal["cancelled", "timed_out"]) -> dict[str, object]:
    request = _validate_request(request)
    if type(reason) is not str or reason not in {"cancelled", "timed_out"}:
        _invalid("invalid_dag_fixed_test_stopped_reason")
    value = {
        "schema_version": 2,
        "protocol": _PROTOCOL,
        "command_id": request.command_id,
        "context_digest": request.context_digest,
        "workflow_id": request.workflow_id,
        "step_key": request.step_key,
        "generation": request.generation,
        "dispatch_token": request.dispatch_token,
        "binding_digest": request.binding_digest,
        "node_id": request.node_id,
        "node_boot_id": request.node_boot_id,
        "physical_resource_key": request.physical_resource_key,
        "qualification_digest": request.qualification_digest,
        "producer_pins_digest": request.producer_pins_digest,
        "terminal_reason": reason,
    }
    _bounded_canonical(value)
    return value


def stopped_execution_result_digest(request: DagFixedTestRequest, *,
                                     reason: Literal["cancelled", "timed_out"]) -> str:
    return hashlib.sha256(_bounded_canonical(
        stopped_payload_without_proof(request, reason=reason)
    )).hexdigest()


def stopped_proof(request: DagFixedTestRequest, *, reason: Literal["cancelled", "timed_out"],
                  command_digest: str, args_hash: str,
                  artifact: ArtifactReference) -> DagFixedTestTerminalProof:
    request = _validate_request(request)
    try:
        _digest(command_digest)
        _digest(args_hash)
        _artifact(artifact)
    except DagFixedTestContractError as exc:
        raise DagFixedTestStoppedError("invalid_dag_fixed_test_stopped_proof") from exc
    return DagFixedTestTerminalProof(
        1, request.command_id, command_digest, args_hash, request.context_digest,
        request.dispatch_token, request.node_id, request.node_boot_id,
        request.physical_resource_key, request.qualification_digest,
        stopped_execution_result_digest(request, reason=reason), reason, (artifact,),
        request.architecture_revision, 0, 0,
    )


@dataclass(frozen=True, slots=True)
class DagFixedTestStoppedResult:
    command_id: str
    context_digest: str
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    binding_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    producer_pins_digest: str
    terminal_reason: Literal["cancelled", "timed_out"]
    terminal_proof: DagFixedTestTerminalProof

    def __post_init__(self) -> None:
        try:
            for field in fields(DagFixedTestStoppedResult):
                object.__getattribute__(self, field.name)
            self._validate()
        except DagFixedTestContractError:
            raise
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise DagFixedTestStoppedError("invalid_dag_fixed_test_stopped_result") from exc

    def _validate(self) -> None:
        _reference(self.command_id)
        _digest(self.context_digest)
        _reference(self.workflow_id)
        _registry_id(self.step_key)
        _integer(self.generation, minimum=1)
        for value in (self.dispatch_token, self.binding_digest, self.physical_resource_key,
                      self.qualification_digest, self.producer_pins_digest):
            _digest(value)
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        if type(self.terminal_reason) is not str or self.terminal_reason not in {"cancelled", "timed_out"}:
            _invalid("invalid_dag_fixed_test_stopped_reason")
        proof = _validate_proof(self.terminal_proof)
        if (self.command_id, self.context_digest, self.dispatch_token,
                self.node_id, self.node_boot_id, self.physical_resource_key,
                self.qualification_digest, self.terminal_reason,
                proof.execution_result_digest) != (
                proof.command_id, proof.context_digest, proof.dispatch_token,
                proof.node_id, proof.node_boot_id, proof.physical_resource_key,
                proof.qualification_digest, proof.terminal_reason,
                self.execution_result_digest):
            _invalid("dag_fixed_test_stopped_proof_binding_conflict")
        if proof.command_id != remote_test_command_id(self.dispatch_token):
            _invalid("dag_fixed_test_stopped_command_conflict")
        _bounded_canonical({**self.proof_free_payload(), "terminal_proof": proof.payload()})

    @classmethod
    def from_request(cls, request: DagFixedTestRequest, *,
                     reason: Literal["cancelled", "timed_out"],
                     proof: DagFixedTestTerminalProof) -> DagFixedTestStoppedResult:
        request = _validate_request(request)
        return cls(
            request.command_id, request.context_digest, request.workflow_id,
            request.step_key, request.generation, request.dispatch_token,
            request.binding_digest, request.node_id, request.node_boot_id,
            request.physical_resource_key, request.qualification_digest,
            request.producer_pins_digest, reason, proof,
        )

    @property
    def command_action(self) -> str:
        from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
        return REMOTE_TEST_ACTION

    @property
    def recipe_id(self) -> str:
        from fleet_core.remote_workflow_test import REMOTE_TEST_RECIPE
        return REMOTE_TEST_RECIPE

    @property
    def recipe_revision(self) -> int:
        from fleet_core.remote_workflow_test import REMOTE_TEST_REVISION
        return REMOTE_TEST_REVISION

    @property
    def execution_result_digest(self) -> str:
        return stopped_execution_result_digest_for_value(self)

    def proof_free_payload(self) -> dict[str, object]:
        return {
            "schema_version": 2, "protocol": _PROTOCOL,
            "command_id": self.command_id, "context_digest": self.context_digest,
            "workflow_id": self.workflow_id, "step_key": self.step_key,
            "generation": self.generation, "dispatch_token": self.dispatch_token,
            "binding_digest": self.binding_digest, "node_id": self.node_id,
            "node_boot_id": self.node_boot_id,
            "physical_resource_key": self.physical_resource_key,
            "qualification_digest": self.qualification_digest,
            "producer_pins_digest": self.producer_pins_digest,
            "terminal_reason": self.terminal_reason,
        }

    @_validate_payload
    def payload(self) -> dict[str, object]:
        return {**self.proof_free_payload(), "terminal_proof": self.terminal_proof.payload()}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())


def stopped_execution_result_digest_for_value(value: DagFixedTestStoppedResult) -> str:
    if type(value) is not DagFixedTestStoppedResult:
        _invalid()
    return hashlib.sha256(_bounded_canonical(value.proof_free_payload())).hexdigest()


def encode_dag_fixed_test_stopped_result(value: DagFixedTestStoppedResult, *,
                                         request: DagFixedTestRequest) -> bytes:
    if type(value) is not DagFixedTestStoppedResult:
        _invalid()
    value.__post_init__()
    _check_request(value, _validate_request(request))
    raw = value.canonical_bytes
    if len(raw) > _MAX_BYTES:
        _invalid("dag_fixed_test_result_too_large")
    _check_outer_result(value.command_id, value.payload())
    return raw


def parse_dag_fixed_test_stopped_result(raw: bytes, *,
                                        request: DagFixedTestRequest) -> DagFixedTestStoppedResult:
    value = _snapshot(raw)
    result = _parse_value(value, raw)
    _check_request(result, _validate_request(request))
    return result


def parse_dag_fixed_test_stopped_result_unbound(raw: bytes) -> DagFixedTestStoppedResult:
    return _parse_value(_snapshot(raw), raw)


def _parse_value(value: dict[str, object], raw: bytes) -> DagFixedTestStoppedResult:
    if set(value) != _FIELDS:
        _invalid("invalid_dag_fixed_test_stopped_result_fields")
    if type(value["schema_version"]) is not int or value["schema_version"] != 2 or value["protocol"] != _PROTOCOL:
        _invalid("invalid_dag_fixed_test_stopped_result_version")
    proof = DagFixedTestTerminalProof.parse(value["terminal_proof"])
    result = DagFixedTestStoppedResult(
        value["command_id"], value["context_digest"], value["workflow_id"],
        value["step_key"], value["generation"], value["dispatch_token"],
        value["binding_digest"], value["node_id"], value["node_boot_id"],
        value["physical_resource_key"], value["qualification_digest"],
        value["producer_pins_digest"], value["terminal_reason"], proof,
    )
    if result.canonical_bytes != raw:
        _invalid("noncanonical_dag_fixed_test_stopped_result")
    _check_outer_result(result.command_id, result.payload())
    return result


def _check_request(result: DagFixedTestStoppedResult, request: DagFixedTestRequest) -> None:
    expected = (
        request.command_id, request.context_digest, request.workflow_id, request.step_key,
        request.generation, request.dispatch_token, request.binding_digest,
        request.node_id, request.node_boot_id, request.physical_resource_key,
        request.qualification_digest, request.producer_pins_digest,
        request.architecture_revision,
    )
    observed = (
        result.command_id, result.context_digest, result.workflow_id, result.step_key,
        result.generation, result.dispatch_token, result.binding_digest,
        result.node_id, result.node_boot_id, result.physical_resource_key,
        result.qualification_digest, result.producer_pins_digest,
        result.terminal_proof.provider_architecture_revision,
    )
    if observed != expected:
        _invalid("dag_fixed_test_stopped_request_conflict")


def parse_dag_fixed_test_outcome(raw: bytes, *, request: DagFixedTestRequest):
    """Parse either successful test output or the disjoint stopped protocol."""
    value = _snapshot(raw)
    if value.get("protocol") == _PROTOCOL:
        return parse_dag_fixed_test_stopped_result(raw, request=request)
    from fleet_core.workflow.dag_fixed_test_codec import parse_dag_fixed_test_result
    return parse_dag_fixed_test_result(raw, request=request)


def parse_dag_fixed_test_outcome_unbound(raw: bytes):
    value = _snapshot(raw)
    if value.get("protocol") == _PROTOCOL:
        return parse_dag_fixed_test_stopped_result_unbound(raw)
    from fleet_core.workflow.dag_fixed_test_codec import parse_dag_fixed_test_result_unbound
    return parse_dag_fixed_test_result_unbound(raw)


def _snapshot(raw: bytes) -> dict[str, object]:
    if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_BYTES:
        _invalid("dag_fixed_test_result_too_large")
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_BYTES)
    except Exception as exc:
        raise DagFixedTestStoppedError("invalid_dag_fixed_test_stopped_result") from exc
    if type(value) is not dict or canonical_json(value) != raw:
        _invalid("noncanonical_dag_fixed_test_stopped_result")
    return value


__all__ = [
    "DagFixedTestStoppedError", "DagFixedTestStoppedResult",
    "encode_dag_fixed_test_stopped_result", "parse_dag_fixed_test_outcome",
    "parse_dag_fixed_test_outcome_unbound", "parse_dag_fixed_test_stopped_result",
    "parse_dag_fixed_test_stopped_result_unbound", "stopped_execution_result_digest",
    "stopped_payload_without_proof", "stopped_proof",
]
