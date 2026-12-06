"""Same-connection, read-only DAG budget precheck participant."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from fleet_core.workflow.dag import parse_dag_definition
from hub.domain.workflow_dag_budget import (
    MAX_SAFE_INTEGER,
    DagBudgetDecision,
    DagBudgetInventory,
    project_dag_budget,
)
from hub.domain.workflow_dag_execution_facts import (
    MAX_BUDGET_RESERVATIONS,
    DagDispatchFact,
    DagExecutionScope,
    DagRootBudgetFact,
    DagStepBudgetFact,
)
from hub.domain.workflow_dag_preparation import DagGenerationRef, DagGenerationRow
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_records import WorkflowStepRecord
from hub.infrastructure.workflow_schema import inspect_schema

from .workflow_repository import WorkflowRepository, WorkflowRepositoryError


class WorkflowDagBudgetReader:
    """Read original budget/history facts; never open or write a transaction."""

    def __init__(self, repository: WorkflowRepository) -> None:
        self.repository = repository

    def precheck(
        self, owner: str, workflow: str, *, step_key: str, generation: int,
        reserve_tokens: int, reserve_requests: int, connection: sqlite3.Connection,
    ) -> DagBudgetDecision:
        """Consume a caller-owned original writer; this is not admission."""
        if type(owner) is not str or type(workflow) is not str:
            raise WorkflowRepositoryError("dag_budget_candidate_invalid")
        try:
            self._check_connection(connection)
            inventory = self._inventory(connection, owner, workflow)
            return project_dag_budget(
                inventory, step_key=step_key, generation=generation,
                reserve_tokens=reserve_tokens, reserve_requests=reserve_requests,
            )
        except WorkflowRepositoryError:
            raise
        except WorkflowValidationError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except sqlite3.Error as exc:
            raise WorkflowRepositoryError("dag_budget_store") from exc

    def _check_connection(self, connection: sqlite3.Connection) -> None:
        if (not isinstance(connection, sqlite3.Connection) or not connection.in_transaction
                or connection.row_factory not in (None, sqlite3.Row)
                or connection.text_factory is not str):
            raise WorkflowRepositoryError("dag_budget_transaction_invalid")
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            databases = cursor.execute("PRAGMA database_list").fetchall()
            main = [row[2] for row in databases if row[1] == "main"]
            attached = {row[1] for row in databases}
            fk = cursor.execute("PRAGMA foreign_keys").fetchone()
            query_only = cursor.execute("PRAGMA query_only").fetchone()
            # Querying temp.sqlite_master itself materializes SQLite's TEMP
            # namespace. Require the original-main writer without creating or
            # inspecting another namespace as an observation side effect.
            if (len(main) != 1 or Path(main[0]).resolve() != self.repository.db_path
                    or attached != {"main"} or fk != (1,) or query_only != (0,)):
                raise WorkflowRepositoryError("dag_budget_transaction_invalid")
        except (OSError, RuntimeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_budget_transaction_invalid") from exc
        finally:
            cursor.close()

    @staticmethod
    def _bounded(connection, sql, parameters, maximum):
        cursor = connection.cursor()
        try:
            rows = cursor.execute(sql + " LIMIT ?", (*parameters, maximum + 1)).fetchall()
            if len(rows) > maximum:
                raise WorkflowRepositoryError("dag_budget_inventory_limit")
            return rows
        finally:
            cursor.close()

    def _inventory(self, connection: sqlite3.Connection, owner: str, workflow: str) -> DagBudgetInventory:
        schema = inspect_schema(connection)
        if schema is None or schema.get("minimum_reader_version") not in (18, 19, 20, 21, 22, 23, 24):
            raise WorkflowRepositoryError("workflow_routing_required")
        run_cursor = connection.cursor()
        try:
            runs = run_cursor.execute(
                "SELECT workflow_id,owner_id,workspace_id,definition_snapshot,definition_digest,revision "
                "FROM workflow_runs WHERE owner_id=? AND workflow_id=? LIMIT 2", (owner, workflow)
            ).fetchall()
        finally:
            run_cursor.close()
        if not runs:
            raise WorkflowRepositoryError("workflow_not_found")
        if len(runs) != 1:
            raise WorkflowRepositoryError("dag_budget_inventory_invalid")
        raw = runs[0]
        try:
            definition = parse_dag_definition(bytes(raw[3]))
        except (TypeError, ValueError, WorkflowValidationError) as exc:
            raise WorkflowRepositoryError("dag_budget_inventory_invalid") from exc
        if type(raw[4]) is not str or type(raw[5]) is not int:
            raise WorkflowRepositoryError("dag_budget_inventory_invalid")
        scope = DagExecutionScope(raw[1], raw[2], raw[0], raw[4], raw[5])
        step_rows = self._bounded(
            connection,
            "SELECT owner_id,workspace_id,workflow_id,step_key,generation,position,kind,is_current,state,"
            "resolved_snapshot,resolved_digest,target_key,validation_state,subject_digest,reason_code,"
            "active_deadline,wait_deadline,contract_snapshot FROM workflow_steps "
            "WHERE owner_id=? AND workflow_id=? ORDER BY step_key,generation",
            (owner, workflow), MAX_BUDGET_RESERVATIONS,
        )
        generations = []
        for row in step_rows:
            if (row[0], row[1], row[2]) != (scope.owner_id, scope.workspace_id, scope.workflow_id):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            if type(row[7]) is not int or row[7] not in (0, 1):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            try:
                step = WorkflowStepRecord(
                    row[3], row[4], row[6], row[8], row[9], row[10], row[11],
                    row[12], row[13], row[14], active_deadline=row[15],
                    wait_deadline=row[16], contract_snapshot=row[17],
                )
                identity = DagGenerationRef(scope.owner_id, row[1], scope.workflow_id, row[3], row[4])
            except (TypeError, ValueError):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid") from None
            generations.append(DagGenerationRow(identity, row[5], row[7] == 1, step))
        roots = self._bounded(
            connection,
            "SELECT owner_id,workspace_id,workflow_id,max_tokens,max_requests,charged_tokens,"
            "charged_requests,settlement FROM workflow_dag_root_reservations "
            "WHERE owner_id=? AND workflow_id=?",
            (owner, workflow), 1,
        )
        root = None
        if roots:
            row = roots[0]
            if (row[0], row[1], row[2]) != (scope.owner_id, scope.workspace_id, scope.workflow_id):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            root = DagRootBudgetFact(*(row[index] for index in range(3, 8)))
        budget_rows = self._bounded(
            connection,
            "SELECT owner_id,workspace_id,workflow_id,step_key,generation,reserved_tokens,"
            "reserved_requests,settlement,charged_tokens,charged_requests,child_request_id "
            "FROM workflow_budget_reservations WHERE owner_id=? AND workflow_id=? "
            "ORDER BY step_key,generation",
            (owner, workflow), MAX_BUDGET_RESERVATIONS,
        )
        generation_map = {(row.identity.step_key, row.identity.generation): row for row in generations}
        budgets_list = []
        for row in budget_rows:
            if (row[0], row[1], row[2]) != (scope.owner_id, scope.workspace_id, scope.workflow_id):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            key = (row[3], row[4])
            if key not in generation_map:
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            budgets_list.append(DagStepBudgetFact(
                row[3], row[4], generation_map[key].is_current, row[5], row[6], row[7], row[8], row[9], row[10]
            ))
        budgets = tuple(budgets_list)
        dispatch_rows = self._bounded(
            connection,
            "SELECT owner_id,workspace_id,workflow_id,step_key,generation,token,payload_hash,stage,"
            "target_key,binding_kind,binding_id,binding_run_id FROM workflow_dispatches "
            "WHERE owner_id=? AND workflow_id=? ORDER BY step_key,generation",
            (owner, workflow), MAX_BUDGET_RESERVATIONS,
        )
        dispatches = []
        for row in dispatch_rows:
            if (row[0], row[1], row[2]) != (scope.owner_id, scope.workspace_id, scope.workflow_id):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            binding = None
            if any(row[index] is not None for index in (9, 10, 11)):
                if row[9] is None or row[10] is None:
                    raise WorkflowRepositoryError("dag_budget_inventory_invalid")
                binding = ExecutionBinding(scope.owner_id, scope.workspace_id, row[8], row[5], row[6], row[9], row[10], row[11])
            dispatches.append(DagDispatchFact(row[3], row[4], row[5], row[6], row[7], row[8], binding))
        stages = {(item.step_key, item.generation): item.stage for item in dispatches}
        generations = [replace(row, step=replace(row.step, dispatch_stage=stages.get(
            (row.identity.step_key, row.identity.generation)))) for row in generations]
        checks = self._bounded(
            connection,
            "SELECT step_key,generation,active,service_sequence FROM workflow_budget_checks WHERE owner_id=? AND workflow_id=? "
            "ORDER BY step_key,generation",
            (owner, workflow), MAX_BUDGET_RESERVATIONS,
        )
        budget_keys = {(row.step_key, row.generation) for row in budgets}
        active_checks_list = []
        for row in checks:
            if (type(row[0]) is not str or type(row[1]) is not int
                    or not 1 <= row[1] <= MAX_SAFE_INTEGER or (row[0], row[1]) not in budget_keys
                    or type(row[2]) is not int or row[2] not in (0, 1)
                    or type(row[3]) is not int or not 0 <= row[3] <= MAX_SAFE_INTEGER):
                raise WorkflowRepositoryError("dag_budget_inventory_invalid")
            if row[2] == 1:
                active_checks_list.append(DagGenerationRef(scope.owner_id, scope.workspace_id, scope.workflow_id, row[0], row[1]))
        active_checks = tuple(active_checks_list)
        return DagBudgetInventory(scope, definition, tuple(generations), root, budgets, tuple(dispatches), active_checks)
