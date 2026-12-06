"""Budget observation preserves the original writer's connection namespace."""
from __future__ import annotations

import sqlite3

import pytest

from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag_budget import precheck
from tests.test_workflow_dag_execution_reader import stored


def _state(connection):
    cursor = connection.cursor()
    cursor.row_factory = None
    try:
        return (connection.in_transaction, connection.row_factory, connection.text_factory,
                connection.total_changes, tuple(cursor.execute("PRAGMA database_list")),
                cursor.execute("PRAGMA foreign_keys").fetchone(),
                cursor.execute("PRAGMA query_only").fetchone())
    finally:
        cursor.close()


@pytest.mark.parametrize("factory", [sqlite3.Row, None])
def test_budget_precheck_does_not_materialize_temp_namespace(tmp_path, factory):
    repository, run, _ = stored(tmp_path, 1)
    with repository.transaction() as connection:
        connection.row_factory = factory
        before = _state(connection)
        trace = []
        connection.set_trace_callback(trace.append)

        result = precheck(WorkflowDagBudgetReader(repository), run, connection)

        connection.set_trace_callback(None)
        assert result.first_root and result.execution_authorized is False
        assert _state(connection) == before
        assert not any("temp.sqlite" in sql.lower() for sql in trace)


@pytest.mark.parametrize("mutation", ["row-factory", "text-factory", "empty-temp"])
def test_budget_precheck_rejects_incompatible_factories_and_namespace_without_changes(tmp_path, mutation):
    repository, run, _ = stored(tmp_path, 1)
    with repository.transaction() as connection:
        if mutation == "row-factory":
            connection.row_factory = lambda *_args: pytest.fail("caller row factory invoked")
        elif mutation == "text-factory":
            connection.text_factory = bytes
        else:
            # Creating and dropping a TEMP object retains SQLite's namespace.
            connection.execute("CREATE TEMP TABLE budget_probe(value)")
            connection.execute("DROP TABLE temp.budget_probe")
        before = _state(connection)

        with pytest.raises(WorkflowRepositoryError, match="^dag_budget_transaction_invalid$"):
            precheck(WorkflowDagBudgetReader(repository), run, connection)

        assert _state(connection) == before
