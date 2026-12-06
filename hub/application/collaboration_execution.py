"""Trusted assembly of fixed collaboration presets over the original authorities."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from hub.application.collaboration_coding_delivery import (
    CollaborationCodingDeliveryService,
)
from hub.application.workflow_collaboration_delivery import (
    WorkflowCollaborationDeliveryService,
)
from hub.application.workflow_coordinator import RegisteredWorkflowPlan
from hub.application.workflow_templates import RegisteredWorkflowTemplate
from hub.application.workflow_text_inputs import WorkflowTextInputs
from hub.domain.collaboration_workbench import (
    CollaborationStepBinding,
    CollaborationTemplateRegistration,
    CollaborationWorkbenchError,
    opaque_target_ref,
    validate_preset_definition,
)
from hub.domain.workflow_contract_types import CatalogRef, WorkflowDefinition
from hub.infrastructure.collaboration_run_executor import CollaborationRunStepExecutor
from hub.infrastructure.workflow_run_executor import RegisteredRunTarget


@dataclass(frozen=True, slots=True)
class CollaborationExecutionRegistration:
    template: RegisteredWorkflowTemplate
    workbench: CollaborationTemplateRegistration
    plans: tuple[RegisteredWorkflowPlan, ...]
    executors: tuple[tuple[str, str, str, CollaborationRunStepExecutor], ...]
    hub_input_targets: tuple


def register_collaboration_execution(definition: WorkflowDefinition, step_targets: tuple[RegisteredRunTarget, ...], *,
        workflows, artifacts, clock, coding_delivery: CollaborationCodingDeliveryService,
        native_delivery: WorkflowCollaborationDeliveryService | None = None, test_execution=None,
        legacy_control=None, node_labels: tuple[str, ...] = ()) -> CollaborationExecutionRegistration:
    """Accept trusted registrations only; operator bodies cannot select execution."""
    validate_preset_definition(definition)
    if definition.template_id not in ("investigation-plan", "implementation-test"):
        raise CollaborationWorkbenchError("executor_unsupported")
    if type(step_targets) is not tuple or len(step_targets) != len(definition.steps) or any(type(item) is not RegisteredRunTarget for item in step_targets):
        raise CollaborationWorkbenchError("invalid_registration")
    owner, workspace = step_targets[0].owner_id, step_targets[0].workspace_id
    if any((item.owner_id, item.workspace_id) != (owner, workspace) for item in step_targets):
        raise CollaborationWorkbenchError("invalid_registration")
    if len({item.target_key for item in step_targets}) != len(step_targets):
        raise CollaborationWorkbenchError("invalid_registration")
    if node_labels and (type(node_labels) is not tuple or len(node_labels) != len(step_targets)):
        raise CollaborationWorkbenchError("invalid_node_label")
    native = native_delivery
    if definition.template_id == "investigation-plan" and native is None:
        from hub.infrastructure.workflow_delivery_repository import (
            WorkflowDeliveryRepository,
        )

        native = WorkflowCollaborationDeliveryService(WorkflowDeliveryRepository(workflows), artifacts, clock=clock)
    executors = tuple(CollaborationRunStepExecutor(workflows, target, clock=clock, legacy_control=legacy_control,
        text_inputs=WorkflowTextInputs(artifacts), collaboration_delivery=native, coding_delivery=coding_delivery,
        test_execution=test_execution) for target in step_targets)
    for step, executor in zip(definition.steps, executors):
        if executor.supports_workflow(definition, step.step_key) is not True:
            raise CollaborationWorkbenchError("executor_unsupported")
    digest = hashlib.sha256(definition.snapshot).hexdigest()
    plans = tuple(RegisteredWorkflowPlan(owner, workspace, digest, step.step_key, target.adapter_ref,
        target.policy_ref, target.target_key, 1, 0, 1) for step, target in zip(definition.steps, step_targets))
    bindings = tuple(CollaborationStepBinding(step.step_key, target.adapter_ref,
        CatalogRef(step.contract.capability_requirements[0].id, step.contract.capability_requirements[0].revisions[0]),
        target.policy_ref, opaque_target_ref(owner, workspace, target.target_key),
        node_labels[index] if node_labels else target.target_key)
        for index, (step, target) in enumerate(zip(definition.steps, step_targets)))
    return CollaborationExecutionRegistration(
        RegisteredWorkflowTemplate(owner, workspace, definition),
        CollaborationTemplateRegistration(owner, workspace, definition.template_id, definition.revision, digest, bindings, definition.snapshot),
        plans, tuple((owner, workspace, target.target_key, executor) for target, executor in zip(step_targets, executors)),
        tuple(item for target in step_targets if (item := target.hub_input_target()) is not None),
    )


__all__ = ["CollaborationExecutionRegistration", "register_collaboration_execution"]
