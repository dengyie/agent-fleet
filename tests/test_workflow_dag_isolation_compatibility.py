"""Reader-19 observations preserve durable DAGs without enabling execution."""
import pytest

from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_dag_repository import create
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER


def migrated(tmp_path, count=9):
    repository, artifacts, _ = routed(tmp_path)
    repository = WorkflowRepository(repository.db_path, dag_creation_enabled=True)
    run = create(repository, count)
    receipt = repository.find_dag_create(OWNER, 'dag-token')
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    repository.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / 'before-isolation')
    return repository, run, receipt, facts


@pytest.mark.parametrize('count', [1, 9, 32])
def test_migration_preserves_original_create_receipt_and_closed_gate_replay(tmp_path, count):
    repository, run, receipt, _ = migrated(tmp_path, count)
    closed = WorkflowRepository(repository.db_path)
    before = inventory(repository.db_path)
    assert closed.find_dag_create(OWNER, 'dag-token') == receipt
    assert create(closed, count, workflow='unused-on-replay') == run
    assert len(closed.dag_snapshot(OWNER, run.workflow_id).steps) == count
    assert len(closed.dag_steps(OWNER, run.workflow_id, history=True, limit=32).steps) == count
    assert inventory(repository.db_path) == before


@pytest.mark.parametrize('count', [1, 9, 32])
def test_complete_execution_reader_accepts_exact_reader19_without_mutation(tmp_path, count):
    repository, run, _, original = migrated(tmp_path, count)
    before = inventory(repository.db_path)
    reader = WorkflowDagExecutionReader(repository)
    assert reader.read(OWNER, run.workflow_id) == original
    with repository.transaction(write=False) as connection:
        topology = connection.execute('PRAGMA database_list').fetchall()
        changes = connection.total_changes
        assert reader.read(OWNER, run.workflow_id, connection=connection) == original
        assert connection.total_changes == changes and connection.in_transaction
        assert connection.execute('PRAGMA database_list').fetchall() == topology
    assert inventory(repository.db_path) == before


def test_explicit_creation_on_reader19_still_writes_no_execution_authority(tmp_path):
    repository, _, _, _ = migrated(tmp_path)
    run = create(repository, 32, workflow='second-dag', token='second-token')
    assert len(repository.dag_snapshot(OWNER, run.workflow_id).steps) == 32
    assert len(WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id).steps) == 32
    with repository.transaction(write=False) as connection:
        for table in ('workflow_dispatches', 'workflow_dag_edges', 'workflow_dag_writer_leases',
                      'workflow_dag_root_reservations', 'workflow_budget_reservations',
                      'workflow_isolation_registrations'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


@pytest.mark.parametrize('corrupt', ['missing_isolation', 'future_marker'])
def test_reader19_requires_complete_schema_and_never_accepts_future_marker(tmp_path, corrupt):
    repository, run, _, _ = migrated(tmp_path)
    with repository.transaction() as connection:
        if corrupt == 'missing_isolation':
            connection.execute('DROP TABLE workflow_isolation_registrations')
        else:
            connection.execute('UPDATE workflow_schema_meta SET minimum_reader_version=20')
    before = inventory(repository.db_path)
    for operation in (
        lambda: repository.find_dag_create(OWNER, 'dag-token'),
        lambda: create(repository, workflow='replay'),
        lambda: create(repository, workflow='new', token='new'),
        lambda: WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id),
    ):
        with pytest.raises(WorkflowRepositoryError):
            operation()
        assert inventory(repository.db_path) == before
