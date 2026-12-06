"""Preparation metadata participates in the original fenced SQLite writer."""
from __future__ import annotations

import sqlite3
from dataclasses import replace

from fleet_core.artifact_receive import artifact_inputs
from fleet_core.workflow.contract import parse_contract, parse_resolved
from fleet_core.workflow.dag_resolver import _typed_equal
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_dag_execution_facts import project_execution_facts
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_dag_preparation import (
    DagPreparationCandidate,
    DagPreparationResult,
    DagPreparedCodeMaterial,
    validate_live_preparation,
    validate_preparation_candidate,
)
from hub.domain.workflow_records import CoordinatorClaim, WorkflowRecord

from .workflow_dag_execution_reader import WorkflowDagExecutionReader
from .workflow_dag_preparation_reader import WorkflowDagPreparationReader
from .workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
    _id,
    _integer,
    _time,
)

_FOOTPRINT_TABLES = ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                     'capability_step_bindings', 'workflow_dag_writer_leases')
_DEFER_REASONS = frozenset({
    'input_receipt_required', 'input_alias_unregistered', 'receive_node_unavailable',
    'capability_unavailable', 'executor_unavailable', 'step_registration_missing',
    'registration_conflict', 'input_resolution_required', 'context_resolution_required',
    'source_unavailable', 'output_unavailable', 'reference_forbidden',
})


class WorkflowDagPreparationRepository:
    """No connection, claim, artifact IO, capability or execution authority."""

    def __init__(self, repository: WorkflowRepository) -> None:
        self.repository = repository

    def _gate(self) -> None:
        if self.repository.dag_preparation_enabled is not True:
            raise WorkflowRepositoryError('dag_preparation_disabled')

    def _fence(self, connection, claim, *, expected_revision, now):
        self._gate()
        row = self.repository._fenced(connection, claim, now, expected_revision, workflow_schema_version=2)
        self.repository._creation_open(connection, row, workflow_schema_version=2)
        return row

    def _current(self, connection, claim):
        return WorkflowDagExecutionReader(self.repository).read(claim.owner_id, claim.workflow_id,
                                                               connection=connection)

    @staticmethod
    def _consumer(current, step_key, generation):
        _id(step_key)
        _integer(generation)
        row = next((item for item in current.steps if item.step_key == step_key), None)
        if row is None or row.generation != generation:
            raise WorkflowRepositoryError('dag_generation_conflict')
        if (row.state not in {'pending', 'waiting_node', 'ready'} or row.dispatch_stage is not None
                or row.active_deadline is not None or row.subject_digest is not None
                or row.output_keys or row.evidence):
            raise WorkflowRepositoryError('step_not_pending')
        return row

    @staticmethod
    def _no_execution(connection, claim, step_key, generation, *, allow_root_budget=False,
                      expected_revision=None, repository=None):
        parameters = (claim.owner_id, claim.workflow_id, step_key, generation)
        for table in _FOOTPRINT_TABLES:
            if (connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                    and connection.execute('SELECT 1 FROM ' + table + ' WHERE owner_id=? AND workflow_id=? '
                        'AND step_key=? AND generation=? LIMIT 1', parameters).fetchone()):
                raise WorkflowRepositoryError('dag_preparation_facts_invalid')
        root = connection.execute(
            'SELECT 1 FROM workflow_dag_root_reservations WHERE owner_id=? AND workflow_id=? LIMIT 1',
            parameters[:2]).fetchone()
        if root and not allow_root_budget:
            raise WorkflowRepositoryError('dag_preparation_facts_invalid')
        if root:
            from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
            try:
                verify_sequential_history_in_writer(connection, repository=repository,
                    owner_id=claim.owner_id, workspace_id=claim.workspace_id,
                    workflow_id=claim.workflow_id, expected_revision=expected_revision,
                    selected=(step_key, generation))
            except WorkflowPersistenceError as exc:
                raise WorkflowRepositoryError('dag_preparation_facts_invalid') from exc

    def _history(self, connection, claim, current, step_key, generation, *, now,
                 code_materials: tuple[DagPreparedCodeMaterial, ...] = (), metadata_only: bool = False):
        try:
            if metadata_only:
                # Metadata-only reads are reserved for terminal expiry paths;
                # they prove the retained generation shape without requiring
                # envelope bytes that are intentionally no longer available.
                history = WorkflowDagPreparationReader(self.repository).read_metadata(
                    claim.owner_id, claim.workflow_id, step_key=step_key, generation=generation,
                    connection=connection)
            else:
                history = WorkflowDagPreparationReader(self.repository).read(claim.owner_id, claim.workflow_id,
                    step_key=step_key, generation=generation, connection=connection,
                    code_materials=code_materials)
                validate_live_preparation(history, current, now=now, code_materials=code_materials,
                    allow_root_budget=current.root_budget is not None)
        except WorkflowValidationError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        return history

    def freeze(self, connection: sqlite3.Connection, claim: CoordinatorClaim, *,
               candidate: DagPreparationCandidate, expected_revision: int, now: float,
               inputs_pending: bool,
               code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> WorkflowRecord:
        now = _time(now)
        self._fence(connection, claim, expected_revision=expected_revision, now=now)
        current = self._current(connection, claim)
        try:
            allow_root = current.root_budget is not None
            validate_preparation_candidate(candidate, current, allow_root_budget=allow_root)
        except WorkflowValidationError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        if code_materials and code_materials != candidate.code_materials:
            raise WorkflowRepositoryError('dag_code_publication_invalid')
        code_materials = candidate.code_materials
        ref = candidate.consumer
        consumer = self._consumer(current, ref.step_key, ref.generation)
        self._no_execution(connection, claim, ref.step_key, ref.generation,
            allow_root_budget=allow_root, expected_revision=expected_revision,
            repository=self.repository)
        resolved = candidate.resolution.resolved
        inputs = artifact_inputs(resolved)
        if type(inputs_pending) is not bool or (inputs_pending and (not inputs or candidate.input_target is None)):
            raise WorkflowRepositoryError('invalid_input_target')
        if consumer.wait_deadline is not None and consumer.wait_deadline <= now:
            raise WorkflowRepositoryError('wait_deadline_exceeded')
        if consumer.resolved_snapshot is not None:
            history = self._history(connection, claim, current, ref.step_key, ref.generation, now=now,
                                     code_materials=code_materials)
            if not _typed_equal(tuple(edge.producer for edge in history.edges), candidate.ancestors):
                raise WorkflowRepositoryError('dag_generation_conflict')
            return current.workflow
        params = (claim.owner_id, claim.workflow_id, ref.step_key, ref.generation)
        if connection.execute('SELECT 1 FROM workflow_dag_edges WHERE owner_id=? AND workflow_id=? '
                              'AND consumer_step=? AND consumer_generation=? LIMIT 1', params).fetchone():
            raise WorkflowRepositoryError('dag_preparation_facts_invalid')
        expected = {'input:' + key: (artifact.artifact_id, artifact.sha256, artifact.size) for key, artifact in inputs}
        rows = connection.execute('SELECT workspace_id,output_key,artifact_id,sha256,size FROM workflow_artifact_refs '
            'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? LIMIT 33', params).fetchall()
        if len(rows) > 32 or any(row['workspace_id'] != claim.workspace_id
            or expected.get(row['output_key']) != (row['artifact_id'], row['sha256'], row['size']) for row in rows):
            raise WorkflowRepositoryError('artifact_reference_conflict')
        if inputs and candidate.input_target is not None and not inputs_pending:
            raise WorkflowRepositoryError('input_receipt_required')
        for ancestor in candidate.ancestors:
            connection.execute('INSERT INTO workflow_dag_edges VALUES(?,?,?,?,?,?,?,?)',
                (claim.owner_id, claim.workspace_id, claim.workflow_id, ref.step_key, ref.generation,
                 ancestor.step_key, ancestor.generation, candidate.definition_digest))
        state = 'waiting_node' if inputs_pending else 'ready'
        deadline = consumer.wait_deadline if consumer.wait_deadline is not None else _time(
            now + resolved.contract.budget.max_wait_seconds)
        connection.execute('UPDATE workflow_steps SET state=?,reason_code=?,target_key=?,resolved_snapshot=?,resolved_digest=?,'
            'coordinator_epoch=?,updated_at=?,wait_deadline=? WHERE owner_id=? AND workspace_id=? AND workflow_id=? '
            'AND step_key=? AND generation=? AND is_current=1',
            (state, 'inputs_receiving' if inputs_pending else None, candidate.input_target, resolved.snapshot,
             resolved.digest, claim.epoch, now, deadline, claim.owner_id, claim.workspace_id, claim.workflow_id,
             ref.step_key, ref.generation))
        self.repository._input_artifacts(connection, claim.owner_id, claim.workspace_id, claim.workflow_id,
            ref.step_key, ref.generation, resolved.contract.input_refs)
        self._touch(connection, claim, now)
        self.repository._event(connection, claim.owner_id, claim.workflow_id,
            'step.inputs_receiving' if inputs_pending else 'step.ready',
            {'step_key': ref.step_key, 'generation': ref.generation, 'resolved_digest': resolved.digest,
             **({'target_key': candidate.input_target} if inputs_pending else {})}, now,
            state_changes=((ref.step_key, ref.generation, consumer.state),))
        # The same exact historical validator is used by receives and backup.
        current = self._current(connection, claim)
        # _touch increments workflow_revision.  The material was read against
        # the pre-write scope; project only that transient scope field for the
        # post-write historical validation and retain every producer/output
        # identity and byte unchanged.
        current_scope_revision = current.scope.workflow_revision
        post_write_materials = tuple(
            replace(item, scope=replace(item.scope, workflow_revision=current_scope_revision))
            for item in code_materials
        )
        self._history(connection, claim, current, ref.step_key, ref.generation, now=now,
                      code_materials=post_write_materials)
        return current.workflow

    def _touch(self, connection, claim, now):
        current = self._current(connection, claim)
        projection = project_execution_facts(current)
        connection.execute('UPDATE workflow_runs SET execution_state=?,validation_state=?,reason_code=?,'
            'revision=revision+1,updated_at=? WHERE owner_id=? AND workflow_id=?',
            (projection.execution_state, projection.validation_state, projection.reason_code, now,
             claim.owner_id, claim.workflow_id))

    @staticmethod
    def _result(current, consumer, *, changed):
        from hub.domain.workflow_dag_preparation import DagGenerationRef
        return DagPreparationResult(DagGenerationRef(current.scope.owner_id, current.scope.workspace_id,
            current.scope.workflow_id, consumer.step_key, consumer.generation), current.scope.workflow_revision,
            consumer.resolved_digest, consumer.state, changed)

    def mark_ready(self, claim: CoordinatorClaim, *, step_key: str, generation: int,
                   expected_revision: int, now: float,
                   code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> DagPreparationResult:
        now = _time(now)
        self._gate()
        with self.repository.transaction() as connection:
            self._fence(connection, claim, expected_revision=expected_revision, now=now)
            current = self._current(connection, claim)
            consumer = self._consumer(current, step_key, generation)
            self._no_execution(connection, claim, step_key, generation,
                allow_root_budget=current.root_budget is not None,
                expected_revision=expected_revision, repository=self.repository)
            self._history(connection, claim, current, step_key, generation, now=now,
                          code_materials=code_materials)
            resolved = parse_resolved(consumer.resolved_snapshot)
            if consumer.target_key is not None:
                from .artifact_input_repository import node_input_receipts_ready
                if not node_input_receipts_ready(connection, owner=claim.owner_id, workflow=claim.workflow_id,
                    generation=generation, resolved=resolved, target=consumer.target_key,
                    public_key=self.repository.artifact_input_public_key, now=now,
                    code_materials=code_materials):
                    raise WorkflowRepositoryError('input_receipt_required')
            if consumer.state == 'ready':
                return self._result(current, consumer, changed=False)
            connection.execute("UPDATE workflow_steps SET state='ready',reason_code=NULL,updated_at=? "
                'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1',
                (now, claim.owner_id, claim.workflow_id, step_key, generation))
            self._touch(connection, claim, now)
            self.repository._event(connection, claim.owner_id, claim.workflow_id, 'step.inputs_received',
                {'step_key': step_key, 'generation': generation, 'resolved_digest': resolved.digest}, now,
                state_changes=((step_key, generation, consumer.state),))
            current = self._current(connection, claim)
            consumer = self._consumer(current, step_key, generation)
            return self._result(current, consumer, changed=True)

    def defer(self, claim: CoordinatorClaim, *, step_key: str, generation: int,
              expected_revision: int, reason_code: str, now: float) -> WorkflowRecord:
        now = _time(now)
        self._gate()
        if type(reason_code) is not str or reason_code not in _DEFER_REASONS:
            raise WorkflowRepositoryError('invalid_preparation_reason')
        with self.repository.transaction() as connection:
            self._fence(connection, claim, expected_revision=expected_revision, now=now)
            current = self._current(connection, claim)
            consumer = self._consumer(current, step_key, generation)
            self._no_execution(connection, claim, step_key, generation,
                allow_root_budget=current.root_budget is not None,
                expected_revision=expected_revision, repository=self.repository)
            if consumer.resolved_snapshot is None:
                projection = project_execution_facts(current)
                if step_key not in projection.ready_steps:
                    raise WorkflowRepositoryError('step_not_graph_ready')
            if consumer.wait_deadline is not None and consumer.wait_deadline <= now:
                raise WorkflowRepositoryError('wait_deadline_exceeded')
            if consumer.resolved_snapshot is not None:
                self._history(connection, claim, current, step_key, generation, now=now)
            if consumer.state == 'waiting_node' and consumer.reason_code == reason_code and consumer.wait_deadline is not None:
                return current.workflow
            deadline = consumer.wait_deadline if consumer.wait_deadline is not None else _time(
                now + parse_contract(consumer.contract_snapshot).budget.max_wait_seconds)
            connection.execute("UPDATE workflow_steps SET state='waiting_node',reason_code=?,wait_deadline=?,updated_at=? "
                'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1',
                (reason_code, deadline, now, claim.owner_id, claim.workflow_id, step_key, generation))
            self._touch(connection, claim, now)
            self.repository._event(connection, claim.owner_id, claim.workflow_id, 'workflow.deferred',
                {'reason_code': reason_code, 'step_key': step_key, 'generation': generation}, now,
                state_changes=((step_key, generation, consumer.state),))
            return self._current(connection, claim).workflow

    def expire_waiting(self, claim: CoordinatorClaim, *, step_key: str, generation: int,
                       expected_revision: int, now: float) -> bool:
        now = _time(now)
        self._gate()
        with self.repository.transaction() as connection:
            self._fence(connection, claim, expected_revision=expected_revision, now=now)
            current = self._current(connection, claim)
            consumer = next((item for item in current.steps if item.step_key == step_key), None)
            _id(step_key)
            _integer(generation)
            if consumer is None or consumer.generation != generation:
                raise WorkflowRepositoryError('dag_generation_conflict')
            if consumer.state == 'failed' and consumer.reason_code == 'wait_deadline_exceeded':
                return False
            consumer = self._consumer(current, step_key, generation)
            self._no_execution(connection, claim, step_key, generation,
                allow_root_budget=current.root_budget is not None,
                expected_revision=expected_revision, repository=self.repository)
            if consumer.wait_deadline is None or consumer.wait_deadline > now:
                return False
            if consumer.resolved_snapshot is not None:
                # Expiry retains immutable history, but does not require a live
                # deadline which has just expired or grant receive authority.
                WorkflowDagPreparationReader(self.repository).read_metadata(
                    claim.owner_id, claim.workflow_id, step_key=step_key, generation=generation,
                    connection=connection)
            connection.execute("UPDATE workflow_steps SET state='failed',reason_code='wait_deadline_exceeded',updated_at=? "
                'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1',
                (now, claim.owner_id, claim.workflow_id, step_key, generation))
            self._touch(connection, claim, now)
            self.repository._event(connection, claim.owner_id, claim.workflow_id, 'step.wait_expired',
                {'step_key': step_key, 'generation': generation}, now,
                state_changes=((step_key, generation, consumer.state),))
            return True
