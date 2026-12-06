"""Exact fixed-preset execution contracts; no request-selected policy or I/O."""
from __future__ import annotations

from hub.domain.collaboration_workbench import fixed_workflow_definitions
from hub.domain.workflow_contract import parse_resolved
from hub.domain.workflow_contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    ResolvedContract,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_json import decode_snapshot


def fixed_collaboration_step(resolved: ResolvedContract, template_id: str, step_key: str | None = None) -> bool:
    """Match all static semantics, allowing only concrete declared input values.

    Prior-output provenance is fenced by the original resolver/Workflow store.
    This helper only recognizes the two additional immutable revision-1
    presets, never arbitrary capabilities, objectives, validators or commands.
    """
    if template_id not in ("investigation-plan", "implementation-test") or type(resolved) is not ResolvedContract:
        return False
    try:
        if parse_resolved(resolved.snapshot) != resolved:
            return False
        envelope = decode_snapshot(resolved.snapshot)
        if (envelope["template_id"], envelope["template_revision"]) != (template_id, 1):
            return False
        if step_key is not None and resolved.step_key != step_key:
            return False
        definition = next(item for item in fixed_workflow_definitions() if item.template_id == template_id)
        expected = next((item for item in definition.steps if item.step_key == resolved.step_key), None)
        if expected is None or len(resolved.contract.input_refs) != 1:
            return False
        actual_ref, declared_ref = resolved.contract.input_refs[0], expected.contract.input_refs[0]
        reference_type = ArtifactReference if template_id == "investigation-plan" else CodeRevisionReference
        if actual_ref.ref_key != declared_ref.ref_key or type(actual_ref.reference) is not reference_type:
            return False
        actual, static = decode_snapshot(resolved.contract.snapshot), decode_snapshot(expected.contract.snapshot)
        actual["input_refs"] = static["input_refs"]
        return actual == static
    except (WorkflowValidationError, KeyError, TypeError, ValueError):
        return False


__all__ = ["fixed_collaboration_step"]
