"""Pure, immutable contracts for the linear collaboration workbench.

The workbench is a projection over the existing Workflow authority.  This
module deliberately contains no persistence, HTTP, command dispatch, or live
template lookup.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

from hub.domain.workflow_contract import parse_definition, rebind_contract, reference_values
from hub.domain.workflow_contract_types import CatalogRef, NamedReference, WorkflowDefinition
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_identity import canonical_json, validate_reference
from hub.domain.workflow_json import decode_snapshot

PRESET_IDS: tuple[tuple[str, int], ...] = (
    ("coding-delivery", 1),
    ("investigation-plan", 1),
    ("implementation-test", 1),
)
_HEX = frozenset("0123456789abcdef")


class CollaborationWorkbenchError(ValueError):
    def __init__(self, code: str, status: int = 409) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _fixed_contract(*, objective: str, inputs: list[dict[str, object]], outputs: list[dict[str, object]],
                    capability: str, policy: str, validators: tuple[dict[str, object], ...] = ()) -> dict[str, object]:
    return {
        "schema_version": 1,
        "objective": objective,
        "input_refs": inputs,
        "output_specs": outputs,
        "capability_requirements": [{"id": capability, "revisions": [1]}],
        "policy_ref": {"id": policy, "revision": 1},
        "validator_refs": list(validators),
        "context_refs": [],
        "retry_class": "manual_only",
        "budget": {"max_tokens": 100000, "max_model_requests": 20, "max_active_seconds": 3600,
                    "max_wait_seconds": 7200},
    }


def _coding_delivery_definition() -> WorkflowDefinition:
    """Pinned product snapshot, parity checked against the original catalog.

    Keeping the value here avoids a domain-to-application import.  Changing
    this value requires a new preset revision; the existing catalog parity
    test prevents either product surface silently drifting at revision 1.
    """
    contract = {
        "schema_version": 1, "objective": "Produce a reviewed and tested code delivery", "input_refs": [],
        "output_specs": [{"output_key": "source", "kind": "code_revision", "required": True, "result_schema": {"type": "object"}},
                         {"output_key": "source_bundle", "kind": "artifact", "required": True, "max_bytes": 10485760}],
        "capability_requirements": [{"id": "coding.develop", "revisions": [1]}],
        "policy_ref": {"id": "coding-delivery", "revision": 1}, "validator_refs": [], "context_refs": [],
        "retry_class": "manual_only", "budget": {"max_tokens": 200000, "max_model_requests": 50,
            "max_active_seconds": 3600, "max_wait_seconds": 7200},
    }
    review = {**contract, "objective": "Review the fixed source revision", "input_refs": [
        {"ref_key": "source", "kind": "prior_step_output", "step_key": "develop", "output_key": "source"}],
        "output_specs": [{"output_key": "review_report", "kind": "artifact", "required": True, "max_bytes": 65536}],
        "capability_requirements": [{"id": "coding.review", "revisions": [1]}], "validator_refs": [{"id": "review-report", "revision": 1}]}
    test = {**contract, "objective": "Run the fixed coding delivery test recipe", "input_refs": [
        {"ref_key": "source", "kind": "prior_step_output", "step_key": "develop", "output_key": "source"}],
        "output_specs": [{"output_key": "test_report", "kind": "artifact", "required": True, "max_bytes": 65536},
                         {"output_key": "junit", "kind": "artifact", "required": True, "max_bytes": 65536}],
        "capability_requirements": [{"id": "coding.test", "revisions": [1]}], "validator_refs": [{"id": "test-report", "revision": 1}]}
    return parse_definition(canonical_json({"schema_version": 1, "template_id": "coding-delivery", "revision": 1,
        "acceptance_required": True, "steps": [
            {"step_key": "develop", "kind": "coding_task", "requires": [], "contract": contract},
            {"step_key": "review", "kind": "coding_task", "requires": ["develop"], "contract": review},
            {"step_key": "test", "kind": "validation", "requires": ["review"], "contract": test}]}))


def _investigation_definition() -> WorkflowDefinition:
    brief = {"ref_key": "brief", "kind": "artifact", "artifact_id": "registered-brief",
             "sha256": "0" * 64, "size": 1}
    investigate = _fixed_contract(
        objective="Investigate the fixed brief and publish bounded findings",
        inputs=[brief],
        outputs=[{"output_key": "findings", "kind": "artifact", "required": True, "max_bytes": 262144}],
        capability="collaboration.investigate", policy="collaboration-investigation",
        validators=({"id": "findings", "revision": 1},),
    )
    plan = _fixed_contract(
        objective="Turn the fixed findings artifact into a reviewable plan",
        inputs=[{"ref_key": "findings", "kind": "prior_step_output", "step_key": "investigate", "output_key": "findings"}],
        outputs=[{"output_key": "plan", "kind": "artifact", "required": True, "max_bytes": 262144}],
        capability="collaboration.plan", policy="collaboration-investigation",
        validators=({"id": "plan", "revision": 1},),
    )
    return parse_definition(canonical_json({
        "schema_version": 1, "template_id": "investigation-plan", "revision": 1,
        "acceptance_required": True,
        "steps": [
            {"step_key": "investigate", "kind": "native_run", "requires": [], "contract": investigate},
            {"step_key": "plan", "kind": "native_run", "requires": ["investigate"], "contract": plan},
        ],
    }))


def _implementation_definition() -> WorkflowDefinition:
    source = {"ref_key": "source", "kind": "code_revision", "repository_id": "registered-repository",
              "base_commit": "0" * 40, "head_commit": "1" * 40, "tree_id": "2" * 40,
              "source_bundle": {"artifact_id": "registered-source", "sha256": "0" * 64, "size": 1}}
    develop = _fixed_contract(
        objective="Implement the requested change against the fixed source revision",
        inputs=[source],
        outputs=[{"output_key": "source", "kind": "code_revision", "required": True,
                   "result_schema": {"type": "object"}},
                 {"output_key": "source_bundle", "kind": "artifact", "required": True, "max_bytes": 10485760}],
        capability="coding.develop", policy="coding-delivery",
    )
    test = _fixed_contract(
        objective="Run the fixed test recipe against the developed source revision",
        inputs=[{"ref_key": "source", "kind": "prior_step_output", "step_key": "develop", "output_key": "source"}],
        outputs=[{"output_key": "test_report", "kind": "artifact", "required": True, "max_bytes": 65536},
                 {"output_key": "junit", "kind": "artifact", "required": True, "max_bytes": 65536}],
        capability="coding.test", policy="coding-delivery",
        validators=({"id": "test-report", "revision": 1},),
    )
    return parse_definition(canonical_json({
        "schema_version": 1, "template_id": "implementation-test", "revision": 1,
        "acceptance_required": True,
        "steps": [
            {"step_key": "develop", "kind": "coding_task", "requires": [], "contract": develop},
            {"step_key": "test", "kind": "validation", "requires": ["develop"], "contract": test},
        ],
    }))


def fixed_workflow_definitions() -> tuple[WorkflowDefinition, ...]:
    """Return freshly parsed canonical snapshots for the three product presets."""
    return (_coding_delivery_definition(), _investigation_definition(), _implementation_definition())


def _definition(template_id: str, revision: int) -> WorkflowDefinition:
    if type(template_id) is not str or type(revision) is not int:
        raise CollaborationWorkbenchError("template_not_found", 404)
    for item in fixed_workflow_definitions():
        if (item.template_id, item.revision) == (template_id, revision):
            return item
    raise CollaborationWorkbenchError("template_not_found", 404)


def validate_preset_definition(definition: WorkflowDefinition) -> None:
    """Only root concrete input slots may differ from the pinned preset."""
    if type(definition) is not WorkflowDefinition:
        raise CollaborationWorkbenchError("invalid_definition_snapshot")
    try:
        if parse_definition(definition.snapshot) != definition:
            raise CollaborationWorkbenchError("invalid_definition_snapshot")
        base = _definition(definition.template_id, definition.revision)
        root = rebind_contract(base.steps[0].contract, definition.steps[0].contract.input_refs)
        raw = decode_snapshot(base.snapshot)
        raw["steps"][0]["contract"] = decode_snapshot(root.snapshot)
        if parse_definition(canonical_json(raw)) != definition:
            raise CollaborationWorkbenchError("preset_definition_conflict")
    except WorkflowValidationError as exc:
        raise CollaborationWorkbenchError("preset_definition_conflict") from exc


def opaque_target_ref(owner_id: str, workspace_id: str, target_key: str) -> str:
    for value in (owner_id, workspace_id, target_key):
        validate_reference(value)
    return "target_" + hashlib.sha256(f"{owner_id}\0{workspace_id}\0{target_key}".encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class CollaborationStepBinding:
    step_key: str
    executor_ref: CatalogRef
    capability_ref: CatalogRef
    policy_ref: CatalogRef
    target_ref: str
    node_label: str

    def __post_init__(self) -> None:
        validate_reference(self.step_key)
        if any(type(value) is not CatalogRef for value in (self.executor_ref, self.capability_ref, self.policy_ref)):
            raise CollaborationWorkbenchError("invalid_registration_ref")
        for ref in (self.executor_ref, self.capability_ref, self.policy_ref):
            validate_reference(ref.id)
            if type(ref.revision) is not int or not 1 <= ref.revision <= 9007199254740991:
                raise CollaborationWorkbenchError("invalid_registration_ref")
        if (type(self.target_ref) is not str or not self.target_ref.startswith("target_") or len(self.target_ref) != 39
                or any(c not in _HEX for c in self.target_ref[7:])):
            raise CollaborationWorkbenchError("invalid_target_ref")
        if (type(self.node_label) is not str or not 1 <= len(self.node_label) <= 128
                or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in self.node_label)):
            raise CollaborationWorkbenchError("invalid_node_label")


@dataclass(frozen=True, slots=True)
class CollaborationTemplateRegistration:
    owner_id: str
    workspace_id: str
    template_id: str
    revision: int
    definition_digest: str
    step_bindings: tuple[CollaborationStepBinding, ...]
    definition_snapshot: bytes | None = None

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.template_id):
            validate_reference(value)
        if type(self.revision) is not int or self.revision < 1 or type(self.step_bindings) is not tuple:
            raise CollaborationWorkbenchError("invalid_registration")
        if type(self.definition_digest) is not str or len(self.definition_digest) != 64 or any(c not in _HEX for c in self.definition_digest):
            raise CollaborationWorkbenchError("invalid_registration_digest")
        if any(type(item) is not CollaborationStepBinding for item in self.step_bindings):
            raise CollaborationWorkbenchError("invalid_registration")
        definition = _definition(self.template_id, self.revision)
        if self.definition_snapshot is not None:
            if type(self.definition_snapshot) is not bytes:
                raise CollaborationWorkbenchError("invalid_definition_snapshot")
            try:
                definition = parse_definition(self.definition_snapshot)
                validate_preset_definition(definition)
            except WorkflowValidationError as exc:
                raise CollaborationWorkbenchError("invalid_definition_snapshot") from exc
            if (definition.template_id, definition.revision) != (self.template_id, self.revision):
                raise CollaborationWorkbenchError("registration_definition_conflict")
        if self.definition_digest != _digest(definition.snapshot):
            raise CollaborationWorkbenchError("registration_definition_conflict")
        object.__setattr__(self, "definition_snapshot", definition.snapshot)
        if len(self.step_bindings) != len(definition.steps) or len({item.step_key for item in self.step_bindings}) != len(self.step_bindings):
            raise CollaborationWorkbenchError("registration_step_mismatch")
        for expected, binding in zip(definition.steps, self.step_bindings):
            capability = expected.contract.capability_requirements
            if (binding.step_key != expected.step_key or binding.policy_ref != expected.contract.policy_ref
                    or not capability or binding.capability_ref != CatalogRef(capability[0].id, capability[0].revisions[0])):
                raise CollaborationWorkbenchError("registration_step_mismatch")


@dataclass(frozen=True, slots=True)
class CollaborationTemplateStatus:
    template_id: str
    revision: int
    workspace_id: str
    steps: tuple[CollaborationStepBinding, ...]
    definition_digest: str
    execution_ready: bool
    readiness_code: str | None


@dataclass(frozen=True, slots=True)
class CollaborationStepContext:
    step_key: str
    generation: int
    kind: str
    target_ref: str | None
    node_label: str | None = None
    source_session_ref: str | None = None
    input_refs: tuple[NamedReference, ...] = ()
    inputs_resolved: bool = False


@dataclass(frozen=True, slots=True)
class WorkflowContext:
    owner_id: str
    workflow_id: str
    workspace_id: str
    revision: int
    definition_digest: str
    definition_snapshot: bytes
    source_session_ref: str | None
    input_refs: tuple[NamedReference, ...]
    steps: tuple[CollaborationStepContext, ...]

    def as_dict(self) -> dict[str, object]:
        return {"workflow_id": self.workflow_id, "workspace_id": self.workspace_id,
                "definition_digest": self.definition_digest, "source_session_ref": self.source_session_ref,
                "input_refs": reference_values(self.input_refs), "steps": [
                    {"step_key": item.step_key, "generation": item.generation, "kind": item.kind,
                     "target_ref": item.target_ref, "node_label": item.node_label,
                     "source_session_ref": item.source_session_ref, "input_refs": reference_values(item.input_refs),
                     "inputs_resolved": item.inputs_resolved}
                    for item in self.steps
                ]}


def project_workflow_detail(detail: dict[str, Any], context: WorkflowContext, *,
                            registration: CollaborationTemplateRegistration | None = None,
                            execution_ready: bool = False, readiness_code: str | None = "registration_required") -> dict[str, Any]:
    if type(detail) is not dict or type(context) is not WorkflowContext:
        raise CollaborationWorkbenchError("invalid_workflow_projection")
    try:
        expected = parse_definition(context.definition_snapshot)
        validate_preset_definition(expected)
    except WorkflowValidationError as exc:
        raise CollaborationWorkbenchError("workflow_snapshot_conflict") from exc
    if (context.definition_digest != _digest(context.definition_snapshot)
            or detail.get("workflow_id") != context.workflow_id or detail.get("workspace_id") != context.workspace_id):
        raise CollaborationWorkbenchError("workflow_snapshot_conflict")
    if (detail.get("template_id"), detail.get("template_revision")) != (expected.template_id, expected.revision):
        raise CollaborationWorkbenchError("workflow_snapshot_conflict")
    if detail.get("revision") != context.revision:
        raise CollaborationWorkbenchError("workflow_projection_changed")
    if registration is not None and (registration.definition_digest != context.definition_digest
                                     or registration.workspace_id != context.workspace_id or registration.owner_id != context.owner_id):
        raise CollaborationWorkbenchError("registration_definition_conflict")
    public_keys = ("workflow_id", "workspace_id", "template_id", "template_revision", "execution_state", "validation_state",
                   "acceptance_state", "revision", "reason_code", "created_at", "updated_at", "delivery_state", "delivery_digest",
                   "budget", "cancel_requested", "pause_requested", "admission_mode")
    projected = {key: detail[key] for key in public_keys if key in detail}
    budget = detail.get("budget", [])
    if type(budget) is not list or len(budget) > 8:
        raise CollaborationWorkbenchError("workflow_cardinality")
    projected["budget"] = [{key: item[key] for key in ("step_key", "reserved_tokens", "reserved_requests", "charged_tokens",
                             "charged_requests", "settlement", "cost", "cost_state") if key in item} for item in budget]
    projected["definition_digest"] = context.definition_digest
    projected["source_session_ref"] = context.source_session_ref
    projected["input_refs"] = reference_values(context.input_refs)
    steps = []
    detail_steps = detail.get("steps")
    if type(detail_steps) is not list or len(detail_steps) != len(expected.steps) or len(context.steps) != len(expected.steps):
        raise CollaborationWorkbenchError("workflow_snapshot_conflict")
    registration_steps = {item.step_key: item for item in registration.step_bindings} if registration else {}
    for declared, item, binding in zip(expected.steps, detail_steps, context.steps):
        if (type(item) is not dict or (item.get("step_key"), item.get("kind"), item.get("generation")) !=
                (binding.step_key, binding.kind, binding.generation)
                or (binding.step_key, binding.kind) != (declared.step_key, declared.kind)):
            raise CollaborationWorkbenchError("workflow_snapshot_conflict")
        if (type(item.get("outputs")) is not list or len(item["outputs"]) > 16
                or type(item.get("evidence")) is not list or len(item["evidence"]) > 32):
            raise CollaborationWorkbenchError("workflow_cardinality")
        value = {key: item[key] for key in ("step_key", "generation", "kind", "execution_state", "validation_state",
                                          "subject_digest", "reason_code") if key in item}
        value["outputs"] = [{key: output[key] for key in ("output_key", "artifact_id", "sha256", "size")} for output in item["outputs"]]
        value["evidence"] = [{**{key: evidence[key] for key in ("evidence_key", "validator_ref", "subject_digest", "source", "result")},
                              "report": {key: evidence["report"][key] for key in ("artifact_id", "sha256", "size", "content_digest")}}
                             for evidence in item["evidence"]]
        planned = registration_steps.get(binding.step_key)
        target_matches = planned is not None and planned.target_ref == binding.target_ref
        value.update({"target_ref": binding.target_ref, "node_label": planned.node_label if target_matches else None,
                      "executor_ref": {"id": planned.executor_ref.id, "revision": planned.executor_ref.revision} if target_matches else None,
                      "source_session_ref": binding.source_session_ref or context.source_session_ref,
                      "input_refs": reference_values(binding.input_refs),
                      "input_sources": reference_values(declared.contract.input_refs),
                      "inputs_resolved": binding.inputs_resolved})
        steps.append(value)
    projected["steps"] = steps
    projected["execution_ready"] = execution_ready
    projected["readiness_code"] = readiness_code
    return projected


WorkflowStepContext = CollaborationStepContext

__all__ = ["PRESET_IDS", "CollaborationWorkbenchError", "CollaborationStepBinding", "CollaborationTemplateRegistration",
           "CollaborationTemplateStatus", "CollaborationStepContext", "WorkflowStepContext", "WorkflowContext", "fixed_workflow_definitions",
           "opaque_target_ref", "project_workflow_detail", "validate_preset_definition"]
