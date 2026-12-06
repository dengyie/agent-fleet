"""Whitelisted DAG operator metadata; no execution or filesystem authority."""
from __future__ import annotations

import re
import sqlite3
from typing import Literal, cast

from hub.application.workflow_operator import (
    WorkflowDagBudgetDTO,
    WorkflowDagDetailDTO,
    WorkflowDagOutputDTO,
    WorkflowDagStepDTO,
    WorkflowDagSummaryDTO,
    WorkflowEventDTO,
    WorkflowEvidenceDTO,
    utc_timestamp,
)
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagStepBudgetFact,
    project_execution_facts,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_json import decode_snapshot
from hub.domain.workflow_records import WorkflowEvent

from .workflow_dag_execution_reader import WorkflowDagExecutionReader
from .workflow_repository import WorkflowRepository, WorkflowRepositoryError

_SAFE = 9007199254740991
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}\Z')
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')
_STATES = frozenset({'pending', 'ready', 'queued', 'dispatching', 'running', 'waiting_node',
    'waiting_external', 'waiting_approval', 'paused', 'cancelling', 'succeeded',
    'failed', 'unknown', 'cancelled', 'not_requested', 'passed', 'inconclusive',
    'accepted', 'rejected', 'reserved', 'settled'})


def _count(value: int | None) -> int | str | None:
    return str(value) if value is not None and value > _SAFE else value


def dag_summary(summary: dict) -> WorkflowDagSummaryDTO:
    """The caller already verified original owner/schema/definition routing."""
    return {**summary, 'workflow_definition_version': 2, 'execution_supported': False,
            'operations_supported': False, 'support_reason_code': 'dag_dispatch_unsupported'}


def _budget(step_key: str, rows: list[DagStepBudgetFact]) -> WorkflowDagBudgetDTO:
    if not rows:
        return {'step_key': step_key, 'generation_count': 0, 'reserved_tokens': None,
            'reserved_requests': None, 'charged_tokens': None, 'charged_requests': None,
            'settlement': 'unavailable', 'cost': None, 'cost_state': 'unknown'}
    def charge(name: str) -> int | str | None:
        values = [getattr(row, name) for row in rows]
        return None if any(value is None for value in values) else _count(sum(values))
    states = {row.settlement for row in rows}
    settlement = 'unknown' if 'unknown' in states else 'reserved' if 'reserved' in states else 'settled'
    return {'step_key': step_key, 'generation_count': len(rows),
        'reserved_tokens': _count(sum(row.reserved_tokens for row in rows)),
        'reserved_requests': _count(sum(row.reserved_requests for row in rows)),
        'charged_tokens': charge('charged_tokens'), 'charged_requests': charge('charged_requests'),
        'settlement': settlement, 'cost': None, 'cost_state': 'unknown'}


def dag_detail(repository: WorkflowRepository, connection: sqlite3.Connection,
               owner: str, workflow: str) -> WorkflowDagDetailDTO:
    facts = WorkflowDagExecutionReader(repository).read(owner, workflow, connection=connection)
    projection = project_execution_facts(facts)
    run, definition = facts.workflow, facts.definition
    summary = dag_summary({'workflow_id': run.workflow_id, 'workspace_id': run.workspace_id,
        'template_id': definition.template_id, 'template_revision': definition.revision,
        'execution_state': projection.execution_state, 'validation_state': projection.validation_state,
        'acceptance_state': run.acceptance_state, 'revision': run.revision,
        'reason_code': projection.reason_code, 'created_at': utc_timestamp(run.created_at),
        'updated_at': utc_timestamp(run.updated_at)})
    outputs: dict[str, list[WorkflowDagOutputDTO]] = {step.step_key: [] for step in facts.steps}
    specs = {(step.step_key, spec.output_key): spec for step in definition.steps for spec in step.contract.output_specs}
    for item in facts.outputs:
        artifact = item.artifact if type(item) is DagArtifactOutputFact else item.publication_artifact
        kind = specs[item.step_key, item.output_key].kind
        outputs[item.step_key].append({'output_key': item.output_key, 'artifact_id': artifact.artifact_id,
            'sha256': artifact.sha256, 'size': artifact.size,
            'kind': cast(Literal['artifact', 'structured', 'code_publication'],
                         'code_publication' if kind == 'code_revision' else kind)})
    evidence: dict[str, list[WorkflowEvidenceDTO]] = {step.step_key: [] for step in facts.steps}
    for item in facts.evidence_headers:
        proof, report = item.evidence, item.report
        evidence[item.step_key].append({'evidence_key': proof.evidence_key,
            'validator_ref': proof.validator_ref, 'subject_digest': proof.subject_digest,
            'source': item.source, 'result': proof.result,
            'report': {'artifact_id': report.artifact_id, 'sha256': report.sha256,
                       'size': report.size, 'content_digest': item.content_digest}})
    verdicts = dict(projection.step_validations)
    steps: list[WorkflowDagStepDTO] = []
    for position, (row, declared) in enumerate(zip(facts.steps, definition.steps)):
        steps.append({'step_key': row.step_key, 'generation': row.generation, 'position': position,
            'kind': row.kind, 'requires': list(declared.requires), 'isolation_mode': declared.isolation.mode,
            'execution_state': row.state, 'validation_state': verdicts[row.step_key],
            'subject_digest': row.subject_digest, 'reason_code': row.reason_code,
            'outputs': outputs[row.step_key], 'evidence': evidence[row.step_key]})
    budgets: dict[str, list[DagStepBudgetFact]] = {step.step_key: [] for step in facts.steps}
    for item in facts.step_budgets:
        budgets[item.step_key].append(item)
    root = facts.root_budget
    return {**summary, 'delivery_state': 'unavailable', 'delivery_digest': None,
        'steps': steps, 'budget': [_budget(step.step_key, budgets[step.step_key]) for step in facts.steps],
        'root_budget': None if root is None else {'max_tokens': root.max_tokens, 'max_requests': root.max_requests,
            'charged_tokens': root.charged_tokens, 'charged_requests': root.charged_requests, 'settlement': root.settlement},
        'cancel_requested': run.cancel_requested, 'pause_requested': run.pause_requested,
        'admission_mode': facts.admission_mode, 'max_parallel': definition.max_parallel,
        'failure_policy': definition.failure_policy, 'event_sequence': facts.event_sequence,
        'ready_steps': list(projection.ready_steps), 'active_steps': list(projection.active_steps),
        'required_outputs_ready': projection.required_outputs_ready, 'all_steps_succeeded': projection.all_steps_succeeded}


def _identifier(value: object) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def dag_event(event: WorkflowEvent) -> WorkflowEventDTO:
    if (type(event) is not WorkflowEvent or type(event.sequence) is not int or not 1 <= event.sequence <= _SAFE
            or not _identifier(event.kind) or type(event.payload) is not bytes or len(event.payload) > 16384
            or type(event.created_at) not in (int, float) or not 0 <= event.created_at <= 253402300799):
        raise WorkflowRepositoryError('dag_operator_events_invalid')
    try:
        value = decode_snapshot(event.payload)
    except WorkflowValidationError as exc:
        raise WorkflowRepositoryError('dag_operator_events_invalid') from exc
    public: dict[str, object] = {}
    for key, item in value.items():
        if key in {'definition_digest', 'resolved_digest', 'subject_digest', 'delivery_digest'}:
            if type(item) is str and _DIGEST.fullmatch(item):
                public[key] = item
        elif key in {'execution_state', 'validation_state', 'state', 'decision', 'result', 'settlement'}:
            if type(item) is str and item in _STATES:
                public[key] = item
        elif key in {'step_key', 'evidence_key', 'reason_code', 'reason', 'action', 'evidence_source'}:
            if _identifier(item):
                public[key] = item
        elif key == 'generation':
            if type(item) is int and 1 <= item <= _SAFE:
                public[key] = item
        elif key == 'unknown_execution':
            if type(item) is bool:
                public[key] = item
        elif key == 'output_keys':
            if type(item) is list and len(item) <= 16 and all(_identifier(part) for part in item):
                public[key] = list(item)
        elif key == 'generations':
            if (type(item) is list and len(item) <= 32 and all(type(part) is list and len(part) == 2
                    and _identifier(part[0]) and type(part[1]) is int and 1 <= part[1] <= _SAFE for part in item)):
                public[key] = [list(part) for part in item]
        elif key in {'tokens', 'requests'} and type(item) is int and 0 <= item <= _SAFE:
            public['charged_tokens' if key == 'tokens' else 'charged_requests'] = item
    return {'sequence': event.sequence, 'kind': event.kind, 'payload': public,
            'created_at': utc_timestamp(event.created_at)}
