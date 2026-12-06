"""Reader20 keeps DAG receive-command association lookups bounded."""
from __future__ import annotations

import json
import re

from hub.infrastructure import artifact_input_repository as artifact_inputs
from hub.infrastructure import platform_backup
from hub.infrastructure.command_repository import CommandRepository
from hub.infrastructure.workflow_repository import WorkflowRepository
from tests.test_workflow_dag_preparation_receipts import make_dag_inputs
from tests.test_workflow_repository import OWNER, WORKSPACE

_ASSOCIATION_INDEX_SQL = """CREATE INDEX workflow_preparation_command_assoc
ON platform_commands(
    owner_id,
    (CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id') END),
    (CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.step_key') END),
    (CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.generation') END)
)"""
_MAX_VM_STEPS = 1024
_UNRELATED_COMMAND_COUNT = 2048


def _normalise_sql(value: str | None) -> str:
    parts = re.split(r"('(?:[^']|'')*')", value or "")
    return ''.join(part if index % 2 else re.sub(r'\s+', '', part).lower()
                   for index, part in enumerate(parts)).rstrip(';')


def _unrelated_command(index: int) -> tuple[object, ...]:
    command_id = f"unrelated-dag-receive-{index:04d}"
    arguments = json.dumps({
        "workflow_id": f"unrelated-workflow-{index:04d}",
        "step_key": "root",
        "generation": 1,
        "ref_key": "source",
        "input_digest": "b" * 64,
        "artifact_id": "artifact-unrelated",
        "sha256": "a" * 64,
        "size": 1,
        "input_alias": "source",
        "suffix": ".tar",
    }, sort_keys=True, separators=(",", ":"))
    return (
        command_id, OWNER, "node-a", "artifact.receive", WORKSPACE, arguments,
        "idempotent_with_key", 10_000, "c" * 64, None,
        f"unrelated-grant-{index:04d}", "test-signature", "queued", 100, 100, command_id,
    )


def _insert_unrelated_commands(connection, count: int) -> None:
    connection.executemany(
        "INSERT INTO platform_commands(command_id,owner_id,target_node,action,resource_id,arguments,"
        "retry_class,expires_at,args_hash,run_id,grant_id,signature,status,created_at,updated_at,idempotency_key) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (_unrelated_command(index) for index in range(count)),
    )


def _insert_malformed_command(connection) -> None:
    connection.execute(
        "INSERT INTO platform_commands(command_id,owner_id,target_node,action,resource_id,arguments,"
        "retry_class,expires_at,args_hash,run_id,grant_id,signature,status,created_at,updated_at,idempotency_key) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("malformed-dag-receive", OWNER, "node-a", "artifact.receive", WORKSPACE,
         '{"workflow_id":', "idempotent_with_key", 10_000, "d" * 64, None,
         "malformed-grant", "test-signature", "queued", 100, 100, "malformed-dag-receive"),
    )


def _make_dag_inputs_with_command_schema(tmp_path, monkeypatch):
    """Model normal composition, where the platform command plane precedes reader20."""
    migrate_preparation = WorkflowRepository.migrate_workflow_preparation

    def migrate_after_command_init(repository, **kwargs):
        CommandRepository(repository.db_path).init()
        return migrate_preparation(repository, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(WorkflowRepository, "migrate_workflow_preparation", migrate_after_command_init)
        return make_dag_inputs(tmp_path)


def test_reader20_installs_exact_command_association_expression_index(tmp_path, monkeypatch):
    dag_inputs = _make_dag_inputs_with_command_schema(tmp_path, monkeypatch)
    with dag_inputs.workflows.transaction(write=False) as connection:
        row = connection.execute(
            "SELECT type,tbl_name,sql FROM sqlite_master WHERE name=?",
            ("workflow_preparation_command_assoc",),
        ).fetchone()

    assert row is not None, "reader20 must install the command association expression index"
    assert tuple(row[:2]) == ("index", "platform_commands")
    assert _normalise_sql(row[2]) == _normalise_sql(_ASSOCIATION_INDEX_SQL)


def test_runtime_receipt_association_query_uses_bounded_indexed_plan(tmp_path, monkeypatch):
    dag_inputs = _make_dag_inputs_with_command_schema(tmp_path, monkeypatch)
    with dag_inputs.workflows.transaction() as connection:
        _insert_unrelated_commands(connection, _UNRELATED_COMMAND_COUNT)

    dag_inputs.prepare()
    with dag_inputs.workflows.transaction() as connection:
        _insert_malformed_command(connection)

    captured: list[tuple[str, tuple[object, ...]]] = []
    original_rows = artifact_inputs._rows

    def capture_association_query(connection, sql, parameters=()):
        if " OR (owner_id=?" in sql and "json_valid(arguments)" in sql:
            captured.append((sql, tuple(parameters)))
        return original_rows(connection, sql, parameters)

    monkeypatch.setattr(artifact_inputs, "_rows", capture_association_query)
    replay = dag_inputs.prepare_current_claim()
    assert replay.changed is False
    assert replay.state == "waiting_node"
    assert len(captured) == 1
    sql, parameters = captured[0]
    assert "command_id IN" in sql
    assert "CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id') END=?" in sql
    assert "CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.step_key') END=?" in sql
    assert "CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.generation') END=?" in sql

    with dag_inputs.workflows.transaction(write=False) as connection:
        plan = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + sql, parameters)]
        plan_text = "\n".join(plan)
        vm_steps = [0]

        def count_vm_steps():
            vm_steps[0] += 1
            return 0

        connection.set_progress_handler(count_vm_steps, 1)
        try:
            rows = connection.execute(sql, parameters).fetchall()
        finally:
            connection.set_progress_handler(None, 0)

    has_expected_command_id_lookup = (
        "sqlite_autoindex_platform_commands_1" in plan_text and "command_id=?" in plan_text
    )
    has_association_expression_lookup = (
        "workflow_preparation_command_assoc" in plan_text and "owner_id=?" in plan_text
        and plan_text.count("<expr>=?") >= 3
    )
    assert (
        "MULTI-INDEX OR" in plan_text
        and has_expected_command_id_lookup
        and has_association_expression_lookup
        and len(rows) == 1
        and rows[0][0] == parameters[0]
        and vm_steps[0] <= _MAX_VM_STEPS
    ), (
        f"receipt association lookup exceeded its indexed budget: plan={plan_text!r}, "
        f"vm_steps={vm_steps[0]}, rows={len(rows)}"
    )


def _measure_query(connection, sql, parameters):
    plan = '\n'.join(row[3] for row in connection.execute('EXPLAIN QUERY PLAN ' + sql, parameters))
    vm_steps = 0

    def progress():
        nonlocal vm_steps
        vm_steps += 1
        return 0

    connection.set_progress_handler(progress, 1)
    try:
        rows = connection.execute(sql, parameters).fetchall()
    finally:
        connection.set_progress_handler(None, 0)
    return plan, rows, vm_steps


def test_offline_backup_association_query_uses_workflow_expression_index_with_negative_control(tmp_path, monkeypatch):
    value = make_dag_inputs(tmp_path)
    assert value.workflows.get(OWNER, value.claim.workflow_id).workflow_definition_version == 2
    value.prepare()
    with value.workflows.transaction() as connection:
        _insert_unrelated_commands(connection, _UNRELATED_COMMAND_COUNT)
        _insert_malformed_command(connection)

    captured = []
    backup_rows = platform_backup._backup_rows

    def capture(connection, sql, parameters=()):
        if sql.startswith('SELECT rowid,arguments FROM platform_commands'):
            captured.append((sql, tuple(parameters)))
        return backup_rows(connection, sql, parameters)

    monkeypatch.setattr(platform_backup, '_backup_rows', capture)
    with value.workflows.transaction(write=False) as connection:
        platform_backup._validate_prepared_workflows(connection)
        assert len(captured) == 2  # One command page, then its empty sentinel page.
        for index, (sql, parameters) in enumerate(captured):
            assert parameters[:2] == (OWNER, value.claim.workflow_id)
            plan, rows, vm_steps = _measure_query(connection, sql, parameters)
            assert ('workflow_preparation_command_assoc' in plan and 'owner_id=? AND <expr>=?' in plan
                    and len(rows) == (1 if index == 0 else 0) and vm_steps <= _MAX_VM_STEPS), (
                f'offline association lookup exceeded its indexed budget: plan={plan!r}, '
                f'vm_steps={vm_steps}, rows={len(rows)}')

        sql, parameters = captured[0]
        negative_sql = sql.replace(
            "CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id') END=?",
            "CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id')=? ELSE 0 END")
        assert negative_sql != sql
        negative_plan, negative_rows, negative_steps = _measure_query(connection, negative_sql, parameters)
        assert [tuple(row) for row in negative_rows] == [tuple(row) for row in
                                                       connection.execute(sql, parameters).fetchall()]
        assert 'owner_id=? AND <expr>=?' not in negative_plan and negative_steps > _MAX_VM_STEPS, (
            f'negative control failed to expose owner-only scanning: plan={negative_plan!r}, '
            f'vm_steps={negative_steps}')
