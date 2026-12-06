"""Atomic schema-2 fixed-test admission and first Command dispatch.

The caller owns the original Workflow writer transaction.  This participant
uses one additional savepoint to make admission, signed Command/outbox
creation and dispatch binding all-or-nothing.  A queued Command is durable
intent only; the returned binding never authorizes runtime execution.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from fleet_core.capability import CapabilityError, TargetBinding
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.platform_command import PlatformCommand, args_hash, verify_command
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    parse_dag_fixed_test_request,
)
from fleet_core.workflow.dag_fixed_test_contract import DagAdmittedTestContext
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from hub.domain.artifact_receive import ArtifactReceiveError
from hub.domain.workflow_contract import parse_resolved
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.artifact_input_repository import (
    _command_set,
    _current_node_credential_exists,
    _node_enabled,
)
from hub.infrastructure.command_repository import CommandRepositoryError
from hub.infrastructure.workflow_fixed_test_dispatch_reader import (
    WorkflowFixedTestDispatchReaderError,
    read_fixed_test_dispatch_in_writer,
)
from hub.infrastructure.workflow_fixed_test_reader21 import (
    WorkflowFixedTestReader21Error,
    read_reader21_aggregate,
)
from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)


class WorkflowFixedTestDispatchWriterError(WorkflowPersistenceError):
    """Atomic schema-2 dispatch could not be established."""


@dataclass(frozen=True, slots=True)
class FixedTestDispatchResult:
    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    workflow_revision: int
    context: DagAdmittedTestContext
    command_id: str
    binding: ExecutionBinding
    dispatch_stage: Literal["bound"]
    command_status: Literal["queued"]
    outbox_state: Literal["pending"]
    execution_authorized: Literal[False] = False
    occupancy_retained: Literal[True] = True

    def __post_init__(self) -> None:
        if (any(type(value) is not str for value in (
                    self.owner_id, self.workspace_id, self.workflow_id, self.step_key, self.command_id))
                or type(self.generation) is not int or not 1 <= self.generation <= 9007199254740991
                or type(self.context) is not DagAdmittedTestContext
                or type(self.binding) is not ExecutionBinding
                or (self.owner_id, self.workspace_id, self.workflow_id, self.step_key, self.generation) != (
                    self.context.owner_id, self.context.workspace_id, self.context.workflow_id,
                    self.context.step_key, self.context.generation)
                or type(self.workflow_revision) is not int
                or self.workflow_revision != self.context.admission_revision + 1
                or self.command_id != self.binding.execution_id
                or self.command_id != DagFixedTestRequest.from_context(self.context).command_id
                or (self.binding.owner_id, self.binding.workspace_id, self.binding.target_key,
                    self.binding.token, self.binding.payload_hash, self.binding.kind, self.binding.run_id) != (
                    self.owner_id, self.workspace_id, self.context.node_id, self.context.dispatch_token,
                    self.context.dispatch_payload_hash, "external", None)
                or self.dispatch_stage != "bound" or self.command_status != "queued"
                or self.outbox_state != "pending" or self.execution_authorized is not False
                or self.occupancy_retained is not True):
            _fail("dag_fixed_test_dispatch_result_invalid")


def _fail(code: str) -> None:
    raise WorkflowFixedTestDispatchWriterError(code)


def _public_key(signing_key: bytes) -> bytes:
    if type(signing_key) is not bytes or len(signing_key) != 32:
        _fail("dag_fixed_test_dispatch_signing_key_invalid")
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        return Ed25519PrivateKey.from_private_bytes(signing_key).public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw)
    except (TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_signing_key_invalid") from exc


class WorkflowFixedTestDispatchWriter:
    """Default-off first-dispatch writer for the fixture-authorized leaf."""

    def __init__(self, admission, commands, *, signing_key: bytes, enabled: bool = False):
        from hub.infrastructure.command_repository import CommandRepository
        from hub.infrastructure.workflow_fixed_test_admission import (
            WorkflowFixedTestAdmission,
        )

        if type(admission) is not WorkflowFixedTestAdmission or type(commands) is not CommandRepository:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_configuration_invalid")
        if type(enabled) is not bool:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_configuration_invalid")
        self.admission = admission
        self.commands = commands
        self.repository: WorkflowRepository = admission.repository
        if commands.db_path.resolve() != self.repository.db_path.resolve():
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_configuration_invalid")
        self.signing_key = bytes(signing_key) if type(signing_key) is bytes else signing_key
        self.command_public_key = _public_key(signing_key)
        self.enabled = enabled

    def _guard_writer(self, connection: sqlite3.Connection) -> None:
        if type(connection) is not sqlite3.Connection:
            _fail("dag_fixed_test_dispatch_transaction_invalid")
        try:
            in_transaction = connection.in_transaction
        except sqlite3.Error as exc:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_transaction_invalid") from exc
        if not in_transaction:
            _fail("dag_fixed_test_dispatch_transaction_invalid")
        if connection.row_factory is not sqlite3.Row or connection.text_factory is not str:
            _fail("dag_fixed_test_dispatch_transaction_invalid")
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            databases = cursor.execute("PRAGMA database_list").fetchall()
            main = [row[2] for row in databases if row[1] == "main"]
            fk = cursor.execute("PRAGMA foreign_keys").fetchone()
            query_only = cursor.execute("PRAGMA query_only").fetchone()
        finally:
            cursor.close()
        if (len(main) != 1 or Path(main[0]).resolve() != self.repository.db_path.resolve()
                or {row[1] for row in databases} != {"main"}
                or fk != (1,) or query_only != (0,)):
            _fail("dag_fixed_test_dispatch_transaction_invalid")

    @staticmethod
    def _binding(connection: sqlite3.Connection, context: DagAdmittedTestContext) -> TargetBinding:
        row = connection.execute(
            "SELECT snapshot,digest,node_id,admission_revision FROM capability_step_bindings "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
            (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation),
        ).fetchone()
        if row is None:
            _fail("dag_fixed_test_dispatch_capability_conflict")
        try:
            binding = TargetBinding.from_snapshot(bytes(row[0]))
        except (CapabilityError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_capability_conflict") from exc
        if (binding.node_id != context.node_id
                or hashlib.sha256(binding.snapshot).hexdigest() != context.binding_digest
                or row[1] != context.binding_digest or row[2] != context.node_id
                or row[3] != context.admission_revision):
            _fail("dag_fixed_test_dispatch_capability_conflict")
        return binding

    def _authority_guard(self, connection, command: dict, now: float, prepared: bool, *, context, request,
                         binding: TargetBinding, claim: CoordinatorClaim, original_connection,
                         expected_expiry: float, admission_revision: int) -> None:
        if connection is not original_connection:
            _fail("dag_fixed_test_dispatch_transaction_invalid")
        self._guard_writer(connection)
        if (type(command) is not dict or command.get("owner_id") != context.owner_id
                or command.get("target_node") != context.node_id or command.get("resource_id") != context.workspace_id
                or command.get("action") != REMOTE_TEST_ACTION or command.get("retry_class") != "manual_only"
                or command.get("run_id") is not None or command.get("grant_id") is not None
                or command.get("command_id") != request.command_id
                or type(command.get("expires_at")) not in (int, float)
                or not math.isfinite(command["expires_at"])
                or command["expires_at"] != expected_expiry or command["expires_at"] <= now
                or admission_revision != context.admission_revision):
            _fail("dag_fixed_test_dispatch_command_conflict")
        if (claim.owner_id, claim.workspace_id, claim.workflow_id) != (
                context.owner_id, context.workspace_id, context.workflow_id):
            _fail("dag_fixed_test_dispatch_scope_conflict")
        workflow = self.repository._fenced(connection, claim, now, admission_revision,
            workflow_schema_version=2)
        self.repository._creation_open(connection, workflow, workflow_schema_version=2)
        self.admission.validate_qualification_in_writer(connection, now=now)
        current_records = read_contexts_in_writer(connection, repository=self.repository,
            owner_id=context.owner_id, workflow_id=context.workflow_id,
            step_key=context.step_key, generation=context.generation, limit=2)
        if (len(current_records) != 1 or current_records[0].context != context
                or current_records[0].qualification != self.admission.qualification
                or not current_records[0].qualification.qualified_at <= now < current_records[0].qualification.valid_until):
            _fail("dag_fixed_test_dispatch_context_conflict")
        current_aggregate = read_reader21_aggregate(connection, repository=self.repository,
            owner_id=context.owner_id, workspace_id=context.workspace_id, workflow_id=context.workflow_id,
            registration=self.admission.registration, node_inputs=self.admission.node_inputs)
        if (current_aggregate.workflow_revision != admission_revision
                or current_aggregate.footprint_keys != ((context.step_key, context.generation),)
                or current_aggregate.dispatch_stages != ((context.step_key, context.generation, "intent"),)
                or self._binding(connection, context) != binding):
            _fail("dag_fixed_test_dispatch_context_conflict")
        self._validate_source_authority(connection, context, current_records[0].qualification, now)
        active = connection.execute(
            "SELECT state,active_deadline,wait_deadline FROM main.workflow_steps WHERE owner_id=? "
            "AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1",
            (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation),
        ).fetchone()
        if (active is None or active[0] != "dispatching" or active[2] is not None
                or type(active[1]) not in (int, float) or not math.isfinite(active[1])
                or expected_expiry != min(active[1], current_records[0].qualification.valid_until)):
            _fail("dag_fixed_test_dispatch_expiry_conflict")
        if not prepared:
            if (CAPABILITY_ARGUMENT in command.get("arguments", {})
                    or command.get("arguments") != request.payload()
                    or command.get("signature") is not None
                    or command.get("args_hash") != args_hash(request.payload())):
                _fail("dag_fixed_test_dispatch_capability_conflict")
            return
        arguments = command.get("arguments")
        if type(arguments) is not dict or CAPABILITY_ARGUMENT not in arguments:
            _fail("dag_fixed_test_dispatch_capability_conflict")
        payload = dict(arguments)
        capability_raw = payload.pop(CAPABILITY_ARGUMENT, None)
        try:
            if parse_dag_fixed_test_request(canonical_json(payload)) != request:
                _fail("dag_fixed_test_dispatch_command_conflict")
            capability = CapabilityExecutionContext.from_command(command)
        except (CapabilityError, WorkflowValidationError, TypeError, ValueError, KeyError) as exc:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_capability_conflict") from exc
        if (capability_raw is None or capability.capability_id != "coding.test"
                or capability.adapter_id != "fixed-tests" or capability.binding != binding
                or capability.binding.node_id != context.node_id
                or capability.binding.input_digest != context.dispatch_payload_hash
                or hashlib.sha256(capability.binding.snapshot).hexdigest() != context.binding_digest
                or args_hash(arguments) != command.get("args_hash")
                or not verify_command(command, self.command_public_key)):
            _fail("dag_fixed_test_dispatch_capability_conflict")

    def _validate_source_authority(self, connection, context: DagAdmittedTestContext, qualification, now: float) -> None:
        """Repeat original receive authorization against the same writer snapshot."""
        if (not qualification.qualified_at <= now < qualification.valid_until
                or qualification != self.admission.qualification
                or not _node_enabled(connection, context.owner_id, context.workspace_id, context.node_id)
                or not _current_node_credential_exists(connection, context.owner_id, context.node_id)):
            _fail("input_receipt_required")
        row = connection.execute(
            "SELECT resolved_snapshot FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? "
            "AND workflow_id=? AND step_key=? AND generation=? AND is_current=1",
            (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation),
        ).fetchone()
        if row is None or type(row[0]) is not bytes:
            _fail("dag_fixed_test_dispatch_source_conflict")
        try:
            resolved = parse_resolved(row[0])
            aliases = {item[0]: (item[1], item[2]) for item in self.admission.node_inputs.aliases}
            commands = _command_set(connection, owner=context.owner_id, workflow=context.workflow_id,
                generation=context.generation, resolved=resolved, target=context.node_id,
                public_key=self.repository.artifact_input_public_key, aliases=aliases)
            if len(commands) != 1 or commands[0]["status"] != "succeeded":
                _fail("input_receipt_required")
            from fleet_core.workflow.dag_fixed_test_contract import (
                DagFixedTestReceiveReceipt,
            )
            receipt = DagFixedTestReceiveReceipt.parse(commands[0]["result"])
        except ArtifactReceiveError as exc:
            raise WorkflowFixedTestDispatchWriterError("input_receipt_required") from exc
        except (WorkflowValidationError, TypeError, ValueError, KeyError, AttributeError) as exc:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_source_conflict") from exc
        if receipt != context.source_input.receive_receipt:
            _fail("dag_fixed_test_dispatch_source_conflict")

    def dispatch_in_writer(self, connection: sqlite3.Connection, claim: CoordinatorClaim, *, step_key: str,
                           generation: int, expected_revision: int, now: float) -> FixedTestDispatchResult:
        if self.enabled is not True:
            raise WorkflowFixedTestDispatchWriterError("dag_fixed_test_dispatch_disabled")
        if type(claim) is not CoordinatorClaim:
            raise WorkflowFixedTestDispatchWriterError("invalid_claim")
        self._guard_writer(connection)
        try:
            validate_reference(step_key)
            if (type(generation) is not int or not 1 <= generation <= 9007199254740991
                    or type(expected_revision) is not int or not 1 <= expected_revision < 9007199254740990
                    or type(now) not in (int, float) or not math.isfinite(now) or now < 0):
                _fail("dag_fixed_test_dispatch_scope_invalid")
            connection.execute("SAVEPOINT fixed_test_atomic_dispatch")
            try:
                admitted = self.admission.admit(claim, step_key=step_key, generation=generation,
                    expected_revision=expected_revision, now=now, connection=connection)
                aggregate = read_reader21_aggregate(connection, repository=self.repository,
                    owner_id=claim.owner_id, workspace_id=claim.workspace_id, workflow_id=claim.workflow_id,
                    registration=self.admission.registration, node_inputs=self.admission.node_inputs)
                records = aggregate.context_records
                if len(records) != 1 or records[0].context != admitted.context:
                    _fail("dag_fixed_test_dispatch_context_conflict")
                context = admitted.context
                request = DagFixedTestRequest.from_context(context)
                binding = self._binding(connection, context)
                row = connection.execute(
                    "SELECT active_deadline FROM workflow_steps WHERE owner_id=? AND workspace_id=? "
                    "AND workflow_id=? AND step_key=? AND generation=? AND is_current=1",
                    (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation),
                ).fetchone()
                qualification_valid_until = records[0].qualification.valid_until
                expiry = min(float(row[0]), qualification_valid_until) if row is not None and row[0] is not None else 0.0
                if not math.isfinite(expiry) or expiry <= now:
                    _fail("dag_fixed_test_dispatch_expiry_conflict")
                pending = PlatformCommand.create(command_id=request.command_id, owner_id=context.owner_id,
                    target_node=context.node_id, resource_id=context.workspace_id, action=REMOTE_TEST_ACTION,
                    retry_class="manual_only", expires_at=expiry, arguments=request.payload())

                def prepare(_connection, command):
                    capability = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
                    arguments = {**command.arguments, CAPABILITY_ARGUMENT: json.loads(capability.snapshot)}
                    return replace(command, arguments=arguments, args_digest=args_hash(arguments),
                        signature=None).signed(self.signing_key)

                def guard(conn, command, clock, prepared):
                    self._authority_guard(conn, command, clock, prepared, context=context,
                        request=request, binding=binding, claim=claim, original_connection=connection,
                        expected_expiry=expiry, admission_revision=context.admission_revision)

                self.commands.enqueue(pending, idempotency_key=context.dispatch_token, require_signature=True,
                    prepare=prepare, fixed_test_authority_guard=guard, connection=connection)
                changed = connection.execute(
                    "UPDATE workflow_dispatches SET stage='bound',binding_kind='external',binding_id=?,"
                    "binding_run_id=NULL,updated_at=? WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
                    "AND step_key=? AND generation=? AND token=? AND payload_hash=? AND target_key=? "
                    "AND stage='intent' AND binding_kind IS NULL AND binding_id IS NULL AND binding_run_id IS NULL",
                    (request.command_id, now, context.owner_id, context.workspace_id, context.workflow_id,
                     context.step_key, context.generation, context.dispatch_token,
                     context.dispatch_payload_hash, context.node_id),
                )
                if changed.rowcount != 1:
                    _fail("dag_fixed_test_dispatch_conflict")
                from hub.infrastructure.workflow_dag_preparation_repository import (
                    WorkflowDagPreparationRepository,
                )
                WorkflowDagPreparationRepository(self.repository)._touch(connection, claim, now)
                self.repository._event(connection, claim.owner_id, claim.workflow_id, "step.bound", {
                    "step_key": context.step_key, "generation": context.generation,
                    "binding_kind": "external", "binding_id": request.command_id,
                }, now, state_changes=((context.step_key, context.generation, "dispatching"),))
                self.repository._refresh_owner_queue(connection, claim.owner_id)
                observed = read_fixed_test_dispatch_in_writer(connection, repository=self.repository,
                    owner_id=context.owner_id, workspace_id=context.workspace_id,
                    workflow_id=context.workflow_id, step_key=context.step_key, generation=context.generation,
                    registration=self.admission.registration, command_public_key=self.command_public_key)
                if observed.binding is None or observed.command_status != "queued" or observed.outbox_state != "pending":
                    _fail("dag_fixed_test_dispatch_postcheck_conflict")
                final = connection.execute(
                    "SELECT s.state,s.active_deadline,s.wait_deadline,w.revision "
                    "FROM main.workflow_steps s JOIN main.workflow_runs w "
                    "USING(owner_id,workspace_id,workflow_id) WHERE s.owner_id=? AND s.workspace_id=? "
                    "AND s.workflow_id=? AND s.step_key=? AND s.generation=? AND s.is_current=1",
                    (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation),
                ).fetchone()
                if (final is None or tuple(final) != (
                        "dispatching", row[0], None, context.admission_revision + 1)):
                    _fail("dag_fixed_test_dispatch_postcheck_conflict")
                result = FixedTestDispatchResult(context.owner_id, context.workspace_id, context.workflow_id,
                    context.step_key, context.generation, final[3], context,
                    request.command_id, observed.binding, "bound", "queued", "pending")
                connection.execute("RELEASE fixed_test_atomic_dispatch")
                return result
            except BaseException:
                connection.execute("ROLLBACK TO fixed_test_atomic_dispatch")
                connection.execute("RELEASE fixed_test_atomic_dispatch")
                raise
        except WorkflowFixedTestDispatchWriterError:
            raise
        except (WorkflowRepositoryError, WorkflowPersistenceError, WorkflowValidationError,
                WorkflowFixedTestReader21Error, WorkflowFixedTestDispatchReaderError,
                sqlite3.Error, CapabilityError, CommandRepositoryError, ArtifactReceiveError,
                TypeError, ValueError, KeyError, AttributeError) as exc:
            raise WorkflowFixedTestDispatchWriterError(getattr(exc, "code", "dag_fixed_test_dispatch_failed")) from exc


__all__ = ["FixedTestDispatchResult", "WorkflowFixedTestDispatchWriter", "WorkflowFixedTestDispatchWriterError"]
