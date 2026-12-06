"""Same-writer receipt composition still retains unavailable occupancy.

No fixture in this module manufactures physical-stop, closure publication, or
provider-zero authority. The positive settlement contract stays RED elsewhere.
"""
from __future__ import annotations

import builtins
import sqlite3
from dataclasses import replace

import pytest
from test_workflow_fixed_test_receipt_provenance import _receipt_candidate

from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest,
    WorkflowFixedTestSettlement,
    WorkflowFixedTestSettlementError,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


def _request(candidate):
    context = candidate.context
    evidence = DagFixedTestUsageEvidence(
        candidate.result.terminal_proof, "succeeded", True, True, True, 0, 0, 0, 0,
    )
    return FixedTestSettlementRequest(
        context.owner_id, context.workspace_id, context.workflow_id, context.step_key,
        context.generation, context.context_digest, candidate.command["command_id"], evidence,
    )


def _occupancy(connection):
    cursor = connection.cursor()
    try:
        cursor.row_factory = None
        return tuple((name, tuple(cursor.execute(f"SELECT * FROM main.{name} ORDER BY rowid")))
            for name in ("workflow_budget_reservations", "workflow_dag_root_reservations",
                         "capability_reservations", "workflow_dag_writer_leases",
                         "workflow_runs", "workflow_events"))
    finally:
        cursor.close()


def test_authenticated_receipt_is_rechecked_on_original_writer_without_mutation(tmp_path, monkeypatch):
    candidate = _receipt_candidate(tmp_path)
    try:
        request = _request(candidate)
        repository = candidate.value.workflows
        with repository.transaction() as connection:
            before, changes = _occupancy(connection), connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            monkeypatch.setattr(repository, "transaction", lambda **_kwargs: pytest.fail("second connection"))
            monkeypatch.setattr(builtins, "open", lambda *_args, **_kwargs: pytest.fail("filesystem I/O"))
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_settlement_unavailable$"):
                WorkflowFixedTestSettlement(repository, enabled=True).settle_in_writer(
                    connection, request, now=105,
                )
            connection.set_trace_callback(None)
            assert connection.in_transaction and connection.total_changes == changes
            assert _occupancy(connection) == before
            assert any("platform_command_receipt_provenance" in sql for sql in trace)
            assert any("platform_node_journal_receipts" in sql for sql in trace)
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["command", "proof", "receipt", "context", "budget", "root", "capability", "lease"])
def test_conflicts_and_occupancy_drift_never_write_or_release(tmp_path, mutation):
    candidate = _receipt_candidate(tmp_path, accept=mutation != "receipt")
    try:
        request = _request(candidate)
        with candidate.value.workflows.transaction() as connection:
            if mutation == "command":
                request = replace(request, command_id="other-command")
            elif mutation == "proof":
                request = replace(request, evidence=replace(request.evidence,
                    proof=replace(request.evidence.proof, execution_result_digest="f" * 64)))
            elif mutation == "context":
                request = replace(request, context_digest="f" * 64)
            elif mutation == "budget":
                connection.execute("UPDATE workflow_budget_reservations SET reserved_tokens=1")
            elif mutation == "root":
                connection.execute("UPDATE workflow_dag_root_reservations SET charged_tokens=1")
            elif mutation == "capability":
                connection.execute("UPDATE capability_reservations SET state='isolated'")
            elif mutation == "lease":
                connection.execute("UPDATE workflow_dag_writer_leases SET state='isolated'")
            before, changes = _occupancy(connection), connection.total_changes
            with pytest.raises((WorkflowRepositoryError, WorkflowFixedTestSettlementError)):
                WorkflowFixedTestSettlement(candidate.value.workflows, enabled=True).settle_in_writer(
                    connection, request, now=105,
                )
            assert connection.in_transaction and connection.total_changes == changes
            assert _occupancy(connection) == before
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["no-transaction", "foreign-keys-off", "query-only", "attached", "temp", "text-factory", "row-factory"])
def test_nonoriginal_transaction_is_rejected_before_authority_read(tmp_path, mutation):
    candidate = _receipt_candidate(tmp_path)
    connection = sqlite3.connect(candidate.value.workflows.db_path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        if mutation == "foreign-keys-off":
            connection.execute("PRAGMA foreign_keys=OFF")
        if mutation == "attached":
            connection.execute("ATTACH ':memory:' AS shadow")
        if mutation == "temp":
            connection.execute("CREATE TEMP TABLE unrelated(value)")
        if mutation != "no-transaction":
            connection.execute("BEGIN")
        if mutation == "query-only":
            connection.execute("PRAGMA query_only=ON")
        if mutation == "text-factory":
            connection.text_factory = bytes
        if mutation == "row-factory":
            connection.row_factory = lambda _cursor, row: dict(enumerate(row))
        with pytest.raises(WorkflowFixedTestSettlementError,
                           match="^dag_fixed_test_settlement_transaction_invalid$"):
            WorkflowFixedTestSettlement(candidate.value.workflows, enabled=True).settle_in_writer(
                connection, _request(candidate), now=105,
            )
        assert connection.total_changes == 0
    finally:
        connection.close()
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["evidence-type", "request-type", "proof-boolean", "time-bool", "time-nan", "time-infinite"])
def test_forged_or_unknown_request_is_a_bounded_rejection(tmp_path, mutation):
    candidate = _receipt_candidate(tmp_path)
    try:
        request, now = _request(candidate), 105
        if mutation == "evidence-type":
            request = replace(request, evidence=object())
        elif mutation == "request-type":
            request = object()
        elif mutation == "proof-boolean":
            object.__setattr__(request.evidence, "resource_closed", 1)
        else:
            now = {"time-bool": True, "time-nan": float("nan"), "time-infinite": float("inf")}[mutation]
        with candidate.value.workflows.transaction() as connection:
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestSettlementError,
                               match="^dag_fixed_test_settlement_request_invalid$"):
                WorkflowFixedTestSettlement(candidate.value.workflows, enabled=True).settle_in_writer(
                    connection, request, now=now,
                )
            assert connection.total_changes == before
    finally:
        candidate.value.runtime.close_all()


def test_default_gate_rejects_before_sql(tmp_path):
    candidate = _receipt_candidate(tmp_path)
    try:
        with candidate.value.workflows.transaction() as connection:
            trace = []
            connection.set_trace_callback(trace.append)
            with pytest.raises(WorkflowFixedTestSettlementError,
                               match="^dag_fixed_test_settlement_disabled$"):
                WorkflowFixedTestSettlement(candidate.value.workflows).settle_in_writer(
                    connection, _request(candidate), now=105,
                )
            connection.set_trace_callback(None)
            assert trace == []
    finally:
        candidate.value.runtime.close_all()
