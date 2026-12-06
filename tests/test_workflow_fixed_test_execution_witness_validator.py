from __future__ import annotations

import hashlib
import sqlite3

import pytest

from test_workflow_fixed_test_execution_witness_http import _post, candidate, _identity_tamper
from test_workflow_fixed_test_authenticated_node import authenticated
from hub.infrastructure import workflow_fixed_test_execution_witness_schema as witness_schema
from hub.infrastructure.platform_backup import PlatformBackupService


def test_offline_validator_rejects_witness_credential_commitment_drift(candidate):
    response = _post(candidate)
    assert response.status_code == 200, response.get_json()
    repository = candidate.setup.value.workflows
    with repository.transaction(write=False) as connection:
        assert witness_schema.validate_snapshot(connection)

    with sqlite3.connect(repository.db_path) as connection:
        connection.execute(
            f"UPDATE {witness_schema.WITNESS_TABLE} SET credential_digest=? WHERE command_id=?",
            ("0" * 64, candidate.setup.dispatch.command_id),
        )

    with repository.transaction(write=False) as connection:
        with pytest.raises(witness_schema.WorkflowFixedTestExecutionWitnessSchemaError,
                           match="workflow_fixed_test_execution_witness"):
            witness_schema.validate_snapshot(connection)


@pytest.mark.parametrize('table,column,value', [
    ('platform_commands', 'signature', 'A' * 88),
    ('platform_commands', 'status', 'unknown'),
    ('platform_commands', 'status', 'failed'),
    ('platform_command_receipt_provenance', 'command_digest', '0' * 64),
    ('platform_command_receipt_provenance', 'result_digest', '0' * 64),
    ('platform_command_receipt_provenance', 'command_public_key', b'0' * 32),
    ('platform_command_receipt_provenance', 'received_at', 0.0),
    ('platform_command_receipt_provenance', 'worker_id', 'x' * 129),
    ('platform_node_journal_receipts', 'receipt_digest', '0' * 64),
    ('platform_fixed_test_execution_witnesses', 'owner_id', 'another-owner'),
    ('platform_fixed_test_execution_witnesses', 'workspace_id', 'another-workspace'),
    ('workflow_fixed_test_contexts', 'context_digest', '0' * 64),
    ('platform_fixed_test_closure_publications', 'closure_digest', '0' * 64),
    ('platform_fixed_test_closure_publications', 'publication_state', 'invalid'),
    ('platform_commands', 'result', '{}'),
])
def test_offline_validator_rejects_original_binding_drift(candidate, table, column, value):
    response = _post(candidate)
    assert response.status_code == 200, response.get_json()
    repository = candidate.setup.value.workflows
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute('PRAGMA ignore_check_constraints=ON')
        connection.execute(f'UPDATE {table} SET {column}=? WHERE command_id=?',
                           (value, candidate.setup.dispatch.command_id))
    with repository.transaction(write=False) as connection:
        with pytest.raises(witness_schema.WorkflowFixedTestExecutionWitnessSchemaError):
            witness_schema.validate_snapshot(connection)


@pytest.mark.parametrize('identity_field', [
    'source_receipt_digest', 'credential_digest', 'context_digest', 'closure_digest',
])
def test_offline_validator_rejects_rehashed_parseable_witness(candidate, identity_field):
    import base64

    assert _post(candidate).status_code == 200
    forged = _identity_tamper(candidate, identity_field, '0' * 64)['execution_witness']
    raw = base64.b64decode(forged['witness_bytes'], validate=True)
    with candidate.setup.value.workflows.transaction() as connection:
        connection.execute(f'UPDATE {witness_schema.WITNESS_TABLE} SET witness_bytes=?,witness_digest=?,witness_size=? '
                           'WHERE command_id=?', (raw, forged['witness_digest'], len(raw), candidate.body['command_id']))
        with pytest.raises(witness_schema.WorkflowFixedTestExecutionWitnessSchemaError):
            witness_schema.validate_snapshot(connection)


@pytest.mark.parametrize('table,column,value', [
    ('platform_fixed_test_qualification_observations', 'issuer_id', 'another-controller'),
    ('platform_fixed_test_qualification_observations', 'credential_fingerprint', '0' * 64),
    ('platform_fixed_test_sandbox_registrations', 'registration_digest', '0' * 64),
])
def test_offline_validator_rejects_qualification_history_drift(candidate, table, column, value):
    assert _post(candidate).status_code == 200
    with candidate.setup.value.workflows.transaction() as connection:
        connection.execute(f'UPDATE {table} SET {column}=? WHERE registration_id=?',
                           (value, candidate.setup.registered.registration_id))
        with pytest.raises(witness_schema.WorkflowFixedTestExecutionWitnessSchemaError):
            witness_schema.validate_snapshot(connection)


def test_restore_marker_alone_cannot_bypass_success_result_binding(candidate):
    assert _post(candidate).status_code == 200
    repository = candidate.setup.value.workflows
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute('UPDATE platform_commands SET status=?,result=? WHERE command_id=?', (
            'unknown', '{"reason":"restored_backup_requires_reconciliation"}',
            candidate.setup.dispatch.command_id,
        ))
    with repository.transaction(write=False) as connection:
        with pytest.raises(witness_schema.WorkflowFixedTestExecutionWitnessSchemaError):
            witness_schema.validate_snapshot(connection)


@pytest.mark.parametrize('encrypted', [False, True])
def test_valid_historical_witness_survives_rotation_revocation_and_restore(candidate, tmp_path, encrypted):
    assert _post(candidate).status_code == 200
    setup = candidate.setup
    repository = setup.value.workflows
    setup.app.extensions['fleet']['platform_repository'].provision_node_credential(
        setup.dispatch.context.owner_id, setup.dispatch.context.node_id, secret='r' * 40,
    )
    with repository.transaction() as connection:
        connection.execute(
            'UPDATE platform_fixed_test_sandbox_registrations SET lifecycle=?,retired_at=?,'
            'retired_actor_id=?,retirement_reason=? WHERE registration_id=?',
            ('revoked', setup.value.clock() + 1, 'admin', 'historical verification',
             setup.registered.registration_id),
        )
        assert witness_schema.validate_snapshot(connection)
    service = PlatformBackupService(fixed_test_command_public_key=setup.public_key,
        fixed_test_source_command_public_key=repository.artifact_input_public_key)
    backup, restored = tmp_path / 'historical-backup', tmp_path / 'historical-restore'
    if encrypted:
        service.create_encrypted_backup(repository.db_path, setup.value.artifacts.root, backup, b'w' * 32, 'witness')
        service.restore_encrypted_backup(backup, restored, b'w' * 32, expected_key_id='witness')
    else:
        service.create_backup(repository.db_path, setup.value.artifacts.root, backup)
        service.restore_backup(backup, restored)
    with sqlite3.connect(restored / 'platform.db') as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN')
        assert witness_schema.validate_snapshot(connection)
        assert connection.execute('SELECT admission_mode FROM workflow_schema_meta').fetchone() == ('frozen',)
        assert connection.execute('SELECT status,result FROM platform_commands WHERE command_id=?',
            (setup.dispatch.command_id,)).fetchone() == (
                'unknown', '{"reason":"restored_backup_requires_reconciliation"}')


def test_witness_row_pager_has_no_256_row_history_ceiling(tmp_path):
    rows = []
    for index in range(300):
        raw = f"witness-{index}".encode()
        rows.append((index - 10, f"command-{index}", "1" * 64, raw,
                     hashlib.sha256(raw).hexdigest(), len(raw), "owner", "workspace",
                     "registration", 1, "2" * 64, "3" * 64))
    with sqlite3.connect(tmp_path / 'paging.db') as connection:
        connection.execute(witness_schema.DDL[witness_schema.WITNESS_TABLE])
        connection.executemany(
            f'INSERT INTO {witness_schema.WITNESS_TABLE}(rowid,{",".join(witness_schema.COLUMNS)}) '
            f'VALUES({",".join("?" for _ in rows[0])})', rows,
        )
        queries = []
        connection.set_trace_callback(queries.append)
        paged = list(witness_schema._iter_witness_rows(connection))
    assert len(paged) == 300
    page_queries = [sql for sql in queries if "ORDER BY rowid" in sql]
    assert len(page_queries) == 3
    assert all("LIMIT 128" in sql for sql in page_queries)
