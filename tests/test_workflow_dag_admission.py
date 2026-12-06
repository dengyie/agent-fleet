"""Read-only DAG admission candidate contract."""
from __future__ import annotations

import dataclasses
import hashlib

import pytest

from hub.domain.workflow_dag_admission import (
    DagAdmissionCandidate,
    DagAdmissionDecision,
    evaluate_dag_admission_candidate,
)
from hub.domain.workflow_dag_execution_facts import DagExecutionScope
from hub.domain.workflow_dag_preparation import DagGenerationRef
from hub.domain.workflow_errors import WorkflowValidationError


def scope() -> DagExecutionScope:
    return DagExecutionScope("owner-a", "workspace-a", "workflow-a", "a" * 64, 7)


def refs() -> tuple[DagGenerationRef, ...]:
    return (DagGenerationRef("owner-a", "workspace-a", "workflow-a", "source", 2),)


def candidate() -> DagAdmissionCandidate:
    return DagAdmissionCandidate(scope(), "test", 2, 7, "b" * 64, "c" * 64,
        "d" * 64, "e" * 64, "f" * 64, "1" * 64, "2" * 64, refs(), "ready", "open")


def test_candidate_is_canonical_and_decision_never_authorizes_execution() -> None:
    value = candidate()
    assert hashlib.sha256(value.canonical_bytes).hexdigest() == value.candidate_digest
    payload = value.payload()
    payload["step_key"] = "mutated"
    assert value.step_key == "test"
    decision = evaluate_dag_admission_candidate(value)
    assert decision == DagAdmissionDecision(value.candidate_digest, True, "dag_admission_candidate_only")
    assert decision.execution_authorized is False


def test_candidate_parser_round_trip_and_noncanonical_rejection() -> None:
    value = candidate()
    assert DagAdmissionCandidate.parse(value.canonical_bytes) == value
    raw = value.canonical_bytes.replace(b'"step_key":"test"', b'"step_key": "test"')
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_noncanonical"):
        DagAdmissionCandidate.parse(raw)


@pytest.mark.parametrize("field,replacement", [
    ("step_key", "../test"), ("generation", True), ("expected_revision", 0),
    ("contract_digest", "bad"), ("resolved_digest", None), ("admission_mode", "drain"),
])
def test_candidate_rejects_identity_or_gate_mutations(field: str, replacement: object) -> None:
    values = {f.name: getattr(candidate(), f.name) for f in dataclasses.fields(candidate())}
    values[field] = replacement
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        DagAdmissionCandidate(**values)


def test_candidate_rejects_cross_scope_or_duplicate_predecessors() -> None:
    value = candidate()
    bad_scope = DagGenerationRef("other", "workspace-a", "workflow-a", "source", 2)
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        dataclasses.replace(value, predecessors=(bad_scope,))
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        dataclasses.replace(value, predecessors=(value.predecessors[0], value.predecessors[0]))


def test_decision_is_read_only_for_invalid_candidate() -> None:
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        evaluate_dag_admission_candidate(object())


def test_candidate_requires_scope_revision_and_unique_nonself_predecessor_steps() -> None:
    value = candidate()
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        dataclasses.replace(value, expected_revision=value.scope.workflow_revision + 1)
    own = DagGenerationRef("owner-a", "workspace-a", "workflow-a", value.step_key, 1)
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        dataclasses.replace(value, predecessors=(own,))
    duplicate_step = DagGenerationRef("owner-a", "workspace-a", "workflow-a", "source", 3)
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        dataclasses.replace(value, predecessors=(value.predecessors[0], duplicate_step))


def test_candidate_parser_rejects_deep_or_duplicate_json() -> None:
    value = candidate()
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        DagAdmissionCandidate.parse(b"{" * 1000 + b"}")
    raw = value.canonical_bytes.replace(b'"step_key":"test"', b'"step_key":"test","step_key":"test"')
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        DagAdmissionCandidate.parse(raw)


def _slot_cases():
    value = candidate()
    for path, target in (((), value), (("scope",), value.scope), (("predecessors", 0), value.predecessors[0])):
        for field in dataclasses.fields(target):
            yield pytest.param(path, field.name, id=".".join(map(str, path + (field.name,))))


@pytest.mark.parametrize("path,field", tuple(_slot_cases()))
@pytest.mark.parametrize("boundary", [lambda value: value.payload(), lambda value: value.canonical_bytes,
                                      evaluate_dag_admission_candidate])
def test_candidate_missing_frozen_slots_fail_with_typed_error(path, field, boundary):
    from copy import deepcopy

    value = deepcopy(candidate())
    target = value
    for key in path:
        target = target[key] if type(key) is int else getattr(target, key)
    object.__delattr__(target, field)
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        boundary(value)


def test_candidate_payload_revalidates_mutated_scalar_and_decision_reason_type():
    value = candidate()
    object.__setattr__(value, "generation", True)
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        value.payload()

    class Text(str):
        pass

    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        DagAdmissionDecision("a" * 64, True, Text("dag_admission_candidate_only"))


@pytest.mark.parametrize("predecessors", [None, 1, {}, [None]])
def test_parser_malformed_predecessor_collection_always_has_typed_error(predecessors):
    from fleet_core.workflow.identity import canonical_json

    payload = candidate().payload()
    payload["predecessors"] = predecessors
    with pytest.raises(WorkflowValidationError, match="dag_admission_candidate_invalid"):
        DagAdmissionCandidate.parse(canonical_json(payload))
