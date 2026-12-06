"""Default-off first-admission participant for fixed-test DAG reservations.

This leaf consumes only the original Workflow/Capability writer, the prepared
candidate reader, the original capability selector, and the pure whole-history
budget projection. It persists occupancy/context but never creates a Command,
Run, provider usage event, or Node execution. Reader-23 admission revalidates
the pinned qualification against its durable registration and authenticated
Node observation; it does not establish live Linux confinement.

The current version is deliberately scoped to first admission of a workflow
with no prior execution footprint. It rejects replay and admitted siblings
until the aggregate execution/history reader is wired into this transaction.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from fleet_core.artifact_receive import RegisteredNodeInputs
from fleet_core.capability import (
    CapabilityError,
    SelectionRequirements,
    SelectionResult,
    TargetBinding,
    identifier,
)
from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract import parse_resolved
from fleet_core.workflow.dag import IsolatedWriterIsolation
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    NodeSandboxQualification,
    RegisteredDagFixedTest,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import dispatch_token
from hub.domain.capability import CapabilityStoreError
from hub.domain.workflow_records import CoordinatorClaim, DispatchIntent
from hub.infrastructure.capability_repository import MAX_BINDINGS, CapabilityRepository
from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
from hub.infrastructure.workflow_fixed_test_candidate import (
    WorkflowFixedTestCandidateReader,
    validate_registered_node_inputs,
)
from hub.infrastructure.workflow_fixed_test_schema import (
    WorkflowFixedTestSchemaError,
    inspect_optional_schema_in_writer,
)
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
    _time,
)


@dataclass(frozen=True, slots=True)
class DagFixedTestAdmissionResult:
    """Original dispatch intent plus immutable context; never an execute grant."""

    intent: DispatchIntent
    context: DagAdmittedTestContext
    selection: SelectionResult

    @property
    def execution_authorized(self) -> bool:
        return False


class WorkflowFixedTestAdmission:
    """First occupancy writer with a same-transaction qualification boundary.

    ``registration`` and ``qualification`` must come from trusted Hub
    composition. The qualification snapshot is immutable history supplied to
    this boundary; the DTO does not prove current Node boot, physical alias,
    namespace, launcher, cgroup or Linux confinement.

    Reader 23 requires the exact persisted registration and a current
    credential-authenticated observation. Earlier readers retain the explicitly
    supplied development pin. Production composition still requires separately
    verified Node confinement, provider and settlement authorities.
    """

    def __init__(self, capabilities, registration: RegisteredDagFixedTest, *,
                 sandbox_ref, qualification: NodeSandboxQualification,
                 node_inputs: RegisteredNodeInputs,
                 enabled: bool = False, residency_alias: str = "private",
                 qualification_repository=None, qualification_issuer: str | None = None,
                 sandbox_refs: tuple = ()) -> None:
        from fleet_core.workflow.contract_types import CatalogRef

        if type(enabled) is not bool:
            raise WorkflowRepositoryError("invalid_dag_fixed_test_admission_gate")
        if (type(registration) is not RegisteredDagFixedTest
                or type(qualification) is not NodeSandboxQualification
                or type(node_inputs) is not RegisteredNodeInputs):
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
        if type(sandbox_ref) is not CatalogRef:
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
        if not isinstance(capabilities, CapabilityRepository):
            raise WorkflowRepositoryError("dag_fixed_test_capability_authority_invalid")
        try:
            identifier(residency_alias)
            self.registration = RegisteredDagFixedTest.parse(registration.canonical_bytes)
            self.qualification = NodeSandboxQualification.parse(qualification.canonical_bytes)
        except (CapabilityError, WorkflowValidationError, TypeError, AttributeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict") from exc
        self.capabilities = capabilities
        self.repository: WorkflowRepository = capabilities.workflows
        from .workflow_fixed_test_qualification_repository import (
            WorkflowFixedTestQualificationRepository,
        )
        if qualification_repository is not None:
            if (type(qualification_repository) is not WorkflowFixedTestQualificationRepository
                    or qualification_repository.repository is not self.repository
                    or type(qualification_issuer) is not str):
                raise WorkflowRepositoryError("dag_fixed_test_qualification_authority_invalid")
            try:
                identifier(qualification_issuer)
            except CapabilityError as exc:
                raise WorkflowRepositoryError("dag_fixed_test_qualification_authority_invalid") from exc
        elif qualification_issuer is not None:
            raise WorkflowRepositoryError("dag_fixed_test_qualification_authority_invalid")
        self.qualification_repository = qualification_repository
        self.qualification_issuer = qualification_issuer
        self.sandbox_ref = sandbox_ref
        self.sandbox_refs = sandbox_refs
        self.node_inputs = validate_registered_node_inputs(node_inputs)
        self.enabled = enabled
        self.residency_alias = residency_alias
        self.candidate_reader = WorkflowFixedTestCandidateReader(
            self.repository, self.registration, sandbox_ref=sandbox_ref, node_inputs=self.node_inputs,
            sandbox_refs=sandbox_refs)
        self.budget_reader = WorkflowDagBudgetReader(self.repository)

    def validate_qualification_in_writer(self, connection: sqlite3.Connection, *, now: float) -> None:
        """Recheck persisted policy and the latest Node credential before writes.

        The selected fingerprint is a lookup key, not authority: the repository
        revalidates it against the current original Node credential and checks
        the complete observation history in this exact writer snapshot.
        """
        from .workflow_fixed_test_qualification_repository import (
            WorkflowFixedTestQualificationRepository,
            WorkflowFixedTestQualificationRepositoryError,
        )
        from .workflow_schema import WorkflowSchemaError, inspect_schema

        self._writer_guard(connection)
        try:
            metadata = inspect_schema(connection)
        except WorkflowSchemaError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        store = self.qualification_repository
        if store is None:
            if metadata is not None and metadata["minimum_reader_version"] >= 23:
                raise WorkflowRepositoryError("dag_fixed_test_qualification_authority_required")
            return
        if (type(store) is not WorkflowFixedTestQualificationRepository
                or store.repository is not self.repository
                or store.db_path != self.repository.db_path):
            raise WorkflowRepositoryError("dag_fixed_test_qualification_authority_invalid")
        if metadata is None or metadata["minimum_reader_version"] not in (23, 24):
            raise WorkflowRepositoryError("dag_fixed_test_qualification_authority_required")
        row = connection.execute(
            "SELECT CASE WHEN typeof(credential_fingerprint)='text' "
            "AND length(CAST(credential_fingerprint AS BLOB))=64 "
            "THEN credential_fingerprint ELSE NULL END "
            "FROM main.platform_fixed_test_qualification_observations "
            "WHERE owner_id=? AND workspace_id=? AND registration_id=? "
            "ORDER BY observation_sequence DESC LIMIT 1",
            (self.registration.owner_id, self.registration.workspace_id,
             self.registration.registration_id),
        ).fetchone()
        if row is None:
            raise WorkflowRepositoryError("workflow_fixed_test_qualification_observation_missing")
        try:
            retained = store.read_current_in_writer(connection, registration=self.registration,
                expected_issuer=self.qualification_issuer, owner_id=self.registration.owner_id,
                workspace_id=self.registration.workspace_id, node_id=self.qualification.node_id,
                node_boot_id=self.qualification.node_boot_id, credential_fingerprint=row[0],
                source_alias=self.registration.source_alias, now=now)
        except WorkflowFixedTestQualificationRepositoryError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        if retained.qualification_policy.canonical_bytes != self.qualification.canonical_bytes:
            raise WorkflowRepositoryError("dag_fixed_test_qualification_policy_conflict")

    def _writer_guard(self, connection: sqlite3.Connection) -> None:
        """Reject foreign writers without reading/creating the TEMP namespace."""
        if (not isinstance(connection, sqlite3.Connection) or not connection.in_transaction
                or connection.row_factory is not sqlite3.Row or connection.text_factory is not str):
            raise WorkflowRepositoryError("dag_fixed_test_admission_transaction_invalid")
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
                raise WorkflowRepositoryError("dag_fixed_test_admission_transaction_invalid")
        except (OSError, RuntimeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_admission_transaction_invalid") from exc
        finally:
            cursor.close()

    def _audit_global_live_leases(self, connection: sqlite3.Connection,
                                   *, physical_resource_key: str) -> None:
        """Close the global live-resource inventory before first admission.

        A held/isolated DAG writer lease is comparable only when its dispatch,
        fixed context, scope and qualification all survive together. Missing,
        cross-scope or malformed associations are retained history but are
        unsafe for a new admission, so this bounded audit fails closed.
        """
        rows = connection.execute(
            "SELECT "
            "CASE WHEN l.owner_id IS NULL THEN NULL WHEN typeof(l.owner_id)='text' AND length(CAST(l.owner_id AS BLOB)) BETWEEN 1 AND 256 THEN l.owner_id ELSE X'FF' END,"
            "CASE WHEN l.workspace_id IS NULL THEN NULL WHEN typeof(l.workspace_id)='text' AND length(CAST(l.workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN l.workspace_id ELSE X'FF' END,"
            "CASE WHEN l.workflow_id IS NULL THEN NULL WHEN typeof(l.workflow_id)='text' AND length(CAST(l.workflow_id AS BLOB)) BETWEEN 1 AND 256 THEN l.workflow_id ELSE X'FF' END,"
            "CASE WHEN l.step_key IS NULL THEN NULL WHEN typeof(l.step_key)='text' AND length(CAST(l.step_key AS BLOB)) BETWEEN 1 AND 256 THEN l.step_key ELSE X'FF' END,"
            "CASE WHEN l.generation IS NULL THEN NULL WHEN typeof(l.generation)='integer' AND l.generation BETWEEN 1 AND 9007199254740991 THEN l.generation ELSE '__invalid_integer__' END,"
            "CASE WHEN l.dispatch_token IS NULL THEN NULL WHEN typeof(l.dispatch_token)='text' AND length(CAST(l.dispatch_token AS BLOB))=64 AND l.dispatch_token NOT GLOB '*[^0-9a-f]*' THEN l.dispatch_token ELSE X'FF' END,"
            "CASE WHEN d.owner_id IS NULL THEN NULL WHEN typeof(d.owner_id)='text' AND length(CAST(d.owner_id AS BLOB)) BETWEEN 1 AND 256 THEN d.owner_id ELSE X'FF' END,"
            "CASE WHEN d.workspace_id IS NULL THEN NULL WHEN typeof(d.workspace_id)='text' AND length(CAST(d.workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN d.workspace_id ELSE X'FF' END,"
            "CASE WHEN d.workflow_id IS NULL THEN NULL WHEN typeof(d.workflow_id)='text' AND length(CAST(d.workflow_id AS BLOB)) BETWEEN 1 AND 256 THEN d.workflow_id ELSE X'FF' END,"
            "CASE WHEN d.step_key IS NULL THEN NULL WHEN typeof(d.step_key)='text' AND length(CAST(d.step_key AS BLOB)) BETWEEN 1 AND 256 THEN d.step_key ELSE X'FF' END,"
            "CASE WHEN d.generation IS NULL THEN NULL WHEN typeof(d.generation)='integer' AND d.generation BETWEEN 1 AND 9007199254740991 THEN d.generation ELSE '__invalid_integer__' END,"
            "CASE WHEN d.target_key IS NULL THEN NULL WHEN typeof(d.target_key)='text' AND length(CAST(d.target_key AS BLOB)) BETWEEN 1 AND 256 THEN d.target_key ELSE X'FF' END,"
            "CASE WHEN d.stage IS NULL THEN NULL WHEN typeof(d.stage)='text' AND length(CAST(d.stage AS BLOB)) BETWEEN 1 AND 32 THEN d.stage ELSE X'FF' END,"
            "CASE WHEN c.owner_id IS NULL THEN NULL WHEN typeof(c.owner_id)='text' AND length(CAST(c.owner_id AS BLOB)) BETWEEN 1 AND 256 THEN c.owner_id ELSE X'FF' END,"
            "CASE WHEN c.workspace_id IS NULL THEN NULL WHEN typeof(c.workspace_id)='text' AND length(CAST(c.workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN c.workspace_id ELSE X'FF' END,"
            "CASE WHEN c.workflow_id IS NULL THEN NULL WHEN typeof(c.workflow_id)='text' AND length(CAST(c.workflow_id AS BLOB)) BETWEEN 1 AND 256 THEN c.workflow_id ELSE X'FF' END,"
            "CASE WHEN c.step_key IS NULL THEN NULL WHEN typeof(c.step_key)='text' AND length(CAST(c.step_key AS BLOB)) BETWEEN 1 AND 256 THEN c.step_key ELSE X'FF' END,"
            "CASE WHEN c.generation IS NULL THEN NULL WHEN typeof(c.generation)='integer' AND c.generation BETWEEN 1 AND 9007199254740991 THEN c.generation ELSE '__invalid_integer__' END,"
            "CASE WHEN c.context_snapshot IS NULL THEN NULL WHEN typeof(c.context_snapshot)='blob' AND length(c.context_snapshot) BETWEEN 1 AND 65536 THEN c.context_snapshot ELSE X'FF' END,"
            "CASE WHEN c.context_digest IS NULL THEN NULL WHEN typeof(c.context_digest)='text' AND length(CAST(c.context_digest AS BLOB))=64 AND c.context_digest NOT GLOB '*[^0-9a-f]*' THEN c.context_digest ELSE X'FF' END,"
            "CASE WHEN c.physical_resource_key IS NULL THEN NULL WHEN typeof(c.physical_resource_key)='text' AND length(CAST(c.physical_resource_key AS BLOB))=64 AND c.physical_resource_key NOT GLOB '*[^0-9a-f]*' THEN c.physical_resource_key ELSE X'FF' END,"
            "CASE WHEN c.qualification_snapshot IS NULL THEN NULL WHEN typeof(c.qualification_snapshot)='blob' AND length(c.qualification_snapshot) BETWEEN 1 AND 65536 THEN c.qualification_snapshot ELSE X'FF' END,"
            "CASE WHEN c.qualification_digest IS NULL THEN NULL WHEN typeof(c.qualification_digest)='text' AND length(CAST(c.qualification_digest AS BLOB))=64 AND c.qualification_digest NOT GLOB '*[^0-9a-f]*' THEN c.qualification_digest ELSE X'FF' END "
            "FROM main.workflow_dag_writer_leases l "
            "LEFT JOIN main.workflow_dispatches d ON d.token=l.dispatch_token "
            "LEFT JOIN main.workflow_fixed_test_contexts c ON c.dispatch_token=l.dispatch_token "
            "WHERE l.state IN ('held','isolated') ORDER BY l.owner_id,l.workflow_id,l.step_key,l.generation LIMIT 33"
        ).fetchall()
        if len(rows) > 32:
            raise WorkflowRepositoryError("dag_fixed_test_live_lease_limit")
        for row in rows:
            scope = tuple(row[index] for index in range(4)) + (row[4],)
            dispatch_scope = tuple(row[index] for index in range(6, 10)) + (row[10],)
            context_scope = tuple(row[index] for index in range(13, 17)) + (row[17],)
            if (row[5] is None or any(value is None for value in dispatch_scope + context_scope)
                    or scope != dispatch_scope or scope != context_scope
                    or row[11] is None or row[12] not in ("intent", "sending", "bound", "unknown")):
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            try:
                context = DagAdmittedTestContext.parse(row[18])
                qualification = NodeSandboxQualification.parse(row[21])
            except (WorkflowValidationError, TypeError, ValueError) as exc:
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable") from exc
            if (context.context_digest != row[19]
                    or context.physical_resource_key != row[20]
                    or context.qualification_snapshot != row[21]
                    or context.qualification_digest != row[22]
                    or qualification.qualification_digest != row[22]
                    or (qualification.node_id, qualification.node_boot_id,
                        qualification.physical_resource_key) != (
                            context.node_id, context.node_boot_id, context.physical_resource_key)
                    or (context.owner_id, context.workspace_id, context.workflow_id,
                        context.step_key, context.generation) != scope
                    or context.dispatch_token != row[5] or context.node_id != row[11]):
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            bindings = connection.execute(
                "SELECT "
                "CASE WHEN b.workspace_id IS NULL THEN NULL WHEN typeof(b.workspace_id)='text' AND length(CAST(b.workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN b.workspace_id ELSE X'FF' END,"
                "CASE WHEN b.node_id IS NULL THEN NULL WHEN typeof(b.node_id)='text' AND length(CAST(b.node_id AS BLOB)) BETWEEN 1 AND 256 THEN b.node_id ELSE X'FF' END,"
                "CASE WHEN b.snapshot IS NULL THEN NULL WHEN typeof(b.snapshot)='blob' AND length(b.snapshot) BETWEEN 1 AND 65536 THEN b.snapshot ELSE X'FF' END,"
                "CASE WHEN b.digest IS NULL THEN NULL WHEN typeof(b.digest)='text' AND length(CAST(b.digest AS BLOB))=64 AND b.digest NOT GLOB '*[^0-9a-f]*' THEN b.digest ELSE X'FF' END,"
                "CASE WHEN r.workspace_id IS NULL THEN NULL WHEN typeof(r.workspace_id)='text' AND length(CAST(r.workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN r.workspace_id ELSE X'FF' END,"
                "CASE WHEN r.target_key IS NULL THEN NULL WHEN typeof(r.target_key)='text' AND length(CAST(r.target_key AS BLOB)) BETWEEN 1 AND 256 THEN r.target_key ELSE X'FF' END,"
                "CASE WHEN r.state IS NULL THEN NULL WHEN typeof(r.state)='text' AND length(CAST(r.state AS BLOB)) BETWEEN 1 AND 32 THEN r.state ELSE X'FF' END "
                "FROM main.capability_step_bindings b "
                "LEFT JOIN main.capability_reservations r USING(owner_id,workflow_id,step_key,generation) "
                "WHERE b.owner_id=? AND b.workflow_id=? AND b.step_key=? AND b.generation=? LIMIT 2",
                (context.owner_id, context.workflow_id, context.step_key, context.generation),
            ).fetchall()
            if len(bindings) != 1:
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            bound = bindings[0]
            try:
                binding = TargetBinding.from_snapshot(bound[2])
            except (CapabilityError, TypeError, ValueError) as exc:
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable") from exc
            if (bound[0] != context.workspace_id or bound[1] != context.node_id
                    or binding.snapshot != bound[2]
                    or hashlib.sha256(bound[2]).hexdigest() != bound[3]
                    or bound[3] != context.binding_digest or binding.node_id != context.node_id
                    or bound[4] != context.workspace_id or bound[5] != context.node_id
                    or bound[6] not in ("held", "isolated")):
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            if context.physical_resource_key == physical_resource_key:
                raise WorkflowRepositoryError("dag_fixed_test_physical_resource_busy")

        # A retained context without a terminal proof is still a live
        # occupancy record. It must have exactly one matching held/isolated
        # lease in the same scope and dispatch token; otherwise a new
        # admission cannot safely reason about the physical resource.
        contexts = connection.execute(
            "SELECT "
            "CASE WHEN owner_id IS NULL THEN NULL WHEN typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND 256 THEN owner_id ELSE X'FF' END,"
            "CASE WHEN workspace_id IS NULL THEN NULL WHEN typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN workspace_id ELSE X'FF' END,"
            "CASE WHEN workflow_id IS NULL THEN NULL WHEN typeof(workflow_id)='text' AND length(CAST(workflow_id AS BLOB)) BETWEEN 1 AND 256 THEN workflow_id ELSE X'FF' END,"
            "CASE WHEN step_key IS NULL THEN NULL WHEN typeof(step_key)='text' AND length(CAST(step_key AS BLOB)) BETWEEN 1 AND 256 THEN step_key ELSE X'FF' END,"
            "CASE WHEN generation IS NULL THEN NULL WHEN typeof(generation)='integer' AND generation BETWEEN 1 AND 9007199254740991 THEN generation ELSE '__invalid_integer__' END,"
            "CASE WHEN dispatch_token IS NULL THEN NULL WHEN typeof(dispatch_token)='text' AND length(CAST(dispatch_token AS BLOB))=64 AND dispatch_token NOT GLOB '*[^0-9a-f]*' THEN dispatch_token ELSE X'FF' END,"
            "CASE WHEN terminal_proof_snapshot IS NULL THEN NULL WHEN typeof(terminal_proof_snapshot)='blob' AND length(terminal_proof_snapshot) BETWEEN 1 AND 8192 THEN terminal_proof_snapshot ELSE X'FF' END,"
            "CASE WHEN terminal_proof_digest IS NULL THEN NULL WHEN typeof(terminal_proof_digest)='text' AND length(CAST(terminal_proof_digest AS BLOB))=64 AND terminal_proof_digest NOT GLOB '*[^0-9a-f]*' THEN terminal_proof_digest ELSE X'FF' END,"
            "CASE WHEN context_snapshot IS NULL THEN NULL WHEN typeof(context_snapshot)='blob' AND length(context_snapshot) BETWEEN 1 AND 65536 THEN context_snapshot ELSE X'FF' END "
            "FROM main.workflow_fixed_test_contexts ORDER BY owner_id,workflow_id,step_key,generation LIMIT 257"
        ).fetchall()
        if len(contexts) > 256:
            raise WorkflowRepositoryError("dag_fixed_test_live_lease_limit")
        for context_row in contexts:
            scope = tuple(context_row[index] for index in range(5))
            token = context_row[5]
            proof_snapshot, proof_digest, context_snapshot = context_row[6], context_row[7], context_row[8]
            if (any(value is None for value in scope) or type(scope[0]) is not str
                    or type(scope[1]) is not str or type(scope[2]) is not str
                    or type(scope[3]) is not str or type(scope[4]) is not int
                    or not 1 <= scope[4] <= 9007199254740991
                    or type(token) is not str or len(token) != 64
                    or any(char not in "0123456789abcdef" for char in token)):
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            if proof_snapshot is not None or proof_digest is not None:
                # Only an original authenticated settlement can make retained
                # history reusable. A proof-shaped row alone cannot release a
                # physical resource or hide a missing/corrupt reservation.
                if (proof_snapshot is None or proof_digest is None
                        or type(proof_snapshot) is not bytes or type(proof_digest) is not str
                        or len(proof_snapshot) > 8192 or len(proof_snapshot) < 1
                        or len(proof_digest) != 64
                        or any(char not in "0123456789abcdef" for char in proof_digest)):
                    raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
                from .workflow_fixed_test_settlement import WorkflowFixedTestSettlement

                try:
                    WorkflowFixedTestSettlement(self.repository).verify_released_in_writer(
                        connection, owner_id=scope[0], workflow_id=scope[2],
                        step_key=scope[3], generation=scope[4])
                except WorkflowRepositoryError as exc:
                    raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable") from exc
                continue
            try:
                retained_context = DagAdmittedTestContext.parse(context_snapshot)
            except (WorkflowValidationError, TypeError, ValueError) as exc:
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable") from exc
            if (retained_context.owner_id, retained_context.workspace_id,
                    retained_context.workflow_id, retained_context.step_key,
                    retained_context.generation, retained_context.dispatch_token) != (*scope, token):
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            if retained_context.physical_resource_key == physical_resource_key:
                raise WorkflowRepositoryError("dag_fixed_test_physical_resource_busy")
            leases = connection.execute(
                "SELECT "
                "CASE WHEN owner_id IS NULL THEN NULL WHEN typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND 256 THEN owner_id ELSE X'FF' END,"
                "CASE WHEN workspace_id IS NULL THEN NULL WHEN typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND 256 THEN workspace_id ELSE X'FF' END,"
                "CASE WHEN workflow_id IS NULL THEN NULL WHEN typeof(workflow_id)='text' AND length(CAST(workflow_id AS BLOB)) BETWEEN 1 AND 256 THEN workflow_id ELSE X'FF' END,"
                "CASE WHEN step_key IS NULL THEN NULL WHEN typeof(step_key)='text' AND length(CAST(step_key AS BLOB)) BETWEEN 1 AND 256 THEN step_key ELSE X'FF' END,"
                "CASE WHEN generation IS NULL THEN NULL WHEN typeof(generation)='integer' AND generation BETWEEN 1 AND 9007199254740991 THEN generation ELSE '__invalid_integer__' END,"
                "CASE WHEN dispatch_token IS NULL THEN NULL WHEN typeof(dispatch_token)='text' AND length(CAST(dispatch_token AS BLOB))=64 AND dispatch_token NOT GLOB '*[^0-9a-f]*' THEN dispatch_token ELSE X'FF' END,"
                "CASE WHEN state IS NULL THEN NULL WHEN typeof(state)='text' AND length(CAST(state AS BLOB)) BETWEEN 1 AND 32 THEN state ELSE X'FF' END "
                "FROM main.workflow_dag_writer_leases WHERE dispatch_token=? LIMIT 2", (token,)
            ).fetchall()
            if len(leases) != 1:
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")
            lease = leases[0]
            if tuple(lease[index] for index in range(5)) != scope or lease[5] != token or lease[6] not in ("held", "isolated"):
                raise WorkflowRepositoryError("dag_fixed_test_live_lease_uncomparable")

    def admit(self, claim: CoordinatorClaim, *, step_key: str, generation: int,
              expected_revision: int, now: float,
              connection: sqlite3.Connection | None = None) -> DagFixedTestAdmissionResult:
        """Reserve the original DAG resources once; this does not enqueue work."""
        if self.enabled is not True:
            raise WorkflowRepositoryError("dag_fixed_test_admission_disabled")
        if type(claim) is not CoordinatorClaim:
            raise WorkflowRepositoryError("invalid_claim")
        now = _time(now)
        try:
            if connection is not None:
                self._writer_guard(connection)
            with self.capabilities._transaction(connection=connection) as writer:
                self._writer_guard(writer)
                workflow = self.repository._fenced(writer, claim, now, expected_revision,
                    workflow_schema_version=2)
                self.repository._creation_open(writer, workflow, workflow_schema_version=2)
                self.validate_qualification_in_writer(writer, now=now)
                # The candidate rechecks every retained generation in this
                # snapshot; reader24 requires authenticated historical release.
                if self.sandbox_refs != self.candidate_reader.sandbox_refs:
                    raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
                sandbox_ref = self.candidate_reader.sandbox_for_step(step_key)
                candidate = self.candidate_reader.read(claim, step_key=step_key,
                    generation=generation, expected_revision=expected_revision,
                    qualification=self.qualification, now=now, connection=writer)
                if (candidate.owner_id, candidate.workspace_id, candidate.workflow_id,
                        candidate.step_key, candidate.generation) != (
                        claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation):
                    raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
                if not inspect_optional_schema_in_writer(writer, repository=self.repository):
                    raise WorkflowRepositoryError("dag_fixed_test_schema_required")

                definition = self.repository._get_in_transaction(writer, claim.owner_id, claim.workflow_id)
                from fleet_core.workflow.dag import parse_dag_definition

                graph = parse_dag_definition(definition.definition_snapshot)
                declared = next((item for item in graph.steps if item.step_key == step_key), None)
                if declared is None or type(declared.isolation) is not IsolatedWriterIsolation:
                    raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
                if (declared.isolation.workspace_ref != sandbox_ref
                        or candidate.registration_digest != self.registration.registration_digest
                        or candidate.qualification_digest != self.qualification.qualification_digest):
                    raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
                if not self.qualification.qualified_at <= now < self.qualification.valid_until:
                    raise WorkflowRepositoryError("dag_fixed_test_qualification_conflict")
                if self.qualification.resource_limits.os != self.registration.required_os:
                    raise WorkflowRepositoryError("dag_fixed_test_qualification_conflict")

                resolved_row = writer.execute(
                    "SELECT resolved_snapshot FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? "
                    "AND workflow_id=? AND step_key=? AND generation=? AND is_current=1",
                    (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation),
                ).fetchone()
                if resolved_row is None or resolved_row[0] is None:
                    raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
                resolved_snapshot = bytes(resolved_row[0])
                resolved = parse_resolved(resolved_snapshot)
                contract = resolved.contract
                if (contract.budget.max_tokens != 0 or contract.budget.max_model_requests != 0
                        or self.registration.reserve_tokens != 0 or self.registration.reserve_requests != 0
                        or tuple((item.output_key, item.kind, item.required, item.max_bytes)
                            for item in contract.output_specs) != (
                                ("test_report", "artifact", True, 8192),
                                ("junit", "artifact", True, 32768))):
                    raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")
                from fleet_core.workflow.contract_types import CatalogRef

                requirements = SelectionRequirements(
                    owner_id=claim.owner_id,
                    workspace_id=claim.workspace_id,
                    template=CatalogRef(graph.template_id, graph.revision),
                    owner_role="operator",
                    adapter_id=self.registration.adapter_ref.id,
                    capabilities=contract.capability_requirements,
                    input_digest=candidate.resolved_digest,
                    operating_systems=(self.registration.required_os,),
                    input_aliases=(self.registration.source_alias,),
                    residency_aliases=(self.residency_alias,),
                    memory_bytes=self.qualification.resource_limits.memory_bytes,
                    disk_bytes=self.qualification.resource_limits.disk_bytes,
                    max_active_seconds=contract.budget.max_active_seconds,
                    result_limit_bytes=65536,
                )
                selection = self.capabilities._select(writer, requirements, now=now,
                    node_id=self.qualification.node_id)
                binding = selection.binding
                if binding is None:
                    raise WorkflowRepositoryError("dag_fixed_test_capability_unavailable")
                if (binding.node_id != self.qualification.node_id
                        or binding.memory_bytes != self.qualification.resource_limits.memory_bytes
                        or binding.disk_bytes != self.qualification.resource_limits.disk_bytes):
                    raise WorkflowRepositoryError("dag_fixed_test_capability_binding_conflict")

                # Reuse the original same-connection precheck and pure
                # projection after this module's stricter original-main
                # writer guard. The reader has its own equivalent namespace
                # checks and never opens a second connection.
                budget_decision = self.budget_reader.precheck(
                    claim.owner_id, claim.workflow_id, step_key=step_key,
                    generation=generation, reserve_tokens=0, reserve_requests=0,
                    connection=writer)
                if (not budget_decision.budget_available or budget_decision.existing_reservation):
                    raise WorkflowRepositoryError(budget_decision.reason_code or "dag_budget_reservation_conflict")
                if not budget_decision.first_root:
                    from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
                    verify_sequential_history_in_writer(writer, repository=self.repository,
                        owner_id=claim.owner_id, workspace_id=claim.workspace_id,
                        workflow_id=claim.workflow_id, expected_revision=expected_revision)

                # The history guard rejects every unsettled other generation.
                # This slice intentionally admits one active fixed-test step,
                # including when the graph's declared parallel limit is larger.
                if graph.max_parallel < 1:
                    raise WorkflowRepositoryError("dag_fixed_test_max_parallel_exhausted")
                token = dispatch_token(claim.owner_id, claim.workflow_id, step_key, generation)
                command_id = remote_test_command_id(token)
                key = (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation)
                physical = self.qualification.physical_resource_key
                self._audit_global_live_leases(writer, physical_resource_key=physical)
                existing_lease = writer.execute("SELECT 1 FROM main.workflow_dag_writer_leases "
                    "WHERE owner_id=? AND workspace_id=? AND writer_ref_id=? AND writer_ref_revision=? "
                    "AND state IN ('held','isolated') LIMIT 1",
                    (claim.owner_id, claim.workspace_id, sandbox_ref.id,
                     sandbox_ref.revision)).fetchone()
                if existing_lease is not None:
                    raise WorkflowRepositoryError("dag_fixed_test_writer_busy")

                admission_revision = expected_revision + 1
                if admission_revision > 9007199254740991:
                    raise WorkflowRepositoryError("invalid_integer")
                context = DagAdmittedTestContext(
                    candidate.schema_version, candidate.owner_id, candidate.workspace_id,
                    candidate.workflow_id, candidate.workflow_revision, candidate.definition_digest,
                    candidate.step_key, candidate.generation, candidate.registration_digest,
                    candidate.resolved_digest, candidate.producer_pins, candidate.source_input,
                    candidate.source_subject_digest, candidate.qualification_digest,
                    admission_revision, token, candidate.resolved_digest,
                    hashlib.sha256(binding.snapshot).hexdigest(), binding.node_id,
                    self.qualification.node_boot_id, physical, self.qualification.canonical_bytes,
                    CatalogRef("dag-fixed-test-no-provider", 1),
                )
                context_raw = context.canonical_bytes
                context_digest = hashlib.sha256(context_raw).hexdigest()
                qualification_raw = self.qualification.canonical_bytes
                qualification_digest = self.qualification.qualification_digest
                step = writer.execute("SELECT state,resolved_snapshot,resolved_digest,wait_deadline "
                    "FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
                    "AND step_key=? AND generation=? AND is_current=1", key).fetchone()
                if (step is None or step["state"] != "ready"
                        or bytes(step["resolved_snapshot"]) != resolved_snapshot
                        or step["resolved_digest"] != candidate.resolved_digest
                        or step["wait_deadline"] is None or step["wait_deadline"] <= now):
                    raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")
                token_existing = writer.execute("SELECT 1 FROM main.workflow_dispatches WHERE token=?", (token,)).fetchone()
                if token_existing is not None:
                    raise WorkflowRepositoryError("dag_fixed_test_admission_replay_unsupported")

                writer.execute(
                    "INSERT INTO main.workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,"
                    "payload_hash,target_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (*key, token, candidate.resolved_digest, binding.node_id, now, now),
                )
                writer.execute(
                    "INSERT INTO main.workflow_budget_reservations(owner_id,workspace_id,workflow_id,step_key,generation,"
                    "reserved_tokens,reserved_requests,settlement,created_at,updated_at) VALUES(?,?,?,?,?,0,0,'reserved',?,?)",
                    (*key, now, now),
                )
                writer.execute(
                    "INSERT INTO main.capability_reservations(owner_id,workspace_id,workflow_id,step_key,generation,"
                    "target_key,state,created_at,updated_at) VALUES(?,?,?,?,?,?,'held',?,?)",
                    (*key, binding.node_id, now, now),
                )
                if writer.execute("SELECT count(*) FROM main.capability_step_bindings").fetchone()[0] >= MAX_BINDINGS:
                    raise WorkflowRepositoryError("capability_catalog_limit")
                writer.execute(
                    "INSERT INTO main.capability_step_bindings(owner_id,workspace_id,workflow_id,step_key,generation,node_id,"
                    "snapshot,digest,requirements_snapshot,memory_bytes,disk_bytes,created_at,admission_revision) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (*key, binding.node_id, binding.snapshot, context.binding_digest, requirements.snapshot,
                     binding.memory_bytes, binding.disk_bytes, now, admission_revision),
                )
                if budget_decision.first_root:
                    writer.execute(
                        "INSERT INTO main.workflow_dag_root_reservations(owner_id,workspace_id,workflow_id,max_tokens,max_requests,"
                        "charged_tokens,charged_requests,settlement) VALUES(?,?,?,?,?,0,0,'reserved')",
                        (claim.owner_id, claim.workspace_id, claim.workflow_id,
                         graph.budget.max_tokens, graph.budget.max_model_requests),
                    )
                else:
                    writer.execute("UPDATE main.workflow_dag_root_reservations SET settlement='reserved' "
                        "WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
                        (claim.owner_id, claim.workspace_id, claim.workflow_id))
                writer.execute(
                    "INSERT INTO main.workflow_dag_writer_leases(owner_id,workspace_id,writer_ref_id,writer_ref_revision,"
                    "workflow_id,step_key,generation,dispatch_token,state) VALUES(?,?,?,?,?,?,?,?, 'held')",
                    (claim.owner_id, claim.workspace_id, sandbox_ref.id, sandbox_ref.revision,
                     claim.workflow_id, step_key, generation, token),
                )
                writer.execute(
                    "INSERT INTO main.workflow_fixed_test_contexts(owner_id,workspace_id,workflow_id,step_key,generation,"
                    "dispatch_token,context_snapshot,context_digest,command_id,physical_resource_key,qualification_snapshot,"
                    "qualification_digest,terminal_proof_snapshot,terminal_proof_digest) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                    (*key, token, context_raw, context_digest, command_id, physical,
                     qualification_raw, qualification_digest),
                )
                changed_step = writer.execute(
                    "UPDATE main.workflow_steps SET state='dispatching',target_key=?,coordinator_epoch=?,active_deadline=?,"
                    "wait_deadline=NULL,reason_code=NULL,updated_at=? WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
                    "AND step_key=? AND generation=? AND is_current=1",
                    (binding.node_id, claim.epoch, now + contract.budget.max_active_seconds,
                     now, *key),
                )
                if changed_step.rowcount != 1:
                    raise WorkflowRepositoryError("dag_fixed_test_candidate_conflict")

                from hub.infrastructure.workflow_dag_preparation_repository import (
                    WorkflowDagPreparationRepository,
                )

                WorkflowDagPreparationRepository(self.repository)._touch(writer, claim, now)
                self.repository._event(writer, claim.owner_id, claim.workflow_id, "step.admitted",
                    {"step_key": step_key, "generation": generation, "dispatch_token": token,
                     "fixed_test_context_digest": context_digest}, now,
                    state_changes=((step_key, generation, "ready"),))
                self.repository._refresh_owner_queue(writer, claim.owner_id)
                return DagFixedTestAdmissionResult(
                    DispatchIntent(token, candidate.resolved_digest, binding.node_id,
                                   resolved_snapshot), context, selection)
        except WorkflowRepositoryError:
            raise
        except CapabilityStoreError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except CapabilityError as exc:
            raise WorkflowRepositoryError("dag_fixed_test_capability_invalid") from exc
        except (WorkflowFixedTestSchemaError, WorkflowValidationError) as exc:
            raise WorkflowRepositoryError(getattr(exc, "code", "dag_fixed_test_admission_invalid")) from exc
        except (sqlite3.Error, OSError, TypeError, ValueError, AttributeError, KeyError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_admission_invalid") from exc


__all__ = ["DagFixedTestAdmissionResult", "WorkflowFixedTestAdmission"]
