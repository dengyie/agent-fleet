"""Pure schema-2 physical closure contract and codec tests."""
from __future__ import annotations

import dataclasses
import json

import pytest

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract_types import ArtifactReference, CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureError,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
    validate_authority_issued_closure,
    validate_authority_issued_closure_against_terminal_proof,
    validate_closure_against_terminal_proof,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_authority_issued_closure_bytes,
    encode_dag_fixed_test_physical_closure,
    encode_dag_fixed_test_physical_closure_bytes,
    parse_dag_fixed_test_authority_issued_closure,
    parse_dag_fixed_test_authority_issued_closure_bytes,
    parse_dag_fixed_test_physical_closure,
    parse_dag_fixed_test_physical_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof


def proof() -> DagFixedTestTerminalProof:
    return DagFixedTestTerminalProof(
        1, remote_test_command_id("a" * 64), "b" * 64, "c" * 64, "d" * 64, "a" * 64,
        "node-a", "boot-a", "f" * 64, "1" * 64, "2" * 64, "completed",
        (ArtifactReference("closure-report", "3" * 64, 12),),
        CatalogRef("dag-fixed-test-no-provider", 1), 0, 0,
    )


def facts() -> DagFixedTestPhysicalClosureFacts:
    return DagFixedTestPhysicalClosureFacts("linux-sandbox-a", "4" * 64, "5" * 64, "6" * 64, "7" * 64)


def closure() -> DagFixedTestPhysicalClosure:
    return DagFixedTestPhysicalClosure.from_terminal_proof(proof(), facts())


def test_matching_closure_binds_all_terminal_identity_fields() -> None:
    value = closure()
    validate_closure_against_terminal_proof(value, proof())
    assert value.controller_closure_digest == facts().digest
    assert value.closure_digest == value.closure_digest


@pytest.mark.parametrize("field", [
    "command_id", "command_digest", "args_hash", "context_digest", "dispatch_token",
    "node_id", "node_boot_id", "physical_resource_key", "qualification_digest",
    "execution_result_digest", "terminal_reason",
])
def test_terminal_identity_mutation_is_rejected(field: str) -> None:
    value = closure()
    original = getattr(value, field)
    if field == "command_id":
        replacement = remote_test_command_id("9" * 64)
    elif field == "terminal_reason":
        replacement = "timed_out"
    elif field in {"node_id", "node_boot_id"}:
        replacement = "other-node"
    else:
        replacement = "9" * 64
    assert replacement != original
    with pytest.raises(DagFixedTestClosureError):
        try:
            changed = dataclasses.replace(value, **{field: replacement})
        except DagFixedTestClosureError:
            # Some identity relationships (command_id/dispatch_token) are
            # rejected before a detached closure can even be constructed.
            raise
        validate_closure_against_terminal_proof(changed, proof())


@pytest.mark.parametrize("field", [
    "cgroup_digest", "observation_digest", "process_digest", "resource_digest",
])
def test_controller_fact_mutation_is_structurally_valid_but_changes_closure_identity(field: str) -> None:
    original = closure()
    changed_facts = dataclasses.replace(original.controller_facts, **{field: "9" * 64})
    changed = dataclasses.replace(original, controller_facts=changed_facts)
    assert changed.controller_closure_digest != original.controller_closure_digest
    validate_closure_against_terminal_proof(changed, proof())


def test_controller_fact_boolean_is_not_a_closure_digest() -> None:
    with pytest.raises(DagFixedTestClosureError, match="controller_digest"):
        DagFixedTestPhysicalClosureFacts("linux-sandbox-a", "4" * 64, "5" * 64, "6" * 64, True)


def test_round_trip_is_byte_exact() -> None:
    value = closure()
    payload = encode_dag_fixed_test_physical_closure(value)
    raw = encode_dag_fixed_test_physical_closure_bytes(value)
    assert parse_dag_fixed_test_physical_closure(payload) == value
    assert parse_dag_fixed_test_physical_closure_bytes(raw) == value


@pytest.mark.parametrize("change", [
    {"schema_version": 2},
    {"closure_type": "other"},
    {"provider_tokens": 1},
    {"provider_requests": 1},
    {"terminal_reason": "running"},
    {"unknown": 1},
])
def test_wire_rejects_unknown_or_unsupported_values(change: dict[str, object]) -> None:
    payload = closure().payload()
    payload.update(change)
    with pytest.raises(DagFixedTestClosureError):
        parse_dag_fixed_test_physical_closure(payload)


def test_wire_rejects_noncanonical_bytes() -> None:
    value = closure()
    raw = json.dumps(value.payload(), indent=2).encode("utf-8")
    with pytest.raises(DagFixedTestClosureError, match="noncanonical"):
        parse_dag_fixed_test_physical_closure_bytes(raw)


def test_wire_rejects_duplicate_keys_and_invalid_utf8() -> None:
    value = closure()
    raw = encode_dag_fixed_test_physical_closure_bytes(value)
    duplicate = raw.replace(b'"args_hash":"c', b'"args_hash":"c', 1)
    duplicate = duplicate.replace(b'"args_hash":"' + b"c" * 64 + b'"',
                                  b'"args_hash":"' + b"c" * 64 + b'","args_hash":"' + b"c" * 64 + b'"', 1)
    with pytest.raises(DagFixedTestClosureError):
        parse_dag_fixed_test_physical_closure_bytes(duplicate)
    with pytest.raises(DagFixedTestClosureError):
        parse_dag_fixed_test_physical_closure_bytes(b"\xff")


def test_forged_frozen_slots_are_revalidated() -> None:
    value = closure()
    object.__setattr__(value, "provider_tokens", True)
    with pytest.raises(DagFixedTestClosureError, match="provider_usage"):
        encode_dag_fixed_test_physical_closure(value)


def test_contract_does_not_turn_empty_provider_observation_into_authority() -> None:
    value = closure()
    assert value.provider_tokens == 0
    assert value.provider_requests == 0
    # The contract exposes only immutable claims and no settlement verdict or
    # controller operation. Receipt authentication remains an outer concern.
    assert not hasattr(value, "settlement_authorized")

class _RetainedAuthority:
    def __init__(
        self, *, copy_facts=False, facts_value=None, issuer_id="node-controller-a",
        drift_during_issue=False, drift_during_assert=False,
        tamper_epoch_during_issue=False, tamper_epoch_during_assert=False,
    ):
        self.facts = facts_value if facts_value is not None else facts()
        self.copy_facts = copy_facts
        self.drift_during_issue = drift_during_issue
        self.drift_during_assert = drift_during_assert
        self.tamper_epoch_during_issue = tamper_epoch_during_issue
        self.tamper_epoch_during_assert = tamper_epoch_during_assert
        self.issued = []
        self.issuer_provenance = DagFixedTestClosureIssuerProvenance(
            "retained-node-controller", issuer_id, "8" * 64, "9" * 64,
        )

    def issue_closure_facts(self, *, proof):
        self.issued.append(proof)
        if self.tamper_epoch_during_issue:
            object.__setattr__(self.issuer_provenance, "issuer_epoch", "tampered")
        if self.drift_during_issue:
            self.issuer_provenance = DagFixedTestClosureIssuerProvenance(
                "retained-node-controller", self.issuer_provenance.issuer_id,
                self.issuer_provenance.issuer_epoch, "a" * 64,
            )
        if self.copy_facts:
            return dataclasses.replace(self.facts)
        return self.facts

    def assert_owns_closure_facts(self, *, proof, facts):
        if facts is not self.facts:
            raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_authority")
        assert proof == self.issued[-1]
        if self.tamper_epoch_during_assert:
            object.__setattr__(self.issuer_provenance, "issuer_epoch", "tampered")
        if self.drift_during_assert:
            self.issuer_provenance = DagFixedTestClosureIssuerProvenance(
                "retained-node-controller", self.issuer_provenance.issuer_id,
                self.issuer_provenance.issuer_epoch, "a" * 64,
            )


def test_schema2_closure_requires_exact_retained_authority_object():
    authority = _RetainedAuthority()
    value = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)
    validate_authority_issued_closure_against_terminal_proof(value, proof())
    assert value.schema_version == 2
    assert value.issuer_provenance.issuer_id == "node-controller-a"
    assert value.closure.controller_facts is authority.facts


def test_schema2_closure_rejects_reparsed_or_copied_controller_facts():
    with pytest.raises(DagFixedTestClosureError, match="authority"):
        DagFixedTestAuthorityIssuedClosure.from_retained_authority(
            proof(), _RetainedAuthority(copy_facts=True),
        )


def test_schema2_codec_round_trip_and_issuer_remains_untrusted_until_rebind():
    value = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), _RetainedAuthority())
    raw = encode_dag_fixed_test_authority_issued_closure_bytes(value)
    assert parse_dag_fixed_test_authority_issued_closure_bytes(raw) == value
    payload = value.payload()
    payload["issuer_provenance"]["issuer_digest"] = "a" * 64
    changed = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    parsed = parse_dag_fixed_test_authority_issued_closure_bytes(changed)
    assert parsed.issuer_provenance.issuer_digest == "a" * 64
    assert parsed.closure.controller_closure_digest == value.closure.controller_closure_digest
    with pytest.raises(DagFixedTestClosureError, match="authority"):
        validate_authority_issued_closure(parsed, proof(), _RetainedAuthority())


def test_schema2_wire_value_cannot_recover_exact_controller_authority():
    authority = _RetainedAuthority()
    original = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)
    parsed = parse_dag_fixed_test_authority_issued_closure_bytes(
        encode_dag_fixed_test_authority_issued_closure_bytes(original)
    )
    with pytest.raises(DagFixedTestClosureError, match="authority"):
        validate_authority_issued_closure(parsed, proof(), authority)


@pytest.mark.parametrize("drift", ["issue", "assert"])
def test_schema2_issue_rejects_issuer_provenance_drift(drift: str) -> None:
    authority = _RetainedAuthority(
        drift_during_issue=drift == "issue",
        drift_during_assert=drift == "assert",
    )
    with pytest.raises(DagFixedTestClosureError, match="issuer_conflict"):
        DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)


def test_schema2_issue_rejects_frozen_issuer_epoch_tampering() -> None:
    authority = _RetainedAuthority(tamper_epoch_during_issue=True)
    with pytest.raises(DagFixedTestClosureError, match="issuer_epoch"):
        DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)


def test_schema2_rebind_rejects_frozen_issuer_epoch_tampering() -> None:
    authority = _RetainedAuthority()
    value = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)
    object.__setattr__(authority.issuer_provenance, "issuer_epoch", "tampered")
    with pytest.raises(DagFixedTestClosureError, match="issuer_epoch"):
        validate_authority_issued_closure(value, proof(), authority)


def test_schema2_same_original_authority_rebind_is_valid() -> None:
    authority = _RetainedAuthority()
    value = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)
    validate_authority_issued_closure(value, proof(), authority)


def test_schema2_rebind_rejects_issuer_mismatch_after_facts_identity_matches() -> None:
    authority = _RetainedAuthority()
    value = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), authority)
    authority.issuer_provenance = DagFixedTestClosureIssuerProvenance(
        "retained-node-controller", "node-controller-b", "8" * 64, "9" * 64,
    )
    with pytest.raises(DagFixedTestClosureError, match="issuer_conflict"):
        validate_authority_issued_closure(value, proof(), authority)


def test_schema2_wire_rejects_duplicate_unknown_boolean_and_noncanonical_values() -> None:
    value = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof(), _RetainedAuthority())
    raw = encode_dag_fixed_test_authority_issued_closure_bytes(value)

    duplicate = raw.replace(
        b'"schema_version":2', b'"schema_version":2,"schema_version":2', 1,
    )
    with pytest.raises(DagFixedTestClosureError):
        parse_dag_fixed_test_authority_issued_closure_bytes(duplicate)

    unknown = value.payload()
    unknown["unknown"] = 1
    with pytest.raises(DagFixedTestClosureError, match="fields"):
        parse_dag_fixed_test_authority_issued_closure(unknown)

    boolean_version = value.payload()
    boolean_version["schema_version"] = True
    with pytest.raises(DagFixedTestClosureError, match="version"):
        parse_dag_fixed_test_authority_issued_closure(boolean_version)

    pretty = json.dumps(value.payload(), indent=2).encode("utf-8")
    with pytest.raises(DagFixedTestClosureError, match="noncanonical"):
        parse_dag_fixed_test_authority_issued_closure_bytes(pretty)
