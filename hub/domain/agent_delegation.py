"""Pure delegation decisions over source-owned, authenticated Hub facts.

No constructor authenticates its caller. Composition must obtain these trusted
values from the original Task/session/profile authority and must never unpack
HTTP or model dictionaries into them. Repositories repeat these checks from
current rows in the original transaction; this module reserves no budget,
increments no child count, writes no trace, and sends no command.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from fleet_core.delegation import (
    DELEGATE_OPERATION,
    MAX_CHILDREN,
    MAX_DEPTH,
    DelegationBudget,
    DelegationError,
    DelegationGrant,
    DelegationRequest,
    ParentReplyRequest,
    ScopedArtifactReference,
    exact_integer,
    opaque_reference,
    principal_reference,
)
from fleet_core.workflow.identity import canonical_digest

_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


@dataclass(frozen=True, slots=True, repr=False)
class TrustedDelegationContext:
    """Internal source-reader result; there is intentionally no body parser."""

    owner_id: str
    source_agent_ref: str
    workspace_id: str
    parent_task_ref: str
    trace_id: str
    agent_path: tuple[str, ...]
    source_authority_revision: int
    trace_children: int
    parent_cancelled: bool
    budget_available: DelegationBudget
    source_authorized: bool

    def __post_init__(self) -> None:
        principal_reference(self.owner_id)
        for key in ("source_agent_ref", "workspace_id", "parent_task_ref", "trace_id"):
            opaque_reference(getattr(self, key), code="invalid_trusted_delegation_context")
        if (type(self.agent_path) is not tuple or not 1 <= len(self.agent_path) <= MAX_DEPTH + 1
                or self.agent_path[-1] != self.source_agent_ref
                or any(type(item) is not str for item in self.agent_path)
                or len(set(self.agent_path)) != len(self.agent_path)
                or type(self.parent_cancelled) is not bool or type(self.source_authorized) is not bool
                or type(self.budget_available) is not DelegationBudget):
            raise DelegationError("invalid_trusted_delegation_context")
        for item in self.agent_path:
            opaque_reference(item, code="invalid_trusted_delegation_context")
        exact_integer(self.source_authority_revision, minimum=1, code="invalid_trusted_delegation_context")
        exact_integer(self.trace_children, code="invalid_trusted_delegation_context")
        if self.trace_children > MAX_CHILDREN:
            raise DelegationError("invalid_trusted_delegation_context")


@dataclass(frozen=True, slots=True)
class RegisteredDelegationTarget:
    """Target identity from a trusted registration, never launch arguments."""

    agent_ref: str
    owner_id: str
    workspace_id: str
    kind: str
    authority_revision: int

    def __post_init__(self) -> None:
        principal_reference(self.owner_id)
        opaque_reference(self.agent_ref)
        opaque_reference(self.workspace_id)
        exact_integer(self.authority_revision, minimum=1)
        if type(self.kind) is not str or self.kind not in ("task", "native"):
            raise DelegationError("invalid_delegation_target")


def _channel(target: RegisteredDelegationTarget) -> str:
    # Native delegation means a queued follow-up, never a direct steer or a
    # second runtime lane. The original Q/N owner alone may execute this label.
    return "prompt_queue" if target.kind == "native" else "task"


def _operation_ref(request: DelegationRequest, owner_id: str) -> str:
    return "agd_" + canonical_digest({"owner_id": owner_id, "source_ref": request.source_ref,
        "parent_task_ref": request.parent_task_ref, "client_token": request.client_token})


def _request_digest(request: DelegationRequest, grant: DelegationGrant) -> str:
    return canonical_digest({"owner_id": grant.owner_id, "workspace_id": grant.workspace_scope,
        "request": request.payload()})


@dataclass(frozen=True, slots=True, repr=False)
class DelegationAdmission:
    """A frozen pure decision; not a permit, reservation or execution receipt."""

    request: DelegationRequest
    grant: DelegationGrant
    effective_budget: DelegationBudget
    trace_id: str
    path: tuple[str, ...]
    source_authority_revision: int
    target_authority_revision: int
    delivery_channel: str
    operation_ref: str
    request_digest: str

    def __post_init__(self) -> None:
        if (type(self.request) is not DelegationRequest or type(self.grant) is not DelegationGrant
                or type(self.effective_budget) is not DelegationBudget
                or self.effective_budget != self.request.max_budget
                or type(self.path) is not tuple or not 2 <= len(self.path) <= MAX_DEPTH + 1
                or type(self.delivery_channel) is not str or self.delivery_channel not in ("task", "prompt_queue")
                or type(self.request_digest) is not str or _DIGEST.fullmatch(self.request_digest) is None):
            raise DelegationError("invalid_delegation_admission")
        for item in self.path:
            opaque_reference(item)
        if (len(set(self.path)) != len(self.path) or self.path[-2:] != (self.request.source_ref, self.request.target_ref)
                or self.operation_ref != _operation_ref(self.request, self.grant.owner_id)
                or self.request_digest != _request_digest(self.request, self.grant)
                or (self.grant.source_agent_ref, self.grant.target_agent_ref) != (
                    self.request.source_ref, self.request.target_ref)):
            raise DelegationError("invalid_delegation_admission")
        opaque_reference(self.trace_id)
        exact_integer(self.source_authority_revision, minimum=1)
        exact_integer(self.target_authority_revision, minimum=1)


def _trusted_values(request: DelegationRequest, context: TrustedDelegationContext,
                    target: RegisteredDelegationTarget, grant: DelegationGrant,
                    revoked: bool, now: int) -> None:
    if type(context) is not TrustedDelegationContext:
        raise DelegationError("invalid_trusted_delegation_context")
    if type(request) is not DelegationRequest:
        raise DelegationError("invalid_delegation_request")
    if type(target) is not RegisteredDelegationTarget or type(grant) is not DelegationGrant or type(revoked) is not bool:
        raise DelegationError("invalid_delegation_authority")
    exact_integer(now, code="invalid_delegation_time")


def _artifact_scope(artifacts: tuple[ScopedArtifactReference, ...], context: TrustedDelegationContext) -> None:
    if any((item.owner_id, item.workspace_id) != (context.owner_id, context.workspace_id) for item in artifacts):
        raise DelegationError("artifact_forbidden")


def _current_authority(request: DelegationRequest, context: TrustedDelegationContext,
                       target: RegisteredDelegationTarget, grant: DelegationGrant,
                       revoked: bool, now: int) -> None:
    _trusted_values(request, context, target, grant, revoked, now)
    if (context.source_authorized is not True
            or (request.source_ref, request.parent_task_ref) != (context.source_agent_ref, context.parent_task_ref)
            or (target.owner_id, target.workspace_id, target.agent_ref) != (
                context.owner_id, context.workspace_id, request.target_ref)
            or (grant.owner_id, grant.workspace_scope, grant.source_agent_ref, grant.target_agent_ref, grant.allowed_operation) != (
                context.owner_id, context.workspace_id, context.source_agent_ref, target.agent_ref, DELEGATE_OPERATION)):
        raise DelegationError("delegation_forbidden")
    if revoked:
        raise DelegationError("delegation_revoked")
    if now >= grant.expires_at:
        raise DelegationError("delegation_grant_expired")
    if context.parent_cancelled:
        raise DelegationError("delegation_parent_cancelled")
    _artifact_scope(request.artifact_refs, context)


def authorize_delegation(request: DelegationRequest, *, context: TrustedDelegationContext,
                         target: RegisteredDelegationTarget, grant: DelegationGrant,
                         revoked: bool, now: int) -> DelegationAdmission:
    """Decide a new child from trusted snapshots; perform no reservation or I/O."""
    _current_authority(request, context, target, grant, revoked, now)
    if len(context.agent_path) > MAX_DEPTH:
        raise DelegationError("delegation_depth_exceeded")
    if target.agent_ref in context.agent_path:
        raise DelegationError("delegation_cycle")
    if context.trace_children >= MAX_CHILDREN:
        raise DelegationError("delegation_children_exceeded")
    if not request.max_budget.fits(context.budget_available):
        raise DelegationError("delegation_budget_exceeded")
    return DelegationAdmission(request, grant, request.max_budget, context.trace_id,
        (*context.agent_path, target.agent_ref), context.source_authority_revision, target.authority_revision,
        _channel(target), _operation_ref(request, context.owner_id), _request_digest(request, grant))


def revalidate_delegation(admission: DelegationAdmission, *, context: TrustedDelegationContext,
                          target: RegisteredDelegationTarget, current_grant: DelegationGrant,
                          revoked: bool, now: int) -> None:
    """Recheck frozen authority before dispatch; do not reserve or charge again."""
    if type(admission) is not DelegationAdmission:
        raise DelegationError("invalid_delegation_admission")
    _current_authority(admission.request, context, target, current_grant, revoked, now)
    if (current_grant != admission.grant or context.trace_id != admission.trace_id
            or (*context.agent_path, target.agent_ref) != admission.path
            or context.source_authority_revision != admission.source_authority_revision
            or target.authority_revision != admission.target_authority_revision
            or _channel(target) != admission.delivery_channel):
        raise DelegationError("delegation_authority_changed")


@dataclass(frozen=True, slots=True)
class ParentReplyBinding:
    """Original parent/child relationship from trusted persistent authority."""

    delegation_ref: str
    owner_id: str
    workspace_id: str
    parent_task_ref: str
    child_task_ref: str
    parent_agent_ref: str
    child_agent_ref: str
    trace_id: str
    parent_cancelled: bool

    def __post_init__(self) -> None:
        principal_reference(self.owner_id)
        for key in ("delegation_ref", "workspace_id", "parent_task_ref", "child_task_ref",
                "parent_agent_ref", "child_agent_ref", "trace_id"):
            opaque_reference(getattr(self, key))
        if (type(self.parent_cancelled) is not bool or self.parent_task_ref == self.child_task_ref
                or self.parent_agent_ref == self.child_agent_ref):
            raise DelegationError("invalid_parent_reply_binding")


@dataclass(frozen=True, slots=True)
class ParentReplyDestination:
    """Dedicated return address only; contains no reverse grant or operation."""

    owner_id: str
    workspace_id: str
    parent_task_ref: str
    parent_agent_ref: str
    delegation_ref: str


def authorize_parent_reply(request: ParentReplyRequest, *, context: TrustedDelegationContext,
                           binding: ParentReplyBinding) -> ParentReplyDestination:
    if type(context) is not TrustedDelegationContext:
        raise DelegationError("invalid_trusted_delegation_context")
    if type(request) is not ParentReplyRequest or type(binding) is not ParentReplyBinding:
        raise DelegationError("invalid_parent_reply")
    if (context.source_authorized is not True
            or (context.owner_id, context.workspace_id, context.source_agent_ref, context.parent_task_ref, context.trace_id) != (
                binding.owner_id, binding.workspace_id, binding.child_agent_ref, binding.child_task_ref, binding.trace_id)
            or request.delegation_ref != binding.delegation_ref
            or len(context.agent_path) < 2
            or context.agent_path[-2:] != (binding.parent_agent_ref, binding.child_agent_ref)):
        raise DelegationError("delegation_forbidden")
    if context.parent_cancelled or binding.parent_cancelled:
        raise DelegationError("delegation_parent_cancelled")
    _artifact_scope(request.artifact_refs, context)
    return ParentReplyDestination(binding.owner_id, binding.workspace_id, binding.parent_task_ref,
        binding.parent_agent_ref, binding.delegation_ref)


__all__ = [
    "DelegationAdmission", "ParentReplyBinding", "ParentReplyDestination", "RegisteredDelegationTarget",
    "TrustedDelegationContext", "authorize_delegation", "authorize_parent_reply", "revalidate_delegation",
]
