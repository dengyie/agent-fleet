"""Pure schema 2 current-state projection; no admission or delivery authority."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace

from fleet_core.workflow.contract import _contract, _contract_dict, _id, _integer, _resolve, parse_contract, parse_resolved, rebind_contract
from fleet_core.workflow.contract_types import InputBinding, PriorOutputReference
from fleet_core.workflow.dag import WorkflowDagDefinition
from fleet_core.workflow.dag_resolver import DAG_CURRENT_STATES, _typed_equal, validated_dag_definition
from fleet_core.workflow.identity import digest_value, validate_reference

from .workflow_errors import WorkflowValidationError
from .workflow_evidence import ValidationEvidence, can_release_successor, validation_state
from .workflow_records import WorkflowRecord, WorkflowSnapshot, WorkflowStepRecord

_CONFIRMED_TERMINALS = frozenset({"succeeded", "failed", "cancelled"})
_DISPATCH_STAGES = frozenset({"intent", "sending", "bound", "unknown"})
_ALWAYS_OCCUPIED = frozenset({"dispatching", "running", "waiting_external", "cancelling", "unknown"})
_PROPOSABLE = frozenset({"pending", "ready", "waiting_node"})
_DELIVERY_REQUIRED_FACTS = ("current_output_references", "current_evidence_headers", "stored_acceptance_digest")


@dataclass(frozen=True, slots=True)
class WorkflowDagProjection:
    execution_state: str
    validation_state: str
    reason_code: str | None
    ready_steps: tuple[str, ...]
    active_steps: tuple[str, ...]
    cancel_steps: tuple[str, ...]
    required_outputs_ready: bool
    step_validations: tuple[tuple[str, str], ...]
    all_steps_succeeded: bool
    delivery_digest: None = None
    delivery_state: str = "unavailable"
    delivery_required_facts: tuple[str, ...] = _DELIVERY_REQUIRED_FACTS


def _step_facts(expected, row: WorkflowStepRecord, workflow: WorkflowRecord, definition: WorkflowDagDefinition) -> tuple[str, bool]:
    if (type(row) is not WorkflowStepRecord or row.kind != expected.kind
            or type(row.state) is not str or row.state not in DAG_CURRENT_STATES):
        raise WorkflowValidationError("invalid_workflow_snapshot")
    generation = _integer(row.generation)
    if generation > expected.contract.budget.max_generations:
        raise WorkflowValidationError("invalid_current_generation")
    if row.reason_code is not None:
        validate_reference(row.reason_code)
    if row.dispatch_stage is not None and (type(row.dispatch_stage) is not str or row.dispatch_stage not in _DISPATCH_STAGES):
        raise WorkflowValidationError("invalid_dispatch_stage")
    if row.dispatch_stage is not None and row.state in {"pending", "ready"}:
        raise WorkflowValidationError("invalid_dispatch_state")
    if type(row.contract_snapshot) is not bytes:
        raise WorkflowValidationError("invalid_contract_snapshot")
    contract = parse_contract(row.contract_snapshot)
    if contract.snapshot != row.contract_snapshot or not _typed_equal(rebind_contract(expected.contract, contract.input_refs), contract):
        raise WorkflowValidationError("invalid_contract_snapshot")
    if (row.resolved_snapshot is None) != (row.resolved_digest is None):
        raise WorkflowValidationError("invalid_resolved_snapshot")
    if row.resolved_snapshot is not None:
        if type(row.resolved_snapshot) is not bytes:
            raise WorkflowValidationError("invalid_resolved_snapshot")
        resolved = parse_resolved(row.resolved_snapshot)
        if (resolved.snapshot != row.resolved_snapshot or resolved.digest != row.resolved_digest
                or (resolved.owner_id, resolved.workspace_id, resolved.step_key) != (workflow.owner_id, workflow.workspace_id, row.step_key)):
            raise WorkflowValidationError("invalid_resolved_snapshot")
        payload = json.loads(resolved.snapshot)
        if (payload["template_id"], payload["template_revision"]) != (definition.template_id, definition.revision):
            raise WorkflowValidationError("invalid_resolved_snapshot")
        # Recheck the original contract shape and concrete input constraints.
        # This does not prove publication or generation pins, absent here.
        sources = {item.ref_key: item.reference for item in contract.input_refs if type(item.reference) is PriorOutputReference}
        bindings = {item.ref_key: InputBinding(item.ref_key, workflow.owner_id, workflow.workspace_id,
                                               item.reference, sources.get(item.ref_key))
                    for item in resolved.contract.input_refs + resolved.contract.context_refs}
        if set(bindings) != {item.ref_key for item in contract.input_refs + contract.context_refs}:
            raise WorkflowValidationError("invalid_resolved_snapshot")
        outputs = {(item.step_key, output.output_key): output for item in definition.steps for output in item.contract.output_specs}
        shaped = _contract(_contract_dict(replace(
            contract, input_refs=tuple(_resolve(item, bindings, outputs) for item in contract.input_refs),
            context_refs=tuple(_resolve(item, bindings, outputs, context=True, schema_version=contract.schema_version)
                               for item in contract.context_refs), snapshot=b"",
        )))
        if not _typed_equal(shaped, resolved.contract):
            raise WorkflowValidationError("invalid_resolved_snapshot")
    if type(row.output_keys) is not tuple or len(row.output_keys) > 16:
        raise WorkflowValidationError("invalid_output_set")
    declared_outputs = {item.output_key for item in contract.output_specs}
    present = frozenset(_id(key) for key in row.output_keys)
    if len(present) != len(row.output_keys) or not present <= declared_outputs:
        raise WorkflowValidationError("invalid_output_set")
    required = frozenset(f"{item.id}@{item.revision}" for item in contract.validator_refs)
    if type(row.evidence) is not tuple or len(row.evidence) > 32:
        raise WorkflowValidationError("invalid_evidence_set")
    seen: dict[str, ValidationEvidence] = {}
    for item in row.evidence:
        if type(item) is not ValidationEvidence:
            raise WorkflowValidationError("invalid_evidence")
        # Validate even without a current subject; cached verdicts are not facts.
        ValidationEvidence(item.evidence_key, item.validator_ref, item.subject_digest, item.result)
        previous = seen.get(item.evidence_key)
        if previous is not None and not _typed_equal(previous, item):
            raise WorkflowValidationError("evidence_conflict")
        seen[item.evidence_key] = item
    verdict = "pending" if required else "not_requested"
    if row.subject_digest is not None:
        digest_value(row.subject_digest)
        verdict = validation_state(row.subject_digest, required, row.evidence)
    return verdict, all(item.output_key in present for item in contract.output_specs if item.required)


def project_dag_workflow(definition: WorkflowDagDefinition, snapshot: WorkflowSnapshot) -> WorkflowDagProjection:
    """Propose graph-ready work from bounded current facts, never grant dispatch.

    Unknown and unconfirmed stop retain occupancy. Ready proposals include all
    graph-ready steps; same-transaction admission still checks max_parallel,
    producer pins, budgets, trust, policy and isolation. Delivery identity cannot
    be calculated from WorkflowSnapshot's output keys and evidence summaries.
    """
    definition = validated_dag_definition(definition)
    if type(snapshot) is not WorkflowSnapshot or type(snapshot.workflow) is not WorkflowRecord:
        raise WorkflowValidationError("invalid_workflow_snapshot")
    workflow = snapshot.workflow
    if (type(workflow.definition_snapshot) is not bytes or workflow.definition_snapshot != definition.snapshot
            or workflow.definition_digest != hashlib.sha256(definition.snapshot).hexdigest()
            or type(workflow.cancel_requested) is not bool or type(workflow.pause_requested) is not bool
            or type(snapshot.admission_mode) is not str or snapshot.admission_mode not in {"open", "drain", "frozen"}
            or type(snapshot.steps) is not tuple or len(snapshot.steps) != len(definition.steps)):
        raise WorkflowValidationError("invalid_workflow_snapshot")
    validate_reference(workflow.owner_id)
    _id(workflow.workspace_id)
    validate_reference(workflow.workflow_id)
    declared = {item.step_key: item for item in definition.steps}
    rows: dict[str, WorkflowStepRecord] = {}
    facts: dict[str, tuple[str, bool]] = {}
    for row in snapshot.steps:
        if type(row) is not WorkflowStepRecord:
            raise WorkflowValidationError("invalid_workflow_snapshot")
        key = _id(row.step_key)
        if key not in declared or key in rows:
            raise WorkflowValidationError("invalid_workflow_snapshot")
        facts[key] = _step_facts(declared[key], row, workflow, definition)
        rows[key] = row
    order = tuple(item.step_key for item in definition.steps)
    validations = tuple((key, facts[key][0]) for key in order)
    required_results = tuple(verdict for _, verdict in validations if verdict != "not_requested")
    aggregate = next((verdict for verdict in ("failed", "pending", "inconclusive") if verdict in required_results),
                     "passed" if required_results else "not_requested")
    outputs_ready = all(facts[key][1] for key in order)
    all_succeeded = all(rows[key].state == "succeeded" for key in order)
    active = tuple(key for key in order if rows[key].state in _ALWAYS_OCCUPIED
                   or (rows[key].dispatch_stage is not None and rows[key].state not in _CONFIRMED_TERMINALS))
    failed = tuple(key for key in order if rows[key].state == "failed")
    cancelled = tuple(key for key in order if rows[key].state == "cancelled")
    unknown = tuple(key for key in order if rows[key].state == "unknown")
    stopping = any(rows[key].state == "cancelling" for key in order)
    fail_fast = bool(failed or cancelled or aggregate == "failed")
    cancel = tuple(key for key in active if rows[key].state != "cancelling") if workflow.cancel_requested or fail_fast else ()
    ready: tuple[str, ...] = ()
    if (not workflow.cancel_requested and not workflow.pause_requested and not fail_fast
            and not unknown and not stopping and snapshot.admission_mode == "open"):
        ready = tuple(key for key in order if rows[key].state in _PROPOSABLE and key not in active
                      and all(can_release_successor(rows[parent].state, facts[parent][0],
                                                    validation_required=facts[parent][0] != "not_requested")
                              and facts[parent][1] for parent in declared[key].requires))
    if unknown:
        execution, reason = "unknown", "stop_unconfirmed" if workflow.cancel_requested or fail_fast else rows[unknown[0]].reason_code or "needs_reconciliation"
    elif failed:
        execution, reason = "failed", rows[failed[0]].reason_code or "execution_failed"
    elif all_succeeded:
        execution = "succeeded"
        reason = ("blocked_by_validation" if aggregate == "failed" else "awaiting_validation"
                  if aggregate in {"pending", "inconclusive"} else "outputs_unavailable" if not outputs_ready else None)
    elif workflow.cancel_requested:
        execution, reason = ("cancelling" if active else "cancelled"), "cancel_requested"
    elif cancelled:
        execution, reason = "cancelled", rows[cancelled[0]].reason_code or "step_cancelled"
    elif aggregate == "failed":
        execution, reason = "failed", "blocked_by_validation"
    elif stopping:
        execution, reason = "cancelling", "stop_unconfirmed"
    elif workflow.pause_requested:
        execution, reason = "paused", "pause_requested"
    elif ready:
        execution, reason = "running", None
    elif active:
        state = next((rows[key].state for key in active if rows[key].state in {"dispatching", "running"}), rows[active[0]].state)
        execution, reason = ("running" if state == "dispatching" else state), rows[active[0]].reason_code
    elif snapshot.admission_mode != "open":
        execution, reason = "queued", "admission_closed"
    else:
        blocked_validation = any(rows[key].state == "succeeded" and facts[key][0] in {"pending", "inconclusive"} for key in order)
        blocked_outputs = any(rows[key].state == "succeeded" and not facts[key][1] for key in order)
        if blocked_validation or blocked_outputs:
            execution, reason = "waiting_approval", "awaiting_validation" if blocked_validation else "outputs_unavailable"
        else:
            first = next(rows[key] for key in order if rows[key].state != "succeeded")
            execution, reason = first.state if first.state in {"waiting_node", "waiting_approval", "paused"} else "running", first.reason_code
    return WorkflowDagProjection(execution, aggregate, reason, ready, active, cancel, outputs_ready, validations, all_succeeded)
