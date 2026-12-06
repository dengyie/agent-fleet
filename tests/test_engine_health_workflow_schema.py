"""Original Workflow readers recognize optional health schema with gates off."""
import sqlite3
from contextlib import closing

import pytest

from hub.composition.workflows import assert_workflow_visibility
from hub.infrastructure.engine_health_schema import install
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema
from tests.test_engine_health_repository import setup_health


def declarations(connection):
    return connection.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name').fetchall()


def test_healthy_optional_declarations_are_readonly_and_preserve_original_metadata(tmp_path):
    repo, *_ = setup_health(tmp_path)
    with sqlite3.connect(repo.db_path) as connection:
        before = declarations(connection)
        metadata = connection.execute('SELECT * FROM workflow_schema_meta').fetchall()
    for row_factory in (None, sqlite3.Row):
        with closing(sqlite3.connect(repo.db_path.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
            connection.row_factory = row_factory
            connection.execute('PRAGMA query_only=ON')
            assert inspect_schema(connection)['schema_version'] == 1
    with sqlite3.connect(repo.db_path) as connection:
        assert declarations(connection) == before
        assert connection.execute('SELECT * FROM workflow_schema_meta').fetchall() == metadata
    assert_workflow_visibility(repo.db_path, enabled=False)


@pytest.mark.parametrize('change', ['future', 'index', 'partial', 'trigger'])
def test_original_readers_reject_future_partial_or_trigger_health_schema_with_gates_off(tmp_path, change):
    repo, *_ = setup_health(tmp_path)
    with sqlite3.connect(repo.db_path) as connection:
        if change == 'future':
            connection.execute('UPDATE engine_health_schema_meta SET schema_version=2')
        elif change == 'index':
            connection.execute('DROP INDEX idx_engine_health_observation_node')
        elif change == 'partial':
            connection.execute('DROP TABLE engine_health_step_bindings')
        else:
            connection.execute('CREATE TRIGGER unexpected_health AFTER INSERT ON engine_health_observations BEGIN SELECT 1; END')
        before = declarations(connection)
        with pytest.raises(WorkflowSchemaError):
            inspect_schema(connection)
    with pytest.raises(WorkflowRepositoryError, match='workflow_visibility_unavailable'):
        assert_workflow_visibility(repo.db_path, enabled=False)
    with sqlite3.connect(repo.db_path) as connection:
        assert declarations(connection) == before


def test_health_tables_cannot_exist_without_original_capability_authority():
    with sqlite3.connect(':memory:') as connection:
        connection.execute('BEGIN')
        install(connection)
        before = declarations(connection)
        with pytest.raises(WorkflowSchemaError, match='engine_health_authority_missing'):
            inspect_schema(connection)
        assert declarations(connection) == before


def test_absent_health_schema_does_not_create_optional_tables():
    with sqlite3.connect(':memory:') as connection:
        before = declarations(connection)
        assert inspect_schema(connection) is None
        assert declarations(connection) == before
