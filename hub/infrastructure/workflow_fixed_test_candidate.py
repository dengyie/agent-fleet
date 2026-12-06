"""Rebuild an unadmitted fixed-test proposal from one original writer snapshot.

This is the prepared-only admission participant. It consumes the original
claim, preparation reader and signed receive records, and performs no writes or
artifact/Node I/O. A qualification DTO remains a proposed pin: this reader does
not qualify a sandbox, reserve a resource or grant execution. Reader24 accepts
preceding executions only after the original settlement owner verifies their
authenticated release; earlier readers require pristine execution history.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from fleet_core.artifact_receive import ArtifactReceiveError, RegisteredNodeInputs
from fleet_core.workflow.contract import (
    _id as validate_catalog_id,
    parse_contract,
    parse_resolved,
    reference_values,
)
from fleet_core.workflow.contract_types import (
    CatalogRef,
    CodeRevisionReference,
    NamedReference,
    PriorOutputReference,
)
from fleet_core.workflow.dag import IsolatedWriterIsolation, parse_dag_definition
from fleet_core.workflow.dag_fixed_test_contract import (
    DagFixedTestInput,
    DagFixedTestReceiveReceipt,
    DagUnadmittedTestContext,
    NodeSandboxQualification,
    RegisteredDagFixedTest,
)
from fleet_core.workflow.dag_resolver import DagProducerPin
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import (
    canonical_digest,
    canonical_json,
    validate_reference,
)
from fleet_core.workflow.json import decode_snapshot
from hub.domain.workflow_dag_preparation import DagPreparedCodeMaterial
from hub.domain.workflow_records import CoordinatorClaim

from .artifact_input_repository import (
    _command_set,
    _current_node_credential_exists,
    _node_enabled,
)
from .workflow_dag_execution_reader import WorkflowDagExecutionReader
from .workflow_dag_preparation_reader import WorkflowDagPreparationReader
from .workflow_fixed_test_schema import (
    WorkflowFixedTestSchemaError,
    inspect_optional_schema_in_writer,
)
from .workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
    _id,
    _integer,
    _time,
)


def validate_registered_node_inputs(node_inputs: RegisteredNodeInputs) -> RegisteredNodeInputs:
    """Rebuild the trusted input registration after strict shape validation."""
    if type(node_inputs) is not RegisteredNodeInputs:
        raise WorkflowRepositoryError("dag_fixed_test_input_registration_conflict")
    if (type(node_inputs.aliases) is not tuple
            or any(type(item) is not tuple or len(item) != 3
                   or any(type(value) is not str for value in item)
                   for item in node_inputs.aliases)):
        raise WorkflowRepositoryError("dag_fixed_test_input_registration_conflict")
    try:
        for value in (node_inputs.owner_id, node_inputs.workspace_id, node_inputs.node_id):
            if type(value) is not str:
                raise WorkflowRepositoryError("dag_fixed_test_input_registration_conflict")
            validate_reference(value)
        return RegisteredNodeInputs(node_inputs.owner_id, node_inputs.workspace_id,
            node_inputs.node_id, tuple(node_inputs.aliases))
    except (ArtifactReceiveError, WorkflowValidationError, TypeError, ValueError) as exc:
        raise WorkflowRepositoryError("dag_fixed_test_input_registration_conflict") from exc


class WorkflowFixedTestCandidateReader:
    """A trusted composition supplies the exact registration and sandbox ref.

    Registration and qualification are re-parsed at the boundary, but neither is
    treated as a capability/physical authority. The atomic admission writer must
    independently select the original binding, verify live qualification and
    reread this proposal in its own transaction before committing anything.
    """

    def __init__(self, repository: WorkflowRepository, registration: RegisteredDagFixedTest,
                 *, sandbox_ref: CatalogRef, node_inputs: RegisteredNodeInputs,
                 sandbox_refs: tuple[tuple[str, CatalogRef], ...] = ()) -> None:
        if (not isinstance(repository, WorkflowRepository)
                or type(registration) is not RegisteredDagFixedTest or type(sandbox_ref) is not CatalogRef
                or type(node_inputs) is not RegisteredNodeInputs):
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
        try:
            self.registration = RegisteredDagFixedTest.parse(registration.canonical_bytes)
            _id(sandbox_ref.id)
            _integer(sandbox_ref.revision)
            self.node_inputs = validate_registered_node_inputs(node_inputs)
            if (type(sandbox_refs) is not tuple
                    or any(type(item) is not tuple or len(item) != 2 for item in sandbox_refs)
                    or (sandbox_refs and (len(sandbox_refs) != len(self.registration.step_keys)
                        or {item[0] for item in sandbox_refs} != set(self.registration.step_keys)))):
                raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
            for key, reference in sandbox_refs:
                _id(key)
                if type(reference) is not CatalogRef:
                    raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
                validate_catalog_id(reference.id)
                _integer(reference.revision)
        except (ArtifactReceiveError, WorkflowValidationError, TypeError, AttributeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict") from exc
        self.repository, self.sandbox_ref = repository, sandbox_ref
        self.sandbox_refs = self._sandbox_refs = sandbox_refs

    def sandbox_for_step(self, step_key: str) -> CatalogRef:
        """Return the retained trusted mapping, never a caller-supplied ref."""
        if self.sandbox_refs != self._sandbox_refs:
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
        return dict(self._sandbox_refs).get(step_key, self.sandbox_ref)

    def _connection(self, connection: sqlite3.Connection) -> None:
        if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
            raise WorkflowRepositoryError("dag_fixed_test_candidate_transaction_invalid")
        # WorkflowRepository's original row API uses connection.execute(), so
        # an unfamiliar caller factory would otherwise leak an incidental
        # TypeError from _fenced instead of a bounded domain rejection. Do not
        # replace it: this participant leaves caller connection factories alone.
        if connection.row_factory is not sqlite3.Row or connection.text_factory is not str:
            raise WorkflowRepositoryError("dag_fixed_test_candidate_transaction_invalid")
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            databases = cursor.execute("PRAGMA database_list").fetchall()
            main = [row[2] for row in databases if row[1] == "main"]
            names = {row[1] for row in databases}
            fk = cursor.execute("PRAGMA foreign_keys").fetchone()
            query_only = cursor.execute("PRAGMA query_only").fetchone()
            if (len(main) != 1 or Path(main[0]).resolve() != self.repository.db_path
                    or names != {"main"} or fk != (1,) or query_only != (0,)):
                raise WorkflowRepositoryError("dag_fixed_test_candidate_transaction_invalid")
        finally:
            cursor.close()

    @staticmethod
    def _require_pristine_execution_history(connection: sqlite3.Connection, owner: str, workflow: str) -> None:
        """Reject any retained execution footprint before first admission.

        The prepared reader's zero-footprint contract is scoped to the selected
        generation. A first-admission candidate must also reject a damaged or
        residual sibling reservation, even if the candidate step itself still
        looks prepared. These bounded existence probes only observe the caller's
        writer snapshot and never repair or consume sibling history.
        """
        names = {row[0] for row in connection.execute(
            "SELECT name FROM main.sqlite_master WHERE type='table'")}
        required = (
            "workflow_dispatches",
            "workflow_budget_reservations",
            "capability_reservations",
            "workflow_dag_writer_leases",
            "workflow_dag_root_reservations",
        )
        if any(name not in names for name in required):
            raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
        for table in required:
            if connection.execute(f"SELECT 1 FROM main.{table} WHERE workflow_id=? LIMIT 1",
                                  (workflow,)).fetchone() is not None:
                raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
        for table in ("capability_step_bindings", "workflow_fixed_test_contexts"):
            if table in names and connection.execute(
                    f"SELECT 1 FROM main.{table} WHERE workflow_id=? LIMIT 1",
                    (workflow,)).fetchone() is not None:
                raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")

    def read(self, claim: CoordinatorClaim, *, step_key: str, generation: int, expected_revision: int,
             qualification: NodeSandboxQualification, now: float, connection: sqlite3.Connection,
             code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> DagUnadmittedTestContext:
        """Read only; a caller-owned transaction is required and never committed."""
        _id(step_key)
        _integer(generation)
        now = _time(now)
        try:
            self._connection(connection)
            if type(qualification) is not NodeSandboxQualification:
                raise WorkflowRepositoryError("dag_fixed_test_qualification_conflict")
            qualified = NodeSandboxQualification.parse(qualification.canonical_bytes)
            workflow = self.repository._fenced(connection, claim, now, expected_revision,
                                                workflow_schema_version=2)
            self.repository._creation_open(connection, workflow, workflow_schema_version=2)
            # Inspect an optional leaf on the same trusted repository rather
            # than constructing a second authority from a caller database path.
            # An absent leaf is harmless; partial declarations are rejected.
            inspect_optional_schema_in_writer(connection, repository=self.repository)
            from .workflow_schema import inspect_schema
            metadata = inspect_schema(connection)
            if metadata is not None and metadata["minimum_reader_version"] == 24:
                from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
                history = verify_sequential_history_in_writer(connection, repository=self.repository,
                    owner_id=claim.owner_id, workspace_id=claim.workspace_id, workflow_id=claim.workflow_id,
                    expected_revision=expected_revision)
                if any(fact.occupied and (fact.step_key, fact.generation) == (step_key, generation)
                       for fact in history.generations):
                    raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
            else:
                if self.sandbox_refs:
                    raise WorkflowRepositoryError("dag_fixed_test_multistep_reader24_required")
                self._require_pristine_execution_history(connection, claim.owner_id, claim.workflow_id)
            # Both readers consume exactly this snapshot. The prepared reader
            # retains reader20's all-zero execution footprint contract.
            current = WorkflowDagExecutionReader(self.repository).read(
                claim.owner_id, claim.workflow_id, connection=connection)
            facts = WorkflowDagPreparationReader(self.repository).read(claim.owner_id,
                claim.workflow_id, step_key=step_key, generation=generation,
                connection=connection, code_materials=code_materials)
            row, registered = facts.consumer.step, self.registration
            definition = parse_dag_definition(workflow["definition_snapshot"])
            declared = next((item for item in definition.steps if item.step_key == step_key), None)
            if (registered.owner_id, registered.workspace_id, registered.definition_digest) != (
                    claim.owner_id, claim.workspace_id, workflow["definition_digest"]):
                raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
            if (self.node_inputs.owner_id, self.node_inputs.workspace_id) != (
                    claim.owner_id, claim.workspace_id):
                raise WorkflowRepositoryError("dag_fixed_test_input_registration_conflict")
            if (declared is None or step_key not in registered.step_keys or declared.kind != "validation"
                    or type(declared.isolation) is not IsolatedWriterIsolation
                    or declared.isolation.workspace_ref != self.sandbox_for_step(step_key)
                    or not facts.consumer.is_current or row.state != "ready"
                    or current.scope.workflow_revision != expected_revision
                    or row.wait_deadline is None or row.wait_deadline <= now):
                raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
            resolved = parse_resolved(row.resolved_snapshot)
            contract = resolved.contract
            adapter = decode_snapshot(resolved.snapshot)["adapter_ref"]
            required_capabilities = tuple(CatalogRef(item.id, item.revisions[0])
                for item in contract.capability_requirements if len(item.revisions) == 1)
            if (adapter != {"id": registered.adapter_ref.id, "revision": registered.adapter_ref.revision}
                    or registered.adapter_ref != CatalogRef("fixed-tests", 1)
                    or contract.policy_ref != registered.policy_ref
                    or required_capabilities != registered.capability_refs
                    or len(required_capabilities) != len(contract.capability_requirements)
                    or contract.validator_refs != registered.validator_refs
                    or contract.retry_class != "manual_only" or contract.context_refs
                    or len(contract.input_refs) != 1
                    or tuple(item.output_key for item in contract.output_specs) != registered.output_keys
                    or any(item.kind != "artifact" or not item.required for item in contract.output_specs)
                    or contract.budget.max_tokens != 0 or contract.budget.max_model_requests != 0):
                raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
            named, = contract.input_refs
            if named.ref_key != registered.source_alias or type(named.reference) is not CodeRevisionReference:
                raise WorkflowRepositoryError("dag_fixed_test_source_conflict")
            if (self.node_inputs.node_id != qualified.node_id
                    or row.target_key != qualified.node_id
                    or not qualified.qualified_at <= now < qualified.valid_until
                    or qualified.resource_limits.timeout_seconds < contract.budget.max_active_seconds):
                raise WorkflowRepositoryError("dag_fixed_test_qualification_conflict")
            if (not _node_enabled(connection, claim.owner_id, claim.workspace_id, row.target_key)
                    or not _current_node_credential_exists(connection, claim.owner_id, row.target_key)):
                raise WorkflowRepositoryError("input_receipt_required")
            matching_inputs = tuple(item for item in self.node_inputs.aliases
                if item[0] == registered.source_alias)
            if len(self.node_inputs.aliases) != 1 or len(matching_inputs) != 1:
                raise WorkflowRepositoryError("dag_fixed_test_input_registration_conflict")
            commands = _command_set(connection, owner=claim.owner_id, workflow=claim.workflow_id,
                generation=generation, resolved=resolved, target=row.target_key,
                public_key=self.repository.artifact_input_public_key,
                aliases={item[0]: (item[1], item[2]) for item in self.node_inputs.aliases})
            if len(commands) != 1 or commands[0]["status"] != "succeeded":
                raise WorkflowRepositoryError("input_receipt_required")
            receipt = DagFixedTestReceiveReceipt.parse(commands[0]["result"])
            source = DagFixedTestInput(named.ref_key, named.reference, receipt)
            # Preserve the frozen producer generation. No current producer head
            # is substituted into an already-prepared consumer.
            stored = parse_contract(row.contract_snapshot)
            original, = stored.input_refs
            pins = ()
            if type(original.reference) is PriorOutputReference:
                prior = original.reference
                producer = next((item for item in facts.producers
                                 if item.identity.step_key == prior.step_key), None)
                if producer is None or producer.step.subject_digest is None:
                    raise WorkflowRepositoryError("dag_fixed_test_source_conflict")
                pins = (DagProducerPin(named.ref_key, prior.step_key, producer.identity.generation,
                                       prior.output_key, named.reference),)
                subject = producer.step.subject_digest
            else:
                # The external source has no producer publication subject.
                # Domain-separate its already-authorized complete concrete ref,
                # including the retained bundle identity, without caller input.
                subject = canonical_digest({"schema_version": 1, "kind": "dag-fixed-test-external-source",
                    "source": reference_values((NamedReference(named.ref_key, named.reference),))[0]})
            result = DagUnadmittedTestContext(1, claim.owner_id, claim.workspace_id, claim.workflow_id,
                expected_revision, workflow["definition_digest"], step_key, generation,
                registered.registration_digest, resolved.digest, pins, source, subject,
                qualified.qualification_digest)
            # Force the canonical bound before returning a candidate to a writer.
            canonical_json(result.payload())
            return result
        except WorkflowRepositoryError:
            raise
        except ArtifactReceiveError as exc:
            raise WorkflowRepositoryError("input_receipt_required") from exc
        except WorkflowFixedTestSchemaError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except WorkflowValidationError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except sqlite3.Error as exc:
            raise WorkflowRepositoryError("dag_fixed_test_candidate_store") from exc
        except (AttributeError, TypeError, ValueError, UnicodeError, OSError, RuntimeError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_candidate_invalid") from exc


__all__ = ["WorkflowFixedTestCandidateReader"]
