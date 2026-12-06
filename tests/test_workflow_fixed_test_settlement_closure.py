"""Pure settlement consumer seam for authenticated closure observations."""
from __future__ import annotations

import builtins
import sqlite3
from dataclasses import replace

import pytest
from test_workflow_fixed_test_closure_reader import _input
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest,
    FixedTestSettlementClosureObservation,
    WorkflowFixedTestSettlementError,
    observe_fixed_test_settlement_closure,
)
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence


def _request(candidate):
    proof = candidate.result.terminal_proof
    evidence = DagFixedTestUsageEvidence(proof, "succeeded", True, True, True, 0, 0, 0, 0)
    return FixedTestSettlementRequest(
        candidate.context.owner_id, candidate.context.workspace_id,
        candidate.context.workflow_id, candidate.context.step_key,
        candidate.context.generation, candidate.context.context_digest,
        candidate.command["command_id"], evidence,
    )


def test_valid_closure_is_consumed_as_non_authorizing_observation(tmp_path):
    candidate, value, _closure, _raw, _snapshot = _input(tmp_path)
    try:
        observation = observe_fixed_test_settlement_closure(_request(candidate), value)
        assert isinstance(observation, FixedTestSettlementClosureObservation)
        assert observation.command_id == candidate.command["command_id"]
        assert observation.child_tokens == observation.child_requests == 0
        assert observation.settlement_ready is False
        assert observation.settlement_authorized is False
        assert observation.execution_authorized is False
        assert observation.physical_stop_authority is False
        assert observation.occupancy_retained is True
        assert "settlement_projector_unavailable" in observation.blockers
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("rows, code", [
    ((), "workflow_fixed_test_closure_missing"),
    ("duplicate", "workflow_fixed_test_closure_duplicate"),
])
def test_missing_or_duplicate_closure_never_becomes_zero_settlement(tmp_path, rows, code):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        changed = replace(value, closure_rows=() if rows == () else (snapshot, snapshot))
        with pytest.raises(WorkflowFixedTestSettlementError, match=code):
            observe_fixed_test_settlement_closure(_request(candidate), changed)
    finally:
        candidate.value.runtime.close_all()


def test_replayed_closure_is_rejected_before_observation(tmp_path):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        with pytest.raises(WorkflowFixedTestSettlementError, match="workflow_fixed_test_closure_replay"):
            observe_fixed_test_settlement_closure(
                _request(candidate), value,
                prior_closure_digests=(snapshot.closure_digest,),
            )
    finally:
        candidate.value.runtime.close_all()


def test_request_identity_conflict_is_rejected(tmp_path):
    candidate, value, _closure, _raw, _snapshot = _input(tmp_path)
    try:
        request = replace(_request(candidate), workflow_id="other-workflow")
        with pytest.raises(WorkflowFixedTestSettlementError,
                           match="dag_fixed_test_settlement_closure_identity_conflict"):
            observe_fixed_test_settlement_closure(request, value)
    finally:
        candidate.value.runtime.close_all()


def test_unknown_or_failed_receipt_is_not_zero_usage(tmp_path):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        changed = replace(value, journal_receipt=replace(value.journal_receipt, journal_state="unknown"))
        changed = replace(changed, closure_rows=(replace(
            snapshot, source_receipt_digest=changed.journal_receipt.receipt_digest),))
        with pytest.raises(WorkflowFixedTestSettlementError,
                           match="workflow_fixed_test_closure_terminal_state_conflict"):
            observe_fixed_test_settlement_closure(_request(candidate), changed)
    finally:
        candidate.value.runtime.close_all()


def test_pure_consumer_performs_no_sql_or_filesystem_io(tmp_path, monkeypatch):
    candidate, value, _closure, _raw, _snapshot = _input(tmp_path)
    try:
        def forbidden(*_args, **_kwargs):
            raise AssertionError("settlement closure consumer performed I/O")

        monkeypatch.setattr(sqlite3, "connect", forbidden)
        monkeypatch.setattr(builtins, "open", forbidden)
        result = observe_fixed_test_settlement_closure(_request(candidate), value)
        assert result.occupancy_retained is True
    finally:
        candidate.value.runtime.close_all()
