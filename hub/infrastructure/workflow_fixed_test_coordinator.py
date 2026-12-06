"""Original transaction adapter for explicitly registered fixed-test dispatch."""
from __future__ import annotations

from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.workflow_fixed_test_dispatch_writer import (
    FixedTestDispatchResult,
    WorkflowFixedTestDispatchWriter,
)
from hub.infrastructure.workflow_fixed_test_dispatch_recovery import (
    FixedTestDispatchRecoveryObservation,
    FixedTestDispatchRecoveryService,
)
from hub.infrastructure.workflow_repository import (
    WorkflowRepository, WorkflowRepositoryError, _integer, _time,
)


class WorkflowFixedTestCoordinatorRepository:
    """Own one original writer, without a second scheduler or replay path."""

    def __init__(self, writer: WorkflowFixedTestDispatchWriter) -> None:
        if (type(writer) is not WorkflowFixedTestDispatchWriter
                or type(writer.repository) is not WorkflowRepository):
            raise WorkflowRepositoryError("dag_fixed_test_coordinator_configuration_invalid")
        self.writer = writer
        self.repository = writer.repository
        self._registration = writer.admission.registration.canonical_bytes
        self._command_public_key = writer.command_public_key
        self.target_key = writer.admission.qualification.node_id
        self.terminal = None

    def configure_terminal(self, terminal) -> None:
        from .workflow_fixed_test_terminal import WorkflowFixedTestTerminal
        if type(terminal) is not WorkflowFixedTestTerminal or terminal.repository is not self.repository:
            raise WorkflowRepositoryError("dag_fixed_test_terminal_configuration_invalid")
        self.terminal = terminal

    @property
    def registration(self) -> RegisteredDagFixedTest:
        return RegisteredDagFixedTest.parse(self._registration)

    def validate_durable_configuration(self, repository, commands, signing_key) -> None:
        """Check retained original owners without reading or mutating a store.

        Current registration, credential, expiry and Node observation are still
        re-read by admission in the original dispatch transaction. Merely
        supplying a policy DTO cannot satisfy this composition boundary.
        """
        from .workflow_fixed_test_admission import WorkflowFixedTestAdmission
        from .workflow_fixed_test_qualification_repository import WorkflowFixedTestQualificationRepository

        try:
            writer = self.writer
            admission = writer.admission
            authority = admission.qualification_repository
            if (type(writer) is not WorkflowFixedTestDispatchWriter
                    or type(admission) is not WorkflowFixedTestAdmission
                    or type(repository) is not WorkflowRepository
                    or self.repository is not repository or writer.repository is not repository
                    or admission.repository is not repository or writer.commands is not commands
                    or commands.db_path.resolve() != repository.db_path
                    or type(authority) is not WorkflowFixedTestQualificationRepository
                    or authority.repository is not repository or authority.db_path != repository.db_path
                    or type(admission.qualification_issuer) is not str
                    or not admission.qualification_issuer
                    or writer.enabled is not True or admission.enabled is not True
                    or type(signing_key) is not bytes or len(signing_key) != 32
                    or writer.signing_key != signing_key
                    or writer.command_public_key != self._command_public_key
                    or admission.registration.canonical_bytes != self._registration
                    or admission.qualification.node_id != self.target_key):
                raise ValueError("durable fixed-test authority")
        except (AttributeError, TypeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_production_authority_unavailable") from exc

    def dispatch_prepared(self, claim: CoordinatorClaim, *, registration: RegisteredDagFixedTest,
                          step_key: str, generation: int, expected_revision: int, now: float) -> FixedTestDispatchResult:
        if self.writer.enabled is not True:
            raise WorkflowRepositoryError("dag_fixed_test_dispatch_disabled")
        self._validate_scope(claim, registration, step_key)
        with self.repository.transaction() as connection:
            result = self.writer.dispatch_in_writer(connection, claim,
                step_key=step_key, generation=generation,
                expected_revision=expected_revision, now=now)
            if type(result) is not FixedTestDispatchResult:
                raise WorkflowRepositoryError("dag_fixed_test_coordinator_result_invalid")
            try:
                result.__post_init__()
            except (WorkflowPersistenceError, WorkflowValidationError) as exc:
                raise WorkflowRepositoryError("dag_fixed_test_coordinator_result_invalid") from exc
            if ((result.owner_id, result.workspace_id, result.workflow_id, result.step_key, result.generation)
                    != (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation)
                    or result.context.registration_digest != registration.registration_digest
                    or result.context.workflow_revision != expected_revision
                    or result.workflow_revision != expected_revision + 2):
                raise WorkflowRepositoryError("dag_fixed_test_coordinator_result_invalid")
            return result

    def _validate_scope(self, claim, registration, step_key) -> None:
        if (type(registration) is not RegisteredDagFixedTest
                or registration.canonical_bytes != self._registration
                or self.writer.repository is not self.repository
                or self.writer.admission.repository is not self.repository
                or self.writer.admission.registration.canonical_bytes != self._registration
                or self.writer.admission.qualification.node_id != self.target_key
                or self.writer.command_public_key != self._command_public_key
                or type(claim) is not CoordinatorClaim
                or (claim.owner_id, claim.workspace_id) != (registration.owner_id, registration.workspace_id)
                or step_key not in registration.step_keys):
            raise WorkflowRepositoryError("dag_fixed_test_registration_conflict")

    def recover_existing(self, claim: CoordinatorClaim, *, registration: RegisteredDagFixedTest,
                         step_key: str, generation: int, expected_revision: int,
                         now: float) -> FixedTestDispatchRecoveryObservation:
        """Look up the original intent under its current claim, never admit again.

        Admission flags and qualification expiry cannot hide an occupied command.
        The original transaction still fences ownership, epoch, revision and the
        exact current generation; no runtime/terminal state is inferred here.
        """
        self._validate_scope(claim, registration, step_key)
        _integer(generation)
        now = _time(now)
        with self.repository.transaction() as connection:
            self.repository._fenced(connection, claim, now, expected_revision,
                                    workflow_schema_version=2)
            current = connection.execute(
                'SELECT state FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? '
                'AND workflow_id=? AND step_key=? AND generation=? AND is_current=1',
                (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation),
            ).fetchone()
            if current is None or current['state'] not in {
                    'dispatching', 'running', 'waiting_external', 'cancelling', 'unknown'}:
                raise WorkflowRepositoryError('dag_generation_conflict')
            return FixedTestDispatchRecoveryService(self.repository).recover_in_writer(
                connection, owner_id=claim.owner_id, workspace_id=claim.workspace_id,
                workflow_id=claim.workflow_id, step_key=step_key, generation=generation,
                registration=registration, command_public_key=self._command_public_key)

    def terminalize(self, claim: CoordinatorClaim, *, registration: RegisteredDagFixedTest,
                    step_key: str, generation: int, expected_revision: int, now: float) -> bool:
        if self.terminal is None:
            raise WorkflowRepositoryError("dag_fixed_test_terminal_unavailable")
        self._validate_scope(claim, registration, step_key)
        return self.terminal.terminalize(claim, registration=registration, step_key=step_key,
            generation=generation, expected_revision=expected_revision, now=now)


__all__ = ["WorkflowFixedTestCoordinatorRepository"]
