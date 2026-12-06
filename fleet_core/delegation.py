"""Strict delegation data only; no source authentication or execution authority.

The model-facing request deliberately has no owner, grant, trace or command
fields. Trusted source context is a separate Hub-owned value and is never
created by these parsers. Artifact bytes and ownership still require the
original scoped Artifact store; parsing a reference does not authorize it.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from fleet_core.workflow.contract import parse_input_references
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference

SCHEMA_VERSION = 1
MAX_SAFE_INTEGER = 9007199254740991
MAX_DEPTH = 3
MAX_CHILDREN = 16
MAX_ARTIFACTS = 16
MAX_INSTRUCTION_CHARACTERS = 2000
MAX_INSTRUCTION_BYTES = 8000
DELEGATE_OPERATION = "delegate"
_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_BUDGET_FIELDS = frozenset({"max_tokens", "max_model_requests", "max_active_seconds"})
_REQUEST_FIELDS = frozenset({"client_token", "source_ref", "target_ref", "parent_task_ref",
    "instruction", "artifact_refs", "max_budget"})
_REPLY_FIELDS = frozenset({"client_token", "delegation_ref", "text", "artifact_refs"})
_TRACE_FIELDS = frozenset({"trace_id", "parent_ref", "operation_ref", "session_ref", "command_id", "artifact_refs"})
_ARTIFACT_FIELDS = frozenset({"owner_id", "workspace_id", "artifact_id", "sha256", "size"})


class DelegationError(ValueError):
    """A bounded reason code; errors never reflect instruction or credentials."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def exact_integer(value: object, *, minimum: int = 0, code: str = "invalid_delegation_integer") -> int:
    if type(value) is not int or not minimum <= value <= MAX_SAFE_INTEGER:
        raise DelegationError(code)
    return value


def opaque_reference(value: object, *, code: str = "invalid_delegation_reference") -> str:
    """Registered identifiers only; a filesystem path is never a reference."""
    if type(value) is not str or _REFERENCE.fullmatch(value) is None or ".." in value:
        raise DelegationError(code)
    return value


def principal_reference(value: object) -> str:
    """Preserve exact owner IDs, including existing email-shaped principals."""
    try:
        if type(value) is not str or value != value.strip() or any(
                unicodedata.category(char) in {"Cc", "Cs"} for char in value):
            raise DelegationError("invalid_delegation_owner")
        return validate_reference(value)
    except WorkflowValidationError as exc:
        raise DelegationError("invalid_delegation_owner") from exc


def _object(raw: object, fields: frozenset[str], *, code: str) -> dict:
    if type(raw) is not dict or set(raw) != fields:
        raise DelegationError(code)
    return raw


def _text(value: object) -> str:
    if (type(value) is not str or not value.strip() or len(value) > MAX_INSTRUCTION_CHARACTERS
            or any(unicodedata.category(char) in {"Cc", "Cs"} and char not in "\n\t" for char in value)):
        raise DelegationError("invalid_delegation_text")
    try:
        if len(value.encode("utf-8", errors="strict")) > MAX_INSTRUCTION_BYTES:
            raise DelegationError("invalid_delegation_text")
    except UnicodeError as exc:
        raise DelegationError("invalid_delegation_text") from exc
    return value


@dataclass(frozen=True, slots=True)
class DelegationBudget:
    max_tokens: int
    max_model_requests: int
    max_active_seconds: int

    def __post_init__(self) -> None:
        for key in _BUDGET_FIELDS:
            exact_integer(getattr(self, key), code="invalid_delegation_budget")

    def payload(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in sorted(_BUDGET_FIELDS)}

    def fits(self, available: DelegationBudget) -> bool:
        if type(available) is not DelegationBudget:
            raise DelegationError("invalid_delegation_budget")
        return all(getattr(self, key) <= getattr(available, key) for key in _BUDGET_FIELDS)


def _budget(raw: object) -> DelegationBudget:
    value = _object(raw, _BUDGET_FIELDS, code="invalid_delegation_budget")
    return DelegationBudget(**value)


def _typed_artifact(raw: dict) -> ArtifactReference:
    try:
        named = parse_input_references([{"ref_key": "delegation", "kind": "artifact", **raw}])
    except WorkflowValidationError as exc:
        raise DelegationError("invalid_delegation_artifact") from exc
    return named[0].reference


@dataclass(frozen=True, slots=True)
class ScopedArtifactReference:
    owner_id: str
    workspace_id: str
    reference: ArtifactReference

    def __post_init__(self) -> None:
        principal_reference(self.owner_id)
        opaque_reference(self.workspace_id)
        ref = self.reference
        if type(ref) is not ArtifactReference or _typed_artifact({
                "artifact_id": ref.artifact_id, "sha256": ref.sha256, "size": ref.size}) != ref:
            raise DelegationError("invalid_delegation_artifact")

    def payload(self) -> dict[str, object]:
        return {"owner_id": self.owner_id, "workspace_id": self.workspace_id,
            "artifact_id": self.reference.artifact_id, "sha256": self.reference.sha256, "size": self.reference.size}


def _artifact(raw: object) -> ScopedArtifactReference:
    value = _object(raw, _ARTIFACT_FIELDS, code="invalid_delegation_artifact")
    reference = _typed_artifact({key: value[key] for key in ("artifact_id", "sha256", "size")})
    return ScopedArtifactReference(value["owner_id"], value["workspace_id"], reference)


def _validate_artifacts(items: object) -> tuple[ScopedArtifactReference, ...]:
    if (type(items) is not tuple or len(items) > MAX_ARTIFACTS
            or any(type(item) is not ScopedArtifactReference for item in items)):
        raise DelegationError("invalid_delegation_artifacts")
    identities = tuple((item.owner_id, item.workspace_id, item.reference.artifact_id) for item in items)
    if len(set(identities)) != len(identities):
        raise DelegationError("invalid_delegation_artifacts")
    return items


def _artifacts(raw: object) -> tuple[ScopedArtifactReference, ...]:
    if type(raw) is not list or len(raw) > MAX_ARTIFACTS:
        raise DelegationError("invalid_delegation_artifacts")
    return _validate_artifacts(tuple(_artifact(item) for item in raw))


@dataclass(frozen=True, slots=True)
class DelegationGrant:
    """Immutable directed grant facts from trusted storage, never tool args."""

    grant_id: str
    owner_id: str
    source_agent_ref: str
    target_agent_ref: str
    workspace_scope: str
    allowed_operation: str
    revision: int
    expires_at: int

    def __post_init__(self) -> None:
        principal_reference(self.owner_id)
        for key in ("grant_id", "source_agent_ref", "target_agent_ref", "workspace_scope"):
            opaque_reference(getattr(self, key))
        if type(self.allowed_operation) is not str or self.allowed_operation != DELEGATE_OPERATION:
            raise DelegationError("invalid_delegation_operation")
        exact_integer(self.revision, minimum=1)
        exact_integer(self.expires_at, minimum=1)

    def payload(self) -> dict[str, object]:
        return {"schema_version": SCHEMA_VERSION, "grant_id": self.grant_id, "owner_id": self.owner_id,
            "source_agent_ref": self.source_agent_ref, "target_agent_ref": self.target_agent_ref,
            "workspace_scope": self.workspace_scope, "allowed_operation": self.allowed_operation,
            "revision": self.revision, "expires_at": self.expires_at}

    @property
    def snapshot(self) -> bytes:
        return canonical_json(self.payload())


@dataclass(frozen=True, slots=True, repr=False)
class DelegationRequest:
    client_token: str
    source_ref: str
    target_ref: str
    parent_task_ref: str
    instruction: str
    artifact_refs: tuple[ScopedArtifactReference, ...]
    max_budget: DelegationBudget

    def __post_init__(self) -> None:
        for key in ("client_token", "source_ref", "target_ref", "parent_task_ref"):
            opaque_reference(getattr(self, key))
        _text(self.instruction)
        _validate_artifacts(self.artifact_refs)
        if type(self.max_budget) is not DelegationBudget or self.max_budget.max_active_seconds < 1:
            raise DelegationError("invalid_delegation_budget")

    def payload(self) -> dict[str, object]:
        return {"client_token": self.client_token, "source_ref": self.source_ref, "target_ref": self.target_ref,
            "parent_task_ref": self.parent_task_ref, "instruction": self.instruction,
            "artifact_refs": [item.payload() for item in self.artifact_refs], "max_budget": self.max_budget.payload()}


def parse_delegation_request(raw: object) -> DelegationRequest:
    value = _object(raw, _REQUEST_FIELDS, code="invalid_delegation_request")
    return DelegationRequest(value["client_token"], value["source_ref"], value["target_ref"], value["parent_task_ref"],
        value["instruction"], _artifacts(value["artifact_refs"]), _budget(value["max_budget"]))


@dataclass(frozen=True, slots=True, repr=False)
class ParentReplyRequest:
    client_token: str
    delegation_ref: str
    text: str
    artifact_refs: tuple[ScopedArtifactReference, ...]

    def __post_init__(self) -> None:
        opaque_reference(self.client_token)
        opaque_reference(self.delegation_ref)
        _text(self.text)
        _validate_artifacts(self.artifact_refs)


def parse_parent_reply(raw: object) -> ParentReplyRequest:
    value = _object(raw, _REPLY_FIELDS, code="invalid_parent_reply")
    return ParentReplyRequest(value["client_token"], value["delegation_ref"], value["text"], _artifacts(value["artifact_refs"]))


@dataclass(frozen=True, slots=True)
class DelegationTraceLink:
    """Observable relationships only; not an authorization or dispatch value."""

    trace_id: str
    parent_ref: str
    operation_ref: str
    session_ref: str | None
    command_id: str | None
    artifact_refs: tuple[ScopedArtifactReference, ...]

    def __post_init__(self) -> None:
        for key in ("trace_id", "parent_ref", "operation_ref"):
            opaque_reference(getattr(self, key))
        for key in ("session_ref", "command_id"):
            value = getattr(self, key)
            if value is not None:
                opaque_reference(value)
        _validate_artifacts(self.artifact_refs)

    def payload(self) -> dict[str, object]:
        return {"trace_id": self.trace_id, "parent_ref": self.parent_ref, "operation_ref": self.operation_ref,
            "session_ref": self.session_ref, "command_id": self.command_id,
            "artifact_refs": [item.payload() for item in self.artifact_refs]}


def parse_trace_link(raw: object) -> DelegationTraceLink:
    value = _object(raw, _TRACE_FIELDS, code="invalid_delegation_trace")
    return DelegationTraceLink(value["trace_id"], value["parent_ref"], value["operation_ref"], value["session_ref"],
        value["command_id"], _artifacts(value["artifact_refs"]))


__all__ = [
    "DELEGATE_OPERATION",
    "MAX_ARTIFACTS",
    "MAX_CHILDREN",
    "MAX_DEPTH",
    "SCHEMA_VERSION",
    "DelegationBudget",
    "DelegationError",
    "DelegationGrant",
    "DelegationRequest",
    "DelegationTraceLink",
    "ParentReplyRequest",
    "ScopedArtifactReference",
    "exact_integer",
    "opaque_reference",
    "parse_delegation_request",
    "parse_parent_reply",
    "parse_trace_link",
    "principal_reference",
]
