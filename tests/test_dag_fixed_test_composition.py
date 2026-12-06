"""Pure two-pass result/physical-closure composition tests."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestClosureError,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    encode_dag_fixed_test_result,
    parse_dag_fixed_test_result,
)
from fleet_core.workflow.dag_fixed_test_composition import (
    DagFixedTestCompositionError,
    DagFixedTestProvisionalClosure,
    DagFixedTestResultFacts,
    DagFixedTestTwoPassComposer,
    compose_dag_fixed_test_result,
    is_provisional_closure_reference,
)
from tests.test_workflow_dag_fixed_test_contract import remote_result, request


class RetainedAuthority:
    def __init__(self) -> None:
        self.issuer_provenance = DagFixedTestClosureIssuerProvenance(
            "retained-node-controller", "controller-a", "7" * 64, "8" * 64,
        )
        self.facts = DagFixedTestPhysicalClosureFacts(
            "scope-a", "3" * 64, "4" * 64, "5" * 64, "6" * 64,
        )
        self.proof = None
        self.issued = 0

    def issue_closure_facts(self, *, proof):
        self.proof = proof
        self.issued += 1
        return self.facts

    def assert_owns_closure_facts(self, *, proof, facts) -> None:
        if proof is not self.proof or facts is not self.facts:
            raise DagFixedTestClosureError("closure_facts_identity_conflict")


def facts(*, passed: bool = True, junit_padding: int = 0) -> DagFixedTestResultFacts:
    request_value = request()
    return DagFixedTestResultFacts.from_request(
        request_value,
        remote_result(request_value, passed=passed, junit_padding=junit_padding),
        command_digest="5" * 64,
        args_hash="6" * 64,
    )


def provisional(*, passed: bool = True, junit_padding: int = 0):
    result_facts = facts(passed=passed, junit_padding=junit_padding)
    authority = RetainedAuthority()
    value = DagFixedTestProvisionalClosure.from_retained_authority(result_facts, authority)
    return value, authority


def publication(value: DagFixedTestProvisionalClosure, **changes: object):
    artifact = ArtifactReference(
        "dag-fixed-test-closure-" + value.closure_digest,
        value.closure_digest,
        len(value.issued_closure.canonical_bytes),
    )
    fields = {
        "state": "published",
        "occupancy_retained": True,
        "closure_digest": value.closure_digest,
        "artifact": artifact,
    }
    fields.update(changes)
    return SimpleNamespace(**fields)


def test_first_pass_digest_is_proof_free_and_provisional_reference_is_explicit() -> None:
    value, authority = provisional()
    assert authority.issued == 1
    assert is_provisional_closure_reference(value.provisional_reference)
    assert value.provisional_proof.closure_evidence == (value.provisional_reference,)
    assert value.execution_result_digest == value.facts.execution_result_digest
    assert value.execution_result_digest == value.facts.execution_result_digest
    assert value.issued_closure.closure.execution_result_digest == value.execution_result_digest


def test_result_digest_does_not_include_closure_reference_but_result_changes_with_facts() -> None:
    first, _ = provisional(junit_padding=0)
    changed_closure = replace(first.issued_closure, issuer_provenance=replace(
        first.issued_closure.issuer_provenance, issuer_digest="9" * 64,
    ))
    assert changed_closure.closure.execution_result_digest == first.execution_result_digest
    assert facts(junit_padding=1).execution_result_digest != first.execution_result_digest


def test_first_pass_requires_exact_retained_facts_identity() -> None:
    result_facts = facts()

    class CopyingAuthority(RetainedAuthority):
        def issue_closure_facts(self, *, proof):
            self.proof = proof
            return replace(self.facts)

    with pytest.raises(DagFixedTestCompositionError, match="authority"):
        DagFixedTestProvisionalClosure.from_retained_authority(result_facts, CopyingAuthority())


def test_final_pass_requires_published_real_artifact_and_keeps_digest() -> None:
    value, _ = provisional()
    result = compose_dag_fixed_test_result(value, publication(value))
    assert result.execution_result_digest == value.execution_result_digest
    assert result.terminal_proof.closure_evidence[0].artifact_id == (
        "dag-fixed-test-closure-" + value.closure_digest
    )
    raw = encode_dag_fixed_test_result(result, request=value.facts.request)
    assert parse_dag_fixed_test_result(raw, request=value.facts.request) == result


def test_final_pass_rejects_unknown_publication_and_provisional_artifact() -> None:
    value, _ = provisional()
    unknown = publication(value, state="unknown", artifact=None)
    with pytest.raises(DagFixedTestCompositionError, match="unknown"):
        compose_dag_fixed_test_result(value, unknown)
    provisional_outcome = publication(value, artifact=value.provisional_reference)
    with pytest.raises(DagFixedTestCompositionError, match="provisional"):
        compose_dag_fixed_test_result(value, provisional_outcome)


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        ("closure_digest", "f" * 64, "closure_digest"),
        ("artifact", ArtifactReference("dag-fixed-test-closure-x", "x" * 64, 1), "artifact"),
    ],
)
def test_final_pass_rejects_changed_publication_identity(field, replacement, message) -> None:
    value, _ = provisional()
    outcome = publication(value, **{field: replacement})
    with pytest.raises(DagFixedTestCompositionError, match=message):
        compose_dag_fixed_test_result(value, outcome)


def test_final_pass_rejects_changed_closure_command_context_or_result_digest() -> None:
    value, _ = provisional()
    for field in ("command_id", "context_digest", "execution_result_digest"):
        outcome = publication(value)
        original = getattr(value.issued_closure.closure, field)
        object.__setattr__(value.issued_closure.closure, field, "9" * 64)
        with pytest.raises(DagFixedTestCompositionError):
            compose_dag_fixed_test_result(value, outcome)
        # Restore a valid closure so each mutation tests the same boundary.
        object.__setattr__(value.issued_closure.closure, field, original)
        value, _ = provisional()


def test_composer_consumes_publication_once_even_when_first_attempt_fails() -> None:
    value, _ = provisional()
    composer = DagFixedTestTwoPassComposer(value)
    with pytest.raises(DagFixedTestCompositionError, match="unknown"):
        composer.compose(publication(value, state="unknown", artifact=None))
    with pytest.raises(DagFixedTestCompositionError, match="duplicate"):
        composer.compose(publication(value))
