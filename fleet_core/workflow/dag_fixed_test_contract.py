"""Pure, immutable values for the future schema-2 DAG fixed-test protocol.

These contracts validate identity, shape and bounded canonical encodings. They
do not authorize admission, execution, isolation, or release of a resource.
"""
from __future__ import annotations

import hashlib
import math
import re
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import Literal

from fleet_core.artifact_receive import ArtifactReceiveError, validate_alias
from fleet_core.capability import MAX_RESOURCE_BYTES, CapabilityError, identifier
from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    RemoteTestError,
    remote_test_command_id,
)
from fleet_core.workflow.contract import (
    _id,
    parse_input_references,
    reference_values,
)
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CatalogRef,
    CodeRevisionReference,
    NamedReference,
)
from fleet_core.workflow.dag_resolver import DagProducerPin
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from fleet_core.workflow.json import decode_snapshot

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_CANONICAL_BYTES = 65536
_MAX_SAFE_INTEGER = 9007199254740991
_MAX_DAG_PINS = 32
_MAX_EVIDENCE = 16
_MAX_TIMESTAMP = 253402300799
_ARCHITECTURE = CatalogRef("dag-fixed-test-no-provider", 1)
_TEST_VALIDATOR = CatalogRef("test-report", 1)
_CAPABILITY_ID = "coding.test"


class DagFixedTestContractError(WorkflowValidationError):
    """Public pure-contract failure, preserving workflow error compatibility."""


_PAYLOAD_VALIDATION: ContextVar[frozenset[int]] = ContextVar("dag_fixed_test_payload_validation", default=frozenset())


def _validated_payload(function):
    """Validate frozen DTOs at every public payload boundary.

    ``__post_init__`` itself hashes a payload for several DTOs, so the small
    re-entry guard prevents that internal canonicalization from recursing while
    still making direct payload/canonical access reject forged mutations.
    """
    @wraps(function)
    def wrapped(self, *args, **kwargs):
        identity = id(self)
        active = _PAYLOAD_VALIDATION.get()
        if identity in active:
            return function(self, *args, **kwargs)
        token = _PAYLOAD_VALIDATION.set(active | {identity})
        try:
            self.__post_init__()
            return function(self, *args, **kwargs)
        except DagFixedTestContractError:
            raise
        except (AttributeError, TypeError, ValueError, KeyError, RemoteTestError) as exc:
            raise DagFixedTestContractError("invalid_dag_fixed_test_payload") from exc
        finally:
            _PAYLOAD_VALIDATION.reset(token)
    return wrapped


def _invalid(code: str = "invalid_dag_fixed_test_contract") -> None:
    raise DagFixedTestContractError(code)


def _reference(value: object, *, field: str = "invalid_dag_fixed_test_reference") -> str:
    try:
        if type(value) is not str:
            _invalid(field)
        validate_reference(value)
        return value
    except WorkflowValidationError as exc:
        if exc.code == field:
            raise
        raise DagFixedTestContractError(field) from exc


def _identifier(value: object) -> str:
    """Apply the existing Node/capability identifier control-character guard."""
    try:
        return identifier(value)
    except CapabilityError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_identifier") from exc


def _registry_id(value: object) -> str:
    try:
        return _id(value)
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_registry_id") from exc


def _digest(value: object) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _invalid("invalid_dag_fixed_test_digest")
    return value


def _integer(value: object, *, minimum: int = 0, maximum: int = _MAX_SAFE_INTEGER) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        _invalid("invalid_dag_fixed_test_integer")
    return value


def _timestamp(value: object) -> float:
    if (type(value) not in (int, float) or not 0 <= value <= _MAX_TIMESTAMP
            or not math.isfinite(value)):
        _invalid("invalid_dag_fixed_test_time")
    return float(value)


def _catalog(value: object) -> CatalogRef:
    if type(value) is not CatalogRef:
        _invalid("invalid_dag_fixed_test_catalog_ref")
    _registry_id(value.id)
    _integer(value.revision, minimum=1)
    return value


def _catalog_payload(value: CatalogRef) -> dict[str, object]:
    _catalog(value)
    return {"id": value.id, "revision": value.revision}


def _catalog_from(value: object) -> CatalogRef:
    if type(value) is not dict or set(value) != {"id", "revision"}:
        _invalid("invalid_dag_fixed_test_catalog_ref")
    return _catalog(CatalogRef(value["id"], value["revision"]))


def _artifact(value: object) -> ArtifactReference:
    if type(value) is not ArtifactReference:
        _invalid("invalid_dag_fixed_test_artifact")
    try:
        payload = reference_values((NamedReference("artifact", value),))[0]
        normalized = parse_input_references([payload])[0].reference
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_artifact") from exc
    if type(normalized) is not ArtifactReference or normalized != value:
        _invalid("invalid_dag_fixed_test_artifact")
    return value


def _artifact_payload(value: ArtifactReference) -> dict[str, object]:
    _artifact(value)
    return {"artifact_id": value.artifact_id, "sha256": value.sha256, "size": value.size}


def _artifact_from(value: object) -> ArtifactReference:
    if type(value) is not dict or set(value) != {"artifact_id", "sha256", "size"}:
        _invalid("invalid_dag_fixed_test_artifact")
    try:
        named = parse_input_references([{"ref_key": "artifact", "kind": "artifact", **value}])[0]
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_artifact") from exc
    reference = named.reference
    if type(reference) is not ArtifactReference:
        _invalid("invalid_dag_fixed_test_artifact")
    return reference


def _code_revision(value: object, *, ref_key: str = "source") -> CodeRevisionReference:
    if type(value) is not CodeRevisionReference:
        _invalid("invalid_dag_fixed_test_source_revision")
    try:
        payload = reference_values((NamedReference(ref_key, value),))[0]
        normalized = parse_input_references([payload])[0].reference
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_source_revision") from exc
    if type(normalized) is not CodeRevisionReference or normalized != value:
        _invalid("invalid_dag_fixed_test_source_revision")
    return value


def _source_payload(ref_key: str, revision: CodeRevisionReference) -> dict[str, object]:
    _code_revision(revision, ref_key=ref_key)
    return reference_values((NamedReference(ref_key, revision),))[0]


def _source_from(value: object) -> tuple[str, CodeRevisionReference]:
    if type(value) is not dict or type(value.get("ref_key")) is not str:
        _invalid("invalid_dag_fixed_test_source_revision")
    try:
        named = parse_input_references([value])[0]
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_source_revision") from exc
    if type(named.reference) is not CodeRevisionReference:
        _invalid("invalid_dag_fixed_test_source_revision")
    return named.ref_key, named.reference


def _bounded_canonical(value: dict[str, object]) -> bytes:
    try:
        raw = canonical_json(value)
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_canonical_payload") from exc
    if len(raw) > _MAX_CANONICAL_BYTES:
        _invalid("dag_fixed_test_payload_too_large")
    return raw


def _snapshot(raw: object) -> dict[str, object]:
    if type(raw) is not bytes or len(raw) > _MAX_CANONICAL_BYTES:
        _invalid("dag_fixed_test_payload_too_large")
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_CANONICAL_BYTES)
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError(exc.code) from exc
    if canonical_json(value) != raw:
        _invalid("noncanonical_dag_fixed_test_payload")
    return value


def _sorted_unique_refs(values: object, *, maximum: int, field: str) -> tuple[CatalogRef, ...]:
    if type(values) is not tuple or len(values) > maximum:
        _invalid(field)
    checked = tuple(_catalog(item) for item in values)
    if len(set(checked)) != len(checked):
        _invalid(field)
    normalized = tuple(sorted(checked, key=lambda item: (item.id, item.revision)))
    return normalized


def _validated_pins(values: object) -> tuple[DagProducerPin, ...]:
    if type(values) is not tuple or len(values) > _MAX_DAG_PINS:
        _invalid("invalid_dag_fixed_test_producer_pins")
    pins: list[DagProducerPin] = []
    identities: dict[tuple[object, ...], object] = {}
    for item in values:
        if type(item) is not DagProducerPin:
            _invalid("invalid_dag_fixed_test_producer_pin")
        _registry_id(item.ref_key)
        _registry_id(item.step_key)
        _integer(item.generation, minimum=1)
        _registry_id(item.output_key)
        reference = item.reference
        if type(reference) is ArtifactReference:
            _artifact(reference)
            bundle = reference
            code_identity = None
        elif type(reference) is CodeRevisionReference:
            _code_revision(reference, ref_key=item.ref_key)
            bundle = reference.source_bundle
            code_identity = (reference.repository_id, reference.base_commit,
                             reference.head_commit, reference.tree_id)
        else:
            _invalid("invalid_dag_fixed_test_producer_pin")
        artifact_key = ("artifact", bundle.artifact_id)
        previous = identities.get(artifact_key)
        if previous is not None and previous != bundle:
            _invalid("dag_fixed_test_artifact_identity_conflict")
        identities[artifact_key] = bundle
        if code_identity is not None:
            key = ("code", *code_identity)
            previous = identities.get(key)
            if previous is not None and previous != reference:
                _invalid("dag_fixed_test_code_identity_conflict")
            identities[key] = reference
        pins.append(item)
    keys = tuple((item.ref_key, item.step_key, item.generation, item.output_key) for item in pins)
    if len(set(keys)) != len(keys):
        _invalid("duplicate_dag_fixed_test_producer_pin")
    return tuple(sorted(pins, key=lambda item: (item.ref_key, item.step_key, item.generation, item.output_key)))


def _pin_payload(value: DagProducerPin) -> dict[str, object]:
    if type(value.reference) not in (ArtifactReference, CodeRevisionReference):
        _invalid("invalid_dag_fixed_test_producer_pin")
    reference = reference_values((NamedReference(value.ref_key, value.reference),))[0]
    return {"ref_key": value.ref_key, "step_key": value.step_key,
            "generation": value.generation, "output_key": value.output_key,
            "reference": reference}


def _pins_digest(values: tuple[DagProducerPin, ...]) -> str:
    normalized = _validated_pins(values)
    raw = _bounded_canonical({"producer_pins": [_pin_payload(item) for item in normalized]})
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class DagFixedTestReceiveReceipt:
    grant_id: str
    artifact_id: str
    sha256: str
    size: int
    input_alias: str

    def __post_init__(self) -> None:
        _digest(self.grant_id)
        _artifact(ArtifactReference(self.artifact_id, self.sha256, self.size))
        try:
            validate_alias(self.input_alias)
        except (ArtifactReceiveError, TypeError, ValueError) as exc:
            raise DagFixedTestContractError("invalid_dag_fixed_test_receive_receipt") from exc

    @_validated_payload
    def payload(self) -> dict[str, object]:
        DagFixedTestReceiveReceipt.__post_init__(self)
        return {"grant_id": self.grant_id, "artifact_id": self.artifact_id,
                "sha256": self.sha256, "size": self.size, "input_alias": self.input_alias}

    @classmethod
    def parse(cls, value: object) -> DagFixedTestReceiveReceipt:
        if type(value) is not dict or set(value) != {"grant_id", "artifact_id", "sha256", "size", "input_alias"}:
            _invalid("invalid_dag_fixed_test_receive_receipt")
        return cls(value["grant_id"], value["artifact_id"], value["sha256"], value["size"], value["input_alias"])


@dataclass(frozen=True, slots=True)
class DagFixedTestInput:
    ref_key: str
    reference: CodeRevisionReference
    receive_receipt: DagFixedTestReceiveReceipt

    def __post_init__(self) -> None:
        _registry_id(self.ref_key)
        _code_revision(self.reference, ref_key=self.ref_key)
        if type(self.receive_receipt) is not DagFixedTestReceiveReceipt:
            _invalid("invalid_dag_fixed_test_receive_receipt")
        DagFixedTestReceiveReceipt.__post_init__(self.receive_receipt)
        bundle = self.reference.source_bundle
        if (self.receive_receipt.artifact_id, self.receive_receipt.sha256, self.receive_receipt.size) != (
                bundle.artifact_id, bundle.sha256, bundle.size):
            _invalid("dag_fixed_test_receive_source_conflict")
        if self.receive_receipt.input_alias != self.ref_key:
            _invalid("dag_fixed_test_receive_alias_conflict")

    @_validated_payload
    def payload(self) -> dict[str, object]:
        DagFixedTestInput.__post_init__(self)
        return {"ref_key": self.ref_key, "reference": _source_payload(self.ref_key, self.reference),
                "receive_receipt": self.receive_receipt.payload()}

    @classmethod
    def parse(cls, value: object) -> DagFixedTestInput:
        if type(value) is not dict or set(value) != {"ref_key", "reference", "receive_receipt"}:
            _invalid("invalid_dag_fixed_test_input")
        ref_key, revision = _source_from(value["reference"])
        if ref_key != value["ref_key"]:
            _invalid("dag_fixed_test_source_alias_conflict")
        result = cls(ref_key, revision, DagFixedTestReceiveReceipt.parse(value["receive_receipt"]))
        if _bounded_canonical(result.payload()) != _bounded_canonical(value):
            _invalid("noncanonical_dag_fixed_test_payload")
        return result


@dataclass(frozen=True, slots=True)
class RegisteredDagFixedTest:
    registration_id: str
    owner_id: str
    workspace_id: str
    definition_digest: str
    step_keys: tuple[str, ...]
    source_alias: str
    adapter_ref: CatalogRef
    policy_ref: CatalogRef
    capability_refs: tuple[CatalogRef, ...]
    recipe_ref: CatalogRef
    sandbox_registration_digest: str
    output_keys: tuple[str, ...]
    validator_refs: tuple[CatalogRef, ...]
    isolation_mode: Literal["isolated_writer"]
    required_os: Literal["linux"]
    reserve_tokens: int
    reserve_requests: int

    def __post_init__(self) -> None:
        _reference(self.registration_id)
        _reference(self.owner_id)
        _reference(self.workspace_id)
        _digest(self.definition_digest)
        if type(self.step_keys) is not tuple or not 1 <= len(self.step_keys) <= 32:
            _invalid("invalid_dag_fixed_test_registration_steps")
        step_keys = tuple(_registry_id(key) for key in self.step_keys)
        if len(set(step_keys)) != len(step_keys):
            _invalid("invalid_dag_fixed_test_registration_steps")
        object.__setattr__(self, "step_keys", tuple(sorted(step_keys)))
        _registry_id(self.source_alias)
        _catalog(self.adapter_ref)
        _catalog(self.policy_ref)
        capabilities = _sorted_unique_refs(self.capability_refs, maximum=32,
            field="invalid_dag_fixed_test_capabilities")
        if len(capabilities) != 1 or capabilities[0].id != _CAPABILITY_ID:
            _invalid("invalid_dag_fixed_test_capabilities")
        object.__setattr__(self, "capability_refs", capabilities)
        if _catalog(self.recipe_ref) != CatalogRef(REMOTE_TEST_RECIPE, REMOTE_TEST_REVISION):
            _invalid("invalid_dag_fixed_test_recipe")
        _digest(self.sandbox_registration_digest)
        if type(self.output_keys) is not tuple or self.output_keys != ("test_report", "junit"):
            _invalid("invalid_dag_fixed_test_outputs")
        validators = _sorted_unique_refs(self.validator_refs, maximum=32,
            field="invalid_dag_fixed_test_validators")
        if validators != (_TEST_VALIDATOR,):
            _invalid("invalid_dag_fixed_test_validators")
        object.__setattr__(self, "validator_refs", validators)
        if type(self.isolation_mode) is not str or self.isolation_mode != "isolated_writer":
            _invalid("invalid_dag_fixed_test_isolation_mode")
        if type(self.required_os) is not str or self.required_os != "linux":
            _invalid("invalid_dag_fixed_test_required_os")
        if type(self.reserve_tokens) is not int or self.reserve_tokens != 0:
            _invalid("invalid_dag_fixed_test_reserve_tokens")
        if type(self.reserve_requests) is not int or self.reserve_requests != 0:
            _invalid("invalid_dag_fixed_test_reserve_requests")
        _bounded_canonical(self.payload())

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())

    @property
    def registration_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {"registration_id": self.registration_id, "owner_id": self.owner_id,
                "workspace_id": self.workspace_id, "definition_digest": self.definition_digest,
                "step_keys": list(self.step_keys), "source_alias": self.source_alias,
                "adapter_ref": _catalog_payload(self.adapter_ref), "policy_ref": _catalog_payload(self.policy_ref),
                "capability_refs": [_catalog_payload(item) for item in self.capability_refs],
                "recipe_ref": _catalog_payload(self.recipe_ref),
                "sandbox_registration_digest": self.sandbox_registration_digest,
                "output_keys": list(self.output_keys),
                "validator_refs": [_catalog_payload(item) for item in self.validator_refs],
                "isolation_mode": self.isolation_mode, "required_os": self.required_os,
                "reserve_tokens": self.reserve_tokens, "reserve_requests": self.reserve_requests}

    @classmethod
    def parse(cls, raw: bytes) -> RegisteredDagFixedTest:
        value = _snapshot(raw)
        expected = {"registration_id", "owner_id", "workspace_id", "definition_digest", "step_keys",
            "source_alias", "adapter_ref", "policy_ref", "capability_refs", "recipe_ref",
            "sandbox_registration_digest", "output_keys", "validator_refs", "isolation_mode", "required_os",
            "reserve_tokens", "reserve_requests"}
        if set(value) != expected or type(value["step_keys"]) is not list or type(value["output_keys"]) is not list:
            _invalid("invalid_dag_fixed_test_registration")
        for name in ("capability_refs", "validator_refs"):
            if type(value[name]) is not list:
                _invalid("invalid_dag_fixed_test_registration")
        result = cls(value["registration_id"], value["owner_id"], value["workspace_id"], value["definition_digest"],
            tuple(value["step_keys"]), value["source_alias"], _catalog_from(value["adapter_ref"]),
            _catalog_from(value["policy_ref"]), tuple(_catalog_from(item) for item in value["capability_refs"]),
            _catalog_from(value["recipe_ref"]), value["sandbox_registration_digest"], tuple(value["output_keys"]),
            tuple(_catalog_from(item) for item in value["validator_refs"]), value["isolation_mode"],
            value["required_os"], value["reserve_tokens"], value["reserve_requests"])
        if result.canonical_bytes != raw:
            _invalid("noncanonical_dag_fixed_test_payload")
        return result


@dataclass(frozen=True, slots=True)
class DagFixedTestResourceLimits:
    os: Literal["linux"]
    network_enabled: Literal[False]
    memory_bytes: int
    disk_bytes: int
    process_count: int
    cpu_seconds: int
    timeout_seconds: int

    def __post_init__(self) -> None:
        if type(self.os) is not str or self.os != "linux" or type(self.network_enabled) is not bool or self.network_enabled is not False:
            _invalid("invalid_dag_fixed_test_resource_limits")
        _integer(self.memory_bytes, minimum=1, maximum=MAX_RESOURCE_BYTES)
        _integer(self.disk_bytes, minimum=1, maximum=MAX_RESOURCE_BYTES)
        _integer(self.process_count, minimum=1, maximum=4096)
        _integer(self.cpu_seconds, minimum=1, maximum=300)
        # coding-delivery-tests@1 is a fixed recipe; qualification cannot widen
        # its frozen 30-second timeout.
        _integer(self.timeout_seconds, minimum=1, maximum=30)

    @_validated_payload
    def payload(self) -> dict[str, object]:
        DagFixedTestResourceLimits.__post_init__(self)
        return {"os": self.os, "network_enabled": self.network_enabled,
                "memory_bytes": self.memory_bytes, "disk_bytes": self.disk_bytes,
                "process_count": self.process_count, "cpu_seconds": self.cpu_seconds,
                "timeout_seconds": self.timeout_seconds}

    @classmethod
    def parse(cls, value: object) -> DagFixedTestResourceLimits:
        expected = {"os", "network_enabled", "memory_bytes", "disk_bytes", "process_count", "cpu_seconds", "timeout_seconds"}
        if type(value) is not dict or set(value) != expected:
            _invalid("invalid_dag_fixed_test_resource_limits")
        return cls(**value)


@dataclass(frozen=True, slots=True)
class NodeSandboxQualification:
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    host_identity_digest: str
    namespace_identity_digest: str
    launcher_digest: str
    profile_digest: str
    runtime_digest: str
    resource_limits: DagFixedTestResourceLimits
    qualification_evidence: tuple[ArtifactReference, ...]
    qualified_at: float
    valid_until: float

    def __post_init__(self) -> None:
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        for value in (self.physical_resource_key, self.host_identity_digest,
                      self.namespace_identity_digest, self.launcher_digest,
                      self.profile_digest, self.runtime_digest):
            _digest(value)
        if type(self.resource_limits) is not DagFixedTestResourceLimits:
            _invalid("invalid_dag_fixed_test_resource_limits")
        DagFixedTestResourceLimits.__post_init__(self.resource_limits)
        if type(self.qualification_evidence) is not tuple or not 1 <= len(self.qualification_evidence) <= _MAX_EVIDENCE:
            _invalid("invalid_dag_fixed_test_qualification_evidence")
        evidence = tuple(_artifact(item) for item in self.qualification_evidence)
        evidence = tuple(sorted(evidence, key=lambda item: (item.artifact_id, item.sha256, item.size)))
        if len(set(evidence)) != len(evidence) or len({item.artifact_id for item in evidence}) != len(evidence):
            _invalid("invalid_dag_fixed_test_qualification_evidence")
        object.__setattr__(self, "qualification_evidence", evidence)
        qualified_at, valid_until = _timestamp(self.qualified_at), _timestamp(self.valid_until)
        if qualified_at > valid_until:
            _invalid("invalid_dag_fixed_test_qualification_validity")
        object.__setattr__(self, "qualified_at", qualified_at)
        object.__setattr__(self, "valid_until", valid_until)
        _bounded_canonical(self.payload())

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {"schema_version": 1, "node_id": self.node_id, "node_boot_id": self.node_boot_id,
                "physical_resource_key": self.physical_resource_key,
                "host_identity_digest": self.host_identity_digest,
                "namespace_identity_digest": self.namespace_identity_digest,
                "launcher_digest": self.launcher_digest, "profile_digest": self.profile_digest,
                "runtime_digest": self.runtime_digest, "resource_limits": self.resource_limits.payload(),
                "qualification_evidence": [_artifact_payload(item) for item in self.qualification_evidence],
                "qualified_at": self.qualified_at, "valid_until": self.valid_until}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())

    @property
    def qualification_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def parse(cls, raw: bytes) -> NodeSandboxQualification:
        value = _snapshot(raw)
        expected = {"schema_version", "node_id", "node_boot_id", "physical_resource_key",
            "host_identity_digest", "namespace_identity_digest", "launcher_digest", "profile_digest",
            "runtime_digest", "resource_limits", "qualification_evidence", "qualified_at", "valid_until"}
        if set(value) != expected or type(value["schema_version"]) is not int or value["schema_version"] != 1:
            _invalid("invalid_dag_fixed_test_qualification")
        if type(value["qualification_evidence"]) is not list:
            _invalid("invalid_dag_fixed_test_qualification")
        evidence = tuple(_artifact_from(item) for item in value["qualification_evidence"])
        result = cls(value["node_id"], value["node_boot_id"], value["physical_resource_key"],
            value["host_identity_digest"], value["namespace_identity_digest"], value["launcher_digest"],
            value["profile_digest"], value["runtime_digest"], DagFixedTestResourceLimits.parse(value["resource_limits"]),
            evidence, value["qualified_at"], value["valid_until"])
        if result.canonical_bytes != raw:
            _invalid("noncanonical_dag_fixed_test_payload")
        return result


@dataclass(frozen=True, slots=True)
class DagUnadmittedTestContext:
    schema_version: Literal[1]
    owner_id: str
    workspace_id: str
    workflow_id: str
    workflow_revision: int
    definition_digest: str
    step_key: str
    generation: int
    registration_digest: str
    resolved_digest: str
    producer_pins: tuple[DagProducerPin, ...]
    source_input: DagFixedTestInput
    source_subject_digest: str
    qualification_digest: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            _invalid("invalid_dag_fixed_test_context_version")
        for value in (self.owner_id, self.workspace_id, self.workflow_id):
            _reference(value)
        _integer(self.workflow_revision, minimum=1)
        _digest(self.definition_digest)
        _registry_id(self.step_key)
        _integer(self.generation, minimum=1)
        for value in (self.registration_digest, self.resolved_digest,
                      self.source_subject_digest, self.qualification_digest):
            _digest(value)
        pins = _validated_pins(self.producer_pins)
        object.__setattr__(self, "producer_pins", pins)
        if type(self.source_input) is not DagFixedTestInput:
            _invalid("invalid_dag_fixed_test_input")
        DagFixedTestInput.__post_init__(self.source_input)
        _bounded_canonical(self.payload())

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {"schema_version": 1, "owner_id": self.owner_id, "workspace_id": self.workspace_id,
                "workflow_id": self.workflow_id, "workflow_revision": self.workflow_revision,
                "definition_digest": self.definition_digest, "step_key": self.step_key,
                "generation": self.generation, "registration_digest": self.registration_digest,
                "resolved_digest": self.resolved_digest,
                "producer_pins": [_pin_payload(item) for item in self.producer_pins],
                "source_input": self.source_input.payload(),
                "source_subject_digest": self.source_subject_digest,
                "qualification_digest": self.qualification_digest}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())

    @property
    def context_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @property
    def producer_pins_digest(self) -> str:
        """Digest for the compact request wire, derived from admitted pins."""
        return _pins_digest(self.producer_pins)

    @classmethod
    def parse(cls, raw: bytes) -> DagUnadmittedTestContext:
        value = _snapshot(raw)
        expected = {"schema_version", "owner_id", "workspace_id", "workflow_id", "workflow_revision",
            "definition_digest", "step_key", "generation", "registration_digest", "resolved_digest",
            "producer_pins", "source_input", "source_subject_digest", "qualification_digest"}
        if set(value) != expected or type(value["producer_pins"]) is not list:
            _invalid("invalid_dag_fixed_test_context")
        pins = tuple(_pin_from(item) for item in value["producer_pins"])
        result = cls(value["schema_version"], value["owner_id"], value["workspace_id"], value["workflow_id"],
            value["workflow_revision"], value["definition_digest"], value["step_key"], value["generation"],
            value["registration_digest"], value["resolved_digest"], pins,
            DagFixedTestInput.parse(value["source_input"]), value["source_subject_digest"], value["qualification_digest"])
        if result.canonical_bytes != raw:
            _invalid("noncanonical_dag_fixed_test_payload")
        return result


def _pin_from(value: object) -> DagProducerPin:
    expected = {"ref_key", "step_key", "generation", "output_key", "reference"}
    if type(value) is not dict or set(value) != expected or type(value["reference"]) is not dict:
        _invalid("invalid_dag_fixed_test_producer_pin")
    try:
        named = parse_input_references([value["reference"]])[0]
    except WorkflowValidationError as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_producer_pin") from exc
    if named.ref_key != value["ref_key"]:
        _invalid("invalid_dag_fixed_test_producer_pin")
    return DagProducerPin(value["ref_key"], value["step_key"], value["generation"], value["output_key"], named.reference)


@dataclass(frozen=True, slots=True)
class DagAdmittedTestContext(DagUnadmittedTestContext):
    admission_revision: int
    dispatch_token: str
    dispatch_payload_hash: str
    binding_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_snapshot: bytes
    architecture_revision: CatalogRef

    def __post_init__(self) -> None:
        DagUnadmittedTestContext.__post_init__(self)
        _integer(self.admission_revision, minimum=self.workflow_revision)
        for value in (self.dispatch_token, self.dispatch_payload_hash, self.binding_digest,
                      self.physical_resource_key):
            _digest(value)
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        qualification = NodeSandboxQualification.parse(self.qualification_snapshot)
        if (qualification.qualification_digest, qualification.node_id, qualification.node_boot_id,
                qualification.physical_resource_key) != (self.qualification_digest, self.node_id,
                self.node_boot_id, self.physical_resource_key):
            _invalid("dag_fixed_test_qualification_context_conflict")
        if self.dispatch_payload_hash != self.resolved_digest:
            _invalid("dag_fixed_test_dispatch_payload_hash_conflict")
        if _catalog(self.architecture_revision) != _ARCHITECTURE:
            _invalid("invalid_dag_fixed_test_architecture_revision")
        _bounded_canonical(self.payload())

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {**DagUnadmittedTestContext.payload(self),
                "admission_revision": self.admission_revision, "dispatch_token": self.dispatch_token,
                "dispatch_payload_hash": self.dispatch_payload_hash, "binding_digest": self.binding_digest,
                "node_id": self.node_id, "node_boot_id": self.node_boot_id,
                "physical_resource_key": self.physical_resource_key,
                "qualification_snapshot": NodeSandboxQualification.parse(self.qualification_snapshot).payload(),
                "architecture_revision": _catalog_payload(self.architecture_revision)}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())

    @property
    def context_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def parse(cls, raw: bytes) -> DagAdmittedTestContext:
        value = _snapshot(raw)
        expected = {"schema_version", "owner_id", "workspace_id", "workflow_id", "workflow_revision",
            "definition_digest", "step_key", "generation", "registration_digest", "resolved_digest",
            "producer_pins", "source_input", "source_subject_digest", "qualification_digest",
            "admission_revision", "dispatch_token", "dispatch_payload_hash", "binding_digest", "node_id",
            "node_boot_id", "physical_resource_key", "qualification_snapshot", "architecture_revision"}
        if set(value) != expected or type(value["producer_pins"]) is not list:
            _invalid("invalid_dag_fixed_test_admitted_context")
        pins = tuple(_pin_from(item) for item in value["producer_pins"])
        qualification_raw = canonical_json(value["qualification_snapshot"])
        result = cls(value["schema_version"], value["owner_id"], value["workspace_id"], value["workflow_id"],
            value["workflow_revision"], value["definition_digest"], value["step_key"], value["generation"],
            value["registration_digest"], value["resolved_digest"], pins,
            DagFixedTestInput.parse(value["source_input"]), value["source_subject_digest"], value["qualification_digest"],
            value["admission_revision"], value["dispatch_token"], value["dispatch_payload_hash"],
            value["binding_digest"], value["node_id"], value["node_boot_id"], value["physical_resource_key"],
            qualification_raw, _catalog_from(value["architecture_revision"]))
        if result.canonical_bytes != raw:
            _invalid("noncanonical_dag_fixed_test_payload")
        return result


@dataclass(frozen=True, slots=True)
class DagFixedTestTerminalProof:
    proof_version: Literal[1]
    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    dispatch_token: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    execution_result_digest: str
    terminal_reason: Literal["completed", "cancelled", "timed_out"]
    closure_evidence: tuple[ArtifactReference, ...]
    provider_architecture_revision: CatalogRef
    provider_tokens: Literal[0]
    provider_requests: Literal[0]

    def __post_init__(self) -> None:
        if type(self.proof_version) is not int or self.proof_version != 1:
            _invalid("invalid_dag_fixed_test_proof_version")
        for value in (self.command_digest, self.args_hash, self.context_digest, self.dispatch_token,
                      self.physical_resource_key, self.qualification_digest, self.execution_result_digest):
            _digest(value)
        if type(self.command_id) is not str or self.command_id != remote_test_command_id(self.dispatch_token):
            _invalid("dag_fixed_test_proof_command_conflict")
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        if type(self.terminal_reason) is not str or self.terminal_reason not in {"completed", "cancelled", "timed_out"}:
            _invalid("invalid_dag_fixed_test_terminal_reason")
        if type(self.closure_evidence) is not tuple or not 1 <= len(self.closure_evidence) <= _MAX_EVIDENCE:
            _invalid("invalid_dag_fixed_test_closure_evidence")
        evidence = tuple(_artifact(item) for item in self.closure_evidence)
        evidence = tuple(sorted(evidence, key=lambda item: (item.artifact_id, item.sha256, item.size)))
        if len(set(evidence)) != len(evidence) or len({item.artifact_id for item in evidence}) != len(evidence):
            _invalid("invalid_dag_fixed_test_closure_evidence")
        object.__setattr__(self, "closure_evidence", evidence)
        if _catalog(self.provider_architecture_revision) != _ARCHITECTURE:
            _invalid("invalid_dag_fixed_test_architecture_revision")
        if type(self.provider_tokens) is not int or self.provider_tokens != 0 or type(self.provider_requests) is not int or self.provider_requests != 0:
            _invalid("invalid_dag_fixed_test_provider_usage")
        _bounded_canonical(self.payload())

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {"proof_version": 1, "command_id": self.command_id,
                "command_digest": self.command_digest, "args_hash": self.args_hash,
                "context_digest": self.context_digest, "dispatch_token": self.dispatch_token,
                "node_id": self.node_id, "node_boot_id": self.node_boot_id,
                "physical_resource_key": self.physical_resource_key,
                "qualification_digest": self.qualification_digest,
                "execution_result_digest": self.execution_result_digest,
                "terminal_reason": self.terminal_reason,
                "closure_evidence": [_artifact_payload(item) for item in self.closure_evidence],
                "provider_architecture_revision": _catalog_payload(self.provider_architecture_revision),
                "provider_tokens": 0, "provider_requests": 0}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())

    @property
    def proof_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def parse(cls, value: object) -> DagFixedTestTerminalProof:
        expected = {"proof_version", "command_id", "command_digest", "args_hash", "context_digest", "dispatch_token",
            "node_id", "node_boot_id", "physical_resource_key", "qualification_digest", "execution_result_digest",
            "terminal_reason", "closure_evidence", "provider_architecture_revision", "provider_tokens", "provider_requests"}
        if type(value) is not dict or set(value) != expected or type(value["closure_evidence"]) is not list:
            _invalid("invalid_dag_fixed_test_terminal_proof")
        evidence = tuple(_artifact_from(item) for item in value["closure_evidence"])
        result = cls(value["proof_version"], value["command_id"], value["command_digest"], value["args_hash"],
            value["context_digest"], value["dispatch_token"], value["node_id"], value["node_boot_id"],
            value["physical_resource_key"], value["qualification_digest"], value["execution_result_digest"],
            value["terminal_reason"], evidence, _catalog_from(value["provider_architecture_revision"]),
            value["provider_tokens"], value["provider_requests"])
        if result.canonical_bytes != _bounded_canonical(value):
            _invalid("noncanonical_dag_fixed_test_payload")
        return result


__all__ = [
    "DagAdmittedTestContext", "DagFixedTestContractError", "DagFixedTestInput", "DagFixedTestReceiveReceipt",
    "DagFixedTestResourceLimits", "DagFixedTestTerminalProof", "DagUnadmittedTestContext",
    "NodeSandboxQualification", "RegisteredDagFixedTest",
]
