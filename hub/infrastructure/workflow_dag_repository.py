"""Durable schema-2 creation and complete bounded read paths.

This repository shares the original Workflow connection, token namespace,
event log, inbox transaction, and scheduler queue. It deliberately has no
dispatch, reservation, readiness, or control methods.
"""
from __future__ import annotations

import hashlib
import sqlite3

from fleet_core.workflow.contract import (
    parse_contract,
    parse_definition,
    rebind_contract,
)
from fleet_core.workflow.dag import WorkflowDagDefinition
from fleet_core.workflow.dag_resolver import validated_dag_definition
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_digest
from hub.domain.workflow_dag_records import (
    DagCreateReceipt,
    WorkflowDagSnapshot,
    WorkflowDagStepPage,
    WorkflowDagStepRecord,
)

from .workflow_repository import WorkflowRepositoryError, _id, _time


class WorkflowDagRepository:
    def __init__(self, repository):
        self.repository = repository

    @staticmethod
    def _definition(value):
        if type(value) is not WorkflowDagDefinition:
            raise WorkflowRepositoryError('invalid_dag_definition')
        try:
            return validated_dag_definition(value)
        except (WorkflowValidationError, AttributeError) as exc:
            raise WorkflowRepositoryError('invalid_dag_definition') from exc

    def create(self, owner, workspace, workflow_id, *, client_token, definition, now, conversation_id=None,
               connection: sqlite3.Connection | None = None):
        repo = self.repository
        owner, workspace, workflow_id, client_token = (_id(item) for item in (owner, workspace, workflow_id, client_token))
        now = _time(now)
        if conversation_id is not None:
            conversation_id = _id(conversation_id)
        definition = self._definition(definition)
        digest = hashlib.sha256(definition.snapshot).hexdigest()
        request_digest = canonical_digest({"workspace_id": workspace, "conversation_id": conversation_id,
                                            "definition_digest": digest})
        # Recover the immutable original receipt before consulting mutable gates
        # or input authority. New artifact authorization performs no database IO.
        if connection is not None:
            raise WorkflowRepositoryError('dag_external_transaction_unsupported')
        with repo.transaction(write=False) as reader:
            previous = self._existing(reader, owner, client_token, workspace, request_digest, definition)
            if previous is not None:
                return previous
        if type(repo.dag_creation_enabled) is not bool:
            raise WorkflowRepositoryError('invalid_dag_creation_gate')
        if not repo.dag_creation_enabled:
            raise WorkflowRepositoryError('dag_creation_disabled')
        from hub.domain.workflow_contract_types import (
            ArtifactReference,
            CodeRevisionReference,
        )
        references = tuple(named for step in definition.steps for named in step.contract.input_refs
            if type(named.reference) in (ArtifactReference, CodeRevisionReference))
        if references:
            authorizer = repo.dag_input_authorizer
            from .workflow_inputs import WorkflowArtifactInputAuthorizer
            if type(authorizer) is not WorkflowArtifactInputAuthorizer:
                raise WorkflowRepositoryError('reference_forbidden')
            authorizer.authorize_references(owner, workspace, references)
        with repo.transaction() as conn:
            from .workflow_schema import inspect_schema
            metadata = inspect_schema(conn)
            previous = self._existing(conn, owner, client_token, workspace, request_digest, definition)
            if previous is not None:
                return previous
            if metadata is None or metadata['minimum_reader_version'] not in (18, 19, 20, 21, 22, 23, 24):
                raise WorkflowRepositoryError('workflow_routing_required')
            if type(repo.dag_creation_enabled) is not bool:
                raise WorkflowRepositoryError('invalid_dag_creation_gate')
            if not repo.dag_creation_enabled:
                raise WorkflowRepositoryError('dag_creation_disabled')
            if metadata['admission_mode'] != 'open':
                raise WorkflowRepositoryError('admission_closed')
            if conversation_id is not None and conn.execute(
                    "SELECT 1 FROM conversations WHERE owner_id=? AND conversation_id=? AND workspace_id=?",
                    (owner, conversation_id, workspace)).fetchone() is None:
                raise WorkflowRepositoryError('reference_forbidden')
            if conn.execute("SELECT 1 FROM workspaces WHERE owner_id=? AND workspace_id=? AND enabled=1",
                            (owner, workspace)).fetchone() is None:
                raise WorkflowRepositoryError('reference_forbidden')
            conn.execute(
                "INSERT INTO workflow_runs(workflow_id,owner_id,workspace_id,conversation_id,client_token,request_digest,"
                "definition_snapshot,definition_digest,workflow_definition_version,acceptance_required,acceptance_state,next_poll_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,2,?,?,?, ?,?)",
                (workflow_id, owner, workspace, conversation_id, client_token, request_digest, definition.snapshot, digest,
                 int(definition.acceptance_required), 'pending' if definition.acceptance_required else 'not_requested', now, now, now),
            )
            for position, step in enumerate(definition.steps):
                conn.execute("INSERT INTO workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation,position,kind,"
                    "contract_snapshot,validation_state,created_at,updated_at) VALUES(?,?,?,?,1,?,?,?,?,?,?)",
                    (owner, workspace, workflow_id, step.step_key, position, step.kind, step.contract.snapshot,
                     'pending' if step.contract.validator_refs else 'not_requested', now, now))
                repo._input_artifacts(conn, owner, workspace, workflow_id, step.step_key, 1, step.contract.input_refs)
            repo._event(conn, owner, workflow_id, 'workflow.created', {'definition_digest': digest, 'workflow_schema_version': 2}, now)
            repo._refresh_owner_queue(conn, owner)
            return repo._get_in_transaction(conn, owner, workflow_id)

    def _existing(self, connection, owner, token, workspace, request_digest, definition):
        from .workflow_schema import inspect_schema
        metadata = inspect_schema(connection)
        if metadata is None or metadata['minimum_reader_version'] not in (18, 19, 20, 21, 22, 23, 24):
            raise WorkflowRepositoryError('workflow_routing_required')
        row = connection.execute("SELECT workflow_id,workspace_id,request_digest,definition_snapshot,definition_digest,"
            "workflow_definition_version FROM workflow_runs WHERE owner_id=? AND client_token=?", (owner, token)).fetchone()
        if row is None:
            return None
        if row['workflow_definition_version'] != 2 or row['request_digest'] != request_digest or row['workspace_id'] != workspace:
            raise WorkflowRepositoryError('idempotency_conflict')
        if bytes(row['definition_snapshot']) != definition.snapshot or row['definition_digest'] != hashlib.sha256(definition.snapshot).hexdigest():
            raise WorkflowRepositoryError('workflow_schema_discriminator')
        return self.repository._get_in_transaction(connection, owner, row['workflow_id'])

    @staticmethod
    def _receipt(connection, owner, client_token):
        from .workflow_schema import inspect_schema
        metadata = inspect_schema(connection)
        if metadata is None or metadata['minimum_reader_version'] not in (18, 19, 20, 21, 22, 23, 24):
            raise WorkflowRepositoryError('workflow_routing_required')
        row = connection.execute("SELECT owner_id,workspace_id,workflow_id,client_token,request_digest,definition_digest,"
            "definition_snapshot,workflow_definition_version,created_at,conversation_id FROM workflow_runs WHERE owner_id=? AND client_token=?",
            (owner, client_token)).fetchone()
        if row is None:
            return None
        try:
            definition = parse_definition(bytes(row['definition_snapshot']))
        except (WorkflowValidationError, TypeError, ValueError):
            raise WorkflowRepositoryError('workflow_schema_discriminator') from None
        if (row['workflow_definition_version'] not in (1, 2)
                or row['workflow_definition_version'] != getattr(definition, 'schema_version', 1)
                or definition.snapshot != bytes(row['definition_snapshot'])
                or hashlib.sha256(definition.snapshot).hexdigest() != row['definition_digest']):
            raise WorkflowRepositoryError('workflow_schema_discriminator')
        if row['workflow_definition_version'] == 1:
            return None
        expected_request = canonical_digest({'workspace_id': row['workspace_id'], 'conversation_id': row['conversation_id'],
            'definition_digest': row['definition_digest']})
        if (row['workflow_definition_version'] != 2 or getattr(definition, 'schema_version', 1) != 2
                or definition.snapshot != bytes(row['definition_snapshot'])
                or row['request_digest'] != expected_request
                or row['owner_id'] != owner or row['client_token'] != client_token
                or hashlib.sha256(definition.snapshot).hexdigest() != row['definition_digest']):
            raise WorkflowRepositoryError('workflow_schema_discriminator')
        return DagCreateReceipt(row['owner_id'], row['workspace_id'], row['workflow_id'], row['client_token'],
            row['request_digest'], row['definition_digest'], row['created_at'])

    def find_create(self, owner, client_token):
        owner, client_token = _id(owner), _id(client_token)
        with self.repository.transaction(write=False) as connection:
            return self._receipt(connection, owner, client_token)

    @staticmethod
    def _field(row, name, index):
        try:
            return row[name]
        except (TypeError, IndexError):
            return row[index]

    @staticmethod
    def _step(row):
        field = WorkflowDagRepository._field
        return WorkflowDagStepRecord(field(row, 'step_key', 0), field(row, 'generation', 1), field(row, 'position', 2),
            field(row, 'kind', 3), field(row, 'state', 4), field(row, 'validation_state', 5),
            field(row, 'reason_code', 6), field(row, 'resolved_digest', 7), bytes(field(row, 'contract_snapshot', 8)),
            field(row, 'active_deadline', 9), field(row, 'wait_deadline', 10))

    @staticmethod
    def _validate_steps(definition, rows, *, current):
        field = WorkflowDagRepository._field
        declared = {item.step_key: (position, item) for position, item in enumerate(definition.steps)}
        if current and (len(rows) != len(declared) or len(rows) > 32):
            raise WorkflowRepositoryError('workflow_dag_step_limit')
        for row in rows:
            key, generation, position = field(row, 'step_key', 0), field(row, 'generation', 1), field(row, 'position', 2)
            kind, contract_snapshot = field(row, 'kind', 3), field(row, 'contract_snapshot', 8)
            expected = declared.get(key)
            if (expected is None or type(generation) is not int or generation < 1
                    or position != expected[0] or kind != expected[1].kind
                    or type(contract_snapshot) not in (bytes, memoryview)):
                raise WorkflowRepositoryError('workflow_dag_step_closure')
            try:
                stored_contract = parse_contract(bytes(contract_snapshot))
                contract_matches_template = (
                    stored_contract.snapshot == bytes(contract_snapshot)
                    and rebind_contract(expected[1].contract, stored_contract.input_refs) == stored_contract
                )
            except (WorkflowValidationError, TypeError, ValueError):
                contract_matches_template = False
            if not contract_matches_template:
                raise WorkflowRepositoryError('workflow_dag_step_closure')
        if current and tuple(field(row, 'step_key', 0) for row in rows) != tuple(declared):
            raise WorkflowRepositoryError('workflow_dag_step_closure')
        return tuple(WorkflowDagRepository._step(row) for row in rows)

    @staticmethod
    def _current_steps(connection, owner, workflow, definition):
        rows = connection.execute("SELECT step_key,generation,position,kind,state,validation_state,reason_code,"
            "resolved_digest,contract_snapshot,active_deadline,wait_deadline FROM workflow_steps "
            "WHERE owner_id=? AND workflow_id=? AND is_current=1 ORDER BY position LIMIT 33", (owner, workflow)).fetchall()
        return WorkflowDagRepository._validate_steps(definition, rows, current=True)

    def snapshot(self, owner, workflow):
        owner, workflow = _id(owner), _id(workflow)
        repo = self.repository
        with repo.transaction(write=False) as connection:
            version = repo._schema_version(connection, owner, workflow)
            if version != 2:
                raise WorkflowRepositoryError('workflow_schema_unsupported')
            run = repo._get_in_transaction(connection, owner, workflow)
            definition = parse_definition(run.definition_snapshot)
            if type(definition) is not WorkflowDagDefinition:
                raise WorkflowRepositoryError('workflow_schema_discriminator')
            steps = self._current_steps(connection, owner, workflow, definition)
            steps = self._attach_facts(connection, owner, workflow, steps)
            event_sequence = connection.execute("SELECT event_sequence FROM workflow_runs WHERE owner_id=? AND workflow_id=?", (owner, workflow)).fetchone()[0]
            admission = connection.execute("SELECT admission_mode FROM workflow_schema_meta WHERE singleton=1").fetchone()[0]
            return WorkflowDagSnapshot(run, definition, steps, event_sequence, admission)

    @staticmethod
    def _attach_facts(connection, owner, workflow, steps):
        evidence = connection.execute("SELECT e.step_key,e.generation,e.evidence_key,e.validator_ref,e.subject_digest,e.result FROM workflow_evidence e "
            "JOIN workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) "
            "WHERE e.owner_id=? AND e.workflow_id=? AND e.is_current=1 AND s.is_current=1 ORDER BY e.step_key,e.generation,e.evidence_key LIMIT 1025", (owner, workflow)).fetchall()
        outputs = connection.execute("SELECT a.step_key,a.generation,a.output_key,a.artifact_id,a.sha256,a.size FROM workflow_artifact_refs a "
            "JOIN workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) "
            "WHERE a.owner_id=? AND a.workflow_id=? AND s.is_current=1 "
            "AND (lower(substr(a.output_key,1,7))='output:' COLLATE BINARY OR typeof(a.output_key)<>'text') "
            "ORDER BY a.step_key,a.generation,a.output_key LIMIT 513", (owner, workflow)).fetchall()
        if len(evidence) > 1024 or len(outputs) > 512:
            raise WorkflowRepositoryError('workflow_dag_fact_limit')
        by_evidence, by_output = {}, {}
        for row in evidence:
            by_evidence.setdefault((row[0], row[1]), []).append(tuple(row[2:]))
        for row in outputs:
            if type(row[2]) is not str or not row[2].startswith('output:'):
                raise WorkflowRepositoryError('workflow_dag_fact_invalid')
            by_output.setdefault((row[0], row[1]), []).append((row[2][7:], *tuple(row[3:])))
        result = []
        for step in steps:
            ev, out = tuple(by_evidence.get((step.step_key, step.generation), ())), tuple(by_output.get((step.step_key, step.generation), ()))
            if len(ev) > 32 or len(out) > 16:
                raise WorkflowRepositoryError('workflow_dag_fact_limit')
            result.append(WorkflowDagStepRecord(step.step_key, step.generation, step.position, step.kind, step.state,
                step.validation_state, step.reason_code, step.resolved_digest, step.contract_snapshot,
                step.active_deadline, step.wait_deadline, ev, out))
        return tuple(result)

    def steps(self, owner, workflow, *, history=False, after=None, limit=32):
        if type(history) is not bool or type(limit) is not int or not 1 <= limit <= 32:
            raise WorkflowRepositoryError('invalid_workflow_dag_page')
        owner, workflow = _id(owner), _id(workflow)
        if after is not None and (type(after) is not tuple or len(after) != 2 or type(after[0]) is not str
                                  or type(after[1]) is not int or after[1] < 1):
            raise WorkflowRepositoryError('invalid_workflow_dag_cursor')
        with self.repository.transaction(write=False) as connection:
            if self.repository._schema_version(connection, owner, workflow) != 2:
                raise WorkflowRepositoryError('workflow_schema_unsupported')
            run = self.repository._get_in_transaction(connection, owner, workflow)
            definition = parse_definition(run.definition_snapshot)
            current = self._current_steps(connection, owner, workflow, definition)
            if not history:
                return WorkflowDagStepPage(current, None)
            predicate = '' if after is None else ' AND (step_key>? OR (step_key=? AND generation>?))'
            params = (owner, workflow) if after is None else (owner, workflow, after[0], after[0], after[1])
            rows = connection.execute("SELECT step_key,generation,position,kind,state,validation_state,reason_code,"
                "resolved_digest,contract_snapshot,active_deadline,wait_deadline FROM workflow_steps "
                "WHERE owner_id=? AND workflow_id=?" + predicate + " ORDER BY step_key,generation LIMIT ?", (*params, limit + 1)).fetchall()
            page = rows[:limit]
            cursor = (page[-1]['step_key'], page[-1]['generation']) if len(rows) > limit else None
            return WorkflowDagStepPage(self._validate_steps(definition, page, current=False), cursor)
