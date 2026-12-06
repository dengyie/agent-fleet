"""Stopped execution is terminal evidence, never a passing test report."""
from dataclasses import replace

import pytest

from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest, parse_dag_fixed_test_result
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestContractError
from fleet_core.workflow.dag_fixed_test_stopped import (
    DagFixedTestStoppedResult, parse_dag_fixed_test_outcome,
    parse_dag_fixed_test_outcome_unbound, stopped_proof,
)
from fleet_core.workflow.identity import canonical_json
from tests.test_workflow_dag_fixed_test_contract import admitted


@pytest.mark.parametrize("reason", ["cancelled", "timed_out"])
def test_stopped_contract_roundtrip_is_disjoint_from_completed(reason):
    request = DagFixedTestRequest.from_context(admitted())
    proof = stopped_proof(request, reason=reason, command_digest="a" * 64,
        args_hash="b" * 64, artifact=ArtifactReference("closure-a", "c" * 64, 123))
    result = DagFixedTestStoppedResult.from_request(request, reason=reason, proof=proof)
    payload = result.payload()
    assert payload["protocol"] == "dag-fixed-test-stopped"
    assert payload["terminal_reason"] == reason
    assert "test_result" not in payload and "junit" not in payload and "report" not in payload
    assert parse_dag_fixed_test_outcome(result.canonical_bytes, request=request) == result
    assert parse_dag_fixed_test_outcome_unbound(result.canonical_bytes) == result
    with pytest.raises(DagFixedTestContractError):
        parse_dag_fixed_test_result(result.canonical_bytes, request=request)
    with pytest.raises(DagFixedTestContractError):
        parse_dag_fixed_test_outcome(result.canonical_bytes, request=replace(request, step_key="other"))


@pytest.mark.parametrize("mutation", [
    {"terminal_reason": "completed"}, {"terminal_reason": "unknown"},
    {"test_result": {}}, {"protocol": "dag-fixed-test"}, {"generation": True},
])
def test_stopped_contract_rejects_field_drift(mutation):
    request = DagFixedTestRequest.from_context(admitted())
    proof = stopped_proof(request, reason="cancelled", command_digest="a" * 64,
        args_hash="b" * 64, artifact=ArtifactReference("closure-a", "c" * 64, 123))
    result = DagFixedTestStoppedResult.from_request(request, reason="cancelled", proof=proof)
    with pytest.raises(DagFixedTestContractError):
        parse_dag_fixed_test_outcome(canonical_json({**result.payload(), **mutation}), request=request)


@pytest.mark.parametrize("operation", ["payload", "canonical_bytes", "encode"])
def test_stopped_incomplete_object_has_bounded_contract_error(operation):
    from fleet_core.workflow.dag_fixed_test_stopped import encode_dag_fixed_test_stopped_result
    value = object.__new__(DagFixedTestStoppedResult)
    with pytest.raises(DagFixedTestContractError):
        if operation == "encode":
            encode_dag_fixed_test_stopped_result(value, request=DagFixedTestRequest.from_context(admitted()))
        elif operation == "canonical_bytes":
            value.canonical_bytes
        else:
            value.payload()
