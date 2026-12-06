"""Deterministic projections of current execution, outputs and fixed evidence."""
from __future__ import annotations

from dataclasses import dataclass

from .workflow import STEP_STATES
from .workflow_contract_types import WorkflowDefinition
from .workflow_errors import WorkflowValidationError
from .workflow_evidence import (
    ValidationEvidence,
    can_release_successor,
    delivery_state,
    validation_state,
)
from .workflow_identity import canonical_digest
from .workflow_records import WorkflowSnapshot

TERMINAL_STATES = frozenset({"succeeded", "failed", "unknown", "cancelled"})
_LIVE_STATES = frozenset({
    "dispatching", "running", "waiting_node", "waiting_external", "waiting_approval", "paused", "cancelling",
})


@dataclass(frozen=True, slots=True)
class WorkflowProjection:
    execution_state: str
    validation_state: str
    reason_code: str | None
    eligible_step: str | None
    required_outputs_ready: bool
    step_validations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WorkflowProjectionStep:
    """The bounded metadata needed by both detail and inbox projections."""
    step_key: str
    state: str
    reason_code: str | None
    dispatch_stage: str | None
    subject_digest: str | None
    required_validators: frozenset[str]
    required_outputs: frozenset[str]
    output_keys: tuple[str, ...]
    evidence: tuple[ValidationEvidence, ...]


def project_workflow(definition: WorkflowDefinition, snapshot: WorkflowSnapshot) -> WorkflowProjection:
    """O(steps + bounded evidence); no clock, random source or cached verdicts."""
    if type(definition) is not WorkflowDefinition or type(snapshot) is not WorkflowSnapshot:
        raise WorkflowValidationError("invalid_workflow_snapshot")
    if definition.snapshot != snapshot.workflow.definition_snapshot or len(snapshot.steps) != len(definition.steps):
        raise WorkflowValidationError("invalid_workflow_snapshot")
    steps = []
    for expected, step in zip(definition.steps, snapshot.steps):
        if (expected.step_key, expected.kind) != (step.step_key, step.kind) or step.state not in STEP_STATES or step.state == "skipped":
            raise WorkflowValidationError("invalid_workflow_snapshot")
        steps.append(WorkflowProjectionStep(step.step_key, step.state, step.reason_code, step.dispatch_stage,
            step.subject_digest, frozenset(f"{item.id}@{item.revision}" for item in expected.contract.validator_refs),
            frozenset(item.output_key for item in expected.contract.output_specs if item.required),
            step.output_keys, step.evidence))
    return project_workflow_metadata(tuple(steps), cancel_requested=snapshot.workflow.cancel_requested,
                                     pause_requested=snapshot.workflow.pause_requested)


def project_workflow_metadata(
    steps: tuple[WorkflowProjectionStep, ...], *, cancel_requested: bool, pause_requested: bool,
) -> WorkflowProjection:
    """One execution/validation policy, without definitions or resolved bodies."""
    if (type(steps) is not tuple or not 1 <= len(steps) <= 8
            or type(cancel_requested) is not bool or type(pause_requested) is not bool):
        raise WorkflowValidationError("invalid_workflow_snapshot")
    validations: list[str] = []
    output_ready: list[bool] = []
    states: list[str] = []
    for step in steps:
        if (type(step) is not WorkflowProjectionStep or step.state not in STEP_STATES or step.state == "skipped"
                or type(step.required_validators) is not frozenset or len(step.required_validators) > 16
                or type(step.required_outputs) is not frozenset or len(step.required_outputs) > 16):
            raise WorkflowValidationError("invalid_workflow_snapshot")
        required = step.required_validators
        verdict = "pending" if required else "not_requested"
        if step.subject_digest is not None:
            verdict = validation_state(step.subject_digest, required, step.evidence)
        validations.append(verdict)
        present = frozenset(step.output_keys)
        output_ready.append(step.required_outputs <= present)
        states.append(step.state)
    required_results = tuple(value for value in validations if value != "not_requested")
    aggregate = next((value for value in ("failed", "pending", "inconclusive") if value in required_results),
                     "passed" if required_results else "not_requested")
    execution, reason, eligible = _execution(steps, cancel_requested, pause_requested, states, validations, output_ready)
    return WorkflowProjection(execution, aggregate, reason, eligible, all(output_ready), tuple(validations))


def _execution(
    steps: tuple[WorkflowProjectionStep, ...], cancel_requested: bool, pause_requested: bool,
    states: list[str], validations: list[str], output_ready: list[bool],
) -> tuple[str, str | None, str | None]:
    if cancel_requested:
        if "unknown" in states:
            return "unknown", "stop_unconfirmed", None
        if any(step.dispatch_stage is not None and step.state not in TERMINAL_STATES for step in steps):
            return "cancelling", "cancel_requested", None
        if all(state == "succeeded" for state in states):
            return "succeeded", None if all(output_ready) else "outputs_unavailable", None
        return "cancelled", "cancel_requested", None
    for terminal in ("unknown", "failed", "cancelled"):
        if terminal in states:
            step = steps[states.index(terminal)]
            return terminal, step.reason_code, None
    if all(state == "succeeded" for state in states):
        return "succeeded", None if all(output_ready) else "outputs_unavailable", None
    active = next((step for step in steps if step.dispatch_stage is not None and step.state in _LIVE_STATES), None)
    if active is not None:
        state = "running" if active.state == "dispatching" else active.state
        return state, active.reason_code, None
    if pause_requested:
        return "paused", "pause_requested", None
    for index, step in enumerate(steps):
        if step.state != "succeeded":
            return ("waiting_node" if step.state == "waiting_node" else "running"), step.reason_code, step.step_key
        if not can_release_successor(step.state, validations[index], validation_required=validations[index] != "not_requested"):
            reason = "blocked_by_validation" if validations[index] == "failed" else "awaiting_validation"
            return "waiting_approval", reason, None
        if not output_ready[index]:
            return "waiting_approval", "outputs_unavailable", None
    raise WorkflowValidationError("invalid_workflow_snapshot")


def workflow_delivery_digest(definition_digest: str, steps: tuple[dict, ...]) -> str:
    """Canonical public delivery identity shared by detail, acceptance and inbox."""
    return canonical_digest({"definition": definition_digest, "steps": [
        {"step_key": step["step_key"], "generation": step["generation"],
         "resolved_digest": step["resolved_digest"], "subject_digest": step["subject_digest"],
         "outputs": canonical_digest(step["outputs"]),
         "evidence": canonical_digest(sorted([[item["evidence_key"], item["validator_ref"], item["subject_digest"],
             item["source"], item["result"], item["report"]["artifact_id"], item["report"]["sha256"],
             item["report"]["size"], item["report"]["content_digest"]] for item in step["evidence"]]))}
        for step in steps]})


def workflow_delivery_projection(projection: WorkflowProjection, *, acceptance_state: str,
    stored_digest: str | None, current_digest: str, validation_required: bool,
    acceptance_required: bool,
) -> tuple[str, str]:
    accepted = acceptance_state
    if accepted in ("accepted", "rejected") and stored_digest != current_digest:
        accepted = "pending" if acceptance_required else "not_requested"
    return accepted, delivery_state(projection.execution_state, projection.validation_state, accepted,
        validation_required=validation_required, acceptance_required=acceptance_required,
        required_outputs_ready=projection.required_outputs_ready)
