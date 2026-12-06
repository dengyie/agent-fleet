"""Pure, read-only DAG admission candidates.

The values in this module are observations passed between future coordinator
phases.  They never reserve a budget, bind a capability, create a dispatch or
authorize execution.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, fields

from fleet_core.workflow.contract import _id
from fleet_core.workflow.identity import (
    canonical_json,
    digest_value,
    validate_reference,
)
from fleet_core.workflow.json import decode_snapshot
from hub.domain.workflow_dag_execution_facts import DagExecutionScope
from hub.domain.workflow_dag_preparation import DagGenerationRef
from hub.domain.workflow_errors import WorkflowValidationError

_MAX_SAFE_INTEGER = 9007199254740991
_MAX_PREDECESSORS = 31
_MAX_BYTES = 65536
_MISSING = object()


def _invalid() -> None:
    raise WorkflowValidationError("dag_admission_candidate_invalid")


def _reference(value: object) -> None:
    if type(value) is not str:
        _invalid()
    try:
        validate_reference(value)
    except WorkflowValidationError as exc:
        raise WorkflowValidationError("dag_admission_candidate_invalid") from exc


def _digest(value: object) -> None:
    if type(value) is not str:
        _invalid()
    try:
        digest_value(value)
    except WorkflowValidationError as exc:
        raise WorkflowValidationError("dag_admission_candidate_invalid") from exc


def _integer(value: object, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= _MAX_SAFE_INTEGER:
        _invalid()


def _require_fields(value: object, expected: type) -> None:
    if type(value) is not expected or any(
            getattr(value, field.name, _MISSING) is _MISSING for field in fields(expected)):
        _invalid()


def _scope(value: object) -> DagExecutionScope:
    _require_fields(value, DagExecutionScope)
    _reference(value.owner_id)
    _reference(value.workspace_id)
    _reference(value.workflow_id)
    _digest(value.definition_digest)
    _integer(value.workflow_revision, minimum=1)
    return value


def _predecessors(value: object, scope: DagExecutionScope, *, consumer_step: str | None = None) -> tuple[DagGenerationRef, ...]:
    if type(value) is not tuple or len(value) > _MAX_PREDECESSORS:
        _invalid()
    seen: set[tuple[str, int]] = set()
    seen_steps: set[str] = set()
    for item in value:
        _require_fields(item, DagGenerationRef)
        if (item.owner_id, item.workspace_id, item.workflow_id) != (
                scope.owner_id, scope.workspace_id, scope.workflow_id):
            _invalid()
        try:
            _id(item.step_key)
        except WorkflowValidationError as exc:
            raise WorkflowValidationError("dag_admission_candidate_invalid") from exc
        _integer(item.generation, minimum=1)
        if consumer_step is not None and item.step_key == consumer_step:
            _invalid()
        if item.step_key in seen_steps:
            _invalid()
        identity = (item.step_key, item.generation)
        if identity in seen:
            _invalid()
        seen.add(identity)
        seen_steps.add(item.step_key)
    return tuple(sorted(value, key=lambda item: (item.step_key, item.generation)))


def _canonical(payload: dict[str, object]) -> bytes:
    try:
        raw = canonical_json(payload)
    except WorkflowValidationError as exc:
        raise WorkflowValidationError("dag_admission_candidate_invalid") from exc
    if len(raw) > _MAX_BYTES:
        _invalid()
    return raw


@dataclass(frozen=True, slots=True)
class DagAdmissionCandidate:
    """A bounded Phase-A observation; it is not an admission grant."""

    scope: DagExecutionScope
    step_key: str
    generation: int
    expected_revision: int
    contract_digest: str
    resolved_digest: str
    producer_pins_digest: str
    input_receipt_digest: str
    target_digest: str
    registration_digest: str
    qualification_digest: str
    predecessors: tuple[DagGenerationRef, ...]
    step_state: str
    admission_mode: str

    def __post_init__(self) -> None:
        _require_fields(self, DagAdmissionCandidate)
        scope = _scope(self.scope)
        try:
            _id(self.step_key)
        except WorkflowValidationError as exc:
            raise WorkflowValidationError("dag_admission_candidate_invalid") from exc
        _integer(self.generation, minimum=1)
        _integer(self.expected_revision, minimum=1)
        for value in (self.contract_digest, self.resolved_digest, self.producer_pins_digest,
                      self.input_receipt_digest, self.target_digest, self.registration_digest,
                      self.qualification_digest):
            _digest(value)
        _predecessors(self.predecessors, scope, consumer_step=self.step_key)
        if (type(self.step_state) is not str or type(self.admission_mode) is not str
                or self.step_state != "ready" or self.admission_mode != "open"):
            _invalid()
        if self.expected_revision != scope.workflow_revision:
            _invalid()
        _canonical(self._payload())

    def payload(self) -> dict[str, object]:
        DagAdmissionCandidate.__post_init__(self)
        return self._payload()

    def _payload(self) -> dict[str, object]:
        return {
            "scope": {
                "owner_id": self.scope.owner_id,
                "workspace_id": self.scope.workspace_id,
                "workflow_id": self.scope.workflow_id,
                "definition_digest": self.scope.definition_digest,
                "workflow_revision": self.scope.workflow_revision,
            },
            "step_key": self.step_key,
            "generation": self.generation,
            "expected_revision": self.expected_revision,
            "contract_digest": self.contract_digest,
            "resolved_digest": self.resolved_digest,
            "producer_pins_digest": self.producer_pins_digest,
            "input_receipt_digest": self.input_receipt_digest,
            "target_digest": self.target_digest,
            "registration_digest": self.registration_digest,
            "qualification_digest": self.qualification_digest,
            "predecessors": [
                {"owner_id": item.owner_id, "workspace_id": item.workspace_id,
                 "workflow_id": item.workflow_id, "step_key": item.step_key,
                 "generation": item.generation}
                for item in _predecessors(self.predecessors, self.scope, consumer_step=self.step_key)
            ],
            "step_state": self.step_state,
            "admission_mode": self.admission_mode,
        }

    @property
    def canonical_bytes(self) -> bytes:
        DagAdmissionCandidate.__post_init__(self)
        return _canonical(self._payload())

    @property
    def candidate_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def parse(cls, raw: bytes) -> DagAdmissionCandidate:
        if type(raw) is not bytes or len(raw) > _MAX_BYTES:
            _invalid()
        try:
            value = decode_snapshot(raw, max_bytes=_MAX_BYTES)
        except WorkflowValidationError as exc:
            raise WorkflowValidationError("dag_admission_candidate_invalid") from exc
        fields = {
            "scope", "step_key", "generation", "expected_revision", "contract_digest",
            "resolved_digest", "producer_pins_digest", "input_receipt_digest", "target_digest",
            "registration_digest", "qualification_digest", "predecessors", "step_state", "admission_mode",
        }
        if type(value) is not dict or set(value) != fields or type(value["scope"]) is not dict:
            _invalid()
        scope_fields = {"owner_id", "workspace_id", "workflow_id", "definition_digest", "workflow_revision"}
        scope_value = value["scope"]
        if set(scope_value) != scope_fields:
            _invalid()
        try:
            scope = DagExecutionScope(
                scope_value["owner_id"], scope_value["workspace_id"], scope_value["workflow_id"],
                scope_value["definition_digest"], scope_value["workflow_revision"],
            )
            predecessors = tuple(DagGenerationRef(
                item["owner_id"], item["workspace_id"], item["workflow_id"],
                item["step_key"], item["generation"],
            ) for item in value["predecessors"] if type(item) is dict and
                set(item) == {"owner_id", "workspace_id", "workflow_id", "step_key", "generation"})
            if type(value["predecessors"]) is not list or len(predecessors) != len(value["predecessors"]):
                _invalid()
            result = cls(scope, value["step_key"], value["generation"], value["expected_revision"],
                         value["contract_digest"], value["resolved_digest"], value["producer_pins_digest"],
                         value["input_receipt_digest"], value["target_digest"], value["registration_digest"],
                         value["qualification_digest"], predecessors, value["step_state"], value["admission_mode"])
        except (KeyError, TypeError, ValueError, WorkflowValidationError) as exc:
            raise WorkflowValidationError("dag_admission_candidate_invalid") from exc
        if result.canonical_bytes != raw:
            raise WorkflowValidationError("dag_admission_candidate_noncanonical")
        return result


@dataclass(frozen=True, slots=True)
class DagAdmissionDecision:
    """A candidate-only observation; ``execution_authorized`` is always false."""

    candidate_digest: str
    candidate_valid: bool
    reason_code: str

    def __post_init__(self) -> None:
        _require_fields(self, DagAdmissionDecision)
        _digest(self.candidate_digest)
        if (type(self.candidate_valid) is not bool or type(self.reason_code) is not str
                or self.reason_code != "dag_admission_candidate_only"):
            _invalid()

    @property
    def execution_authorized(self) -> bool:
        return False


def evaluate_dag_admission_candidate(candidate: DagAdmissionCandidate) -> DagAdmissionDecision:
    if type(candidate) is not DagAdmissionCandidate:
        _invalid()
    DagAdmissionCandidate.__post_init__(candidate)
    return DagAdmissionDecision(candidate.candidate_digest, True, "dag_admission_candidate_only")


__all__ = ["DagAdmissionCandidate", "DagAdmissionDecision", "evaluate_dag_admission_candidate"]
