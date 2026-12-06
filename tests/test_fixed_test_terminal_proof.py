"""Pure fixed-test terminal proof and exact zero-usage verifier tests."""
from __future__ import annotations

import dataclasses
import hashlib
import json

import pytest

from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    remote_test_command_id,
)
from fleet_core.workflow.fixed_test_terminal_proof import (
    FixedTestProofError,
    FixedTestTerminalExpectation,
    FixedTestTerminalProof,
    ProviderEvidence,
    ZeroUsageVerdict,
    verify_fixed_test_zero_usage,
)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def proof() -> FixedTestTerminalProof:
    return FixedTestTerminalProof(
        command_id=remote_test_command_id("a" * 64), args_hash="b" * 64,
        workflow_id="workflow-a", step_key="test", generation=1,
        dispatch_token="a" * 64, run_id="wf-run-" + "a" * 64,
        node_id="node-a", node_boot_id="boot-a", worker_id="worker-a",
        input_digest="d" * 64, binding_digest="e" * 64,
        source_revision_digest="f" * 64, subject_digest="0" * 64,
        recipe_id=REMOTE_TEST_RECIPE, recipe_revision=REMOTE_TEST_REVISION,
        report_hash=digest("report"), junit_sha256=digest("junit"),
        sandbox_profile_digest="1" * 64, sandbox_scope_id="scope-a",
        sandbox_terminal_digest="2" * 64, network_policy_digest="3" * 64,
    )


def expectation(value: FixedTestTerminalProof | None = None) -> FixedTestTerminalExpectation:
    value = value or proof()
    return FixedTestTerminalExpectation(
        proof=value, command_state="succeeded", authenticated_receipt=True,
        report_complete=True, resource_closed=True,
    )


def evidence(**changes: object) -> ProviderEvidence:
    value = ProviderEvidence(usage_events=0, pending_reservations=0,
                             provider_tokens=0, provider_requests=0)
    return dataclasses.replace(value, **changes)


def test_matching_authenticated_closed_proof_returns_exact_zero_verdict() -> None:
    verdict = verify_fixed_test_zero_usage(proof(), expectation(), evidence())
    assert verdict == ZeroUsageVerdict(tokens=0, requests=0, complete=True)


@pytest.mark.parametrize("field", [
    "args_hash", "workflow_id", "step_key", "generation",
    "node_id", "node_boot_id", "worker_id", "input_digest", "binding_digest", "source_revision_digest",
    "subject_digest", "report_hash", "junit_sha256",
    "sandbox_profile_digest", "sandbox_scope_id", "sandbox_terminal_digest", "network_policy_digest",
])
def test_identity_mismatch_fails_closed(field: str) -> None:
    value = proof()
    if field in {"args_hash", "dispatch_token", "input_digest", "binding_digest", "source_revision_digest",
                 "subject_digest", "report_hash", "junit_sha256", "sandbox_profile_digest",
                 "sandbox_terminal_digest", "network_policy_digest"}:
        replacement = "9" * 64
    elif field in {"generation", "recipe_revision"}:
        replacement = 2
    elif field == "recipe_id":
        replacement = "other"
    else:
        replacement = "wrong"
    with pytest.raises(FixedTestProofError, match="terminal_proof_identity_mismatch"):
        try:
            changed = dataclasses.replace(value, **{field: replacement})
        except FixedTestProofError:
            pytest.fail("replacement must remain a valid proof so verifier can compare identity")
        verify_fixed_test_zero_usage(changed, expectation(), evidence())


@pytest.mark.parametrize("changes", [
    {"command_state": "running"}, {"command_state": "failed"},
    {"authenticated_receipt": False}, {"report_complete": False}, {"resource_closed": False},
])
def test_missing_terminal_authority_fails_closed(changes: dict[str, object]) -> None:
    with pytest.raises(FixedTestProofError, match="terminal_proof_incomplete"):
        verify_fixed_test_zero_usage(proof(), dataclasses.replace(expectation(), **changes), evidence())


@pytest.mark.parametrize("changes", [
    {"usage_events": None}, {"pending_reservations": None}, {"provider_tokens": None},
    {"provider_requests": None}, {"usage_events": 1}, {"pending_reservations": 1},
    {"provider_tokens": 1}, {"provider_requests": 1},
])
def test_missing_or_nonzero_provider_evidence_is_not_zero(changes: dict[str, object]) -> None:
    with pytest.raises(FixedTestProofError, match="provider_usage_not_zero"):
        verify_fixed_test_zero_usage(proof(), expectation(), evidence(**changes))


def test_run_counters_or_pass_status_are_not_inputs_to_verdict() -> None:
    # The proof verifier has no Run usage counters or test verdict argument;
    # those values cannot turn an absent provider evidence record into zero.
    with pytest.raises(FixedTestProofError, match="provider_usage_not_zero"):
        verify_fixed_test_zero_usage(proof(), expectation(), evidence(usage_events=None))


@pytest.mark.parametrize("change", [
    {"schema_version": True}, {"proof_type": "other"}, {"generation": True},
    {"args_hash": "A" * 64}, {"sandbox_scope_id": ""}, {"unknown": 1},
])
def test_wire_rejects_unknown_fields_and_invalid_scalars(change: dict[str, object]) -> None:
    payload = proof().payload()
    payload.update(change)
    with pytest.raises(FixedTestProofError):
        FixedTestTerminalProof.from_payload(payload)


def test_wire_round_trip_requires_canonical_bytes() -> None:
    value = proof()
    raw = value.canonical_bytes
    assert FixedTestTerminalProof.from_bytes(raw) == value
    parsed = json.loads(raw)
    noncanonical = json.dumps(parsed, indent=2, ensure_ascii=False).encode()
    with pytest.raises(FixedTestProofError, match="noncanonical_terminal_proof"):
        FixedTestTerminalProof.from_bytes(noncanonical)


def test_payload_is_bounded() -> None:
    with pytest.raises(FixedTestProofError):
        FixedTestTerminalProof.from_payload(dataclasses.replace(proof(), sandbox_scope_id="x" * 129).payload())


def test_recipe_revision_bool_is_rejected_at_constructor_and_wire_boundary() -> None:
    with pytest.raises(FixedTestProofError):
        dataclasses.replace(proof(), recipe_revision=True)
    payload = proof().payload()
    payload["recipe_revision"] = True
    with pytest.raises(FixedTestProofError):
        FixedTestTerminalProof.from_payload(payload)


def test_public_verifier_revalidates_forged_frozen_slots() -> None:
    value = proof()
    object.__setattr__(value, "generation", True)
    with pytest.raises(FixedTestProofError, match="invalid_terminal_proof_integer"):
        verify_fixed_test_zero_usage(value, expectation(), evidence())

    provider = evidence()
    object.__setattr__(provider, "provider_tokens", True)
    with pytest.raises(FixedTestProofError, match="invalid_provider_evidence"):
        verify_fixed_test_zero_usage(proof(), expectation(), provider)

    expected = expectation()
    object.__setattr__(expected, "authenticated_receipt", 1)
    with pytest.raises(FixedTestProofError, match="terminal_proof_incomplete"):
        verify_fixed_test_zero_usage(proof(), expected, evidence())


def test_proof_from_bytes_uses_bounded_json_errors() -> None:
    with pytest.raises(FixedTestProofError, match="invalid_terminal_proof_json"):
        FixedTestTerminalProof.from_bytes(b"\xff")
    with pytest.raises(FixedTestProofError):
        FixedTestTerminalProof.from_bytes(b"{" * 40 + b"}" * 40)


@pytest.mark.parametrize("field,replacement", [
    ("command_id", remote_test_command_id("9" * 64)),
    ("run_id", "wf-run-" + "9" * 64),
    ("dispatch_token", "9" * 64),
])
def test_proof_rejects_command_run_token_relationship_conflicts(field: str, replacement: str) -> None:
    value = proof().payload()
    value[field] = replacement
    with pytest.raises(FixedTestProofError, match="terminal_proof_dispatch_conflict"):
        FixedTestTerminalProof.from_payload(value)


def test_other_well_formed_dispatch_proof_does_not_match_expectation() -> None:
    token = "9" * 64
    changed = dataclasses.replace(proof(), command_id=remote_test_command_id(token),
        run_id="wf-run-" + token, dispatch_token=token)
    with pytest.raises(FixedTestProofError, match="terminal_proof_identity_mismatch"):
        verify_fixed_test_zero_usage(changed, expectation(), evidence())


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(FixedTestTerminalProof)])
def test_public_boundaries_reject_missing_frozen_proof_slots(field: str) -> None:
    value = proof()
    expected = expectation(value)
    object.__delattr__(value, field)
    with pytest.raises(FixedTestProofError):
        _ = value.canonical_bytes
    with pytest.raises(FixedTestProofError):
        verify_fixed_test_zero_usage(value, expected, evidence())


def test_payload_revalidates_proof_before_exporting_wire_mapping() -> None:
    value = proof()
    object.__setattr__(value, "generation", True)
    with pytest.raises(FixedTestProofError, match="invalid_terminal_proof_integer"):
        value.payload()


@pytest.mark.parametrize("changes", [
    {"tokens": False}, {"tokens": 0.0}, {"requests": False}, {"requests": 0.0},
    {"complete": 1}, {"complete": 1.0},
])
def test_zero_usage_verdict_requires_exact_integer_and_boolean_types(changes: dict[str, object]) -> None:
    with pytest.raises(FixedTestProofError, match="invalid_zero_usage_verdict"):
        ZeroUsageVerdict(**({"tokens": 0, "requests": 0, "complete": True} | changes))


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(FixedTestTerminalProof)])
def test_payload_rejects_missing_frozen_proof_slots(field: str) -> None:
    value = proof()
    object.__delattr__(value, field)
    with pytest.raises(FixedTestProofError):
        value.payload()
