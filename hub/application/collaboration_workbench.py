"""Thin collaboration facade over the original Workflow operator service."""
from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Iterable

from hub.application.workflow_coordinator import RegisteredWorkflowPlan, RegisteredWorkflowStep, WorkflowCoordinator
from hub.application.workflow_operator import (
    WorkflowAcceptanceDTO, WorkflowAcceptanceRequest, WorkflowCreateRequest,
    WorkflowEventsDTO, WorkflowOperatorService, WorkflowOperatorError, WorkflowOperationDTO,
)
from hub.domain.collaboration_workbench import (
    PRESET_IDS, CollaborationTemplateRegistration, CollaborationWorkbenchError,
    fixed_workflow_definitions, opaque_target_ref, project_workflow_detail,
)
from hub.domain.workflow_control import WorkflowControlRequest
from hub.domain.workflow_contract import reference_values
from hub.domain.workflow_contract_types import CatalogRef, PriorOutputReference, WorkflowDefinition
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_execution import ExecutorCapabilities
from hub.domain.workflow_identity import validate_reference
from hub.domain.workflow_json import decode_snapshot
from hub.infrastructure.collaboration_workbench_reader import CollaborationWorkflowReader


class CollaborationWorkbenchService:
    """Adapter; it does not own workflow state or issue commands."""

    def __init__(self, operator: WorkflowOperatorService, reader: CollaborationWorkflowReader,
                 *, registrations: Iterable[CollaborationTemplateRegistration] = (),
                 coordinator: WorkflowCoordinator | None = None) -> None:
        self.operator = operator
        self.reader = reader
        self.registrations = tuple(registrations)
        self.coordinator = coordinator
        if len(self.registrations) > 100 or any(type(item) is not CollaborationTemplateRegistration for item in self.registrations):
            raise CollaborationWorkbenchError("invalid_registration")
        if len({(item.owner_id, item.workspace_id, item.template_id, item.revision) for item in self.registrations}) != len(self.registrations):
            raise CollaborationWorkbenchError("duplicate_registration")

    def _registration(self, owner_id: str, workspace_id: str, template_id: str, revision: int) -> CollaborationTemplateRegistration | None:
        return next((item for item in self.registrations if (item.owner_id, item.workspace_id, item.template_id, item.revision)
                     == (owner_id, workspace_id, template_id, revision)), None)

    def _catalog_definition(self, registration: CollaborationTemplateRegistration) -> WorkflowDefinition | None:
        return next((item.definition for item in self.operator.catalog.available(registration.owner_id)
                     if item.workspace_id == registration.workspace_id
                     and (item.definition.template_id, item.definition.revision) ==
                     (registration.template_id, registration.revision)), None)

    def _readiness(self, registration: CollaborationTemplateRegistration | None) -> str | None:
        """Check installed original plans/dispatchers, not client capability flags."""
        if registration is None:
            return "registration_required"
        definition = self._catalog_definition(registration)
        if definition is None or hashlib.sha256(definition.snapshot).hexdigest() != registration.definition_digest:
            return "registration_stale"
        coordinator = self.coordinator
        if coordinator is None:
            return "registration_required"
        if coordinator.dispatch_enabled is not True:
            return "dispatch_disabled"
        for step, binding in zip(definition.steps, registration.step_bindings):
            plan = coordinator.registrations.get((registration.owner_id, registration.workspace_id,
                                                  registration.definition_digest, step.step_key))
            if type(plan) is RegisteredWorkflowPlan:
                if (plan.owner_id, plan.workspace_id, plan.definition_digest, plan.step_key) != (
                        registration.owner_id, registration.workspace_id, registration.definition_digest, step.step_key):
                    return "registration_stale"
                if coordinator.input_resolver is None:
                    return "input_resolution_required"
                adapter, policy, target = plan.adapter_ref, plan.policy_ref, plan.target_key
            elif type(plan) is RegisteredWorkflowStep:
                if any(type(item.reference) is PriorOutputReference for item in step.contract.input_refs):
                    return "input_resolution_required"
                resolved_value = decode_snapshot(plan.resolved.snapshot)
                if (plan.definition_digest, plan.resolved.owner_id, plan.resolved.workspace_id,
                        plan.resolved.step_key, resolved_value["template_id"], resolved_value["template_revision"],
                        plan.resolved.contract) != (registration.definition_digest, registration.owner_id,
                        registration.workspace_id, step.step_key, definition.template_id, definition.revision, step.contract):
                    return "registration_stale"
                adapter_value = resolved_value["adapter_ref"]
                adapter, policy, target = CatalogRef(**adapter_value), plan.resolved.contract.policy_ref, plan.target_key
            else:
                return "registration_required"
            if ((adapter, policy) != (binding.executor_ref, binding.policy_ref)
                    or opaque_target_ref(registration.owner_id, registration.workspace_id, target) != binding.target_ref):
                return "registration_stale"
            dispatcher = coordinator.dispatchers.get((registration.owner_id, registration.workspace_id, target))
            if dispatcher is None:
                return "executor_missing"
            executor = dispatcher.executor
            if type(executor.capabilities) is not ExecutorCapabilities or not (executor.capabilities.idempotent and executor.capabilities.lookup):
                return "executor_unavailable"
            # Coding-specific adapters cannot be assumed to support a newly
            # named preset.  Extension adapters explicitly attest the exact
            # immutable definition and step they implement.
            supports = getattr(executor, "supports_workflow", None)
            if callable(supports):
                if supports(definition, step.step_key) is not True:
                    return "executor_unsupported"
            else:
                from hub.infrastructure.workflow_run_executor import RunStepExecutor

                if not isinstance(executor, RunStepExecutor) or definition.template_id != "coding-delivery":
                    return "executor_unsupported"
                target_value = executor.target
                mode = {"develop": target_value.legacy_task is not None and target_value.source_repository_id is not None,
                        "review": target_value.review_adapter is not None,
                        "test": target_value.test_recipe is not None}.get(step.step_key, False)
                if (not mode or (target_value.owner_id, target_value.workspace_id, target_value.target_key,
                                 target_value.adapter_ref, target_value.policy_ref) !=
                        (registration.owner_id, registration.workspace_id, target, binding.executor_ref, binding.policy_ref)):
                    return "executor_unsupported"
        return None

    def templates(self, owner_id: str, workspace_id: str | None = None) -> dict[str, object]:
        validate_reference(owner_id)
        if workspace_id is not None:
            validate_reference(workspace_id)
        values: list[dict[str, object]] = []
        for definition in fixed_workflow_definitions():
            registrations = [item for item in self.registrations if item.owner_id == owner_id
                             and item.template_id == definition.template_id and item.revision == definition.revision
                             and (workspace_id is None or item.workspace_id == workspace_id)]
            if registrations:
                for registration in registrations:
                    code = self._readiness(registration)
                    installed = self._catalog_definition(registration)
                    values.append({"template_id": definition.template_id, "revision": definition.revision,
                                   "workspace_id": registration.workspace_id, "definition_digest": registration.definition_digest,
                                   "policy_revision": definition.steps[0].contract.policy_ref.revision,
                                   "input_refs": reference_values(installed.steps[0].contract.input_refs)
                                        if code != "registration_stale" and installed is not None else [],
                                   "steps": [{"step_key": item.step_key, "kind": next(step.kind for step in definition.steps if step.step_key == item.step_key),
                                              "node_label": item.node_label, "target_ref": item.target_ref} for item in registration.step_bindings],
                                   "execution_ready": code is None, "readiness_code": code})
            else:
                values.append({"template_id": definition.template_id, "revision": definition.revision,
                               "workspace_id": workspace_id, "definition_digest": hashlib.sha256(definition.snapshot).hexdigest(),
                               "policy_revision": definition.steps[0].contract.policy_ref.revision, "input_refs": [],
                               "steps": [{"step_key": step.step_key, "kind": step.kind} for step in definition.steps],
                               "execution_ready": False, "readiness_code": "registration_required"})
        return {"templates": values}

    async def create(self, request: WorkflowCreateRequest, *, integration: Any = None):
        registration = self._registration(request.owner_id, request.workspace_id, request.template_id, request.template_revision)
        code = self._readiness(registration)
        if code is not None:
            raise CollaborationWorkbenchError(code)
        try:
            instantiated = self.operator.catalog.instantiate(request)
        except WorkflowValidationError as exc:
            raise WorkflowOperatorError(exc.code) from exc
        if hashlib.sha256(instantiated.snapshot).hexdigest() != registration.definition_digest:
            raise CollaborationWorkbenchError("registration_stale")
        if integration is None:
            return await self.operator.create(request)
        return await self.operator.create(request, integration=integration)

    async def list(self, owner_id: str, *, workspace_id: str | None = None, limit: int = 50, cursor: str | None = None):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise CollaborationWorkbenchError("invalid_limit", 400)
        if workspace_id is not None:
            validate_reference(workspace_id)
        page = await self.operator.list(owner_id, limit=limit, cursor=cursor)
        return {**page, "workflows": [item for item in page["workflows"]
            if (item["template_id"], item["template_revision"]) in PRESET_IDS
            and (workspace_id is None or item["workspace_id"] == workspace_id)]}

    async def detail(self, owner_id: str, workflow_id: str) -> dict[str, object]:
        detail = await self.operator.detail(owner_id, workflow_id)
        context = await asyncio.to_thread(self.reader.read_workflow, owner_id, detail["workspace_id"], workflow_id)
        registration = self._registration(owner_id, detail["workspace_id"], detail["template_id"], detail["template_revision"])
        code = self._readiness(registration)
        if registration is not None and registration.definition_digest != context.definition_digest:
            registration, code = None, "registration_stale"
        return project_workflow_detail(detail, context, registration=registration,
                                       execution_ready=code is None, readiness_code=code)

    async def events(self, owner_id: str, workflow_id: str, *, after: int = 0, limit: int = 100) -> WorkflowEventsDTO:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise CollaborationWorkbenchError("invalid_limit", 400)
        return await self.operator.events(owner_id, workflow_id, after=after, limit=limit)

    async def lookup(self, owner_id: str, client_token: str) -> dict[str, str] | None:
        """Read original receipts without replaying writes or hydrating inputs."""
        return await asyncio.to_thread(self.reader.lookup_operation, owner_id, client_token)

    async def control(self, request: WorkflowControlRequest) -> WorkflowOperationDTO:
        return await self.operator.control(request)

    async def acceptance(self, request: WorkflowAcceptanceRequest) -> WorkflowAcceptanceDTO:
        return await self.operator.acceptance(request)


__all__ = ["CollaborationWorkbenchService"]
