"""Canonical, source-bound execution witnesses for fixed-test settlement.

These values are durable claims only after the original NodeJournal handoff
and authenticated Node receipt bind their canonical bytes.  The producers below require the retained
controller and invocation-surface objects that own the facts; decoding or
constructing a structurally valid value never grants authority.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from fleet_core.capability import identifier
from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    RetainedFixedTestClosureAuthority,
    validate_authority_issued_closure,
    validate_authority_issued_closure_against_terminal_proof,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestResult
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from fleet_core.workflow.json import decode_snapshot


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_BYTES = 24 * 1024
_MAX_CLOSURE_BYTES = 16 * 1024
_NO_PROVIDER_ARCHITECTURE = CatalogRef("dag-fixed-test-no-provider", 1)


class DagFixedTestExecutionWitnessError(WorkflowValidationError):
    """Malformed witness or unavailable retained source authority."""


def _fail(code: str) -> None:
    raise DagFixedTestExecutionWitnessError(code)


def _reference(value: object, code: str) -> str:
    if type(value) is not str:
        _fail(code)
    try:
        return validate_reference(value)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise DagFixedTestExecutionWitnessError(code) from exc


def _identifier(value: object, code: str) -> str:
    if type(value) is not str:
        _fail(code)
    try:
        return identifier(value)
    except (TypeError, ValueError) as exc:
        raise DagFixedTestExecutionWitnessError(code) from exc


def _digest(value: object, code: str) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _fail(code)
    return value


def _canonical(payload: object, code: str) -> bytes:
    try:
        raw = canonical_json(payload)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise DagFixedTestExecutionWitnessError(code) from exc
    if not 1 <= len(raw) <= _MAX_BYTES:
        _fail(code)
    return raw


def _credential_digest(value: object) -> str:
    return _digest(value, "fixed_test_witness_credential_invalid")


@dataclass(frozen=True, slots=True)
class DagFixedTestWitnessIdentity:
    """The immutable receipt/proof identity shared by both authority facts."""

    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    dispatch_token: str
    execution_result_digest: str
    node_id: str
    node_boot_id: str
    # SHA256 of the original bearer, distinct from the Hub's salted fingerprint.
    credential_digest: str
    source_receipt_digest: str
    physical_resource_key: str
    qualification_digest: str
    closure_digest: str
    closure_size: int

    def __post_init__(self) -> None:
        _reference(self.command_id, "fixed_test_witness_identity_invalid")
        for value in (self.command_digest, self.args_hash, self.context_digest, self.dispatch_token,
                      self.execution_result_digest, self.physical_resource_key,
                      self.qualification_digest, self.closure_digest):
            _digest(value, "fixed_test_witness_identity_invalid")
        _identifier(self.node_id, "fixed_test_witness_identity_invalid")
        _identifier(self.node_boot_id, "fixed_test_witness_identity_invalid")
        _credential_digest(self.credential_digest)
        _digest(self.source_receipt_digest, "fixed_test_witness_identity_invalid")
        if (type(self.closure_size) is not int or type(self.closure_size) is bool
                or not 1 <= self.closure_size <= _MAX_CLOSURE_BYTES):
            _fail("fixed_test_witness_identity_invalid")

    def payload(self) -> dict[str, object]:
        self.__post_init__()
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


def identity_from_retained_result(
    *, proof: DagFixedTestTerminalProof,
    result: DagFixedTestResult,
    closure: DagFixedTestAuthorityIssuedClosure,
    controller_authority: RetainedFixedTestClosureAuthority,
    credential_digest: str,
    source_receipt_digest: str,
    authority_proof: DagFixedTestTerminalProof | None = None,
) -> DagFixedTestWitnessIdentity:
    """Bind the identity to the exact retained closure authority and result."""
    if type(proof) is not DagFixedTestTerminalProof or type(result) is not DagFixedTestResult:
        _fail("fixed_test_witness_source_invalid")
    return _identity_from_retained_outcome(proof=proof, result=result, closure=closure,
        controller_authority=controller_authority, credential_digest=credential_digest,
        source_receipt_digest=source_receipt_digest, authority_proof=authority_proof)


def identity_from_retained_stopped_result(*, proof, result, closure, controller_authority,
        credential_digest, source_receipt_digest, authority_proof=None):
    """Bind stopped output only after the concrete producer verified its stop."""
    from fleet_core.workflow.dag_fixed_test_stopped import DagFixedTestStoppedResult
    if type(proof) is not DagFixedTestTerminalProof or type(result) is not DagFixedTestStoppedResult:
        _fail("fixed_test_witness_source_invalid")
    return _identity_from_retained_outcome(proof=proof, result=result, closure=closure,
        controller_authority=controller_authority, credential_digest=credential_digest,
        source_receipt_digest=source_receipt_digest, authority_proof=authority_proof)


def _identity_from_retained_outcome(*, proof, result, closure, controller_authority,
        credential_digest, source_receipt_digest, authority_proof=None):
    if type(closure) is not DagFixedTestAuthorityIssuedClosure:
        _fail("fixed_test_witness_closure_unavailable")
    try:
        proof.__post_init__()
        result.__post_init__()
        validate_authority_issued_closure(
            closure, proof if authority_proof is None else authority_proof, controller_authority)
        validate_authority_issued_closure_against_terminal_proof(closure, proof)
        raw = closure.canonical_bytes
        parsed = parse_dag_fixed_test_authority_issued_closure_bytes(raw)
    except DagFixedTestExecutionWitnessError:
        raise
    except Exception as exc:  # noqa: BLE001 - source errors are bounded at this boundary
        raise DagFixedTestExecutionWitnessError("fixed_test_witness_source_unavailable") from exc
    if parsed != closure or parsed.canonical_bytes != raw:
        _fail("fixed_test_witness_closure_conflict")
    if (result.command_id, result.context_digest, result.dispatch_token,
            result.node_id, result.node_boot_id, result.physical_resource_key,
            result.qualification_digest, result.terminal_proof) != (
            proof.command_id, proof.context_digest, proof.dispatch_token,
            proof.node_id, proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest, proof):
        _fail("fixed_test_witness_result_conflict")
    envelope = closure.closure
    if (envelope.command_id, envelope.command_digest, envelope.context_digest,
            envelope.dispatch_token, envelope.node_id, envelope.node_boot_id,
            envelope.physical_resource_key, envelope.qualification_digest,
            envelope.execution_result_digest) != (
            proof.command_id, proof.command_digest, proof.context_digest,
            proof.dispatch_token, proof.node_id, proof.node_boot_id,
            proof.physical_resource_key, proof.qualification_digest,
            proof.execution_result_digest):
        _fail("fixed_test_witness_closure_conflict")
    return DagFixedTestWitnessIdentity(
        proof.command_id, proof.command_digest, proof.args_hash, proof.context_digest,
        proof.dispatch_token, proof.execution_result_digest, proof.node_id,
        proof.node_boot_id, _credential_digest(credential_digest),
        _digest(source_receipt_digest, "fixed_test_witness_identity_invalid"), proof.physical_resource_key, proof.qualification_digest,
        hashlib.sha256(raw).hexdigest(), len(raw),
    )


@dataclass(frozen=True, slots=True)
class DagFixedTestPhysicalStopWitness:
    """Physical-stop evidence copied only from an authority-issued envelope."""

    schema_version: Literal[1]
    witness_type: Literal["dag-fixed-test-physical-stop-witness"]
    identity: DagFixedTestWitnessIdentity
    controller_scope_id: str
    controller_facts_digest: str
    controller_issuer_id: str
    controller_issuer_epoch: str
    controller_issuer_digest: str

    def __post_init__(self) -> None:
        if (type(self.schema_version) is not int or self.schema_version != 1
                or type(self.witness_type) is not str
                or self.witness_type != "dag-fixed-test-physical-stop-witness"):
            _fail("fixed_test_physical_witness_invalid")
        if type(self.identity) is not DagFixedTestWitnessIdentity:
            _fail("fixed_test_physical_witness_invalid")
        self.identity.__post_init__()
        _reference(self.controller_scope_id, "fixed_test_physical_witness_invalid")
        for value in (self.controller_facts_digest, self.controller_issuer_epoch,
                      self.controller_issuer_digest):
            _digest(value, "fixed_test_physical_witness_invalid")
        _identifier(self.controller_issuer_id, "fixed_test_physical_witness_invalid")
        _canonical(self.payload(), "fixed_test_physical_witness_invalid")

    def payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "witness_type": self.witness_type,
            "identity": self.identity.payload(),
            "controller_scope_id": self.controller_scope_id,
            "controller_facts_digest": self.controller_facts_digest,
            "controller_issuer_id": self.controller_issuer_id,
            "controller_issuer_epoch": self.controller_issuer_epoch,
            "controller_issuer_digest": self.controller_issuer_digest,
        }

    @property
    def canonical_bytes(self) -> bytes:
        self.__post_init__()
        return _canonical(self.payload(), "fixed_test_physical_witness_invalid")

    @property
    def witness_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


def issue_physical_stop_witness(
    *, identity: DagFixedTestWitnessIdentity,
    proof: DagFixedTestTerminalProof,
    closure: DagFixedTestAuthorityIssuedClosure,
    controller_authority: RetainedFixedTestClosureAuthority,
    authority_proof: DagFixedTestTerminalProof | None = None,
) -> DagFixedTestPhysicalStopWitness:
    """Issue a witness only while the original controller still owns closure facts."""
    if type(identity) is not DagFixedTestWitnessIdentity:
        _fail("fixed_test_witness_identity_invalid")
    try:
        validate_authority_issued_closure(
            closure, proof if authority_proof is None else authority_proof, controller_authority)
        validate_authority_issued_closure_against_terminal_proof(closure, proof)
    except Exception as exc:  # noqa: BLE001 - retained authority is a hard boundary
        raise DagFixedTestExecutionWitnessError("fixed_test_physical_authority_unavailable") from exc
    facts = closure.closure.controller_facts
    witness = DagFixedTestPhysicalStopWitness(
        1, "dag-fixed-test-physical-stop-witness", identity,
        facts.controller_scope_id, facts.digest,
        closure.issuer_provenance.issuer_id,
        closure.issuer_provenance.issuer_epoch,
        closure.issuer_provenance.issuer_digest,
    )
    _validate_identity_matches(identity, proof, closure)
    return witness


@dataclass(frozen=True, slots=True)
class NoProviderInvocationSnapshot:
    """Bounded result from the retained invocation surface, never a caller count."""

    scope_digest: str
    architecture_id: Literal["dag-fixed-test-no-provider"]
    architecture_revision: Literal[1]
    invocation_attempts: Literal[0]
    in_flight_invocations: Literal[0]
    boundary_closed: Literal[True]

    def __post_init__(self) -> None:
        _digest(self.scope_digest, "fixed_test_usage_snapshot_invalid")
        if (self.architecture_id != _NO_PROVIDER_ARCHITECTURE.id
                or type(self.architecture_id) is not str
                or type(self.architecture_revision) is not int
                or self.architecture_revision != _NO_PROVIDER_ARCHITECTURE.revision
                or type(self.invocation_attempts) is not int or self.invocation_attempts != 0
                or type(self.in_flight_invocations) is not int or self.in_flight_invocations != 0
                or self.boundary_closed is not True):
            _fail("fixed_test_usage_snapshot_invalid")
        _canonical(self.payload(), "fixed_test_usage_snapshot_invalid")

    def payload(self) -> dict[str, object]:
        return {
            "scope_digest": self.scope_digest,
            "architecture_id": self.architecture_id,
            "architecture_revision": self.architecture_revision,
            "invocation_attempts": self.invocation_attempts,
            "in_flight_invocations": self.in_flight_invocations,
            "boundary_closed": self.boundary_closed,
        }


@dataclass(frozen=True, slots=True)
class DagFixedTestProviderZeroWitness:
    """Zero-use authority issued by a sealed, retained invocation boundary."""

    schema_version: Literal[1]
    witness_type: Literal["dag-fixed-test-provider-zero-witness"]
    identity: DagFixedTestWitnessIdentity
    usage_authority_id: Literal["dag-fixed-test-no-provider"]
    usage_authority_revision: Literal[1]
    usage_scope_digest: str
    usage_snapshot_digest: str
    provider_tokens: Literal[0]
    provider_requests: Literal[0]

    def __post_init__(self) -> None:
        if (type(self.schema_version) is not int or self.schema_version != 1
                or type(self.witness_type) is not str
                or self.witness_type != "dag-fixed-test-provider-zero-witness"
                or type(self.identity) is not DagFixedTestWitnessIdentity):
            _fail("fixed_test_zero_witness_invalid")
        self.identity.__post_init__()
        if (self.usage_authority_id != _NO_PROVIDER_ARCHITECTURE.id
                or type(self.usage_authority_id) is not str
                or type(self.usage_authority_revision) is not int
                or self.usage_authority_revision != _NO_PROVIDER_ARCHITECTURE.revision):
            _fail("fixed_test_zero_witness_invalid")
        _digest(self.usage_scope_digest, "fixed_test_zero_witness_invalid")
        _digest(self.usage_snapshot_digest, "fixed_test_zero_witness_invalid")
        snapshot = NoProviderInvocationSnapshot(
            usage_scope_digest(self.identity), "dag-fixed-test-no-provider", 1, 0, 0, True,
        )
        if (self.usage_scope_digest != snapshot.scope_digest
                or self.usage_snapshot_digest != hashlib.sha256(canonical_json(snapshot.payload())).hexdigest()):
            _fail("fixed_test_zero_witness_scope_conflict")
        if (type(self.provider_tokens) is not int or self.provider_tokens != 0
                or type(self.provider_requests) is not int or self.provider_requests != 0):
            _fail("fixed_test_zero_witness_invalid")
        _canonical(self.payload(), "fixed_test_zero_witness_invalid")

    def payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "witness_type": self.witness_type,
            "identity": self.identity.payload(),
            "usage_authority_id": self.usage_authority_id,
            "usage_authority_revision": self.usage_authority_revision,
            "usage_scope_digest": self.usage_scope_digest,
            "usage_snapshot_digest": self.usage_snapshot_digest,
            "provider_tokens": 0,
            "provider_requests": 0,
        }

    @property
    def canonical_bytes(self) -> bytes:
        self.__post_init__()
        return _canonical(self.payload(), "fixed_test_zero_witness_invalid")

    @property
    def witness_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


class NoProviderInvocationLifecycle:
    """Reject the former post-result counter API.

    A counter made from a completed result cannot attest to that execution.
    The concrete Node producer owns the only retained execution boundary.
    """

    def __init__(self, **_kwargs: object) -> None:
        _fail("fixed_test_usage_preexecution_authority_required")


class NoProviderUsageAuthority(NoProviderInvocationLifecycle):
    """Compatibility rejection for the former arbitrary-surface issuer."""


@dataclass(frozen=True, slots=True)
class DagFixedTestExecutionScope:
    """Immutable identity known before the original recipe starts."""

    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    dispatch_token: str
    node_id: str
    node_boot_id: str
    # SHA256 of the original bearer, distinct from the Hub's salted fingerprint.
    credential_digest: str
    source_receipt_digest: str
    physical_resource_key: str
    qualification_digest: str

    def __post_init__(self) -> None:
        _reference(self.command_id, "fixed_test_usage_scope_invalid")
        _identifier(self.node_id, "fixed_test_usage_scope_invalid")
        _identifier(self.node_boot_id, "fixed_test_usage_scope_invalid")
        for name in self.__dataclass_fields__:
            if name not in {"command_id", "node_id", "node_boot_id"}:
                _digest(getattr(self, name), "fixed_test_usage_scope_invalid")

    def payload(self) -> dict[str, object]:
        self.__post_init__()
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @property
    def scope_digest(self) -> str:
        return hashlib.sha256(canonical_json(self.payload())).hexdigest()

    def bind(self, identity: DagFixedTestWitnessIdentity) -> None:
        if type(identity) is not DagFixedTestWitnessIdentity:
            _fail("fixed_test_usage_scope_invalid")
        identity.__post_init__()
        if any(getattr(self, name) != getattr(identity, name)
               for name in self.__dataclass_fields__):
            _fail("fixed_test_usage_scope_conflict")


def usage_scope_digest(identity: DagFixedTestWitnessIdentity) -> str:
    """Compute a preexecution scope; parsing it never creates authority."""
    if type(identity) is not DagFixedTestWitnessIdentity:
        _fail("fixed_test_usage_scope_invalid")
    return DagFixedTestExecutionScope(**{
        name: getattr(identity, name)
        for name in DagFixedTestExecutionScope.__dataclass_fields__
    }).scope_digest


@dataclass(frozen=True, slots=True)
class DagFixedTestExecutionWitness:
    """Canonical source-issued facts bound to the authenticated Node receipt."""

    schema_version: Literal[1]
    witness_type: Literal["dag-fixed-test-execution-witness"]
    identity: DagFixedTestWitnessIdentity
    physical_stop: DagFixedTestPhysicalStopWitness
    provider_zero: DagFixedTestProviderZeroWitness

    def __post_init__(self) -> None:
        if (type(self.schema_version) is not int or self.schema_version != 1
                or type(self.witness_type) is not str
                or self.witness_type != "dag-fixed-test-execution-witness"
                or type(self.identity) is not DagFixedTestWitnessIdentity
                or type(self.physical_stop) is not DagFixedTestPhysicalStopWitness
                or type(self.provider_zero) is not DagFixedTestProviderZeroWitness):
            _fail("fixed_test_execution_witness_invalid")
        self.identity.__post_init__()
        self.physical_stop.__post_init__()
        self.provider_zero.__post_init__()
        if (self.physical_stop.identity != self.identity
                or self.provider_zero.identity != self.identity):
            _fail("fixed_test_execution_witness_identity_conflict")
        _canonical(self.payload(), "fixed_test_execution_witness_invalid")

    def payload(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "witness_type": "dag-fixed-test-execution-witness",
            "identity": self.identity.payload(),
            "physical_stop": self.physical_stop.payload(),
            "provider_zero": self.provider_zero.payload(),
        }

    @property
    def canonical_bytes(self) -> bytes:
        self.__post_init__()
        return _canonical(self.payload(), "fixed_test_execution_witness_invalid")

    @property
    def witness_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


def _validate_identity_matches(
    identity: DagFixedTestWitnessIdentity,
    proof: DagFixedTestTerminalProof,
    closure: DagFixedTestAuthorityIssuedClosure,
) -> None:
    if type(proof) is not DagFixedTestTerminalProof or type(closure) is not DagFixedTestAuthorityIssuedClosure:
        _fail("fixed_test_witness_source_invalid")
    identity.__post_init__()
    validate_authority_issued_closure_against_terminal_proof(closure, proof)
    if (identity.command_id, identity.command_digest, identity.args_hash, identity.context_digest,
            identity.dispatch_token, identity.execution_result_digest, identity.node_id,
            identity.node_boot_id, identity.physical_resource_key,
            identity.qualification_digest, identity.closure_digest, identity.closure_size) != (
            proof.command_id, proof.command_digest, proof.args_hash, proof.context_digest,
            proof.dispatch_token, proof.execution_result_digest, proof.node_id,
            proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest, closure.closure_digest, len(closure.canonical_bytes)):
        _fail("fixed_test_witness_identity_conflict")


def parse_dag_fixed_test_execution_witness(raw: bytes) -> DagFixedTestExecutionWitness:
    """Parse canonical witness bytes; parsing never creates source authority."""
    if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_BYTES:
        _fail("fixed_test_execution_witness_invalid")
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_BYTES)
        if type(value) is not dict or set(value) != {
                "schema_version", "witness_type", "identity", "physical_stop", "provider_zero"}:
            _fail("fixed_test_execution_witness_invalid")
        identity = _identity_from(value["identity"])
        physical = _physical_from(value["physical_stop"], identity)
        zero = _zero_from(value["provider_zero"], identity)
        result = DagFixedTestExecutionWitness(
            value["schema_version"], value["witness_type"], identity, physical, zero,
        )
        if result.canonical_bytes != raw:
            _fail("fixed_test_execution_witness_noncanonical")
        return result
    except DagFixedTestExecutionWitnessError:
        raise
    except Exception as exc:  # noqa: BLE001 - parser returns bounded errors
        raise DagFixedTestExecutionWitnessError(
            "fixed_test_execution_witness_invalid"
        ) from exc


def _identity_from(value: object) -> DagFixedTestWitnessIdentity:
    expected = frozenset(DagFixedTestWitnessIdentity.__dataclass_fields__)
    if type(value) is not dict or set(value) != expected:
        _fail("fixed_test_witness_identity_invalid")
    return DagFixedTestWitnessIdentity(**value)


def _physical_from(value: object, identity: DagFixedTestWitnessIdentity) -> DagFixedTestPhysicalStopWitness:
    expected = frozenset({
        "schema_version", "witness_type", "identity", "controller_scope_id",
        "controller_facts_digest", "controller_issuer_id", "controller_issuer_epoch",
        "controller_issuer_digest",
    })
    if type(value) is not dict or set(value) != expected:
        _fail("fixed_test_physical_witness_invalid")
    if value["identity"] != identity.payload():
        _fail("fixed_test_physical_witness_invalid")
    payload = {key: child for key, child in value.items() if key != "identity"}
    return DagFixedTestPhysicalStopWitness(identity=identity, **payload)


def _zero_from(value: object, identity: DagFixedTestWitnessIdentity) -> DagFixedTestProviderZeroWitness:
    expected = frozenset({
        "schema_version", "witness_type", "identity", "usage_authority_id",
        "usage_authority_revision", "usage_scope_digest", "usage_snapshot_digest",
        "provider_tokens", "provider_requests",
    })
    if type(value) is not dict or set(value) != expected:
        _fail("fixed_test_zero_witness_invalid")
    if value["identity"] != identity.payload():
        _fail("fixed_test_zero_witness_invalid")
    payload = {key: child for key, child in value.items() if key != "identity"}
    return DagFixedTestProviderZeroWitness(identity=identity, **payload)


__all__ = [
    "DagFixedTestExecutionWitness",
    "DagFixedTestExecutionWitnessError",
    "DagFixedTestPhysicalStopWitness",
    "DagFixedTestProviderZeroWitness",
    "DagFixedTestWitnessIdentity",
    "NoProviderInvocationSnapshot",
    "NoProviderInvocationLifecycle",
    "NoProviderUsageAuthority",
    "DagFixedTestExecutionScope",
    "identity_from_retained_result",
    "identity_from_retained_stopped_result",
    "issue_physical_stop_witness",
    "parse_dag_fixed_test_execution_witness",
    "usage_scope_digest",
]
