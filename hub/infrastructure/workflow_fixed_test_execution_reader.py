"""Observe candidate admitted associations on the original reader-20 writer.

The optional fixed-test leaf is not part of parent reader-21 approval yet. This
explicit observer therefore runs the unchanged parent schema inspector, reads
all workflow admission footprints, and accepts only the narrow external-source,
preterminal association shape below. It never opens a connection, installs
DDL, updates markers, settles usage, releases resources or grants execution.
Terminal DTOs cannot substitute for the missing authenticated DAG result
consumer: proof/result/settled/released snapshots remain fail-closed here.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from fleet_core.artifact_receive import (
    ArtifactReceiveError,
    ReceiveRequest,
    RegisteredNodeInputs,
    receive_grant_id,
    validate_receipt,
)
from fleet_core.capability import (
    CapabilityDefinition,
    CapabilityError,
    SelectionRequirements,
    TargetBinding,
    decode,
)
from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import (
    CommandValidationError,
    args_hash,
    verify_command,
)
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
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_digest, validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError

from .workflow_fixed_test_schema import (
    WorkflowFixedTestContextRecord,
    read_contexts_in_writer,
)
from .workflow_repository import WorkflowRepository
from .workflow_schema import WorkflowSchemaError, inspect_schema

MAX_ASSOCIATIONS = 256
_MAX_INTEGER = 9007199254740991
_FOOTPRINTS = ("workflow_dispatches", "workflow_budget_reservations", "capability_reservations",
               "capability_step_bindings", "workflow_dag_writer_leases", "workflow_fixed_test_contexts")


class WorkflowFixedTestAggregateError(WorkflowPersistenceError):
    """Bounded rejection without database or command contents."""


@dataclass(frozen=True, slots=True)
class WorkflowFixedTestAggregateObservation:
    """Association observation only; its flags never supply authority."""

    owner_id: str
    workflow_id: str
    workflow_revision: int
    records: tuple[WorkflowFixedTestContextRecord, ...]
    execution_authorized: bool = False
    terminal_receipt_authenticated: bool = False
    physical_stop_verified: bool = False
    zero_settlement_verified: bool = False


def _fail(code="dag_fixed_test_aggregate_conflict"):
    raise WorkflowFixedTestAggregateError(code)


class _Reads:
    """Local factories for this call and all original schema inspectors."""

    def __init__(self, connection):
        self.connection, self.cursors = connection, []

    def cursor(self):
        cursor = self.connection.cursor()
        cursor.row_factory = sqlite3.Row
        self.cursors.append(cursor)
        return cursor

    def execute(self, sql, parameters=()):
        upper = sql.lstrip().upper()
        if not upper.startswith(("SELECT ", "PRAGMA ")) or (upper.startswith("PRAGMA ") and "=" in sql):
            _fail("dag_fixed_test_aggregate_transaction_invalid")
        return self.cursor().execute(sql, parameters)

    def close(self):
        for cursor in reversed(self.cursors):
            cursor.close()


def _bounded(reader, sql, parameters=(), maximum=MAX_ASSOCIATIONS):
    rows = reader.execute(sql + " LIMIT ?", (*parameters, maximum + 1)).fetchall()
    if len(rows) > maximum:
        _fail("dag_fixed_test_aggregate_limit")
    return rows


def _one(reader, sql, parameters=()):
    rows = _bounded(reader, sql, parameters, 1)
    if len(rows) != 1:
        _fail("dag_fixed_test_aggregate_association_missing")
    return rows[0]


def _text(name, maximum=128):
    return (f'CASE WHEN typeof("{name}")=\'text\' AND '
            f'length(CAST("{name}" AS BLOB)) BETWEEN 1 AND {maximum} '
            f'THEN CAST("{name}" AS BLOB) ELSE NULL END AS "{name}"')


def _nullable_text(name, maximum=65536):
    """Keep SQL NULL distinct from a malformed non-NULL text value.

    The sentinel is deliberately invalid UTF-8, so a bad stored value cannot
    be silently interpreted as an absent grant/result/lease field.
    """
    return (f'CASE WHEN "{name}" IS NULL THEN NULL '
            f'WHEN typeof("{name}")=\'text\' AND length(CAST("{name}" AS BLOB)) BETWEEN 1 AND {maximum} '
            f'THEN CAST("{name}" AS BLOB) ELSE X\'FF\' END AS "{name}"')


def _blob(name, maximum=65536):
    return (f'CASE WHEN typeof("{name}")=\'blob\' AND length("{name}") BETWEEN 1 AND {maximum} '
            f'THEN "{name}" ELSE NULL END AS "{name}"')


def _number(name, *, integer=False):
    types = "'integer'" if integer else "'integer','real'"
    return f'CASE WHEN typeof("{name}") IN ({types}) THEN "{name}" ELSE NULL END AS "{name}"'


def _decode(raw):
    if type(raw) is not bytes:
        _fail()
    return raw.decode("utf-8", errors="strict")


def _json(raw):
    if type(raw) is not bytes:
        _fail()
    # Reuse the strict bounded, duplicate-key rejecting snapshot reader.
    from fleet_core.workflow.json import decode_snapshot
    value = decode_snapshot(raw, max_bytes=65536)
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    if encoded != raw:
        _fail("dag_fixed_test_aggregate_command_noncanonical")
    return value


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= _MAX_INTEGER:
        _fail()
    return value


def _scope(row, owner, workspace, workflow):
    if tuple(_decode(row[name]) for name in ("owner_id", "workspace_id", "workflow_id")) != (owner, workspace, workflow):
        _fail("dag_fixed_test_aggregate_scope_conflict")


def _guard(reader, repository):
    connection = reader.connection
    if not isinstance(repository, WorkflowRepository) or not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
        _fail("dag_fixed_test_aggregate_transaction_invalid")
    databases = reader.execute("PRAGMA database_list").fetchall()
    main = [row[2] for row in databases if row[1] == "main"]
    fk, query_only = reader.execute("PRAGMA foreign_keys").fetchone(), reader.execute("PRAGMA query_only").fetchone()
    if (len(main) != 1 or not main[0] or Path(main[0]).resolve() != repository.db_path
            or {row[1] for row in databases} - {"main"}
            or fk is None or type(fk[0]) is not int or fk[0] != 1
            or query_only is None or type(query_only[0]) is not int or query_only[0] != 0):
        _fail("dag_fixed_test_aggregate_transaction_invalid")
    # Never create the TEMP namespace merely to query it in a valid writer.


def _footprints(reader, owner, workspace, workflow):
    sets = []
    columns = ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "step_key")) + "," + _number("generation", integer=True)
    for table in _FOOTPRINTS:
        rows = _bounded(reader, f"SELECT {columns} FROM main.{table} WHERE workflow_id=? ORDER BY step_key,generation", (workflow,))
        keys = []
        for row in rows:
            _scope(row, owner, workspace, workflow)
            key = (_decode(row["step_key"]), _integer(row["generation"], 1))
            validate_reference(key[0])
            keys.append(key)
        if keys != sorted(set(keys)):
            _fail("dag_fixed_test_aggregate_scope_conflict")
        sets.append(tuple(keys))
    if not sets[0] or any(keys != sets[0] for keys in sets[1:]):
        _fail("dag_fixed_test_aggregate_footprint_conflict")
    return sets[0]


def _command(reader, command_id, context, *, action, expected_capability=None):
    text_names = ("command_id", "owner_id", "target_node", "action", "resource_id", "retry_class",
                  "args_hash", "signature", "status", "idempotency_key")
    projection = [_text(name, 65536 if name in ("arguments", "result") else 128) for name in text_names]
    projection.extend((_text("arguments", 65536), _nullable_text("result"), _number("expires_at"),
        'CASE WHEN run_id IS NULL THEN NULL ELSE 1 END AS run_id', _nullable_text("grant_id")))
    raw = _one(reader, "SELECT " + ",".join(projection) + " FROM main.platform_commands WHERE command_id=?", (command_id,))
    command = {name: _decode(raw[name]) for name in text_names}
    command.update(arguments=_json(raw["arguments"]), result=None if raw["result"] is None else _json(raw["result"]),
                   expires_at=raw["expires_at"], run_id=raw["run_id"], grant_id=None if raw["grant_id"] is None else _decode(raw["grant_id"]))
    if (command["command_id"], command["owner_id"], command["target_node"], command["resource_id"], command["action"],
            command["run_id"], command["idempotency_key"]) != (
            command_id, context.owner_id, context.node_id, context.workspace_id, action, None, command_id):
        _fail("dag_fixed_test_aggregate_command_conflict")
    if expected_capability is not None and command["arguments"].get("_fleet_capability") != expected_capability:
        _fail("dag_fixed_test_aggregate_capability_context_conflict")
    if (type(command["expires_at"]) not in (int, float) or not math.isfinite(command["expires_at"])
            or command["expires_at"] <= 0 or args_hash(command["arguments"]) != command["args_hash"]):
        _fail("dag_fixed_test_aggregate_command_conflict")
    outbox = _one(reader, "SELECT " + _text("event_type") + "," + _text("payload", 1024)
        + " FROM main.platform_command_outbox WHERE command_id=?", (command_id,))
    expected = json.dumps({"command_id": command_id, "owner_id": context.owner_id, "target_node": context.node_id},
                          sort_keys=True, separators=(",", ":"))
    if (_decode(outbox["event_type"]), _decode(outbox["payload"])) != ("command_queued", expected):
        _fail("dag_fixed_test_aggregate_outbox_conflict")
    return command


def _receive(reader, repository, context, registration, node_inputs):
    receipt = context.source_input.receive_receipt
    grant = receive_grant_id(context.owner_id, context.workflow_id, context.step_key, context.generation,
                             context.node_id, context.source_input.ref_key)
    if receipt.grant_id != grant or type(repository.artifact_input_public_key) is not bytes:
        _fail("dag_fixed_test_aggregate_receive_conflict")
    row = _command(reader, "receive-" + grant, context, action="artifact.receive")
    request = ReceiveRequest.parse(row, node_id=context.node_id, public_key=repository.artifact_input_public_key,
                                  now=0, max_bytes=256 * 1024 * 1024, allow_expired=True)
    validate_receipt(request, row["result"])
    if row["status"] != "succeeded" or row["result"] != receipt.payload():
        _fail("dag_fixed_test_aggregate_receive_conflict")
    arguments = row["arguments"]
    if (arguments["workflow_id"], arguments["step_key"], arguments["generation"], arguments["ref_key"],
            arguments["input_digest"]) != (context.workflow_id, context.step_key, context.generation,
                                           context.source_input.ref_key, context.resolved_digest):
        _fail("dag_fixed_test_aggregate_receive_conflict")
    source = context.source_input.reference
    aliases = node_inputs.aliases
    if (type(aliases) is not tuple or not 1 <= len(aliases) <= 64
            or any(type(item) is not tuple or len(item) != 3
                   or any(type(value) is not str or len(value) > 256 for value in item)
                   for item in aliases)
            or any(type(getattr(node_inputs, name)) is not str
                   or not 1 <= len(getattr(node_inputs, name)) <= 256
                   for name in ("owner_id", "workspace_id", "node_id"))):
        _fail("dag_fixed_test_aggregate_input_registration_conflict")
    for ref_key, _alias, _suffix in aliases:
        validate_reference(ref_key)
    try:
        if RegisteredNodeInputs(node_inputs.owner_id, node_inputs.workspace_id,
                                node_inputs.node_id, node_inputs.aliases) != node_inputs:
            _fail("dag_fixed_test_aggregate_input_registration_conflict")
    except (ArtifactReceiveError, TypeError, ValueError, AttributeError):
        _fail("dag_fixed_test_aggregate_input_registration_conflict")
    input_alias, source_suffix = next(((alias, suffix) for ref_key, alias, suffix in aliases
                                      if ref_key == registration.source_alias), (None, None))
    if input_alias is None or (node_inputs.owner_id, node_inputs.workspace_id) != (
            context.owner_id, context.workspace_id) or node_inputs.node_id != context.node_id:
        _fail("dag_fixed_test_aggregate_input_registration_conflict")
    if (arguments["input_alias"], arguments["suffix"], arguments["artifact_id"],
            arguments["sha256"], arguments["size"]) != (
                input_alias, source_suffix, source.source_bundle.artifact_id,
                source.source_bundle.sha256, source.source_bundle.size):
        _fail("dag_fixed_test_aggregate_receive_conflict")
    # Restrict the extra-row probe to receive commands, so the fixed-test
    # command itself is not counted as an extra artifact.receive grant.
    extras = _bounded(reader, "SELECT 1 FROM main.platform_commands WHERE owner_id=? AND action='artifact.receive' "
        "AND command_id<>? AND CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id') END=? "
        "AND CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.step_key') END=? "
        "AND CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.generation') END=?",
        (context.owner_id, row["command_id"], context.workflow_id, context.step_key, context.generation), 1)
    if extras:
        _fail("dag_fixed_test_aggregate_receive_conflict")


def _association(reader, repository, record, declared, workflow_revision, registration, node_inputs):
    context = record.context
    key = (context.owner_id, context.workflow_id, context.step_key, context.generation)
    if context.producer_pins or declared.requires:
        _fail("dag_fixed_test_aggregate_prior_code_unavailable")
    if record.terminal_proof is not None:
        _fail("dag_fixed_test_aggregate_terminal_unavailable")
    if not context.workflow_revision <= context.admission_revision <= workflow_revision:
        _fail()
    step = _one(reader, "SELECT " + _blob("contract_snapshot") + "," + _blob("resolved_snapshot")
        + "," + _text("resolved_digest", 64) + "," + _text("target_key") + "," + _text("state")
        + "," + _number("active_deadline") + "," + _number("is_current", integer=True)
        + " FROM main.workflow_steps WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    contract = parse_contract(step["contract_snapshot"])
    resolved = parse_resolved(step["resolved_snapshot"])
    resolved_payload = _json(resolved.snapshot)
    capability_refs = tuple(CatalogRef(item.id, item.revisions[0])
        for item in contract.capability_requirements if len(item.revisions) == 1)
    if (resolved_payload["adapter_ref"] != {"id": registration.adapter_ref.id,
                                           "revision": registration.adapter_ref.revision}
            or registration.adapter_ref != CatalogRef("fixed-tests", 1)
            or contract.policy_ref != registration.policy_ref
            or capability_refs != registration.capability_refs
            or len(capability_refs) != len(contract.capability_requirements)
            or contract.validator_refs != registration.validator_refs
            or tuple(item.output_key for item in contract.output_specs) != registration.output_keys
            or any(item.kind != "artifact" or not item.required for item in contract.output_specs)
            or contract.budget.max_tokens != registration.reserve_tokens
            or contract.budget.max_model_requests != registration.reserve_requests
            or len(contract.input_refs) != 1):
        _fail("dag_fixed_test_aggregate_registration_conflict")
    source, = contract.input_refs
    if (type(source.reference) is not CodeRevisionReference or contract != rebind_contract(declared.contract, contract.input_refs)
            or resolved.digest != context.resolved_digest or _decode(step["resolved_digest"]) != context.resolved_digest
            or (resolved.owner_id, resolved.workspace_id, resolved.step_key) != (context.owner_id, context.workspace_id, context.step_key)
            or resolved.contract != contract or source.ref_key != context.source_input.ref_key
            or source.ref_key != registration.source_alias
            or contract.input_refs != declared.contract.input_refs
            or source.reference != context.source_input.reference or declared.kind != "validation"
            or type(declared.isolation) is not IsolatedWriterIsolation
            or _decode(step["target_key"]) != context.node_id or _decode(step["state"]) not in {"dispatching", "running", "waiting_external"}
            or type(step["is_current"]) is not int or step["is_current"] != 1
            or type(step["active_deadline"]) not in (int, float) or not math.isfinite(step["active_deadline"])
            or step["active_deadline"] <= 0 or contract.budget.max_tokens != 0 or contract.budget.max_model_requests != 0
            or contract.retry_class != "manual_only" or contract.context_refs):
        _fail("dag_fixed_test_aggregate_step_conflict")
    external_subject = canonical_digest({"schema_version": 1, "kind": "dag-fixed-test-external-source",
        "source": reference_values((NamedReference(source.ref_key, source.reference),))[0]})
    if context.source_subject_digest != external_subject:
        _fail("dag_fixed_test_aggregate_source_conflict")
    dispatch = _one(reader, "SELECT " + ",".join(_text(name) for name in ("token", "payload_hash", "target_key", "stage", "binding_kind", "binding_id"))
        + ",CASE WHEN binding_run_id IS NULL THEN NULL ELSE 1 END AS binding_run_id FROM main.workflow_dispatches "
        "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    command_id = remote_test_command_id(context.dispatch_token)
    if tuple(_decode(dispatch[name]) for name in ("token", "payload_hash", "target_key", "stage", "binding_kind", "binding_id")) != (
            context.dispatch_token, context.resolved_digest, context.node_id, "bound", "external", command_id) or dispatch["binding_run_id"] is not None:
        _fail("dag_fixed_test_aggregate_dispatch_conflict")
    budget = _one(reader, "SELECT " + ",".join(_number(name, integer=True) for name in (
        "reserved_tokens", "reserved_requests", "charged_tokens", "charged_requests")) + "," + _text("settlement")
        + ",CASE WHEN child_request_id IS NULL THEN NULL ELSE 1 END AS child_request_id FROM main.workflow_budget_reservations "
        "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    if (tuple(budget[name] for name in ("reserved_tokens", "reserved_requests", "charged_tokens", "charged_requests", "child_request_id"))
            != (0, 0, None, None, None) or _decode(budget["settlement"]) != "reserved"
            or type(budget["reserved_tokens"]) is not int or type(budget["reserved_requests"]) is not int):
        _fail("dag_fixed_test_aggregate_child_budget_conflict")
    reservation = _one(reader, "SELECT " + _text("target_key") + "," + _text("state")
        + ",CASE WHEN release_evidence_digest IS NULL THEN NULL ELSE 1 END AS released FROM main.capability_reservations "
        "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    if (_decode(reservation["target_key"]), _decode(reservation["state"]), reservation["released"]) != (context.node_id, "held", None):
        _fail("dag_fixed_test_aggregate_capability_conflict")
    raw = _one(reader, "SELECT " + _blob("snapshot") + "," + _blob("requirements_snapshot") + "," + _text("digest", 64)
        + "," + _text("node_id") + "," + ",".join(_number(name, integer=True) for name in ("memory_bytes", "disk_bytes", "admission_revision"))
        + " FROM main.capability_step_bindings "
        "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    binding, requirements = TargetBinding.from_snapshot(raw["snapshot"]), SelectionRequirements.from_snapshot(raw["requirements_snapshot"])
    if (binding.snapshot != raw["snapshot"] or requirements.snapshot != raw["requirements_snapshot"]
            or hashlib.sha256(raw["snapshot"]).hexdigest() != context.binding_digest or _decode(raw["digest"]) != context.binding_digest
            or hashlib.sha256(requirements.snapshot).hexdigest() != binding.requirements_digest
            or binding.node_id != context.node_id or binding.input_digest != context.resolved_digest
            or _decode(raw["node_id"]) != context.node_id or raw["admission_revision"] != context.admission_revision
            or any(type(raw[name]) is not int for name in ("memory_bytes", "disk_bytes", "admission_revision"))
            or (raw["memory_bytes"], raw["disk_bytes"], requirements.memory_bytes, requirements.disk_bytes) != (
                binding.memory_bytes, binding.disk_bytes, binding.memory_bytes, binding.disk_bytes)
            or (requirements.owner_id, requirements.workspace_id, requirements.input_digest, requirements.adapter_id,
                requirements.operating_systems, requirements.capabilities, requirements.max_active_seconds) != (
                context.owner_id, context.workspace_id, context.resolved_digest, "fixed-tests", ("linux",),
                contract.capability_requirements, contract.budget.max_active_seconds)
            or tuple((ref.id, ref.revision) for ref in binding.capabilities) != (("coding.test", 1),)):
        _fail("dag_fixed_test_aggregate_binding_conflict")
    for ref in binding.capabilities:
        definition = _one(reader, "SELECT " + _blob("snapshot") + "," + _text("digest", 64)
            + " FROM main.capability_definitions WHERE capability_id=? AND revision=?", (ref.id, ref.revision))
        parsed = CapabilityDefinition.from_snapshot(definition["snapshot"])
        if parsed.snapshot != definition["snapshot"] or parsed.digest != ref.definition_digest or _decode(definition["digest"]) != ref.definition_digest:
            _fail("dag_fixed_test_aggregate_binding_conflict")
    lease = _one(reader, "SELECT " + _text("writer_ref_id") + "," + _number("writer_ref_revision", integer=True) + "," + _text("dispatch_token", 64)
        + "," + _text("state") + " FROM main.workflow_dag_writer_leases WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    if (_decode(lease["writer_ref_id"]), lease["writer_ref_revision"], _decode(lease["dispatch_token"]), _decode(lease["state"])) != (
            declared.isolation.workspace_ref.id, declared.isolation.workspace_ref.revision, context.dispatch_token, "held"):
        _fail("dag_fixed_test_aggregate_lease_conflict")
    _receive(reader, repository, context, registration, node_inputs)
    capability_context = decode(CapabilityExecutionContext("coding.test", "fixed-tests", binding).snapshot)
    command = _command(reader, command_id, context, action=REMOTE_TEST_ACTION,
                       expected_capability=capability_context)
    if command["status"] not in {"queued", "leased", "accepted", "running"} or command["result"] is not None:
        _fail("dag_fixed_test_aggregate_terminal_unavailable")
    if command["retry_class"] != "manual_only" or command["grant_id"] is not None:
        _fail("dag_fixed_test_aggregate_command_conflict")
    expected = DagFixedTestRequest.from_context(context).payload()
    if (set(command["arguments"]) != set(expected) | {"_fleet_capability"}
            or any(command["arguments"].get(name) != value for name, value in expected.items())
            or not verify_command(command, repository.artifact_input_public_key)):
        _fail("dag_fixed_test_aggregate_command_conflict")


def read_admitted_candidate_in_writer(connection: sqlite3.Connection, *, repository: WorkflowRepository,
    registration: RegisteredDagFixedTest, node_inputs: RegisteredNodeInputs, owner_id: str,
    workflow_id: str) -> WorkflowFixedTestAggregateObservation:
    """Observe all candidate admission links; no terminal or execution grant."""
    reader = _Reads(connection)
    try:
        validate_reference(owner_id)
        validate_reference(workflow_id)
        _guard(reader, repository)
        # This observer remains a reader-20 characterization.  The parent
        # inspector may now recognize a complete global reader-21 catalog, but
        # this legacy candidate API must never consume it as authority.
        schema = inspect_schema(reader)  # unchanged parent inspector; no marker bypass
        if schema is None or schema["minimum_reader_version"] not in (20,):
            _fail("dag_fixed_test_aggregate_parent_unavailable")
        if (type(registration) is not RegisteredDagFixedTest
                or RegisteredDagFixedTest.parse(registration.canonical_bytes) != registration
                or type(node_inputs) is not RegisteredNodeInputs):
            _fail("dag_fixed_test_aggregate_registration_conflict")
        run = _one(reader, "SELECT " + ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "definition_digest", "execution_state"))
            + "," + _blob("definition_snapshot") + "," + _number("revision", integer=True)
            + "," + _number("workflow_definition_version", integer=True) + " FROM main.workflow_runs WHERE workflow_id=?", (workflow_id,))
        workspace = _decode(run["workspace_id"])
        _scope(run, owner_id, workspace, workflow_id)
        if type(run["workflow_definition_version"]) is not int or run["workflow_definition_version"] != 2:
            _fail("dag_fixed_test_aggregate_scope_conflict")
        revision = _integer(run["revision"], 1)
        definition = parse_dag_definition(run["definition_snapshot"])
        definition_digest = hashlib.sha256(definition.snapshot).hexdigest()
        if (definition.snapshot != run["definition_snapshot"] or definition_digest != _decode(run["definition_digest"])
                or (registration.owner_id, registration.workspace_id, registration.definition_digest)
                != (owner_id, workspace, definition_digest)
                or _decode(run["execution_state"]) in {"succeeded", "failed", "unknown", "cancelled"}):
            _fail()
        declared_by_key = {step.step_key: step for step in definition.steps}
        if not set(registration.step_keys).issubset(declared_by_key):
            _fail("dag_fixed_test_aggregate_registration_conflict")
        if (node_inputs.owner_id, node_inputs.workspace_id) != (owner_id, workspace):
            _fail("dag_fixed_test_aggregate_input_registration_conflict")
        history = _bounded(reader, "SELECT " + ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "step_key", "kind", "state"))
            + "," + ",".join(_number(name, integer=True) for name in ("generation", "is_current", "position"))
            + " FROM main.workflow_steps WHERE workflow_id=? ORDER BY step_key,generation", (workflow_id,))
        active_keys = set()
        current_keys = set()
        seen_history = set()
        for item in history:
            _scope(item, owner_id, workspace, workflow_id)
            key = (_decode(item["step_key"]), _integer(item["generation"], 1))
            declared = declared_by_key.get(key[0])
            if (declared is None or key in seen_history
                    or type(item["position"]) is not int or item["position"] != definition.steps.index(declared)):
                _fail("dag_fixed_test_aggregate_history_conflict")
            seen_history.add(key)
            # This observer has no authenticated consumer for retained prior
            # attempts. Reject history instead of omitting it as current-only
            # readers do. Every declared current step must remain represented.
            if (_decode(item["kind"]) != declared.kind
                    or type(item["is_current"]) is not int or item["is_current"] != 1):
                _fail("dag_fixed_test_aggregate_history_conflict")
            current_keys.add(key[0])
            if _decode(item["state"]) in {"dispatching", "running", "waiting_external", "waiting_node", "waiting_approval"}:
                active_keys.add(key)
        if current_keys != set(declared_by_key) or len(active_keys) > definition.max_parallel:
            _fail("dag_fixed_test_aggregate_history_conflict")
        records = read_contexts_in_writer(connection, repository=repository, owner_id=owner_id,
                                          workflow_id=workflow_id, limit=MAX_ASSOCIATIONS)
        keys = _footprints(reader, owner_id, workspace, workflow_id)
        if (keys != tuple((item.step_key, item.generation) for item in records)
                or set(keys) != active_keys or any(key[0] not in registration.step_keys for key in keys)):
            _fail("dag_fixed_test_aggregate_footprint_conflict")
        root = _one(reader, "SELECT " + ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "settlement"))
            + "," + ",".join(_number(name, integer=True) for name in ("max_tokens", "max_requests", "charged_tokens", "charged_requests"))
            + " FROM main.workflow_dag_root_reservations WHERE workflow_id=?", (workflow_id,))
        _scope(root, owner_id, workspace, workflow_id)
        if (tuple(_integer(root[name]) for name in ("max_tokens", "max_requests", "charged_tokens", "charged_requests")) != (
                definition.budget.max_tokens, definition.budget.max_model_requests, 0, 0) or _decode(root["settlement"]) != "reserved"):
            _fail("dag_fixed_test_aggregate_root_conflict")
        declarations = {step.step_key: step for step in definition.steps}
        for record in records:
            context = record.context
            if context.definition_digest != definition_digest or context.step_key not in declarations:
                _fail("dag_fixed_test_aggregate_scope_conflict")
            if context.registration_digest != registration.registration_digest:
                _fail("dag_fixed_test_aggregate_registration_conflict")
            _association(reader, repository, record, declarations[context.step_key], revision,
                         registration, node_inputs)
        return WorkflowFixedTestAggregateObservation(owner_id, workflow_id, revision, records)
    except WorkflowFixedTestAggregateError:
        raise
    except (WorkflowPersistenceError, WorkflowSchemaError, WorkflowValidationError, CapabilityError,
            CommandValidationError, TypeError, ValueError, UnicodeError, AttributeError, KeyError, OSError, RuntimeError) as exc:
        raise WorkflowFixedTestAggregateError("dag_fixed_test_aggregate_invalid") from exc
    except sqlite3.Error as exc:
        raise WorkflowFixedTestAggregateError("dag_fixed_test_aggregate_store") from exc
    finally:
        reader.close()


__all__ = ["MAX_ASSOCIATIONS", "WorkflowFixedTestAggregateError", "WorkflowFixedTestAggregateObservation",
           "read_admitted_candidate_in_writer"]
