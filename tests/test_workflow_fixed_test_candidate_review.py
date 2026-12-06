"""Independent review evidence for the unadmitted candidate reader.

This file records independent boundary regressions without changing the
candidate implementation or its original tests:

* the caller-owned SQLite connection must reject unsupported row factories
  with a bounded repository error and leave the caller's connection unchanged;
* probing the candidate on a pristine connection must not materialize an empty
  TEMP database;
* original reader20 preparation only rejects the selected consumer's execution
  footprint. A sibling with dispatch/hold/binding/lease rows but no root or
  child budget is therefore accepted by the old preparation path. A future
  first-admission candidate reader must reject that incomplete retained
  execution footprint before returning even an unadmitted proposal.

The fixture is controlled SQLite state. It is evidence of the missing
fail-closed check, not authenticated admission, execution permission, or
Linux qualification.
"""
from __future__ import annotations

import sqlite3

import pytest

from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import WorkflowDagPreparationReader
from hub.infrastructure.workflow_fixed_test_candidate import WorkflowFixedTestCandidateReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag_fixed_test_context import _future_sibling_footprint
from tests.test_workflow_dag_preparation_repository import logical
from tests.test_workflow_repository import OWNER


def _state(connection):
    return (
        connection.in_transaction,
        connection.row_factory,
        connection.total_changes,
        connection.execute("PRAGMA foreign_keys").fetchone()[0],
        connection.execute("PRAGMA query_only").fetchone()[0],
        tuple(tuple(row) for row in connection.execute("PRAGMA database_list")),
    )


def test_candidate_reader_rejects_tuple_factory_without_changing_caller_state(tmp_path):
    """The original TypeError is now a typed rejection before any TEMP probe."""
    from test_workflow_fixed_test_candidate import ready, read

    value, facts, claim, _registered, qualified, reader = ready(tmp_path)
    try:
        with value.workflows.transaction() as connection:
            connection.row_factory = None
            before = _state(connection)
            with pytest.raises(WorkflowRepositoryError,
                               match="^dag_fixed_test_candidate_transaction_invalid$"):
                read(value, facts, claim, qualified, reader, connection)
            assert _state(connection) == before
    finally:
        value.runtime.close_all()


def test_candidate_reader_does_not_materialize_temp_on_caller_connection(tmp_path):
    """A successful candidate read preserves the original attachment list."""
    from test_workflow_fixed_test_candidate import ready, read

    value, facts, claim, _registered, qualified, reader = ready(tmp_path)
    try:
        with value.workflows.transaction() as connection:
            before = _state(connection)
            assert tuple(row[1] for row in before[5]) == ("main",)
            read(value, facts, claim, qualified, reader, connection)
            assert _state(connection) == before
    finally:
        value.runtime.close_all()


def test_reader20_accepts_incomplete_sibling_execution_footprint_without_root_or_budget(tmp_path):
    """GREEN evidence of the missing aggregate fail-closed check.

    A is left with dispatch, capability reservation/binding and writer lease,
    while its root reservation and child budget are removed. B is already
    prepared. The original readers still accept B because they only inspect B's
    zero footprint; a future candidate reader must reject this incomplete
    sibling admission footprint before proposing B.
    """
    repository, run, _claim, _candidate = _future_sibling_footprint(tmp_path, prepare_b=True)
    before = logical(repository)
    with repository.transaction() as connection:
        connection.execute("DELETE FROM workflow_dag_root_reservations WHERE owner_id=? AND workflow_id=?",
                           (OWNER, run.workflow_id))
        connection.execute("DELETE FROM workflow_budget_reservations WHERE owner_id=? AND workflow_id=? AND step_key='a'",
                           (OWNER, run.workflow_id))
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT minimum_reader_version FROM workflow_schema_meta").fetchone()[0] == 20
        assert tuple(tuple(row) for row in connection.execute(
            "SELECT step_key,generation FROM workflow_dispatches WHERE owner_id=? AND workflow_id=?",
            (OWNER, run.workflow_id))) == (("a", 1),)
        assert tuple(tuple(row) for row in connection.execute(
            "SELECT step_key,generation FROM capability_reservations WHERE owner_id=? AND workflow_id=?",
            (OWNER, run.workflow_id))) == (("a", 1),)
        assert tuple(tuple(row) for row in connection.execute(
            "SELECT step_key,generation FROM capability_step_bindings WHERE owner_id=? AND workflow_id=?",
            (OWNER, run.workflow_id))) == (("a", 1),)
        assert tuple(tuple(row) for row in connection.execute(
            "SELECT step_key,generation FROM workflow_dag_writer_leases WHERE owner_id=? AND workflow_id=?",
            (OWNER, run.workflow_id))) == (("a", 1),)
        facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id, connection=connection)
        assert facts.root_budget is None
        assert tuple((item.step_key, item.generation) for item in facts.dispatches) == (("a", 1),)
        assert tuple((item.step_key, item.generation) for item in facts.step_budgets) == ()
        prepared = WorkflowDagPreparationReader(repository).read(
            OWNER, run.workflow_id, step_key="b", generation=1, connection=connection)
        assert prepared.consumer.identity.step_key == "b"
        assert prepared.footprint.dispatches == 0
        assert prepared.footprint.root_budgets == 0
        assert prepared.footprint.child_budgets == 0
        assert prepared.footprint.capability_reservations == 0
        assert prepared.footprint.capability_bindings == 0
        assert prepared.footprint.writer_leases == 0
        connection.rollback()
    assert logical(repository) == before


def test_first_candidate_rejects_incomplete_sibling_footprint_without_root_or_budget(tmp_path):
    """The new first-admission boundary closes the narrow reader20 gap above.

    This calls the exact aggregate guard used before candidate reconstruction;
    it does not pretend the controlled sibling rows authorize execution.
    """
    repository, run, _claim, _candidate = _future_sibling_footprint(tmp_path, prepare_b=True)
    committed = logical(repository)
    with repository.transaction() as connection:
        connection.execute("DELETE FROM workflow_dag_root_reservations WHERE owner_id=? AND workflow_id=?",
                           (OWNER, run.workflow_id))
        connection.execute("DELETE FROM workflow_budget_reservations WHERE owner_id=? AND workflow_id=? AND step_key='a'",
                           (OWNER, run.workflow_id))
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT 1 FROM workflow_dispatches WHERE owner_id=? AND workflow_id=? AND step_key='a'",
                                  (OWNER, run.workflow_id)).fetchone() is not None
        before = _state(connection)
        with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_candidate_conflict$"):
            WorkflowFixedTestCandidateReader._require_pristine_execution_history(
                connection, OWNER, run.workflow_id)
        assert _state(connection) == before
        connection.rollback()
    assert logical(repository) == committed
