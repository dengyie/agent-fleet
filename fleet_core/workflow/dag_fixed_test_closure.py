"""Pure physical-resource closure contract for schema-2 fixed tests.

This module defines the value that a retained Node controller may later
produce after it has independently confirmed that its owned process/resource
domain is closed.  The value itself is only a bounded, immutable claim: it has
no process, descriptor, artifact-store, receipt, persistence, or settlement
authority.  A caller must still obtain it from the original controller and
bind it to an authenticated NodeJournal receipt before any Hub projector may
consume it.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from fleet_core.capability import CapabilityError, identifier
from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    RemoteTestError,
    remote_test_command_id,
)
from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_BYTES = 16 * 1024
_MAX_SAFE_INTEGER = 9007199254740991
_ARCHITECTURE = CatalogRef("dag-fixed-test-no-provider", 1)
_CLOSURE_TYPE = "dag_fixed_test_physical_resource_closure"
_TERMINAL_REASONS = frozenset({"completed", "cancelled", "timed_out"})
_ISSUER_TYPE = "retained-node-controller"


class DagFixedTestClosureError(WorkflowValidationError):
    """Malformed, noncanonical, or identity-conflicting closure evidence."""


def _invalid(code: str) -> None:
    raise DagFixedTestClosureError(code)


def _reference(value: object, code: str = "invalid_dag_fixed_test_closure_reference") -> str:
    if type(value) is not str:
        _invalid(code)
    try:
        return validate_reference(value)
    except WorkflowValidationError as exc:
        raise DagFixedTestClosureError(code) from exc


def _identifier(value: object, code: str = "invalid_dag_fixed_test_closure_identifier") -> str:
    if type(value) is not str:
        _invalid(code)
    try:
        return identifier(value)
    except (CapabilityError, TypeError, ValueError) as exc:
        raise DagFixedTestClosureError(code) from exc


def _digest(value: object, code: str = "invalid_dag_fixed_test_closure_digest") -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _invalid(code)
    return value


def _integer(value: object, *, minimum: int = 0, code: str = "invalid_dag_fixed_test_closure_integer") -> int:
    if type(value) is not int or not minimum <= value <= _MAX_SAFE_INTEGER:
        _invalid(code)
    return value


def _catalog(value: object) -> CatalogRef:
    if type(value) is not CatalogRef or value != _ARCHITECTURE:
        _invalid("invalid_dag_fixed_test_closure_architecture")
    return value


def _canonical(value: object) -> bytes:
    try:
        raw = canonical_json(value)
    except WorkflowValidationError as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_json") from exc
    if len(raw) > _MAX_BYTES:
        _invalid("dag_fixed_test_closure_too_large")
    return raw


@dataclass(frozen=True, slots=True)
class DagFixedTestClosureIssuerProvenance:
    """Versioned identity of the authority that issued physical closure facts.

    This is a serialized provenance description, not a controller handle.  It
    is only authoritative when it is returned by the exact retained authority
    passed to :meth:`DagFixedTestAuthorityIssuedClosure.from_retained_authority`
    and
    that authority validates the exact facts object by identity.
    """

    issuer_type: Literal["retained-node-controller"]
    issuer_id: str
    issuer_epoch: str
    issuer_digest: str

    def __post_init__(self) -> None:
        if self.issuer_type != _ISSUER_TYPE or type(self.issuer_type) is not str:
            _invalid("invalid_dag_fixed_test_closure_issuer_type")
        _identifier(self.issuer_id, "invalid_dag_fixed_test_closure_issuer_id")
        _digest(self.issuer_epoch, "invalid_dag_fixed_test_closure_issuer_epoch")
        _digest(self.issuer_digest, "invalid_dag_fixed_test_closure_issuer_digest")

    def payload(self) -> dict[str, object]:
        self.__post_init__()
        return {
            "issuer_type": _ISSUER_TYPE,
            "issuer_id": self.issuer_id,
            "issuer_epoch": self.issuer_epoch,
            "issuer_digest": self.issuer_digest,
        }


@runtime_checkable
class RetainedFixedTestClosureAuthority(Protocol):
    """Caller-owned retained controller authority for schema-2 closure.

    Implementations must return facts from the original controller after
    independently confirming closure.  ``assert_owns_closure_facts`` must
    compare the supplied ``facts`` by object identity with the facts issued by
    that same controller instance; serialized equality is insufficient.  The
    protocol deliberately has no default implementation and performs no
    process, descriptor, filesystem, or Linux qualification work itself.
    """

    @property
    def issuer_provenance(self) -> DagFixedTestClosureIssuerProvenance: ...

    def issue_closure_facts(
        self, *, proof: DagFixedTestTerminalProof,
    ) -> DagFixedTestPhysicalClosureFacts: ...

    def assert_owns_closure_facts(
        self, *, proof: DagFixedTestTerminalProof,
        facts: DagFixedTestPhysicalClosureFacts,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class DagFixedTestPhysicalClosureFacts:
    """Digest snapshot produced by the original retained controller.

    The field names deliberately mirror ``LinuxSandboxController``'s
    ``SandboxClosureEvidence``.  Construction here does not prove that the
    values came from that controller; the producer must retain and pass the
    original authority object, and the receipt consumer must authenticate the
    resulting envelope separately.
    """

    controller_scope_id: str
    cgroup_digest: str
    observation_digest: str
    process_digest: str
    resource_digest: str

    def __post_init__(self) -> None:
        _identifier(self.controller_scope_id)
        for value in (self.cgroup_digest, self.observation_digest,
                      self.process_digest, self.resource_digest):
            _digest(value, "invalid_dag_fixed_test_closure_controller_digest")
        _canonical(self.payload())

    def payload(self) -> dict[str, object]:
        _identifier(self.controller_scope_id)
        for value in (self.cgroup_digest, self.observation_digest,
                      self.process_digest, self.resource_digest):
            _digest(value, "invalid_dag_fixed_test_closure_controller_digest")
        return {
            "controller_scope_id": self.controller_scope_id,
            "cgroup_digest": self.cgroup_digest,
            "observation_digest": self.observation_digest,
            "process_digest": self.process_digest,
            "resource_digest": self.resource_digest,
        }

    @property
    def canonical_bytes(self) -> bytes:
        return _canonical(self.payload())

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


_FACTS_FIELDS = frozenset({
    "controller_scope_id", "cgroup_digest", "observation_digest",
    "process_digest", "resource_digest",
})


def _facts_from_payload(value: object) -> DagFixedTestPhysicalClosureFacts:
    if type(value) is not dict or set(value) != _FACTS_FIELDS:
        _invalid("invalid_dag_fixed_test_closure_controller_facts")
    try:
        return DagFixedTestPhysicalClosureFacts(**value)
    except DagFixedTestClosureError:
        raise
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_controller_facts") from exc


@dataclass(frozen=True, slots=True)
class DagFixedTestPhysicalClosure:
    """Versioned closure envelope bound to one schema-2 terminal proof."""

    schema_version: Literal[1]
    closure_type: Literal["dag_fixed_test_physical_resource_closure"]
    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    dispatch_token: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    recipe_id: Literal["coding-delivery-tests"]
    recipe_revision: Literal[1]
    execution_result_digest: str
    terminal_reason: Literal["completed", "cancelled", "timed_out"]
    controller_facts: DagFixedTestPhysicalClosureFacts
    provider_architecture_revision: CatalogRef
    provider_tokens: Literal[0]
    provider_requests: Literal[0]

    def __post_init__(self) -> None:
        self._validate()
        _canonical(self._payload())

    def _validate(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            _invalid("invalid_dag_fixed_test_closure_version")
        if type(self.closure_type) is not str or self.closure_type != _CLOSURE_TYPE:
            _invalid("invalid_dag_fixed_test_closure_type")
        _reference(self.command_id)
        for value in (self.command_digest, self.args_hash, self.context_digest,
                      self.dispatch_token, self.physical_resource_key,
                      self.qualification_digest, self.execution_result_digest):
            _digest(value)
        try:
            expected_command_id = remote_test_command_id(self.dispatch_token)
        except RemoteTestError as exc:
            raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_dispatch") from exc
        if self.command_id != expected_command_id:
            _invalid("dag_fixed_test_closure_command_conflict")
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        if self.recipe_id != REMOTE_TEST_RECIPE or type(self.recipe_id) is not str:
            _invalid("invalid_dag_fixed_test_closure_recipe")
        if type(self.recipe_revision) is not int or self.recipe_revision != REMOTE_TEST_REVISION:
            _invalid("invalid_dag_fixed_test_closure_recipe")
        if type(self.terminal_reason) is not str or self.terminal_reason not in _TERMINAL_REASONS:
            _invalid("invalid_dag_fixed_test_closure_terminal_reason")
        if type(self.controller_facts) is not DagFixedTestPhysicalClosureFacts:
            _invalid("invalid_dag_fixed_test_closure_controller_facts")
        try:
            self.controller_facts.__post_init__()
        except DagFixedTestClosureError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
            raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_controller_facts") from exc
        _catalog(self.provider_architecture_revision)
        if type(self.provider_tokens) is not int or self.provider_tokens != 0:
            _invalid("invalid_dag_fixed_test_closure_provider_usage")
        if type(self.provider_requests) is not int or self.provider_requests != 0:
            _invalid("invalid_dag_fixed_test_closure_provider_usage")

    def _payload(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "closure_type": _CLOSURE_TYPE,
            "command_id": self.command_id,
            "command_digest": self.command_digest,
            "args_hash": self.args_hash,
            "context_digest": self.context_digest,
            "dispatch_token": self.dispatch_token,
            "node_id": self.node_id,
            "node_boot_id": self.node_boot_id,
            "physical_resource_key": self.physical_resource_key,
            "qualification_digest": self.qualification_digest,
            "recipe_id": REMOTE_TEST_RECIPE,
            "recipe_revision": REMOTE_TEST_REVISION,
            "execution_result_digest": self.execution_result_digest,
            "terminal_reason": self.terminal_reason,
            "controller_facts": self.controller_facts.payload(),
            "provider_architecture_revision": {
                "id": self.provider_architecture_revision.id,
                "revision": self.provider_architecture_revision.revision,
            },
            "provider_tokens": 0,
            "provider_requests": 0,
        }

    def payload(self) -> dict[str, object]:
        self._validate()
        return self._payload()

    @property
    def canonical_bytes(self) -> bytes:
        self._validate()
        return _canonical(self._payload())

    @property
    def closure_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @property
    def controller_closure_digest(self) -> str:
        self._validate()
        return self.controller_facts.digest

    @classmethod
    def from_terminal_proof(
        cls,
        proof: DagFixedTestTerminalProof,
        controller_facts: DagFixedTestPhysicalClosureFacts,
    ) -> DagFixedTestPhysicalClosure:
        """Bind fields from an already parsed terminal proof.

        This is a pure convenience constructor.  It does not authenticate the
        proof or controller; those responsibilities stay with NodeJournal and
        the retained controller owner.
        """
        validate_closure_proof_input(proof)
        if type(controller_facts) is not DagFixedTestPhysicalClosureFacts:
            _invalid("invalid_dag_fixed_test_closure_controller_facts")
        return cls(
            1, _CLOSURE_TYPE, proof.command_id, proof.command_digest,
            proof.args_hash, proof.context_digest, proof.dispatch_token,
            proof.node_id, proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest, REMOTE_TEST_RECIPE, REMOTE_TEST_REVISION,
            proof.execution_result_digest, proof.terminal_reason, controller_facts,
            proof.provider_architecture_revision, proof.provider_tokens,
            proof.provider_requests,
        )


@dataclass(frozen=True, slots=True)
class DagFixedTestAuthorityIssuedClosure:
    """Schema-2 closure that carries retained-controller issuer provenance.

    ``DagFixedTestPhysicalClosure`` remains the schema-1 value contract used by
    existing read-only characterization and legacy codecs.  This schema-2
    wrapper is the only value that a future Node provider may offer to the
    authenticated receipt path.  Creating it requires the exact retained
    authority callback; a proof, digest, or copied controller DTO cannot create
    one by itself.  A direct value construction can still create a structural
    claim for codec tests; it cannot acquire retained controller authority.
    """

    schema_version: Literal[2]
    closure_type: Literal["dag_fixed_test_physical_resource_closure"]
    closure: DagFixedTestPhysicalClosure
    issuer_provenance: DagFixedTestClosureIssuerProvenance

    def __post_init__(self) -> None:
        self._validate()
        _canonical(self.payload())

    def _validate(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 2:
            _invalid("invalid_dag_fixed_test_closure_version")
        if type(self.closure_type) is not str or self.closure_type != _CLOSURE_TYPE:
            _invalid("invalid_dag_fixed_test_closure_type")
        if type(self.closure) is not DagFixedTestPhysicalClosure:
            _invalid("invalid_dag_fixed_test_closure")
        self.closure._validate()
        if type(self.issuer_provenance) is not DagFixedTestClosureIssuerProvenance:
            _invalid("invalid_dag_fixed_test_closure_issuer")
        self.issuer_provenance.__post_init__()

    def payload(self) -> dict[str, object]:
        self._validate()
        return {
            "schema_version": 2,
            "closure_type": _CLOSURE_TYPE,
            "closure": self.closure.payload(),
            "issuer_provenance": self.issuer_provenance.payload(),
        }

    @property
    def canonical_bytes(self) -> bytes:
        return _canonical(self.payload())

    @property
    def closure_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @property
    def controller_closure_digest(self) -> str:
        return self.closure.controller_closure_digest

    @classmethod
    def from_retained_authority(
        cls, proof: DagFixedTestTerminalProof,
        authority: RetainedFixedTestClosureAuthority,
    ) -> DagFixedTestAuthorityIssuedClosure:
        """Issue a schema-2 envelope through one exact retained authority.

        The callback order is intentional: the provider must issue facts from
        its live controller, and then authenticate that exact object before it
        is embedded in this immutable value.  Equality with an independently
        constructed facts DTO never crosses this boundary.
        """
        validate_closure_proof_input(proof)
        if not isinstance(authority, RetainedFixedTestClosureAuthority):
            _invalid("invalid_dag_fixed_test_closure_authority")
        try:
            issuer = authority.issuer_provenance
            if type(issuer) is not DagFixedTestClosureIssuerProvenance:
                _invalid("invalid_dag_fixed_test_closure_issuer")
            issuer.__post_init__()
            facts = authority.issue_closure_facts(proof=proof)
            if type(facts) is not DagFixedTestPhysicalClosureFacts:
                _invalid("invalid_dag_fixed_test_closure_controller_facts")
            facts.__post_init__()
            # The authority is responsible for retaining this exact object;
            # this callback must reject a shallow copy, a re-parsed payload, or
            # facts from a different command/controller epoch.
            authority.assert_owns_closure_facts(proof=proof, facts=facts)
            final_issuer = authority.issuer_provenance
            if type(final_issuer) is not DagFixedTestClosureIssuerProvenance:
                _invalid("invalid_dag_fixed_test_closure_issuer")
            final_issuer.__post_init__()
            if final_issuer != issuer:
                _invalid("dag_fixed_test_closure_issuer_conflict")
            base = cls._base_from_proof(proof, facts)
            return cls(2, _CLOSURE_TYPE, base, issuer)
        except DagFixedTestClosureError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
            raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_authority") from exc

    @staticmethod
    def _base_from_proof(
        proof: DagFixedTestTerminalProof,
        facts: DagFixedTestPhysicalClosureFacts,
    ) -> DagFixedTestPhysicalClosure:
        try:
            return DagFixedTestPhysicalClosure.from_terminal_proof(proof, facts)
        except DagFixedTestClosureError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
            raise DagFixedTestClosureError("invalid_dag_fixed_test_closure") from exc


def validate_authority_issued_closure_against_terminal_proof(
    closure: DagFixedTestAuthorityIssuedClosure,
    proof: DagFixedTestTerminalProof,
) -> None:
    """Validate schema-2 identity without granting any controller authority."""
    if type(closure) is not DagFixedTestAuthorityIssuedClosure:
        _invalid("invalid_dag_fixed_test_closure")
    closure._validate()
    validate_closure_against_terminal_proof(closure.closure, proof)


def validate_authority_issued_closure(
    closure: DagFixedTestAuthorityIssuedClosure,
    proof: DagFixedTestTerminalProof,
    authority: RetainedFixedTestClosureAuthority,
) -> None:
    """Rebind one envelope to the exact retained authority before consumption.

    Wire parsing reconstructs value objects and therefore cannot preserve the
    original facts object's identity.  This function intentionally requires the
    caller-owned authority to accept the exact parsed facts object; a real
    provider can only satisfy that check by retaining the same issued object
    through its receipt/publication path.  A copied or re-parsed DTO fails
    closed even when every digest is equal.
    """
    validate_authority_issued_closure_against_terminal_proof(closure, proof)
    if not isinstance(authority, RetainedFixedTestClosureAuthority):
        _invalid("invalid_dag_fixed_test_closure_authority")
    try:
        authority.assert_owns_closure_facts(
            proof=proof, facts=closure.closure.controller_facts,
        )
        expected = authority.issuer_provenance
        if type(expected) is not DagFixedTestClosureIssuerProvenance:
            _invalid("invalid_dag_fixed_test_closure_issuer")
        expected.__post_init__()
        if expected != closure.issuer_provenance:
            _invalid("dag_fixed_test_closure_issuer_conflict")
    except DagFixedTestClosureError:
        raise
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_authority") from exc


_CLOSURE_FIELDS = frozenset({
    "schema_version", "closure_type", "command_id", "command_digest", "args_hash",
    "context_digest", "dispatch_token", "node_id", "node_boot_id", "physical_resource_key",
    "qualification_digest", "recipe_id", "recipe_revision", "execution_result_digest",
    "terminal_reason", "controller_facts", "provider_architecture_revision",
    "provider_tokens", "provider_requests",
})


def validate_closure_proof_input(proof: object) -> None:
    if type(proof) is not DagFixedTestTerminalProof:
        _invalid("invalid_dag_fixed_test_closure_terminal_proof")
    try:
        proof.__post_init__()
    except DagFixedTestClosureError:
        raise
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_terminal_proof") from exc


def validate_closure_against_terminal_proof(
    closure: DagFixedTestPhysicalClosure,
    proof: DagFixedTestTerminalProof,
) -> None:
    """Check exact identity binding; never infer controller authority."""
    if type(closure) is not DagFixedTestPhysicalClosure:
        _invalid("invalid_dag_fixed_test_closure")
    try:
        closure._validate()
    except DagFixedTestClosureError:
        raise
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure") from exc
    validate_closure_proof_input(proof)
    fields = (
        "command_id", "command_digest", "args_hash", "context_digest", "dispatch_token",
        "node_id", "node_boot_id", "physical_resource_key", "qualification_digest",
        "execution_result_digest", "terminal_reason", "provider_architecture_revision",
        "provider_tokens", "provider_requests",
    )
    if any(getattr(closure, field) != getattr(proof, field) for field in fields):
        _invalid("dag_fixed_test_closure_terminal_proof_conflict")


__all__ = [
    "DagFixedTestAuthorityIssuedClosure",
    "DagFixedTestClosureError",
    "DagFixedTestClosureIssuerProvenance",
    "DagFixedTestPhysicalClosureFacts",
    "DagFixedTestPhysicalClosure",
    "RetainedFixedTestClosureAuthority",
    "validate_authority_issued_closure",
    "validate_authority_issued_closure_against_terminal_proof",
    "validate_closure_against_terminal_proof",
    "validate_closure_proof_input",
]
