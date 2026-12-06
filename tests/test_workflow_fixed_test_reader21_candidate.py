"""Real reader-21 migration preserves pristine preparation/admission semantics.

The coordinator and authenticated input receipt create the ready step. The
explicit whole-pair migration installs the leaf, rather than injecting DDL or
only advancing the marker. Qualification remains a test-supplied value; this
matrix does not execute or qualify a Linux sandbox.
"""
from __future__ import annotations

import pytest

from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import WorkflowDagPreparationReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import inspect_schema
from test_workflow_fixed_test_atomic_admission import _admit, _prepared, _service, _snapshot
from test_workflow_dag_fixed_test_integration import OWNER, STEP, WORKFLOW, WORKSPACE


def _migrated(tmp_path):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    assert value.workflows.migrate_workflow_fixed_test(
        enabled=True, artifact_root=value.artifacts.root,
        backup_root=tmp_path / "before-reader21") is True
    return setup


def test_real_migration_allows_pristine_readers_and_first_atomic_admission(tmp_path):
    setup = _migrated(tmp_path)
    value, facts, _claim, _registered, _qualified, _capabilities = setup
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            assert inspect_schema(connection)["minimum_reader_version"] == 21
            current = WorkflowDagExecutionReader(value.workflows).read(
                OWNER, WORKFLOW, connection=connection)
            assert current == facts
            prepared = WorkflowDagPreparationReader(value.workflows).read(
                OWNER, WORKFLOW, step_key=STEP, generation=1, connection=connection)
            assert prepared.consumer.step.state == "ready"
            decision = WorkflowDagBudgetReader(value.workflows).precheck(
                OWNER, WORKFLOW, step_key=STEP, generation=1,
                reserve_tokens=0, reserve_requests=0, connection=connection)
            assert decision.first_root and decision.budget_available
            assert decision.execution_authorized is False
            assert _snapshot(connection) == before
            admitted = _admit(_service(setup), setup, connection)
            assert admitted.context.workflow_revision == facts.scope.workflow_revision
            assert admitted.execution_authorized is False
            assert connection.execute(
                "SELECT count(*) FROM main.platform_commands WHERE action='tool.workflow.test'"
            ).fetchone()[0] == 0
    finally:
        value.runtime.close_all()


def test_reader21_candidate_still_rejects_residual_root_without_writes(tmp_path):
    setup = _migrated(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.execute(
                "INSERT INTO main.workflow_dag_root_reservations VALUES(?,?,?,0,0,0,0,'reserved')",
                (OWNER, WORKSPACE, WORKFLOW))
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_candidate_conflict$"):
                _admit(_service(setup), setup, connection)
            assert _snapshot(connection) == before
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


def test_reader21_preparation_does_not_reinterpret_an_admitted_consumer(tmp_path):
    setup = _migrated(tmp_path)
    value = setup[0]
    try:
        _admit(_service(setup), setup)
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError):
                WorkflowDagPreparationReader(value.workflows).read(
                    OWNER, WORKFLOW, step_key=STEP, generation=1, connection=connection)
            assert _snapshot(connection) == before
            assert connection.in_transaction
    finally:
        value.runtime.close_all()
