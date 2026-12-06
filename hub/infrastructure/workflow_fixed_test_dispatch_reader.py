"""Read-only same-writer recovery lookup for schema-2 fixed-test Commands.

The admission writer owns the Workflow transaction.  This module observes a
Command that may already have been created for that exact admission, without
opening a second connection or creating a new side effect.  A missing Command
is deliberately represented as unknown and occupied; it is never permission
to enqueue a replacement.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fleet_core.capability import CapabilityError, TargetBinding
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.platform_command import args_hash, verify_command
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION, remote_test_command_id
from fleet_core.workflow.contract import (
    parse_contract,
    parse_resolved,
    rebind_contract,
    reference_values,
)
from fleet_core.workflow.contract_types import (
    CatalogRef,
    CodeRevisionReference,
    NamedReference,
)
from fleet_core.workflow.dag import IsolatedWriterIsolation, parse_dag_definition
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    parse_dag_fixed_test_request,
)
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_execution import ExecutionBinding
from hub.infrastructure.workflow_fixed_test_receipt import _command_row
from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema


class WorkflowFixedTestDispatchReaderError(WorkflowPersistenceError):
    """The original schema-2 dispatch lookup is unavailable or inconsistent."""


@dataclass(frozen=True, slots=True)
class WorkflowFixedTestDispatchObservation:
    """Immutable lookup facts; no field authorizes creation, execution or release."""

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    context_digest: str
    command_id: str
    lookup_state: Literal["present", "unknown"]
    reason_code: str | None
    binding: ExecutionBinding | None
    command_status: str | None
    outbox_state: str | None
    create_allowed: Literal[False] = False
    occupancy_retained: Literal[True] = True


def _fail(code: str = "dag_fixed_test_dispatch_reader_unavailable") -> None:
    raise WorkflowFixedTestDispatchReaderError(code)


class _SchemaReads:
    """Use cursor-local factories for the existing schema inspector."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.cursors: list[sqlite3.Cursor] = []

    def execute(self, sql: str, parameters=()):
        normalized = sql.lstrip().upper()
        if not normalized.startswith(("SELECT ", "PRAGMA ")) or (
                normalized.startswith("PRAGMA ") and "=" in sql):
            _fail()
        cursor = self.connection.cursor()
        cursor.row_factory = sqlite3.Row
        self.cursors.append(cursor)
        return cursor.execute(sql, parameters)

    def close(self):
        for cursor in reversed(self.cursors):
            cursor.close()


def _guard(connection: sqlite3.Connection, repository: WorkflowRepository) -> None:
    if type(connection) is not sqlite3.Connection or not connection.in_transaction:
        _fail("dag_fixed_test_dispatch_transaction_invalid")
    if type(repository) is not WorkflowRepository:
        _fail("dag_fixed_test_dispatch_repository_invalid")
    cursor = connection.cursor()
    try:
        cursor.row_factory = None
        databases = cursor.execute("PRAGMA database_list").fetchall()
        main = [row[2] for row in databases if row[1] == "main"]
        foreign_keys = cursor.execute("PRAGMA foreign_keys").fetchone()
        query_only = cursor.execute("PRAGMA query_only").fetchone()
    finally:
        cursor.close()
    if (len(main) != 1 or not main[0]
            or repository.db_path != Path(main[0]).resolve()
            or {row[1] for row in databases} - {"main"}
            or foreign_keys is None or tuple(foreign_keys) != (1,)
            or query_only is None or tuple(query_only) != (0,)):
        _fail("dag_fixed_test_dispatch_transaction_invalid")


def _rows(connection: sqlite3.Connection, sql: str, parameters: tuple[object, ...] = ()):
    cursor = connection.cursor()
    try:
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters).fetchmany(2)
    finally:
        cursor.close()


def _one(connection: sqlite3.Connection, sql: str, parameters: tuple[object, ...] = ()):
    rows = _rows(connection, sql + " LIMIT 2", parameters)
    if len(rows) != 1:
        _fail("dag_fixed_test_dispatch_association_conflict")
    return rows[0]


def _bounded_text(column: str, maximum: int = 128, *, nullable: bool = False) -> str:
    if nullable:
        return (f'CASE WHEN "{column}" IS NULL THEN NULL '
                f'WHEN typeof("{column}")=\'text\' AND length(CAST("{column}" AS BLOB)) '
                f'BETWEEN 1 AND {maximum} THEN CAST("{column}" AS BLOB) ELSE X\'FF\' END AS "{column}"')
    return (f'CASE WHEN typeof("{column}")=\'text\' AND length(CAST("{column}" AS BLOB)) '
            f'BETWEEN 1 AND {maximum} THEN CAST("{column}" AS BLOB) ELSE NULL END AS "{column}"')


def _decode(raw: object, code: str = "dag_fixed_test_dispatch_command_conflict") -> str:
    if type(raw) is not bytes:
        _fail(code)
    try:
        return raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkflowFixedTestDispatchReaderError(code) from exc


def _strict_json(raw: str, code: str) -> dict[str, object]:
    def pairs(items):
        result: dict[str, object] = {}
        for key, value in items:
            if key in result:
                _fail(code)
            result[key] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _value: _fail(code))
    except WorkflowFixedTestDispatchReaderError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise WorkflowFixedTestDispatchReaderError(code) from exc
    if type(value) is not dict:
        _fail(code)
    try:
        if json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) != raw:
            _fail(code)
    except (TypeError, ValueError, UnicodeError, WorkflowValidationError) as exc:
        raise WorkflowFixedTestDispatchReaderError(code) from exc
    return value


def _read_context(
    connection: sqlite3.Connection, *, repository: WorkflowRepository, owner_id: str,
    workspace_id: str, workflow_id: str, step_key: str, generation: int,
    registration: RegisteredDagFixedTest,
):
    try:
        records = read_contexts_in_writer(
            connection, repository=repository, owner_id=owner_id,
            workflow_id=workflow_id, step_key=step_key, generation=generation,
            limit=2,
        )
    except (WorkflowPersistenceError, WorkflowValidationError, sqlite3.Error, TypeError, ValueError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_context_conflict") from exc
    if len(records) != 1:
        _fail("dag_fixed_test_dispatch_context_missing")
    record = records[0]
    context = record.context
    try:
        parsed_registration = RegisteredDagFixedTest.parse(registration.canonical_bytes)
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_registration_conflict") from exc
    if parsed_registration != registration or (
            (context.owner_id, context.workspace_id, context.workflow_id,
             context.step_key, context.generation) !=
            (owner_id, workspace_id, workflow_id, step_key, generation)
            or context.registration_digest != registration.registration_digest
            or registration.owner_id != owner_id
            or registration.workspace_id != workspace_id
            or step_key not in registration.step_keys):
        _fail("dag_fixed_test_dispatch_registration_conflict")
    return record


def _validate_workflow_snapshot(
    connection: sqlite3.Connection, *, owner_id: str, workspace_id: str,
    workflow_id: str, step_key: str, generation: int, registration: RegisteredDagFixedTest,
    context, allow_dependencies=False,
) -> None:
    run = _one(connection,
        "SELECT " + _bounded_text("owner_id") + "," + _bounded_text("workspace_id") + ","
        + _bounded_text("workflow_id") + ","
        + "CASE WHEN typeof(definition_snapshot)='blob' AND length(definition_snapshot) BETWEEN 1 AND 65536 "
          "THEN definition_snapshot ELSE NULL END AS definition_snapshot,"
        + _bounded_text("definition_digest", 64) + "," + _bounded_text("execution_state")
        + ",CASE WHEN typeof(revision)='integer' THEN revision ELSE NULL END AS revision"
        + ",CASE WHEN typeof(workflow_definition_version)='integer' THEN workflow_definition_version ELSE NULL END AS workflow_definition_version"
        + " FROM main.workflow_runs WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
        (owner_id, workspace_id, workflow_id))
    if (_decode(run["owner_id"]), _decode(run["workspace_id"]), _decode(run["workflow_id"])) != (
            owner_id, workspace_id, workflow_id):
        _fail("dag_fixed_test_dispatch_scope_conflict")
    if type(run["definition_snapshot"]) is not bytes:
        _fail("dag_fixed_test_dispatch_registration_conflict")
    try:
        definition = parse_dag_definition(run["definition_snapshot"])
        definition_digest = hashlib.sha256(definition.snapshot).hexdigest()
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_registration_conflict") from exc
    if _decode(run["definition_digest"], "dag_fixed_test_dispatch_registration_conflict") != definition_digest or (
            definition_digest != registration.definition_digest
            or definition_digest != context.definition_digest
            or run["workflow_definition_version"] != 2
            or type(run["revision"]) is not int
            or not context.workflow_revision <= context.admission_revision <= run["revision"]
            or _decode(run["execution_state"]) not in {"queued", "running", "waiting_node", "waiting_external",
                "waiting_approval", "paused", "cancelling", "unknown"}):
        _fail("dag_fixed_test_dispatch_registration_conflict")
    declared = next((item for item in definition.steps if item.step_key == step_key), None)
    if (declared is None or declared.kind != "validation" or step_key not in registration.step_keys
            or type(declared.isolation) is not IsolatedWriterIsolation
            or generation != 1 or (declared.requires and not allow_dependencies) or context.producer_pins):
        _fail("dag_fixed_test_dispatch_registration_conflict")
    step = _one(connection,
        "SELECT " + _bounded_text("owner_id") + "," + _bounded_text("workspace_id") + ","
        + _bounded_text("workflow_id") + "," + _bounded_text("step_key") + ","
        + "CASE WHEN typeof(generation)='integer' THEN generation ELSE NULL END AS generation,"
        + "CASE WHEN typeof(resolved_snapshot)='blob' AND length(resolved_snapshot) BETWEEN 1 AND 65536 "
          "THEN resolved_snapshot ELSE NULL END AS resolved_snapshot,"
        + "CASE WHEN typeof(contract_snapshot)='blob' AND length(contract_snapshot) BETWEEN 1 AND 65536 "
          "THEN contract_snapshot ELSE NULL END AS contract_snapshot,"
        + _bounded_text("resolved_digest", 64) + "," + _bounded_text("target_key") + ","
        + _bounded_text("kind") + ",CASE WHEN typeof(position)='integer' THEN position ELSE NULL END AS position,"
        + _bounded_text("state") + " FROM main.workflow_steps "
          "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1",
        (owner_id, workspace_id, workflow_id, step_key, generation))
    if (_decode(step["owner_id"]), _decode(step["workspace_id"]), _decode(step["workflow_id"]),
            _decode(step["step_key"]), step["generation"]) != (owner_id, workspace_id, workflow_id, step_key, generation):
        _fail("dag_fixed_test_dispatch_scope_conflict")
    if type(step["resolved_snapshot"]) is not bytes:
        _fail("dag_fixed_test_dispatch_resolved_conflict")
    try:
        resolved = parse_resolved(step["resolved_snapshot"])
        contract = parse_contract(step["contract_snapshot"])
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_resolved_conflict") from exc
    if (resolved.digest != context.resolved_digest
            or _decode(step["resolved_digest"], "dag_fixed_test_dispatch_resolved_conflict") != context.resolved_digest
            or resolved.snapshot != step["resolved_snapshot"]
            or resolved.owner_id != owner_id or resolved.workspace_id != workspace_id
            or resolved.step_key != step_key
            or resolved.contract != contract
            or contract != rebind_contract(declared.contract, contract.input_refs)
            or _decode(step["kind"]) != declared.kind
            or step["position"] != definition.steps.index(declared)
            or _decode(step["target_key"]) != context.node_id
            or _decode(step["state"]) not in {"dispatching", "running", "waiting_external", "cancelling", "unknown"}
            or resolved.contract.retry_class != "manual_only"):
        _fail("dag_fixed_test_dispatch_resolved_conflict")
    try:
        adapter = json.loads(resolved.snapshot.decode("utf-8"))["adapter_ref"]
    except (UnicodeDecodeError, TypeError, ValueError, KeyError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_resolved_conflict") from exc
    if adapter != {"id": registration.adapter_ref.id, "revision": registration.adapter_ref.revision}:
        _fail("dag_fixed_test_dispatch_registration_conflict")
    if (len(contract.input_refs) != 1 or contract.context_refs
            or contract.budget.max_tokens != registration.reserve_tokens
            or contract.budget.max_model_requests != registration.reserve_requests
            or contract.policy_ref != registration.policy_ref
            or contract.input_refs != declared.contract.input_refs
            or registration.adapter_ref != CatalogRef("fixed-tests", 1)
            or registration.recipe_ref != CatalogRef("coding-delivery-tests", 1)
            or registration.isolation_mode != "isolated_writer"
            or registration.required_os != "linux"
            or registration.capability_refs != tuple(CatalogRef(item.id, item.revisions[0])
                for item in contract.capability_requirements if len(item.revisions) == 1)
            or len(registration.capability_refs) != len(contract.capability_requirements)
            or contract.validator_refs != registration.validator_refs
            or tuple(item.output_key for item in contract.output_specs) != registration.output_keys
            or tuple((item.output_key, item.kind, item.required, item.max_bytes)
                for item in contract.output_specs) != (
                    ("test_report", "artifact", True, 8192),
                    ("junit", "artifact", True, 32768))):
        _fail("dag_fixed_test_dispatch_registration_conflict")
    source, = contract.input_refs
    if (source.ref_key != registration.source_alias
            or type(source.reference) is not CodeRevisionReference
            or source.reference != context.source_input.reference):
        _fail("dag_fixed_test_dispatch_input_conflict")
    expected_subject = hashlib.sha256(json.dumps(
        {"schema_version": 1, "kind": "dag-fixed-test-external-source",
         "source": reference_values((NamedReference(source.ref_key, source.reference),))[0]},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if context.source_subject_digest != expected_subject:
        _fail("dag_fixed_test_dispatch_input_conflict")


def _read_dispatch(
    connection: sqlite3.Connection, *, owner_id: str, workspace_id: str,
    workflow_id: str, step_key: str, generation: int, context,
):
    row = _one(connection,
        "SELECT " + ",".join(_bounded_text(name, 64 if name in {"token", "payload_hash"} else 128)
                                for name in ("owner_id", "workspace_id", "workflow_id", "step_key", "token", "payload_hash", "target_key", "stage"))
        + "," + _bounded_text("binding_kind", 32, nullable=True)
        + "," + _bounded_text("binding_id", 128, nullable=True)
        + "," + _bounded_text("binding_run_id", 128, nullable=True)
        + " FROM main.workflow_dispatches WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        (owner_id, workspace_id, workflow_id, step_key, generation))
    values = tuple(_decode(row[name]) for name in ("owner_id", "workspace_id", "workflow_id", "step_key", "token", "payload_hash", "target_key"))
    if values != (owner_id, workspace_id, workflow_id, step_key, context.dispatch_token,
                  context.resolved_digest, context.node_id):
        _fail("dag_fixed_test_dispatch_conflict")
    stage = _decode(row["stage"])
    binding = tuple(_decode(row[name]) if row[name] is not None else None
        for name in ("binding_kind", "binding_id", "binding_run_id"))
    if stage == "bound":
        if binding != ("external", remote_test_command_id(context.dispatch_token), None):
            _fail("dag_fixed_test_dispatch_binding_conflict")
    elif stage not in {"intent", "sending", "unknown"} or binding != (None, None, None):
        _fail("dag_fixed_test_dispatch_conflict")
    return row


def _read_outbox(connection: sqlite3.Connection, *, command_id: str, owner_id: str, target_node: str):
    row = _one(connection,
        "SELECT " + _bounded_text("event_type", 64) + ","
        + "CASE WHEN typeof(payload)='text' AND length(CAST(payload AS BLOB)) BETWEEN 1 AND 1024 "
          "THEN CAST(payload AS BLOB) ELSE NULL END AS payload,"
        + _bounded_text("state", 32)
        + " FROM main.platform_command_outbox WHERE command_id=?",
        (command_id,))
    if type(row["payload"]) is not bytes:
        _fail("dag_fixed_test_dispatch_outbox_conflict")
    event_type = _decode(row["event_type"], "dag_fixed_test_dispatch_outbox_conflict")
    state = _decode(row["state"], "dag_fixed_test_dispatch_outbox_conflict")
    if event_type != "command_queued" or state not in {"pending", "leased", "sent"}:
        _fail("dag_fixed_test_dispatch_outbox_conflict")
    payload = _strict_json(_decode(row["payload"], "dag_fixed_test_dispatch_outbox_conflict"),
                           "dag_fixed_test_dispatch_outbox_conflict")
    if payload != {"command_id": command_id, "owner_id": owner_id, "target_node": target_node}:
        _fail("dag_fixed_test_dispatch_outbox_conflict")
    return state


def _read_command(connection: sqlite3.Connection, *, command_id: str, context, public_key: bytes):
    if type(public_key) is not bytes or len(public_key) != 32:
        _fail("dag_fixed_test_dispatch_command_key_invalid")
    command = _command_row(connection, command_id)
    identity = _one(connection,
        "SELECT " + _bounded_text("idempotency_key", 64)
        + " FROM main.platform_commands WHERE command_id=?", (command_id,))
    if (_decode(identity["idempotency_key"]) != context.dispatch_token
            or command["status"] not in {"queued", "leased", "accepted", "running",
                "succeeded", "failed", "unknown", "expired"}):
        _fail("dag_fixed_test_dispatch_command_conflict")
    expected = DagFixedTestRequest.from_context(context)
    if (command["command_id"], command["owner_id"], command["target_node"], command["resource_id"],
            command["action"], command["retry_class"], command["run_id"], command["grant_id"]) != (
                expected.command_id, context.owner_id, context.node_id, context.workspace_id,
                REMOTE_TEST_ACTION, "manual_only", None, None):
        _fail("dag_fixed_test_dispatch_command_conflict")
    if (type(command["expires_at"]) not in (int, float)
            or not math.isfinite(command["expires_at"])
            or command["expires_at"] <= 0
            or args_hash(command["arguments"]) != command["args_hash"]
            or not verify_command(command, public_key)):
        _fail("dag_fixed_test_dispatch_command_conflict")
    arguments = command["arguments"]
    expected_arguments = expected.payload()
    capability_raw = arguments.get(CAPABILITY_ARGUMENT)
    if (set(arguments) != set(expected_arguments) | {CAPABILITY_ARGUMENT}
            or any(arguments.get(key) != value for key, value in expected_arguments.items())):
        _fail("dag_fixed_test_dispatch_command_conflict")
    try:
        payload = dict(arguments)
        payload.pop(CAPABILITY_ARGUMENT)
        if parse_dag_fixed_test_request(canonical_json(payload)) != expected:
            _fail("dag_fixed_test_dispatch_command_conflict")
        capability = CapabilityExecutionContext.from_command(command)
    except (CapabilityError, WorkflowValidationError, TypeError, ValueError, KeyError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_capability_conflict") from exc
    if (type(capability_raw) is not dict
            or capability.capability_id != "coding.test"
            or capability.adapter_id != "fixed-tests"
            or capability.binding.node_id != context.node_id
            or capability.binding.input_digest != context.dispatch_payload_hash
            or hashlib.sha256(capability.binding.snapshot).hexdigest() != context.binding_digest):
        _fail("dag_fixed_test_dispatch_capability_conflict")
    persisted = _one(connection,
        "SELECT " + _bounded_text("node_id") + "," + _bounded_text("digest", 64)
        + ",CASE WHEN typeof(snapshot)='blob' AND length(snapshot) BETWEEN 1 AND 65536 "
          "THEN snapshot ELSE NULL END AS snapshot"
        + ",CASE WHEN typeof(admission_revision)='integer' THEN admission_revision ELSE NULL END AS admission_revision"
        + " FROM main.capability_step_bindings WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation))
    target = TargetBinding.from_snapshot(persisted["snapshot"])
    if (target != capability.binding or target.snapshot != persisted["snapshot"]
            or _decode(persisted["digest"]) != context.binding_digest
            or _decode(persisted["node_id"]) != context.node_id
            or persisted["admission_revision"] != context.admission_revision):
        _fail("dag_fixed_test_dispatch_capability_conflict")
    return command


def read_fixed_test_dispatch_in_writer(
    connection: sqlite3.Connection, *, repository: WorkflowRepository,
    owner_id: str, workspace_id: str, workflow_id: str, step_key: str,
    generation: int, registration: RegisteredDagFixedTest,
    command_public_key: bytes,
) -> WorkflowFixedTestDispatchObservation:
    """Observe one schema-2 Command from the caller's original writer.

    The only non-error miss is a missing Command/outbox pair.  It returns an
    occupied unknown observation so a future dispatch adapter can reconcile it
    without treating absence as permission to create a second side effect.
    """
    try:
        _guard(connection, repository)
        for value in (owner_id, workspace_id, workflow_id, step_key):
            validate_reference(value)
        if type(generation) is not int or type(generation) is bool or not 1 <= generation <= 9007199254740991:
            _fail("dag_fixed_test_dispatch_scope_invalid")
        if type(registration) is not RegisteredDagFixedTest:
            _fail("dag_fixed_test_dispatch_registration_conflict")
        if type(command_public_key) is not bytes or len(command_public_key) != 32:
            _fail("dag_fixed_test_dispatch_command_key_invalid")
        # Preserve arbitrary caller row factories. The schema wrapper retains
        # the original connection for reader24's transaction/namespace guard.
        schema_reads = _SchemaReads(connection)
        try:
            metadata = inspect_schema(schema_reads)
        finally:
            schema_reads.close()
        if metadata is None or metadata.get("minimum_reader_version") not in (21, 22, 23, 24):
            _fail("dag_fixed_test_dispatch_reader21_required")
        record = _read_context(
            connection, repository=repository, owner_id=owner_id,
            workspace_id=workspace_id, workflow_id=workflow_id,
            step_key=step_key, generation=generation, registration=registration)
        context = record.context
        _validate_workflow_snapshot(
            connection, owner_id=owner_id, workspace_id=workspace_id,
            workflow_id=workflow_id, step_key=step_key, generation=generation,
            registration=registration, context=context,
            allow_dependencies=metadata["minimum_reader_version"] == 24)
        if metadata["minimum_reader_version"] == 24:
            from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
            revision = _one(connection, "SELECT revision FROM main.workflow_runs WHERE owner_id=? "
                "AND workflow_id=?", (owner_id, workflow_id))["revision"]
            verify_sequential_history_in_writer(connection, repository=repository,
                owner_id=owner_id, workspace_id=workspace_id, workflow_id=workflow_id,
                expected_revision=revision, selected=(step_key, generation), allow_bound_selected=True)
        dispatch = _read_dispatch(
            connection, owner_id=owner_id, workspace_id=workspace_id,
            workflow_id=workflow_id, step_key=step_key, generation=generation,
            context=context)
        expected_command_id = remote_test_command_id(context.dispatch_token)
        if record.command_id != expected_command_id:
            _fail("dag_fixed_test_dispatch_command_conflict")
        command_exists = _rows(connection,
            "SELECT 1 FROM main.platform_commands WHERE command_id=? LIMIT 2", (expected_command_id,))
        if not command_exists:
            if _rows(connection, "SELECT 1 FROM main.platform_command_outbox WHERE command_id=? LIMIT 2",
                    (expected_command_id,)):
                _fail("dag_fixed_test_dispatch_outbox_conflict")
            return WorkflowFixedTestDispatchObservation(
                owner_id, workspace_id, workflow_id, step_key, generation,
                context.dispatch_token, context.context_digest, expected_command_id,
                "unknown", "workflow_fixed_test_command_unavailable", None, None, None,
            )
        if _decode(dispatch["stage"]) != "bound":
            _fail("dag_fixed_test_dispatch_conflict")
        command = _read_command(
            connection, command_id=expected_command_id, context=context,
            public_key=command_public_key)
        outbox_state = _read_outbox(
            connection, command_id=expected_command_id,
            owner_id=owner_id, target_node=context.node_id)
        binding = ExecutionBinding(
            owner_id, workspace_id, context.node_id, context.dispatch_token,
            context.resolved_digest, "external", expected_command_id, None)
        return WorkflowFixedTestDispatchObservation(
            owner_id, workspace_id, workflow_id, step_key, generation,
            context.dispatch_token, context.context_digest, expected_command_id,
            "present", None, binding, command["status"], outbox_state,
        )
    except WorkflowFixedTestDispatchReaderError:
        raise
    except (WorkflowSchemaError, WorkflowPersistenceError, WorkflowValidationError,
            CapabilityError, sqlite3.Error, TypeError, ValueError, KeyError,
            AttributeError, RecursionError) as exc:
        raise WorkflowFixedTestDispatchReaderError("dag_fixed_test_dispatch_reader_unavailable") from exc


__all__ = [
    "WorkflowFixedTestDispatchObservation",
    "WorkflowFixedTestDispatchReaderError",
    "read_fixed_test_dispatch_in_writer",
]
