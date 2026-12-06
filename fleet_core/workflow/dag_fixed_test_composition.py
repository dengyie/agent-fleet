"""Pure two-pass composition for the schema-2 DAG fixed-test result.

The result digest is intentionally calculated before a physical-closure
artifact exists.  A provisional closure proof is used only to ask a retained
controller for a schema-2 closure envelope; it is never exposed as a terminal
``DagFixedTestResult``.  After a caller has published that exact envelope, the
second pass accepts the real ``ArtifactReference`` and creates the terminal
proof/result.

This module performs no ArtifactStore I/O, provider calls, Linux inspection,
NodeJournal work, or settlement.  The publication outcome is an opaque value
from the caller's publication boundary and is checked before it can complete
the composition.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from fleet_core.remote_workflow_test import RemoteTestResult
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureError,
    RetainedFixedTestClosureAuthority,
    validate_authority_issued_closure_against_terminal_proof,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
    dag_fixed_test_result_payload_without_proof,
    encode_dag_fixed_test_result,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagFixedTestContractError,
    DagFixedTestTerminalProof,
    _artifact,
    _bounded_canonical,
    _digest,
)
from fleet_core.workflow.identity import canonical_digest
from fleet_core.workflow.validators import revision_payload

_PROVISIONAL_ARTIFACT_PREFIX = "provisional-dag-fixed-test-closure-"
_CLOSURE_ARTIFACT_PREFIX = "dag-fixed-test-closure-"


class DagFixedTestCompositionError(DagFixedTestContractError):
    """Malformed or mismatched two-pass composition input."""


def _invalid(code: str) -> None:
    raise DagFixedTestCompositionError(code)


def _validate_digest(value: object, code: str = "invalid_dag_fixed_test_composition_digest") -> str:
    try:
        return _digest(value)
    except DagFixedTestContractError as exc:
        raise DagFixedTestCompositionError(code) from exc


def _validate_request(value: object) -> DagFixedTestRequest:
    if type(value) is not DagFixedTestRequest:
        _invalid("invalid_dag_fixed_test_composition_request")
    try:
        value.__post_init__()
    except DagFixedTestCompositionError:
        raise
    except (DagFixedTestContractError, AttributeError, TypeError, ValueError, KeyError) as exc:
        raise DagFixedTestCompositionError("invalid_dag_fixed_test_composition_request") from exc
    return value


def _validate_result(value: object) -> RemoteTestResult:
    if type(value) is not RemoteTestResult:
        _invalid("invalid_dag_fixed_test_composition_nested_result")
    try:
        value.__post_init__()
        value.payload()
    except Exception as exc:  # The legacy nested DTO has no contract error type.
        if isinstance(exc, DagFixedTestCompositionError):
            raise
        raise DagFixedTestCompositionError("invalid_dag_fixed_test_composition_nested_result") from exc
    return value


def _provisional_reference(execution_result_digest: str) -> ArtifactReference:
    """Return a deterministic reference that cannot describe stored bytes."""
    return ArtifactReference(
        _PROVISIONAL_ARTIFACT_PREFIX + execution_result_digest,
        "0" * 64,
        0,
    )


def is_provisional_closure_reference(value: object) -> bool:
    """Recognize the in-memory evidence marker used by the first pass."""
    return (
        type(value) is ArtifactReference
        and value.artifact_id.startswith(_PROVISIONAL_ARTIFACT_PREFIX)
        and value.sha256 == "0" * 64
        and value.size == 0
    )


def _proof(facts: DagFixedTestResultFacts, closure_evidence: ArtifactReference) -> DagFixedTestTerminalProof:
    if type(closure_evidence) is not ArtifactReference:
        _invalid("invalid_dag_fixed_test_composition_closure_reference")
    try:
        _artifact(closure_evidence)
    except DagFixedTestContractError as exc:
        raise DagFixedTestCompositionError("invalid_dag_fixed_test_composition_closure_reference") from exc
    return DagFixedTestTerminalProof(
        1,
        facts.command_id,
        facts.command_digest,
        facts.args_hash,
        facts.context_digest,
        facts.dispatch_token,
        facts.node_id,
        facts.node_boot_id,
        facts.physical_resource_key,
        facts.qualification_digest,
        facts.execution_result_digest,
        "completed",
        (closure_evidence,),
        facts.architecture_revision,
        0,
        0,
    )


@dataclass(frozen=True, slots=True)
class DagFixedTestResultFacts:
    """Proof-free result facts frozen by the first composition pass.

    ``request`` supplies the command/context/node identity.  ``command_digest``
    and ``args_hash`` are retained because they are needed by the physical
    closure envelope and terminal proof but deliberately do not participate in
    the existing result payload digest.  ``source_revision_digest`` is
    explicit so a caller cannot silently change the source identity between
    the two passes.
    """

    request: DagFixedTestRequest
    command_digest: str
    args_hash: str
    test_result: RemoteTestResult
    source_revision_digest: str

    def __post_init__(self) -> None:
        request = _validate_request(self.request)
        _validate_digest(self.command_digest)
        _validate_digest(self.args_hash)
        result = _validate_result(self.test_result)
        source_digest = _validate_digest(self.source_revision_digest)
        expected_source_digest = canonical_digest(revision_payload(request.source_revision))
        if source_digest != expected_source_digest:
            _invalid("dag_fixed_test_composition_source_conflict")
        if result.executor_id != "remote-test-" + hashlib.sha256(request.node_id.encode()).hexdigest():
            _invalid("dag_fixed_test_composition_executor_conflict")
        # Constructing an internal result with the deterministic provisional
        # evidence reuses every existing nested-report and identity validator.
        # The object is discarded; it never crosses the first-pass API.
        digest = self.execution_result_digest
        _proof(self, _provisional_reference(digest))

    @classmethod
    def from_request(
        cls,
        request: DagFixedTestRequest,
        test_result: RemoteTestResult,
        *,
        command_digest: str,
        args_hash: str,
    ) -> DagFixedTestResultFacts:
        request = _validate_request(request)
        source_digest = canonical_digest(revision_payload(request.source_revision))
        return cls(request, command_digest, args_hash, test_result, source_digest)

    @property
    def command_id(self) -> str:
        return self.request.command_id

    @property
    def context_digest(self) -> str:
        return self.request.context_digest

    @property
    def workflow_id(self) -> str:
        return self.request.workflow_id

    @property
    def step_key(self) -> str:
        return self.request.step_key

    @property
    def generation(self) -> int:
        return self.request.generation

    @property
    def dispatch_token(self) -> str:
        return self.request.dispatch_token

    @property
    def binding_digest(self) -> str:
        return self.request.binding_digest

    @property
    def node_id(self) -> str:
        return self.request.node_id

    @property
    def node_boot_id(self) -> str:
        return self.request.node_boot_id

    @property
    def physical_resource_key(self) -> str:
        return self.request.physical_resource_key

    @property
    def qualification_digest(self) -> str:
        return self.request.qualification_digest

    @property
    def producer_pins_digest(self) -> str:
        return self.request.producer_pins_digest

    @property
    def subject_digest(self) -> str:
        return self.request.subject_digest

    @property
    def architecture_revision(self):
        return self.request.architecture_revision

    @property
    def result_payload_without_proof(self) -> dict[str, object]:
        _validate_request(self.request)
        _validate_result(self.test_result)
        return dag_fixed_test_result_payload_without_proof(
            command_id=self.command_id,
            context_digest=self.context_digest,
            workflow_id=self.workflow_id,
            step_key=self.step_key,
            generation=self.generation,
            dispatch_token=self.dispatch_token,
            binding_digest=self.binding_digest,
            node_id=self.node_id,
            node_boot_id=self.node_boot_id,
            physical_resource_key=self.physical_resource_key,
            qualification_digest=self.qualification_digest,
            producer_pins_digest=self.producer_pins_digest,
            source_revision_digest=self.source_revision_digest,
            subject_digest=self.subject_digest,
            architecture_revision=self.architecture_revision,
            test_result=self.test_result,
        )

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.result_payload_without_proof)

    @property
    def execution_result_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


def _result_from_facts(
    facts: DagFixedTestResultFacts,
    proof: DagFixedTestTerminalProof,
) -> DagFixedTestResult:
    return DagFixedTestResult(
        facts.command_id,
        facts.context_digest,
        facts.workflow_id,
        facts.step_key,
        facts.generation,
        facts.dispatch_token,
        facts.binding_digest,
        facts.node_id,
        facts.node_boot_id,
        facts.physical_resource_key,
        facts.qualification_digest,
        facts.producer_pins_digest,
        facts.source_revision_digest,
        facts.subject_digest,
        facts.architecture_revision,
        facts.test_result,
        proof,
    )


def _check_closure_binding(
    provisional: DagFixedTestProvisionalClosure,
) -> None:
    try:
        validate_authority_issued_closure_against_terminal_proof(
            provisional.issued_closure,
            provisional.provisional_proof,
        )
    except (DagFixedTestClosureError, AttributeError, TypeError, ValueError) as exc:
        raise DagFixedTestCompositionError("dag_fixed_test_composition_closure_conflict") from exc
    closure = provisional.issued_closure.closure
    facts = provisional.facts
    if (
        closure.command_digest,
        closure.args_hash,
        closure.command_id,
        closure.context_digest,
        closure.dispatch_token,
        closure.node_id,
        closure.node_boot_id,
        closure.physical_resource_key,
        closure.qualification_digest,
        closure.execution_result_digest,
        closure.provider_architecture_revision,
    ) != (
        facts.command_digest,
        facts.args_hash,
        facts.command_id,
        facts.context_digest,
        facts.dispatch_token,
        facts.node_id,
        facts.node_boot_id,
        facts.physical_resource_key,
        facts.qualification_digest,
        facts.execution_result_digest,
        facts.architecture_revision,
    ):
        _invalid("dag_fixed_test_composition_identity_conflict")


@dataclass(frozen=True, slots=True)
class DagFixedTestProvisionalClosure:
    """First-pass closure envelope; it has no terminal-result authority."""

    facts: DagFixedTestResultFacts
    provisional_proof: DagFixedTestTerminalProof
    issued_closure: DagFixedTestAuthorityIssuedClosure

    def __post_init__(self) -> None:
        if type(self.facts) is not DagFixedTestResultFacts:
            _invalid("invalid_dag_fixed_test_composition_facts")
        self.facts.__post_init__()
        if type(self.provisional_proof) is not DagFixedTestTerminalProof:
            _invalid("invalid_dag_fixed_test_composition_provisional_proof")
        if type(self.issued_closure) is not DagFixedTestAuthorityIssuedClosure:
            _invalid("invalid_dag_fixed_test_composition_closure")
        if self.provisional_proof.closure_evidence != (self.provisional_reference,):
            _invalid("dag_fixed_test_composition_provisional_reference_conflict")
        _check_closure_binding(self)

    @property
    def provisional_reference(self) -> ArtifactReference:
        return _provisional_reference(self.facts.execution_result_digest)

    @property
    def execution_result_digest(self) -> str:
        return self.facts.execution_result_digest

    @property
    def closure_digest(self) -> str:
        return self.issued_closure.closure_digest

    @classmethod
    def from_retained_authority(
        cls,
        facts: DagFixedTestResultFacts,
        authority: RetainedFixedTestClosureAuthority,
    ) -> DagFixedTestProvisionalClosure:
        if type(facts) is not DagFixedTestResultFacts:
            _invalid("invalid_dag_fixed_test_composition_facts")
        facts.__post_init__()
        provisional = _provisional_reference(facts.execution_result_digest)
        proof = _proof(facts, provisional)
        try:
            closure = DagFixedTestAuthorityIssuedClosure.from_retained_authority(proof, authority)
        except DagFixedTestClosureError as exc:
            raise DagFixedTestCompositionError("invalid_dag_fixed_test_composition_authority") from exc
        return cls(facts, proof, closure)


def _published_artifact(publication: object, provisional: DagFixedTestProvisionalClosure) -> ArtifactReference:
    state = getattr(publication, "state", None)
    if state == "unknown":
        _invalid("dag_fixed_test_composition_publication_unknown")
    if state != "published":
        _invalid("dag_fixed_test_composition_publication_invalid")
    if getattr(publication, "occupancy_retained", None) is not True:
        _invalid("dag_fixed_test_composition_occupancy_not_retained")
    artifact = getattr(publication, "artifact", None)
    if type(artifact) is not ArtifactReference:
        _invalid("dag_fixed_test_composition_artifact_unavailable")
    if is_provisional_closure_reference(artifact):
        _invalid("dag_fixed_test_composition_provisional_reference")
    try:
        _artifact(artifact)
    except DagFixedTestContractError as exc:
        raise DagFixedTestCompositionError("invalid_dag_fixed_test_composition_artifact") from exc
    closure_digest = getattr(publication, "closure_digest", None)
    if type(closure_digest) is not str or closure_digest != provisional.closure_digest:
        _invalid("dag_fixed_test_composition_closure_digest_conflict")
    if (
        artifact.artifact_id != _CLOSURE_ARTIFACT_PREFIX + closure_digest
        or artifact.sha256 != closure_digest
        or artifact.size != len(provisional.issued_closure.canonical_bytes)
    ):
        _invalid("dag_fixed_test_composition_artifact_conflict")
    if artifact.artifact_id.startswith(_PROVISIONAL_ARTIFACT_PREFIX):
        _invalid("dag_fixed_test_composition_provisional_reference")
    return artifact


def compose_dag_fixed_test_result(
    provisional: DagFixedTestProvisionalClosure,
    publication: object,
) -> DagFixedTestResult:
    """Complete the second pass from one successful exact publication.

    The function is intentionally stateless.  Callers requiring exactly-once
    publication consumption should use :class:`DagFixedTestTwoPassComposer`.
    """
    if type(provisional) is not DagFixedTestProvisionalClosure:
        _invalid("invalid_dag_fixed_test_composition_provisional_closure")
    provisional.__post_init__()
    artifact = _published_artifact(publication, provisional)
    proof = _proof(provisional.facts, artifact)
    if proof.execution_result_digest != provisional.execution_result_digest:
        _invalid("dag_fixed_test_composition_result_digest_conflict")
    result = _result_from_facts(provisional.facts, proof)
    try:
        encode_dag_fixed_test_result(result, request=provisional.facts.request)
    except DagFixedTestContractError as exc:
        raise DagFixedTestCompositionError("dag_fixed_test_composition_result_invalid") from exc
    return result


class DagFixedTestTwoPassComposer:
    """Stateless-contract wrapper with one-shot publication consumption."""

    def __init__(self, provisional: DagFixedTestProvisionalClosure) -> None:
        if type(provisional) is not DagFixedTestProvisionalClosure:
            _invalid("invalid_dag_fixed_test_composition_provisional_closure")
        provisional.__post_init__()
        self.provisional = provisional
        self._publication_consumed = False

    def compose(self, publication: object) -> DagFixedTestResult:
        if self._publication_consumed:
            _invalid("dag_fixed_test_composition_publication_duplicate")
        self._publication_consumed = True
        return compose_dag_fixed_test_result(self.provisional, publication)


__all__ = [
    "DagFixedTestCompositionError",
    "DagFixedTestProvisionalClosure",
    "DagFixedTestResultFacts",
    "DagFixedTestTwoPassComposer",
    "compose_dag_fixed_test_result",
    "is_provisional_closure_reference",
]
