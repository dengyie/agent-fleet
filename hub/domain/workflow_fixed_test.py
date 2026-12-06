"""Pure structural facts for a future prepared/admitted DAG context split.

These DTOs are deliberately not readers or grants. They validate that a
caller-provided admitted context is accompanied by a complete set of named,
scope-matched identity links before a separate candidate can be checked. The
links still require verification against the original SQLite/Commands/source
authorities by a future same-connection reader; this module cannot establish
that they came from storage or were authenticated.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.dag_fixed_test_contract import DagAdmittedTestContext
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import (
    canonical_json,
    digest_value,
    dispatch_token,
    validate_reference,
)
from hub.domain.workflow_dag_execution_facts import DagExecutionFacts
from hub.domain.workflow_dag_preparation import (
    DagPreparationCandidate,
    validate_preparation_candidate,
)

MAX_ADMITTED_HISTORY = 32
_LINK_KINDS = (
    "capability_binding",
    "capability_reservation",
    "child_budget",
    "command",
    "dispatch",
    "fixed_context",
    "source_receipt",
    "writer_lease",
)
AuthorityKind = Literal[
    "capability_binding",
    "capability_reservation",
    "child_budget",
    "command",
    "dispatch",
    "fixed_context",
    "source_receipt",
    "writer_lease",
]


@dataclass(frozen=True, slots=True)
class DagFixedTestAuthorityLink:
    """One normalized identity edge; it is not authenticated storage evidence."""

    kind: AuthorityKind
    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    identity: str
    snapshot_digest: str


@dataclass(frozen=True, slots=True)
class DagFixedTestAdmittedHistory:
    """A caller-supplied context/link bundle for structural validation only."""

    context: DagAdmittedTestContext
    root_budget_digest: str
    links: tuple[DagFixedTestAuthorityLink, ...]


def _invalid(code: str = "dag_fixed_test_admitted_history_unclosed") -> WorkflowValidationError:
    return WorkflowValidationError(code)


def _link_identity(kind: str, context: DagAdmittedTestContext) -> tuple[str, str]:
    command_id = remote_test_command_id(context.dispatch_token)
    identities = {
        "capability_binding": (context.binding_digest, context.binding_digest),
        "capability_reservation": (context.node_id, context.binding_digest),
        "child_budget": (
            hashlib.sha256(canonical_json({
                "owner_id": context.owner_id,
                "workspace_id": context.workspace_id,
                "workflow_id": context.workflow_id,
                "step_key": context.step_key,
                "generation": context.generation,
            })).hexdigest(),
            context.resolved_digest,
        ),
        "command": (command_id, context.binding_digest),
        "dispatch": (context.dispatch_token, context.dispatch_payload_hash),
        "fixed_context": (context.context_digest, context.context_digest),
        "source_receipt": (
            context.source_input.receive_receipt.grant_id,
            context.source_input.reference.source_bundle.sha256,
        ),
        "writer_lease": (context.physical_resource_key, context.physical_resource_key),
    }
    return identities[kind]


def _root_identity_digest(facts: DagExecutionFacts) -> str:
    return hashlib.sha256(canonical_json({
        "owner_id": facts.scope.owner_id,
        "workspace_id": facts.scope.workspace_id,
        "workflow_id": facts.scope.workflow_id,
        "max_tokens": facts.definition.budget.max_tokens,
        "max_requests": facts.definition.budget.max_model_requests,
    })).hexdigest()


def _validate_history(value: object, facts: DagExecutionFacts) -> DagFixedTestAdmittedHistory:
    if type(value) is not DagFixedTestAdmittedHistory:
        raise _invalid()
    context = value.context
    if type(context) is not DagAdmittedTestContext:
        raise _invalid()
    # Reparse the canonical representation to reject forged/mutated slotted
    # instances before relying on their cross-links.
    try:
        reparsed = DagAdmittedTestContext.parse(context.canonical_bytes)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise _invalid() from exc
    if reparsed != context:
        raise _invalid()
    scope = facts.scope
    current_rows = {row.step_key: row for row in facts.steps}
    current_step = current_rows.get(context.step_key)
    if ((context.owner_id, context.workspace_id, context.workflow_id,
         context.definition_digest) !=
            (scope.owner_id, scope.workspace_id, scope.workflow_id, scope.definition_digest)
            or current_step is None or context.generation > current_step.generation
            or type(context.workflow_revision) is not int
            or not 1 <= context.workflow_revision <= scope.workflow_revision
            or context.dispatch_token != dispatch_token(
                scope.owner_id, scope.workflow_id, context.step_key, context.generation)):
        raise _invalid("dag_fixed_test_admitted_history_scope_conflict")
    try:
        digest_value(value.root_budget_digest)
    except WorkflowValidationError as exc:
        raise _invalid() from exc
    if value.root_budget_digest != _root_identity_digest(facts):
        raise _invalid("dag_fixed_test_admitted_history_link_conflict")
    if type(value.links) is not tuple or len(value.links) != len(_LINK_KINDS):
        raise _invalid()
    observed: list[str] = []
    for link in value.links:
        if type(link) is not DagFixedTestAuthorityLink:
            raise _invalid()
        if (type(link.kind) is not str or link.kind not in _LINK_KINDS
                or (link.owner_id, link.workspace_id, link.workflow_id, link.step_key, link.generation)
                != (context.owner_id, context.workspace_id, context.workflow_id,
                    context.step_key, context.generation)
                or type(link.generation) is not int or link.generation < 1):
            raise _invalid("dag_fixed_test_admitted_history_scope_conflict")
        try:
            for item in (link.owner_id, link.workspace_id, link.workflow_id,
                         link.step_key, link.identity):
                validate_reference(item)
            digest_value(link.snapshot_digest)
        except WorkflowValidationError as exc:
            raise _invalid() from exc
        if (link.identity, link.snapshot_digest) != _link_identity(link.kind, context):
            raise _invalid("dag_fixed_test_admitted_history_link_conflict")
        observed.append(link.kind)
    if tuple(observed) != _LINK_KINDS:
        raise _invalid()
    return value


def validate_preparation_candidate_with_structural_admitted_history(
    candidate: DagPreparationCandidate,
    current: DagExecutionFacts,
    *,
    admitted_history: tuple[DagFixedTestAdmittedHistory, ...],
) -> DagPreparationCandidate:
    """Validate a candidate beside explicit history DTOs without granting execution.

    ``current`` must still be the prepared-only candidate snapshot accepted by
    the original reader20 validator. This function does not relax its zero
    footprint rule and does not itself prove the supplied history links against
    SQLite, credentials, Command receipts, or ArtifactStore. Until an original
    same-connection reader supplies and rechecks those facts, callers must not
    use this structural result to write preparation state.
    """
    if type(admitted_history) is not tuple or len(admitted_history) > MAX_ADMITTED_HISTORY:
        raise _invalid("dag_fixed_test_admitted_history_limit")
    identities: list[tuple[str, int]] = []
    for item in admitted_history:
        validated = _validate_history(item, current)
        identity = (validated.context.step_key, validated.context.generation)
        if identity == (candidate.consumer.step_key, candidate.consumer.generation):
            raise _invalid("dag_fixed_test_admitted_candidate_conflict")
        identities.append(identity)
    if identities != sorted(set(identities)):
        raise _invalid("dag_fixed_test_admitted_history_order")
    # The legacy candidate path remains authoritative for the actual candidate
    # and retains its root/footprint-zero behavior.
    return validate_preparation_candidate(candidate, current)


__all__ = [
    "MAX_ADMITTED_HISTORY",
    "DagFixedTestAdmittedHistory",
    "DagFixedTestAuthorityLink",
    "validate_preparation_candidate_with_structural_admitted_history",
]
