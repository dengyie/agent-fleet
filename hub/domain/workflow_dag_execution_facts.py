"""Complete immutable execution metadata for the schema-2 DAG projection.

These values carry no dispatch, admission, publication, evidence, or budget
authority.  They are a bounded read model which is checked again by the
existing pure projection and resolver.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, fields, is_dataclass

from fleet_core.workflow.contract import _artifact as parse_artifact
from fleet_core.workflow.contract import parse_contract, parse_resolved, rebind_contract
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag import WorkflowDagDefinition, parse_dag_definition
from fleet_core.workflow.dag_resolver import DAG_CURRENT_STATES
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import (
    digest_value,
    dispatch_token,
    validate_reference,
)
from hub.domain.workflow_dag_projection import (
    WorkflowDagProjection,
    project_dag_workflow,
)
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_records import (
    WorkflowRecord,
    WorkflowSnapshot,
    WorkflowStepRecord,
)

MAX_CURRENT_STEPS = 32
MAX_OUTPUTS = 512
MAX_EVIDENCE = 1024
MAX_DISPATCHES = 32
MAX_BUDGET_RESERVATIONS = 1024
MAX_SAFE_INTEGER = 9007199254740991
_BUDGET_STATES = frozenset({"reserved", "unknown", "settled"})
_VALIDATIONS = frozenset({"not_requested", "pending", "passed", "failed", "inconclusive"})
_WORKFLOW_STATES = (DAG_CURRENT_STATES - {"pending", "ready", "dispatching"}) | {"queued"}
_MISSING = object()


@dataclass(frozen=True, slots=True)
class DagExecutionScope:
    owner_id: str
    workspace_id: str
    workflow_id: str
    definition_digest: str
    workflow_revision: int


@dataclass(frozen=True, slots=True)
class DagEvidenceFact:
    step_key: str
    generation: int
    evidence: ValidationEvidence
    source: str
    report: ArtifactReference
    content_digest: str


@dataclass(frozen=True, slots=True)
class DagArtifactOutputFact:
    step_key: str
    generation: int
    output_key: str
    state: str
    artifact: ArtifactReference


@dataclass(frozen=True, slots=True)
class DagCodePublicationOutputFact:
    step_key: str
    generation: int
    output_key: str
    state: str
    publication_artifact: ArtifactReference


DagOutputFact = DagArtifactOutputFact | DagCodePublicationOutputFact


@dataclass(frozen=True, slots=True)
class DagDispatchFact:
    step_key: str
    generation: int
    token: str
    payload_hash: str
    stage: str
    target_key: str
    binding: ExecutionBinding | None


@dataclass(frozen=True, slots=True)
class DagRootBudgetFact:
    max_tokens: int
    max_requests: int
    charged_tokens: int
    charged_requests: int
    settlement: str


@dataclass(frozen=True, slots=True)
class DagStepBudgetFact:
    step_key: str
    generation: int
    is_current: bool
    reserved_tokens: int
    reserved_requests: int
    settlement: str
    charged_tokens: int | None
    charged_requests: int | None
    child_request_id: str | None


@dataclass(frozen=True, slots=True)
class DagExecutionFacts:
    scope: DagExecutionScope
    workflow: WorkflowRecord
    definition: WorkflowDagDefinition
    steps: tuple[WorkflowStepRecord, ...]
    evidence_headers: tuple[DagEvidenceFact, ...]
    outputs: tuple[DagOutputFact, ...]
    dispatches: tuple[DagDispatchFact, ...]
    root_budget: DagRootBudgetFact | None
    step_budgets: tuple[DagStepBudgetFact, ...]
    event_sequence: int
    admission_mode: str


def _invalid() -> WorkflowValidationError:
    return WorkflowValidationError("dag_execution_facts_invalid")


def _require_fields(value: object, expected_type: type, *, code: str = "dag_execution_facts_invalid") -> None:
    """Check a known slotted value before reading any of its fields."""
    if type(value) is not expected_type or any(
            getattr(value, field.name, _MISSING) is _MISSING for field in fields(expected_type)):
        raise WorkflowValidationError(code)


def _same_value(expected: object, actual: object) -> bool:
    """Compare against a complete bounded canonical value, including slots."""
    if type(expected) is not type(actual):
        return False
    if is_dataclass(expected):
        return all(_same_value(getattr(expected, field.name), getattr(actual, field.name, _MISSING))
                   for field in fields(expected))
    if type(expected) is tuple:
        return len(expected) == len(actual) and all(
            _same_value(left, right) for left, right in zip(expected, actual))
    return expected == actual


def _counter(value: object, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= MAX_SAFE_INTEGER:
        raise _invalid()


def _finite_time(value: object) -> None:
    if type(value) not in (int, float) or not 0 <= value <= 253402300799:
        raise _invalid()


def _artifact(value: object, *, max_bytes: int | None = None) -> None:
    _require_fields(value, ArtifactReference)
    validate_reference(value.artifact_id)
    digest_value(value.sha256)
    _counter(value.size)
    if not _same_value(parse_artifact({"artifact_id": value.artifact_id, "sha256": value.sha256, "size": value.size}), value):
        raise _invalid()
    if max_bytes is not None and value.size > max_bytes:
        raise _invalid()


def validate_execution_facts(facts: DagExecutionFacts) -> DagExecutionFacts:
    """Validate exact immutable types and bidirectional snapshot closure."""
    _require_fields(facts, DagExecutionFacts)
    _require_fields(facts.scope, DagExecutionScope)
    _require_fields(facts.workflow, WorkflowRecord)
    scope, workflow = facts.scope, facts.workflow
    validate_reference(scope.owner_id)
    validate_reference(scope.workspace_id)
    validate_reference(scope.workflow_id)
    digest_value(scope.definition_digest)
    digest_value(workflow.definition_digest)
    _counter(scope.workflow_revision, minimum=1)
    if (type(workflow.workflow_definition_version) is not int or workflow.workflow_definition_version != 2
            or type(workflow.workflow_id) is not str or type(workflow.owner_id) is not str
            or type(workflow.workspace_id) is not str
            or (workflow.owner_id, workflow.workspace_id, workflow.workflow_id, workflow.revision,
                workflow.definition_digest) != (scope.owner_id, scope.workspace_id, scope.workflow_id,
                                                 scope.workflow_revision, scope.definition_digest)
            or type(workflow.revision) is not int
            or type(workflow.cancel_requested) is not bool or type(workflow.pause_requested) is not bool
            or type(workflow.definition_snapshot) is not bytes
            or hashlib.sha256(workflow.definition_snapshot).hexdigest() != workflow.definition_digest):
        raise _invalid()
    if (type(workflow.execution_state) is not str or workflow.execution_state not in _WORKFLOW_STATES
            or type(workflow.validation_state) is not str or workflow.validation_state not in _VALIDATIONS
            or type(workflow.acceptance_state) is not str or workflow.acceptance_state not in {"not_requested", "pending", "accepted", "rejected"}):
        raise _invalid()
    if workflow.reason_code is not None:
        validate_reference(workflow.reason_code)
    _finite_time(workflow.next_poll_at)
    _finite_time(workflow.created_at)
    _finite_time(workflow.updated_at)
    _require_fields(facts.definition, WorkflowDagDefinition)
    if type(facts.definition.snapshot) is not bytes:
        raise _invalid()
    definition = parse_dag_definition(facts.definition.snapshot)
    if not _same_value(definition, facts.definition):
        raise _invalid()
    if (definition.snapshot != workflow.definition_snapshot or type(facts.admission_mode) is not str
            or facts.admission_mode not in {"open", "drain", "frozen"}):
        raise _invalid()
    _counter(facts.event_sequence, minimum=1)
    if (type(facts.steps) is not tuple or len(facts.steps) != len(definition.steps)
            or len(facts.steps) > MAX_CURRENT_STEPS):
        raise _invalid()
    expected = {item.step_key: item for item in definition.steps}
    rows: dict[str, WorkflowStepRecord] = {}
    for row in facts.steps:
        _require_fields(row, WorkflowStepRecord)
        if (type(row.step_key) is not str
                or row.step_key not in expected or row.step_key in rows):
            raise _invalid()
        declared = expected[row.step_key]
        if (type(row.generation) is not int or row.generation < 1 or row.generation > declared.contract.budget.max_generations
                or type(row.kind) is not str or row.kind != declared.kind or type(row.state) is not str
                or row.state not in DAG_CURRENT_STATES
                or type(row.validation_state) is not str or row.validation_state not in _VALIDATIONS
                or type(row.contract_snapshot) is not bytes
                or (row.resolved_snapshot is None) != (row.resolved_digest is None)):
            raise _invalid()
        if row.reason_code is not None:
            validate_reference(row.reason_code)
        if row.target_key is not None:
            validate_reference(row.target_key)
        if row.subject_digest is not None:
            digest_value(row.subject_digest)
        for deadline in (row.active_deadline, row.wait_deadline):
            if deadline is not None:
                _finite_time(deadline)
        contract = parse_contract(row.contract_snapshot)
        if (contract.snapshot != row.contract_snapshot
                or not _same_value(rebind_contract(declared.contract, contract.input_refs), contract)):
            raise _invalid()
        if row.resolved_snapshot is not None:
            digest_value(row.resolved_digest)
            resolved = parse_resolved(row.resolved_snapshot)
            if (resolved.snapshot != row.resolved_snapshot or resolved.digest != row.resolved_digest
                    or (resolved.owner_id, resolved.workspace_id, resolved.step_key) !=
                    (scope.owner_id, scope.workspace_id, row.step_key)):
                raise _invalid()
        if (type(row.output_keys) is not tuple or len(row.output_keys) > 16
                or any(type(key) is not str for key in row.output_keys)
                or len(set(row.output_keys)) != len(row.output_keys)):
            raise _invalid()
        if type(row.evidence) is not tuple or len(row.evidence) > 32:
            raise _invalid()
        for evidence in row.evidence:
            _require_fields(evidence, ValidationEvidence)
        rows[row.step_key] = row
    if set(rows) != set(expected):
        raise _invalid()

    step_order = tuple(item.step_key for item in definition.steps)
    if tuple(row.step_key for row in facts.steps) != step_order:
        raise _invalid()
    validators = {key: frozenset(f"{item.id}@{item.revision}" for item in expected[key].contract.validator_refs)
                  for key in step_order}
    artifact_identities: dict[str, ArtifactReference] = {}

    def remember(reference: ArtifactReference) -> None:
        previous = artifact_identities.get(reference.artifact_id)
        if previous is not None and not _same_value(previous, reference):
            raise _invalid()
        artifact_identities[reference.artifact_id] = reference

    evidence_by_step: dict[str, list[ValidationEvidence]] = {key: [] for key in step_order}
    if type(facts.evidence_headers) is not tuple or len(facts.evidence_headers) > MAX_EVIDENCE:
        raise _invalid()
    previous_evidence = None
    evidence_keys = set()
    for fact in facts.evidence_headers:
        _require_fields(fact, DagEvidenceFact)
        _require_fields(fact.evidence, ValidationEvidence)
        if type(fact.step_key) is not str or type(fact.generation) is not int:
            raise _invalid()
        ValidationEvidence(fact.evidence.evidence_key, fact.evidence.validator_ref, fact.evidence.subject_digest, fact.evidence.result)
        row = rows.get(fact.step_key)
        key = (fact.step_key, fact.generation, fact.evidence.evidence_key)
        if (row is None or fact.generation != row.generation or (previous_evidence is not None and key <= previous_evidence)
                or fact.evidence.evidence_key in evidence_keys
                or fact.evidence.validator_ref not in validators[fact.step_key]
                or row.subject_digest != fact.evidence.subject_digest):
            raise _invalid()
        evidence_keys.add(fact.evidence.evidence_key)
        previous_evidence = key
        validate_reference(fact.source)
        _artifact(fact.report, max_bytes=65536)
        remember(fact.report)
        digest_value(fact.content_digest)
        evidence_by_step[fact.step_key].append(fact.evidence)
    if any(tuple(evidence_by_step[key]) != rows[key].evidence for key in step_order):
        raise _invalid()

    output_specs = {(item.step_key, spec.output_key): spec for item in definition.steps for spec in item.contract.output_specs}
    output_keys: dict[str, list[str]] = {key: [] for key in step_order}
    if type(facts.outputs) is not tuple or len(facts.outputs) > MAX_OUTPUTS:
        raise _invalid()
    previous_output = None
    for fact in facts.outputs:
        if type(fact) not in (DagArtifactOutputFact, DagCodePublicationOutputFact):
            raise _invalid()
        _require_fields(fact, type(fact))
        if (type(fact.step_key) is not str or type(fact.generation) is not int
                or type(fact.output_key) is not str or type(fact.state) is not str):
            raise _invalid()
        row = rows.get(fact.step_key)
        key = (fact.step_key, fact.generation, fact.output_key)
        spec = output_specs.get((fact.step_key, fact.output_key))
        if (row is None or spec is None or fact.generation != row.generation or fact.state != row.state
                or (previous_output is not None and key <= previous_output)):
            raise _invalid()
        previous_output = key
        output_keys[fact.step_key].append(fact.output_key)
        reference = fact.artifact if type(fact) is DagArtifactOutputFact else fact.publication_artifact
        maximum = spec.max_bytes if spec.kind == "artifact" else 65536
        _artifact(reference, max_bytes=maximum)
        remember(reference)
        if (spec.kind == "code_revision") != (type(fact) is DagCodePublicationOutputFact):
            raise _invalid()
    if any(tuple(output_keys[key]) != rows[key].output_keys for key in step_order):
        raise _invalid()

    if type(facts.dispatches) is not tuple or len(facts.dispatches) > MAX_DISPATCHES:
        raise _invalid()
    stages: dict[str, str] = {}
    previous_dispatch = None
    for fact in facts.dispatches:
        _require_fields(fact, DagDispatchFact)
        if (type(fact.step_key) is not str
                or type(fact.generation) is not int):
            raise _invalid()
        row = rows.get(fact.step_key)
        key = (fact.step_key, fact.generation)
        if (row is None or row.generation != fact.generation
                or (previous_dispatch is not None and key <= previous_dispatch)):
            raise _invalid()
        previous_dispatch = key
        if (type(fact.stage) is not str or fact.stage not in {"intent", "sending", "bound", "unknown"}
                or type(fact.target_key) is not str or fact.target_key != row.target_key
                or type(fact.token) is not str or type(fact.payload_hash) is not str
                or row.resolved_digest is None or fact.payload_hash != row.resolved_digest
                or fact.token != dispatch_token(scope.owner_id, scope.workflow_id, row.step_key, row.generation)):
            raise _invalid()
        validate_reference(fact.target_key)
        if fact.binding is not None:
            binding = fact.binding
            _require_fields(binding, ExecutionBinding)
            if (any(type(value) is not str for value in (binding.owner_id, binding.workspace_id,
                    binding.target_key, binding.token, binding.payload_hash, binding.kind, binding.execution_id))
                    or binding.run_id is not None and type(binding.run_id) is not str
                    or (binding.owner_id, binding.workspace_id, binding.target_key,
                    binding.token, binding.payload_hash) != (scope.owner_id, scope.workspace_id, fact.target_key,
                                                              fact.token, fact.payload_hash)):
                raise _invalid()
            ExecutionBinding(binding.owner_id, binding.workspace_id, binding.target_key, binding.token,
                             binding.payload_hash, binding.kind, binding.execution_id, binding.run_id)
        if fact.stage == "bound" and fact.binding is None:
            raise _invalid()
        if fact.stage in {"intent", "sending"} and fact.binding is not None:
            raise _invalid()
        stages[fact.step_key] = fact.stage
    for key, row in rows.items():
        if row.dispatch_stage != stages.get(key):
            raise _invalid()

    if facts.root_budget is not None:
        root = facts.root_budget
        _require_fields(root, DagRootBudgetFact)
        if (root.max_tokens, root.max_requests) != (
                definition.budget.max_tokens, definition.budget.max_model_requests):
            raise _invalid()
        for value in (root.max_tokens, root.max_requests, root.charged_tokens, root.charged_requests):
            _counter(value)
        if type(root.settlement) is not str or root.settlement not in _BUDGET_STATES:
            raise _invalid()
    if type(facts.step_budgets) is not tuple or len(facts.step_budgets) > MAX_BUDGET_RESERVATIONS:
        raise _invalid()
    previous_budget = None
    children = set()
    for item in facts.step_budgets:
        _require_fields(item, DagStepBudgetFact)
        if type(item.step_key) is not str:
            raise _invalid()
        declared = expected.get(item.step_key)
        current = rows.get(item.step_key)
        key = (item.step_key, item.generation)
        if (declared is None or type(item.generation) is not int or item.generation < 1
                or item.generation > declared.contract.budget.max_generations or item.generation > current.generation
                or type(item.is_current) is not bool or (previous_budget is not None and key <= previous_budget)
                or type(item.settlement) is not str or item.settlement not in _BUDGET_STATES
                or type(item.reserved_tokens) is not int or type(item.reserved_requests) is not int):
            raise _invalid()
        previous_budget = key
        if item.is_current != (current is not None and current.generation == item.generation):
            raise _invalid()
        _counter(item.reserved_tokens)
        _counter(item.reserved_requests)
        if item.reserved_tokens > declared.contract.budget.max_tokens or item.reserved_requests > declared.contract.budget.max_model_requests:
            raise _invalid()
        for charge in (item.charged_tokens, item.charged_requests):
            if charge is not None:
                _counter(charge)
        if item.settlement == "settled" and (item.charged_tokens is None or item.charged_requests is None):
            raise _invalid()
        if item.child_request_id is not None:
            validate_reference(item.child_request_id)
            if item.child_request_id in children:
                raise _invalid()
            children.add(item.child_request_id)
    # Reuse the original canonical contract/resolved/state checks as well.
    # This remains a pure proposal; it cannot admit a step or certify delivery.
    project_dag_workflow(definition, WorkflowSnapshot(workflow, facts.steps, facts.admission_mode))
    return facts


def to_projection_snapshot(facts: DagExecutionFacts) -> WorkflowSnapshot:
    facts = validate_execution_facts(facts)
    return WorkflowSnapshot(facts.workflow, facts.steps, facts.admission_mode)


def project_execution_facts(facts: DagExecutionFacts) -> WorkflowDagProjection:
    facts = validate_execution_facts(facts)
    return project_dag_workflow(facts.definition, WorkflowSnapshot(facts.workflow, facts.steps, facts.admission_mode))
