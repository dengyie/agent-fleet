"""Pure Hub physical-closure reader tests.

The receipt fixture deliberately uses a fixture closure artifact.  These tests
exercise the pure binding seam only: constructing a valid closure DTO here does
not establish Linux process closure, settlement authority, or execution
permission.
"""
from __future__ import annotations

import builtins
import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest
from test_workflow_fixed_test_receipt_provenance import _receipt_candidate

from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_authority_issued_closure_bytes,
    encode_dag_fixed_test_physical_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_receipt import (
    parse_dag_fixed_test_journal_receipt,
)
from fleet_core.workflow.identity import canonical_json
from hub.infrastructure.workflow_fixed_test_closure import (
    AuthenticatedFixedTestClosureInput,
    FixedTestClosureSnapshot,
    WorkflowFixedTestClosureError,
    read_authenticated_fixed_test_closure,
)


def _input(tmp_path, *, state: str = "succeeded"):
    candidate = _receipt_candidate(tmp_path, state=state)
    if candidate.result is None:
        pytest.fail("the fixture must provide a terminal proof")
    proof = candidate.result.terminal_proof
    facts = DagFixedTestPhysicalClosureFacts(
        "linux-sandbox-reader-test",
        "4" * 64,
        "5" * 64,
        "6" * 64,
        "7" * 64,
    )
    closure = DagFixedTestPhysicalClosure.from_terminal_proof(proof, facts)
    closure_bytes = encode_dag_fixed_test_physical_closure_bytes(closure)
    receipt = parse_dag_fixed_test_journal_receipt(
        canonical_json(candidate.journal_receipt)
    )
    snapshot = FixedTestClosureSnapshot(
        candidate.command["command_id"],
        receipt.receipt_digest,
        closure_bytes,
        closure.closure_digest,
        len(closure_bytes),
    )
    value = AuthenticatedFixedTestClosureInput(
        candidate.context.owner_id,
        candidate.context.workspace_id,
        candidate.context.workflow_id,
        candidate.context.step_key,
        candidate.context.generation,
        candidate.context.context_digest,
        candidate.command["command_id"],
        receipt,
        proof,
        candidate.context,
        (snapshot,),
    )
    return candidate, value, closure, closure_bytes, snapshot


def _close(candidate) -> None:
    candidate.value.runtime.close_all()


def test_matching_closure_returns_identity_observation_without_authorization(tmp_path):
    candidate, value, closure, raw, snapshot = _input(tmp_path)
    try:
        observation = read_authenticated_fixed_test_closure(value)
        assert observation.closure == closure
        assert observation.command_id == value.command_id
        assert observation.receipt_digest == value.journal_receipt.receipt_digest
        assert observation.closure_digest == snapshot.closure_digest
        assert observation.closure_size == len(raw)
        assert observation.source_receipt_authenticated is True
        assert observation.identity_verified is True
        assert not hasattr(observation, "settlement_authorized")
        assert not hasattr(observation, "execution_authorized")
    finally:
        _close(candidate)


def test_missing_and_duplicate_rows_fail_closed(tmp_path):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_missing"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=()))
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_duplicate"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(snapshot, snapshot)))
    finally:
        _close(candidate)


def test_prior_digest_is_a_replay_fence(tmp_path):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_replay"):
            read_authenticated_fixed_test_closure(
                value, prior_closure_digests=(snapshot.closure_digest,)
            )
    finally:
        _close(candidate)


def test_corrupt_closure_bytes_fail_after_snapshot_hash_is_updated(tmp_path):
    candidate, value, _closure, raw, snapshot = _input(tmp_path)
    try:
        corrupt = raw[:-1] + (b"0" if raw[-1:] != b"0" else b"1")
        damaged = FixedTestClosureSnapshot(
            snapshot.command_id,
            snapshot.source_receipt_digest,
            corrupt,
            hashlib.sha256(corrupt).hexdigest(),
            len(corrupt),
        )
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_unavailable"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(damaged,)))
    finally:
        _close(candidate)


def test_noncanonical_closure_bytes_fail_closed(tmp_path):
    candidate, value, closure, _raw, snapshot = _input(tmp_path)
    try:
        noncanonical = json.dumps(
            closure.payload(), sort_keys=True, indent=1
        ).encode("utf-8")
        assert noncanonical != closure.canonical_bytes
        damaged = FixedTestClosureSnapshot(
            snapshot.command_id,
            snapshot.source_receipt_digest,
            noncanonical,
            hashlib.sha256(noncanonical).hexdigest(),
            len(noncanonical),
        )
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_unavailable"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(damaged,)))
    finally:
        _close(candidate)


@pytest.mark.parametrize("field, replacement", [
    ("closure_digest", "f" * 64),
    ("closure_size", 1),
])
def test_forged_snapshot_digest_or_size_is_revalidated(tmp_path, field, replacement):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        forged = replace(snapshot)
        object.__setattr__(forged, field, replacement)
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_input_invalid"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(forged,)))
    finally:
        _close(candidate)


def test_receipt_digest_conflict_is_rejected(tmp_path):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        forged = replace(snapshot, source_receipt_digest="f" * 64)
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_receipt_conflict"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(forged,)))
    finally:
        _close(candidate)


def test_command_and_context_binding_conflicts_are_rejected(tmp_path):
    candidate, value, _closure, _raw, _snapshot_value = _input(tmp_path)
    try:
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_command_conflict"):
            read_authenticated_fixed_test_closure(replace(value, command_id="other-command"))
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_context_conflict"):
            read_authenticated_fixed_test_closure(replace(value, context_digest="f" * 64))
    finally:
        _close(candidate)


def test_receipt_and_proof_association_conflict_is_rejected(tmp_path):
    candidate, value, _closure, _raw, _snapshot_value = _input(tmp_path)
    try:
        receipt = value.journal_receipt
        fields = receipt.payload()
        fields["node_boot_id"] = "other-boot"
        from fleet_core.workflow.dag_fixed_test_receipt import dag_fixed_test_association_digest

        fields["association_digest"] = dag_fixed_test_association_digest(fields)
        changed_receipt = parse_dag_fixed_test_journal_receipt(canonical_json(fields))
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_receipt_conflict"):
            read_authenticated_fixed_test_closure(replace(value, journal_receipt=changed_receipt))

        changed_proof = replace(value.terminal_proof, node_boot_id="other-boot")
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_receipt_conflict"):
            read_authenticated_fixed_test_closure(replace(value, terminal_proof=changed_proof))
    finally:
        _close(candidate)


@pytest.mark.parametrize("state", ["failed", "unknown"])
def test_non_succeeded_receipt_is_not_closure_authority(tmp_path, state):
    candidate, value, _closure, _raw, _snapshot_value = _input(tmp_path)
    try:
        changed_receipt = replace(value.journal_receipt, journal_state=state)
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_terminal_state_conflict"):
            changed_snapshot = replace(
                value.closure_rows[0],
                source_receipt_digest=changed_receipt.receipt_digest,
            )
            read_authenticated_fixed_test_closure(
                replace(value, journal_receipt=changed_receipt,
                        closure_rows=(changed_snapshot,))
            )
    finally:
        _close(candidate)


def test_non_completed_terminal_proof_is_not_closure_authority(tmp_path):
    candidate, value, closure, _raw, snapshot = _input(tmp_path)
    try:
        changed_proof = replace(value.terminal_proof, terminal_reason="cancelled")
        changed_closure = DagFixedTestPhysicalClosure.from_terminal_proof(
            changed_proof, closure.controller_facts
        )
        changed_raw = encode_dag_fixed_test_physical_closure_bytes(changed_closure)
        changed_snapshot = replace(
            snapshot,
            closure_bytes=changed_raw,
            closure_digest=changed_closure.closure_digest,
            closure_size=len(changed_raw),
        )
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_terminal_state_conflict"):
            read_authenticated_fixed_test_closure(
                replace(value, terminal_proof=changed_proof, closure_rows=(changed_snapshot,))
            )
    finally:
        _close(candidate)


@pytest.mark.parametrize("field", ["node_boot_id", "physical_resource_key", "qualification_digest"])
def test_closure_qualification_identity_conflict_is_rejected(tmp_path, field):
    candidate, value, closure, _raw, snapshot = _input(tmp_path)
    try:
        replacement = "other-boot" if field == "node_boot_id" else "f" * 64
        changed_closure = replace(closure, **{field: replacement})
        changed_raw = encode_dag_fixed_test_physical_closure_bytes(changed_closure)
        changed_snapshot = replace(
            snapshot,
            closure_bytes=changed_raw,
            closure_digest=changed_closure.closure_digest,
            closure_size=len(changed_raw),
        )
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_unavailable"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(changed_snapshot,)))
    finally:
        _close(candidate)


def test_forged_nested_frozen_dtos_are_revalidated(tmp_path):
    candidate, value, _closure, _raw, snapshot = _input(tmp_path)
    try:
        forged_receipt = replace(value.journal_receipt)
        object.__setattr__(forged_receipt, "journal_state", "forged")
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_input_invalid"):
            read_authenticated_fixed_test_closure(replace(value, journal_receipt=forged_receipt))

        forged_proof = replace(value.terminal_proof)
        object.__setattr__(forged_proof, "provider_tokens", 1)
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_input_invalid"):
            read_authenticated_fixed_test_closure(replace(value, terminal_proof=forged_proof))

        forged_context = replace(value.context)
        object.__setattr__(forged_context, "generation", True)
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_input_invalid"):
            read_authenticated_fixed_test_closure(replace(value, context=forged_context))

        forged_snapshot = replace(snapshot)
        object.__setattr__(forged_snapshot, "closure_size", 1)
        with pytest.raises(WorkflowFixedTestClosureError, match="workflow_fixed_test_closure_input_invalid"):
            read_authenticated_fixed_test_closure(replace(value, closure_rows=(forged_snapshot,)))
    finally:
        _close(candidate)


def test_reader_has_no_sql_or_filesystem_side_effect(tmp_path, monkeypatch):
    candidate, value, _closure, _raw, _snapshot_value = _input(tmp_path)
    try:
        def forbidden(*_args, **_kwargs):
            raise AssertionError("pure closure reader performed I/O")

        monkeypatch.setattr(sqlite3, "connect", forbidden)
        monkeypatch.setattr(builtins, "open", forbidden)
        assert read_authenticated_fixed_test_closure(value).identity_verified is True
    finally:
        _close(candidate)


class _RetainedAuthority:
    """Exact retained object fixture; it does not represent Linux authority."""

    def __init__(self, facts, proof):
        self.facts = facts
        self.proof = proof
        self.issuer_provenance = DagFixedTestClosureIssuerProvenance(
            "retained-node-controller", "controller-a", "8" * 64, "9" * 64,
        )

    def issue_closure_facts(self, *, proof):
        if proof is not self.proof:
            raise ValueError("proof_conflict")
        return self.facts

    def assert_owns_closure_facts(self, *, proof, facts):
        if proof is not self.proof or facts is not self.facts:
            raise ValueError("authority_conflict")


def _schema2_input(tmp_path):
    candidate, value, closure, _raw, snapshot = _input(tmp_path)
    authority = _RetainedAuthority(closure.controller_facts, value.terminal_proof)
    issued = DagFixedTestAuthorityIssuedClosure(
        2, "dag_fixed_test_physical_resource_closure", closure,
        authority.issuer_provenance,
    )
    raw = encode_dag_fixed_test_authority_issued_closure_bytes(issued)
    schema2_snapshot = replace(snapshot, closure_bytes=raw,
                               closure_digest=issued.closure_digest,
                               closure_size=len(raw))
    return candidate, replace(value, closure_rows=(schema2_snapshot,),
                              closure_authority=authority,
                              authority_issued_closure=issued), issued


def test_schema2_requires_original_issued_closure_and_rebinds_authority(tmp_path):
    candidate, value, issued = _schema2_input(tmp_path)
    try:
        observation = read_authenticated_fixed_test_closure(value)
        assert observation.closure == issued.closure
        assert observation.closure_schema_version == 2
        assert observation.issuer_provenance == issued.issuer_provenance
        assert not hasattr(observation, "settlement_authorized")
    finally:
        _close(candidate)


def test_schema2_wire_reparse_cannot_restore_authority(tmp_path):
    candidate, value, issued = _schema2_input(tmp_path)
    try:
        parsed = replace(issued)
        object.__setattr__(parsed, "closure", replace(
            issued.closure,
            controller_facts=replace(issued.closure.controller_facts),
        ))
        with pytest.raises(WorkflowFixedTestClosureError,
                           match="workflow_fixed_test_closure_authority"):
            read_authenticated_fixed_test_closure(
                replace(value, authority_issued_closure=parsed)
            )
    finally:
        _close(candidate)


def test_schema2_requires_explicit_authority_and_rejects_issuer_drift(tmp_path):
    candidate, value, issued = _schema2_input(tmp_path)
    try:
        with pytest.raises(WorkflowFixedTestClosureError,
                           match="workflow_fixed_test_closure_authority_unavailable"):
            read_authenticated_fixed_test_closure(
                replace(value, closure_authority=None)
            )
        object.__setattr__(value.closure_authority.issuer_provenance,
                           "issuer_epoch", "a" * 64)
        with pytest.raises(WorkflowFixedTestClosureError,
                           match="workflow_fixed_test_closure_authority_conflict"):
            read_authenticated_fixed_test_closure(value)
    finally:
        _close(candidate)


@pytest.mark.parametrize("mutate", ["unknown", "pretty", "duplicate"])
def test_schema2_wire_shape_errors_remain_fail_closed(tmp_path, mutate):
    candidate, value, _issued = _schema2_input(tmp_path)
    try:
        raw = value.closure_rows[0].closure_bytes
        if mutate == "pretty":
            payload = json.loads(raw)
            raw = json.dumps(payload, indent=2).encode("utf-8")
        elif mutate == "unknown":
            payload = json.loads(raw)
            payload["issuer_provenance"]["unknown"] = 1
            raw = canonical_json(payload)
        else:
            marker = b'"schema_version":2'
            raw = raw.replace(marker, marker + b',"schema_version":2', 1)
        forged = replace(value.closure_rows[0], closure_bytes=raw,
                         closure_digest=hashlib.sha256(raw).hexdigest(),
                         closure_size=len(raw))
        with pytest.raises(WorkflowFixedTestClosureError):
            read_authenticated_fixed_test_closure(
                replace(value, closure_rows=(forged,))
            )
    finally:
        _close(candidate)
