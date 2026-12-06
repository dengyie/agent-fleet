"""RED contract for caller-owned stop/provider-zero settlement lineage.

The fixture authority below is an explicit test double.  Its returned facts
are useful for exercising identity, replay and concurrency boundaries only;
they do not qualify Linux, a provider, a usage ledger, or the production
settlement writer.
"""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from test_workflow_fixed_test_receipt_provenance import (
    _accept,
    _receipt_candidate,
)

from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_physical_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_receipt import (
    dag_fixed_test_association_digest,
    parse_dag_fixed_test_journal_receipt,
)
from fleet_core.workflow.identity import canonical_json
from hub.infrastructure.workflow_fixed_test_closure import (
    FixedTestClosureSnapshot,
    read_authenticated_fixed_test_closure_in_writer,
)
from hub.infrastructure.workflow_fixed_test_settlement_lineage import (
    FixedTestPhysicalStopLineage,
    FixedTestProviderZeroLineage,
    FixedTestSettlementLineageError,
    FixedTestSettlementLineageInput,
    FixedTestSettlementLineageRecorder,
    observe_fixed_test_settlement_lineage,
)


def _input(tmp_path, *, issuer_envelope=True):
    candidate = _receipt_candidate(
        tmp_path, accept=False, closure_schema=True, issuer_envelope=issuer_envelope,
    )
    proof = candidate.result.terminal_proof
    if issuer_envelope:
        issued = candidate.closure_issued
        closure_authority = candidate.closure_authority
        closure = issued.closure
        raw = candidate.closure_bytes
    else:
        facts = DagFixedTestPhysicalClosureFacts(
            "linux-sandbox-lineage-test", "4" * 64, "5" * 64, "6" * 64, "7" * 64,
        )
        closure = DagFixedTestPhysicalClosure.from_terminal_proof(proof, facts)
        closure_authority = _RetainedClosureAuthority(facts, proof)
        issued = DagFixedTestAuthorityIssuedClosure.from_retained_authority(
            proof, closure_authority,
        )
        raw = encode_dag_fixed_test_physical_closure_bytes(closure)
    try:
        if issuer_envelope:
            _accept(candidate, publication_state="published")
        else:
            _accept(candidate, closure_bytes=raw, closure_digest=hashlib.sha256(raw).hexdigest(),
                    closure_size=len(raw), publication_state="published")
    except Exception:
        _close(candidate)
        raise
    with candidate.value.workflows.transaction(write=False) as connection:
        persistence = read_authenticated_fixed_test_closure_in_writer(
            connection,
            command=candidate.value.commands.get(candidate.command["command_id"]),
            context=candidate.context,
        )
    if issuer_envelope:
        # The SQL reader returns a value-equal envelope after decoding the
        # persisted bytes. Rebind the fixture authority to that retained
        # value for this pure lineage test; the actual writer/reader boundary
        # has already been exercised above.
        closure_authority.proof = proof
    request = FixedTestSettlementLineageInput(
        candidate.context.owner_id,
        candidate.context.workspace_id,
        candidate.context.workflow_id,
        candidate.context.step_key,
        candidate.context.generation,
        candidate.context,
        parse_dag_fixed_test_journal_receipt(canonical_json(candidate.journal_receipt)),
        proof,
        issued,
        persistence,
        closure_authority,
        candidate.result,
    )
    return candidate, request, issued


class _RetainedClosureAuthority:
    """Test source for closure identity; never a Linux process authority."""

    def __init__(self, facts, proof):
        self.facts, self.proof = facts, proof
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


class _Authority:
    """Caller-owned source double; no process, provider, or SQL authority."""

    def __init__(self, request, issued):
        proof = request.terminal_proof
        closure = issued.closure
        self.stop = FixedTestPhysicalStopLineage(
            1, "dag-fixed-test-physical-stop-lineage", proof.command_id,
            proof.command_digest, proof.context_digest, proof.execution_result_digest,
            proof.node_id, proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest, request.closure_persistence.snapshot.closure_digest,
            request.journal_receipt.receipt_digest,
            closure.controller_closure_digest, closure.controller_facts.controller_scope_id,
            "a" * 64,
        )
        self.zero = FixedTestProviderZeroLineage(
            1, "dag-fixed-test-provider-zero-lineage", proof.command_id,
            proof.command_digest, proof.context_digest, proof.execution_result_digest,
            proof.node_id, proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest, request.closure_persistence.snapshot.closure_digest,
            request.journal_receipt.receipt_digest,
            "provider-ledger", "c" * 64, "d" * 64,
            proof.provider_architecture_revision, 0, 0,
        )
        self.stop_override = None
        self.zero_override = None
        self.reject_identity = False

    def issue_physical_stop_lineage(self, *, proof, closure, source_receipt_digest):
        return self.stop if self.stop_override is None else self.stop_override

    def issue_provider_zero_lineage(self, *, proof, closure, source_receipt_digest):
        return self.zero if self.zero_override is None else self.zero_override

    def assert_owns_physical_stop_lineage(self, *, proof, closure, lineage,
                                          source_receipt_digest):
        if self.reject_identity or lineage is not self.stop and lineage is not self.stop_override:
            raise ValueError("physical_stop_identity_conflict")

    def assert_owns_provider_zero_lineage(self, *, proof, closure, lineage,
                                          source_receipt_digest):
        if self.reject_identity or lineage is not self.zero and lineage is not self.zero_override:
            raise ValueError("provider_zero_identity_conflict")


def _close(candidate):
    candidate.value.runtime.close_all()


def test_red_contract_can_observe_both_lineages_without_authorizing_settlement(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        observation = observe_fixed_test_settlement_lineage(request, authority)
        assert observation.physical_stop_lineage_verified is True
        assert observation.provider_zero_lineage_verified is True
        assert observation.physical_stop_authority is False
        assert observation.provider_zero_authority is False
        assert observation.settlement_authorized is False
        assert observation.occupancy_retained is True
    finally:
        _close(candidate)


def test_missing_or_copied_authority_fails_closed(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_authority_unavailable"):
            observe_fixed_test_settlement_lineage(request, None)
        authority.reject_identity = True
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_authority_conflict"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


@pytest.mark.parametrize("kind", ["stop", "zero"])
def test_wrong_boot_or_closure_digest_never_becomes_authority(tmp_path, kind):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        if kind == "stop":
            authority.stop_override = replace(authority.stop, node_boot_id="other-boot")
        else:
            authority.zero_override = replace(authority.zero, closure_digest="f" * 64)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_(physical_stop|provider_zero)_binding_conflict"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


def test_unknown_provider_lineage_keeps_occupancy(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        authority.zero_override = None
        authority.zero = None
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_provider_zero_unavailable"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


def test_unknown_physical_stop_lineage_keeps_occupancy(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        authority.stop = None
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_physical_stop_unavailable"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


@pytest.mark.parametrize("kind", ["stop", "zero"])
@pytest.mark.parametrize("field", ["physical_resource_key", "qualification_digest"])
def test_wrong_resource_or_qualification_never_becomes_lineage_authority(
    tmp_path, kind, field,
):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        if kind == "stop":
            authority.stop_override = replace(
                authority.stop,
                **{field: "b" * 64 if field == "physical_resource_key" else "e" * 64},
            )
        else:
            authority.zero_override = replace(
                authority.zero,
                **{field: "b" * 64 if field == "physical_resource_key" else "e" * 64},
            )
        with pytest.raises(FixedTestSettlementLineageError,
                           match=f"lineage_{'physical_stop' if kind == 'stop' else 'provider_zero'}_binding_conflict"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


def test_closure_persistence_drift_is_rejected_before_lineage_binding(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        snapshot = request.closure_persistence.snapshot
        drifted_bytes = snapshot.closure_bytes + b" "
        drifted = replace(
            snapshot,
            closure_bytes=drifted_bytes,
            closure_digest=hashlib.sha256(drifted_bytes).hexdigest(),
            closure_size=len(drifted_bytes),
        )
        request = replace(
            request,
            closure_persistence=replace(
                request.closure_persistence, snapshot=drifted,
            ),
        )
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_closure_persistence_conflict"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


def test_observer_performs_no_sql_or_filesystem_io(tmp_path, monkeypatch):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        import builtins
        import sqlite3

        monkeypatch.setattr(builtins, "open",
                            lambda *_args, **_kwargs: pytest.fail("filesystem I/O"))
        monkeypatch.setattr(sqlite3, "connect",
                            lambda *_args, **_kwargs: pytest.fail("SQL I/O"))
        observation = observe_fixed_test_settlement_lineage(request, authority)
        assert observation.occupancy_retained is True
        assert observation.settlement_authorized is False
    finally:
        _close(candidate)


def test_replay_digest_is_rejected_without_mutation(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        observation = observe_fixed_test_settlement_lineage(request, authority)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_replay"):
            observe_fixed_test_settlement_lineage(
                request, authority,
                prior_lineage_digests=(observation.lineage_digest,),
            )
    finally:
        _close(candidate)


def test_record_only_recorder_serializes_duplicate_workers_and_rejects_conflict(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    recorder = FixedTestSettlementLineageRecorder()
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: recorder.record(request, authority), range(8),
            ))
        assert all(result is results[0] for result in results)
        assert results[0].occupancy_retained is True
        authority.stop_override = replace(authority.stop, stop_observation_digest="e" * 64)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_record_conflict"):
            recorder.record(request, authority)
    finally:
        _close(candidate)


def _receipt_drift(request, **changes):
    payload = request.journal_receipt.payload()
    payload.update(changes)
    payload["association_digest"] = dag_fixed_test_association_digest(payload)
    receipt = parse_dag_fixed_test_journal_receipt(canonical_json(payload))
    return replace(
        request,
        journal_receipt=receipt,
        closure_persistence=replace(
            request.closure_persistence,
            source_receipt_digest=receipt.receipt_digest,
            snapshot=replace(request.closure_persistence.snapshot,
                             source_receipt_digest=receipt.receipt_digest),
        ),
    )


@pytest.mark.parametrize("changes", [
    {"result_digest": "0" * 64},
    {"args_hash": "0" * 64},
    {"workflow_id": "other-workflow"},
    {"generation": 2},
    {"binding_digest": "0" * 64},
    {"request_digest": "0" * 64},
])
def test_receipt_result_and_request_drift_cannot_observe_lineage(tmp_path, changes):
    candidate, request, issued = _input(tmp_path)
    try:
        request = _receipt_drift(request, **changes)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_(result|receipt)_conflict"):
            observe_fixed_test_settlement_lineage(request, _Authority(request, issued))
    finally:
        _close(candidate)


@pytest.mark.parametrize("changed", ["request", "authority", "facts"])
def test_recorder_never_returns_an_observation_from_another_retained_source(
    tmp_path, changed,
):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    recorder = FixedTestSettlementLineageRecorder()
    try:
        recorder.record(request, authority)
        if changed == "request":
            request = replace(request)
        elif changed == "authority":
            authority = _Authority(request, issued)
        else:
            authority.stop_override = replace(authority.stop)
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_record_conflict"):
            recorder.record(request, authority)
    finally:
        _close(candidate)


def test_recorder_capacity_is_bounded_without_evicting_the_replay_fence(tmp_path, monkeypatch):
    import test_workflow_dag_fixed_test_integration as integration

    first, request, issued = _input(tmp_path / "first")
    with monkeypatch.context() as patch:
        patch.setattr(integration, "WORKFLOW", "lineage-other-workflow")
        second, other_request, other_issued = _input(tmp_path / "second")
    authority = _Authority(request, issued)
    other_authority = _Authority(other_request, other_issued)
    try:
        assert request.terminal_proof.command_id != other_request.terminal_proof.command_id
        recorder = FixedTestSettlementLineageRecorder(max_records=1)
        original = recorder.record(request, authority)
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_record_capacity"):
            recorder.record(other_request, other_authority)
        assert recorder.record(request, authority) is original
    finally:
        _close(first)
        _close(second)


def test_mutated_snapshot_size_is_revalidated_at_observation_boundary(tmp_path):
    candidate, request, issued = _input(tmp_path)
    try:
        authority = _Authority(request, issued)
        object.__setattr__(request.closure_persistence.snapshot, "closure_size", 1)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_closure_persistence_invalid"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


def test_provider_architecture_revision_requires_an_exact_integer(tmp_path):
    candidate, request, issued = _input(tmp_path)
    try:
        authority = _Authority(request, issued)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_architecture_conflict"):
            replace(authority.zero,
                    provider_architecture_revision=CatalogRef("dag-fixed-test-no-provider", True))
    finally:
        _close(candidate)


def test_observation_cannot_be_relabelled_to_a_different_command(tmp_path):
    candidate, request, issued = _input(tmp_path)
    try:
        result = observe_fixed_test_settlement_lineage(request, _Authority(request, issued))
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_observation_invalid"):
            replace(result, command_id="other-command")
    finally:
        _close(candidate)


def test_authenticated_writer_and_sql_reader_accept_issuer_envelope(tmp_path):
    """A canonical retained schema-2 envelope survives the original writer."""
    candidate, request, issued = _input(tmp_path, issuer_envelope=True)
    try:
        assert request.closure_persistence.snapshot.closure_bytes == issued.canonical_bytes
        assert request.closure_persistence.snapshot.closure_digest == hashlib.sha256(
            issued.canonical_bytes,
        ).hexdigest()
        assert request.closure_persistence.snapshot.source_receipt_digest == (
            request.journal_receipt.receipt_digest
        )
    finally:
        _close(candidate)


def test_schema2_lineage_rejects_persisted_inner_closure_substitution(tmp_path):
    candidate, request, issued = _input(tmp_path, issuer_envelope=True)
    try:
        inner = encode_dag_fixed_test_physical_closure_bytes(issued.closure)
        snapshot = FixedTestClosureSnapshot(
            request.closure_persistence.snapshot.command_id,
            request.closure_persistence.snapshot.source_receipt_digest,
            inner,
            hashlib.sha256(inner).hexdigest(),
            len(inner),
        )
        persistence = replace(request.closure_persistence, snapshot=snapshot)
        tampered = replace(request, closure_persistence=persistence)
        with pytest.raises(FixedTestSettlementLineageError,
                           match="lineage_closure_persistence_conflict"):
            observe_fixed_test_settlement_lineage(tampered, _Authority(tampered, issued))
    finally:
        _close(candidate)


@pytest.mark.parametrize("method", [
    "issue_physical_stop_lineage", "issue_provider_zero_lineage",
    "assert_owns_physical_stop_lineage", "assert_owns_provider_zero_lineage",
])
def test_recorder_rechecks_source_revocation_and_exceptions(tmp_path, monkeypatch, method):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    recorder = FixedTestSettlementLineageRecorder()
    try:
        original = recorder.record(request, authority)

        def revoked(**_kwargs):
            raise RuntimeError("source_revoked")

        monkeypatch.setattr(authority, method, revoked)
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_authority_conflict"):
            recorder.record(request, authority)
        assert original.settlement_authorized is False
        assert original.occupancy_retained is True
    finally:
        _close(candidate)


def test_recorder_rejects_owner_scope_drift_before_cached_return(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    recorder = FixedTestSettlementLineageRecorder()
    try:
        recorder.record(request, authority)
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_scope_conflict"):
            recorder.record(replace(request, owner_id="other-owner"), authority)
    finally:
        _close(candidate)


@pytest.mark.parametrize("field", ["args_hash", "execution_result_digest"])
def test_full_result_must_contain_the_same_proof_as_the_closure_input(tmp_path, field):
    candidate, request, issued = _input(tmp_path)
    try:
        result = replace(request.terminal_result)
        object.__setattr__(result, "terminal_proof",
                           replace(request.terminal_proof, **{field: "e" * 64}))
        request = replace(request, terminal_result=result)
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_result_conflict"):
            observe_fixed_test_settlement_lineage(request, _Authority(request, issued))
    finally:
        _close(candidate)


def test_forged_input_missing_owner_fails_with_domain_error(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    try:
        object.__delattr__(request, "owner_id")
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_input_invalid"):
            observe_fixed_test_settlement_lineage(request, authority)
    finally:
        _close(candidate)


def test_recorder_does_not_return_a_mutated_cached_observation(tmp_path):
    candidate, request, issued = _input(tmp_path)
    authority = _Authority(request, issued)
    recorder = FixedTestSettlementLineageRecorder()
    try:
        original = recorder.record(request, authority)
        object.__setattr__(original, "command_id", "other-command")
        with pytest.raises(FixedTestSettlementLineageError, match="lineage_observation_invalid"):
            recorder.record(request, authority)
    finally:
        _close(candidate)
