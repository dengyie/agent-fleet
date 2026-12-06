"""Pure schema-2 zero-usage observation; no writer/projector integration."""
from __future__ import annotations

import dataclasses

import pytest

from fleet_core.workflow.contract_types import ArtifactReference, CatalogRef
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_fixed_test_settlement import (
    DagFixedTestUsageEvidence,
    DagFixedTestZeroUsageObservation,
    observe_fixed_test_zero_usage,
)
from fleet_core.remote_workflow_test import remote_test_command_id


def proof(reason: str = "completed") -> DagFixedTestTerminalProof:
    token = "a" * 64
    return DagFixedTestTerminalProof(
        1, remote_test_command_id(token), "b" * 64, "c" * 64, "d" * 64, token,
        "node-a", "boot-a", "e" * 64, "f" * 64, "1" * 64, reason,
        (ArtifactReference("closed", "2" * 64, 8),), CatalogRef("dag-fixed-test-no-provider", 1), 0, 0,
    )


def evidence(**changes: object) -> DagFixedTestUsageEvidence:
    values = dict(proof=proof(), command_state="succeeded", authenticated_receipt=True,
                  report_complete=True, resource_closed=True, provider_usage_events=0,
                  provider_pending_reservations=0, provider_tokens=0, provider_requests=0)
    values.update(changes)
    return DagFixedTestUsageEvidence(**values)


def test_closed_schema2_facts_produce_only_non_authoritative_observation() -> None:
    value = observe_fixed_test_zero_usage(evidence())
    assert isinstance(value, DagFixedTestZeroUsageObservation)
    assert (value.tokens, value.requests, value.execution_authorized) == (0, 0, False)
    assert value.proof_digest == evidence().proof.proof_digest


@pytest.mark.parametrize("field", [
    "authenticated_receipt", "report_complete", "resource_closed",
])
def test_missing_terminal_closure_never_produces_zero(field: str) -> None:
    with pytest.raises(WorkflowValidationError, match="fixed_test_terminal_proof_incomplete"):
        observe_fixed_test_zero_usage(evidence(**{field: False}))


@pytest.mark.parametrize("field", [
    "provider_usage_events", "provider_pending_reservations", "provider_tokens", "provider_requests",
])
def test_unknown_or_nonzero_provider_fact_fails_closed(field: str) -> None:
    with pytest.raises(WorkflowValidationError):
        observe_fixed_test_zero_usage(evidence(**{field: None}))
    with pytest.raises(WorkflowValidationError, match="fixed_test_provider_usage_nonzero"):
        observe_fixed_test_zero_usage(evidence(**{field: 1}))


def test_cancelled_or_timed_out_proof_is_not_successful_zero_usage() -> None:
    for reason in ("cancelled", "timed_out"):
        with pytest.raises(WorkflowValidationError, match="fixed_test_terminal_not_completed"):
            observe_fixed_test_zero_usage(evidence(proof=proof(reason)))


def test_pure_observation_does_not_mutate_evidence() -> None:
    value = evidence()
    before = dataclasses.asdict(value)
    observe_fixed_test_zero_usage(value)
    assert dataclasses.asdict(value) == before

@pytest.mark.parametrize("changes", [
    {"tokens": True}, {"requests": 1}, {"execution_authorized": True},
    {"proof_digest": "bad"}, {"command_id": ""},
])
def test_observation_cannot_be_forged_after_construction(changes: dict[str, object]) -> None:
    value = observe_fixed_test_zero_usage(evidence())
    with pytest.raises(WorkflowValidationError, match="invalid_fixed_test_usage_observation"):
        dataclasses.replace(value, **changes)
