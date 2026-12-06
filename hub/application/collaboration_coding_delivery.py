"""Fixed implementation-test publication fence over the existing coding delivery."""
from __future__ import annotations

from hub.domain.collaboration_execution import fixed_collaboration_step
from hub.domain.workflow_contract_types import CodeRevisionReference
from hub.domain.workflow_delivery import DeliveryReceipt, DeliveryTarget
from hub.platform.workflow_source import SourceExportResult

from .workflow_coding_delivery import (
    WorkflowCodingDeliveryError,
    WorkflowCodingDeliveryService,
    _io,
    _request,
    _source_payload,
)


class CollaborationCodingDeliveryService(WorkflowCodingDeliveryService):
    async def record_source(self, target: DeliveryTarget, exported: SourceExportResult, *, executor_id: str) -> DeliveryReceipt:
        # Retain the existing receipt-first recovery contract after cancellation,
        # invalidation or a lost publication response.
        if type(exported) is not SourceExportResult:
            raise WorkflowCodingDeliveryError("invalid_source_delivery")
        request_digest = _request(target, _source_payload(exported.revision, executor_id),
                                  include_revision=target.task_lease is None)
        previous = await _io(self.repository.receipt, target, "source", request_digest)
        if previous is not None:
            return await super().record_source(target, exported, executor_id=executor_id)
        context = await _io(self.repository.context, target, now=self.clock())
        if fixed_collaboration_step(context.resolved, "implementation-test", "develop"):
            root = context.resolved.contract.input_refs[0].reference
            if (type(root) is not CodeRevisionReference or exported.revision.repository_id != root.repository_id
                    or exported.revision.base_commit != root.head_commit):
                raise WorkflowCodingDeliveryError("source_base_mismatch")
        return await super().record_source(target, exported, executor_id=executor_id)


__all__ = ["CollaborationCodingDeliveryService"]
