"""Read-only capability revalidation for durable schema-2 fixed-test Commands.

All authorities are reread in the original writer.  This guard never creates
Run/Command/outbox rows, occupancy, receipts, or execution/settlement facts.
"""
from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping

from fleet_core.artifact_receive import ArtifactReceiveError, RegisteredNodeInputs
from fleet_core.capability import (
    SelectionRequirements,
    TargetBinding,
    decode,
    timestamp,
)
from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import canonical_command_bytes, verify_command
from fleet_core.workflow.contract import parse_resolved
from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.dag import parse_dag_definition
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from hub.domain.capability import CapabilityStoreError
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_fixed_test_dispatch_reader import (
    read_fixed_test_dispatch_in_writer,
)
from hub.infrastructure.workflow_fixed_test_execution_reader import _Reads, _receive
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    WorkflowFixedTestQualificationRepository,
)
from hub.infrastructure.workflow_fixed_test_receipt import (
    _command_row,
    is_schema2_fixed_test,
)
from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer


def _fail(code: str = "capability_changed") -> None:
    raise CapabilityStoreError(code)


def _one(connection, sql, parameters):
    rows = connection.execute(sql + " LIMIT 2", parameters).fetchall()
    if len(rows) != 1:
        _fail()
    return rows[0]


def _registration(connection, context):
    row = _one(connection,
        "SELECT CASE WHEN typeof(registration_snapshot)='blob' AND length(registration_snapshot) "
        "BETWEEN 1 AND 32768 THEN registration_snapshot ELSE NULL END AS registration_snapshot,"
        "CASE WHEN typeof(expected_issuer)='text' AND length(CAST(expected_issuer AS BLOB)) "
        "BETWEEN 1 AND 128 THEN expected_issuer ELSE NULL END AS expected_issuer "
        "FROM main.platform_fixed_test_sandbox_registrations "
        "WHERE owner_id=? AND workspace_id=? AND registration_digest=? AND lifecycle='active'",
        (context.owner_id, context.workspace_id, context.registration_digest))
    registration = RegisteredDagFixedTest.parse(row["registration_snapshot"])
    if registration.registration_digest != context.registration_digest:
        _fail()
    return registration, row["expected_issuer"]


def _current_qualification(connection, workflows, registration, issuer, context, now):
    latest = connection.execute(
        "SELECT CASE WHEN typeof(credential_fingerprint)='text' "
        "AND length(CAST(credential_fingerprint AS BLOB))=64 THEN credential_fingerprint ELSE NULL END "
        "FROM main.platform_fixed_test_qualification_observations "
        "WHERE owner_id=? AND workspace_id=? AND registration_id=? "
        "ORDER BY observation_sequence DESC LIMIT 1",
        (context.owner_id, context.workspace_id, registration.registration_id)).fetchone()
    if latest is None:
        _fail()
    retained = WorkflowFixedTestQualificationRepository(workflows).read_current_in_writer(
        connection, registration=registration, expected_issuer=issuer,
        owner_id=context.owner_id, workspace_id=context.workspace_id, node_id=context.node_id,
        node_boot_id=context.node_boot_id, credential_fingerprint=latest[0],
        source_alias=registration.source_alias, now=now)
    if (retained.qualification_policy.canonical_bytes != context.qualification_snapshot
            or retained.observation is None
            or retained.observation.qualification_snapshot != context.qualification_snapshot):
        _fail()
    return retained.qualification_policy


def _pin(connection, context):
    from .capability_dispatch import PinnedCapabilityDispatch

    key = (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation)
    row = _one(connection,
        "SELECT b.owner_id,b.workspace_id,b.workflow_id,b.step_key,b.generation,b.node_id,b.digest,"
        "CASE WHEN typeof(b.snapshot)='blob' AND length(b.snapshot) BETWEEN 1 AND 65536 "
        "THEN b.snapshot ELSE NULL END AS snapshot,"
        "CASE WHEN typeof(b.requirements_snapshot)='blob' AND length(b.requirements_snapshot) BETWEEN 1 AND 65536 "
        "THEN b.requirements_snapshot ELSE NULL END AS requirements_snapshot,"
        "b.memory_bytes,b.disk_bytes,b.admission_revision,"
        "CASE WHEN typeof(s.resolved_snapshot)='blob' AND length(s.resolved_snapshot) BETWEEN 1 AND 65536 "
        "THEN s.resolved_snapshot ELSE NULL END AS resolved_snapshot,"
        "s.active_deadline,s.wait_deadline,s.state AS step_state,s.is_current,s.target_key,"
        "CASE WHEN typeof(w.definition_snapshot)='blob' AND length(w.definition_snapshot) BETWEEN 1 AND 65536 "
        "THEN w.definition_snapshot ELSE NULL END AS definition_snapshot,"
        "w.definition_digest,w.execution_state,w.cancel_requested,w.pause_requested "
        "FROM main.capability_step_bindings b "
        "JOIN main.workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) "
        "JOIN main.workflow_runs w USING(owner_id,workspace_id,workflow_id) "
        "WHERE b.owner_id=? AND b.workspace_id=? AND b.workflow_id=? AND b.step_key=? AND b.generation=?", key)
    binding = TargetBinding.from_snapshot(row["snapshot"])
    requirements = SelectionRequirements.from_snapshot(row["requirements_snapshot"])
    resolved = parse_resolved(row["resolved_snapshot"])
    definition = parse_dag_definition(row["definition_snapshot"])
    if (binding.snapshot != row["snapshot"] or requirements.snapshot != row["requirements_snapshot"]
            or hashlib.sha256(binding.snapshot).hexdigest() != context.binding_digest
            or row["digest"] != context.binding_digest
            or hashlib.sha256(requirements.snapshot).hexdigest() != binding.requirements_digest
            or hashlib.sha256(definition.snapshot).hexdigest() != context.definition_digest
            or definition.snapshot != row["definition_snapshot"]
            or row["definition_digest"] != context.definition_digest
            or row["node_id"] != context.node_id or row["admission_revision"] != context.admission_revision
            or binding.input_digest != context.resolved_digest or binding.node_id != context.node_id
            or resolved.digest != context.resolved_digest or resolved.snapshot != row["resolved_snapshot"]
            or (requirements.owner_id, requirements.workspace_id, requirements.template,
                requirements.adapter_id, requirements.input_digest, requirements.operating_systems,
                requirements.capabilities, requirements.max_active_seconds) != (
                context.owner_id, context.workspace_id, CatalogRef(definition.template_id, definition.revision),
                "fixed-tests", context.resolved_digest, ("linux",), resolved.contract.capability_requirements,
                resolved.contract.budget.max_active_seconds)
            or (row["memory_bytes"], row["disk_bytes"], requirements.memory_bytes, requirements.disk_bytes) != (
                binding.memory_bytes, binding.disk_bytes, binding.memory_bytes, binding.disk_bytes)
            or tuple((ref.id, ref.revision) for ref in binding.capabilities) != (("coding.test", 1),)):
        _fail("capability_snapshot_corrupt")
    return PinnedCapabilityDispatch(row, binding, requirements, resolved), definition


def _active(connection, pinned, definition, context, now):
    row = pinned.record
    mode = _one(connection, "SELECT admission_mode FROM main.workflow_schema_meta WHERE singleton=?", (1,))
    if (mode[0] != "open" or row["pause_requested"] or row["execution_state"] == "paused"):
        _fail("capability_dispatch_blocked")
    if (row["is_current"] != 1 or row["cancel_requested"]
            or row["execution_state"] not in {"queued", "running", "waiting_node", "waiting_external", "waiting_approval"}
            or row["step_state"] not in {"dispatching", "running", "waiting_external"}
            or row["target_key"] != context.node_id or row["active_deadline"] is None
            or timestamp(row["active_deadline"]) <= now
            or (row["wait_deadline"] is not None and timestamp(row["wait_deadline"]) <= now)):
        _fail()
    key = (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation)
    where = " WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?"
    lease = _one(connection, "SELECT writer_ref_id,writer_ref_revision,dispatch_token,state "
        "FROM main.workflow_dag_writer_leases" + where, key)
    declared = next(step for step in definition.steps if step.step_key == context.step_key)
    if tuple(lease) != (declared.isolation.workspace_ref.id, declared.isolation.workspace_ref.revision,
                        context.dispatch_token, "held"):
        _fail()
    reservation = _one(connection, "SELECT target_key,state,release_evidence_digest "
        "FROM main.capability_reservations" + where, key)
    budget = _one(connection, "SELECT reserved_tokens,reserved_requests,settlement,charged_tokens,"
        "charged_requests,child_request_id FROM main.workflow_budget_reservations" + where, key)
    root = _one(connection, "SELECT max_tokens,max_requests,charged_tokens,charged_requests,settlement "
        "FROM main.workflow_dag_root_reservations WHERE owner_id=? AND workspace_id=? AND workflow_id=?", key[:3])
    if (tuple(reservation) != (context.node_id, "held", None)
            or tuple(budget) != (0, 0, "reserved", None, None, None)
            or tuple(root) != (definition.budget.max_tokens, definition.budget.max_model_requests, 0, 0, "reserved")):
        _fail()
    return timestamp(row["active_deadline"])


def _context(dispatch, connection, command, now):
    workflows = dispatch.repository.workflows
    if (dispatch.fixed_test_command_public_key is None or not is_schema2_fixed_test(command)
            or command.get("run_id") is not None):
        _fail("capability_unavailable")
    # Request fields are lookup keys only. The persisted Command determines the
    # context scope; caller-supplied registration/qualification is never used.
    stored = _command_row(connection, command["command_id"])
    if (not is_schema2_fixed_test(stored) or stored["run_id"] is not None
            or canonical_command_bytes(command) != canonical_command_bytes(stored)
            or command.get("signature") != stored["signature"]
            or not verify_command(command, dispatch.fixed_test_command_public_key)
            or stored["status"] not in {"queued", "leased", "accepted", "running"}
            or stored["result"] is not None or timestamp(stored["expires_at"]) <= now):
        _fail()
    arguments = stored["arguments"]
    records = read_contexts_in_writer(connection, repository=workflows, owner_id=stored["owner_id"],
        workflow_id=arguments["workflow_id"], step_key=arguments["step_key"],
        generation=arguments["generation"], limit=2)
    if len(records) != 1 or records[0].command_id != stored["command_id"] or records[0].terminal_proof is not None:
        _fail()
    record = records[0]
    context = record.context
    registration, issuer = _registration(connection, context)
    qualification = _current_qualification(connection, workflows, registration, issuer, context, now)
    observation = read_fixed_test_dispatch_in_writer(connection, repository=workflows,
        owner_id=context.owner_id, workspace_id=context.workspace_id, workflow_id=context.workflow_id,
        step_key=context.step_key, generation=context.generation, registration=registration,
        command_public_key=dispatch.fixed_test_command_public_key)
    if observation.lookup_state != "present" or observation.command_id != stored["command_id"]:
        _fail()
    pinned, definition = _pin(connection, context)
    deadline = min(_active(connection, pinned, definition, context, now), qualification.valid_until)
    if timestamp(stored["expires_at"]) > deadline:
        _fail()
    inputs = RegisteredNodeInputs(context.owner_id, context.workspace_id, context.node_id,
        ((registration.source_alias, context.source_input.receive_receipt.input_alias, ".tar"),))
    reader = _Reads(connection)
    try:
        _receive(reader, workflows, context, registration, inputs)
    finally:
        reader.close()
    dispatch._revalidate_binding(connection, pinned, now=now)
    expected = dispatch._action_context(connection, stored, pinned)
    if (CapabilityExecutionContext.from_command(stored) != expected
            or decode(expected.snapshot) != stored["arguments"]["_fleet_capability"]):
        _fail()
    return expected, deadline


def fixed_test_command_context(dispatch, connection: sqlite3.Connection,
                               command: Mapping[str, object], *, now: float):
    """Validate existing original authorities; never admit or prepare new work."""
    try:
        return _context(dispatch, connection, command, now)
    except CapabilityStoreError:
        raise
    except (WorkflowPersistenceError, ArtifactReceiveError, sqlite3.Error, TypeError, ValueError, KeyError,
            AttributeError, IndexError, StopIteration, RecursionError) as exc:
        raise CapabilityStoreError("capability_changed") from exc


__all__ = ["fixed_test_command_context"]
