"""Trusted internal first-dispatch port; no runtime or terminal authority.

The production composition keeps this seam disabled until its registration
and qualification authority exists. Development fixtures may exercise the real
coordinator and original writer without substituting a runtime observation.
"""
from __future__ import annotations

from typing import Protocol

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import digest_value, dispatch_token, validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_execution import ExecutionBinding, ExecutionObservation
from hub.domain.workflow_records import CoordinatorClaim
from hub.platform.async_io import run_owned_io


class FixedTestCoordinatorStore(Protocol):
    """Original writer adapter supplied only by trusted composition."""

    repository: object
    registration: RegisteredDagFixedTest
    target_key: str

    def dispatch_prepared(self, claim: CoordinatorClaim, *, registration: RegisteredDagFixedTest,
                          step_key: str, generation: int, expected_revision: int, now: float): ...

    def recover_existing(self, claim: CoordinatorClaim, *, registration: RegisteredDagFixedTest,
                         step_key: str, generation: int, expected_revision: int, now: float): ...

    def terminalize(self, claim: CoordinatorClaim, *, registration: RegisteredDagFixedTest,
                    step_key: str, generation: int, expected_revision: int, now: float) -> bool: ...


class WorkflowFixedTestCoordinatorDispatch:
    """One canonical registration and one owned original-writer operation."""

    def __init__(self, store: FixedTestCoordinatorStore) -> None:
        self.store = store
        try:
            registration = store.registration
            if type(registration) is not RegisteredDagFixedTest:
                raise TypeError("registration")
            self._registration = registration.canonical_bytes
            self.repository = store.repository
            self.target_key = store.target_key
            validate_reference(self.target_key)
            if (not callable(store.dispatch_prepared) or not callable(store.recover_existing)
                    or not callable(store.terminalize)):
                raise TypeError("store")
            self.registration = RegisteredDagFixedTest.parse(self._registration)
        except (AttributeError, TypeError, ValueError, WorkflowValidationError) as exc:
            raise WorkflowPersistenceError("dag_fixed_test_registration_conflict") from exc

    def validate_configuration(self) -> None:
        """Recheck retained registration identity before every dispatch."""
        if (type(self.registration) is not RegisteredDagFixedTest
                or self.registration.canonical_bytes != self._registration
                or self.store.registration.canonical_bytes != self._registration
                or self.store.repository is not self.repository
                or self.store.target_key != self.target_key):
            raise WorkflowPersistenceError("dag_fixed_test_registration_conflict")

    async def dispatch_prepared(self, claim: CoordinatorClaim, *, step_key: str,
                                generation: int, expected_revision: int, now: float) -> None:
        self.validate_configuration()
        if ((claim.owner_id, claim.workspace_id) != (
                self.registration.owner_id, self.registration.workspace_id)
                or step_key not in self.registration.step_keys):
            raise WorkflowPersistenceError("dag_fixed_test_registration_conflict")
        # The worker owns transaction entry/exit. Cancellation must wait for
        # that operation before the coordinator releases its original claim.
        await run_owned_io(self.store.dispatch_prepared, claim,
            registration=RegisteredDagFixedTest.parse(self._registration),
            step_key=step_key, generation=generation,
            expected_revision=expected_revision, now=now)

    async def recover_existing(self, claim: CoordinatorClaim, *, step_key: str,
                               generation: int, expected_revision: int, now: float) -> ExecutionObservation:
        self.validate_configuration()
        result = await run_owned_io(self.store.recover_existing, claim,
            registration=RegisteredDagFixedTest.parse(self._registration),
            step_key=step_key, generation=generation,
            expected_revision=expected_revision, now=now)
        # Revalidate the complete result after the owned I/O handoff. Never
        # expose another scope, terminal evidence or a release permission as
        # an observation from this lookup-only participant.
        try:
            if (type(result.deferred) is not bool
                    or result.create_allowed is not False or result.execution_authorized is not False
                    or result.release_authorized is not False or result.settlement_authorized is not False
                    or result.occupancy_retained is not True
                    or result.state != 'unknown' or result.runtime_state != 'unknown'):
                raise ValueError('recovery authority')
            if result.deferred:
                if (result.lookup_state != 'unknown' or result.binding is not None
                        or result.observation is not None or result.reason_code not in {
                            'workflow_fixed_test_command_unavailable',
                            'workflow_fixed_test_command_state_unverified',
                            'workflow_fixed_test_dispatch_recovery_unavailable'}):
                    raise ValueError('recovery deferred')
            else:
                observation = result.observation
                token = dispatch_token(claim.owner_id, claim.workflow_id, step_key, generation)
                if ((result.owner_id, result.workspace_id, result.workflow_id, result.step_key,
                     result.generation, result.dispatch_token, result.command_id) != (
                        claim.owner_id, claim.workspace_id, claim.workflow_id, step_key,
                        generation, token, remote_test_command_id(token))
                        or type(result.generation) is not int or result.lookup_state != 'present'
                        or result.reason_code != 'workflow_fixed_test_runtime_unverified'
                        or type(observation) is not ExecutionObservation
                        or type(result.binding) is not ExecutionBinding):
                    raise ValueError('recovery scope')
                digest_value(result.context_digest)
                observation.__post_init__()
                result.binding.__post_init__()
                if (observation.binding != result.binding
                        or (result.binding.owner_id, result.binding.workspace_id,
                            result.binding.target_key, result.binding.token,
                            result.binding.execution_id, result.binding.kind, result.binding.run_id) != (
                            claim.owner_id, claim.workspace_id, self.target_key, token,
                            result.command_id, 'external', None)
                        or observation.state != 'unknown' or observation.evidence_source != 'unknown'
                        or observation.reason_code != result.reason_code
                        or observation.task_id is not None or observation.attempt_id is not None
                        or observation.external_outputs is not None):
                    raise ValueError('recovery observation')
        except (AttributeError, TypeError, ValueError, WorkflowValidationError) as exc:
            raise WorkflowPersistenceError('dag_fixed_test_coordinator_result_invalid') from exc
        if result.deferred:
            raise WorkflowPersistenceError(result.reason_code)
        return result.observation

    async def terminalize(self, claim: CoordinatorClaim, *, step_key: str,
                          generation: int, expected_revision: int, now: float) -> bool:
        self.validate_configuration()
        if ((claim.owner_id, claim.workspace_id) != (
                self.registration.owner_id, self.registration.workspace_id)
                or step_key not in self.registration.step_keys):
            raise WorkflowPersistenceError("dag_fixed_test_registration_conflict")
        return await run_owned_io(self.store.terminalize, claim,
            registration=RegisteredDagFixedTest.parse(self._registration),
            step_key=step_key, generation=generation,
            expected_revision=expected_revision, now=now)


__all__ = ["WorkflowFixedTestCoordinatorDispatch"]
