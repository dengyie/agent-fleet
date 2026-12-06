"""Whole-pair backup validates retained preparation facts and command metadata."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from fleet_core.workflow.contract import reference_values
from fleet_core.workflow.identity import canonical_json
from hub.domain.workflow_contract_types import (
    AuthorizedInputs,
    CatalogRef,
    CodeRevisionReference,
    ContextReference,
    InputBinding,
    NamedReference,
)
from hub.domain.workflow_dag_preparation import build_preparation_candidate
from hub.domain.workflow_identity import canonical_digest
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_schema import inspect_schema
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag import definition, parse, prior, step
from tests.test_workflow_dag_migration import declarations, inventory
from tests.test_workflow_dag_preparation_integration import make_original_slice
from tests.test_workflow_dag_preparation_receipts import make_dag_inputs
from tests.test_workflow_repository import OWNER, WORKSPACE


def prepared(tmp_path, *, ancestors=False, inputs=True, state='waiting_node', historical=False, marker=20):
    value = make_dag_inputs(tmp_path, ancestors=ancestors, inputs=inputs)
    value.prepare()
    if state == 'ready':
        command = value.lease()
        value.receipt(command)
        run = value.workflows.get(OWNER, value.claim.workflow_id)
        value.workflows.mark_dag_inputs_ready(value.claim, step_key='root', generation=1,
            expected_revision=run.revision, now=value.clock())
    if historical:
        with value.workflows.transaction() as connection:
            rows = connection.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (value.claim.workflow_id,)).fetchall()
            for raw in rows:
                row = dict(raw)
                connection.execute('UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key=?',
                    (value.claim.workflow_id, row['step_key']))
                row.update(generation=2, is_current=1, state='pending', resolved_snapshot=None,
                    resolved_digest=None, subject_digest=None, target_key=None, wait_deadline=None)
                connection.execute('INSERT INTO workflow_steps(' + ','.join(row) + ') VALUES(' +
                    ','.join('?' for _ in row) + ')', tuple(row.values()))
            connection.execute('UPDATE workflow_evidence SET is_current=0 WHERE workflow_id=?', (value.claim.workflow_id,))
    if marker != 20:
        with value.workflows.transaction() as connection:
            connection.execute('DROP INDEX workflow_preparation_v2_due')
            connection.execute('DROP INDEX workflow_preparation_v2_available')
            connection.execute('DROP INDEX workflow_preparation_command_assoc')
            connection.execute('DROP TABLE workflow_preparation_schema_meta')
            if marker == 18:
                connection.execute('DROP TABLE workflow_isolation_registrations')
                connection.execute('DROP TABLE workflow_isolation_schema_meta')
            connection.execute('UPDATE workflow_schema_meta SET minimum_reader_version=?', (marker,))
    return value


def backup(value, target):
    return PlatformBackupService().create_backup(value.workflows.db_path, value.artifacts.root, target)


def table_bytes(path):
    rows = inventory(path)
    return {name: rows.get(name, []) for name in ('workflow_steps', 'workflow_dag_edges', 'workflow_artifact_refs',
        'workflow_evidence', 'platform_commands', 'platform_command_outbox')}


@pytest.mark.parametrize('marker', [18, 19, 20])
@pytest.mark.parametrize('historical', [False, True])
def test_prepared_without_dispatch_round_trips_frozen_with_original_envelope_bytes(tmp_path, marker, historical):
    value = prepared(tmp_path, ancestors=True, historical=historical, marker=marker)
    before = table_bytes(value.workflows.db_path)
    target, restore = tmp_path / 'backup', tmp_path / 'restore'
    assert backup(value, target)['workflow']['minimum_reader_version'] == marker
    PlatformBackupService().inspect_backup(target)
    PlatformBackupService().restore_backup(target, restore)
    assert table_bytes(restore / 'platform.db') == before
    with sqlite3.connect(restore / 'platform.db') as connection:
        assert inspect_schema(connection)['admission_mode'] == 'frozen'
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                'workflow_dag_writer_leases', 'workflow_dag_root_reservations'):
            assert connection.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0


@pytest.mark.parametrize('marker', [18, 19, 20])
@pytest.mark.parametrize('corrupt', ['digest-only', 'snapshot-only', 'edge-only', 'missing-ancestor',
    'wrong-pin', 'extra-edge', 'input-missing', 'input-extra', 'input-triple', 'dispatch'])
def test_backup_rejects_partial_or_semantically_invalid_preparation_even_before_reader20(tmp_path, marker, corrupt):
    value = prepared(tmp_path, ancestors=True, marker=marker)
    with value.workflows.transaction() as connection:
        if corrupt in {'digest-only', 'snapshot-only', 'edge-only'}:
            assignment = {'digest-only': 'resolved_snapshot=NULL', 'snapshot-only': 'resolved_digest=NULL',
                'edge-only': 'resolved_snapshot=NULL,resolved_digest=NULL'}[corrupt]
            connection.execute('UPDATE workflow_steps SET ' + assignment + " WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
        elif corrupt == 'missing-ancestor':
            connection.execute("DELETE FROM workflow_dag_edges WHERE workflow_id=? AND producer_step='producer-b'", (value.claim.workflow_id,))
        elif corrupt == 'wrong-pin':
            raw = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=? AND step_key='producer-a'", (value.claim.workflow_id,)).fetchone())
            raw.update(generation=2, is_current=0)
            connection.execute('INSERT INTO workflow_steps(' + ','.join(raw) + ') VALUES(' + ','.join('?' for _ in raw) + ')', tuple(raw.values()))
            connection.execute("UPDATE workflow_dag_edges SET producer_generation=2 WHERE workflow_id=? AND producer_step='producer-a'", (value.claim.workflow_id,))
        elif corrupt == 'extra-edge':
            connection.execute("UPDATE workflow_steps SET resolved_snapshot=NULL,resolved_digest=NULL WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
            connection.execute("UPDATE workflow_dag_edges SET consumer_step='producer-a' WHERE workflow_id=? AND producer_step='producer-b'", (value.claim.workflow_id,))
        elif corrupt == 'input-missing':
            connection.execute("DELETE FROM workflow_artifact_refs WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
        elif corrupt == 'input-extra':
            row = dict(connection.execute("SELECT * FROM workflow_artifact_refs WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,)).fetchone())
            row['output_key'] = 'input:unexpected'
            connection.execute('INSERT INTO workflow_artifact_refs VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        elif corrupt == 'input-triple':
            connection.execute("UPDATE workflow_artifact_refs SET size=size+1 WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
        else:
            connection.execute('INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,payload_hash,target_key,created_at,updated_at) '
                "SELECT owner_id,workspace_id,workflow_id,step_key,generation,'forbidden-dispatch',?,'node-a',103,103 FROM workflow_steps WHERE workflow_id=? AND step_key='root'", ('a' * 64, value.claim.workflow_id))
    before = inventory(value.workflows.db_path), declarations(value.workflows.db_path)
    with pytest.raises(BackupError):
        backup(value, tmp_path / 'bad-backup')
    assert not (tmp_path / 'bad-backup').exists()
    assert (inventory(value.workflows.db_path), declarations(value.workflows.db_path)) == before


@pytest.mark.parametrize('marker', [18, 19, 20])
@pytest.mark.parametrize('historical', [False, True])
@pytest.mark.parametrize('table', ['workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
    'workflow_dag_writer_leases', 'workflow_dag_root_reservations'])
def test_backup_rejects_dag_execution_footprint_without_any_prepared_generation(tmp_path, marker, historical, table):
    """A DAG execution row cannot be hidden by deleting its preparation facts."""
    value = prepared(tmp_path, historical=historical, marker=marker)
    command = value.command_row()
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET resolved_snapshot=NULL,resolved_digest=NULL "
                           "WHERE workflow_id=?", (value.claim.workflow_id,))
        connection.execute("DELETE FROM workflow_dag_edges WHERE workflow_id=?", (value.claim.workflow_id,))
        connection.execute("DELETE FROM workflow_artifact_refs WHERE workflow_id=?", (value.claim.workflow_id,))
        common = {'owner_id': OWNER, 'workspace_id': WORKSPACE, 'workflow_id': value.claim.workflow_id,
            'step_key': 'root', 'generation': 1}
        dispatch = {'token': 'dispatch-without-preparation', 'payload_hash': 'a' * 64,
            'target_key': 'node-a', 'created_at': 103, 'updated_at': 103}
        if table == 'workflow_dag_writer_leases':
            row = common | dispatch
            connection.execute('INSERT INTO workflow_dispatches(' + ','.join(row) + ') VALUES(' +
                ','.join('?' for _ in row) + ')', tuple(row.values()))
        if table == 'workflow_dag_root_reservations':
            common = {key: value for key, value in common.items() if key not in {'step_key', 'generation'}}
        row = common | {
            'workflow_dispatches': dispatch,
            'workflow_budget_reservations': {'reserved_tokens': 0, 'reserved_requests': 0,
                'settlement': 'settled', 'created_at': 103, 'updated_at': 103},
            'capability_reservations': {'target_key': 'node-a', 'state': 'released', 'created_at': 103, 'updated_at': 103},
            'workflow_dag_writer_leases': {'writer_ref_id': 'writer', 'writer_ref_revision': 1,
                'dispatch_token': 'dispatch-without-preparation', 'state': 'released'},
            'workflow_dag_root_reservations': {'max_tokens': 0, 'max_requests': 0, 'settlement': 'settled'},
        }[table]
        connection.execute('INSERT INTO ' + table + '(' + ','.join(row) + ') VALUES(' +
            ','.join('?' for _ in row) + ')', tuple(row.values()))
        connection.execute("DELETE FROM platform_commands WHERE command_id=?", (command['command_id'],))
        connection.execute("DELETE FROM platform_command_outbox WHERE command_id=?", (command['command_id'],))
    with pytest.raises(BackupError):
        backup(value, tmp_path / 'bad-backup')
    assert not (tmp_path / 'bad-backup').exists()


@pytest.mark.parametrize('corrupt', ['missing', 'extra', 'extra-generation', 'extra-unprepared', 'outbox-missing',
    'outbox-extra', 'outbox-payload', 'owner_id', 'target_node', 'resource_id', 'action', 'retry_class',
    'run_id', 'grant_id', 'args_hash', 'idempotency_key', 'signature', 'expires_at', 'created_at',
    'arguments.generation', 'arguments.input_digest', 'arguments.ref_key', 'arguments.input_alias',
    'arguments.suffix', 'arguments.artifact_id', 'arguments.size', 'arguments.extra', 'arguments.duplicate',
    'result', 'ready-without-receipt'])
def test_backup_rejects_corrupt_command_associations_envelopes_outbox_and_success_result(tmp_path, corrupt):
    value = prepared(tmp_path)
    command = value.command_row()
    with value.workflows.transaction() as connection:
        if corrupt == 'missing':
            connection.execute('DELETE FROM platform_commands WHERE command_id=?', (command['command_id'],))
        elif corrupt.startswith('extra'):
            row = dict(command)
            row.update(command_id='receive-extra', idempotency_key='receive-extra')
            if corrupt != 'extra':
                arguments = json.loads(row['arguments'])
                arguments['generation' if corrupt == 'extra-generation' else 'step_key'] = 99 if corrupt == 'extra-generation' else 'absent'
                row['arguments'] = json.dumps(arguments, sort_keys=True, separators=(',', ':'))
            connection.execute('INSERT INTO platform_commands(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        elif corrupt == 'outbox-missing':
            connection.execute('DELETE FROM platform_command_outbox WHERE command_id=?', (command['command_id'],))
        elif corrupt == 'outbox-extra':
            connection.execute("INSERT INTO platform_command_outbox(command_id,event_type,payload,state,created_at,updated_at) VALUES(?,'extra','{}','pending',103,103)", (command['command_id'],))
        elif corrupt == 'outbox-payload':
            connection.execute("UPDATE platform_command_outbox SET payload='{}' WHERE command_id=?", (command['command_id'],))
        elif corrupt == 'ready-without-receipt':
            connection.execute("UPDATE workflow_steps SET state='ready' WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
        elif corrupt == 'result':
            connection.execute("UPDATE platform_commands SET status='succeeded',result='{}' WHERE command_id=?", (command['command_id'],))
        elif corrupt.startswith('arguments.'):
            arguments = json.loads(command['arguments'])
            key = corrupt.partition('.')[2]
            arguments[key] = {'generation': 2, 'input_digest': 'f' * 64, 'ref_key': 'wrong', 'input_alias': '../escape',
                'suffix': '.sh', 'artifact_id': 'other', 'size': True, 'extra': 'unexpected'}.get(key)
            raw = json.dumps(arguments, sort_keys=True, separators=(',', ':'))
            if key == 'duplicate':
                raw = command['arguments'][:-1] + ',"generation":1}'
            connection.execute('UPDATE platform_commands SET arguments=? WHERE command_id=?', (raw, command['command_id']))
        else:
            replacement = {'owner_id': 'other', 'target_node': 'other', 'resource_id': 'other', 'action': 'other',
                'retry_class': 'read_only', 'run_id': 'other', 'grant_id': 'a' * 64, 'args_hash': 'b' * 64,
                'idempotency_key': 'other', 'signature': 'not-base64', 'expires_at': 999999, 'created_at': 100000}[corrupt]
            connection.execute('UPDATE platform_commands SET ' + corrupt + '=? WHERE command_id=?', (replacement, command['command_id']))
    with pytest.raises(BackupError):
        backup(value, tmp_path / 'bad-backup')
    assert not (tmp_path / 'bad-backup').exists()


def test_prepared_backup_preserves_unassociated_v1_receive_prefix_orphan_outbox(tmp_path):
    """The outbox has no workflow FK or DAG identity; prefix alone is not ownership."""
    value = prepared(tmp_path)
    with value.workflows.transaction() as connection:
        connection.execute("INSERT INTO platform_command_outbox(command_id,event_type,payload,state,created_at,updated_at) "
            "VALUES('receive-v1-orphan','command_queued','{}','pending',103,103)")
    target = tmp_path / 'backup'
    assert backup(value, target)['workflow']['minimum_reader_version'] == 20
    PlatformBackupService().inspect_backup(target)


@pytest.mark.parametrize('state', ['queued', 'leased', 'accepted', 'running', 'succeeded', 'failed', 'unknown', 'expired'])
def test_retained_expired_or_disabled_runtime_authority_does_not_invalidate_offline_history(tmp_path, state):
    value = prepared(tmp_path)
    command = value.lease()
    if state == 'succeeded':
        value.receipt(command)
    else:
        with value.workflows.transaction() as connection:
            connection.execute('UPDATE platform_commands SET status=? WHERE command_id=?', (state, command['command_id']))
    with value.workflows.transaction() as connection:
        connection.execute('UPDATE nodes SET enabled=0')
        connection.execute('UPDATE node_credentials SET enabled=0')
        connection.execute('UPDATE workspaces SET enabled=0')
        connection.execute('UPDATE workflow_runs SET pause_requested=1,cancel_requested=1,lease_expires_at=1')
    value.clock.now = 100000
    assert backup(value, tmp_path / 'backup')['workflow']['minimum_reader_version'] == 20


def test_offline_signature_syntax_does_not_claim_trusted_cryptographic_verification(tmp_path):
    value = prepared(tmp_path)
    with value.workflows.transaction() as connection:
        connection.execute('UPDATE platform_commands SET signature=?', (base64.b64encode(b'x' * 64).decode(),))
    assert backup(value, tmp_path / 'backup')
    assert value.ready() is False


@pytest.mark.parametrize('inputs', [False, True])
def test_hub_target_none_has_no_node_commands_and_remains_valid(tmp_path, inputs):
    from tests.test_workflow_dag_preparation_repository import candidate_for, freeze
    value = make_dag_inputs(tmp_path, inputs=inputs)
    run = value.workflows.get(OWNER, value.claim.workflow_id)
    freeze(value.workflows, value.claim, candidate_for(value.workflows, run, target=None))
    assert backup(value, tmp_path / 'backup')
    assert value.count('platform_commands') == 0


def test_semantic_tampering_rejected_on_inspect_and_restore_before_destination_publication(tmp_path):
    value = prepared(tmp_path)
    root = tmp_path / 'backup'
    backup(value, root)
    with sqlite3.connect(root / 'platform.db') as connection:
        connection.execute('DELETE FROM platform_command_outbox')
    envelope = json.loads((root / 'backup.json').read_text(encoding='utf-8'))
    raw = (root / 'platform.db').read_bytes()
    envelope['database'].update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    (root / 'backup.json').write_text(json.dumps(envelope, sort_keys=True, separators=(',', ':')), encoding='utf-8')
    for action in (lambda: PlatformBackupService().inspect_backup(root),
            lambda: PlatformBackupService().restore_backup(root, tmp_path / 'restore')):
        with pytest.raises(BackupError):
            action()
    assert not (tmp_path / 'restore').exists()


def test_encrypted_prepared_pair_restores_frozen_preserving_original_commands(tmp_path):
    value = prepared(tmp_path, state='ready', historical=True)
    before = table_bytes(value.workflows.db_path)
    service, key = PlatformBackupService(), b'k' * 32
    service.create_encrypted_backup(value.workflows.db_path, value.artifacts.root, tmp_path / 'encrypted', key, 'key')
    service.inspect_encrypted_backup(tmp_path / 'encrypted', key=key)
    service.restore_encrypted_backup(tmp_path / 'encrypted', tmp_path / 'restore', key)
    assert table_bytes(tmp_path / 'restore' / 'platform.db') == before
    with sqlite3.connect(tmp_path / 'restore' / 'platform.db') as connection:
        assert inspect_schema(connection)['admission_mode'] == 'frozen'


def test_no_input_prepared_consumer_requires_its_original_finite_deadline(tmp_path):
    value = prepared(tmp_path, inputs=False)
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET wait_deadline=NULL WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
    with pytest.raises(BackupError):
        backup(value, tmp_path / 'bad-backup')


@pytest.mark.parametrize('corrupt', ['target-only', 'ready-without-freeze'])
@pytest.mark.parametrize('marker', [18, 19, 20])
def test_backup_rejects_root_preparation_without_resolved_pair_or_edges(tmp_path, corrupt, marker):
    value = prepared(tmp_path, inputs=False, marker=marker)
    assert value.workflows.get(OWNER, value.claim.workflow_id).workflow_definition_version == 2
    with value.workflows.transaction() as connection:
        connection.execute('UPDATE workflow_steps SET resolved_snapshot=NULL,resolved_digest=NULL,state=?,target_key=? '
            "WHERE owner_id=? AND workflow_id=? AND step_key='root'",
            ('waiting_node' if corrupt == 'target-only' else 'ready',
             'node-a' if corrupt == 'target-only' else None, OWNER, value.claim.workflow_id))
        assert connection.execute('SELECT count(*) FROM workflow_dag_edges WHERE workflow_id=?',
                                  (value.claim.workflow_id,)).fetchone()[0] == 0
        assert connection.execute('SELECT count(*) FROM platform_commands').fetchone()[0] == 0
    before = inventory(value.workflows.db_path), declarations(value.workflows.db_path)
    with pytest.raises(BackupError, match='dag_preparation_facts_invalid'):
        backup(value, tmp_path / 'bad-backup')
    assert not (tmp_path / 'bad-backup').exists()
    assert (inventory(value.workflows.db_path), declarations(value.workflows.db_path)) == before


def test_prepared_backup_ignores_other_owner_same_workflow_associations(tmp_path, monkeypatch):
    """A foreign command's workflow argument is not an association in this owner."""
    from hub.infrastructure import platform_backup

    value = prepared(tmp_path)
    assert value.workflows.get(OWNER, value.claim.workflow_id).workflow_definition_version == 2
    audited = []
    associations = platform_backup._prepared_command_associations

    def audit(connection, *, owner, workflow):
        audited.append((owner, workflow))
        return associations(connection, owner=owner, workflow=workflow)

    monkeypatch.setattr(platform_backup, '_prepared_command_associations', audit)
    with value.workflows.transaction() as connection:
        row = dict(connection.execute('SELECT * FROM platform_commands LIMIT 1').fetchone())
        arguments = json.loads(row['arguments'])
        arguments['step_key'] = 'another-owners-only-step'
        row.update(command_id='receive-foreign-owner', idempotency_key='receive-foreign-owner',
                   owner_id='another-owner@example.test', target_node='another-node',
                   arguments=json.dumps(arguments, sort_keys=True, separators=(',', ':')))
        connection.execute('INSERT INTO platform_commands(' + ','.join(row) + ') VALUES(' +
                           ','.join('?' for _ in row) + ')', tuple(row.values()))

    result = backup(value, tmp_path / 'backup')
    assert result['workflow']['minimum_reader_version'] == 20
    assert (OWNER, value.claim.workflow_id) in audited


@pytest.mark.parametrize('corrupt', ['digest-only', 'extra-edge', 'extra-command'])
def test_reader19_migration_prebackup_rejects_existing_preparation_gap_without_schema_changes(tmp_path, corrupt):
    value = prepared(tmp_path, ancestors=True, marker=19)
    with value.workflows.transaction() as connection:
        if corrupt == 'digest-only':
            connection.execute("UPDATE workflow_steps SET resolved_snapshot=NULL WHERE workflow_id=? AND step_key='root'", (value.claim.workflow_id,))
        elif corrupt == 'extra-edge':
            connection.execute("UPDATE workflow_dag_edges SET consumer_step='producer-a' WHERE workflow_id=? AND producer_step='producer-b'", (value.claim.workflow_id,))
        else:
            row = dict(connection.execute('SELECT * FROM platform_commands').fetchone())
            row.update(command_id='receive-extra', idempotency_key='receive-extra')
            connection.execute('INSERT INTO platform_commands(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
    before = inventory(value.workflows.db_path), declarations(value.workflows.db_path)
    with pytest.raises(Exception, match='workflow_preparation_backup_failed'):
        value.workflows.migrate_workflow_preparation(enabled=True, artifact_root=value.artifacts.root,
            backup_root=tmp_path / 'pre-preparation-again')
    assert (inventory(value.workflows.db_path), declarations(value.workflows.db_path)) == before
    assert not (tmp_path / 'pre-preparation-again').exists()


def test_prepared_history_pages_more_than32_generations_without_truncation_or_repeated_schema_reads(tmp_path, monkeypatch):
    from hub.infrastructure import platform_backup
    from hub.infrastructure.workflow_dag_preparation_reader import (
        WorkflowDagPreparationReader,
    )
    from tests.test_workflow_dag import definition, step
    from tests.test_workflow_dag_preparation_repository import (
        candidate_for,
        freeze,
        prepared_store,
    )
    data = definition([step('root')])
    data['steps'][0]['contract']['budget']['max_generations'] = 65
    repo, run, claim = prepared_store(tmp_path, graph=data)
    freeze(repo, claim, candidate_for(repo, run))
    with repo.transaction() as connection:
        row = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=? AND step_key='root'", (run.workflow_id,)).fetchone())
        connection.execute("UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key='root'", (run.workflow_id,))
        from fleet_core.workflow.contract import parse_resolved
        # Generation is a row identity and is absent from the resolved payload;
        # the original root snapshot is valid for each retained no-input freeze.
        assert parse_resolved(row['resolved_snapshot']).step_key == 'root'
        for generation in range(2, 66):
            new = row | {'generation': generation, 'is_current': int(generation == 65)}
            connection.execute('INSERT INTO workflow_steps(' + ','.join(new) + ') VALUES(' + ','.join('?' for _ in new) + ')', tuple(new.values()))
    read = WorkflowDagPreparationReader._read_bound
    generations, schemas = [], []
    inspect = platform_backup.inspect_schema

    def counted(self, *args, **kwargs):
        generations.append(kwargs['generation'])
        assert kwargs['schema_inspected'] is True
        return read(self, *args, **kwargs)

    def inspected(connection):
        schemas.append(1)
        return inspect(connection)

    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN')
        inspect_schema(connection)
        monkeypatch.setattr(WorkflowDagPreparationReader, '_read_bound', counted)
        monkeypatch.setattr(platform_backup, 'inspect_schema', inspected)
        platform_backup._validate_prepared_workflows(connection)
    assert generations == list(range(1, 66)) and schemas == []


def test_offline_run_pages_more_than128_dags_without_second_connection_or_caller_mutation(tmp_path, monkeypatch):
    from hub.infrastructure import platform_backup
    from tests.test_workflow_dag_preparation_repository import prepared_store
    from tests.test_workflow_dag_repository import create
    repo, _, _ = prepared_store(tmp_path)
    for index in range(129):
        create(repo, 1, token=f'page-token-{index}', workflow=f'page-workflow-{index}')
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN')
        inspect_schema(connection)
        before = connection.row_factory, connection.in_transaction, connection.total_changes
        trace = []
        connection.set_trace_callback(trace.append)
        monkeypatch.setattr(sqlite3, 'connect', lambda *_a, **_k: pytest.fail('offline reopened snapshot'))
        platform_backup._validate_prepared_workflows(connection)
        assert (connection.row_factory, connection.in_transaction, connection.total_changes) == before
        assert all(sql.lstrip().upper().startswith(('SELECT', 'PRAGMA')) for sql in trace)
        assert sum('SELECT rowid,owner_id,workflow_id FROM workflow_runs' in sql for sql in trace) == 3


def _publish_backup_fixture(value, tmp_path, raw, name):
    path = tmp_path / name
    path.write_bytes(raw)
    return value.artifacts.put_file(OWNER, WORKSPACE, path, name=name)


def _code_envelope(revision):
    return canonical_json({'schema_version': 1, 'executor_id': 'executor',
        'source_revision': reference_values((NamedReference('source', revision),))[0]})


def _replace_backup_fixture_graph(workflows, workflow_id, data):
    """Change only an unprepared fixture, including its original request digest."""
    graph = parse(data)
    digest = hashlib.sha256(graph.snapshot).hexdigest()
    with workflows.transaction() as connection:
        conversation, = connection.execute(
            'SELECT conversation_id FROM workflow_runs WHERE workflow_id=?', (workflow_id,)).fetchone()
        request = canonical_digest({'workspace_id': WORKSPACE, 'conversation_id': conversation,
            'definition_digest': digest})
        connection.execute('UPDATE workflow_runs SET definition_snapshot=?,definition_digest=?,request_digest=? '
            'WHERE workflow_id=?', (graph.snapshot, digest, request, workflow_id))
        for item in graph.steps:
            connection.execute('UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=? AND step_key=?',
                (item.contract.snapshot, workflow_id, item.step_key))
    return graph, digest


def _prior_code_backup_fixture(tmp_path, *, state='waiting_node', historical=False, schema=None):
    """Publish real JSON, then use original coordinator, signed receive and Node."""
    value = make_original_slice(tmp_path, family='prior_code')
    source = value.fixture.candidate.resolution.resolved.contract.input_refs[0].reference
    revision = CodeRevisionReference('fixture-repository', 'a' * 40, 'b' * 40, 'c' * 40, source)
    if schema is not None:
        current = value.workflows.get(OWNER, value.fixture.claim.workflow_id)
        data = json.loads(current.definition_snapshot)
        data['steps'][0]['contract']['output_specs'][0]['result_schema'] = schema
        _graph, digest = _replace_backup_fixture_graph(value.workflows, current.workflow_id, data)
        registration, = value.coordinator.dag_preparations.values()
        registration = replace(registration, definition_digest=digest)
        value.coordinator.dag_preparations = {
            (OWNER, WORKSPACE, digest, registration.step_key): registration}
    raw = _code_envelope(revision)
    publication = _publish_backup_fixture(value, tmp_path, raw, 'selected-publication.json')
    workflow = value.fixture.claim.workflow_id
    with value.workflows.transaction() as connection:
        connection.execute('UPDATE workflow_artifact_refs SET artifact_id=?,sha256=?,size=? '
            "WHERE workflow_id=? AND step_key='producer-a' AND generation=1 AND output_key='output:source'",
            (publication['artifact_id'], publication['sha256'], publication['size'], workflow))
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert value.step().state == 'waiting_node'
    arguments = value.command()['arguments']
    assert (arguments['artifact_id'], arguments['sha256'], arguments['size']) == (
        source.artifact_id, source.sha256, source.size)
    assert arguments['artifact_id'] != publication['artifact_id']
    if state == 'ready':
        assert value.node.poll_once(limit=1) == {'ok': True, 'commands': 1, 'receipts': 1}
        assert value.received_bytes() == value.source_bytes
        value.clock.now += 1
        assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
        assert value.step().state == 'ready'
    else:
        assert state == 'waiting_node'
    if historical:
        from tests.test_workflow_dag_preparation_receipts import _regenerate_step

        for key in ('producer-a', 'producer-b', 'root'):
            _regenerate_step(value.fixture, key)
        # This current code output is valid inventory but is deliberately not
        # a JSON envelope. Only the retained consumer's generation-1 pin is read.
        later = _publish_backup_fixture(value, tmp_path, b'unconsumed current generation', 'later-output.json')
        with value.workflows.transaction() as connection:
            connection.execute('UPDATE workflow_artifact_refs SET artifact_id=?,sha256=?,size=? '
                "WHERE workflow_id=? AND step_key='producer-a' AND generation=2 AND output_key='output:source'",
                (later['artifact_id'], later['sha256'], later['size'], workflow))
    assert all(count == 0 for count in value.execution_inventory().values())
    return value, publication, revision


def _assert_restored_p1_frozen(root, before, ddl):
    assert table_bytes(root / 'platform.db') == before
    assert declarations(root / 'platform.db') == ddl
    with sqlite3.connect(root / 'platform.db') as connection:
        metadata = inspect_schema(connection)
        assert (metadata['minimum_reader_version'], metadata['admission_mode']) == (20, 'frozen')
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                'capability_step_bindings', 'workflow_dag_writer_leases', 'workflow_dag_root_reservations'):
            if table == 'capability_step_bindings' and not connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            assert connection.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0


@pytest.mark.parametrize('state', ['waiting_node', 'ready'])
@pytest.mark.parametrize('historical', [False, True])
@pytest.mark.parametrize('encrypted', [False, True])
def test_p1_real_code_publication_round_trips_exact_history_and_commands_frozen(
        tmp_path, monkeypatch, state, historical, encrypted):
    from hub.infrastructure import platform_backup

    value, publication, revision = _prior_code_backup_fixture(tmp_path, state=state, historical=historical)
    before = table_bytes(value.workflows.db_path)
    ddl = declarations(value.workflows.db_path)
    parsed = []
    original_parser = platform_backup.parse_code_publication

    def parse_selected(raw, spec):
        parsed.append(raw)
        assert raw == _code_envelope(revision)
        return original_parser(raw, spec)

    def forbidden(*_args, **_kwargs):
        pytest.fail('offline backup consulted live ArtifactStore')

    monkeypatch.setattr(platform_backup, 'parse_code_publication', parse_selected)
    for method in ('get', 'read', 'open_verified'):
        monkeypatch.setattr(ArtifactStore, method, forbidden)
    service, target, restore = PlatformBackupService(), tmp_path / 'p1-backup', tmp_path / 'p1-restore'
    if encrypted:
        key = b'p' * 32
        service.create_encrypted_backup(value.workflows.db_path, value.artifacts.root, target, key, 'p1-key')
        assert service.inspect_encrypted_backup(target)['verified'] is False
        assert service.inspect_encrypted_backup(target, key=key, expected_key_id='p1-key')['verified'] is True
        service.restore_encrypted_backup(target, restore, key, expected_key_id='p1-key')
    else:
        assert service.create_backup(value.workflows.db_path, value.artifacts.root, target)['workflow'][
            'minimum_reader_version'] == 20
        assert service.inspect_backup(target)['workflow']['minimum_reader_version'] == 20
        service.restore_backup(target, restore)
    assert parsed
    assert table_bytes(value.workflows.db_path) == before
    _assert_restored_p1_frozen(restore, before, ddl)
    assert (restore / 'artifacts' / publication['artifact_id'] / 'content').read_bytes() == _code_envelope(revision)
    assert (restore / 'artifacts' / revision.source_bundle.artifact_id / 'content').read_bytes() == value.source_bytes


def _rehash_p1_backup(root, *, artifact_id=None, raw=None):
    """Keep outer integrity valid so tests reach the semantic closure checks."""
    path = root / 'backup.json'
    envelope = json.loads(path.read_text(encoding='utf-8'))
    if artifact_id is not None:
        directory = root / 'artifacts' / artifact_id
        (directory / 'content').write_bytes(raw)
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        manifest_path.write_bytes(canonical_json(manifest))
        entry = next(item for item in envelope['artifacts'] if item['artifact_id'] == artifact_id)
        entry.update(size=manifest['size'], sha256=manifest['sha256'],
            manifest_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest())
        with sqlite3.connect(root / 'platform.db') as connection:
            connection.execute('UPDATE workflow_artifact_refs SET sha256=?,size=? '
                "WHERE artifact_id=? AND output_key='output:source'", (entry['sha256'], entry['size'], artifact_id))
    database = (root / 'platform.db').read_bytes()
    envelope['database'].update(size=len(database), sha256=hashlib.sha256(database).hexdigest())
    path.write_bytes(canonical_json(envelope))


@pytest.mark.parametrize('corrupt', ['not-json', 'unknown-envelope-field', 'duplicate-envelope-key',
    'result-schema', 'source-missing', 'source-triple', 'revision-conflict', 'publication-cross-scope'])
def test_p1_rehashed_envelope_and_source_semantic_corruption_rejected_on_inspect_restore(tmp_path, corrupt):
    schema = {'type': 'object', 'properties': {'repository_id': {'const': 'fixture-repository'}}}
    value, publication, revision = _prior_code_backup_fixture(tmp_path, schema=schema)
    root = tmp_path / 'p1-backup'
    service = PlatformBackupService()
    service.create_backup(value.workflows.db_path, value.artifacts.root, root)
    raw = _code_envelope(revision)
    payload = json.loads(raw)
    if corrupt == 'not-json':
        raw = b'not-json'
    elif corrupt == 'unknown-envelope-field':
        payload['unexpected'] = True
        raw = canonical_json(payload)
    elif corrupt == 'duplicate-envelope-key':
        raw = b'{"schema_version":1,' + raw[1:]
    elif corrupt == 'result-schema':
        payload['source_revision']['repository_id'] = 'schema-forbidden-repository'
        raw = canonical_json(payload)
    elif corrupt == 'source-missing':
        payload['source_revision']['source_bundle']['artifact_id'] = 'missing-source-bundle'
        raw = canonical_json(payload)
    elif corrupt == 'source-triple':
        payload['source_revision']['source_bundle']['sha256'] = 'f' * 64
        raw = canonical_json(payload)
    elif corrupt == 'revision-conflict':
        payload['source_revision']['head_commit'] = 'd' * 40
        raw = canonical_json(payload)
    else:
        manifest = root / 'artifacts' / publication['artifact_id'] / 'manifest.json'
        data = json.loads(manifest.read_text(encoding='utf-8'))
        data['workspace_id'] = 'another-workspace'
        manifest.write_bytes(canonical_json(data))
    _rehash_p1_backup(root, artifact_id=publication['artifact_id'], raw=raw)
    before = table_bytes(value.workflows.db_path)
    for action in (lambda: service.inspect_backup(root),
            lambda: service.restore_backup(root, tmp_path / 'p1-restore')):
        with pytest.raises(BackupError):
            action()
    assert not (tmp_path / 'p1-restore').exists()
    assert table_bytes(value.workflows.db_path) == before


@pytest.mark.parametrize('kind', ['publication', 'source-bundle'])
@pytest.mark.parametrize('corrupt', ['omission', 'content-tamper'])
def test_p1_publication_and_source_bundle_files_are_required_by_create_inspect_restore(tmp_path, kind, corrupt):
    value, publication, revision = _prior_code_backup_fixture(tmp_path)
    service, root = PlatformBackupService(), tmp_path / 'p1-backup'
    service.create_backup(value.workflows.db_path, value.artifacts.root, root)
    artifact_id = publication['artifact_id'] if kind == 'publication' else revision.source_bundle.artifact_id
    for artifact_root in (root / 'artifacts', value.artifacts.root):
        content = artifact_root / artifact_id / 'content'
        original = content.read_bytes()
        if corrupt == 'omission':
            # Preserve exact fixture bytes for inspection; no evidence is deleted.
            content.rename(content.with_name('omitted-content'))
        else:
            content.write_bytes(original + b'tampered')
    before = table_bytes(value.workflows.db_path)
    for action in (lambda: service.create_backup(value.workflows.db_path, value.artifacts.root, tmp_path / 'bad-create'),
            lambda: service.inspect_backup(root), lambda: service.restore_backup(root, tmp_path / 'bad-restore')):
        with pytest.raises(BackupError):
            action()
    assert not (tmp_path / 'bad-create').exists()
    assert not (tmp_path / 'bad-restore').exists()
    assert table_bytes(value.workflows.db_path) == before


def test_p1_staged_material_reader_reads_only_envelope_not_live_store_or_source_archive(tmp_path, monkeypatch):
    from hub.infrastructure import platform_backup
    from hub.infrastructure.workflow_dag_preparation_reader import (
        WorkflowDagPreparationReader,
    )

    value, publication, revision = _prior_code_backup_fixture(tmp_path, historical=True)
    root = tmp_path / 'p1-backup'
    PlatformBackupService().create_backup(value.workflows.db_path, value.artifacts.root, root)
    checks, reads = [], []
    opened = Path.open

    def read_only_envelope(path, *args, **kwargs):
        assert path.name == 'content' and path.parent.name == publication['artifact_id']
        assert path.is_relative_to(root / 'artifacts')
        reads.append(path)
        return opened(path, *args, **kwargs)

    def check(owner, workspace, artifact_id, sha256, size):
        checks.append((owner, workspace, artifact_id, sha256, size))

    with value.workflows.transaction(write=False) as connection:
        facts = WorkflowDagPreparationReader(value.workflows).read_metadata(OWNER, value.fixture.claim.workflow_id,
            step_key='root', generation=1, connection=connection)
        monkeypatch.setattr(Path, 'open', read_only_envelope)
        for method in ('get', 'read', 'open_verified'):
            monkeypatch.setattr(ArtifactStore, method,
                lambda *_a, **_k: pytest.fail('staged reader consulted live ArtifactStore'))
        materials = platform_backup._staged_prepared_code_materials(facts, root / 'artifacts', check)
    assert len(reads) == len(materials) == 1
    assert materials[0].producer.generation == 1
    assert [item[2] for item in checks] == [publication['artifact_id'], revision.source_bundle.artifact_id]
    assert materials[0].source_bundle == revision.source_bundle


def test_p1_context_only_memory_has_empty_selection_and_still_uses_full_validation(tmp_path, monkeypatch):
    from hub.infrastructure import platform_backup

    value = make_dag_inputs(tmp_path, inputs=False)
    data = definition([step('root')])
    data['steps'][0]['contract']['context_refs'] = [
        {'ref_key': 'memory', 'kind': 'memory', 'ref_id': 'fixed', 'revision': 1}]
    graph, _digest = _replace_backup_fixture_graph(value.workflows, value.claim.workflow_id, data)
    current = WorkflowDagExecutionReader(value.workflows).read(OWNER, value.claim.workflow_id)
    resolution = resolve_execution_contract(current, AuthorizedInputs(OWNER, WORKSPACE, 'root', CatalogRef('executor', 1),
        (InputBinding('memory', OWNER, WORKSPACE, ContextReference('memory', 'fixed', 1)),)))
    candidate = build_preparation_candidate(current, step_key='root', resolution=resolution, input_target=None)
    value.workflows.freeze_inputs(value.claim, step_key='root', generation=1, resolved=resolution.resolved,
        expected_revision=candidate.workflow_revision, now=value.clock(), dag_candidate=candidate)
    validated, selected = [], []
    validate = platform_backup.validate_persisted_preparation
    select = platform_backup.selected_prepared_code_outputs

    def full(facts, *, code_materials=()):
        assert code_materials == ()
        assert facts.consumer.step.step_key == 'root'
        validated.append(facts)
        return validate(facts, code_materials=code_materials)

    def empty(facts):
        result = select(facts)
        assert result == ()
        selected.append(facts)
        return result

    monkeypatch.setattr(platform_backup, 'validate_persisted_preparation', full)
    monkeypatch.setattr(platform_backup, 'selected_prepared_code_outputs', empty)
    monkeypatch.setattr(platform_backup, 'parse_code_publication',
        lambda *_a, **_k: pytest.fail('memory context parsed as code'))
    before = table_bytes(value.workflows.db_path)
    root = tmp_path / 'context-backup'
    backup(value, root)
    PlatformBackupService().inspect_backup(root)
    PlatformBackupService().restore_backup(root, tmp_path / 'context-restore')
    assert selected and len(validated) == len(selected)
    assert graph.steps[0].contract.context_refs
    _assert_restored_p1_frozen(tmp_path / 'context-restore', before, declarations(value.workflows.db_path))


def test_p1_backup_rejects_illegal_prior_code_context_without_broadening_context_schema(tmp_path):
    value = prepared(tmp_path, inputs=False)
    root = tmp_path / 'context-backup'
    backup(value, root)
    with sqlite3.connect(root / 'platform.db') as connection:
        workflow, raw = connection.execute(
            "SELECT workflow_id,contract_snapshot FROM workflow_steps WHERE step_key='root'").fetchone()
        contract = json.loads(raw)
        contract['context_refs'] = [prior('producer-a')]
        connection.execute('UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=? AND step_key=?',
            (canonical_json(contract), workflow, 'root'))
    _rehash_p1_backup(root)
    for action in (lambda: PlatformBackupService().inspect_backup(root),
            lambda: PlatformBackupService().restore_backup(root, tmp_path / 'context-restore')):
        with pytest.raises(BackupError):
            action()
    assert not (tmp_path / 'context-restore').exists()
