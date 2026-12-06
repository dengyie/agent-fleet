"""Immutable durable schema-2 workflow read models.

These types are intentionally separate from the schema-1 WorkflowSnapshot so
linear projection and execution APIs cannot consume DAG records accidentally.
"""
from __future__ import annotations

from dataclasses import dataclass

from fleet_core.workflow.dag import WorkflowDagDefinition

from .workflow_records import WorkflowRecord


@dataclass(frozen=True, slots=True)
class DagCreateReceipt:
    owner_id: str
    workspace_id: str
    workflow_id: str
    client_token: str
    request_digest: str
    definition_digest: str
    created_at: float


@dataclass(frozen=True, slots=True)
class WorkflowDagStepRecord:
    step_key: str
    generation: int
    position: int
    kind: str
    state: str
    validation_state: str
    reason_code: str | None
    resolved_digest: str | None
    contract_snapshot: bytes
    active_deadline: float | None = None
    wait_deadline: float | None = None
    evidence: tuple[tuple[str, str, str, str], ...] = ()
    outputs: tuple[tuple[str, str, str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class WorkflowDagSnapshot:
    workflow: WorkflowRecord
    definition: WorkflowDagDefinition
    steps: tuple[WorkflowDagStepRecord, ...]
    event_sequence: int
    admission_mode: str


@dataclass(frozen=True, slots=True)
class WorkflowDagStepPage:
    steps: tuple[WorkflowDagStepRecord, ...]
    next_cursor: tuple[str, int] | None
