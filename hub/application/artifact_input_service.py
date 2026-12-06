"""Coordinate registered input grants and stream only the original scoped bytes."""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, BinaryIO, Protocol

from hub.domain.artifact_receive import (
    ArtifactReceiveError,
    ReceiveRequest,
    RegisteredNodeInputs,
    artifact_inputs,
)
from hub.domain.workflow_contract_types import ResolvedContract
from hub.domain.workflow_dag_preparation import (
    DagPreparationCandidate,
    DagPreparationResult,
)
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_records import CoordinatorClaim
from hub.platform.artifacts import ArtifactError


class InputGrantStore(Protocol):
    def download_slot(self, owner: str, node: str) -> AbstractContextManager[None]: ...
    def prepare(self, claim: CoordinatorClaim, *, expected_revision: int, resolved: ResolvedContract,
                generation: int, target: RegisteredNodeInputs, now: float) -> bool: ...
    def prepare_dag(self, claim: CoordinatorClaim, *, expected_revision: int,
                    candidate: DagPreparationCandidate, target: RegisteredNodeInputs,
                    now: float) -> DagPreparationResult: ...
    def authorize(self, grant_id: str, *, command_id: str, owner: str, node: str, worker: str,
                  credential_fingerprint: str, now: float) -> tuple[ReceiveRequest, str]: ...


class InputArtifactStore(Protocol):
    def get(self, owner_id: str, workspace_id: str, artifact_id: str) -> dict[str, Any] | None: ...
    def open_verified(self, owner_id: str, workspace_id: str, artifact_id: str) -> BinaryIO: ...


class ArtifactInputService:
    def __init__(self, repository: InputGrantStore, artifacts: InputArtifactStore, *,
                 targets: tuple[RegisteredNodeInputs, ...] = (), clock: Callable[[], float] = time.time) -> None:
        self.repository, self.artifacts, self.clock = repository, artifacts, clock
        self.targets = {(target.owner_id, target.workspace_id, target.node_id): target for target in targets}
        if len(self.targets) != len(targets):
            raise ArtifactReceiveError("duplicate_input_target")

    def prepare(self, claim: CoordinatorClaim, *, expected_revision: int, resolved: ResolvedContract,
                generation: int, target_key: str) -> bool | None:
        if not artifact_inputs(resolved):
            return None
        target = self.targets.get((claim.owner_id, claim.workspace_id, target_key))
        if target is None:
            raise WorkflowPersistenceError("input_alias_unregistered")
        self.validate_inputs(resolved)
        return self.repository.prepare(claim, expected_revision=expected_revision, resolved=resolved,
            generation=generation, target=target, now=self.clock())

    def validate_inputs(self, resolved: ResolvedContract) -> None:
        try:
            for _key, artifact in artifact_inputs(resolved):
                metadata = self.artifacts.get(resolved.owner_id, resolved.workspace_id, artifact.artifact_id)
                if metadata is None or tuple(metadata[key] for key in ("sha256", "size")) != (artifact.sha256, artifact.size):
                    raise ArtifactReceiveError("receive_not_found")
        except ArtifactError as exc:
            raise WorkflowPersistenceError("input_receipt_required") from exc

    def prepare_dag(self, claim: CoordinatorClaim, *, expected_revision: int,
                    candidate: DagPreparationCandidate) -> DagPreparationResult:
        return self._prepare_dag_service(claim, expected_revision=expected_revision, candidate=candidate)

    def _prepare_dag_service(self, claim, *, expected_revision, candidate):
        from hub.domain.workflow_dag_preparation import _shape

        _shape(candidate, DagPreparationCandidate)
        target = self.targets.get((claim.owner_id, claim.workspace_id, candidate.input_target))
        if target is None:
            raise WorkflowPersistenceError('input_alias_unregistered')
        resolved = candidate.resolution.resolved
        aliases = {key for key, _alias, _suffix in target.aliases}
        if any(key not in aliases for key, _artifact in artifact_inputs(resolved)):
            raise WorkflowPersistenceError('input_alias_unregistered')
        self.validate_inputs(resolved)
        return self.repository.prepare_dag(claim, expected_revision=expected_revision,
            candidate=candidate, target=target, now=self.clock())

    @contextmanager
    def content(self, grant_id: str, *, command_id: str, owner: str, node: str, worker: str,
                credential_fingerprint: str) -> Iterator[tuple[ReceiveRequest, Iterator[bytes]]]:
        materials = None

        def authorize(*, preflight: bool = True) -> tuple[ReceiveRequest, str]:
            nonlocal materials
            if preflight and hasattr(self.repository, 'authorize_with_materials'):
                request, workspace, materials = self.repository.authorize_with_materials(
                    grant_id, command_id=command_id, owner=owner, node=node,
                    worker=worker, credential_fingerprint=credential_fingerprint, now=self.clock())
                return request, workspace
            kwargs = {
                'command_id': command_id, 'owner': owner, 'node': node, 'worker': worker,
                'credential_fingerprint': credential_fingerprint, 'now': self.clock(),
            }
            # Keep the protocol's original authorize seam usable for injected
            # legacy repositories.  Only the production repository that has
            # already returned material DTOs receives the extension keyword.
            if materials is not None:
                kwargs['code_materials'] = materials
            return self.repository.authorize(grant_id, **kwargs)
        request, workspace = authorize()
        try:
            metadata = self.artifacts.get(owner, workspace, request.artifact_id)
            if metadata is None or (metadata["sha256"], metadata["size"]) != (request.sha256, request.size):
                raise ArtifactReceiveError("receive_not_found")
            with self.repository.download_slot(owner, node), self.artifacts.open_verified(owner, workspace, request.artifact_id) as source:
                authorize(preflight=False)
                def chunks() -> Iterator[bytes]:
                    remaining = request.size
                    while remaining:
                        authorize(preflight=False)
                        chunk = source.read(min(65536, remaining))
                        if not chunk:
                            raise ArtifactReceiveError("artifact_hash_mismatch")
                        authorize(preflight=False)
                        remaining -= len(chunk)
                        yield chunk
                    authorize(preflight=False)
                yield request, chunks()
        except ArtifactError as exc:
            raise ArtifactReceiveError("receive_not_found") from exc
