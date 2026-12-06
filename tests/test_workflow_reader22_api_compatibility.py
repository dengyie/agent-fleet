"""Ordinary workflow APIs continue to accept additive reader-22 markers."""
from __future__ import annotations

from hub.infrastructure.workflow_isolation_registry import WorkflowIsolationRegistry
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.infrastructure.workflow_schema import inspect_schema
from tests.test_workflow_dag_repository import create, graph
from tests.test_workflow_fixed_test_atomic_admission import _prepared
from tests.test_workflow_isolation_registry import registered
from tests.test_workflow_repository import OWNER


def _reader22(tmp_path):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    assert value.workflows.migrate_workflow_fixed_test(
        enabled=True,
        artifact_root=value.artifacts.root,
        backup_root=tmp_path / "pre-reader21",
    )
    assert value.workflows.migrate_workflow_fixed_test_closure(
        enabled=True,
        artifact_root=value.artifacts.root,
        backup_root=tmp_path / "pre-reader22",
    )
    with value.workflows.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 22
    return value


def test_dag_create_and_replay_accept_reader22_without_execution_side_effects(tmp_path):
    value = _reader22(tmp_path)
    try:
        repository = WorkflowRepository(value.workflows.db_path, dag_creation_enabled=True)
        created = create(repository, count=len(graph().steps))

        assert created.workflow_definition_version == 2
        assert create(WorkflowRepository(repository.db_path), count=len(graph().steps)) == created
        assert repository.find_dag_create(OWNER, "dag-token") is not None
        with repository.transaction(write=False) as connection:
            for table in (
                "workflow_dispatches",
                "workflow_dag_edges",
                "workflow_dag_writer_leases",
                "workflow_dag_root_reservations",
            ):
                assert connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        value.runtime.close_all()


def test_isolation_registry_remains_observational_on_reader22(tmp_path):
    value = _reader22(tmp_path)
    try:
        registry = WorkflowIsolationRegistry(value.workflows, registration_enabled=True)
        observation = registered(value.workflows)
        with value.workflows.transaction(write=False) as connection:
            commands_before = connection.execute("SELECT count(*) FROM platform_commands").fetchone()[0]
        assert registry.register(observation) == observation
        with value.workflows.transaction(write=False) as connection:
            assert registry.resolve(connection, binding=observation.binding) == observation
            assert connection.execute("SELECT count(*) FROM workflow_dispatches").fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM platform_commands").fetchone()[0] == commands_before
    finally:
        value.runtime.close_all()
