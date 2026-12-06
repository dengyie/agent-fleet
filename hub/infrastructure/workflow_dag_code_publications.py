"""Read original-store code envelopes outside the workflow writer transaction.

Pure material types and validators are re-exported for existing callers. This
adapter reads only selected publication bytes and source-bundle manifests.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager, nullcontext

from fleet_core.workflow.contract_types import ArtifactReference
from hub.domain.workflow_dag_code_publications import (
    MAX_CODE_PUBLICATION_BYTES,
    MAX_TOTAL_CODE_PUBLICATION_BYTES,
    DagCodePublicationMaterial,
    parse_code_publication,
    selected_code_outputs,
    selected_prepared_code_outputs,
    validated_code_publications,
    validated_prepared_code_publications,
)
from hub.domain.workflow_dag_execution_facts import DagExecutionFacts, DagExecutionScope
from hub.domain.workflow_dag_preparation import (
    DagPreparedCodeMaterial,
    DagPreparedGenerationFacts,
)
from hub.platform.artifact_lock import artifact_snapshot_barrier
from hub.platform.artifacts import ArtifactError, ArtifactStore

from .workflow_repository import WorkflowRepositoryError

__all__ = [
    "MAX_CODE_PUBLICATION_BYTES", "MAX_TOTAL_CODE_PUBLICATION_BYTES", "DagCodePublicationMaterial",
    "code_publication_snapshot", "prepare_code_publications", "prepare_prepared_code_publications",
    "validated_code_publications", "validated_prepared_code_publications",
]


@contextmanager
def code_publication_snapshot(artifacts: ArtifactStore):
    """Hold the artifact snapshot barrier for a complete publication read.

    The yielded value is deliberately ``None``. ``barrier_held`` callers use
    this context only for composition and must already hold this same lock.
    """
    if type(artifacts) is not ArtifactStore:
        raise WorkflowRepositoryError("dag_code_publication_unavailable")
    with artifact_snapshot_barrier(artifacts.root):
        yield None


def _barrier_context(artifacts: ArtifactStore, barrier_held: bool):
    if type(barrier_held) is not bool:
        raise WorkflowRepositoryError("dag_code_publication_unavailable")
    return nullcontext() if barrier_held else code_publication_snapshot(artifacts)


def _manifest(artifacts: ArtifactStore, scope: DagExecutionScope, reference: ArtifactReference) -> None:
    manifest = artifacts.get(scope.owner_id, scope.workspace_id, reference.artifact_id)
    names = ("owner_id", "workspace_id", "artifact_id", "sha256", "size")
    if (type(manifest) is not dict or type(manifest.get("size")) is not int
            or any(type(manifest.get(name)) is not str for name in names[:-1])
            or manifest.get("ready", True) is not True
            or tuple(manifest.get(name) for name in names) !=
            (scope.owner_id, scope.workspace_id, reference.artifact_id, reference.sha256, reference.size)):
        raise WorkflowRepositoryError("dag_code_publication_unavailable")


def prepare_code_publications(
    facts: DagExecutionFacts, artifacts: ArtifactStore, *,
    requested_outputs: tuple[tuple[str, str], ...] | None = None, barrier_held: bool = False,
) -> tuple[DagCodePublicationMaterial, ...]:
    """Read exactly the publication refs already in facts; never accept refs."""
    outputs = selected_code_outputs(facts, requested_outputs)
    if type(artifacts) is not ArtifactStore:
        raise WorkflowRepositoryError("dag_code_publication_unavailable")
    specs = {(item.step_key, spec.output_key): spec for item in facts.definition.steps for spec in item.contract.output_specs}
    result = []
    try:
        with _barrier_context(artifacts, barrier_held):
            for output in outputs:
                publication = output.publication_artifact
                _manifest(artifacts, facts.scope, publication)
                with artifacts.open_verified(facts.scope.owner_id, facts.scope.workspace_id, publication.artifact_id) as handle:
                    raw = handle.read(publication.size + 1)
                if (type(raw) is not bytes or len(raw) != publication.size
                        or hashlib.sha256(raw).hexdigest() != publication.sha256):
                    raise WorkflowRepositoryError("dag_code_publication_unavailable")
                revision = parse_code_publication(raw, specs[(output.step_key, output.output_key)])
                _manifest(artifacts, facts.scope, revision.source_bundle)
                result.append(DagCodePublicationMaterial(facts.scope, output.step_key, output.generation, output.output_key,
                                                        publication, raw, revision.source_bundle))
            materials = tuple(result)
            validated_code_publications(facts, materials, requested_outputs=requested_outputs)
    except (ArtifactError, OSError) as exc:
        raise WorkflowRepositoryError("dag_code_publication_unavailable") from exc
    return materials


def prepare_prepared_code_publications(
    facts: DagPreparedGenerationFacts, artifacts: ArtifactStore, *, barrier_held: bool = False,
) -> tuple[DagPreparedCodeMaterial, ...]:
    """Read selected retained publication envelopes under one artifact fence."""
    if type(artifacts) is not ArtifactStore:
        raise WorkflowRepositoryError("dag_code_publication_unavailable")
    selected = selected_prepared_code_outputs(facts)
    result = []
    try:
        with _barrier_context(artifacts, barrier_held):
            for output, spec in selected:
                publication = output.artifact
                _manifest(artifacts, facts.scope, publication)
                with artifacts.open_verified(facts.scope.owner_id, facts.scope.workspace_id, publication.artifact_id) as handle:
                    raw = handle.read(publication.size + 1)
                if (type(raw) is not bytes or len(raw) != publication.size
                        or hashlib.sha256(raw).hexdigest() != publication.sha256):
                    raise WorkflowRepositoryError("dag_code_publication_unavailable")
                revision = parse_code_publication(raw, spec)
                _manifest(artifacts, facts.scope, revision.source_bundle)
                result.append(DagPreparedCodeMaterial(facts.scope, output.producer, output.output_key,
                    publication, raw, revision.source_bundle))
            materials = tuple(result)
            validated_prepared_code_publications(facts, materials)
    except (ArtifactError, OSError) as exc:
        raise WorkflowRepositoryError("dag_code_publication_unavailable") from exc
    return materials
