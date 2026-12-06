"""Resolve scoped current outputs in a bounded read before fenced input freeze."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Protocol

from fleet_core.workflow.dag_resolver import DagResolvedContract
from hub.domain.workflow_contract import (
    parse_contract,
    parse_definition,
    parse_input_references,
    resolve_contract,
)
from hub.domain.workflow_contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    CodeRevisionReference,
    InputBinding,
    PriorOutputReference,
    ResolvedContract,
)
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagExecutionFacts,
    validate_execution_facts,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_json import decode_snapshot
from hub.domain.workflow_memory import WorkflowMemoryStore
from hub.domain.workflow_records import WorkflowSnapshot
from hub.domain.workflow_summary import WorkflowSummaryStore, validate_context_selection
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.platform.artifact_lock import artifact_snapshot_barrier
from hub.platform.artifacts import ArtifactError
from hub.platform.async_io import run_owned_io

from .workflow_inputs import ArtifactMetadataStore
from .workflow_repository import WorkflowRepository, WorkflowRepositoryError


class InputArtifacts(ArtifactMetadataStore, Protocol):
    def read(self, owner_id: str, workspace_id: str, artifact_id: str) -> bytes: ...


class WorkflowArtifactInputResolver:
    def __init__(self, repository: WorkflowRepository, artifacts: InputArtifacts, *, memories: WorkflowMemoryStore | None = None,
                 summaries: WorkflowSummaryStore | None = None) -> None:
        self.repository = repository
        self.artifacts = artifacts
        self.memories = memories
        self.summaries = summaries

    async def resolve(self, snapshot: WorkflowSnapshot, step_key: str, adapter_ref: CatalogRef) -> ResolvedContract:
        try:
            return await run_owned_io(self._resolve, snapshot, step_key, adapter_ref)
        except (ArtifactError, WorkflowValidationError) as exc:
            raise WorkflowRepositoryError("reference_forbidden") from exc

    async def resolve_dag(self, facts: DagExecutionFacts, step_key: str, adapter_ref: CatalogRef,
                          *, code_publications=()) -> DagResolvedContract:
        """Resolve a schema-2 candidate entirely before entering the writer."""
        try:
            return await run_owned_io(self._resolve_dag, facts, step_key, adapter_ref,
                                      code_publications=code_publications)
        except (ArtifactError, WorkflowValidationError) as exc:
            raise WorkflowRepositoryError(getattr(exc, 'code', 'reference_forbidden')) from exc

    async def resolve_dag_with_materials(self, facts: DagExecutionFacts, step_key: str,
                                          adapter_ref: CatalogRef, *, barrier_held: bool = False):
        return await run_owned_io(self.resolve_dag_materials, facts, step_key, adapter_ref,
                                  barrier_held=barrier_held)

    def resolve_dag_materials(self, facts: DagExecutionFacts, step_key: str,
                             adapter_ref: CatalogRef, *, barrier_held: bool = False):
        try:
            return self._resolve_dag_materials(facts, step_key, adapter_ref, barrier_held=barrier_held)
        except (ArtifactError, WorkflowValidationError) as exc:
            raise WorkflowRepositoryError(getattr(exc, 'code', 'reference_forbidden')) from exc

    def _resolve_dag_materials(self, facts: DagExecutionFacts, step_key: str,
                              adapter_ref: CatalogRef, *, barrier_held: bool = False):
        """Resolve a DAG and pre-read only its consumed code publications.

        The returned material tuple is ephemeral.  The preparation writer still
        re-reads all SQLite authorities and validates the tuple before mutating
        the frozen snapshot.
        """
        from hub.domain.workflow_dag_code_publications import requested_code_outputs
        from hub.infrastructure.workflow_dag_code_publications import (
            prepare_code_publications,
        )

        requested = requested_code_outputs(facts, step_key)
        if not requested:
            return self._resolve_dag(facts, step_key, adapter_ref), ()
        publications = prepare_code_publications(facts, self.artifacts,
            requested_outputs=requested, barrier_held=barrier_held)
        resolution = self._resolve_dag(facts, step_key, adapter_ref, code_publications=publications)
        from hub.domain.workflow_dag_preparation import (
            DagGenerationRef,
            DagPreparationScope,
            DagPreparedCodeMaterial,
        )

        scope = DagPreparationScope(facts.scope.owner_id, facts.scope.workspace_id,
                                    facts.scope.workflow_id, facts.scope.definition_digest,
                                    facts.scope.workflow_revision)
        return resolution, tuple(DagPreparedCodeMaterial(
            scope, DagGenerationRef(item.scope.owner_id, item.scope.workspace_id,
                                    item.scope.workflow_id, item.step_key, item.generation),
            item.output_key, item.publication_artifact, item.raw, item.source_bundle)
            for item in publications)

    @contextmanager
    def dag_preparation_snapshot(self):
        """Hold the artifact fence across initial pre-read and DB commit.

        The coordinator owns this context only for the initial preparation
        transaction. Ready and receipt preflights intentionally close the
        fence before their writer, because their bytes have already crossed
        the original Node content boundary.
        """
        root = getattr(self.artifacts, "root", None)
        if root is None:
            yield
            return
        with artifact_snapshot_barrier(root):
            yield

    async def prepare_dag_materials(self, facts: DagExecutionFacts, step_key: str):
        """Pre-read retained publication envelopes for a ready check.

        Waiting generations must use the frozen historical producer rows, not
        the current execution-facts output projection.
        """
        from hub.infrastructure.workflow_dag_code_publications import (
            prepare_prepared_code_publications,
        )
        from hub.infrastructure.workflow_dag_preparation_reader import (
            WorkflowDagPreparationReader,
        )
        prepared = await run_owned_io(
            WorkflowDagPreparationReader(self.repository).read_metadata,
            facts.scope.owner_id, facts.scope.workflow_id,
            step_key=step_key,
            generation=next(item.generation for item in facts.steps if item.step_key == step_key),
        )
        return await run_owned_io(prepare_prepared_code_publications, prepared, self.artifacts)

    def _resolve_dag(self, facts: DagExecutionFacts, step_key: str, adapter_ref: CatalogRef,
                     *, code_publications=()) -> DagResolvedContract:
        from hub.domain.workflow_dag_code_publications import (
            requested_code_outputs,
            validated_code_publications,
        )
        facts = validate_execution_facts(facts)
        owner, workspace = facts.scope.owner_id, facts.scope.workspace_id
        rows = {item.step_key: item for item in facts.steps}
        row = rows.get(step_key)
        if row is None or row.contract_snapshot is None:
            raise WorkflowRepositoryError('unknown_step')
        contract = parse_contract(row.contract_snapshot)
        requested = requested_code_outputs(facts, step_key)
        if requested and not code_publications:
            # Preserve the pre-read boundary for legacy direct callers.  The
            # coordinator uses resolve_dag_with_materials, which supplies the
            # barrier-protected immutable publication tuple.
            raise WorkflowRepositoryError('dag_code_output_preparation_unsupported')
        revisions = validated_code_publications(facts, code_publications, requested_outputs=requested)
        specs = {(item.step_key, spec.output_key): spec for item in facts.definition.steps for spec in item.contract.output_specs}
        outputs = {(item.step_key, item.output_key): item for item in facts.outputs}
        bindings = []
        for named in contract.input_refs + contract.context_refs:
            reference, source = named.reference, None
            if type(reference) is PriorOutputReference:
                source = reference
                spec = specs.get((reference.step_key, reference.output_key))
                output = outputs.get((reference.step_key, reference.output_key))
                if spec is None or output is None or output.state != 'succeeded':
                    raise WorkflowRepositoryError('output_unavailable')
                if spec.kind == 'code_revision':
                    reference = revisions.get((reference.step_key, reference.output_key))
                    if reference is None:
                        raise WorkflowRepositoryError('dag_code_output_resolution_required')
                elif type(output) is DagArtifactOutputFact:
                    reference = output.artifact
                else:
                    raise WorkflowRepositoryError('output_unavailable')
            if type(reference) is ArtifactReference:
                self._authorize(owner, workspace, reference)
            elif type(reference) is CodeRevisionReference:
                self._authorize(owner, workspace, reference.source_bundle)
            else:
                raise WorkflowRepositoryError('context_resolution_required')
            bindings.append(InputBinding(named.ref_key, owner, workspace, reference, source))
        authorized = AuthorizedInputs(owner, workspace, step_key, adapter_ref, tuple(bindings))
        return resolve_execution_contract(facts, authorized, code_publications=code_publications)

    def _authorize(self, owner: str, workspace: str, reference: ArtifactReference) -> None:
        manifest = self.artifacts.get(owner, workspace, reference.artifact_id)
        if manifest is None or tuple(manifest.get(key) for key in ("owner_id", "workspace_id", "artifact_id", "sha256", "size")) != (
                owner, workspace, reference.artifact_id, reference.sha256, reference.size):
            raise WorkflowRepositoryError("reference_forbidden")

    def _revision(self, owner: str, workspace: str, artifact: ArtifactReference) -> CodeRevisionReference:
        self._authorize(owner, workspace, artifact)
        if artifact.size > 65536:
            raise WorkflowRepositoryError("reference_forbidden")
        payload = decode_snapshot(self.artifacts.read(owner, workspace, artifact.artifact_id))
        if set(payload) != {"schema_version", "source_revision", "executor_id"} or type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
            raise WorkflowRepositoryError("reference_forbidden")
        references = parse_input_references([payload["source_revision"]])
        reference = references[0].reference
        if type(reference) is not CodeRevisionReference:
            raise WorkflowRepositoryError("reference_forbidden")
        self._authorize(owner, workspace, reference.source_bundle)
        return reference

    def _resolve(self, snapshot: WorkflowSnapshot, step_key: str, adapter_ref: CatalogRef) -> ResolvedContract:
        owner, workspace, workflow = snapshot.workflow.owner_id, snapshot.workflow.workspace_id, snapshot.workflow.workflow_id
        with self.repository.transaction(write=False) as guard_connection:
            self.repository._require_v1(guard_connection, owner, workflow)
        definition = parse_definition(snapshot.workflow.definition_snapshot)
        steps = {step.step_key: step for step in snapshot.steps}
        if step_key not in steps:
            raise WorkflowRepositoryError("unknown_step")
        step = steps[step_key]
        if step.contract_snapshot is None:
            raise WorkflowRepositoryError("invalid_workflow_snapshot")
        contract = parse_contract(step.contract_snapshot)
        if contract.context_refs:
            if step.kind not in ("external_agent", "native_run"):
                raise WorkflowRepositoryError("context_resolution_required")
            validate_context_selection(tuple(item.reference for item in contract.context_refs))
            memory_refs = tuple(named.reference for named in contract.context_refs if named.reference.kind == "memory")
            summary_refs = tuple(named.reference for named in contract.context_refs if named.reference.kind == "summary")
            if memory_refs:
                if self.memories is None:
                    raise WorkflowRepositoryError("context_resolution_required")
                self.memories.read_selected(owner, memory_refs)
            if summary_refs:
                if self.summaries is None:
                    raise WorkflowRepositoryError("context_resolution_required")
                self.summaries.read_selected(owner, workspace, summary_refs)
        positions = {item.step_key: index for index, item in enumerate(definition.steps)}
        with self.repository.transaction(write=False) as connection:
            current = connection.execute("SELECT r.revision,m.minimum_reader_version FROM workflow_runs r CROSS JOIN workflow_schema_meta m "
                "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND m.singleton=1", (owner, workspace, workflow)).fetchone()
            if current is None or current[0] != snapshot.workflow.revision:
                raise WorkflowRepositoryError("revision_conflict")
            if contract.schema_version == 2 and current[1] < 6:
                raise WorkflowRepositoryError("invalid_contract_reader")
            rows = connection.execute(
                "SELECT a.step_key,a.output_key,a.artifact_id,a.sha256,a.size,s.state FROM workflow_artifact_refs a "
                "JOIN workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) "
                "WHERE a.owner_id=? AND a.workspace_id=? AND a.workflow_id=? AND s.is_current=1 AND s.position<? "
                "AND a.output_key LIKE 'output:%' LIMIT 129", (owner, workspace, workflow, positions[step_key])).fetchall()
        if len(rows) > 128:
            raise WorkflowRepositoryError("output_limit")
        outputs = {(row["step_key"], row["output_key"][7:]): row for row in rows}
        kinds = {(item.step_key, spec.output_key): spec.kind for item in definition.steps for spec in item.contract.output_specs}
        bindings: list[InputBinding] = []
        for named in contract.input_refs + contract.context_refs:
            reference, source = named.reference, None
            if type(reference) is PriorOutputReference:
                source = reference
                row = outputs.get((reference.step_key, reference.output_key))
                if row is None or row["state"] != "succeeded":
                    raise WorkflowRepositoryError("output_unavailable")
                artifact = ArtifactReference(row["artifact_id"], row["sha256"], row["size"])
                reference = self._revision(owner, workspace, artifact) if kinds[(reference.step_key, reference.output_key)] == "code_revision" else artifact
            if type(reference) is ArtifactReference:
                self._authorize(owner, workspace, reference)
            elif type(reference) is CodeRevisionReference:
                self._authorize(owner, workspace, reference.source_bundle)
            bindings.append(InputBinding(named.ref_key, owner, workspace, reference, source))
        return resolve_contract(definition, AuthorizedInputs(owner, workspace, step_key, adapter_ref, tuple(bindings)), contract_override=contract)
