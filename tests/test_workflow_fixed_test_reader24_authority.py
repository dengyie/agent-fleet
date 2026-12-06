"""Diagnose the remaining writer boundary after real reader-24 HTTP acceptance.

The fixture runs the original registration/admission/NodeJournal/receipt path
with explicit L2 controller ports. It authenticates persistence, never live
Linux physical stop or provider-zero settlement. Positive release/settlement
contracts remain independent RED probes until those authorities are wired.
"""
from __future__ import annotations

import base64

import pytest

from test_workflow_fixed_test_execution_witness_http import (
    _post,
    authenticated as authenticated,  # noqa: PLC0414 - pytest fixture export
    candidate as candidate,  # noqa: PLC0414 - pytest fixture export
)
from test_workflow_fixed_test_settlement_writer import _occupancy

from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    parse_dag_fixed_test_result,
)
from fleet_core.workflow.identity import canonical_json
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.infrastructure.workflow_fixed_test_control import (
    FixedTestControlRequest,
    WorkflowFixedTestControl,
)
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest,
    WorkflowFixedTestSettlement,
)
from hub.infrastructure.workflow_fixed_test_settlement_reader import (
    FixedTestSettlementAuthorityReader,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


def _scope(context):
    return {
        name: getattr(context, name)
        for name in (
            "owner_id", "workspace_id", "workflow_id", "step_key", "generation",
            "context_digest",
        )
    }


def test_reader24_authenticated_closure_reaches_remaining_settlement_authority(candidate):
    setup = candidate.setup
    response = _post(candidate)
    assert response.status_code == 200, response.get_json()
    repository = setup.value.workflows
    context = setup.dispatch.context
    command = setup.value.commands.get(setup.dispatch.command_id)
    result = parse_dag_fixed_test_result(
        canonical_json(command["result"]["result"]),
        request=DagFixedTestRequest.from_context(context),
    )
    request = FixedTestSettlementRequest(
        **_scope(context), command_id=command["command_id"],
        evidence=DagFixedTestUsageEvidence(
            result.terminal_proof, "succeeded", True, True, True, 0, 0, 0, 0,
        ),
    )

    with repository.transaction() as connection:
        before, changes = _occupancy(connection), connection.total_changes
        trace = []
        connection.set_trace_callback(trace.append)
        observation = FixedTestSettlementAuthorityReader(repository).read_in_writer(
            connection, **_scope(context),
        )
        assert observation.command_state == "succeeded"
        assert observation.journal_receipt.receipt_digest == candidate.body[
            "execution_witness"]["receipt_digest"]
        closure = observation.closure_persistence
        assert closure is not None and closure.source_receipt_authenticated is True
        assert closure.publication_state == "published"
        assert closure.snapshot.closure_bytes == base64.b64decode(
            candidate.body["closure_publication"]["closure_bytes"], validate=True,
        )
        assert observation.physical_stop_authority is True
        assert observation.publication_verified is False
        assert observation.settlement_ready is True
        assert observation.trusted_execution_witness is not None
        assert observation.trusted_lineage_digest
        assert observation.settlement_authorized is False
        assert observation.occupancy_retained is True
        assert "artifact_publication_unverified" in observation.blockers
        assert "occupancy_retained" in observation.blockers

        with pytest.raises(WorkflowRepositoryError,
                           match="^dag_fixed_test_settlement_unavailable$") as error:
            WorkflowFixedTestSettlement(repository, enabled=True).settle_in_writer(
                connection, request, now=setup.value.clock(),
            )
        # The reader has trusted source facts; settlement still requires the
        # original prepared-delivery barrier and publication receipt.
        assert error.value.__cause__ is None
        connection.set_trace_callback(None)
        assert connection.in_transaction and connection.total_changes == changes
        assert _occupancy(connection) == before
        assert any("platform_node_journal_receipts" in sql for sql in trace)
        assert any("platform_fixed_test_closure_publications" in sql for sql in trace)
        assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)


@pytest.mark.parametrize("action", ["cancel", "reconcile"])
def test_reader24_authenticated_success_does_not_release_control_occupancy(candidate, action):
    setup = candidate.setup
    response = _post(candidate)
    assert response.status_code == 200, response.get_json()
    repository = setup.value.workflows
    context = setup.dispatch.context
    run = repository.get(context.owner_id, context.workflow_id)
    request = FixedTestControlRequest(
        **_scope(context), expected_revision=run.revision,
        dispatch_token=context.dispatch_token, action=action,
    )
    with repository.transaction() as connection:
        before, changes = _occupancy(connection), connection.total_changes
        observation = WorkflowFixedTestControl(repository, enabled=True).control_in_writer(
            connection, request, now=setup.value.clock(),
        )
        assert observation.state == "unknown"
        assert observation.command_present is True
        assert observation.command_claimed is True
        assert observation.journal_receipt_present is True
        assert observation.physical_stop_authority is False
        assert observation.execution_authorized is False
        assert observation.occupancy_retained is True
        assert observation.reason_code == "dag_fixed_test_control_execution_unresolved"
        assert connection.in_transaction and connection.total_changes == changes
        assert _occupancy(connection) == before
