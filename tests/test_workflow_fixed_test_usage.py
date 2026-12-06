from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from test_remote_workflow_test_execution import RemoteExecutionFixture
from test_workflow_repository import OWNER
from test_workflow_test_execution import ExecutionFixture

from hub.infrastructure.usage_repository import UsageRepository
from hub.infrastructure.workflow_fixed_test_usage import verified_v1_fixed_test_usage
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


def _complete(fixture: ExecutionFixture) -> None:
    observation = fixture.dispatch()
    assert fixture.worker().run_once(OWNER)["state"] == "succeeded"
    record = fixture.repository.get_dispatch(OWNER, "workflow-a", "test", 1)
    fixture.repository.apply_observation(fixture.claim, record,
        asyncio.run(fixture.executor.inspect(observation.binding)), now=fixture.now)


def test_legacy_fixed_test_finished_event_does_not_prove_zero_usage(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _complete(fixture)
    from hub.infrastructure.workflow_fixed_test_usage import (
        verified_v1_fixed_test_usage,
    )
    with fixture.repository.transaction(write=False) as connection:
        result = verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=1)
    assert result is None


def test_future_marker_without_authenticated_report_or_stop_proof_is_none(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _complete(fixture)
    UsageRepository(fixture.repository.db_path).init()
    with fixture.repository.transaction() as connection:
        row = connection.execute("SELECT payload FROM run_events WHERE kind='workflow_test_finished'").fetchone()
        value = json.loads(row[0])
        value.update(accounting_revision=1, accounting_kind="v1-fixed-test-no-provider", provider_tokens=0, provider_requests=0)
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (json.dumps(value, separators=(",", ":")),))
    with fixture.repository.transaction(write=False) as connection:
        from hub.infrastructure.workflow_fixed_test_usage import (
            verified_v1_fixed_test_usage,
        )
        result = verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=1)
    assert result is None


def test_future_marker_with_provider_rows_fails_closed(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _complete(fixture)
    UsageRepository(fixture.repository.db_path).init()
    with fixture.repository.transaction() as connection:
        row = connection.execute("SELECT payload FROM run_events WHERE kind='workflow_test_finished'").fetchone()
        value = json.loads(row[0]); value.update(accounting_revision=1, accounting_kind="v1-fixed-test-no-provider", provider_tokens=0, provider_requests=0)
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (json.dumps(value),))
        run_id = connection.execute("SELECT child_request_id FROM workflow_budget_reservations WHERE step_key='test'").fetchone()[0]
        connection.execute("INSERT INTO platform_usage_reservations(reservation_id,owner_id,model_key,run_id,attempt,step,estimated_tokens,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?)", ("r",OWNER,"model", run_id,1,"test",1,110,120))
    with fixture.repository.transaction(write=False) as connection:
        from hub.infrastructure.workflow_fixed_test_usage import (
            verified_v1_fixed_test_usage,
        )
        assert verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=1) is None


@pytest.mark.parametrize("field", ["accounting_revision", "accounting_kind", "provider_tokens", "provider_requests"])
def test_marker_missing_or_wrong_is_none(tmp_path: Path, field: str) -> None:
    fixture = ExecutionFixture(tmp_path)
    _complete(fixture)
    UsageRepository(fixture.repository.db_path).init()
    with fixture.repository.transaction() as connection:
        row = connection.execute("SELECT payload FROM run_events WHERE kind='workflow_test_finished'").fetchone()
        value = json.loads(row[0]); value.update(accounting_revision=1, accounting_kind="v1-fixed-test-no-provider", provider_tokens=0, provider_requests=0)
        value.pop(field)
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (json.dumps(value),))
    with fixture.repository.transaction(write=False) as connection:
        from hub.infrastructure.workflow_fixed_test_usage import (
            verified_v1_fixed_test_usage,
        )
        assert verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=1) is None


def test_verifier_is_read_only(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _complete(fixture)
    UsageRepository(fixture.repository.db_path).init()
    with fixture.repository.transaction() as connection:
        before = tuple(tuple(row) for row in connection.execute("SELECT * FROM workflow_budget_reservations ORDER BY step_key"))
        row = connection.execute("SELECT payload FROM run_events WHERE kind='workflow_test_finished'").fetchone()
        value = json.loads(row[0]); value.update(accounting_revision=1, accounting_kind="v1-fixed-test-no-provider", provider_tokens=0, provider_requests=0)
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (json.dumps(value),))
    with fixture.repository.transaction(write=False) as connection:
        from hub.infrastructure.workflow_fixed_test_usage import (
            verified_v1_fixed_test_usage,
        )
        result = verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=1)
    assert result is None
    with fixture.repository.transaction(write=False) as connection:
        after = tuple(tuple(row) for row in connection.execute("SELECT * FROM workflow_budget_reservations ORDER BY step_key"))
    assert before == after


def _marked(fixture: ExecutionFixture, *, ledgers: bool = True) -> None:
    _complete(fixture)
    if ledgers:
        UsageRepository(fixture.repository.db_path).init()
    with fixture.repository.transaction() as connection:
        row = connection.execute("SELECT payload FROM run_events WHERE kind='workflow_test_finished'").fetchone()
        value = json.loads(row[0])
        value.update(accounting_revision=1, accounting_kind="v1-fixed-test-no-provider", provider_tokens=0, provider_requests=0)
        if isinstance(fixture, RemoteExecutionFixture):
            value["command_id"] = fixture.test_command()["command_id"]
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (json.dumps(value),))


def _read(connection: sqlite3.Connection):
    return verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=1)


@pytest.mark.parametrize("factory", [ExecutionFixture, RemoteExecutionFixture], ids=["local", "remote"])
def test_healthy_original_flow_with_future_marker_cannot_invent_proof(tmp_path: Path, factory) -> None:
    fixture = factory(tmp_path)
    _marked(fixture)
    with fixture.repository.transaction(write=False) as connection:
        assert _read(connection) is None
    if isinstance(fixture, RemoteExecutionFixture):
        assert fixture.executions == 1 and fixture.test_command()["status"] == "succeeded"
        assert fixture.test_command()["result"]["result"]["schema_version"] == 1


def test_legacy_remote_flow_without_future_marker_is_none(tmp_path: Path) -> None:
    fixture = RemoteExecutionFixture(tmp_path)
    _complete(fixture)
    UsageRepository(fixture.repository.db_path).init()
    with fixture.repository.transaction(write=False) as connection:
        assert _read(connection) is None
    assert fixture.executions == 1 and fixture.test_command()["status"] == "succeeded"


@pytest.mark.parametrize("ledger", ["both", "platform_usage_events", "platform_usage_reservations"])
def test_missing_provider_ledger_never_proves_zero(tmp_path: Path, ledger: str) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture, ledgers=ledger != "both")
    with fixture.repository.transaction() as connection:
        if ledger != "both":
            # Only this temporary fixture's freshly generated table is removed.
            connection.execute("DROP TABLE " + ledger)
        assert _read(connection) is None


@pytest.mark.parametrize("field", ["accounting_revision", "provider_tokens", "provider_requests"])
@pytest.mark.parametrize("value", [False, True, 0.0, 1.0, "0", None])
def test_accounting_numbers_require_exact_integer_types(tmp_path: Path, field: str, value: object) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with fixture.repository.transaction() as connection:
        marker = json.loads(connection.execute("SELECT payload FROM run_events WHERE kind='workflow_test_finished'").fetchone()[0])
        marker[field] = value
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (json.dumps(marker),))
        assert _read(connection) is None


@pytest.mark.parametrize("mutation", [
    "source_request", "source_receipt", "source_output", "source_subject", "source_input",
    "test_request", "test_receipt", "test_output", "evidence", "missing_report", "forged_report_metadata",
])
def test_metadata_and_operation_corruption_cannot_prove_zero(tmp_path: Path, mutation: str) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with fixture.repository.transaction() as connection:
        if mutation == "source_request":
            connection.execute("UPDATE workflow_operations SET request_digest=? WHERE CAST(receipt AS TEXT) LIKE '%source_bundle%'", ("f" * 64,))
        elif mutation == "source_receipt":
            row = connection.execute("SELECT client_token,receipt FROM workflow_operations WHERE CAST(receipt AS TEXT) LIKE '%source_bundle%'").fetchone()
            value = json.loads(row[1]); value["revision"] = True
            connection.execute("UPDATE workflow_operations SET receipt=? WHERE client_token=?", (json.dumps(value), row[0]))
        elif mutation == "source_output":
            connection.execute("UPDATE workflow_artifact_refs SET sha256=? WHERE step_key='develop' AND output_key='output:source'", ("f" * 64,))
        elif mutation == "source_subject":
            connection.execute("UPDATE workflow_steps SET subject_digest=? WHERE step_key='develop'", ("f" * 64,))
        elif mutation == "source_input":
            connection.execute("UPDATE workflow_artifact_refs SET artifact_id='forged' WHERE step_key='test' AND output_key='input:source'")
        elif mutation == "test_request":
            connection.execute("UPDATE workflow_operations SET request_digest=? WHERE CAST(receipt AS TEXT) LIKE '%test_report%'", ("f" * 64,))
        elif mutation == "test_receipt":
            row = connection.execute("SELECT client_token,receipt FROM workflow_operations WHERE CAST(receipt AS TEXT) LIKE '%test_report%'").fetchone()
            value = json.loads(row[1]); value["evidence_key"] = "forged"
            connection.execute("UPDATE workflow_operations SET receipt=? WHERE client_token=?", (json.dumps(value), row[0]))
        elif mutation == "test_output":
            connection.execute("UPDATE workflow_artifact_refs SET artifact_id='forged' WHERE step_key='test' AND output_key='output:test_report'")
        elif mutation == "evidence":
            connection.execute("UPDATE workflow_evidence SET source='test:forged' WHERE step_key='test'")
        elif mutation == "missing_report":
            # Move the disposable test artifact out of its registered slot;
            # SQLite metadata and the artificial future marker stay intact.
            artifact_id = fixture.outputs()["test_report"]["artifact_id"]
            (fixture.store.root / artifact_id).rename(tmp_path / "missing-report")
        else:
            # This corrupts the matching stored metadata consistently. A reader
            # cannot authenticate report bytes by comparing these values alone.
            row = connection.execute("SELECT client_token,receipt FROM workflow_operations WHERE CAST(receipt AS TEXT) LIKE '%test_report%'").fetchone()
            receipt = json.loads(row[1])
            receipt["outputs"][0]["size"] += 7
            connection.execute("UPDATE workflow_operations SET receipt=? WHERE client_token=?", (json.dumps(receipt), row[0]))
            connection.execute("UPDATE workflow_artifact_refs SET size=size+7 WHERE step_key='test' AND output_key='output:test_report'")
            connection.execute("UPDATE workflow_evidence SET report_size=report_size+7 WHERE step_key='test'")
        assert _read(connection) is None


def test_temp_ledger_cannot_hide_main_provider_charge(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with fixture.repository.transaction() as connection:
        run_id = connection.execute("SELECT child_request_id FROM workflow_budget_reservations WHERE step_key='test'").fetchone()[0]
        connection.execute("INSERT INTO main.platform_usage_reservations VALUES(?,?,?,?,?,?,?,?,?)",
                           ("reserved", OWNER, "model", run_id, 1, 1, 4, 110, 120))
        connection.execute("CREATE TEMP TABLE platform_usage_reservations AS SELECT * FROM main.platform_usage_reservations WHERE 0")
        assert _read(connection) is None
        assert connection.execute("SELECT count(*) FROM main.platform_usage_reservations").fetchone()[0] == 1


def test_explicit_transaction_is_required_without_creating_one(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with sqlite3.connect(fixture.repository.db_path, isolation_level=None) as connection:
        connection.row_factory = sqlite3.Row
        assert not connection.in_transaction
        with pytest.raises(WorkflowRepositoryError, match="fixed_test_accounting_transaction_required"):
            _read(connection)
        assert not connection.in_transaction


@pytest.mark.parametrize("raw", ["{", '{"passed":true,"passed":false}', "[]", '"string"', "null", '{"provider_tokens":NaN}', "\ud800"])
def test_malformed_json_evidence_returns_none(tmp_path: Path, raw: str) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with fixture.repository.transaction() as connection:
        value = raw.encode("utf-8", errors="surrogatepass") if raw == "\ud800" else raw
        connection.execute("UPDATE run_events SET payload=? WHERE kind='workflow_test_finished'", (value,))
        assert _read(connection) is None


def test_query_only_connection_is_supported_and_reader_issues_only_selects(tmp_path: Path) -> None:
    fixture = RemoteExecutionFixture(tmp_path)
    _marked(fixture)
    uri = fixture.repository.db_path.as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, isolation_level=None) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        before = connection.total_changes
        assert _read(connection) is None
        assert connection.total_changes == before and connection.in_transaction
        assert all(statement.lstrip().upper().startswith(("SELECT", "PRAGMA")) for statement in statements)
        assert any("FROM main.platform_usage_events" in statement for statement in statements)
        assert any("FROM main.platform_usage_reservations" in statement for statement in statements)
        assert any("FROM main.run_events" in statement for statement in statements)
        assert any("FROM main.runs" in statement for statement in statements)


def test_sqlite_failures_keep_typed_error_cause(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with fixture.repository.transaction(write=False) as connection:
        connection.set_authorizer(lambda action, *args: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ else sqlite3.SQLITE_OK)
        with pytest.raises(WorkflowRepositoryError, match="fixed_test_accounting_store") as raised:
            _read(connection)
        assert isinstance(raised.value.__cause__, sqlite3.Error)
        connection.set_authorizer(None)


def test_attached_workflow_database_is_not_main_authority(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with sqlite3.connect(":memory:", isolation_level=None) as connection:
        connection.execute("ATTACH DATABASE ? AS original", (str(fixture.repository.db_path),))
        connection.execute("BEGIN")
        assert _read(connection) is None
        assert connection.in_transaction


def test_plain_tuple_row_factory_is_preserved(tmp_path: Path) -> None:
    fixture = ExecutionFixture(tmp_path)
    _marked(fixture)
    with sqlite3.connect(fixture.repository.db_path, isolation_level=None) as connection:
        connection.execute("BEGIN")
        assert connection.row_factory is None
        assert _read(connection) is None
        assert connection.row_factory is None and connection.in_transaction


@pytest.mark.parametrize("value", [False, True, 0.0, 1.0, 0, -1, "1"])
def test_generation_requires_positive_exact_integer(tmp_path: Path, value: object) -> None:
    with sqlite3.connect(":memory:") as connection, pytest.raises(WorkflowRepositoryError, match="invalid_integer"):
        verified_v1_fixed_test_usage(connection, owner_id=OWNER, workflow_id="workflow-a", step_key="test", generation=value)


@pytest.mark.parametrize("mutation", ["missing_result", "fake_report", "fake_signature", "fake_terminal_proof"])
def test_original_remote_receipt_fields_cannot_substitute_for_stop_proof(tmp_path: Path, mutation: str) -> None:
    fixture = RemoteExecutionFixture(tmp_path)
    _marked(fixture)
    command_id = fixture.test_command()["command_id"]
    with fixture.repository.transaction() as connection:
        row = connection.execute("SELECT result FROM platform_commands WHERE command_id=?", (command_id,)).fetchone()
        result = json.loads(row[0])
        if mutation == "missing_result":
            result = None
        elif mutation == "fake_report":
            result["result"]["report_hash"] = "f" * 64
        elif mutation == "fake_signature":
            connection.execute("UPDATE platform_commands SET signature='nonempty-is-not-authentication' WHERE command_id=?", (command_id,))
        else:
            result["result"].update(schema_version=2, terminal_proof={"scope_closed": True, "provider_requests": 0})
        connection.execute("UPDATE platform_commands SET result=? WHERE command_id=?", (json.dumps(result), command_id))
        assert _read(connection) is None
