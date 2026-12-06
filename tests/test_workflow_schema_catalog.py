"""Call-local schema inventory preserves strict inspection without rescans."""
import sqlite3

import pytest

from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema
from hub.infrastructure.workflow_schema_catalog import read_schema_catalog
from tests.test_workflow_repository import prepare_database


def test_catalog_matches_sqlite_namespace_matching_and_is_immutable():
    connection = sqlite3.connect(':memory:')
    try:
        for name in ('workflow_summary_one', 'workflow_Summary_two', 'workflowXexternalZodd',
                     'capabilityXodd', 'CAPABILITY_odd', 'workflow_dag_odd', 'other'):
            connection.execute(f'CREATE TABLE "{name}"(value)')
        catalog = read_schema_catalog(connection)
        for pattern, like in (('workflow_summary_*', False), ('workflow_external_%', True),
                              ('capability_%', True)):
            operator = 'LIKE' if like else 'GLOB'
            expected = frozenset(row[0] for row in connection.execute(
                f"SELECT name FROM sqlite_master WHERE type='table' AND name {operator} ?", (pattern,)))
            assert catalog.table_names(pattern, like=like) == expected
        assert catalog.has_table('other')
        assert not catalog.has_table('OTHER')
        assert catalog.table_sql('other') == 'CREATE TABLE "other"(value)'
        assert tuple(row[1] for row in catalog.containing('workflow_dag')) == ('workflow_dag_odd',)
        connection.execute('CREATE TABLE later(value)')
        assert not catalog.has_table('later')
        assert read_schema_catalog(connection).has_table('later')
        with pytest.raises((AttributeError, TypeError)):
            catalog.rows = ()
    finally:
        connection.close()


def test_original_inspection_uses_one_inventory_but_never_caches_across_calls(tmp_path):
    repository = prepare_database(tmp_path / 'platform.db')
    with repository.transaction() as connection:
        statements = []
        connection.set_trace_callback(statements.append)
        assert inspect_schema(connection)['minimum_reader_version'] == 1
        inventories = [sql for sql in statements if 'FROM main.sqlite_master' in sql]
        assert len(inventories) == 1
        # DDL inside the same connection must be seen on the next inspection.
        connection.execute('CREATE TABLE workflow_routing_unknown(value)')
        with pytest.raises(WorkflowSchemaError, match='incomplete_workflow_routing_schema'):
            inspect_schema(connection)


def test_catalog_reader_closes_its_own_cursor_without_changing_connection():
    connection = sqlite3.connect(':memory:')
    state = (connection.row_factory, connection.isolation_level, connection.in_transaction)
    closed = []

    class Cursor:
        def __init__(self, inner):
            self.inner = inner

        def fetchall(self):
            return self.inner.fetchall()

        def close(self):
            closed.append(True)
            self.inner.close()

    class Reader:
        def execute(self, sql):
            assert sql.startswith('SELECT ')
            return Cursor(connection.execute(sql))

    try:
        assert read_schema_catalog(Reader()).rows == ()
        assert closed == [True]
        assert (connection.row_factory, connection.isolation_level, connection.in_transaction) == state
    finally:
        connection.close()
