"""Source-owned workflow entry evidence and bounded metadata-only observation.

Installation belongs to the explicit platform snapshot migration. Runtime
writers never bootstrap an absent extension, and readers never repair it.
"""
from __future__ import annotations

import base64
import json
import math
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from hub.domain.workbench_inbox import (
    MAX_INBOX_SEQUENCE,
    MAX_SOURCE_CANDIDATES,
    InboxError,
    InboxObservationPage,
    InboxOccurrence,
    InboxResolution,
    actor_scope,
    canonical_digest,
    validate_actor,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_projection import (
    WorkflowProjectionStep,
    project_workflow_metadata,
    workflow_delivery_digest,
    workflow_delivery_projection,
)

from .workflow_repository import WorkflowRepository, WorkflowRepositoryError

_META = 'workflow_workbench_inbox_meta'
_ENTRIES = 'workflow_workbench_state_entries'
_DELIVERY = 'workflow_workbench_delivery_entries'
_COLUMN = 'state_entry_event_sequence'
_COLUMN_DDL = 'state_entry_event_sequence INTEGER NOT NULL DEFAULT 0 CHECK(state_entry_event_sequence>=0)'
_NOTICES = {'failed': 'workflow_failed', 'unknown': 'workflow_unknown'}
_REVISION = re.compile(r'step-(.+):generation-([1-9][0-9]*):event-([1-9][0-9]*)\Z')
_STATES = "'pending','ready','dispatching','running','waiting_node','waiting_external','waiting_approval','paused','cancelling','succeeded','failed','unknown','cancelled'"
_SCHEMA = (
    ('table', _META, f'''CREATE TABLE {_META} (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL,
        minimum_reader_version INTEGER NOT NULL)'''),
    ('table', _ENTRIES, f'''CREATE TABLE {_ENTRIES} (
        owner_id TEXT NOT NULL, workflow_id TEXT NOT NULL, step_key TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK(generation>0),
        state_entry_event_sequence INTEGER NOT NULL CHECK(state_entry_event_sequence>0),
        previous_state TEXT NOT NULL CHECK(previous_state IN ({_STATES})),
        state TEXT NOT NULL CHECK(state IN ({_STATES})), occurred_at REAL NOT NULL,
        PRIMARY KEY(owner_id,workflow_id,step_key,generation,state_entry_event_sequence),
        FOREIGN KEY(owner_id,workflow_id,step_key,generation)
            REFERENCES workflow_steps(owner_id,workflow_id,step_key,generation),
        FOREIGN KEY(workflow_id,state_entry_event_sequence) REFERENCES workflow_events(workflow_id,sequence),
        CHECK(previous_state<>state))'''),
    ('table', _DELIVERY, f'''CREATE TABLE {_DELIVERY} (
        owner_id TEXT NOT NULL, workflow_id TEXT NOT NULL, delivery_digest TEXT NOT NULL CHECK(length(delivery_digest)=64),
        entry_event_sequence INTEGER NOT NULL CHECK(entry_event_sequence>0), occurred_at REAL NOT NULL,
        resolution_event_sequence INTEGER, resolution_kind TEXT,
        PRIMARY KEY(owner_id,workflow_id,delivery_digest),
        FOREIGN KEY(workflow_id,entry_event_sequence) REFERENCES workflow_events(workflow_id,sequence),
        FOREIGN KEY(workflow_id,resolution_event_sequence) REFERENCES workflow_events(workflow_id,sequence),
        CHECK((resolution_event_sequence IS NULL AND resolution_kind IS NULL) OR
            (resolution_event_sequence>entry_event_sequence AND resolution_kind IS NOT NULL AND
             resolution_kind IN ('delivery_accepted','delivery_rejected','delivery_invalidated'))))'''),
    ('index', 'idx_workflow_workbench_inbox_candidates', '''CREATE INDEX idx_workflow_workbench_inbox_candidates
        ON workflow_runs(owner_id,workflow_id) WHERE execution_state IN ('failed','unknown','succeeded')'''),
    ('index', 'idx_workflow_workbench_delivery_active', f'''CREATE INDEX idx_workflow_workbench_delivery_active
        ON {_DELIVERY}(owner_id,workflow_id) WHERE resolution_event_sequence IS NULL'''),
)


def _sql(raw):
    parts = re.split(r"('(?:[^']|'')*')", raw or '')
    return ''.join(part if index % 2 else re.sub(r'\s+', ' ', part).lower()
                   for index, part in enumerate(parts)).strip().rstrip(';')


def inspect_workflow_inbox_schema(conn, *, allow_missing=False):
    rows = conn.execute('SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND ('
        "name GLOB '*workflow_workbench*' OR tbl_name IN (?,?,?) OR "
        "(type='trigger' AND tbl_name IN ('workflow_steps','workflow_runs','workflow_events')))",
        (_META, _ENTRIES, _DELIVERY)).fetchall()
    columns = conn.execute('PRAGMA table_info(workflow_steps)').fetchall()
    column = [row for row in columns if row[1] == _COLUMN]
    if not rows and not column and allow_missing:
        return False
    expected = {name: (kind, _sql(ddl)) for kind, name, ddl in _SCHEMA}
    if {row[1]: (row[0], _sql(row[2])) for row in rows} != expected:
        raise WorkflowRepositoryError('workflow_inbox_schema')
    if len(column) != 1 or tuple(column[0])[2:6] != ('INTEGER', 1, '0', 0):
        raise WorkflowRepositoryError('workflow_inbox_schema')
    declaration = conn.execute("SELECT sql FROM sqlite_master WHERE name='workflow_steps'").fetchone()
    if declaration is None or _sql(_COLUMN_DDL) not in _sql(declaration[0]):
        raise WorkflowRepositoryError('workflow_inbox_schema')
    marker = conn.execute(f'SELECT singleton,schema_version,minimum_reader_version FROM {_META} LIMIT 2').fetchall()
    if len(marker) != 1 or tuple(marker[0]) != (1, 1, 1):
        raise WorkflowRepositoryError('workflow_inbox_schema')
    return True


def apply_workflow_inbox_schema(conn):
    if not conn.in_transaction:
        raise WorkflowRepositoryError('workflow_inbox_transaction_required')
    if inspect_workflow_inbox_schema(conn, allow_missing=True):
        return False
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_steps'").fetchone():
        raise WorkflowRepositoryError('workflow_inbox_schema')
    conn.execute('ALTER TABLE workflow_steps ADD COLUMN ' + _COLUMN_DDL)
    for _, _, ddl in _SCHEMA:
        conn.execute(ddl)
    conn.execute(f'INSERT INTO {_META} VALUES(1,1,1)')
    inspect_workflow_inbox_schema(conn)
    return True


def _stamp(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 253402300799:
        raise WorkflowRepositoryError('workflow_inbox_evidence')
    return datetime.fromtimestamp(value, timezone.utc).isoformat(  # noqa: UP017 - Python 3.10
        timespec='microseconds').replace('+00:00', 'Z')


def _requirements(raw, kind):
    if type(raw) is not str or len(raw) > 16384:
        raise WorkflowRepositoryError('workflow_inbox_metadata')
    try:
        rows = json.loads(raw)
        if type(rows) is not list or len(rows) > 16:
            raise ValueError()
        result = []
        for row in rows:
            if type(row) is not dict:
                raise ValueError()
            if kind == 'validators':
                if type(row.get('id')) is not str or type(row.get('revision')) is not int or row['revision'] < 1:
                    raise ValueError()
                result.append(f"{row['id']}@{row['revision']}")
            else:
                if type(row.get('output_key')) is not str or type(row.get('required')) is not bool:
                    raise ValueError()
                if row['required']:
                    result.append(row['output_key'])
        return frozenset(result)
    except (ValueError, TypeError, KeyError, RecursionError):
        raise WorkflowRepositoryError('workflow_inbox_metadata') from None


def _metadata(conn, owner, workflow):
    """At most eight steps, 128 output refs and 256 evidence headers; no bodies."""
    if WorkflowRepository._schema_version(conn, owner, workflow, fast_v1=True) == 2:
        # D2b records have no graph delivery authority. Validate the complete
        # bounded current-row shape, then expose no linear projection facts.
        from .workflow_dag_repository import WorkflowDagRepository
        run = conn.execute('SELECT workflow_id,owner_id,revision,event_sequence,execution_state,definition_digest '
            'FROM workflow_runs WHERE owner_id=? AND workflow_id=?', (owner, workflow)).fetchone()
        from hub.domain.workflow_contract import parse_definition
        definition = parse_definition(bytes(conn.execute('SELECT definition_snapshot FROM workflow_runs '
            'WHERE owner_id=? AND workflow_id=?', (owner, workflow)).fetchone()[0]))
        steps = WorkflowDagRepository._current_steps(conn, owner, workflow, definition)
        WorkflowDagRepository._attach_facts(conn, owner, workflow, steps)
        return {'run': run, 'steps': (), 'digest': None, 'acceptance': 'unavailable', 'delivery': 'unavailable', 'dag_unsupported': True}
    run = conn.execute('SELECT workflow_id,owner_id,revision,event_sequence,execution_state,definition_digest,'
        'cancel_requested,pause_requested,acceptance_required,acceptance_state,delivery_digest '
        'FROM workflow_runs WHERE owner_id=? AND workflow_id=?', (owner, workflow)).fetchone()
    if run is None:
        return None
    if (any(type(run[key]) is not int or run[key] not in (0, 1)
            for key in ('cancel_requested', 'pause_requested', 'acceptance_required'))
            or type(run['revision']) is not int or not 1 <= run['revision'] <= MAX_INBOX_SEQUENCE
            or type(run['event_sequence']) is not int or not 0 <= run['event_sequence'] <= MAX_INBOX_SEQUENCE
            or type(run['definition_digest']) is not str or re.fullmatch('[a-f0-9]{64}', run['definition_digest']) is None):
        raise WorkflowRepositoryError('workflow_inbox_metadata')
    # CASE short circuits before JSON extraction: corrupt/oversized contracts
    # never reach JSON functions or get hydrated as definitions by this reader.
    guard = "typeof(s.contract_snapshot) IN ('blob','text') AND length(s.contract_snapshot)<=16384 AND json_valid(s.contract_snapshot)"
    steps = conn.execute('SELECT s.step_key,s.generation,s.position,s.state,s.reason_code,s.subject_digest,'
        's.resolved_digest,s.state_entry_event_sequence,d.stage AS dispatch_stage,'
        f"CASE WHEN {guard} THEN json_extract(s.contract_snapshot,'$.validator_refs') END AS validators,"
        f"CASE WHEN {guard} THEN json_extract(s.contract_snapshot,'$.output_specs') END AS outputs "
        'FROM workflow_steps s LEFT JOIN workflow_dispatches d USING(owner_id,workspace_id,workflow_id,step_key,generation) '
        'WHERE s.owner_id=? AND s.workflow_id=? AND s.is_current=1 ORDER BY s.position LIMIT 9', (owner, workflow)).fetchall()
    if not 1 <= len(steps) <= 8 or [row['position'] for row in steps] != list(range(len(steps))):
        raise WorkflowRepositoryError('workflow_inbox_metadata')
    outputs = conn.execute('SELECT a.step_key,a.generation,a.output_key,a.artifact_id,a.sha256,a.size '
        'FROM workflow_artifact_refs a JOIN workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) '
        "WHERE a.owner_id=? AND a.workflow_id=? AND s.is_current=1 AND a.output_key LIKE 'output:%' "
        'ORDER BY s.position,a.output_key LIMIT 129', (owner, workflow)).fetchall()
    evidence = conn.execute('SELECT e.step_key,e.generation,e.evidence_key,e.validator_ref,e.subject_digest,e.source,e.result,'
        'e.report_artifact_id,e.report_hash,e.report_size,e.content_digest FROM workflow_evidence e '
        'JOIN workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) '
        'WHERE e.owner_id=? AND e.workflow_id=? AND s.is_current=1 AND e.is_current=1 ORDER BY s.position,e.evidence_key LIMIT 257',
        (owner, workflow)).fetchall()
    if len(outputs) > 128 or len(evidence) > 256:
        raise WorkflowRepositoryError('workflow_inbox_metadata')
    projected, identities = [], []
    for step in steps:
        if (type(step['generation']) is not int or not 1 <= step['generation'] <= MAX_INBOX_SEQUENCE
                or type(step['state_entry_event_sequence']) is not int
                or not 0 <= step['state_entry_event_sequence'] <= run['event_sequence']):
            raise WorkflowRepositoryError('workflow_inbox_metadata')
        refs = [{'output_key': row['output_key'][7:], 'artifact_id': row['artifact_id'], 'sha256': row['sha256'], 'size': row['size']}
                for row in outputs if (row['step_key'], row['generation']) == (step['step_key'], step['generation'])]
        headers = [{'evidence_key': row['evidence_key'], 'validator_ref': row['validator_ref'], 'subject_digest': row['subject_digest'],
                    'source': row['source'], 'result': row['result'], 'report': {'artifact_id': row['report_artifact_id'],
                        'sha256': row['report_hash'], 'size': row['report_size'], 'content_digest': row['content_digest']}}
                   for row in evidence if (row['step_key'], row['generation']) == (step['step_key'], step['generation'])]
        if len(refs) > 16 or len(headers) > 32:
            raise WorkflowRepositoryError('workflow_inbox_metadata')
        projected.append(WorkflowProjectionStep(step['step_key'], step['state'], step['reason_code'], step['dispatch_stage'],
            step['subject_digest'], _requirements(step['validators'], 'validators'), _requirements(step['outputs'], 'outputs'),
            tuple(row['output_key'] for row in refs), tuple(ValidationEvidence(row['evidence_key'], row['validator_ref'],
                row['subject_digest'], row['result']) for row in headers)))
        identities.append({'step_key': step['step_key'], 'generation': step['generation'], 'resolved_digest': step['resolved_digest'],
            'subject_digest': step['subject_digest'], 'outputs': refs, 'evidence': headers})
    projection = project_workflow_metadata(tuple(projected), cancel_requested=bool(run['cancel_requested']),
                                          pause_requested=bool(run['pause_requested']))
    digest = workflow_delivery_digest(run['definition_digest'], tuple(identities))
    accepted, delivery = workflow_delivery_projection(projection, acceptance_state=run['acceptance_state'],
        stored_digest=run['delivery_digest'], current_digest=digest,
        validation_required=any(step.required_validators for step in projected), acceptance_required=bool(run['acceptance_required']))
    return {'run': run, 'steps': steps, 'digest': digest, 'acceptance': accepted, 'delivery': delivery}


def record_workflow_event_in_transaction(conn, owner, workflow, *, kind, state_changes, now):
    """Called only immediately after the exact business event, before commit."""
    if not conn.in_transaction:
        raise WorkflowRepositoryError('workflow_inbox_transaction_required')
    if not inspect_workflow_inbox_schema(conn, allow_missing=True):
        return
    schema = WorkflowRepository._schema_version(conn, owner, workflow, fast_v1=True)
    event = conn.execute('SELECT event_sequence FROM workflow_runs WHERE owner_id=? AND workflow_id=?', (owner, workflow)).fetchone()
    if event is None or not 1 <= event[0] <= MAX_INBOX_SEQUENCE:
        raise WorkflowRepositoryError('workflow_inbox_evidence')
    sequence = event[0]
    _stamp(now)
    changed = False
    for key, generation, previous in state_changes:
        row = conn.execute('SELECT state FROM workflow_steps WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?',
                           (owner, workflow, key, generation)).fetchone()
        if row is None:
            raise WorkflowRepositoryError('workflow_inbox_evidence')
        if row['state'] == previous:
            continue
        changed = True
        conn.execute(f'INSERT INTO {_ENTRIES} VALUES(?,?,?,?,?,?,?,?)',
                     (owner, workflow, key, generation, sequence, previous, row['state'], now))
        conn.execute('UPDATE workflow_steps SET state_entry_event_sequence=? '
            'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?', (sequence, owner, workflow, key, generation))
    if schema == 2:
        _metadata(conn, owner, workflow)
        return
    # A usage/revision/projected event is not delivery evidence and must never
    # invent a post-migration initial entry or resolve raw SQL drift.
    if not changed and kind not in {'step.delivery_recorded', 'workflow.generations_created', 'workflow.acceptance_recorded'}:
        return
    current = _metadata(conn, owner, workflow)
    if current is None:
        raise WorkflowRepositoryError('workflow_inbox_evidence')
    digest = current['digest']
    conn.execute(f"UPDATE {_DELIVERY} SET resolution_event_sequence=?,resolution_kind='delivery_invalidated' "
        'WHERE owner_id=? AND workflow_id=? AND delivery_digest<>? AND resolution_event_sequence IS NULL',
        (sequence, owner, workflow, digest))
    if current['acceptance'] in ('accepted', 'rejected') and current['run']['delivery_digest'] == digest:
        conn.execute(f'UPDATE {_DELIVERY} SET resolution_event_sequence=?,resolution_kind=? '
            'WHERE owner_id=? AND workflow_id=? AND delivery_digest=? AND resolution_event_sequence IS NULL',
            (sequence, 'delivery_' + current['acceptance'], owner, workflow, digest))
    elif current['delivery'] == 'awaiting_acceptance':
        conn.execute(f'INSERT OR IGNORE INTO {_DELIVERY}(owner_id,workflow_id,delivery_digest,entry_event_sequence,occurred_at) '
                     'VALUES(?,?,?,?,?)', (owner, workflow, digest, sequence, now))


def _authority(current):
    row = current['run']
    return 'revision-' + canonical_digest([row['workflow_id'], row['revision'], row['event_sequence'], current['digest']])


def _entry_digest(row):
    return canonical_digest([row['owner_id'], row['workflow_id'], row['step_key'], row['generation'],
        row['state_entry_event_sequence'], row['previous_state'], row['state'], row['occurred_at']])


def _step_occurrence(row, revision):
    notice = _NOTICES[row['state']]
    return InboxOccurrence(row['owner_id'], 'workflow', row['workflow_id'],
        f"step-{row['step_key']}:generation-{row['generation']}:event-{row['state_entry_event_sequence']}",
        revision, notice, _stamp(row['occurred_at']), notice, _entry_digest(row))


def _delivery_occurrence(row, revision):
    notice = 'workflow_waiting_acceptance'
    digest = canonical_digest([row['owner_id'], row['workflow_id'], row['delivery_digest'], row['entry_event_sequence'], row['occurred_at']])
    return InboxOccurrence(row['owner_id'], 'workflow', row['workflow_id'], row['delivery_digest'], revision,
                           notice, _stamp(row['occurred_at']), notice, digest)


def _cursor(actor, after, offset=0):
    raw = json.dumps([1, actor_scope(actor), after, offset], separators=(',', ':')).encode()
    return 'wf1.' + base64.urlsafe_b64encode(raw).decode().rstrip('=')


def _after(actor, cursor):
    if cursor is None:
        return '', 0
    try:
        if type(cursor) is not str or not cursor.startswith('wf1.') or len(cursor) > 2048:
            raise ValueError()
        encoded = cursor[4:]
        raw = json.loads(base64.b64decode(encoded + '=' * (-len(encoded) % 4), altchars=b'-_', validate=True))
        if (type(raw) is not list or len(raw) != 4 or type(raw[0]) is not int or raw[:2] != [1, actor_scope(actor)]
                or type(raw[2]) is not str or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}', raw[2]) is None
                or type(raw[3]) is not int or not 0 <= raw[3] <= 7 or _cursor(actor, raw[2], raw[3]) != cursor):
            raise ValueError()
        return raw[2], raw[3]
    except (ValueError, TypeError, UnicodeError):
        raise InboxError('invalid_inbox_cursor') from None


class WorkflowInboxObserver:
    def __init__(self, operator_repository, *, authorize_actor):
        self.operator = operator_repository
        self.authorize_actor = authorize_actor

    def _authorized(self, actor):
        try:
            result = self.authorize_actor(actor)
            if type(result) is not bool:
                raise ValueError()
            return result
        except Exception:  # noqa: BLE001 - external authorization faults must not become revocations
            raise InboxError('inbox_source_unavailable', 503) from None

    def _source_connect(self):
        path = Path(self.operator.repository.db_path)
        if path.is_symlink() or not path.is_file():
            raise WorkflowRepositoryError('workflow_store')
        conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only=ON')
            return conn
        except BaseException:
            conn.close()
            raise

    @staticmethod
    def _page(occurrences=(), resolutions=(), *, next_cursor=None, status='ok', warning=None, watermark='workflow-v1'):
        return InboxObservationPage(tuple(occurrences), tuple(resolutions), next_cursor, watermark, status, warning)

    @staticmethod
    def _validate_item(actor, occurrence):
        validate_actor(actor)
        if type(occurrence) is not InboxOccurrence or occurrence.owner_id != actor or occurrence.source_kind != 'workflow':
            raise InboxError('inbox_item_not_found', 404)

    @staticmethod
    def _notices(conn, current):
        if current.get('dag_unsupported'):
            return [], True
        run = current['run']
        occurrences, partial = [], False
        revision = _authority(current)
        for step in current['steps']:
            if step['state'] not in _NOTICES:
                continue
            row = conn.execute(f'SELECT owner_id,workflow_id,step_key,generation,state_entry_event_sequence,previous_state,state,occurred_at '
                f'FROM {_ENTRIES} WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND state_entry_event_sequence=?',
                (run['owner_id'], run['workflow_id'], step['step_key'], step['generation'], step['state_entry_event_sequence'])).fetchone()
            if row is None or row['state'] != step['state']:
                partial = True
            else:
                occurrences.append(_step_occurrence(row, revision))
        if current['delivery'] == 'awaiting_acceptance':
            row = conn.execute(f'SELECT owner_id,workflow_id,delivery_digest,entry_event_sequence,occurred_at FROM {_DELIVERY} '
                'WHERE owner_id=? AND workflow_id=? AND delivery_digest=? AND resolution_event_sequence IS NULL',
                (run['owner_id'], run['workflow_id'], current['digest'])).fetchone()
            if row is None:
                partial = True
            else:
                occurrences.append(_delivery_occurrence(row, revision))
        return occurrences, partial

    def observe(self, actor, *, after_cursor, limit):
        validate_actor(actor)
        if type(limit) is not int or not 1 <= limit <= MAX_SOURCE_CANDIDATES:
            raise InboxError('invalid_inbox_limit')
        after, offset = _after(actor, after_cursor)
        try:
            if not self._authorized(actor):
                return self._page()
            with closing(self._source_connect()) as conn:
                conn.execute('BEGIN')
                inspect_workflow_inbox_schema(conn)
                # Reserve the eight possible notices per workflow. Small pages
                # continue within one workflow instead of dropping its steps.
                budget = min(8, max(1, limit // 8))
                comparison = '>=' if offset else '>'
                rows = conn.execute(f'''WITH candidates AS MATERIALIZED (
                    SELECT workflow_id FROM workflow_runs INDEXED BY idx_workflow_workbench_inbox_candidates
                    WHERE owner_id=? AND execution_state IN ('failed','unknown','succeeded') AND workflow_id{comparison}?
                    ORDER BY workflow_id LIMIT ?) SELECT workflow_id FROM candidates ORDER BY workflow_id''',
                    (actor, after, budget)).fetchall()
                occurrences, partial = [], False
                for row in rows:
                    try:
                        current = _metadata(conn, actor, row['workflow_id'])
                        found, incomplete = self._notices(conn, current)
                        skipped = offset if row['workflow_id'] == after else 0
                        found = found[skipped:]
                        if len(found) + len(occurrences) > limit:
                            take = limit - len(occurrences)
                            occurrences.extend(found[:take])
                            return self._page(occurrences, next_cursor=_cursor(actor, row['workflow_id'], skipped + take),
                                              status='partial', warning='scan_incomplete')
                        occurrences.extend(found)
                        partial |= incomplete
                    except (WorkflowRepositoryError, WorkflowValidationError, ValueError, TypeError):
                        partial = True
                full = len(rows) == budget
                warning = 'scan_incomplete' if full else 'evidence_unavailable' if partial else None
                return self._page(occurrences, next_cursor=_cursor(actor, rows[-1]['workflow_id']) if full else None,
                    status='partial' if warning else 'ok', warning=warning,
                    watermark='snapshot-' + canonical_digest([actor_scope(actor), after, [row['workflow_id'] for row in rows]]))
        except (InboxError, sqlite3.Error, WorkflowRepositoryError):
            return self._page(status='unavailable', warning='source_unavailable')

    def authorize_item(self, actor, occurrence):
        try:
            self._validate_item(actor, occurrence)
        except InboxError as exc:
            if exc.code == 'inbox_item_not_found':
                return False
            raise
        if not self._authorized(actor):
            return False
        try:
            with closing(self._source_connect()) as conn:
                conn.execute('BEGIN')
                inspect_workflow_inbox_schema(conn)
                return conn.execute('SELECT 1 FROM workflow_runs WHERE owner_id=? AND workflow_id=?',
                    (actor, occurrence.source_id)).fetchone() is not None
        except (sqlite3.Error, WorkflowRepositoryError):
            raise InboxError('inbox_source_unavailable', 503) from None

    def inspect_occurrence(self, actor, occurrence):
        self._validate_item(actor, occurrence)
        try:
            if not self._authorized(actor):
                raise InboxError('inbox_item_not_found', 404)
            with closing(self._source_connect()) as conn:
                conn.execute('BEGIN')
                inspect_workflow_inbox_schema(conn)
                current = _metadata(conn, actor, occurrence.source_id)
                if current is None:
                    raise InboxError('inbox_item_not_found', 404)
                if current.get('dag_unsupported'):
                    return self._page(status='partial', warning='evidence_unavailable')
                if occurrence.notice_class == 'workflow_waiting_acceptance':
                    row = conn.execute(f'SELECT owner_id,workflow_id,delivery_digest,entry_event_sequence,occurred_at,'
                        f'resolution_event_sequence,resolution_kind FROM {_DELIVERY} WHERE owner_id=? AND workflow_id=? AND delivery_digest=?',
                        (actor, occurrence.source_id, occurrence.occurrence_revision)).fetchone()
                    if row is not None:
                        item = _delivery_occurrence(row, _authority(current))
                        if item.evidence_digest == occurrence.evidence_digest and item.occurred_at == occurrence.occurred_at:
                            if row['resolution_event_sequence'] is not None:
                                return self._page(resolutions=(InboxResolution('workflow', occurrence.source_id,
                                    occurrence.occurrence_revision, occurrence.notice_class, row['resolution_kind'],
                                    'event-' + str(row['resolution_event_sequence']), occurrence.evidence_digest),))
                            if current['delivery'] == 'awaiting_acceptance' and current['digest'] == row['delivery_digest']:
                                return self._page((item,))
                else:
                    match = _REVISION.fullmatch(occurrence.occurrence_revision)
                    if match is not None and all(int(value) <= MAX_INBOX_SEQUENCE for value in match.groups()[1:]):
                        key, generation, sequence = match.group(1), int(match.group(2)), int(match.group(3))
                        row = conn.execute(f'SELECT owner_id,workflow_id,step_key,generation,state_entry_event_sequence,previous_state,state,occurred_at '
                            f'FROM {_ENTRIES} WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND state_entry_event_sequence=?',
                            (actor, occurrence.source_id, key, generation, sequence)).fetchone()
                        if row is not None and _NOTICES.get(row['state']) == occurrence.notice_class:
                            item = _step_occurrence(row, _authority(current))
                            if item.evidence_digest == occurrence.evidence_digest and item.occurred_at == occurrence.occurred_at:
                                later = conn.execute(f'SELECT state_entry_event_sequence FROM {_ENTRIES} WHERE owner_id=? AND workflow_id=? '
                                    'AND step_key=? AND generation=? AND state_entry_event_sequence>? ORDER BY state_entry_event_sequence LIMIT 1',
                                    (actor, occurrence.source_id, key, generation, sequence)).fetchone()
                                if later is not None:
                                    return self._page(resolutions=(InboxResolution('workflow', occurrence.source_id,
                                        occurrence.occurrence_revision, occurrence.notice_class, 'step_transition',
                                        'event-' + str(later[0]), occurrence.evidence_digest),))
                                if any(step['step_key'] == key and step['generation'] == generation and step['state'] == row['state']
                                       and step['state_entry_event_sequence'] == sequence for step in current['steps']):
                                    return self._page((item,))
                return self._page(status='partial', warning='evidence_unavailable')
        except InboxError as exc:
            if exc.status == 404:
                raise
            return self._page(status='unavailable', warning='source_unavailable')
        except (WorkflowValidationError, ValueError, TypeError):
            return self._page(status='partial', warning='evidence_unavailable')
        except WorkflowRepositoryError as exc:
            if exc.code == 'workflow_inbox_metadata':
                return self._page(status='partial', warning='evidence_unavailable')
            return self._page(status='unavailable', warning='source_unavailable')
        except sqlite3.Error:
            return self._page(status='unavailable', warning='source_unavailable')
