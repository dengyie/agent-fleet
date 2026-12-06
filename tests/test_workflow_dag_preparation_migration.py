"""Reader20 preparation installation is explicit, exact and lossless."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import pytest

from hub.infrastructure import (
    workflow_dag_schema,
    workflow_isolation_schema,
    workflow_routing_schema,
    workflow_schema,
)
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_schema import inspect_schema
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag_migration import declarations, inventory
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER, WORKSPACE


def preparation():
    from hub.infrastructure import workflow_preparation_schema
    return workflow_preparation_schema


def reader19(tmp_path, *, inbox=True):
    repo, artifacts, artifact = routed(tmp_path, inbox=inbox)
    from hub.infrastructure.command_repository import CommandRepository
    CommandRepository(repo.db_path).init()
    assert repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / 'pre-isolation')
    return repo, artifacts, artifact


def installed(tmp_path):
    repo, artifacts, artifact = reader19(tmp_path)
    assert preparation().migrate(repo, enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / 'pre-preparation')
    return repo, artifacts, artifact


@pytest.mark.parametrize('inbox', [False, True])
def test_reader20_preserves_all_original_rows_receipts_rowids_indexes_and_artifacts(tmp_path, inbox):
    prep = preparation()
    repo, artifacts, artifact = reader19(tmp_path, inbox=inbox)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with repo.transaction(write=False) as connection:
        physical = [tuple(row) for row in connection.execute('SELECT rowid,* FROM workflow_steps ORDER BY rowid')]
    backup = tmp_path / 'pre-preparation'
    assert prep.migrate(repo, enabled=True, artifact_root=artifacts, backup_root=backup)
    after = inventory(repo.db_path)
    for table, rows in before.items():
        assert after[table] == ([(1, 1, 20, 'open')] if table == 'workflow_schema_meta' else rows), table
    assert after['workflow_preparation_schema_meta'] == [(1, 1, 20)]
    assert set(after) - set(before) == {'workflow_preparation_schema_meta'}
    assert all(row in declarations(repo.db_path) for row in ddl)
    assert inventory(backup / 'platform.db') == before
    assert PlatformBackupService().inspect_backup(backup)['artifact_count'] == 1
    assert ArtifactStore(backup / 'artifacts').read(OWNER, WORKSPACE, artifact['artifact_id']) == '历史产物\x00\ufffd'.encode()
    with repo.transaction(write=False) as connection:
        assert [tuple(row) for row in connection.execute('SELECT rowid,* FROM workflow_steps ORDER BY rowid')] == physical
        assert inspect_schema(connection)['minimum_reader_version'] == 20
        assert prep.inspect_optional_schema(connection)
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    assert prep.migrate(repo) is False
    assert prep.migrate(repo, enabled=True) is False


def test_migration_is_disabled_by_default_without_any_write(tmp_path):
    repo, _, _ = reader19(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    assert preparation().migrate(repo) is False
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize('value', [None, 0, 1, 'true', [], {}])
def test_migration_gate_is_exact_bool(tmp_path, value):
    repo, artifacts, _ = reader19(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    prep = preparation()
    with pytest.raises(prep.WorkflowPreparationSchemaError, match='invalid_workflow_preparation_gate'):
        prep.migrate(repo, enabled=value, artifact_root=artifacts, backup_root=tmp_path / 'pre-preparation')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert not (tmp_path / 'pre-preparation').exists()


@pytest.mark.parametrize('missing', ['artifacts', 'backup'])
def test_migration_requires_original_whole_pair_backup_paths(tmp_path, missing):
    repo, artifacts, _ = reader19(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    prep = preparation()
    with pytest.raises(prep.WorkflowPreparationSchemaError, match='workflow_preparation_backup_required'):
        prep.migrate(repo, enabled=True, artifact_root=None if missing == 'artifacts' else artifacts,
            backup_root=None if missing == 'backup' else tmp_path / 'pre-preparation')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


def test_migration_requires_original_command_schema_before_backup(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    assert repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / 'pre-isolation')
    before = inventory(repo.db_path), declarations(repo.db_path)
    prep = preparation()
    with pytest.raises(prep.WorkflowPreparationSchemaError,
            match='workflow_preparation_command_schema_required'):
        prep.migrate(repo, enabled=True, artifact_root=artifacts,
            backup_root=tmp_path / 'pre-preparation')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert not (tmp_path / 'pre-preparation').exists()


def test_reader18_cannot_skip_predecessor(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    prep = preparation()
    assert prep.migrate(repo) is False
    with pytest.raises(prep.WorkflowPreparationSchemaError, match='workflow_preparation_predecessor_required'):
        prep.migrate(repo, enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'pre-preparation')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert not (tmp_path / 'pre-preparation').exists()


@pytest.mark.parametrize('phase', ['meta_table', 'due', 'available', 'command_assoc', 'meta', 'marker'])
def test_each_additive_write_failure_rolls_back_complete_reader19(tmp_path, monkeypatch, phase):
    prep = preparation()
    repo, artifacts, _ = reader19(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    execute = prep._execute
    prefixes = {'meta_table': 'CREATE TABLE workflow_preparation_schema_meta',
        'due': 'CREATE INDEX workflow_preparation_v2_due',
        'available': 'CREATE INDEX workflow_preparation_v2_available',
        'command_assoc': 'CREATE INDEX workflow_preparation_command_assoc',
        'meta': 'INSERT INTO workflow_preparation_schema_meta', 'marker': 'UPDATE workflow_schema_meta'}

    def fail(connection, sql, parameters=()):
        result = execute(connection, sql, parameters)
        if sql.startswith(prefixes[phase]):
            result.close()
            raise sqlite3.OperationalError('injected secret SQL')
        return result

    monkeypatch.setattr(prep, '_execute', fail)
    with pytest.raises(prep.WorkflowPreparationSchemaError, match='^workflow_preparation_migration_failed$'):
        prep.migrate(repo, enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'pre-preparation')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert inventory(tmp_path / 'pre-preparation' / 'platform.db') == before[0]


@pytest.mark.parametrize('phase', ['before_backup', 'after_backup', 'verification', 'mismatch',
    'postinspect', 'before_commit', 'after_commit', 'interrupt'])
def test_failure_boundaries_preserve_reader19_or_exact_committed20(tmp_path, monkeypatch, phase):
    prep = preparation()
    repo, artifacts, _ = reader19(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    create, verify = PlatformBackupService._create_backup_under_barrier, PlatformBackupService.inspect_backup
    execute, validate = prep._execute, prep.validate_snapshot

    def create_fault(self, *args):
        if phase == 'before_backup':
            raise BackupError('injected')
        result = create(self, *args)
        if phase == 'after_backup':
            raise BackupError('injected')
        return result

    def verify_fault(self, *args):
        if phase == 'verification':
            raise BackupError('injected')
        result = verify(self, *args)
        return {**result, 'artifact_count': -1} if phase == 'mismatch' else result

    def execute_fault(connection, sql, parameters=()):
        if phase == 'before_commit' and sql == 'COMMIT':
            raise sqlite3.OperationalError('injected')
        result = execute(connection, sql, parameters)
        if phase == 'after_commit' and sql == 'COMMIT':
            result.close()
            raise sqlite3.OperationalError('injected')
        if phase == 'interrupt' and sql.startswith('UPDATE workflow_schema_meta'):
            result.close()
            raise KeyboardInterrupt('injected')
        return result

    def validate_fault(connection):
        result = validate(connection)
        if phase == 'postinspect' and result:
            raise prep.WorkflowPreparationSchemaError('injected')
        return result

    with monkeypatch.context() as patch:
        patch.setattr(PlatformBackupService, '_create_backup_under_barrier', create_fault)
        patch.setattr(PlatformBackupService, 'inspect_backup', verify_fault)
        patch.setattr(prep, '_execute', execute_fault)
        patch.setattr(prep, 'validate_snapshot', validate_fault)
        with pytest.raises(KeyboardInterrupt if phase == 'interrupt' else prep.WorkflowPreparationSchemaError):
            prep.migrate(repo, enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'pre-preparation')
    if phase == 'after_commit':
        with repo.transaction(write=False) as connection:
            assert inspect_schema(connection)['minimum_reader_version'] == 20
            assert prep.validate_snapshot(connection)
        assert prep.migrate(repo, enabled=True) is False
    else:
        assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    if phase != 'before_backup':
        assert inventory(tmp_path / 'pre-preparation' / 'platform.db') == before[0]
        assert PlatformBackupService().inspect_backup(tmp_path / 'pre-preparation')['artifact_count'] == 1


def test_artifact_barrier_precedes_writer_and_backup_holds_original_writer(tmp_path, monkeypatch):
    prep = preparation()
    repo, artifacts, _ = reader19(tmp_path)
    original_barrier, create = prep.artifact_snapshot_barrier, PlatformBackupService._create_backup_under_barrier
    calls = []

    @contextmanager
    def barrier(path):
        with sqlite3.connect(repo.db_path, timeout=0) as probe:
            probe.execute('BEGIN IMMEDIATE')
            probe.rollback()
        calls.append('barrier')
        with original_barrier(path):
            yield

    def create_locked(self, *args):
        assert calls == ['barrier']
        with sqlite3.connect(repo.db_path, timeout=0) as probe, pytest.raises(sqlite3.OperationalError, match='locked'):
            probe.execute('BEGIN IMMEDIATE')
        calls.append('backup')
        return create(self, *args)

    monkeypatch.setattr(prep, 'artifact_snapshot_barrier', barrier)
    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', create_locked)
    assert prep.migrate(repo, enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'pre-preparation')
    assert calls == ['barrier', 'backup']


@pytest.mark.parametrize('entry', ['aggregate', 'dag', 'routing', 'isolation', 'leaf'])
@pytest.mark.parametrize('corrupt', ['meta_missing', 'due_missing', 'available_missing', 'row',
    'column', 'due_shape', 'available_shape', 'assoc_missing', 'assoc_shape',
    'extra_table', 'extra_index', 'extra_view', 'extra_trigger', 'future'])
def test_every_inspector_rejects_incomplete_unknown_or_future_reader20(tmp_path, entry, corrupt):
    prep = preparation()
    repo, _, _ = installed(tmp_path)
    with repo.transaction() as connection:
        if corrupt == 'meta_missing':
            connection.execute('DROP TABLE workflow_preparation_schema_meta')
        elif corrupt in ('due_missing', 'available_missing'):
            connection.execute('DROP INDEX workflow_preparation_v2_' + corrupt.split('_')[0])
        elif corrupt == 'assoc_missing':
            connection.execute('DROP INDEX workflow_preparation_command_assoc')
        elif corrupt == 'row':
            connection.execute('PRAGMA ignore_check_constraints=ON')
            connection.execute('UPDATE workflow_preparation_schema_meta SET minimum_reader_version=19')
        elif corrupt == 'column':
            connection.execute('ALTER TABLE workflow_preparation_schema_meta ADD COLUMN extra TEXT')
        elif corrupt in ('due_shape', 'available_shape'):
            name = 'workflow_preparation_v2_' + corrupt.split('_')[0]
            connection.execute('DROP INDEX ' + name)
            connection.execute('CREATE INDEX ' + name + ' ON workflow_runs(owner_id,workflow_id,next_poll_at)')
        elif corrupt == 'assoc_shape':
            connection.execute('DROP INDEX workflow_preparation_command_assoc')
            connection.execute('CREATE INDEX workflow_preparation_command_assoc ON platform_commands(owner_id,command_id)')
        elif corrupt == 'extra_table':
            connection.execute('CREATE TABLE WoRkFlOw_PrEpArAtIoN_extra(x)')
        elif corrupt == 'extra_index':
            connection.execute('CREATE INDEX workflow_preparation_extra ON workflow_runs(workflow_id)')
        elif corrupt == 'extra_view':
            connection.execute('CREATE VIEW workflow_preparation_extra AS SELECT 1')
        elif corrupt == 'extra_trigger':
            connection.execute('CREATE TRIGGER workflow_preparation_extra AFTER INSERT ON workflow_runs BEGIN SELECT 1; END')
        else:
            connection.execute('UPDATE workflow_schema_meta SET minimum_reader_version=21')
    inspectors = {'aggregate': inspect_schema, 'dag': workflow_dag_schema.inspect_optional_schema,
        'routing': workflow_routing_schema.inspect_optional_schema,
        'isolation': workflow_isolation_schema.inspect_optional_schema, 'leaf': prep.inspect_optional_schema}
    errors = (workflow_schema.WorkflowSchemaError, workflow_dag_schema.WorkflowDagSchemaError,
        workflow_routing_schema.WorkflowRoutingSchemaError, workflow_isolation_schema.WorkflowIsolationSchemaError,
        prep.WorkflowPreparationSchemaError)
    with repo.transaction(write=False) as connection, pytest.raises(errors):
        inspectors[entry](connection)
    with pytest.raises(prep.WorkflowPreparationSchemaError):
        prep.migrate(repo, enabled=False)


@pytest.mark.parametrize('old_reader', [18, 19])
def test_old_reader_rejects_marker20_before_unsupported_row_reads(tmp_path, monkeypatch, old_reader):
    repo, _, _ = installed(tmp_path)
    monkeypatch.setattr(workflow_schema, 'READER_VERSION', old_reader)
    with repo.transaction(write=False) as connection:
        statements = []
        connection.set_trace_callback(statements.append)
        with pytest.raises(workflow_schema.WorkflowSchemaError, match='unsupported_workflow_schema'):
            inspect_schema(connection)
        assert not any('workflow_steps' in sql or 'FROM workflow_preparation_schema_meta' in sql for sql in statements)


@pytest.mark.parametrize('marker', [18, 19])
def test_original_markers_and_leaf_absence_remain_compatible(tmp_path, marker):
    repo, artifacts, _ = routed(tmp_path)
    if marker == 19:
        repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'pre-isolation')
    with repo.transaction(write=False) as connection:
        assert inspect_schema(connection)['minimum_reader_version'] == marker
        assert preparation().inspect_optional_schema(connection) is False


def test_aggregate_inventory_once_and_leaf_never_recurses_or_opens_temp(tmp_path, monkeypatch):
    from hub.infrastructure import workflow_schema_catalog
    prep = preparation()
    repo, _, _ = installed(tmp_path)
    inventory_calls = []
    read = workflow_schema_catalog.read_schema_catalog

    def counted(connection):
        inventory_calls.append(1)
        return read(connection)

    monkeypatch.setattr(workflow_schema_catalog, 'read_schema_catalog', counted)
    with repo.transaction(write=False) as connection:
        statements = []
        connection.set_trace_callback(statements.append)
        assert inspect_schema(connection)['minimum_reader_version'] == 20
        assert len(inventory_calls) == 1
        assert connection.execute('PRAGMA database_list').fetchall()[0][1] == 'main'
        assert not any('temp.' in sql.lower() for sql in statements)
        with monkeypatch.context() as patch:
            patch.setattr(workflow_schema, 'inspect_schema', lambda _: pytest.fail('leaf called aggregate'))
            assert prep.inspect_optional_schema(connection)


def test_v2_indexes_exclude_v1_prefix_and_preserve_bounded_order(tmp_path):
    from hub.infrastructure.workflow_repository import WorkflowRepository
    from tests.test_workflow_dag_repository import create
    from tests.test_workflow_repository import registered
    repo, _, _ = installed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    for index in range(120):
        repo.create_or_get(OWNER, WORKSPACE, f'v1-{index:03}', client_token=f'v1-{index:03}',
            definition=registered(), now=100)
    create(repo, 2, token='dag-token', workflow='dag-later')
    with repo.transaction(write=False) as connection:
        for column, name in (('next_poll_at', 'workflow_preparation_v2_due'),
                (workflow_schema.AVAILABLE_AT, 'workflow_preparation_v2_available')):
            sql = (f'SELECT workflow_id FROM workflow_runs INDEXED BY {name} WHERE owner_id=? '
                f'AND workflow_definition_version=2 AND {workflow_schema.SCHEDULABLE} AND {column}<=? '
                f'ORDER BY {column},workflow_id LIMIT 1')
            parameters = (OWNER, 200)
            plan = ' '.join(str(tuple(row)) for row in connection.execute('EXPLAIN QUERY PLAN ' + sql, parameters))
            assert name in plan and 'TEMP B-TREE' not in plan
            operations = []
            connection.set_progress_handler(lambda operations=operations: operations.append(1) or 0, 1)
            assert connection.execute(sql, parameters).fetchone()[0] == 'dag-later'
            connection.set_progress_handler(None, 0)
            assert len(operations) < 100


def test_post20_backup_restore_and_legacy_dag_read_creation_and_isolation_remain_valid(tmp_path):
    from hub.infrastructure.workflow_dag_execution_reader import (
        WorkflowDagExecutionReader,
    )
    from hub.infrastructure.workflow_isolation_registry import WorkflowIsolationRegistry
    from hub.infrastructure.workflow_repository import WorkflowRepository
    from tests.test_workflow_dag_repository import create
    from tests.test_workflow_isolation_registry import registered
    repo, artifacts, _ = installed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    created = create(repo, 2)
    assert create(repo, 2) == created
    assert repo.find_dag_create(OWNER, 'dag-token').workflow_id == 'dag-workflow'
    with repo.transaction(write=False) as connection:
        assert WorkflowDagExecutionReader(repo).read(OWNER, 'dag-workflow', connection=connection).workflow.workflow_id == 'dag-workflow'
    registry = WorkflowIsolationRegistry(repo, registration_enabled=True)
    registration = registered(repo)
    assert registry.register(registration) == registration
    with repo.transaction(write=False) as connection:
        assert registry.resolve(connection, binding=registration.binding) == registration
    backup = tmp_path / 'post-preparation'
    PlatformBackupService().create_backup(repo.db_path, artifacts, backup)
    restore = tmp_path / 'post-restore'
    PlatformBackupService().restore_backup(backup, restore)
    with sqlite3.connect(restore / 'platform.db') as connection:
        metadata = inspect_schema(connection)
        assert metadata['minimum_reader_version'] == 20 and metadata['admission_mode'] == 'frozen'
        assert preparation().inspect_optional_schema(connection)
    for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
            'capability_step_bindings', 'workflow_dag_writer_leases'):
        assert inventory(restore / 'platform.db').get(table, []) == []
