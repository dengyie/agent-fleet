"""Read-only aggregate closure for the reader-21 fixed-test leaf.

The legacy seam observes one narrow schema-2 first-admission envelope in the
caller's existing SQLite transaction: one generation-one external-source
validation step, still at dispatch intent, with no fixed-test command or
terminal provenance. Reader24 additionally permits one selected intent alongside
authenticated settled history in a multi-step graph. It never installs schema,
advances markers, creates a
command, authenticates a terminal result, settles usage, or grants execution.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from fleet_core.artifact_receive import ArtifactReceiveError, RegisteredNodeInputs
from fleet_core.capability import (
    CapabilityDefinition,
    CapabilityError,
    SelectionRequirements,
    TargetBinding,
)
from fleet_core.remote_workflow_test import remote_test_command_id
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
from fleet_core.workflow.dag import IsolatedWriterIsolation
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError

from .workflow_fixed_test_schema import (
    MAX_CONTEXT_ROWS,
    WorkflowFixedTestContextRecord,
    inspect_catalog_schema,
    read_contexts_in_writer,
)
from .workflow_repository import WorkflowRepository
from .workflow_schema import WorkflowSchemaError, inspect_schema

MAX_AGGREGATE_ROWS = 256
_MAX_INTEGER = 9007199254740991
_FOOTPRINT_TABLES = (
    "workflow_dispatches",
    "workflow_budget_reservations",
    "capability_reservations",
    "capability_step_bindings",
    "workflow_dag_writer_leases",
    "workflow_fixed_test_contexts",
)


class WorkflowFixedTestReader21Error(WorkflowPersistenceError):
    """The aggregate closure is unavailable or inconsistent."""


@dataclass(frozen=True, slots=True)
class WorkflowFixedTestReader21Observation:
    owner_id: str
    workspace_id: str
    workflow_id: str
    workflow_revision: int
    context_records: tuple[WorkflowFixedTestContextRecord, ...]
    footprint_keys: tuple[tuple[str, int], ...]
    dispatch_stages: tuple[tuple[str, int, str], ...]
    root_settlement: str
    execution_authorized: bool = False
    terminal_receipt_authenticated: bool = False
    zero_settlement_verified: bool = False


class _Reads:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.cursors: list[sqlite3.Cursor] = []

    def execute(self, sql: str, parameters=()):
        normalized = sql.lstrip().upper()
        if not normalized.startswith(("SELECT ", "PRAGMA ")) or (
                normalized.startswith("PRAGMA ") and "=" in sql):
            raise WorkflowFixedTestReader21Error("workflow_fixed_test_reader21_transaction_invalid")
        cursor = self.connection.cursor()
        cursor.row_factory = sqlite3.Row
        self.cursors.append(cursor)
        return cursor.execute(sql, parameters)

    def close(self):
        for cursor in reversed(self.cursors):
            cursor.close()


def _fail(code="workflow_fixed_test_reader21_conflict"):
    raise WorkflowFixedTestReader21Error(code)


def _bounded(reader: _Reads, sql: str, parameters=(), maximum=MAX_AGGREGATE_ROWS):
    rows = reader.execute(sql + " LIMIT ?", (*parameters, maximum + 1)).fetchall()
    if len(rows) > maximum:
        _fail("workflow_fixed_test_reader21_limit")
    return rows


def _text(name: str, maximum: int = 128):
    return (f'CASE WHEN typeof("{name}")=\'text\' AND '
            f'length(CAST("{name}" AS BLOB)) BETWEEN 1 AND {maximum} '
            f'THEN CAST("{name}" AS BLOB) ELSE NULL END AS "{name}"')


def _integer(name: str):
    return f'CASE WHEN typeof("{name}")=\'integer\' THEN "{name}" ELSE NULL END AS "{name}"'


def _decode(value, code="workflow_fixed_test_reader21_conflict"):
    if type(value) is not bytes:
        _fail(code)
    try:
        return value.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkflowFixedTestReader21Error(code) from exc


def _scope(row, owner, workspace, workflow):
    if tuple(_decode(row[name]) for name in ("owner_id", "workspace_id", "workflow_id")) != (
            owner, workspace, workflow):
        _fail("workflow_fixed_test_reader21_scope_conflict")


def _guard(reader: _Reads, repository: WorkflowRepository):
    connection = reader.connection
    if (not isinstance(repository, WorkflowRepository) or not isinstance(connection, sqlite3.Connection)
            or not connection.in_transaction):
        _fail("workflow_fixed_test_reader21_transaction_invalid")
    databases = reader.execute("PRAGMA database_list").fetchall()
    main = [row[2] for row in databases if row[1] == "main"]
    foreign_keys = reader.execute("PRAGMA foreign_keys").fetchone()
    query_only = reader.execute("PRAGMA query_only").fetchone()
    if (len(main) != 1 or Path(main[0]).resolve() != repository.db_path
            or {row[1] for row in databases} - {"main"}
            or foreign_keys is None or foreign_keys[0] != 1
            or query_only is None or query_only[0] != 0):
        _fail("workflow_fixed_test_reader21_transaction_invalid")


def _footprints(reader: _Reads, owner, workspace, workflow):
    observed: list[tuple[tuple[str, int], ...]] = []
    projection = ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "step_key"))
    projection += "," + _integer("generation")
    for table in _FOOTPRINT_TABLES:
        rows = _bounded(reader, f"SELECT {projection} FROM main.{table} WHERE workflow_id=? "
                        "ORDER BY step_key,generation", (workflow,))
        keys: list[tuple[str, int]] = []
        for row in rows:
            _scope(row, owner, workspace, workflow)
            if type(row["generation"]) is not int or not 1 <= row["generation"] <= _MAX_INTEGER:
                _fail("workflow_fixed_test_reader21_scope_conflict")
            key = (_decode(row["step_key"]), row["generation"])
            try:
                validate_reference(key[0])
            except WorkflowValidationError as exc:
                raise WorkflowFixedTestReader21Error("workflow_fixed_test_reader21_scope_conflict") from exc
            keys.append(key)
        if keys != sorted(set(keys)):
            _fail("workflow_fixed_test_reader21_scope_conflict")
        observed.append(tuple(keys))
    if not observed[0] or any(value != observed[0] for value in observed[1:]):
        _fail("workflow_fixed_test_reader21_footprint_conflict")
    return observed[0]


def _read_root(reader, owner, workspace, workflow, definition):
    rows = _bounded(reader, "SELECT " + ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "settlement"))
        + "," + ",".join(_integer(name) for name in ("max_tokens", "max_requests", "charged_tokens", "charged_requests"))
        + " FROM main.workflow_dag_root_reservations WHERE workflow_id=?", (workflow,), 1)
    if len(rows) != 1:
        _fail("workflow_fixed_test_reader21_root_missing")
    row = rows[0]
    _scope(row, owner, workspace, workflow)
    if (row["max_tokens"], row["max_requests"]) != (definition.budget.max_tokens, definition.budget.max_model_requests):
        _fail("workflow_fixed_test_reader21_root_conflict")
    if (row["charged_tokens"], row["charged_requests"], _decode(row["settlement"])) != (0, 0, "reserved"):
        _fail("workflow_fixed_test_reader21_root_conflict")
    return "reserved"


def _read_steps(reader, owner, workspace, workflow, definition, records):
    declared = {step.step_key: step for step in definition.steps}
    record_keys = {(record.context.step_key, record.context.generation) for record in records}
    projection = ",".join(_text(name) for name in (
        "owner_id", "workspace_id", "workflow_id", "step_key", "kind", "state"))
    projection += "," + ",".join(_integer(name) for name in ("generation", "is_current", "position"))
    rows = _bounded(reader, f"SELECT {projection} FROM main.workflow_steps WHERE workflow_id=? "
                    "ORDER BY position,generation", (workflow,))
    seen = set()
    for row in rows:
        _scope(row, owner, workspace, workflow)
        key = (_decode(row["step_key"]), row["generation"])
        declared_step = declared.get(key[0])
        if (declared_step is None or key in seen or row["position"] != definition.steps.index(declared_step)
                or row["is_current"] != 1 or _decode(row["kind"]) != declared_step.kind):
            _fail("workflow_fixed_test_reader21_step_conflict")
        if _decode(row["state"]) != "dispatching":
            _fail("workflow_fixed_test_reader21_terminal_unavailable")
        seen.add(key)
    if seen != record_keys:
        _fail("workflow_fixed_test_reader21_context_conflict")


def _read_run(reader, owner, workspace, workflow):
    rows = _bounded(reader, "SELECT " + ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "definition_digest", "execution_state"))
        + "," + _integer("revision") + "," + _integer("workflow_definition_version")
        + " FROM main.workflow_runs WHERE workflow_id=?", (workflow,), 1)
    if len(rows) != 1:
        _fail("workflow_fixed_test_reader21_workflow_missing")
    row = rows[0]
    _scope(row, owner, workspace, workflow)
    if row["workflow_definition_version"] != 2 or type(row["revision"]) is not int or not 1 <= row["revision"] <= _MAX_INTEGER:
        _fail("workflow_fixed_test_reader21_workflow_conflict")
    if _decode(row["execution_state"]) not in {
            "queued", "running", "waiting_node", "waiting_external", "waiting_approval",
            "paused", "cancelling"}:
        _fail("workflow_fixed_test_reader21_terminal_unavailable")
    return row


def _one(reader, sql, parameters=(), code="workflow_fixed_test_reader21_conflict"):
    rows = _bounded(reader, sql, parameters, 1)
    if len(rows) != 1:
        _fail(code)
    return rows[0]


def _blob(reader, name: str, maximum: int = 65536) -> str:
    return (f"CASE WHEN typeof(\"{name}\")='blob' AND length(\"{name}\") BETWEEN 1 AND {maximum} "
            f"THEN \"{name}\" ELSE NULL END AS \"{name}\"")


def _nullable_text(reader, name: str, maximum: int = 128) -> str:
    return (f"CASE WHEN \"{name}\" IS NULL THEN NULL WHEN typeof(\"{name}\")='text' AND "
            f"length(CAST(\"{name}\" AS BLOB)) BETWEEN 1 AND {maximum} THEN CAST(\"{name}\" AS BLOB) "
            f"ELSE X'FF' END AS \"{name}\"")


def _read_admission_association(reader, *, owner, workspace, workflow, registration,
                                node_inputs, definition, record, revision, allow_dependencies=False):
    """Validate the exact first-admission, pre-execution closure.

    The aggregate reader intentionally stops at the persisted dispatch intent.
    A bound command, signed receive, or terminal result belongs to a later
    execution reader and is rejected by this seam.
    """
    context = record.context
    declared = next((step for step in definition.steps if step.step_key == context.step_key), None)
    if declared is None or context.generation != 1 or context.producer_pins or (declared.requires and not allow_dependencies):
        _fail("workflow_fixed_test_reader21_step_conflict")
    if (context.admission_revision != context.workflow_revision + 1
            or context.admission_revision != revision
            or context.definition_digest != hashlib.sha256(definition.snapshot).hexdigest()):
        _fail("workflow_fixed_test_reader21_context_conflict")
    step = _one(reader, "SELECT " + ",".join((_blob(reader, "contract_snapshot"),
        _blob(reader, "resolved_snapshot"), _text("resolved_digest", 64), _text("target_key"),
        _text("kind"), _text("state"), _integer("is_current"), _integer("position")))
        + " FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        (owner, workspace, workflow, context.step_key, context.generation), "workflow_fixed_test_reader21_step_conflict")
    contract = parse_contract(step["contract_snapshot"])
    resolved = parse_resolved(step["resolved_snapshot"])
    source, = contract.input_refs
    if (_decode(step["kind"]) != declared.kind
            or step["position"] != definition.steps.index(declared) or step["is_current"] != 1
            or _decode(step["state"]) != "dispatching"
            or _decode(step["resolved_digest"]) != context.resolved_digest
            or resolved.digest != context.resolved_digest
            or resolved.owner_id != owner or resolved.workspace_id != workspace
            or resolved.step_key != context.step_key or resolved.contract != contract
            or type(source.reference) is not CodeRevisionReference
            or source.ref_key != registration.source_alias
            or source.reference != context.source_input.reference
            or declared.kind != "validation"
            or type(declared.isolation) is not IsolatedWriterIsolation
            or _decode(step["target_key"]) != context.node_id
            or contract != rebind_contract(declared.contract, contract.input_refs)
            or contract.context_refs or contract.budget.max_tokens != 0
            or contract.budget.max_model_requests != 0 or contract.retry_class != "manual_only"):
        _fail("workflow_fixed_test_reader21_step_conflict")
    if (resolved.contract.policy_ref != registration.policy_ref
            or resolved.contract.input_refs != declared.contract.input_refs
            or registration.adapter_ref != CatalogRef("fixed-tests", 1)
            or registration.capability_refs != tuple(CatalogRef(item.id, item.revisions[0])
                for item in contract.capability_requirements if len(item.revisions) == 1)
            or len(registration.capability_refs) != len(contract.capability_requirements)
            or registration.validator_refs != contract.validator_refs
            or registration.output_keys != tuple(item.output_key for item in contract.output_specs)
            or any(item.kind != "artifact" or not item.required for item in contract.output_specs)
            or registration.recipe_ref != CatalogRef("coding-delivery-tests", 1)
            or registration.isolation_mode != "isolated_writer" or registration.required_os != "linux"):
        _fail("workflow_fixed_test_reader21_registration_conflict")
    expected_subject = hashlib.sha256(json.dumps(
        {"schema_version": 1, "kind": "dag-fixed-test-external-source",
         "source": reference_values((NamedReference(source.ref_key, source.reference),))[0]},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    if context.source_subject_digest != expected_subject:
        _fail("workflow_fixed_test_reader21_context_conflict")
    aliases = node_inputs.aliases
    matches = [(alias, suffix) for ref_key, alias, suffix in aliases if ref_key == registration.source_alias]
    if (node_inputs.node_id != context.node_id or node_inputs.owner_id != owner
            or node_inputs.workspace_id != workspace or len(node_inputs.aliases) != 1
            or len(matches) != 1
            or matches[0][0] != context.source_input.receive_receipt.input_alias
            or matches[0][1] != ".tar"):
        _fail("workflow_fixed_test_reader21_input_conflict")
    key = (owner, workspace, workflow, context.step_key, context.generation)
    dispatch = _one(reader, "SELECT " + ",".join((_text("token", 64), _text("payload_hash", 64),
        _text("target_key"), _text("stage"), _nullable_text(reader, "binding_kind"),
        _nullable_text(reader, "binding_id"), _nullable_text(reader, "binding_run_id")))
        + " FROM main.workflow_dispatches WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        key, "workflow_fixed_test_reader21_dispatch_conflict")
    if (_decode(dispatch["token"]), _decode(dispatch["payload_hash"]), _decode(dispatch["target_key"]),
            _decode(dispatch["stage"]), dispatch["binding_kind"], dispatch["binding_id"], dispatch["binding_run_id"]) != (
                context.dispatch_token, context.resolved_digest, context.node_id, "intent", None, None, None):
        _fail("workflow_fixed_test_reader21_dispatch_conflict")
    # This observer is strictly pre-command. A command, receipt provenance,
    # or journal row must be consumed by a later execution/receipt reader.
    command_rows = _bounded(reader,
        "SELECT command_id FROM main.platform_commands WHERE command_id=? OR idempotency_key=?",
        (remote_test_command_id(context.dispatch_token), context.dispatch_token), 1)
    if command_rows:
        _fail("workflow_fixed_test_reader21_command_unavailable")
    # Also reject a command whose deterministic identity was rewritten. The
    # pre-execution seam must not mistake a malformed fixed-test command for
    # an absent one merely because its idempotency key or command id drifted.
    scoped_commands = _bounded(reader,
        "SELECT command_id FROM main.platform_commands "
        "WHERE owner_id=? AND target_node=? AND resource_id=? AND action='tool.workflow.test' "
        "AND json_valid(arguments) AND json_extract(arguments,'$.workflow_id')=? "
        "AND json_extract(arguments,'$.dispatch_token')=?",
        (owner, context.node_id, workspace, workflow, context.dispatch_token), 1)
    if scoped_commands:
        _fail("workflow_fixed_test_reader21_command_unavailable")
    provenance = _bounded(reader,
        "SELECT command_id FROM main.platform_command_receipt_provenance WHERE command_id=?",
        (remote_test_command_id(context.dispatch_token),), 1)
    journal = _bounded(reader,
        "SELECT command_id FROM main.platform_node_journal_receipts WHERE command_id=?",
        (remote_test_command_id(context.dispatch_token),), 1)
    if provenance or journal:
        _fail("workflow_fixed_test_reader21_terminal_unavailable")
    budget = _one(reader, "SELECT " + ",".join((_integer("reserved_tokens"), _integer("reserved_requests"),
        _nullable_text(reader, "settlement", 16), _nullable_text(reader, "charged_tokens", 1),
        _nullable_text(reader, "charged_requests", 1), _nullable_text(reader, "child_request_id")))
        + " FROM main.workflow_budget_reservations WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        key, "workflow_fixed_test_reader21_budget_conflict")
    if (budget["reserved_tokens"], budget["reserved_requests"], _decode(budget["settlement"]),
            budget["charged_tokens"], budget["charged_requests"], budget["child_request_id"]) != (0, 0, "reserved", None, None, None):
        _fail("workflow_fixed_test_reader21_budget_conflict")
    reservation = _one(reader, "SELECT " + _text("target_key") + "," + _text("state") + "," + _nullable_text(reader, "release_evidence_digest", 64)
        + " FROM main.capability_reservations WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        key, "workflow_fixed_test_reader21_capability_conflict")
    if (_decode(reservation["target_key"]), _decode(reservation["state"]), reservation["release_evidence_digest"]) != (context.node_id, "held", None):
        _fail("workflow_fixed_test_reader21_capability_conflict")
    binding = _one(reader, "SELECT " + ",".join((_text("node_id"), _blob(reader, "snapshot"), _text("digest", 64),
        _blob(reader, "requirements_snapshot"), _integer("memory_bytes"), _integer("disk_bytes"), _integer("admission_revision")))
        + " FROM main.capability_step_bindings WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        key, "workflow_fixed_test_reader21_binding_conflict")
    target = TargetBinding.from_snapshot(binding["snapshot"])
    requirements = SelectionRequirements.from_snapshot(binding["requirements_snapshot"])
    if (target.snapshot != binding["snapshot"] or requirements.snapshot != binding["requirements_snapshot"]
            or hashlib.sha256(binding["snapshot"]).hexdigest() != context.binding_digest
            or _decode(binding["digest"]) != context.binding_digest or target.node_id != context.node_id
            or target.input_digest != context.resolved_digest or _decode(binding["node_id"]) != context.node_id
            or binding["admission_revision"] != context.admission_revision
            or binding["memory_bytes"] != target.memory_bytes or binding["disk_bytes"] != target.disk_bytes
            or requirements.input_digest != context.resolved_digest
            or requirements.owner_id != owner or requirements.workspace_id != workspace
            or requirements.template != CatalogRef(definition.template_id, definition.revision)
            or requirements.owner_role != "operator"
            or requirements.capabilities != contract.capability_requirements
            or requirements.architectures != () or requirements.software != ()
            or requirements.adapter_id != registration.adapter_ref.id
            or requirements.operating_systems != ("linux",)
            or requirements.input_aliases != (registration.source_alias,)
            or requirements.residency_aliases != ("private",)
            or requirements.memory_bytes != target.memory_bytes
            or requirements.disk_bytes != target.disk_bytes
            or requirements.max_active_seconds != contract.budget.max_active_seconds
            or requirements.result_limit_bytes != 65536
            or hashlib.sha256(binding["requirements_snapshot"]).hexdigest() != target.requirements_digest
            or tuple((ref.id, ref.revision) for ref in target.capabilities) != (("coding.test", 1),)):
        _fail("workflow_fixed_test_reader21_binding_conflict")
    for ref in target.capabilities:
        capability = _one(reader, "SELECT " + _blob(reader, "snapshot") + "," + _text("digest", 64)
            + " FROM main.capability_definitions WHERE capability_id=? AND revision=?",
            (ref.id, ref.revision), "workflow_fixed_test_reader21_binding_conflict")
        parsed = CapabilityDefinition.from_snapshot(capability["snapshot"])
        if ((parsed.capability_id, parsed.revision) != (ref.id, ref.revision)
                or parsed.snapshot != capability["snapshot"]
                or parsed.digest != ref.definition_digest
                or _decode(capability["digest"]) != ref.definition_digest):
            _fail("workflow_fixed_test_reader21_binding_conflict")
    lease = _one(reader, "SELECT " + ",".join((_text("writer_ref_id"), _integer("writer_ref_revision"), _text("dispatch_token", 64), _text("state")))
        + " FROM main.workflow_dag_writer_leases WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
        key, "workflow_fixed_test_reader21_lease_conflict")
    if (_decode(lease["writer_ref_id"]), lease["writer_ref_revision"], _decode(lease["dispatch_token"]), _decode(lease["state"])) != (
            declared.isolation.workspace_ref.id, declared.isolation.workspace_ref.revision, context.dispatch_token, "held"):
        _fail("workflow_fixed_test_reader21_lease_conflict")


def read_reader21_aggregate(connection: sqlite3.Connection, *, repository: WorkflowRepository,
        owner_id: str, workspace_id: str, workflow_id: str,
        registration: RegisteredDagFixedTest,
        node_inputs: RegisteredNodeInputs) -> WorkflowFixedTestReader21Observation:
    """Validate an admitted reader-21 aggregate in the supplied transaction."""
    reader = _Reads(connection)
    try:
        for value in (owner_id, workspace_id, workflow_id):
            validate_reference(value)
        if (type(registration) is not RegisteredDagFixedTest
                or RegisteredDagFixedTest.parse(registration.canonical_bytes) != registration
                or type(node_inputs) is not RegisteredNodeInputs):
            _fail("workflow_fixed_test_reader21_input_invalid")
        if (type(node_inputs.aliases) is not tuple
                or any(type(item) is not tuple or len(item) != 3
                       or any(type(value) is not str for value in item)
                       for item in node_inputs.aliases)):
            _fail("workflow_fixed_test_reader21_input_invalid")
        try:
            for value in (node_inputs.owner_id, node_inputs.workspace_id, node_inputs.node_id):
                validate_reference(value)
            for ref_key, _alias, _suffix in node_inputs.aliases:
                validate_reference(ref_key)
            rebuilt_inputs = RegisteredNodeInputs(
                node_inputs.owner_id, node_inputs.workspace_id, node_inputs.node_id,
                tuple(node_inputs.aliases))
        except (ArtifactReceiveError, WorkflowValidationError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestReader21Error("workflow_fixed_test_reader21_input_invalid") from exc
        if rebuilt_inputs != node_inputs:
            _fail("workflow_fixed_test_reader21_input_invalid")
        _guard(reader, repository)
        parent = inspect_schema(reader)
        if parent is None or parent["minimum_reader_version"] not in (21, 22, 23, 24):
            _fail("workflow_fixed_test_reader21_parent_unavailable")
        if not inspect_catalog_schema(reader):
            _fail("workflow_fixed_test_reader21_leaf_unavailable")
        run = _read_run(reader, owner_id, workspace_id, workflow_id)
        from fleet_core.workflow.dag import parse_dag_definition
        definition = parse_dag_definition(_one_blob(reader, run, "definition_snapshot"))
        sequential = parent["minimum_reader_version"] == 24
        if len(definition.steps) != 1 and not sequential:
            _fail("workflow_fixed_test_reader21_graph_unavailable")
        definition_digest = hashlib.sha256(definition.snapshot).hexdigest()
        if (registration.owner_id, registration.workspace_id, registration.definition_digest) != (
                owner_id, workspace_id, definition_digest) or _decode(run["definition_digest"]) != definition_digest:
            _fail("workflow_fixed_test_reader21_registration_conflict")
        if (node_inputs.owner_id, node_inputs.workspace_id) != (owner_id, workspace_id):
            _fail("workflow_fixed_test_reader21_input_conflict")
        records = read_contexts_in_writer(connection, repository=repository, owner_id=owner_id,
                                          workflow_id=workflow_id, limit=MAX_CONTEXT_ROWS)
        if not records:
            _fail("workflow_fixed_test_reader21_context_missing")
        all_records = records
        if sequential:
            if any(record.context.registration_digest != registration.registration_digest
                   for record in all_records):
                _fail("workflow_fixed_test_reader21_context_conflict")
            records = tuple(record for record in records if record.terminal_proof is None)
            if len(records) != 1:
                _fail("workflow_fixed_test_reader21_context_conflict")
            from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
            selected = records[0].context
            verify_sequential_history_in_writer(connection, repository=repository,
                owner_id=owner_id, workspace_id=workspace_id, workflow_id=workflow_id,
                expected_revision=run["revision"], selected=(selected.step_key, selected.generation))
        declared = {step.step_key: step for step in definition.steps}
        for record in records:
            context = record.context
            if (context.owner_id, context.workspace_id, context.workflow_id) != (owner_id, workspace_id, workflow_id):
                _fail("workflow_fixed_test_reader21_scope_conflict")
            if context.step_key not in declared or context.registration_digest != registration.registration_digest:
                _fail("workflow_fixed_test_reader21_context_conflict")
            if record.terminal_proof is not None:
                _fail("workflow_fixed_test_reader21_terminal_unavailable")
            if (record.context.context_digest != hashlib.sha256(record.context.canonical_bytes).hexdigest()
                    or record.context.dispatch_payload_hash != record.context.resolved_digest):
                _fail("workflow_fixed_test_reader21_context_conflict")
            _read_admission_association(reader, owner=owner_id, workspace=workspace_id,
                                        workflow=workflow_id, registration=registration,
                                        node_inputs=node_inputs, definition=definition,
                                        record=record, revision=run["revision"], allow_dependencies=sequential)
        if not sequential:
            _read_steps(reader, owner_id, workspace_id, workflow_id, definition, records)
        keys = _footprints(reader, owner_id, workspace_id, workflow_id)
        record_keys = tuple((record.context.step_key, record.context.generation) for record in records)
        if keys != tuple((record.context.step_key, record.context.generation) for record in all_records):
            _fail("workflow_fixed_test_reader21_context_conflict")
        keys = record_keys
        root_settlement = _read_root(reader, owner_id, workspace_id, workflow_id, definition)
        stages = []
        for key in keys:
            rows = _bounded(reader, "SELECT " + ",".join(_text(name) for name in ("owner_id", "workspace_id", "workflow_id", "step_key", "token", "stage", "target_key"))
                + " FROM main.workflow_dispatches WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
                (owner_id, workspace_id, workflow_id, key[0], key[1]), 1)
            if len(rows) != 1:
                _fail("workflow_fixed_test_reader21_dispatch_missing")
            row = rows[0]
            _scope(row, owner_id, workspace_id, workflow_id)
            stage = _decode(row["stage"])
            if stage != "intent" or _decode(row["token"]) != next(
                    record.context.dispatch_token for record in records
                    if (record.context.step_key, record.context.generation) == key):
                _fail("workflow_fixed_test_reader21_dispatch_conflict")
            stages.append((key[0], key[1], stage))
        return WorkflowFixedTestReader21Observation(owner_id, workspace_id, workflow_id,
            run["revision"], records, keys, tuple(stages), root_settlement)
    except WorkflowFixedTestReader21Error:
        raise
    except (WorkflowSchemaError, WorkflowValidationError, CapabilityError, WorkflowPersistenceError,
            TypeError, ValueError, AttributeError, KeyError, sqlite3.Error) as exc:
        raise WorkflowFixedTestReader21Error("workflow_fixed_test_reader21_invalid") from exc
    finally:
        reader.close()


def _one_blob(reader, row, name):
    # Definition snapshots are bounded by the parent schema and remain inside
    # the same guarded SELECT; malformed/non-blob values fail closed.
    value = reader.execute(
        f"SELECT CASE WHEN typeof({name})='blob' AND length({name}) BETWEEN 1 AND 65536 "
        f"THEN {name} ELSE NULL END FROM main.workflow_runs WHERE workflow_id=? LIMIT 2",
        (_decode(row["workflow_id"], "workflow_fixed_test_reader21_scope_conflict"),)).fetchall()
    if len(value) != 1 or type(value[0][0]) is not bytes:
        _fail("workflow_fixed_test_reader21_workflow_conflict")
    return value[0][0]


__all__ = ["MAX_AGGREGATE_ROWS", "WorkflowFixedTestReader21Error",
           "WorkflowFixedTestReader21Observation", "read_reader21_aggregate"]
