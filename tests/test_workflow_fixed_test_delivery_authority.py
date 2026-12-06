"""RED for schema-2 fixed-test publication on original authorities.

The probe supplies typed candidate values but cannot authenticate them; the
current default-off consumer must remain unavailable until it binds the actual
admission context, terminal command receipt, historical source publication and
ArtifactStore manifests on the original writer.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest
from test_workflow_dag_fixed_test_contract import admitted
from test_workflow_repository import prepare_database

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CatalogRef,
    CodeRevisionReference,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from hub.domain.workflow_delivery import DeliveryOutput, DeliveryRecord
from hub.infrastructure.workflow_fixed_test_delivery import (
    FixedTestDeliveryRequest,
    WorkflowFixedTestDelivery,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError

OWNER = "owner@example.test"
WORKSPACE = "workspace"
WORKFLOW = "fixed-test-delivery-red"
STEP = "validate-source"
TOKEN = "a" * 64


def _request() -> FixedTestDeliveryRequest:
    revision = CodeRevisionReference("repo-a", "1" * 40, "2" * 40, "3" * 40,
        ArtifactReference("source-bundle", "4" * 64, 8))
    outputs = (
        DeliveryOutput("junit", "artifact", ArtifactReference("junit", "5" * 64, 6)),
        DeliveryOutput("test_report", "artifact", ArtifactReference("report", "6" * 64, 7)),
    )
    subject = "7" * 64
    context = "8" * 64
    proof = DagFixedTestTerminalProof(
        1, remote_test_command_id(TOKEN), "9" * 64, "a" * 64, context, TOKEN,
        "node-a", "boot-a", "b" * 64, "c" * 64, "d" * 64, "completed",
        (ArtifactReference("closed", "e" * 64, 9),), CatalogRef("dag-fixed-test-no-provider", 1), 0, 0,
    )
    record = DeliveryRecord(subject, outputs, source_generation=1)
    return FixedTestDeliveryRequest(
        OWNER, WORKSPACE, WORKFLOW, STEP, 1, context, subject, revision, proof, record,
    )


def test_schema2_fixed_test_publication_binds_original_context_and_receipt(tmp_path) -> None:
    """Candidate DTOs cannot publish without a prepared original-authority snapshot."""
    repository = prepare_database(tmp_path / "platform.db")
    consumer = WorkflowFixedTestDelivery(repository, enabled=True)
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_delivery_unavailable"):
            consumer.publish_in_writer(connection, _request(), now=100.0)
    finally:
        connection.rollback()
        connection.close()


def test_missing_or_unknown_terminal_proof_is_not_publishable(tmp_path) -> None:
    """Missing or uncertain receipt must retain occupancy and refuse publish."""
    repository = prepare_database(tmp_path / "platform.db")
    consumer = WorkflowFixedTestDelivery(repository, enabled=True)
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_delivery_unavailable"):
            consumer.publish_in_writer(connection, _request(), now=100.0)
    finally:
        connection.rollback()
        connection.close()


def test_succeeded_command_without_receipt_and_node_journal_provenance_is_rejected(tmp_path) -> None:
    """A status/result row cannot stand in for authenticated Node authority."""
    repository = prepare_database(tmp_path / "platform.db")
    consumer = WorkflowFixedTestDelivery(repository, command_public_key=b"k" * 32, enabled=True)
    context = admitted()
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_terminal_provenance_unavailable"):
            consumer._read_command(connection, remote_test_command_id(context.dispatch_token), _request(), context)
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize("factory", [None, sqlite3.Row])
def test_historical_source_rows_preserve_caller_factory_and_generation(tmp_path, factory):
    """Exercise the bounded row reader, not producer execution authority."""
    repository = prepare_database(tmp_path / "platform.db")
    consumer = WorkflowFixedTestDelivery(repository, enabled=True)
    context = admitted()
    base = _request()
    request = replace(base, owner_id=context.owner_id, workspace_id=context.workspace_id,
        workflow_id=context.workflow_id, source_revision=context.source_input.reference,
        source_subject_digest=context.source_subject_digest,
        record=replace(base.record, subject_digest=context.source_subject_digest))
    pin = context.producer_pins[0]
    connection = sqlite3.connect(":memory:", isolation_level=None)
    try:
        connection.execute("CREATE TABLE workflow_steps(owner_id,workspace_id,workflow_id,step_key,"
                           "generation,state,subject_digest)")
        connection.execute("CREATE TABLE workflow_artifact_refs(owner_id,workspace_id,workflow_id,"
                           "step_key,generation,output_key,artifact_id,sha256,size)")
        connection.execute("BEGIN IMMEDIATE")
        key = (context.owner_id, context.workspace_id, context.workflow_id, pin.step_key)
        connection.execute("INSERT INTO workflow_steps VALUES(?,?,?,?,?,?,?)",
                           (*key, pin.generation, "succeeded", "a" * 64))
        connection.execute("INSERT INTO workflow_steps VALUES(?,?,?,?,?,?,?)",
                           (*key, pin.generation + 1, "running", "b" * 64))
        connection.execute("INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)",
            (*key, pin.generation, "output:" + pin.output_key,
             pin.reference.artifact_id, pin.reference.sha256, pin.reference.size))
        connection.row_factory = factory
        before = connection.total_changes
        rows = consumer._source_rows(connection, request, context)
        assert len(rows) == 1
        assert rows[0][:8] == (pin.ref_key, pin.step_key, pin.generation, pin.output_key,
            "a" * 64, pin.reference.artifact_id, pin.reference.sha256, pin.reference.size)
        assert connection.row_factory is factory
        assert connection.in_transaction and connection.total_changes == before
    finally:
        connection.rollback()
        connection.close()


def _delivery_candidate(tmp_path, *, passed=True):
    """Original admission/Command/NodeJournal/receipt plus real stored outputs.

    This fixture establishes delivery plumbing only. Its qualification,
    terminal result and closure evidence are test supplied; it does not prove
    Linux confinement, live test execution or physical stop.
    """
    from test_workflow_fixed_test_receipt_provenance import _receipt_candidate

    candidate = _receipt_candidate(tmp_path, passed=passed)
    context, result = candidate.context, candidate.result
    outputs = []
    for key, raw, content_type in (("junit", result.test_result.junit, "application/xml"),
            ("test_report", result.test_result.raw_report, "application/json")):
        path = tmp_path / ("delivery-" + key)
        path.write_bytes(raw)
        manifest = candidate.value.artifacts.put_file(context.owner_id, context.workspace_id,
                                                      path, content_type=content_type)
        reference = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
        outputs.append(DeliveryOutput(key, "artifact", reference))
    source_pin = next((pin for pin in context.producer_pins
                       if pin.ref_key == context.source_input.ref_key), None)
    record = DeliveryRecord(result.subject_digest, tuple(outputs),
                            source_generation=source_pin.generation if source_pin else None)
    candidate.delivery_request = FixedTestDeliveryRequest(context.owner_id, context.workspace_id,
        context.workflow_id, context.step_key, context.generation, context.context_digest,
        context.source_subject_digest, context.source_input.reference, result.terminal_proof, record)
    candidate.consumer = WorkflowFixedTestDelivery(candidate.value.workflows,
        artifact_store=candidate.value.artifacts, command_public_key=candidate.public, enabled=True)
    return candidate


def _publication_snapshot(candidate, connection):
    tables = ("workflow_artifact_refs", "workflow_evidence", "workflow_operations", "workflow_runs",
        "workflow_steps", "workflow_events", "workflow_coordinator_owners", "workflow_inbox",
        "workflow_budget_reservations", "workflow_dag_root_reservations", "workflow_dag_writer_leases",
        "capability_reservations", "capability_step_bindings", "runs", "platform_usage_events")
    installed = {row[0] for row in connection.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    return tuple((table, tuple(tuple(row) for row in connection.execute(f'SELECT * FROM main."{table}" ORDER BY rowid')))
                 for table in tables if table in installed)


@pytest.mark.parametrize("passed", [True, False])
def test_original_authenticated_publication_and_same_byte_replay(tmp_path, passed, monkeypatch):
    candidate = _delivery_candidate(tmp_path, passed=passed)
    try:
        with candidate.consumer.prepare_publication(candidate.delivery_request) as prepared, \
                candidate.value.workflows.transaction() as connection:
                original_revision = connection.execute("SELECT revision FROM workflow_runs WHERE workflow_id=?",
                    (candidate.context.workflow_id,)).fetchone()[0]
                occupancy = {table: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {table}"))
                    for table in ("workflow_budget_reservations", "workflow_dag_root_reservations",
                                  "workflow_dag_writer_leases", "capability_reservations")}
                monkeypatch.setattr(candidate.value.artifacts, "get",
                                    lambda *args: pytest.fail("ArtifactStore get inside writer"))
                monkeypatch.setattr(candidate.value.artifacts, "read",
                                    lambda *args: pytest.fail("ArtifactStore read inside writer"))
                outcome = candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                    prepared=prepared, now=candidate.value.clock())
                assert outcome.receipt.revision == original_revision + 1
                assert outcome.receipt.subject_digest == candidate.result.subject_digest
                evidence = connection.execute("SELECT result FROM workflow_evidence WHERE evidence_key=?",
                    (outcome.receipt.evidence_key,)).fetchone()
                assert evidence[0] == ("passed" if passed else "failed")
                before = _publication_snapshot(candidate, connection)
                assert candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                    prepared=prepared, now=candidate.value.clock()).receipt == outcome.receipt
                assert candidate.consumer.verify_published_in_writer(connection, prepared).receipt == outcome.receipt
                assert _publication_snapshot(candidate, connection) == before
                for table, rows in occupancy.items():
                    assert tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {table}")) == rows
                assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
                assert connection.execute("SELECT count(*) FROM platform_usage_events").fetchone()[0] == 0
    finally:
        candidate.value.runtime.close_all()


def test_prepared_dto_cannot_outlive_its_artifact_barrier(tmp_path):
    candidate = _delivery_candidate(tmp_path)
    try:
        with candidate.consumer.prepare_publication(candidate.delivery_request) as prepared:
            pass
        with candidate.value.workflows.transaction() as connection, \
                pytest.raises(WorkflowRepositoryError, match="barrier_required"):
                candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                    prepared=prepared, now=candidate.value.clock())
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["record-evidence", "source-generation", "journal-digest"])
def test_prepared_tampering_is_rejected_before_writes(tmp_path, mutation):
    candidate = _delivery_candidate(tmp_path)
    try:
        with candidate.consumer.prepare_publication(candidate.delivery_request) as prepared:
            if mutation == "record-evidence":
                altered = replace(prepared, record=replace(prepared.record,
                    evidence=replace(prepared.record.evidence, result="failed")))
            elif mutation == "source-generation":
                altered = replace(prepared, record=replace(prepared.record, source_generation=77))
            else:
                altered = replace(prepared, journal_receipt_digest="0" * 64)
            with candidate.value.workflows.transaction() as connection:
                before = _publication_snapshot(candidate, connection)
                with pytest.raises(WorkflowRepositoryError):
                    candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                        prepared=altered, now=candidate.value.clock())
                assert _publication_snapshot(candidate, connection) == before
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("table", ["workflow_artifact_refs", "workflow_evidence", "workflow_operations", "workflow_events"])
def test_writer_fault_rolls_back_only_consumer_savepoint(tmp_path, table):
    candidate = _delivery_candidate(tmp_path)
    try:
        with candidate.consumer.prepare_publication(candidate.delivery_request) as prepared, \
                candidate.value.workflows.transaction() as connection:
                connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?",
                                   (candidate.context.workflow_id,))
                before = _publication_snapshot(candidate, connection)

                def authorizer(action, name, column, database, trigger):
                    return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and name == table else sqlite3.SQLITE_OK

                connection.set_authorizer(authorizer)
                try:
                    with pytest.raises(WorkflowRepositoryError, match="workflow_store"):
                        candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                            prepared=prepared, now=candidate.value.clock())
                finally:
                    connection.set_authorizer(None)
                assert connection.in_transaction
                assert _publication_snapshot(candidate, connection) == before
    finally:
        candidate.value.runtime.close_all()
