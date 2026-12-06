"""Publish bounded native Run results through the existing Workflow delivery journal."""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any, Protocol

from hub.domain.collaboration_execution import fixed_collaboration_step
from hub.domain.workflow_contract_types import ArtifactReference
from hub.domain.workflow_delivery import (
    DeliveryEvidence,
    DeliveryOutput,
    DeliveryReceipt,
    DeliveryRecord,
    DeliveryTarget,
)
from hub.domain.workflow_errors import WorkflowPersistenceError, WorkflowValidationError
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_identity import canonical_digest, canonical_json
from hub.domain.workflow_json import decode_snapshot
from hub.platform.artifacts import ArtifactError


class CollaborationDeliveryStore(Protocol):
    def target_for_completed_run(self, binding: ExecutionBinding, *, now: float) -> tuple[DeliveryTarget, str]: ...
    def context(self, target: DeliveryTarget, *, now: float | None = None): ...
    def receipt(self, target: DeliveryTarget, operation: str, request_digest: str) -> DeliveryReceipt | None: ...
    def receipt_by_binding(self, binding: ExecutionBinding, operation: str, *, content_sha256: str) -> DeliveryReceipt | None: ...
    def commit(self, target: DeliveryTarget, operation: str, request_digest: str, record: DeliveryRecord, *,
               now: float, expected_native_result_sha256: str | None = None) -> DeliveryReceipt: ...


class CollaborationArtifacts(Protocol):
    def get(self, owner_id: str, workspace_id: str, artifact_id: str) -> dict[str, Any] | None: ...
    def read(self, owner_id: str, workspace_id: str, artifact_id: str) -> bytes: ...
    def put_file(self, owner_id: str, workspace_id: str, source: Path, *, name: str, content_type: str,
                 artifact_id: str | None = None) -> dict[str, Any]: ...


class WorkflowCollaborationDeliveryError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class WorkflowCollaborationDeliveryService:
    """Deterministic output adapter for the two fixed native investigation steps."""

    def __init__(self, repository: CollaborationDeliveryStore, artifacts: CollaborationArtifacts, *, clock) -> None:
        self.repository = repository
        self.artifacts = artifacts
        self.clock = clock

    def _read(self, target: DeliveryTarget, reference: ArtifactReference) -> bytes:
        manifest = self.artifacts.get(target.binding.owner_id, target.binding.workspace_id, reference.artifact_id)
        expected = (reference.artifact_id, target.binding.owner_id, target.binding.workspace_id, reference.sha256, reference.size)
        if manifest is None or tuple(manifest.get(key) for key in ("artifact_id", "owner_id", "workspace_id", "sha256", "size")) != expected:
            raise WorkflowCollaborationDeliveryError("reference_forbidden")
        raw = self.artifacts.read(target.binding.owner_id, target.binding.workspace_id, reference.artifact_id)
        if len(raw) != reference.size or hashlib.sha256(raw).hexdigest() != reference.sha256:
            raise WorkflowCollaborationDeliveryError("artifact_hash_mismatch")
        return raw

    def _publish(self, target: DeliveryTarget, raw: bytes, *, name: str, artifact_id: str,
                 content_type: str = "text/markdown") -> ArtifactReference:
        with tempfile.TemporaryDirectory(prefix="workflow-collaboration-") as temporary:
            source = Path(temporary) / name
            source.write_bytes(raw)
            manifest = self.artifacts.put_file(target.binding.owner_id, target.binding.workspace_id, source,
                name=name, content_type=content_type, artifact_id=artifact_id)
        reference = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
        self._read(target, reference)
        return reference

    @staticmethod
    def _validator_result(step_key: str, raw: bytes) -> tuple[str, dict[str, object]]:
        maximum = 8192 if step_key == "investigate" else 32768
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeError:
            text = ""
            valid_utf8 = False
        else:
            valid_utf8 = True
        checks = {
            "utf8": valid_utf8,
            "within_byte_limit": len(raw) <= maximum,
            "non_empty": bool(text.strip()),
            "no_nul": "\0" not in text,
        }
        result = "passed" if all(checks.values()) else "failed"
        report: dict[str, object] = {
            "schema_version": 1,
            "validator": ("findings" if step_key == "investigate" else "plan") + "@1",
            "result": result,
            "content_sha256": hashlib.sha256(raw).hexdigest(),
            "content_bytes": len(raw),
            "checks": checks,
        }
        return result, report

    def publish(self, binding: ExecutionBinding) -> DeliveryReceipt:
        """Publish once, then recover only from the original journal receipt."""
        failure = None
        for _ in range(3):
            try:
                return self._publish_once(binding)
            except WorkflowCollaborationDeliveryError as exc:
                if exc.code not in ("revision_conflict", "workflow_store", "collaboration_delivery_failed"):
                    raise
                failure = exc
        raise WorkflowCollaborationDeliveryError("collaboration_publication_unconfirmed") from failure

    def _publish_once(self, binding: ExecutionBinding) -> DeliveryReceipt:
        try:
            target, text = self.repository.target_for_completed_run(binding, now=self.clock())
            # A committed journal entry is the only recovery source after the
            # original Run is no longer current; it must be checked before
            # attempting any artifact I/O.
            prior_rows = self.repository.receipt_by_binding(binding, "collaboration_output",
                content_sha256=hashlib.sha256(text.encode("utf-8", errors="strict")).hexdigest())
            if prior_rows is not None:
                return prior_rows
            context = self.repository.context(target, now=self.clock())
            if not fixed_collaboration_step(context.resolved, "investigation-plan", target.step_key):
                raise WorkflowCollaborationDeliveryError("invalid_delivery_contract")
            # Recheck every concrete text input in its owner/workspace scope. In particular,
            # plan receives the exact findings artifact resolved by the original resolver.
            for named in context.resolved.contract.input_refs:
                if type(named.reference) is not ArtifactReference:
                    raise WorkflowCollaborationDeliveryError("invalid_delivery_contract")
                self._read(target, named.reference)
            try:
                raw = text.encode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise WorkflowCollaborationDeliveryError("invalid_run_result") from exc

            validator_ref = ("findings" if target.step_key == "investigate" else "plan") + "@1"
            verdict, validation = self._validator_result(target.step_key, raw)
            report_raw = canonical_json(validation)
            content_digest = hashlib.sha256(raw).hexdigest()
            source_generation = context.source_generation if target.step_key == "plan" else None
            source_subject = context.source_subject if target.step_key == "plan" else None
            request_digest = canonical_digest({
                "operation": "collaboration_output@1",
                "binding": {"owner_id": binding.owner_id, "workspace_id": binding.workspace_id,
                    "target_key": binding.target_key, "token": binding.token,
                    "payload_hash": binding.payload_hash, "execution_id": binding.execution_id},
                "resolved_digest": context.resolved.digest,
                "source_generation": source_generation,
                "source_subject": source_subject,
                "content_sha256": content_digest,
                "validator": validator_ref,
            })
            prior = self.repository.receipt(target, "collaboration_output", request_digest)
            if prior is not None:
                return prior

            artifact_key = canonical_digest({"owner": binding.owner_id, "workspace": binding.workspace_id,
                "workflow": target.workflow_id, "step": target.step_key, "generation": target.generation,
                "sha256": content_digest})
            output = self._publish(target, raw, name=target.step_key + ".md", artifact_id="collab-output-" + artifact_key)
            report = self._publish(target, report_raw, name=target.step_key + "-validation.json",
                artifact_id="collab-evidence-" + artifact_key, content_type="application/json")
            semantic_inputs = decode_snapshot(context.semantic_inputs)
            subject = canonical_digest({
                "schema_version": 1, "workflow_id": target.workflow_id, "step_key": target.step_key,
                "generation": target.generation, "token": binding.token, "payload_hash": binding.payload_hash,
                "resolved_digest": context.resolved.digest, "semantic_inputs": semantic_inputs,
                "source_generation": source_generation, "source_subject": source_subject,
                "output": {"artifact_id": output.artifact_id, "sha256": output.sha256, "size": output.size},
                "validator": {"ref": validator_ref, "result": verdict, "report_digest": canonical_digest(validation)},
            })
            # Both outputs belong to the same reviewed investigation subject;
            # each evidence row separately pins its own output bytes and report.
            if target.step_key == "plan":
                if context.source_subject is None:
                    raise WorkflowCollaborationDeliveryError("delivery_predecessor_unavailable")
                subject = context.source_subject
            evidence = DeliveryEvidence(validator_ref, verdict,
                "collaboration:" + canonical_digest({"run_id": binding.run_id, "validator": validator_ref}),
                report, canonical_digest(validation))
            record = DeliveryRecord(subject, (DeliveryOutput(target.step_key == "investigate" and "findings" or "plan", "artifact", output),),
                evidence, context.source_generation if target.step_key == "plan" else None)
            return self.repository.commit(target, "collaboration_output", request_digest, record, now=self.clock(),
                expected_native_result_sha256=content_digest)
        except WorkflowCollaborationDeliveryError:
            raise
        except (WorkflowPersistenceError, WorkflowValidationError, ArtifactError, OSError, KeyError, TypeError, ValueError) as exc:
            raise WorkflowCollaborationDeliveryError(getattr(exc, "code", "collaboration_delivery_failed")) from exc


__all__ = ["WorkflowCollaborationDeliveryError", "WorkflowCollaborationDeliveryService"]
