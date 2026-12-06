"""Same-writer, manual-only recovery for schema-2 fixed-test dispatches.

This adapter is intentionally narrower than the generic v1 dispatch service.
It consumes the existing bounded reader on the caller's original transaction,
then exposes either an already-bound external Command or an occupied unknown
state.  It has no storage authority of its own and never interprets a Command
status as runtime or terminal evidence.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Literal

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import (
    digest_value,
    dispatch_token,
    validate_reference,
)
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_execution import ExecutionBinding, ExecutionObservation
from hub.infrastructure.workflow_fixed_test_dispatch_reader import (
    WorkflowFixedTestDispatchObservation,
    WorkflowFixedTestDispatchReaderError,
    read_fixed_test_dispatch_in_writer,
)
from hub.infrastructure.workflow_repository import WorkflowRepository


class WorkflowFixedTestDispatchRecoveryError(WorkflowPersistenceError):
    """Bounded recovery adapter failure without storage or execution authority."""


_UNAVAILABLE = "workflow_fixed_test_dispatch_recovery_unavailable"
_MISSING = "workflow_fixed_test_command_unavailable"
_COMMAND_UNKNOWN = "workflow_fixed_test_command_state_unverified"
_RUNTIME_UNKNOWN = "workflow_fixed_test_runtime_unverified"
_COMMAND_STATES = frozenset({"queued", "leased", "accepted", "running", "succeeded", "failed", "unknown", "expired"})


@dataclass(frozen=True, slots=True)
class FixedTestDispatchRecoveryObservation:
    """Immutable manual-only recovery result.

    ``runtime_state`` is deliberately a separate fixed value.  A queued,
    leased, accepted, running, succeeded, failed, unknown or expired Command
    is still only an intent/transport fact at this boundary; no Command status
    can establish runtime or terminal execution.
    """

    owner_id: str | None
    workspace_id: str | None
    workflow_id: str | None
    step_key: str | None
    generation: int | None
    dispatch_token: str | None
    context_digest: str | None
    command_id: str | None
    lookup_state: Literal["present", "unknown"]
    state: Literal["unknown"]
    runtime_state: Literal["unknown"]
    reason_code: str
    binding: ExecutionBinding | None
    observation: ExecutionObservation | None
    deferred: bool
    create_allowed: Literal[False]
    execution_authorized: Literal[False]
    release_authorized: Literal[False]
    settlement_authorized: Literal[False]
    occupancy_retained: Literal[True]

    def __post_init__(self) -> None:
        try:
            self._validate()
        except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
            raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery") from exc

    def _validate(self) -> None:
        if (type(self.lookup_state) is not str or self.lookup_state not in {"present", "unknown"}
                or type(self.state) is not str or self.state != "unknown"
                or type(self.runtime_state) is not str or self.runtime_state != "unknown"
                or type(self.deferred) is not bool or type(self.reason_code) is not str
                or self.reason_code not in {_UNAVAILABLE, _MISSING, _COMMAND_UNKNOWN, _RUNTIME_UNKNOWN}):
            raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
        if (self.create_allowed is not False or self.execution_authorized is not False
                or self.release_authorized is not False or self.settlement_authorized is not False
                or self.occupancy_retained is not True):
            raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
        identity = (self.owner_id, self.workspace_id, self.workflow_id, self.step_key,
            self.generation, self.dispatch_token, self.context_digest, self.command_id)
        if all(value is None for value in identity):
            if self.lookup_state != "unknown" or self.reason_code != _UNAVAILABLE:
                raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
        else:
            for value in (self.owner_id, self.workspace_id, self.workflow_id, self.step_key, self.command_id):
                validate_reference(value)
            if type(self.generation) is not int or not 1 <= self.generation <= 9007199254740991:
                raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
            digest_value(self.dispatch_token)
            digest_value(self.context_digest)
            if (self.dispatch_token != dispatch_token(self.owner_id, self.workflow_id, self.step_key, self.generation)
                    or self.command_id != remote_test_command_id(self.dispatch_token)):
                raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
        if self.lookup_state == "present":
            if (self.deferred or self.reason_code != _RUNTIME_UNKNOWN
                    or type(self.binding) is not ExecutionBinding
                    or type(self.observation) is not ExecutionObservation):
                raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
            self.binding.__post_init__()
            self.observation.__post_init__()
            if (self.binding.kind != "external" or self.binding.run_id is not None
                    or (self.binding.owner_id, self.binding.workspace_id, self.binding.token, self.binding.execution_id)
                    != (self.owner_id, self.workspace_id, self.dispatch_token, self.command_id)
                    or self.observation.binding != self.binding
                    or self.observation.state != "unknown"
                    or self.observation.reason_code != self.reason_code
                    or self.observation.evidence_source != "unknown"
                    or self.observation.task_id is not None or self.observation.attempt_id is not None
                    or self.observation.external_outputs is not None):
                raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")
        elif (not self.deferred or self.binding is not None or self.observation is not None
                or self.reason_code == _RUNTIME_UNKNOWN):
            raise WorkflowValidationError("invalid_dag_fixed_test_dispatch_recovery")


def _miss(
    *,
    reason: str = _UNAVAILABLE,
    owner_id: str | None = None,
    workspace_id: str | None = None,
    workflow_id: str | None = None,
    step_key: str | None = None,
    generation: int | None = None,
    dispatch_token_value: str | None = None,
    context_digest: str | None = None,
    command_id: str | None = None,
) -> FixedTestDispatchRecoveryObservation:
    return FixedTestDispatchRecoveryObservation(
        owner_id, workspace_id, workflow_id, step_key, generation,
        dispatch_token_value, context_digest, command_id,
        "unknown", "unknown", "unknown", reason, None, None, True,
        False, False, False, False, True,
    )


class FixedTestDispatchRecoveryService:
    """Consume one reader result without opening or mutating a transaction."""

    def __init__(self, repository: WorkflowRepository) -> None:
        if type(repository) is not WorkflowRepository:
            raise WorkflowFixedTestDispatchRecoveryError(
                "workflow_fixed_test_dispatch_repository_invalid"
            )
        self.repository = repository

    def recover_in_writer(
        self,
        connection: sqlite3.Connection,
        *,
        owner_id: str,
        workspace_id: str,
        workflow_id: str,
        step_key: str,
        generation: int,
        registration: RegisteredDagFixedTest,
        command_public_key: bytes,
    ) -> FixedTestDispatchRecoveryObservation:
        """Recover one admitted dispatch from the caller's original writer.

        The call deliberately does not validate or normalize storage itself;
        the reader owns that contract.  Any reader failure, including a miss,
        is represented as an occupied deferred result so callers cannot fall
        through to creation, release, settlement or execution.
        """

        try:
            for value in (owner_id, workspace_id, workflow_id, step_key):
                validate_reference(value)
            if (type(generation) is not int or type(generation) is bool
                    or not 1 <= generation <= 9007199254740991
                    or type(registration) is not RegisteredDagFixedTest
                    or type(command_public_key) is not bytes
                    or len(command_public_key) != 32):
                return _miss()
        except (WorkflowValidationError, TypeError, ValueError, AttributeError):
            return _miss()

        try:
            result = read_fixed_test_dispatch_in_writer(
                connection,
                repository=self.repository,
                owner_id=owner_id,
                workspace_id=workspace_id,
                workflow_id=workflow_id,
                step_key=step_key,
                generation=generation,
                registration=registration,
                command_public_key=command_public_key,
            )
        except WorkflowFixedTestDispatchReaderError:
            # Reader errors are intentionally opaque and occupied.  Do not
            # copy arbitrary error text into a recovery reason or log payload.
            return _miss()

        try:
            if type(result) is not WorkflowFixedTestDispatchObservation:
                return _miss()
            expected_token = dispatch_token(owner_id, workflow_id, step_key, generation)
            expected_command = remote_test_command_id(expected_token)
            digest_value(result.context_digest)
            if ((result.owner_id, result.workspace_id, result.workflow_id, result.step_key, result.generation)
                    != (owner_id, workspace_id, workflow_id, step_key, generation)
                    or type(result.generation) is not int or result.dispatch_token != expected_token
                    or result.command_id != expected_command
                    or result.create_allowed is not False or result.occupancy_retained is not True):
                return _miss()
            if (result.lookup_state == "unknown" and result.reason_code == _MISSING
                    and result.binding is None and result.command_status is None
                    and result.outbox_state is None):
                return _miss(
                    reason=result.reason_code,
                    owner_id=owner_id,
                    workspace_id=workspace_id,
                    workflow_id=workflow_id,
                    step_key=step_key,
                    generation=generation,
                    dispatch_token_value=expected_token,
                    context_digest=result.context_digest,
                    command_id=expected_command,
                )
            binding = result.binding
            if (result.lookup_state != "present" or result.reason_code is not None
                    or type(result.command_status) is not str or result.command_status not in _COMMAND_STATES
                    or result.outbox_state not in {"pending", "leased", "sent"}
                    or type(binding) is not ExecutionBinding
                    or binding.kind != "external" or binding.run_id is not None
                    or binding.owner_id != owner_id or binding.workspace_id != workspace_id
                    or binding.token != expected_token
                    or binding.execution_id != expected_command):
                return _miss()
            binding.__post_init__()
            if result.command_status in {"unknown", "expired"}:
                return _miss(
                    reason=_COMMAND_UNKNOWN, owner_id=owner_id, workspace_id=workspace_id,
                    workflow_id=workflow_id, step_key=step_key, generation=generation,
                    dispatch_token_value=expected_token, context_digest=result.context_digest,
                    command_id=expected_command,
                )
            observation = ExecutionObservation(
                binding,
                "unknown",
                reason_code=_RUNTIME_UNKNOWN,
                evidence_source="unknown",
            )
            return FixedTestDispatchRecoveryObservation(
                owner_id, workspace_id, workflow_id, step_key, generation,
                expected_token, result.context_digest, expected_command,
                "present", "unknown", "unknown",
                _RUNTIME_UNKNOWN, binding, observation, False,
                False, False, False, False, True,
            )
        except (WorkflowValidationError, TypeError, ValueError, AttributeError):
            return _miss()


def recover_fixed_test_dispatch_in_writer(
    connection: sqlite3.Connection,
    *,
    repository: WorkflowRepository,
    owner_id: str,
    workspace_id: str,
    workflow_id: str,
    step_key: str,
    generation: int,
    registration: RegisteredDagFixedTest,
    command_public_key: bytes,
) -> FixedTestDispatchRecoveryObservation:
    """Functional façade for same-writer schema-2 manual-only recovery."""

    return FixedTestDispatchRecoveryService(repository).recover_in_writer(
        connection,
        owner_id=owner_id,
        workspace_id=workspace_id,
        workflow_id=workflow_id,
        step_key=step_key,
        generation=generation,
        registration=registration,
        command_public_key=command_public_key,
    )


__all__ = [
    "FixedTestDispatchRecoveryObservation",
    "FixedTestDispatchRecoveryService",
    "WorkflowFixedTestDispatchRecoveryError",
    "recover_fixed_test_dispatch_in_writer",
]
