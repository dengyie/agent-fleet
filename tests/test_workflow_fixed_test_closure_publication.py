"""Default-off, authority-bound physical-closure publication tests."""
from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract_types import ArtifactReference, CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureError,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_physical_closure_bytes,
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from hub.platform.artifacts import ArtifactStore
from tools.platform.workflow_fixed_test_closure import (
    RetainedClosurePublication,
    TerminalClosurePublisher,
)


OWNER = "owner@example.test"
WORKSPACE = "workspace"


def closure_bytes() -> bytes:
    token = "a" * 64
    proof = DagFixedTestTerminalProof(
        1, remote_test_command_id(token), "b" * 64, "c" * 64, "d" * 64,
        token, "node-a", "boot-a", "e" * 64, "f" * 64, "1" * 64,
        "completed", (ArtifactReference("result", "2" * 64, 12),),
        CatalogRef("dag-fixed-test-no-provider", 1), 0, 0,
    )
    closure = DagFixedTestPhysicalClosure.from_terminal_proof(
        proof, DagFixedTestPhysicalClosureFacts(
            "linux-sandbox-a", "3" * 64, "4" * 64, "5" * 64, "6" * 64,
        )
    )
    return encode_dag_fixed_test_physical_closure_bytes(closure)


class Transaction:
    def __init__(self) -> None:
        self.active = True

    def assert_active(self) -> None:
        if not self.active:
            raise RuntimeError("transaction_inactive")


class Authority:
    def __init__(self, expected: bytes) -> None:
        self.expected = expected
        self.calls = 0

    def assert_owns_closure(self, *, owner_id: str, workspace_id: str,
                            closure_bytes: bytes) -> None:
        self.calls += 1
        if (owner_id, workspace_id, closure_bytes) != (OWNER, WORKSPACE, self.expected):
            raise RuntimeError("closure_authority_conflict")


def request(tmp_path: Path, raw: bytes | None = None, *, authority: object | None = None,
            transaction: object | None = None) -> RetainedClosurePublication:
    raw = closure_bytes() if raw is None else raw
    return RetainedClosurePublication(
        OWNER, WORKSPACE, raw,
        Authority(raw) if authority is None else authority,
        Transaction() if transaction is None else transaction,
        (tmp_path / "staging").resolve(),
    )


def test_disabled_publisher_retains_unknown_without_store_io(tmp_path: Path) -> None:
    class Store:
        def put_stream(self, *_args, **_kwargs):
            pytest.fail("disabled publisher performed artifact I/O")

    value = request(tmp_path)
    outcome = TerminalClosurePublisher(Store()).publish(value)
    assert outcome.state == "unknown"
    assert outcome.occupancy_retained is True
    assert outcome.error_code == "closure_publication_disabled"
    assert outcome.artifact is None
    assert not hasattr(outcome, "terminal_proof")


def test_enabled_publisher_returns_exact_scoped_reference_and_bytes(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts")
    value = request(tmp_path)
    outcome = TerminalClosurePublisher(store, enabled=True).publish(value)
    assert outcome.state == "published"
    assert outcome.occupancy_retained is True
    assert outcome.artifact is not None
    reference = outcome.artifact
    assert reference.artifact_id.startswith("dag-fixed-test-closure-")
    assert reference.sha256 == hashlib.sha256(value.closure_bytes).hexdigest()
    assert reference.size == len(value.closure_bytes)
    assert store.read(OWNER, WORKSPACE, reference.artifact_id) == value.closure_bytes
    manifest = store.get(OWNER, WORKSPACE, reference.artifact_id)
    assert manifest is not None
    assert manifest["sha256"] == reference.sha256 and manifest["size"] == reference.size


def test_same_bytes_are_idempotent_and_different_bytes_conflict(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts")
    publisher = TerminalClosurePublisher(store, enabled=True)
    first = publisher.publish(request(tmp_path))
    second = publisher.publish(request(tmp_path))
    assert first == second
    changed = request(tmp_path)
    object.__setattr__(changed, "closure_bytes", changed.closure_bytes[:-1] + b"0")
    outcome = publisher.publish(changed)
    assert outcome.state == "unknown"
    assert outcome.error_code == "closure_publication_invalid"


def test_authority_and_transaction_are_required_before_store_io(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts")
    publisher = TerminalClosurePublisher(store, enabled=True)
    for kwargs, code in (
        ({"authority": object()}, "closure_publication_authority_unavailable"),
        ({"transaction": object()}, "closure_publication_transaction_unavailable"),
    ):
        outcome = publisher.publish(request(tmp_path, **kwargs))
        assert outcome.state == "unknown" and outcome.error_code == code
    assert not (tmp_path / "artifacts").exists() or not list((tmp_path / "artifacts").glob("*"))


def test_publication_failure_retains_unknown_occupancy(tmp_path: Path) -> None:
    class FailingStore:
        def put_stream(self, *_args, **_kwargs):
            raise OSError("disk full")

        def read(self, *_args, **_kwargs):
            pytest.fail("read must not follow failed publication")

    value = request(tmp_path)
    outcome = TerminalClosurePublisher(FailingStore(), enabled=True).publish(value)
    assert outcome.state == "unknown"
    assert outcome.occupancy_retained is True
    assert outcome.artifact is None
    assert outcome.closure_digest == value.closure_digest


@pytest.mark.parametrize("field", ["closure_bytes", "owner_id", "workspace_id"])
def test_authority_mismatch_returns_unknown(tmp_path: Path, field: str) -> None:
    raw = closure_bytes()
    authority = Authority(raw)
    value = request(tmp_path, raw, authority=authority)
    object.__setattr__(value, field, b"bad" if field == "closure_bytes" else "different")
    outcome = TerminalClosurePublisher(ArtifactStore(tmp_path / "artifacts"), enabled=True).publish(value)
    assert outcome.state == "unknown"
    assert outcome.artifact is None


class IssuingAuthority(Authority):
    """Local ownership fixture, not Linux physical closure evidence."""

    def __init__(self, proof: DagFixedTestTerminalProof) -> None:
        super().__init__(b"")
        self.proof = proof
        self.facts = DagFixedTestPhysicalClosureFacts(
            "linux-sandbox-a", "3" * 64, "4" * 64, "5" * 64, "6" * 64,
        )
        self.issuer_provenance = DagFixedTestClosureIssuerProvenance(
            "retained-node-controller", "controller-a", "7" * 64, "8" * 64,
        )
        self.revoked = False

    def issue_closure_facts(self, *, proof):
        self.assert_owns_closure_facts(proof=proof, facts=self.facts)
        return self.facts

    def assert_owns_closure_facts(self, *, proof, facts):
        if self.revoked or proof != self.proof or facts is not self.facts:
            raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_authority")


def issued_request(tmp_path: Path) -> RetainedClosurePublication:
    from fleet_core.workflow.dag_fixed_test_closure_codec import parse_dag_fixed_test_physical_closure_bytes

    base = parse_dag_fixed_test_physical_closure_bytes(closure_bytes())
    proof = DagFixedTestTerminalProof(
        1, base.command_id, base.command_digest, base.args_hash,
        base.context_digest, base.dispatch_token, base.node_id, base.node_boot_id,
        base.physical_resource_key, base.qualification_digest,
        base.execution_result_digest, base.terminal_reason,
        (ArtifactReference("result", "2" * 64, 12),),
        base.provider_architecture_revision, 0, 0,
    )
    authority = IssuingAuthority(proof)
    closure = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof, authority)
    authority.expected = closure.canonical_bytes
    return RetainedClosurePublication(
        OWNER, WORKSPACE, closure.canonical_bytes, authority, Transaction(),
        (tmp_path / "staging").resolve(), issued_closure=closure, terminal_proof=proof,
    )


def test_schema2_publishes_exact_retained_issuance_and_keeps_legacy_compatible(tmp_path):
    value = issued_request(tmp_path)
    store = ArtifactStore(tmp_path / "artifacts")
    publisher = TerminalClosurePublisher(store, enabled=True)
    outcome = publisher.publish(value)
    assert outcome.state == "published", outcome.error_code
    assert store.read(OWNER, WORKSPACE, outcome.artifact.artifact_id) == value.closure_bytes
    assert publisher.publish(value) == outcome
    assert outcome.occupancy_retained is True
    assert publisher.publish(request(tmp_path)).state == "published"


def test_schema2_reparsed_equal_facts_cannot_publish(tmp_path):
    value = issued_request(tmp_path)
    reparsed = parse_dag_fixed_test_authority_issued_closure_bytes(value.closure_bytes)
    assert reparsed == value.issued_closure
    assert reparsed.closure.controller_facts is not value.issued_closure.closure.controller_facts
    changed = replace(value, issued_closure=reparsed)
    outcome = TerminalClosurePublisher(object(), enabled=True).publish(changed)
    assert outcome.state == "unknown"
    assert outcome.error_code == "invalid_dag_fixed_test_closure_authority"


def test_schema2_requires_issuance_proof_and_original_authority(tmp_path):
    value = issued_request(tmp_path)
    publisher = TerminalClosurePublisher(object(), enabled=True)
    for field in ("issued_closure", "terminal_proof"):
        changed = replace(value)
        object.__setattr__(changed, field, None)
        outcome = publisher.publish(changed)
        assert outcome.state == "unknown"
        assert outcome.error_code == "closure_publication_issuance_invalid"
    outcome = publisher.publish(replace(value, authority=Authority(value.closure_bytes)))
    assert outcome.state == "unknown"
    assert outcome.error_code == "closure_publication_issuance_authority_unavailable"


@pytest.mark.parametrize("revoke", ["authority", "transaction", "proof", "issuer"])
def test_schema2_revocation_during_store_read_never_returns_published(tmp_path, revoke):
    value = issued_request(tmp_path)

    class RevokingStore(ArtifactStore):
        def read(self, *args, **kwargs):
            stored = super().read(*args, **kwargs)
            if revoke == "authority":
                value.authority.revoked = True
            elif revoke == "transaction":
                value.transaction.active = False
            elif revoke == "proof":
                object.__setattr__(value.terminal_proof, "execution_result_digest", "9" * 64)
            else:
                value.authority.issuer_provenance = replace(
                    value.authority.issuer_provenance, issuer_epoch="9" * 64,
                )
            return stored

    outcome = TerminalClosurePublisher(RevokingStore(tmp_path / "artifacts"), enabled=True).publish(value)
    assert outcome.state == "unknown"
    assert outcome.occupancy_retained is True and outcome.artifact is None


def test_schema1_cannot_smuggle_schema2_issuance_fields(tmp_path):
    issued = issued_request(tmp_path)
    legacy = request(tmp_path)
    object.__setattr__(legacy, "issued_closure", issued.issued_closure)
    object.__setattr__(legacy, "terminal_proof", issued.terminal_proof)
    outcome = TerminalClosurePublisher(object(), enabled=True).publish(legacy)
    assert outcome.state == "unknown"
    assert outcome.error_code == "closure_publication_issuance_invalid"
