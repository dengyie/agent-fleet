"""Routing migration must be explicit, exact and lossless."""
import sqlite3

import pytest

from hub.infrastructure import workflow_routing_schema as routing
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import inspect_schema
from tests.test_workflow_dag_migration import declarations, inventory, source_store


def routed(tmp_path, *, inbox=True):
    repo, artifacts, artifact = source_store(tmp_path, inbox=inbox)
    repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-dag')
    assert repo.migrate_workflow_routing(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-routing')
    return repo, artifacts, artifact


def test_migration_preserves_every_original_value_and_reader_fence(tmp_path, monkeypatch):
    repo, artifacts, _ = source_store(tmp_path)
    repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-dag')
    before = inventory(repo.db_path)
    assert repo.migrate_workflow_routing() is False
    assert repo.migrate_workflow_routing(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-routing')
    after = inventory(repo.db_path)
    for table, rows in before.items():
        if table == 'workflow_schema_meta':
            assert after[table] == [(1, 1, 18, 'open')]
        elif table == 'workflow_runs':
            assert [row[:-1] for row in after[table]] == rows
            assert all(row[-1] == 1 for row in after[table])
        else:
            assert after[table] == rows
    assert inventory(tmp_path/'pre-routing'/'platform.db') == before
    with repo.transaction(write=False) as conn:
        assert routing.inspect_optional_schema(conn)
        assert inspect_schema(conn)['minimum_reader_version'] == 18
        from hub.infrastructure import workflow_schema
        with monkeypatch.context() as patch:
            patch.setattr(workflow_schema, 'READER_VERSION', 17)
            with pytest.raises(workflow_schema.WorkflowSchemaError, match='unsupported_workflow_schema'):
                inspect_schema(conn)
    assert repo.migrate_workflow_routing() is False


def test_previous_reader_still_reads_its_predecessor_marker(tmp_path, monkeypatch):
    from hub.infrastructure import workflow_schema
    repo, artifacts, _ = source_store(tmp_path)
    repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-dag')
    monkeypatch.setattr(workflow_schema, 'READER_VERSION', 17)
    with repo.transaction(write=False) as conn:
        assert inspect_schema(conn)['minimum_reader_version'] == 17


@pytest.mark.parametrize('value', [None, 0, 1, 'true', [], {}])
def test_migration_gate_strict(tmp_path, value):
    repo, _, _ = source_store(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError, match='invalid_workflow_routing_gate'):
        repo.migrate_workflow_routing(enabled=value)
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize('phase', ['column', 'index', 'marker'])
def test_migration_fault_is_atomic(tmp_path, monkeypatch, phase):
    repo, artifacts, _ = source_store(tmp_path)
    repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-dag')
    before = inventory(repo.db_path), declarations(repo.db_path)
    original = routing._execute
    def fail(conn, sql, params=()):
        result = original(conn, sql, params)
        if ((phase == 'column' and sql.startswith('ALTER TABLE')) or
                (phase == 'index' and sql.startswith('CREATE INDEX')) or
                (phase == 'marker' and sql.startswith('UPDATE workflow_schema_meta'))):
            raise sqlite3.OperationalError('injected')
        return result
    monkeypatch.setattr(routing, '_execute', fail)
    with pytest.raises(WorkflowRepositoryError, match='workflow_routing_migration_failed'):
        repo.migrate_workflow_routing(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-routing')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert inventory(tmp_path/'pre-routing'/'platform.db') == before[0]


def test_backup_failure_does_not_install_routing(tmp_path, monkeypatch):
    from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
    repo, artifacts, _ = source_store(tmp_path)
    repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-dag')
    before = inventory(repo.db_path), declarations(repo.db_path)
    def fail(*args):
        raise BackupError('injected_backup_failure')
    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', fail)
    with pytest.raises(WorkflowRepositoryError, match='workflow_routing_backup_failed'):
        repo.migrate_workflow_routing(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-routing')
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize('corrupt', ['index', 'marker', 'unknown', 'column'])
def test_partial_routing_fails_closed(tmp_path, corrupt):
    repo, _, _ = routed(tmp_path)
    with repo.transaction() as conn:
        if corrupt == 'index':
            conn.execute('DROP INDEX workflow_routing_v1_due')
        elif corrupt == 'marker':
            conn.execute('UPDATE workflow_schema_meta SET minimum_reader_version=19')
        elif corrupt == 'unknown':
            conn.execute('CREATE TABLE workflow_routing_unknown(x)')
        else:
            conn.execute('ALTER TABLE workflow_runs ADD COLUMN unexpected TEXT')
    with pytest.raises(WorkflowRepositoryError):
        repo.migrate_workflow_routing()


def test_mixed_due_queue_is_fair_and_indexes_exclude_graph_prefix(tmp_path):
    from hub.infrastructure import workflow_schema
    from hub.infrastructure.workflow_repository import WorkflowRepository
    from tests.test_workflow_dag_repository import create
    from tests.test_workflow_repository import OWNER, WORKSPACE, registered
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    for i in range(120):
        create(repo, 1, token=f'dag-token-{i:03}', workflow=f'dag-{i:03}')
    repo.create_or_get(OWNER, WORKSPACE, 'v1-later', client_token='v1-later', definition=registered(), now=200)
    other = 'other@example.test'
    repo.create_or_get(other, WORKSPACE, 'other-v1', client_token='other-v1', definition=registered(), now=200)
    claims = repo.claim_due(OWNER, worker_id='worker', now=201, limit=32)
    assert {item.workflow_id for item in claims} == {'workflow-a', 'v1-later'}
    assert repo.release_claims(claims, now=201, next_poll_at=202) == (True, True)
    fair = repo.claim_fair_due(worker_id='fair-worker', now=202, limit=3)
    assert {item.workflow_id for item in fair} == {'workflow-a', 'v1-later', 'other-v1'}
    assert {item.owner_id for item in fair[:2]} == {OWNER, other}
    with repo.transaction(write=False) as conn:
        for query, parameters, index in (
            (("SELECT workflow_id FROM workflow_runs INDEXED BY workflow_routing_v1_due WHERE owner_id=? AND workflow_definition_version=1 "
                f"AND {workflow_schema.SCHEDULABLE} AND next_poll_at<=? "
                "AND (lease_expires_at IS NULL OR lease_expires_at<=?) ORDER BY next_poll_at,workflow_id LIMIT ?"), (OWNER, 202, 202, 32), 'workflow_routing_v1_due'),
            (("SELECT workflow_id FROM workflow_runs INDEXED BY workflow_routing_v1_available WHERE owner_id=? AND workflow_definition_version=1 "
                f"AND {workflow_schema.SCHEDULABLE} AND {workflow_schema.AVAILABLE_AT}<=? "
                f"ORDER BY {workflow_schema.AVAILABLE_AT},workflow_id LIMIT 1"), (OWNER, 202), 'workflow_routing_v1_available'),
        ):
            plan = ' '.join(str(tuple(row)) for row in conn.execute('EXPLAIN QUERY PLAN ' + query, parameters))
            assert index in plan, plan
            assert 'TEMP B-TREE' not in plan
        assert conn.execute("SELECT count(*) FROM workflow_runs WHERE workflow_definition_version=2 AND lease_owner IS NOT NULL").fetchone()[0] == 0
