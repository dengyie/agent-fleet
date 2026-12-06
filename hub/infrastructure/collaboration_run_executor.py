"""Fixed collaboration adapter over the original Run executor and dispatch journal."""
from __future__ import annotations

from hub.application.collaboration_coding_delivery import (
    CollaborationCodingDeliveryService,
)
from hub.application.workflow_collaboration_delivery import (
    WorkflowCollaborationDeliveryError,
    WorkflowCollaborationDeliveryService,
)
from hub.application.workflow_dispatch import WorkflowDispatchError
from hub.domain.collaboration_execution import fixed_collaboration_step
from hub.domain.collaboration_workbench import validate_preset_definition
from hub.domain.workflow_contract_types import CatalogRef, WorkflowDefinition
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_execution import ExecutionBinding, ExecutionObservation
from hub.domain.workflow_json import decode_snapshot
from hub.platform.async_io import run_owned_io

from .workflow_run_executor import RunStepExecutor


class CollaborationRunStepExecutor(RunStepExecutor):
    """Use all original Run lifecycle guarantees, adding only fixed publication."""

    def __init__(self, *args, collaboration_delivery: WorkflowCollaborationDeliveryService | None = None,
                 coding_delivery: CollaborationCodingDeliveryService | None = None,
                 test_execution=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.collaboration_delivery = collaboration_delivery
        self.coding_delivery = coding_delivery
        self.test_execution = test_execution

    def supports_workflow(self, definition: WorkflowDefinition, step_key: str) -> bool:
        try:
            validate_preset_definition(definition)
            step = next(item for item in definition.steps if item.step_key == step_key)
            capability = step.contract.capability_requirements[0]
            if (self.target.policy_ref != step.contract.policy_ref
                    or self.target.adapter_ref != CatalogRef(capability.id, capability.revisions[0])):
                return False
            if definition.template_id == "investigation-plan":
                return (self.target.inline_text_inputs and self.target.legacy_task is None and self.target.test_recipe is None
                        and self.target.review_adapter is None and self.target.source_repository_id is None
                        and step.kind == "native_run" and self.collaboration_delivery is not None and self.text_inputs is not None
                        and decode_snapshot(self.target.config_snapshot).get("tool_policy") == "acceptance_read_only")
            if definition.template_id == "implementation-test":
                if step_key == "develop":
                    root = definition.steps[0].contract.input_refs[0].reference
                    return (self.target.legacy_task is not None and self.target.source_repository_id == root.repository_id
                            and isinstance(self.coding_delivery, CollaborationCodingDeliveryService))
                return (step_key == "test" and self.target.test_recipe is not None and self.test_execution is not None
                        and getattr(self.test_execution, "delivery", None) is self.coding_delivery)
        except (WorkflowValidationError, ValueError, KeyError, StopIteration):
            return False
        return False

    async def inspect(self, binding: ExecutionBinding) -> ExecutionObservation:
        observation = await super().inspect(binding)
        if observation.state != "succeeded" or self.collaboration_delivery is None:
            return observation
        try:
            # The adapter revalidates the immutable resolved contract before touching
            # artifacts; a succeeded native Run alone never implies a delivery.
            resolved = await run_owned_io(self._resolved_for_binding, binding)
            if fixed_collaboration_step(resolved, "investigation-plan"):
                await run_owned_io(self.collaboration_delivery.publish, binding)
            return observation
        except WorkflowCollaborationDeliveryError as exc:
            raise WorkflowDispatchError(exc.code, uncertain=False) from exc

    def _resolved_for_binding(self, binding: ExecutionBinding):
        from hub.domain.workflow_contract import parse_resolved

        with self.repository.transaction(write=False) as connection:
            row = connection.execute("SELECT s.resolved_snapshot FROM workflow_dispatches d "
                "JOIN workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) "
                "WHERE d.owner_id=? AND d.token=? AND d.binding_run_id=? LIMIT 2",
                (binding.owner_id, binding.token, binding.run_id)).fetchall()
            if len(row) != 1:
                raise WorkflowDispatchError("execution_missing", uncertain=False)
            return parse_resolved(bytes(row[0][0]))


__all__ = ["CollaborationRunStepExecutor"]
