"""Exact retained DAG preparation facts from the original read transaction.

Selected-generation reads are bounded by the DAG contract. History pages return
at most 32 identities; the independent workflow-scope association audit streams
all retained rows, so offline validation is linear in retained history.
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from fleet_core.workflow.contract import _id
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag import parse_dag_definition
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from hub.domain.workflow_dag_preparation import (
    MAX_PREPARED_ANCESTORS,
    MAX_PREPARED_EVIDENCE,
    MAX_PREPARED_INPUTS,
    MAX_PREPARED_OUTPUTS,
    DagAncestorEdge,
    DagGenerationEvidence,
    DagGenerationOutput,
    DagGenerationRef,
    DagGenerationRow,
    DagInputArtifact,
    DagPreparationFootprint,
    DagPreparationScope,
    DagPreparedCodeMaterial,
    DagPreparedGenerationFacts,
    validate_persisted_preparation,
    validate_preparation_metadata,
)
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_records import WorkflowRecord, WorkflowStepRecord

from .workflow_repository import WorkflowRepository, WorkflowRepositoryError
from .workflow_schema import WorkflowSchemaError, inspect_schema

_MAX_INTEGER = 9007199254740991
_STEP_JOIN = (' LEFT JOIN workflow_steps s ON s.owner_id=a.owner_id AND s.workflow_id=a.workflow_id '
              'AND s.step_key=a.step_key AND s.generation=a.generation ')
_FOOTPRINT_TABLES = ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                     'capability_step_bindings', 'workflow_dag_writer_leases')


def _invalid() -> WorkflowRepositoryError:
    return WorkflowRepositoryError('dag_preparation_facts_invalid')


def _integer(value, *, minimum=1, maximum=_MAX_INTEGER):
    if type(value) is not int or not minimum <= value <= maximum:
        raise _invalid()
    return value


class _ReadCursors:
    """Own every cursor without changing the connection's row factory."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.cursors: list[sqlite3.Cursor] = []

    def execute(self, sql: str, parameters=()) -> sqlite3.Cursor:
        normalized = sql.lstrip().upper()
        if not normalized.startswith(('SELECT ', 'PRAGMA ')) or (normalized.startswith('PRAGMA ') and '=' in sql):
            raise WorkflowRepositoryError('dag_preparation_transaction_invalid')
        cursor = self.connection.cursor()
        self.cursors.append(cursor)
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters)

    def close(self) -> None:
        for cursor in reversed(self.cursors):
            cursor.close()
        self.cursors.clear()


def _bounded(reader, sql, parameters, maximum):
    rows = reader.execute(sql + ' LIMIT ?', (*parameters, maximum + 1)).fetchall()
    if len(rows) > maximum:
        raise WorkflowRepositoryError('dag_preparation_fact_limit')
    return rows


def _scope(row, scope):
    if any(type(row[key]) is not str for key in ('owner_id', 'workspace_id', 'workflow_id')) or (
            row['owner_id'], row['workspace_id'], row['workflow_id']) != (
            scope.owner_id, scope.workspace_id, scope.workflow_id):
        raise _invalid()


def _association(row, scope):
    _scope(row, scope)
    if row['step_workspace'] != scope.workspace_id or type(row['step_current']) is not int or row['step_current'] not in (0, 1):
        raise _invalid()


def _ref(scope, step_key, generation):
    _id(step_key)
    _integer(generation)
    return DagGenerationRef(scope.owner_id, scope.workspace_id, scope.workflow_id, step_key, generation)


def _row(raw, scope):
    _scope(raw, scope)
    if type(raw['is_current']) is not int or raw['is_current'] not in (0, 1):
        raise _invalid()
    return DagGenerationRow(_ref(scope, raw['step_key'], raw['generation']), raw['position'], bool(raw['is_current']),
        WorkflowStepRecord(*(raw[name] for name in ('step_key', 'generation', 'kind', 'state', 'resolved_snapshot',
            'resolved_digest', 'target_key', 'validation_state', 'subject_digest', 'reason_code')),
            active_deadline=raw['active_deadline'], wait_deadline=raw['wait_deadline'], contract_snapshot=raw['contract_snapshot']))


def _artifact(raw):
    return ArtifactReference(raw['artifact_id'], raw['sha256'], raw['size'])


def _namespace(value):
    if type(value) is not str:
        raise _invalid()
    prefix = 'output:' if value.startswith('output:') else 'input:' if value.startswith('input:') else None
    if prefix is None:
        raise _invalid()
    try:
        _id(value[len(prefix):])
    except WorkflowValidationError as exc:
        raise _invalid() from exc
    return prefix, value[len(prefix):]


def _selected_join(identities, table, columns):
    """Bound the outer key set, then let SQLite seek each immutable identity."""
    if not identities:
        raise _invalid()
    rows = ','.join('(?,?)' for _ in identities)
    values = tuple(value for ref in identities for value in (ref.step_key, ref.generation))
    # CROSS JOIN pins the bounded values as the outer loop. An OR predicate
    # otherwise lets SQLite scan every generation under owner/workflow.
    return (f'SELECT {columns} FROM (VALUES {rows}) x CROSS JOIN {table} a' + _STEP_JOIN +
            'WHERE a.owner_id=? AND a.workflow_id=? AND a.step_key=x.column1 AND a.generation=x.column2 '), values


class WorkflowDagPreparationReader:
    """Read metadata only; never open a second supplied-connection snapshot."""

    def __init__(self, repository: WorkflowRepository) -> None:
        if not isinstance(repository, WorkflowRepository):
            raise WorkflowRepositoryError('dag_preparation_repository_invalid')
        self.repository = repository

    @contextmanager
    def _reading(self, connection, *, schema_inspected=False):
        reader = _ReadCursors(connection)
        try:
            if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
                raise WorkflowRepositoryError('dag_preparation_transaction_invalid')
            databases = reader.execute('PRAGMA database_list').fetchall()
            main = [row[2] for row in databases if row[1] == 'main']
            attached = {row[1] for row in databases}
            foreign_keys = reader.execute('PRAGMA foreign_keys').fetchone()
            if (len(main) != 1 or Path(main[0]).resolve() != self.repository.db_path
                    or attached - {'main', 'temp'} or foreign_keys is None or foreign_keys[0] != 1):
                raise WorkflowRepositoryError('dag_preparation_transaction_invalid')
            if 'temp' in attached and reader.execute('SELECT 1 FROM temp.sqlite_master LIMIT 1').fetchone() is not None:
                raise WorkflowRepositoryError('dag_preparation_transaction_invalid')
            if not schema_inspected:
                schema = inspect_schema(reader)
                if schema is None or schema['minimum_reader_version'] not in (18, 19, 20, 21, 22, 23, 24):
                    raise WorkflowRepositoryError('workflow_routing_required')
            yield reader
        except WorkflowSchemaError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except WorkflowValidationError as exc:
            raise WorkflowRepositoryError(exc.code) from exc
        except sqlite3.Error as exc:
            raise WorkflowRepositoryError('dag_preparation_store') from exc
        finally:
            reader.close()

    @staticmethod
    def _workflow(reader, owner, workflow):
        validate_reference(owner)
        validate_reference(workflow)
        rows = _bounded(reader, 'SELECT * FROM workflow_runs WHERE owner_id=? AND workflow_id=?', (owner, workflow), 1)
        if not rows:
            raise WorkflowRepositoryError('workflow_not_found')
        raw = rows[0]
        if type(raw['workflow_definition_version']) is not int or raw['workflow_definition_version'] != 2:
            raise WorkflowRepositoryError('workflow_schema_unsupported')
        if any(type(raw[name]) is not int or raw[name] not in (0, 1) for name in ('cancel_requested', 'pause_requested')):
            raise _invalid()
        if type(raw['definition_snapshot']) is not bytes:
            raise _invalid()
        definition = parse_dag_definition(raw['definition_snapshot'])
        if (definition.snapshot != raw['definition_snapshot']
                or hashlib.sha256(definition.snapshot).hexdigest() != raw['definition_digest']):
            raise _invalid()
        validate_reference(raw['workspace_id'])
        _integer(raw['revision'])
        run = WorkflowRecord(*(raw[name] for name in ('workflow_id', 'owner_id', 'workspace_id', 'definition_snapshot',
            'definition_digest', 'execution_state', 'validation_state', 'acceptance_state', 'revision')),
            bool(raw['cancel_requested']), bool(raw['pause_requested']),
            *(raw[name] for name in ('next_poll_at', 'created_at', 'updated_at', 'reason_code', 'workflow_definition_version')))
        scope = DagPreparationScope(run.owner_id, run.workspace_id, run.workflow_id, run.definition_digest, run.revision)
        _scope(raw, scope)
        return run, scope

    def read(self, owner_id: str, workflow_id: str, *, step_key: str, generation: int,
             connection: sqlite3.Connection | None = None,
             code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> DagPreparedGenerationFacts:
        if connection is None:
            with self.repository.transaction(write=False) as owned:
                return self._read_bound(owner_id, workflow_id, step_key=step_key, generation=generation,
                                        connection=owned, code_materials=code_materials)
        return self._read_bound(owner_id, workflow_id, step_key=step_key, generation=generation,
                                connection=connection, code_materials=code_materials)

    def read_metadata(self, owner_id: str, workflow_id: str, *, step_key: str, generation: int,
                      connection: sqlite3.Connection | None = None) -> DagPreparedGenerationFacts:
        """Return validated metadata for an envelope pre-read, without proving its bytes."""
        if connection is None:
            with self.repository.transaction(write=False) as owned:
                return self._read_metadata_bound(owner_id, workflow_id, step_key=step_key,
                                                  generation=generation, connection=owned)
        return self._read_metadata_bound(owner_id, workflow_id, step_key=step_key,
                                          generation=generation, connection=connection)

    def _read_metadata_bound(self, owner_id: str, workflow_id: str, *, step_key: str, generation: int,
                             connection: sqlite3.Connection,
                             schema_inspected: bool = False) -> DagPreparedGenerationFacts:
        return self._read_bound(owner_id, workflow_id, step_key=step_key, generation=generation,
                                connection=connection, schema_inspected=schema_inspected, metadata_only=True)

    def _read_bound(self, owner_id: str, workflow_id: str, *, step_key: str, generation: int,
                    connection: sqlite3.Connection, schema_inspected: bool = False,
                    code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
                    metadata_only: bool = False) -> DagPreparedGenerationFacts:
        # Only the offline caller may skip a schema leaf inspection already
        # completed on this same transaction. Public APIs never expose the flag.
        with self._reading(connection, schema_inspected=schema_inspected) as reader:
            _id(step_key)
            _integer(generation)
            run, scope = self._workflow(reader, owner_id, workflow_id)
            parameters = (owner_id, workflow_id, step_key, generation)
            consumers = _bounded(reader, 'SELECT * FROM workflow_steps WHERE owner_id=? AND workflow_id=? '
                                 'AND step_key=? AND generation=?', parameters, 1)
            if not consumers:
                raise _invalid()
            consumer = _row(consumers[0], scope)
            edge_rows = _bounded(reader, 'SELECT a.*,c.workspace_id AS consumer_workspace,'
                'p.workspace_id AS producer_workspace FROM workflow_dag_edges a '
                'LEFT JOIN workflow_steps c ON c.owner_id=a.owner_id AND c.workflow_id=a.workflow_id '
                'AND c.step_key=a.consumer_step AND c.generation=a.consumer_generation '
                'LEFT JOIN workflow_steps p ON p.owner_id=a.owner_id AND p.workflow_id=a.workflow_id '
                'AND p.step_key=a.producer_step AND p.generation=a.producer_generation '
                'WHERE a.owner_id=? AND a.workflow_id=? AND a.consumer_step=? AND a.consumer_generation=? '
                'ORDER BY a.producer_step,a.producer_generation', parameters, MAX_PREPARED_ANCESTORS)
            edges = []
            for raw in edge_rows:
                _scope(raw, scope)
                if raw['consumer_workspace'] != scope.workspace_id or raw['producer_workspace'] != scope.workspace_id:
                    raise _invalid()
                edges.append(DagAncestorEdge(_ref(scope, raw['consumer_step'], raw['consumer_generation']),
                    _ref(scope, raw['producer_step'], raw['producer_generation']), raw['definition_digest']))
            producers = []
            if edges:
                query, values = _selected_join(tuple(item.producer for item in edges), 'workflow_steps', 'a.*')
                rows = _bounded(reader, query + 'ORDER BY a.step_key,a.generation',
                    (*values, owner_id, workflow_id), MAX_PREPARED_ANCESTORS)
                producers = [_row(raw, scope) for raw in rows]
                # Terminal producer rows have a retained dispatch. Read its
                # actual stage instead of representing it as absent; live
                # validation compares the complete row to execution facts.
                query, values = _selected_join(tuple(item.identity for item in producers),
                    'workflow_dispatches', 'a.*')
                dispatch_rows = _bounded(reader, query + 'ORDER BY a.step_key,a.generation',
                    (*values, owner_id, workflow_id), MAX_PREPARED_ANCESTORS)
                stages = {}
                for dispatch in dispatch_rows:
                    _scope(dispatch, scope)
                    stages[(dispatch['step_key'], dispatch['generation'])] = dispatch['stage']
                producers = [replace(producer, step=replace(producer.step,
                    dispatch_stage=stages.get((producer.identity.step_key, producer.identity.generation))))
                    for producer in producers]
            identities = tuple(item.identity for item in producers) + (consumer.identity,)
            query, values = _selected_join(identities, 'workflow_artifact_refs', '1')
            selected_parameters = (*values, owner_id, workflow_id)
            # Probe every namespace, rather than allowing unknown/mixed-case
            # aliases to disappear from a prefix-filtered query.
            malformed = reader.execute(query +
                "AND (a.workspace_id<>? OR s.workspace_id IS NULL OR s.workspace_id<>? "
                "OR typeof(a.output_key)<>'text' OR (substr(a.output_key,1,7)<>'output:' COLLATE BINARY "
                "AND substr(a.output_key,1,6)<>'input:' COLLATE BINARY)) LIMIT 1",
                (*selected_parameters, scope.workspace_id, scope.workspace_id)).fetchone()
            if malformed is not None:
                raise _invalid()
            output_query, output_values = _selected_join(identities, 'workflow_artifact_refs',
                'a.*,s.workspace_id AS step_workspace,s.is_current AS step_current')
            output_rows = _bounded(reader, output_query +
                "AND (lower(substr(a.output_key,1,7))='output:' COLLATE BINARY OR typeof(a.output_key)<>'text') "
                'ORDER BY a.step_key,a.generation,a.output_key', (*output_values, owner_id, workflow_id), MAX_PREPARED_OUTPUTS)
            outputs = []
            for raw in output_rows:
                _association(raw, scope)
                prefix, key = _namespace(raw['output_key'])
                identity = _ref(scope, raw['step_key'], raw['generation'])
                if prefix != 'output:' or identity == consumer.identity:
                    raise _invalid()
                outputs.append(DagGenerationOutput(identity, key, _artifact(raw)))
            evidence_query, evidence_values = _selected_join(identities, 'workflow_evidence',
                'a.*,s.workspace_id AS step_workspace,s.is_current AS step_current')
            evidence_rows = _bounded(reader, evidence_query + 'ORDER BY a.step_key,a.generation,a.evidence_key',
                (*evidence_values, owner_id, workflow_id), MAX_PREPARED_EVIDENCE)
            evidence = []
            for raw in evidence_rows:
                _association(raw, scope)
                identity = _ref(scope, raw['step_key'], raw['generation'])
                if identity == consumer.identity or type(raw['is_current']) is not int or raw['is_current'] not in (0, 1):
                    raise _invalid()
                evidence.append(DagGenerationEvidence(identity, ValidationEvidence(*(raw[name] for name in (
                    'evidence_key', 'validator_ref', 'subject_digest', 'result'))), raw['source'],
                    ArtifactReference(raw['report_artifact_id'], raw['report_hash'], raw['report_size']),
                    raw['content_digest'], bool(raw['is_current'])))
            producers = tuple(replace(row, step=replace(row.step,
                output_keys=tuple(item.output_key for item in outputs if item.producer == row.identity),
                evidence=tuple(item.evidence for item in evidence if item.producer == row.identity))) for row in producers)
            input_rows = _bounded(reader, 'SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current '
                'FROM workflow_artifact_refs a' + _STEP_JOIN + ' WHERE a.owner_id=? AND a.workflow_id=? '
                'AND a.step_key=? AND a.generation=? '
                "AND (lower(substr(a.output_key,1,6))='input:' COLLATE BINARY OR typeof(a.output_key)<>'text') "
                'ORDER BY a.output_key', parameters, MAX_PREPARED_INPUTS)
            inputs = []
            for raw in input_rows:
                _association(raw, scope)
                prefix, key = _namespace(raw['output_key'])
                if prefix != 'input:':
                    raise _invalid()
                inputs.append(DagInputArtifact(consumer.identity, key, _artifact(raw)))
            counts = []
            for table in _FOOTPRINT_TABLES:
                if table == 'capability_step_bindings' and not self._has_bindings(reader):
                    counts.append(0)
                    continue
                raw = reader.execute('SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current FROM '
                    + table + ' a' + _STEP_JOIN + ' WHERE a.owner_id=? AND a.workflow_id=? AND a.step_key=? '
                    'AND a.generation=? LIMIT 1', parameters).fetchone()
                if raw is not None:
                    _association(raw, scope)
                counts.append(int(raw is not None))
            root = reader.execute('SELECT * FROM workflow_dag_root_reservations WHERE owner_id=? AND workflow_id=? LIMIT 1',
                                  (owner_id, workflow_id)).fetchone()
            if root is not None:
                _scope(root, scope)
            footprint = DagPreparationFootprint(*counts, int(root is not None))
            facts = DagPreparedGenerationFacts(scope, run, consumer, tuple(edges), producers,
                tuple(outputs), tuple(evidence), tuple(inputs), footprint)
            allow_root = root is not None
            if allow_root:
                from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
                try:
                    verify_sequential_history_in_writer(connection, repository=self.repository,
                        owner_id=owner_id, workspace_id=scope.workspace_id, workflow_id=workflow_id,
                        expected_revision=scope.workflow_revision, selected=(step_key, generation))
                except WorkflowPersistenceError as exc:
                    raise _invalid() from exc
            if metadata_only:
                return validate_preparation_metadata(facts, allow_root_budget=allow_root)
            return validate_persisted_preparation(facts, code_materials=code_materials,
                allow_root_budget=allow_root)

    @staticmethod
    def _has_bindings(reader):
        # The complete original schema inspector has already accepted either
        # the installed extension or its absence; partial installs fail there.
        return reader.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' "
                              "AND name='capability_step_bindings' LIMIT 1").fetchone() is not None

    def _audit_scope(self, reader, scope):
        # workflow_id is globally unique. Do not filter owner/workspace here:
        # doing so would hide malformed cross-scope or orphan associations.
        steps = reader.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (scope.workflow_id,))
        while rows := steps.fetchmany(128):
            for raw in rows:
                _scope(raw, scope)
                _ref(scope, raw['step_key'], raw['generation'])
                if type(raw['is_current']) is not int or raw['is_current'] not in (0, 1):
                    raise _invalid()
        edges = reader.execute('SELECT a.*,c.workspace_id AS consumer_workspace,p.workspace_id AS producer_workspace '
            'FROM workflow_dag_edges a LEFT JOIN workflow_steps c ON c.owner_id=a.owner_id AND c.workflow_id=a.workflow_id '
            'AND c.step_key=a.consumer_step AND c.generation=a.consumer_generation '
            'LEFT JOIN workflow_steps p ON p.owner_id=a.owner_id AND p.workflow_id=a.workflow_id '
            'AND p.step_key=a.producer_step AND p.generation=a.producer_generation WHERE a.workflow_id=?', (scope.workflow_id,))
        while rows := edges.fetchmany(128):
            for raw in rows:
                _scope(raw, scope)
                if raw['consumer_workspace'] != scope.workspace_id or raw['producer_workspace'] != scope.workspace_id:
                    raise _invalid()
                _ref(scope, raw['consumer_step'], raw['consumer_generation'])
                _ref(scope, raw['producer_step'], raw['producer_generation'])
                if raw['definition_digest'] != scope.definition_digest:
                    raise _invalid()
        for table in ('workflow_artifact_refs', 'workflow_evidence', *_FOOTPRINT_TABLES):
            if table == 'capability_step_bindings' and not self._has_bindings(reader):
                continue
            cursor = reader.execute('SELECT a.*,s.workspace_id AS step_workspace,s.is_current AS step_current FROM '
                + table + ' a' + _STEP_JOIN + 'WHERE a.workflow_id=?', (scope.workflow_id,))
            while rows := cursor.fetchmany(128):
                for raw in rows:
                    _association(raw, scope)
                    _ref(scope, raw['step_key'], raw['generation'])
                    if table == 'workflow_artifact_refs':
                        _namespace(raw['output_key'])
                    elif table == 'workflow_evidence':
                        if type(raw['is_current']) is not int or raw['is_current'] not in (0, 1):
                            raise _invalid()
                        ValidationEvidence(*(raw[name] for name in ('evidence_key', 'validator_ref', 'subject_digest', 'result')))
        roots = reader.execute('SELECT * FROM workflow_dag_root_reservations WHERE workflow_id=?', (scope.workflow_id,))
        while rows := roots.fetchmany(128):
            for raw in rows:
                _scope(raw, scope)

    def _validate_scope_bound(self, owner_id: str, workflow_id: str, *, connection: sqlite3.Connection,
                              schema_inspected: bool = False) -> None:
        """Audit once before trusted offline callers walk multiple pages."""
        with self._reading(connection, schema_inspected=schema_inspected) as reader:
            _run, scope = self._workflow(reader, owner_id, workflow_id)
            self._audit_scope(reader, scope)

    def page_prepared(self, owner_id: str, workflow_id: str, *, after: tuple[str, int] | None = None,
                      limit: int = 32, connection: sqlite3.Connection) -> tuple[DagGenerationRef, ...]:
        return self._page_bound(owner_id, workflow_id, after=after, limit=limit, connection=connection)

    def _page_bound(self, owner_id: str, workflow_id: str, *, after: tuple[str, int] | None = None,
                    limit: int = 32, connection: sqlite3.Connection, schema_inspected: bool = False,
                    scope_inspected: bool = False) -> tuple[DagGenerationRef, ...]:
        with self._reading(connection, schema_inspected=schema_inspected) as reader:
            _integer(limit, maximum=32)
            if after is not None:
                if type(after) is not tuple or len(after) != 2:
                    raise _invalid()
                _id(after[0])
                _integer(after[1])
            _run, scope = self._workflow(reader, owner_id, workflow_id)
            if not scope_inspected:
                self._audit_scope(reader, scope)
            cursor = '' if after is None else after[0]
            generation = 0 if after is None else after[1]
            # Include partial pairs and edge-only freezes, so the exact reader
            # can reject them instead of an offline walk silently skipping them.
            rows = reader.execute('SELECT s.* FROM workflow_steps s WHERE s.owner_id=? AND s.workflow_id=? '
                'AND (s.step_key>? OR (s.step_key=? AND s.generation>?)) '
                "AND (s.state='ready' OR s.target_key IS NOT NULL OR s.resolved_snapshot IS NOT NULL OR s.resolved_digest IS NOT NULL OR EXISTS ("
                'SELECT 1 FROM workflow_dag_edges e WHERE e.owner_id=s.owner_id AND e.workspace_id=s.workspace_id '
                'AND e.workflow_id=s.workflow_id AND e.consumer_step=s.step_key AND e.consumer_generation=s.generation)) '
                'ORDER BY s.step_key,s.generation LIMIT ?', (owner_id, workflow_id, cursor, cursor, generation, limit + 1)).fetchall()
            result = []
            for raw in rows[:limit]:
                _scope(raw, scope)
                result.append(_ref(scope, raw['step_key'], raw['generation']))
            return tuple(result)
