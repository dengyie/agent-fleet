"""Bounded schema-2 execution facts from the original repository connection."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from fleet_core.workflow.contract import parse_contract, rebind_contract
from fleet_core.workflow.dag import parse_dag_definition
from fleet_core.workflow.dag_resolver import _typed_equal
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_contract_types import ArtifactReference
from hub.domain.workflow_dag_execution_facts import (
    MAX_BUDGET_RESERVATIONS,
    MAX_CURRENT_STEPS,
    MAX_DISPATCHES,
    MAX_EVIDENCE,
    MAX_OUTPUTS,
    DagArtifactOutputFact,
    DagCodePublicationOutputFact,
    DagDispatchFact,
    DagEvidenceFact,
    DagExecutionFacts,
    DagExecutionScope,
    DagRootBudgetFact,
    DagStepBudgetFact,
    validate_execution_facts,
)
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_records import WorkflowRecord, WorkflowStepRecord

from .workflow_repository import WorkflowRepository, WorkflowRepositoryError
from .workflow_schema import WorkflowSchemaError, inspect_schema


class _ReadCursors:
    """Own cursors for this call, including the existing schema inspectors'."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.cursors: list[sqlite3.Cursor] = []

    def execute(self, sql: str, parameters=()) -> sqlite3.Cursor:
        normalized = sql.lstrip().upper()
        if not normalized.startswith(("SELECT ", "PRAGMA ")) or (normalized.startswith("PRAGMA ") and "=" in sql):
            raise WorkflowRepositoryError("dag_execution_transaction_invalid")
        cursor = self.connection.cursor()
        self.cursors.append(cursor)
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters)

    def close(self) -> None:
        for cursor in reversed(self.cursors):
            cursor.close()
        self.cursors.clear()


def _invalid() -> WorkflowRepositoryError:
    return WorkflowRepositoryError("dag_execution_facts_invalid")


def _bounded(reader: _ReadCursors, sql: str, parameters: tuple, maximum: int):
    rows = reader.execute(sql + " LIMIT ?", (*parameters, maximum + 1)).fetchall()
    if len(rows) > maximum:
        raise WorkflowRepositoryError("dag_execution_fact_limit")
    return rows


def _scope(row: sqlite3.Row, scope: DagExecutionScope) -> None:
    if any(type(row[name]) is not str for name in ("owner_id", "workspace_id", "workflow_id")) or (
            row["owner_id"], row["workspace_id"], row["workflow_id"]) != (
            scope.owner_id, scope.workspace_id, scope.workflow_id):
        raise _invalid()


def _association(row: sqlite3.Row, scope: DagExecutionScope) -> None:
    _scope(row, scope)
    if row["step_workspace"] != scope.workspace_id or row["step_current"] != 1:
        raise _invalid()


class WorkflowDagExecutionReader:
    """No writes, artifact IO, coordinator hooks, or alternate connections."""

    def __init__(self, repository: WorkflowRepository) -> None:
        if not isinstance(repository, WorkflowRepository):
            raise WorkflowRepositoryError("dag_execution_repository_invalid")
        self.repository = repository

    def read(self, owner_id: str, workflow_id: str, *,
             connection: sqlite3.Connection | None = None) -> DagExecutionFacts:
        from fleet_core.workflow.identity import validate_reference

        try:
            validate_reference(owner_id)
            validate_reference(workflow_id)
            if connection is None:
                with self.repository.transaction(write=False) as owned:
                    return self._read(owned, owner_id, workflow_id)
            return self._read(connection, owner_id, workflow_id)
        except WorkflowSchemaError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except WorkflowValidationError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except sqlite3.Error as exc:
            raise WorkflowRepositoryError("dag_execution_store") from exc

    def _read(self, connection: sqlite3.Connection, owner: str, workflow: str) -> DagExecutionFacts:
        if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
            raise WorkflowRepositoryError("dag_execution_transaction_invalid")
        reader = _ReadCursors(connection)
        try:
            databases = reader.execute("PRAGMA database_list").fetchall()
            main = [row[2] for row in databases if row[1] == "main"]
            attached = {row[1] for row in databases}
            foreign_keys = reader.execute("PRAGMA foreign_keys").fetchone()
            if (len(main) != 1 or Path(main[0]).resolve() != self.repository.db_path
                    or attached - {"main", "temp"} or foreign_keys is None or foreign_keys[0] != 1):
                raise WorkflowRepositoryError("dag_execution_transaction_invalid")
            if "temp" in attached and reader.execute("SELECT 1 FROM temp.sqlite_master LIMIT 1").fetchone() is not None:
                raise WorkflowRepositoryError("dag_execution_transaction_invalid")
            schema = inspect_schema(reader)
            if schema is None or schema["minimum_reader_version"] not in (18, 19, 20, 21, 22, 23, 24):
                raise WorkflowRepositoryError("workflow_routing_required")
            run_rows = _bounded(reader, "SELECT workflow_id,owner_id,workspace_id,definition_snapshot,definition_digest,"
                "execution_state,validation_state,acceptance_state,revision,cancel_requested,pause_requested,next_poll_at,"
                "created_at,updated_at,reason_code,workflow_definition_version,event_sequence FROM workflow_runs "
                "WHERE owner_id=? AND workflow_id=?", (owner, workflow), 1)
            if not run_rows:
                raise WorkflowRepositoryError("workflow_not_found")
            raw = run_rows[0]
            if type(raw["workflow_definition_version"]) is not int or raw["workflow_definition_version"] != 2:
                raise WorkflowRepositoryError("workflow_schema_unsupported")
            for name in ("cancel_requested", "pause_requested"):
                if type(raw[name]) is not int or raw[name] not in (0, 1):
                    raise _invalid()
            if type(raw["definition_snapshot"]) is not bytes:
                raise _invalid()
            definition = parse_dag_definition(raw["definition_snapshot"])
            run = WorkflowRecord(*(raw[name] for name in ("workflow_id", "owner_id", "workspace_id", "definition_snapshot",
                "definition_digest", "execution_state", "validation_state", "acceptance_state", "revision")),
                bool(raw["cancel_requested"]), bool(raw["pause_requested"]),
                *(raw[name] for name in ("next_poll_at", "created_at", "updated_at", "reason_code", "workflow_definition_version")))
            scope = DagExecutionScope(run.owner_id, run.workspace_id, run.workflow_id, run.definition_digest, run.revision)
            parameters = (owner, workflow)
            step_rows = _bounded(reader, "SELECT * FROM workflow_steps WHERE owner_id=? AND workflow_id=? "
                                 "AND is_current<>0 ORDER BY position", parameters, MAX_CURRENT_STEPS)
            if len(step_rows) != len(definition.steps):
                raise _invalid()
            steps = []
            for position, (row, declared) in enumerate(zip(step_rows, definition.steps)):
                _scope(row, scope)
                if (type(row["position"]) is not int or row["position"] != position
                        or row["step_key"] != declared.step_key or type(row["is_current"]) is not int or row["is_current"] != 1):
                    raise _invalid()
                steps.append(WorkflowStepRecord(*(row[name] for name in ("step_key", "generation", "kind", "state",
                    "resolved_snapshot", "resolved_digest", "target_key", "validation_state", "subject_digest", "reason_code")),
                    active_deadline=row["active_deadline"], wait_deadline=row["wait_deadline"], contract_snapshot=row["contract_snapshot"]))

            # Join by immutable row identity, then explicitly check workspace.
            # A full-scope inner join would silently hide corrupted associations.
            join = (" LEFT JOIN workflow_steps s ON s.owner_id=a.owner_id AND s.workflow_id=a.workflow_id "
                    "AND s.step_key=a.step_key AND s.generation=a.generation ")
            suffix = " WHERE a.owner_id=? AND a.workflow_id=? AND (s.is_current<>0 OR s.step_key IS NULL) "
            evidence_rows = _bounded(reader, "SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current "
                "FROM workflow_evidence a" + join + "WHERE a.owner_id=? AND a.workflow_id=? "
                "AND a.is_current<>0 ORDER BY a.step_key,a.generation,a.evidence_key",
                parameters, MAX_EVIDENCE)
            evidence = []
            for row in evidence_rows:
                _association(row, scope)
                if type(row["is_current"]) is not int or row["is_current"] != 1:
                    raise _invalid()
                evidence.append(DagEvidenceFact(row["step_key"], row["generation"], ValidationEvidence(
                    row["evidence_key"], row["validator_ref"], row["subject_digest"], row["result"]), row["source"],
                    ArtifactReference(row["report_artifact_id"], row["report_hash"], row["report_size"]), row["content_digest"]))
            output_rows = _bounded(reader, "SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current,"
                "s.state AS step_state FROM workflow_artifact_refs a" + join + suffix +
                "AND (lower(substr(a.output_key,1,7))='output:' COLLATE BINARY OR typeof(a.output_key)<>'text') "
                "ORDER BY a.step_key,a.generation,a.output_key", parameters, MAX_OUTPUTS)
            specs = {(item.step_key, spec.output_key): spec for item in definition.steps for spec in item.contract.output_specs}
            outputs = []
            for row in output_rows:
                _association(row, scope)
                if type(row["output_key"]) is not str or not row["output_key"].startswith("output:"):
                    raise _invalid()
                key = row["output_key"][7:]
                spec = specs.get((row["step_key"], key))
                if spec is None:
                    raise _invalid()
                kind = DagCodePublicationOutputFact if spec.kind == "code_revision" else DagArtifactOutputFact
                outputs.append(kind(row["step_key"], row["generation"], key, row["step_state"],
                    ArtifactReference(row["artifact_id"], row["sha256"], row["size"])))
            dispatch_rows = _bounded(reader, "SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current "
                "FROM workflow_dispatches a" + join + suffix + "ORDER BY a.step_key,a.generation", parameters, MAX_DISPATCHES)
            dispatches = []
            for row in dispatch_rows:
                _association(row, scope)
                binding = None
                if any(row[name] is not None for name in ("binding_kind", "binding_id", "binding_run_id")):
                    binding = ExecutionBinding(scope.owner_id, scope.workspace_id, row["target_key"], row["token"],
                        row["payload_hash"], row["binding_kind"], row["binding_id"], row["binding_run_id"])
                dispatches.append(DagDispatchFact(row["step_key"], row["generation"], row["token"], row["payload_hash"],
                    row["stage"], row["target_key"], binding))
            step_map = {item.step_key: item for item in steps}
            evidence_map = {key: [] for key in step_map}
            output_map = {key: [] for key in step_map}
            stage_map = {item.step_key: item.stage for item in dispatches}
            for item in evidence:
                if item.step_key not in evidence_map:
                    raise _invalid()
                evidence_map[item.step_key].append(item.evidence)
            for item in outputs:
                if item.step_key not in output_map:
                    raise _invalid()
                output_map[item.step_key].append(item.output_key)
            steps = tuple(replace(item, evidence=tuple(evidence_map[item.step_key]), output_keys=tuple(output_map[item.step_key]),
                                  dispatch_stage=stage_map.get(item.step_key)) for item in steps)

            roots = _bounded(reader, "SELECT * FROM workflow_dag_root_reservations WHERE owner_id=? AND workflow_id=?",
                             parameters, 1)
            root = None
            if roots:
                row = roots[0]
                _scope(row, scope)
                root = DagRootBudgetFact(*(row[name] for name in ("max_tokens", "max_requests", "charged_tokens",
                                                                  "charged_requests", "settlement")))
            budgets = []
            budget_rows = _bounded(reader, "SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current,"
                "s.contract_snapshot AS step_contract,s.kind AS step_kind,s.position AS step_position "
                "FROM workflow_budget_reservations a" + join +
                "WHERE a.owner_id=? AND a.workflow_id=? ORDER BY a.step_key,a.generation", parameters, MAX_BUDGET_RESERVATIONS)
            positions = {item.step_key: index for index, item in enumerate(definition.steps)}
            declared_steps = {item.step_key: item for item in definition.steps}
            for row in budget_rows:
                _scope(row, scope)
                declared = declared_steps.get(row["step_key"])
                if (declared is None or row["step_workspace"] != scope.workspace_id
                        or type(row["step_current"]) is not int or row["step_current"] not in (0, 1)
                        or row["step_position"] != positions[row["step_key"]] or row["step_kind"] != declared.kind
                        or type(row["step_contract"]) is not bytes):
                    raise _invalid()
                contract = parse_contract(row["step_contract"])
                if (contract.snapshot != row["step_contract"] or
                        not _typed_equal(rebind_contract(declared.contract, contract.input_refs), contract)):
                    raise _invalid()
                budgets.append(DagStepBudgetFact(row["step_key"], row["generation"], bool(row["step_current"]),
                    *(row[name] for name in ("reserved_tokens", "reserved_requests", "settlement", "charged_tokens",
                                            "charged_requests", "child_request_id"))))
            return validate_execution_facts(DagExecutionFacts(scope, run, definition, steps, tuple(evidence), tuple(outputs),
                tuple(dispatches), root, tuple(budgets), raw["event_sequence"], schema["admission_mode"]))
        finally:
            reader.close()
