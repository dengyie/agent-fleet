"""Same-writer settlement reader exposes authenticated journal facts only."""
from __future__ import annotations

import sqlite3

import pytest
from test_workflow_fixed_test_receipt_provenance import (
    _accept,
    _closure_material,
    _receipt_candidate,
)

from hub.infrastructure.workflow_fixed_test_receipt import WorkflowFixedTestReceiptError
from hub.infrastructure.workflow_fixed_test_settlement_reader import (
    FixedTestSettlementAuthorityObservation,
    FixedTestSettlementAuthorityReader,
    WorkflowFixedTestSettlementAuthorityError,
)


def _read(candidate, connection, **changes):
    values = {
        "owner_id": candidate.context.owner_id,
        "workspace_id": candidate.context.workspace_id,
        "workflow_id": candidate.context.workflow_id,
        "step_key": candidate.context.step_key,
        "generation": candidate.context.generation,
        "context_digest": candidate.context.context_digest,
    }
    values.update(changes)
    return FixedTestSettlementAuthorityReader(candidate.value.workflows).read_in_writer(
        connection, **values,
    )


@pytest.mark.parametrize("state", ["succeeded", "failed", "unknown"])
def test_reader_rechecks_same_writer_command_context_and_receipt_without_writes(tmp_path, state):
    candidate = _receipt_candidate(tmp_path, state=state)
    try:
        with candidate.value.workflows.transaction(write=False) as connection:
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)

            observation = _read(candidate, connection)

            assert isinstance(observation, FixedTestSettlementAuthorityObservation)
            assert observation.command_id == candidate.command["command_id"]
            assert observation.command_state == state
            assert observation.closure_persistence is None  # The legacy reader-21 boundary has no closure row.
            assert observation.journal_receipt.payload() == candidate.journal_receipt
            assert observation.budget_reservation_present is True
            assert observation.budget_settlement == "reserved"
            assert observation.capability_reservation_present is True
            assert observation.capability_state == "held"
            assert observation.writer_lease_present is True
            assert observation.writer_lease_state == "held"
            assert observation.dispatch_stage == "intent"
            assert observation.root_reservation_present is True
            assert observation.root_settlement == "reserved"
            assert observation.linked_run_count == 0
            assert observation.provider_usage_event_count == 0
            assert observation.provider_pending_reservation_count == 0
            assert observation.physical_stop_authority is False
            assert observation.publication_verified is False
            assert observation.settlement_authorized is False
            assert observation.occupancy_retained is True
            assert observation.execution_authorized is False
            assert observation.settlement_ready is False
            assert "physical_stop_authority_unavailable" in observation.blockers
            assert "settlement_authority_incomplete" in observation.blockers
            assert "occupancy_retained" in observation.blockers
            assert "artifact_publication_unverified" in observation.blockers
            assert "provider_usage_unverified" in observation.blockers
            assert len(observation.blockers) <= 12
            if state != "succeeded":
                assert "terminal_success_unavailable" in observation.blockers
            assert connection.total_changes == before and connection.in_transaction
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("change", [
    {"owner_id": "other-owner"},
    {"workspace_id": "other-workspace"},
    {"workflow_id": "other-workflow"},
    {"step_key": "other-step"},
    {"generation": 2},
    {"context_digest": "0" * 64},
    {"context_digest": "not-a-digest"},
])
def test_reader_rejects_changed_scope_or_context_without_mutation(tmp_path, change):
    candidate = _receipt_candidate(tmp_path)
    try:
        with candidate.value.workflows.transaction(write=False) as connection:
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestSettlementAuthorityError):
                _read(candidate, connection, **change)
            assert connection.total_changes == before and connection.in_transaction
    finally:
        candidate.value.runtime.close_all()


def test_reader_rejects_missing_authenticated_provenance(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False)
    try:
        with candidate.value.workflows.transaction(write=False) as connection:
            with pytest.raises((WorkflowFixedTestSettlementAuthorityError, WorkflowFixedTestReceiptError)):
                _read(candidate, connection)
            assert connection.in_transaction
    finally:
        candidate.value.runtime.close_all()


def test_reader_rejects_parent_marker_below_reader21(tmp_path):
    candidate = _receipt_candidate(tmp_path)
    try:
        with candidate.value.workflows.transaction() as connection:
            connection.execute(
                "UPDATE workflow_schema_meta SET minimum_reader_version=20 WHERE singleton=1"
            )
        with candidate.value.workflows.transaction(write=False) as connection:
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestSettlementAuthorityError,
                               match="dag_fixed_test_settlement_reader21_required"):
                _read(candidate, connection)
            assert connection.total_changes == before and connection.in_transaction
    finally:
        with candidate.value.workflows.transaction() as connection:
            connection.execute(
                "UPDATE workflow_schema_meta SET minimum_reader_version=21 WHERE singleton=1"
            )
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("publication_state", ["published", "unknown"])
def test_reader22_exposes_persisted_closure_without_authorizing_settlement(
        tmp_path, publication_state):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size,
                publication_state=publication_state)
        with candidate.value.workflows.transaction(write=False) as connection:
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            observation = _read(candidate, connection)

            assert observation.closure_persistence is not None
            closure = observation.closure_persistence
            assert closure.snapshot.closure_bytes == raw
            assert closure.snapshot.closure_digest == digest
            assert closure.snapshot.closure_size == size
            assert closure.publication_state == publication_state
            assert closure.source_receipt_authenticated is True
            assert closure.physical_stop_authority is False
            assert closure.settlement_authorized is False
            assert closure.occupancy_retained is True
            assert observation.physical_stop_authority is False
            assert observation.publication_verified is False
            assert observation.settlement_ready is False
            assert observation.settlement_authorized is False
            assert observation.occupancy_retained is True
            assert observation.provider_usage_event_count == 0
            assert observation.provider_pending_reservation_count == 0
            assert "persisted_closure_not_stop_authority" in observation.blockers
            assert "artifact_publication_unverified" in observation.blockers
            assert "provider_usage_unverified" in observation.blockers
            assert connection.total_changes == before
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        candidate.value.runtime.close_all()


def test_reader_requires_original_caller_transaction(tmp_path):
    candidate = _receipt_candidate(tmp_path)
    connection = sqlite3.connect(candidate.value.workflows.db_path)
    try:
        with pytest.raises(WorkflowFixedTestSettlementAuthorityError):
            _read(candidate, connection)
    finally:
        connection.close()
        candidate.value.runtime.close_all()
