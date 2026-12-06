"""Bounded same-connection inventory of all retained fixed-test generations.

The inventory checks structural closure and never grants execution or release.
The separate reader24 sequential guard delegates every retained terminal proof
to the original settlement owner in the same transaction. Unknown and incomplete
history remains occupied. Original reader-21 and backup guards are unchanged.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from fleet_core.capability import (
    CapabilityDefinition,
    CapabilityError,
    SelectionRequirements,
    TargetBinding,
)
from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract import parse_contract, parse_resolved
from fleet_core.workflow.contract_types import CatalogRef, PriorOutputReference
from fleet_core.workflow.dag import (
    IsolatedWriterIsolation,
    dag_ancestors,
    parse_dag_definition,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from hub.domain.workflow_dag_budget import DagBudgetInventory, _validate_inventory
from hub.domain.workflow_dag_execution_facts import (
    DagDispatchFact,
    DagExecutionScope,
    DagRootBudgetFact,
    DagStepBudgetFact,
)
from hub.domain.workflow_dag_preparation import DagGenerationRef, DagGenerationRow
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_records import WorkflowStepRecord

from .workflow_fixed_test_schema import (
    WorkflowFixedTestContextRecord,
    _parse_record,
    _read_catalog,
    inspect_catalog_schema,
)
from .workflow_repository import WorkflowRepository
from .workflow_schema import WorkflowSchemaError, inspect_schema

MAX_HISTORY_ROWS = 256
MAX_HISTORY_EDGES = 8192
MAX_HISTORY_QUERIES = 4096
MAX_SAFE_INTEGER = 9007199254740991
_SCOPE = ("owner_id", "workspace_id", "workflow_id")
_KEYS = (*_SCOPE, "step_key")


class WorkflowFixedTestHistoryError(WorkflowPersistenceError):
    """Bounded rejection without database paths or stored payload contents."""


@dataclass(frozen=True, slots=True)
class FixedTestGenerationFact:
    step_key: str
    generation: int
    is_current: bool
    state: str
    dispatch: DagDispatchFact | None
    budget: DagStepBudgetFact | None
    capability_state: str | None
    lease_state: str | None
    binding_digest: str | None
    context: WorkflowFixedTestContextRecord | None

    @property
    def occupied(self) -> bool:
        # A historical 'released' label is not authenticated stop/release proof.
        return self.dispatch is not None or self.context is not None or self.budget is not None

    @property
    def terminal_proof_present(self) -> bool:
        return self.context is not None and self.context.terminal_proof is not None


@dataclass(frozen=True, slots=True)
class WorkflowFixedTestHistoryObservation:
    scope: DagExecutionScope
    root_budget: DagRootBudgetFact | None
    generations: tuple[FixedTestGenerationFact, ...]
    current_generations: tuple[tuple[str, int], ...]
    active_checks: tuple[DagGenerationRef, ...]

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def release_authorized(self) -> bool:
        return False

    @property
    def settlement_authorized(self) -> bool:
        return False

    @property
    def terminal_receipt_authenticated(self) -> bool:
        return False


class _Reads:
    """Call-local cursors; never change caller factories or transaction state."""

    def __init__(self, connection):
        self.connection, self.cursors = connection, []

    def execute(self, sql: str, parameters=()):
        normalized = sql.lstrip().upper()
        if not normalized.startswith(("SELECT ", "PRAGMA ")) or (
                normalized.startswith("PRAGMA ") and "=" in sql):
            _fail("transaction_invalid")
        if len(self.cursors) >= MAX_HISTORY_QUERIES:
            _fail("limit")
        cursor = self.connection.cursor()
        cursor.row_factory = sqlite3.Row
        self.cursors.append(cursor)
        return cursor.execute(sql, parameters)

    def close(self):
        for cursor in reversed(self.cursors):
            cursor.close()

def _fail(suffix="conflict"):
    raise WorkflowFixedTestHistoryError("workflow_fixed_test_history_" + suffix)


def _bounded(reader, sql, parameters=(), maximum=MAX_HISTORY_ROWS):
    rows = reader.execute(sql + " LIMIT ?", (*parameters, maximum + 1)).fetchall()
    if len(rows) > maximum:
        _fail("limit")
    return rows


def _text_expr(name, maximum=128, *, nullable=False):
    prefix = f'WHEN "{name}" IS NULL THEN NULL ' if nullable else ""
    # Invalid non-null values stay distinguishable from nullable absence.
    return (f'CASE {prefix}WHEN typeof("{name}")=\'text\' AND '
            f'length(CAST("{name}" AS BLOB)) BETWEEN 1 AND {maximum} '
            f'THEN CAST("{name}" AS BLOB) ELSE X\'FF\' END AS "{name}"')


def _blob_expr(name, maximum=65536, *, nullable=False):
    prefix = f'WHEN "{name}" IS NULL THEN NULL ' if nullable else ""
    return (f'CASE {prefix}WHEN typeof("{name}")=\'blob\' AND length("{name}") '
            f'BETWEEN 1 AND {maximum} THEN "{name}" ELSE X\'FF\' END AS "{name}"')


def _integer_expr(name, *, nullable=False):
    prefix = f'WHEN "{name}" IS NULL THEN NULL ' if nullable else ""
    return f'CASE {prefix}WHEN typeof("{name}")=\'integer\' THEN "{name}" ELSE -1 END AS "{name}"'


def _number_expr(name):
    return (f'CASE WHEN "{name}" IS NULL THEN NULL WHEN typeof("{name}") IN (\'integer\',\'real\') '
            f'AND "{name}" BETWEEN 0 AND 253402300799 THEN "{name}" ELSE -1 END AS "{name}"')


def _decode(value):
    if type(value) is not bytes:
        _fail()
    return value.decode("utf-8", errors="strict")


def _int(value, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_SAFE_INTEGER:
        _fail()
    return value


def _scope(row, scope):
    if tuple(_decode(row[name]) for name in _SCOPE) != (scope.owner_id, scope.workspace_id, scope.workflow_id):
        _fail("scope_conflict")


def _key(row, scope):
    _scope(row, scope)
    key = (_decode(row["step_key"]), _int(row["generation"], 1))
    validate_reference(key[0])
    return key


def _guard(reader, repository):
    connection = reader.connection
    if (type(repository) is not WorkflowRepository or type(connection) is not sqlite3.Connection
            or not connection.in_transaction or connection.text_factory is not str):
        _fail("transaction_invalid")
    databases = reader.execute("PRAGMA database_list").fetchall()
    main = [row[2] for row in databases if row[1] == "main"]
    fk = reader.execute("PRAGMA foreign_keys").fetchone()
    query_only = reader.execute("PRAGMA query_only").fetchone()
    if (len(main) != 1 or not main[0] or Path(main[0]).resolve() != repository.db_path
            or {row[1] for row in databases} != {"main"} or fk is None or tuple(fk) != (1,)
            or query_only is None or tuple(query_only) != (0,)):
        _fail("transaction_invalid")


def _run(reader, owner, workspace, workflow, expected_revision):
    projection = [_text_expr(name, 128) for name in _SCOPE]
    projection += [_blob_expr("definition_snapshot"), _text_expr("definition_digest", 64),
                   _integer_expr("revision"), _integer_expr("workflow_definition_version")]
    rows = _bounded(reader, "SELECT " + ",".join(projection)
                    + " FROM main.workflow_runs WHERE workflow_id=?", (workflow,), 1)
    if len(rows) != 1:
        _fail("workflow_missing")
    row = rows[0]
    scope = DagExecutionScope(owner, workspace, workflow, _decode(row["definition_digest"]), _int(row["revision"], 1))
    _scope(row, scope)
    if expected_revision != scope.workflow_revision:
        _fail("revision_conflict")
    definition = parse_dag_definition(row["definition_snapshot"])
    if (row["workflow_definition_version"] != 2 or definition.snapshot != row["definition_snapshot"]
            or hashlib.sha256(definition.snapshot).hexdigest() != scope.definition_digest):
        _fail("workflow_conflict")
    return scope, definition


def _steps(reader, scope):
    nullable = ("resolved_digest", "target_key", "subject_digest", "reason_code")
    projection = [_text_expr(name) for name in (*_KEYS, "kind", "state", "validation_state")]
    projection += [_text_expr(name, nullable=True) for name in nullable]
    projection += [_integer_expr(name) for name in ("generation", "position", "is_current")]
    projection += [_blob_expr("contract_snapshot"), _blob_expr("resolved_snapshot", nullable=True),
                   _number_expr("active_deadline"), _number_expr("wait_deadline")]
    rows = _bounded(reader, "SELECT " + ",".join(projection)
                    + " FROM main.workflow_steps WHERE workflow_id=? ORDER BY step_key,generation", (scope.workflow_id,))
    generations = []
    for row in rows:
        key = _key(row, scope)
        if row["is_current"] not in (0, 1):
            _fail("step_conflict")
        step = WorkflowStepRecord(*key, *(_decode(row[name]) for name in ("kind", "state")),
            row["resolved_snapshot"], *(_decode(row[name]) if row[name] is not None else None
                for name in ("resolved_digest", "target_key")), _decode(row["validation_state"]),
            *(_decode(row[name]) if row[name] is not None else None for name in ("subject_digest", "reason_code")),
            active_deadline=row["active_deadline"], wait_deadline=row["wait_deadline"],
            contract_snapshot=row["contract_snapshot"])
        generations.append(DagGenerationRow(DagGenerationRef(scope.owner_id, scope.workspace_id,
            scope.workflow_id, *key), _int(row["position"]), row["is_current"] == 1, step))
    return tuple(generations)


def _scoped_rows(reader, table, scope, *, texts=(), nullable_texts=(), integers=(), nullable_ints=(), blobs=(), maximum=MAX_HISTORY_ROWS):
    projection = [_text_expr(name) for name in _KEYS]
    projection += [_integer_expr("generation")]
    projection += [_text_expr(name) for name in texts]
    projection += [_text_expr(name, nullable=True) for name in nullable_texts]
    projection += [_integer_expr(name) for name in integers]
    projection += [_integer_expr(name, nullable=True) for name in nullable_ints]
    projection += [_blob_expr(name) for name in blobs]
    rows = _bounded(reader, "SELECT " + ",".join(projection) + f" FROM main.{table} "
        "WHERE workflow_id=? ORDER BY step_key,generation", (scope.workflow_id,), maximum)
    result = {}
    for row in rows:
        key = _key(row, scope)
        if key in result:
            _fail("duplicate")
        result[key] = row
    return result


def _root(reader, scope):
    projection = [_text_expr(name) for name in (*_SCOPE, "settlement")]
    projection += [_integer_expr(name) for name in ("max_tokens", "max_requests", "charged_tokens", "charged_requests")]
    rows = _bounded(reader, "SELECT " + ",".join(projection)
        + " FROM main.workflow_dag_root_reservations WHERE workflow_id=?", (scope.workflow_id,), 1)
    if not rows:
        return None
    row = rows[0]
    _scope(row, scope)
    return DagRootBudgetFact(*(_int(row[name]) for name in
        ("max_tokens", "max_requests", "charged_tokens", "charged_requests")), _decode(row["settlement"]))


def _contexts(reader, scope):
    # Reuse the leaf's exact record/qualification/command parser after the
    # transaction and physical schema guards above. Passing its parser this
    # guarded reader counts every internal identity query in the same budget.
    projection = [_text_expr(name) for name in _KEYS] + [_integer_expr("generation")]
    projection += [_text_expr(name, 64) for name in ("dispatch_token", "context_digest",
        "physical_resource_key", "qualification_digest")]
    projection += [_text_expr("command_id"), _blob_expr("context_snapshot"), _blob_expr("qualification_snapshot"),
        _blob_expr("terminal_proof_snapshot", 8192, nullable=True),
        _text_expr("terminal_proof_digest", 64, nullable=True)]
    rows = _bounded(reader, "SELECT " + ",".join(projection)
        + " FROM main.workflow_fixed_test_contexts WHERE workflow_id=? ORDER BY step_key,generation",
        (scope.workflow_id,))
    catalog = _read_catalog(reader)
    return tuple(_parse_record(reader, row, catalog) for row in rows)


def _audit_related(reader, scope, generations, budgets, definition):
    """Workflow-id-only reads deliberately expose wrong-owner/orphan rows."""
    for table in ("workflow_artifact_refs", "workflow_evidence"):
        projection = [_text_expr(name) for name in _KEYS] + [_integer_expr("generation")]
        rows = _bounded(reader, "SELECT " + ",".join(projection)
            + f" FROM main.{table} WHERE workflow_id=? ORDER BY step_key,generation", (scope.workflow_id,))
        for row in rows:
            if _key(row, scope) not in generations:
                _fail("orphan")
    projection = [_text_expr(name) for name in ("owner_id", "workflow_id", "step_key")]
    projection += [_integer_expr(name) for name in ("generation", "active", "service_sequence")]
    checks = _bounded(reader, "SELECT " + ",".join(projection)
        + " FROM main.workflow_budget_checks WHERE workflow_id=? ORDER BY step_key,generation", (scope.workflow_id,))
    active = []
    seen_checks = set()
    for row in checks:
        key = (_decode(row["step_key"]), _int(row["generation"], 1))
        if (_decode(row["owner_id"]), _decode(row["workflow_id"])) != (scope.owner_id, scope.workflow_id):
            _fail("scope_conflict")
        if key in seen_checks:
            _fail("duplicate")
        seen_checks.add(key)
        if key not in budgets or row["active"] not in (0, 1):
            _fail("budget_check_conflict")
        _int(row["service_sequence"])
        if row["active"] == 1:
            active.append(DagGenerationRef(scope.owner_id, scope.workspace_id, scope.workflow_id, *key))
    edges = _bounded(reader, "SELECT " + ",".join([_text_expr(name) for name in
        (*_SCOPE, "consumer_step", "producer_step", "definition_digest")]
        + [_integer_expr(name) for name in ("consumer_generation", "producer_generation")])
        + " FROM main.workflow_dag_edges WHERE workflow_id=? ORDER BY consumer_step,consumer_generation,producer_step",
        (scope.workflow_id,), MAX_HISTORY_EDGES)
    edges_by_consumer = {}
    for row in edges:
        _scope(row, scope)
        consumer = (_decode(row["consumer_step"]), _int(row["consumer_generation"], 1))
        producer = (_decode(row["producer_step"]), _int(row["producer_generation"], 1))
        if consumer not in generations or producer not in generations or _decode(row["definition_digest"]) != scope.definition_digest:
            _fail("edge_conflict")
        if producer[0] not in dag_ancestors(definition, consumer[0]):
            _fail("edge_conflict")
        retained = edges_by_consumer.setdefault(consumer, {})
        if producer[0] in retained:
            _fail("edge_conflict")
        retained[producer[0]] = producer[1]
    # Preparation freezes every transitive ancestor generation as one edge
    # set. An absent edge set must not make a resolved consumer appear closed.
    for key, generation in generations.items():
        expected = set(dag_ancestors(definition, key[0])) if generation.step.resolved_snapshot is not None else set()
        if set(edges_by_consumer.get(key, {})) != expected:
            _fail("edge_conflict")
    return tuple(active), edges_by_consumer


def read_fixed_test_history(connection: sqlite3.Connection, *, repository: WorkflowRepository,
        owner_id: str, workspace_id: str, workflow_id: str,
        expected_revision: int) -> WorkflowFixedTestHistoryObservation:
    """Validate a bounded structural inventory; never authorize backup or execution."""
    reader = _Reads(connection)
    try:
        for value in (owner_id, workspace_id, workflow_id):
            validate_reference(value)
        _int(expected_revision, 1)
        _guard(reader, repository)
        schema = inspect_schema(reader)
        if (schema is None or schema["minimum_reader_version"] not in (21, 22, 23, 24)
                or not inspect_catalog_schema(reader)):
            _fail("schema_unavailable")
        scope, definition = _run(reader, owner_id, workspace_id, workflow_id, expected_revision)
        generation_rows = _steps(reader, scope)
        generations = {(row.identity.step_key, row.identity.generation): row for row in generation_rows}
        dispatch_rows = _scoped_rows(reader, "workflow_dispatches", scope,
            texts=("token", "payload_hash", "stage", "target_key"),
            nullable_texts=("binding_kind", "binding_id", "binding_run_id"))
        budget_rows = _scoped_rows(reader, "workflow_budget_reservations", scope,
            texts=("settlement",), integers=("reserved_tokens", "reserved_requests"),
            nullable_ints=("charged_tokens", "charged_requests"), nullable_texts=("child_request_id",))
        capability_rows = _scoped_rows(reader, "capability_reservations", scope,
            texts=("state", "target_key"), nullable_texts=("release_evidence_digest",))
        binding_rows = _scoped_rows(reader, "capability_step_bindings", scope,
            texts=("node_id", "digest"), blobs=("snapshot", "requirements_snapshot"),
            integers=("memory_bytes", "disk_bytes", "admission_revision"))
        lease_rows = _scoped_rows(reader, "workflow_dag_writer_leases", scope,
            texts=("state", "dispatch_token", "writer_ref_id"), integers=("writer_ref_revision",))
        context_keys = _scoped_rows(reader, "workflow_fixed_test_contexts", scope)
        sets = [set(rows) for rows in (dispatch_rows, budget_rows, capability_rows, binding_rows, lease_rows, context_keys)]
        if any(keys != sets[0] for keys in sets[1:]) or not sets[0].issubset(generations):
            _fail("footprint_conflict")
        records = _contexts(reader, scope)
        contexts = {(record.step_key, record.generation): record for record in records}
        if set(contexts) != sets[0] or len(contexts) != len(records):
            _fail("context_conflict")
        dispatches, budgets = [], []
        for key, row in dispatch_rows.items():
            token, payload, target, stage = (_decode(row[name]) for name in ("token", "payload_hash", "target_key", "stage"))
            binding = None
            if row["binding_kind"] is not None or row["binding_id"] is not None or row["binding_run_id"] is not None:
                binding = ExecutionBinding(owner_id, workspace_id, target, token, payload,
                    _decode(row["binding_kind"]), _decode(row["binding_id"]),
                    _decode(row["binding_run_id"]) if row["binding_run_id"] is not None else None)
            if binding is not None and (binding.kind, binding.execution_id, binding.run_id) != (
                    "external", remote_test_command_id(token), None):
                _fail("dispatch_conflict")
            dispatches.append(DagDispatchFact(*key, token, payload, stage, target, binding))
            raw = budget_rows[key]
            budget = DagStepBudgetFact(*key, generations[key].is_current,
                _int(raw["reserved_tokens"]), _int(raw["reserved_requests"]), _decode(raw["settlement"]),
                _int(raw["charged_tokens"]) if raw["charged_tokens"] is not None else None,
                _int(raw["charged_requests"]) if raw["charged_requests"] is not None else None,
                _decode(raw["child_request_id"]) if raw["child_request_id"] is not None else None)
            budgets.append(budget)
        root = _root(reader, scope)
        active, edges_by_consumer = _audit_related(reader, scope, generations, budget_rows, definition)
        stages = {(row.step_key, row.generation): row.stage for row in dispatches}
        generation_rows = tuple(replace(row, step=replace(row.step,
            dispatch_stage=stages.get((row.identity.step_key, row.identity.generation)))) for row in generation_rows)
        # Reuse the exact all-history contract, contiguous generation, current,
        # deterministic dispatch, budget/root arithmetic and footprint validator.
        _validate_inventory(DagBudgetInventory(scope, definition, generation_rows, root,
            tuple(budgets), tuple(dispatches), active))
        declared = {step.step_key: step for step in definition.steps}
        for key, record in contexts.items():
            context, step = record.context, generations[key].step
            contract = parse_contract(step.contract_snapshot)
            capability, lease, stored_binding = capability_rows[key], lease_rows[key], binding_rows[key]
            binding = TargetBinding.from_snapshot(stored_binding["snapshot"])
            requirements = SelectionRequirements.from_snapshot(stored_binding["requirements_snapshot"])
            declared_step = declared[key[0]]
            resolved = parse_resolved(step.resolved_snapshot)
            source_input = context.source_input
            original_source = next((item for item in contract.input_refs if item.ref_key == source_input.ref_key), None)
            resolved_source = next((item for item in resolved.contract.input_refs if item.ref_key == source_input.ref_key), None)
            expected_pins = ()
            if original_source is not None and type(original_source.reference) is PriorOutputReference:
                prior = original_source.reference
                producer_generation = edges_by_consumer.get(key, {}).get(prior.step_key)
                if producer_generation is None or resolved_source is None:
                    _fail("context_association_conflict")
                from fleet_core.workflow.dag_resolver import DagProducerPin
                expected_pins = (DagProducerPin(source_input.ref_key, prior.step_key, producer_generation,
                    prior.output_key, resolved_source.reference),)
            if (original_source is None or resolved_source is None
                    or resolved_source.reference != source_input.reference
                    or context.producer_pins != expected_pins):
                _fail("context_association_conflict")
            release_evidence = capability["release_evidence_digest"]
            if release_evidence is not None:
                value = _decode(release_evidence)
                if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
                    _fail("context_association_conflict")
            if (declared_step.kind != "validation" or type(declared_step.isolation) is not IsolatedWriterIsolation
                    or context.definition_digest != scope.definition_digest
                    or not context.workflow_revision <= context.admission_revision <= scope.workflow_revision
                    or context.resolved_digest != step.resolved_digest or context.node_id != step.target_key
                    or context.dispatch_token != dispatch_rows[key]["token"].decode()
                    or context.dispatch_payload_hash != context.resolved_digest
                    or binding.snapshot != stored_binding["snapshot"]
                    or requirements.snapshot != stored_binding["requirements_snapshot"]
                    or hashlib.sha256(binding.snapshot).hexdigest() != _decode(stored_binding["digest"])
                    or _decode(stored_binding["digest"]) != context.binding_digest
                    or binding.node_id != context.node_id or binding.input_digest != context.resolved_digest
                    or _decode(stored_binding["node_id"]) != context.node_id
                    or stored_binding["admission_revision"] != context.admission_revision
                    or (stored_binding["memory_bytes"], stored_binding["disk_bytes"]) != (binding.memory_bytes, binding.disk_bytes)
                    or (binding.memory_bytes, binding.disk_bytes) != (
                        record.qualification.resource_limits.memory_bytes,
                        record.qualification.resource_limits.disk_bytes)
                    or hashlib.sha256(requirements.snapshot).hexdigest() != binding.requirements_digest
                    or (requirements.owner_id, requirements.workspace_id, requirements.input_digest) != (owner_id, workspace_id, context.resolved_digest)
                    or requirements.template != CatalogRef(definition.template_id, definition.revision)
                    or requirements.owner_role != "operator" or requirements.adapter_id != "fixed-tests"
                    or requirements.capabilities != contract.capability_requirements
                    or requirements.operating_systems != ("linux",) or requirements.architectures != ()
                    or requirements.software != () or requirements.input_aliases != (source_input.ref_key,)
                    or requirements.residency_aliases != ("private",)
                    or (requirements.memory_bytes, requirements.disk_bytes) != (binding.memory_bytes, binding.disk_bytes)
                    or requirements.max_active_seconds != contract.budget.max_active_seconds
                    or requirements.max_active_seconds > record.qualification.resource_limits.timeout_seconds
                    or requirements.result_limit_bytes != 65536
                    or tuple((ref.id, ref.revision) for ref in binding.capabilities) != (("coding.test", 1),)
                    or contract.budget.max_tokens != 0 or contract.budget.max_model_requests != 0
                    or budget_rows[key]["reserved_tokens"] != 0 or budget_rows[key]["reserved_requests"] != 0
                    or budget_rows[key]["child_request_id"] is not None
                    or _decode(capability["target_key"]) != context.node_id
                    or _decode(capability["state"]) not in {"held", "isolated", "released"}
                    or (_decode(capability["state"]) == "released") != (release_evidence is not None)
                    or _decode(lease["state"]) not in {"held", "isolated", "released"}
                    or (_decode(lease["writer_ref_id"]), lease["writer_ref_revision"]) != (
                        declared_step.isolation.workspace_ref.id, declared_step.isolation.workspace_ref.revision)
                    or _decode(lease["dispatch_token"]) != context.dispatch_token):
                _fail("context_association_conflict")
            for reference in binding.capabilities:
                capability_definition_rows = _bounded(reader,
                    "SELECT " + _blob_expr("snapshot") + "," + _text_expr("digest", 64)
                    + " FROM main.capability_definitions WHERE capability_id=? AND revision=?",
                    (reference.id, reference.revision), 1)
                if len(capability_definition_rows) != 1:
                    _fail("context_association_conflict")
                capability_definition = CapabilityDefinition.from_snapshot(capability_definition_rows[0]["snapshot"])
                if (capability_definition.snapshot != capability_definition_rows[0]["snapshot"]
                        or (capability_definition.capability_id, capability_definition.revision)
                        != (reference.id, reference.revision)
                        or capability_definition.digest != reference.definition_digest
                        or _decode(capability_definition_rows[0]["digest"]) != reference.definition_digest):
                    _fail("context_association_conflict")
        dispatch_map = {(row.step_key, row.generation): row for row in dispatches}
        budget_map = {(row.step_key, row.generation): row for row in budgets}
        facts = tuple(FixedTestGenerationFact(row.identity.step_key, row.identity.generation,
            row.is_current, row.step.state, dispatch_map.get(key), budget_map.get(key),
            _decode(capability_rows[key]["state"]) if key in capability_rows else None,
            _decode(lease_rows[key]["state"]) if key in lease_rows else None,
            _decode(binding_rows[key]["digest"]) if key in binding_rows else None, contexts.get(key))
            for row in generation_rows for key in [(row.identity.step_key, row.identity.generation)])
        return WorkflowFixedTestHistoryObservation(scope, root, facts,
            tuple(sorted((row.identity.step_key, row.identity.generation) for row in generation_rows if row.is_current)), active)
    except WorkflowFixedTestHistoryError:
        raise
    except (WorkflowSchemaError, WorkflowValidationError, WorkflowPersistenceError, CapabilityError,
            TypeError, ValueError, AttributeError, KeyError, UnicodeError, OSError, RuntimeError, sqlite3.Error) as exc:
        raise WorkflowFixedTestHistoryError("workflow_fixed_test_history_invalid") from exc
    finally:
        reader.close()


def verify_sequential_history_in_writer(connection: sqlite3.Connection, *,
        repository: WorkflowRepository, owner_id: str, workspace_id: str,
        workflow_id: str, expected_revision: int,
        selected: tuple[str, int] | None = None,
        allow_bound_selected: bool = False) -> WorkflowFixedTestHistoryObservation:
    """Verify preceding occupancy using original authenticated settlement proofs.

    Only reader24 may consume this authority. ``selected`` identifies the sole
    new admission under construction; it never exempts another generation.
    The returned object is the existing structural observation, not a reusable
    permission: every mutation must call this guard in its own writer.
    """
    reader = _Reads(connection)
    try:
        _guard(reader, repository)
        schema = inspect_schema(reader)
    finally:
        reader.close()
    if (type(allow_bound_selected) is not bool
            or selected is not None and (type(selected) is not tuple or len(selected) != 2
                or type(selected[0]) is not str or type(selected[1]) is not int)):
        _fail("sequential_selected_conflict")
    if schema is None or schema["minimum_reader_version"] != 24:
        _fail("sequential_reader24_required")
    history = read_fixed_test_history(connection, repository=repository,
        owner_id=owner_id, workspace_id=workspace_id, workflow_id=workflow_id,
        expected_revision=expected_revision)
    from .workflow_fixed_test_settlement import WorkflowFixedTestSettlement

    settlement = WorkflowFixedTestSettlement(repository)
    selected_seen = selected is None
    for fact in history.generations:
        key = (fact.step_key, fact.generation)
        if key == selected:
            selected_seen = True
            if not fact.occupied:
                if not fact.is_current or fact.state not in {"pending", "waiting_node", "ready"}:
                    _fail("sequential_selected_conflict")
                continue
            states = {"dispatching", "running", "waiting_node", "waiting_external", "unknown", "cancelling"}
            if (not fact.is_current or fact.state not in (states if allow_bound_selected else {"dispatching"})
                    or fact.dispatch is None or fact.dispatch.stage not in (
                        {"intent", "bound", "unknown"} if allow_bound_selected else {"intent"})
                    or fact.context is None or fact.context.terminal_proof is not None):
                _fail("sequential_selected_conflict")
            continue
        if not fact.occupied:
            continue
        if (fact.context is None or fact.context.terminal_proof is None
                or fact.budget is None or fact.budget.settlement != "settled"
                or fact.capability_state != "released" or fact.lease_state != "released"):
            _fail("sequential_history_occupied")
        settlement.verify_released_in_writer(connection, owner_id=owner_id,
            workflow_id=workflow_id, step_key=fact.step_key, generation=fact.generation)
    if not selected_seen:
        _fail("sequential_selected_missing")
    if selected is not None:
        facts_by_key = {(fact.step_key, fact.generation): fact for fact in history.generations}
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            edges = cursor.execute("SELECT producer_step,producer_generation FROM main.workflow_dag_edges "
                "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND consumer_step=? "
                "AND consumer_generation=? LIMIT ?",
                (owner_id, workspace_id, workflow_id, *selected, MAX_HISTORY_EDGES + 1)).fetchall()
            if len(edges) > MAX_HISTORY_EDGES:
                _fail("limit")
            for key in edges:
                ancestor = facts_by_key.get(key)
                if (ancestor is None or not ancestor.is_current or ancestor.state != "succeeded"
                        or not ancestor.occupied or not ancestor.terminal_proof_present):
                    _fail("sequential_ancestor_unverified")
        finally:
            cursor.close()
    if history.root_budget is not None and not any(
            fact.occupied for fact in history.generations):
        _fail("sequential_root_orphaned")
    return history


__all__ = ["MAX_HISTORY_ROWS", "FixedTestGenerationFact", "WorkflowFixedTestHistoryError",
           "WorkflowFixedTestHistoryObservation", "read_fixed_test_history",
           "verify_sequential_history_in_writer"]
