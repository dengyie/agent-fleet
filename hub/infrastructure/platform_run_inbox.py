"""Source-owned Run transition evidence and bounded, read-only inbox observation.

An optional sidecar records real state changes in the source writer transaction.
It never backfills invented history, reads event bodies, or controls execution.
The explicit migration's caller must freeze platform writers for its backup and
migration window; the ordinary repository startup only inspects this schema.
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
from hub.infrastructure.platform_db_base import PlatformRepositoryError

_ENTRIES = 'platform_workbench_run_state_entries'
_META = 'platform_workbench_run_state_meta'
_NOTICES = {'failed': 'platform_failed', 'unknown': 'platform_unknown',
            'waiting_approval': 'platform_waiting_approval'}
_REVISION = re.compile(r'attempt-(0|[1-9][0-9]*):transition-([1-9][0-9]*)\Z')
_STATES = "'queued','running','waiting_node','waiting_approval','waiting_task','paused','cancelling','succeeded','failed','unknown','cancelled'"
_SCHEMA = (
    ('table', _META, f'''CREATE TABLE {_META} (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL,
        minimum_reader_version INTEGER NOT NULL)'''),
    ('table', _ENTRIES, f'''CREATE TABLE {_ENTRIES} (
        run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL, attempt INTEGER NOT NULL CHECK(attempt>=0),
        state_transition_sequence INTEGER NOT NULL CHECK(state_transition_sequence>=1),
        previous_state TEXT NOT NULL CHECK(previous_state IN ({_STATES})),
        state TEXT NOT NULL CHECK(state IN ({_STATES})), occurred_at REAL NOT NULL,
        PRIMARY KEY(run_id,state_transition_sequence), CHECK(previous_state<>state))'''),
    ('index', 'idx_platform_workbench_run_owner_state_sequence', f'''CREATE INDEX
        idx_platform_workbench_run_owner_state_sequence ON {_ENTRIES}
        (owner_id,state,run_id,state_transition_sequence DESC)'''),
    ('index', 'idx_platform_workbench_run_attempt_sequence', f'''CREATE INDEX
        idx_platform_workbench_run_attempt_sequence ON {_ENTRIES}
        (owner_id,run_id,attempt,state_transition_sequence)'''),
    ('index', 'idx_platform_workbench_run_candidates', '''CREATE INDEX
        idx_platform_workbench_run_candidates ON runs(owner_id,run_id)
        WHERE state IN ('failed','unknown','waiting_approval')'''),
)
_TABLES = (_META, _ENTRIES)


def _sql(raw):
    parts = re.split(r"('(?:[^']|'')*')", raw or '')
    return ''.join(part if index % 2 else re.sub(r'\s+', ' ', part).lower()
                   for index, part in enumerate(parts)).strip().rstrip(';')


def inspect_platform_run_inbox_schema(conn, *, allow_missing=False):
    """Validate exact additive objects without DDL, even when a route is off."""
    rows = conn.execute(
        'SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND '
        "(name GLOB 'platform_workbench_run_*' OR name GLOB 'idx_platform_workbench_run_*' "
        'OR tbl_name IN (?,?))', _TABLES).fetchall()
    if not rows and allow_missing:
        return False
    actual = {row[1]: (row[0], _sql(row[2])) for row in rows}
    expected = {name: (kind, _sql(sql)) for kind, name, sql in _SCHEMA}
    if actual != expected:
        raise PlatformRepositoryError('platform_run_inbox_schema')
    versions = conn.execute(
        f'SELECT singleton,schema_version,minimum_reader_version FROM {_META} LIMIT 2').fetchall()
    if len(versions) != 1 or tuple(versions[0]) != (1, 1, 1):
        raise PlatformRepositoryError('platform_run_inbox_schema')
    return True


def apply_platform_run_inbox_schema(conn):
    """Apply only inside the coordinator's already-admitted writer transaction."""
    if not conn.in_transaction:
        raise PlatformRepositoryError('platform_run_inbox_transaction_required')
    if inspect_platform_run_inbox_schema(conn, allow_missing=True):
        return False
    for _, _, sql in _SCHEMA:
        conn.execute(sql)
    conn.execute(f'INSERT INTO {_META} VALUES(1,1,1)')
    inspect_platform_run_inbox_schema(conn)
    return True


def _timestamp(value):
    try:
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 253402300799:
            raise ValueError()
        return datetime.fromtimestamp(value, timezone.utc).isoformat(  # noqa: UP017 - Python 3.10
            timespec='microseconds').replace('+00:00', 'Z')
    except (ValueError, TypeError, OverflowError, OSError):
        raise PlatformRepositoryError('platform_run_inbox_evidence') from None


def record_run_transition_in_transaction(conn, owner_id, run_id, previous_state, *, now):
    """Append proof after a source state write, atomically with that same write.

    Same-state writes, initial rows and a wholly absent optional schema do not
    invent an entry. Sequence is local to a Run and independent of run events.
    """
    if not conn.in_transaction:
        raise PlatformRepositoryError('platform_run_inbox_transaction_required')
    if not inspect_platform_run_inbox_schema(conn, allow_missing=True):
        return
    row = conn.execute('SELECT attempt,state FROM runs WHERE owner_id=? AND run_id=?',
                       (owner_id, run_id)).fetchone()
    if row is None:
        raise PlatformRepositoryError('run_not_found')
    attempt, state = row[0], row[1]
    if previous_state == state:
        return
    _timestamp(now)
    if type(attempt) is not int or not 0 <= attempt <= MAX_INBOX_SEQUENCE:
        raise PlatformRepositoryError('platform_run_inbox_evidence')
    prior = conn.execute(f'SELECT state_transition_sequence FROM {_ENTRIES} '
        'WHERE run_id=? ORDER BY state_transition_sequence DESC LIMIT 1', (run_id,)).fetchone()
    sequence = prior[0] + 1 if prior is not None else 1
    if sequence > MAX_INBOX_SEQUENCE:
        raise PlatformRepositoryError('platform_run_inbox_evidence')
    conn.execute(f'INSERT INTO {_ENTRIES}(run_id,owner_id,attempt,state_transition_sequence,'
        'previous_state,state,occurred_at) VALUES(?,?,?,?,?,?,?)',
        (run_id, owner_id, attempt, sequence, previous_state, state, now))


class PlatformRunInboxMixin:
    def migrate_platform_run_inbox(self, *, enabled=False, artifact_root=None, backup_root=None):
        """Explicit standalone migration; W3 coordinator can apply both atomically."""
        if enabled is not True:
            raise PlatformRepositoryError('platform_run_inbox_migration_disabled')
        try:
            with closing(self._connect()) as conn:
                if inspect_platform_run_inbox_schema(conn, allow_missing=True):
                    return {'migration': 'platform_workbench_run_state_v1', 'applied': False}
            if artifact_root is None or backup_root is None:
                raise PlatformRepositoryError('platform_run_inbox_backup_required')
            from hub.infrastructure.platform_backup import (
                BackupError,
                PlatformBackupService,
            )
            try:
                PlatformBackupService().create_backup(self.db_path, Path(artifact_root), Path(backup_root))
            except (BackupError, sqlite3.Error, OSError, TypeError, ValueError):
                raise PlatformRepositoryError('platform_run_inbox_backup_failed') from None
            with closing(self._connect()) as conn:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    applied = apply_platform_run_inbox_schema(conn)
                    conn.execute('COMMIT')
                    return {'migration': 'platform_workbench_run_state_v1', 'applied': applied}
                finally:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
        except sqlite3.Error:
            raise PlatformRepositoryError('platform_run_inbox_schema') from None


def _cursor(actor, after):
    raw = json.dumps([1, actor_scope(actor), after], separators=(',', ':')).encode('utf-8')
    return 'pr1.' + base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _after(actor, cursor):
    if cursor is None:
        return ''
    try:
        if type(cursor) is not str or len(cursor) > 2048 or not cursor.startswith('pr1.'):
            raise ValueError()
        encoded = cursor[4:]
        raw = json.loads(base64.b64decode(encoded + '=' * (-len(encoded) % 4),
                                         altchars=b'-_', validate=True))
        if (type(raw) is not list or len(raw) != 3 or type(raw[0]) is not int or raw[0] != 1
                or raw[1] != actor_scope(actor) or type(raw[2]) is not str
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}', raw[2])
                or _cursor(actor, raw[2]) != cursor):
            raise ValueError()
        return raw[2]
    except (ValueError, TypeError, UnicodeError):
        raise InboxError('invalid_inbox_cursor') from None


def _authority(row):
    return 'revision-' + canonical_digest([row['run_id'], row['attempt'], row['state'],
                                          row['updated_at'], row['state_transition_sequence']])


def _entry_digest(row):
    return canonical_digest([row['run_id'], row['owner_id'], row['attempt'],
        row['state_transition_sequence'], row['previous_state'], row['state'], row['occurred_at']])


def _occurrence(row, source_revision):
    if (type(row['attempt']) is not int or not 0 <= row['attempt'] <= MAX_INBOX_SEQUENCE
            or type(row['state_transition_sequence']) is not int
            or not 1 <= row['state_transition_sequence'] <= MAX_INBOX_SEQUENCE):
        raise PlatformRepositoryError('platform_run_inbox_evidence')
    notice = _NOTICES[row['state']]
    return InboxOccurrence(row['owner_id'], 'platform', row['run_id'],
        f"attempt-{row['attempt']}:transition-{row['state_transition_sequence']}",
        source_revision, notice, _timestamp(row['occurred_at']), notice, _entry_digest(row))


class PlatformRunInboxObserver:
    """Owner-scoped metadata snapshots; no execution or approval methods."""
    def __init__(self, repository):
        self.repository = repository

    def _source_connect(self):
        """Open a real read-only snapshot without the shared WAL setup PRAGMA."""
        path = Path(self.repository.db_path)
        if path.is_symlink() or not path.is_file():
            raise PlatformRepositoryError('platform_store')
        conn = None
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True,
                                   timeout=10, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only=ON')
            return conn
        except sqlite3.Error:
            if conn is not None:
                conn.close()
            raise PlatformRepositoryError('platform_store') from None

    @staticmethod
    def _page(occurrences=(), resolutions=(), *, next_cursor=None, watermark='platform-run-v1',
              status='ok', warning=None):
        return InboxObservationPage(tuple(occurrences), tuple(resolutions), next_cursor,
                                    watermark, status, warning)

    def observe(self, actor, *, after_cursor, limit):
        validate_actor(actor)
        if type(limit) is not int or not 1 <= limit <= MAX_SOURCE_CANDIDATES:
            raise InboxError('invalid_inbox_limit')
        after = _after(actor, after_cursor)
        try:
            with closing(self._source_connect()) as conn:
                conn.execute('BEGIN')
                inspect_platform_run_inbox_schema(conn)
                # Materialize the indexed candidate page before any joins or
                # latest-entry lookups. Exactly one bounded sweep per request.
                rows = conn.execute('''WITH candidates AS MATERIALIZED (
                    SELECT run_id,conversation_id,owner_id,attempt,state,updated_at FROM runs
                    INDEXED BY idx_platform_workbench_run_candidates
                    WHERE owner_id=? AND state IN ('failed','unknown','waiting_approval')
                    AND run_id>? ORDER BY run_id LIMIT ?)
                    SELECT r.run_id,r.owner_id,r.attempt,r.state,r.updated_at,
                           c.owner_id AS conversation_owner,e.attempt AS entry_attempt,
                           e.state AS entry_state,e.previous_state,e.occurred_at,
                           e.state_transition_sequence
                    FROM candidates r
                    LEFT JOIN conversations c ON c.conversation_id=r.conversation_id
                    LEFT JOIN platform_workbench_run_state_entries e ON e.run_id=r.run_id
                    AND e.owner_id=r.owner_id
                    AND e.state_transition_sequence=(SELECT state_transition_sequence
                        FROM platform_workbench_run_state_entries WHERE run_id=r.run_id
                        ORDER BY state_transition_sequence DESC LIMIT 1)''',
                    (actor, after, limit)).fetchall()
                rows = sorted(rows, key=lambda row: row['run_id'])
                occurrences, incomplete = [], False
                for row in rows:
                    if row['conversation_owner'] != actor:
                        continue
                    if (row['state_transition_sequence'] is None or row['attempt'] != row['entry_attempt']
                            or row['state'] != row['entry_state']):
                        incomplete = True
                        continue
                    occurrences.append(_occurrence(row, _authority(row)))
                # A full page is explicitly incomplete; no extra LIMIT+1
                # candidate is fetched to turn 32 into 33 source reads.
                full = len(rows) == limit
                warning = 'scan_incomplete' if full else 'evidence_unavailable' if incomplete else None
                return self._page(occurrences, next_cursor=_cursor(actor, rows[-1]['run_id']) if full else None,
                    watermark='snapshot-' + canonical_digest([actor_scope(actor), after,
                        [(row['run_id'], row['state_transition_sequence']) for row in rows]]),
                    status='partial' if warning else 'ok', warning=warning)
        except (sqlite3.Error, PlatformRepositoryError):
            return self._page(status='unavailable', warning='source_unavailable')

    @staticmethod
    def _validate_item(actor, occurrence):
        validate_actor(actor)
        if (type(occurrence) is not InboxOccurrence or occurrence.owner_id != actor
                or occurrence.source_kind != 'platform'):
            raise InboxError('inbox_item_not_found', 404)

    @staticmethod
    def _authorized_run(conn, actor, run_id):
        return conn.execute('SELECT r.run_id,r.owner_id,r.attempt,r.state,r.updated_at '
            'FROM runs r JOIN conversations c ON c.conversation_id=r.conversation_id '
            'WHERE r.owner_id=? AND r.run_id=? AND c.owner_id=?', (actor, run_id, actor)).fetchone()

    def authorize_item(self, actor, occurrence):
        try:
            self._validate_item(actor, occurrence)
        except InboxError as exc:
            if exc.code == 'inbox_item_not_found':
                return False
            raise
        try:
            with closing(self._source_connect()) as conn:
                conn.execute('BEGIN')
                inspect_platform_run_inbox_schema(conn)
                return self._authorized_run(conn, actor, occurrence.source_id) is not None
        except (sqlite3.Error, PlatformRepositoryError):
            raise InboxError('inbox_source_unavailable', 503) from None

    def inspect_occurrence(self, actor, occurrence):
        self._validate_item(actor, occurrence)
        try:
            with closing(self._source_connect()) as conn:
                conn.execute('BEGIN')
                inspect_platform_run_inbox_schema(conn)
                current = self._authorized_run(conn, actor, occurrence.source_id)
                if current is None:
                    raise InboxError('inbox_item_not_found', 404)
                match = _REVISION.fullmatch(occurrence.occurrence_revision)
                if match is None or any(int(value) > MAX_INBOX_SEQUENCE for value in match.groups()):
                    return self._page(status='partial', warning='evidence_unavailable')
                attempt, sequence = map(int, match.groups())
                entry = conn.execute(f'SELECT run_id,owner_id,attempt,state_transition_sequence,'
                    f'previous_state,state,occurred_at FROM {_ENTRIES} WHERE run_id=? '
                    'AND state_transition_sequence=? AND owner_id=? AND attempt=?',
                    (occurrence.source_id, sequence, actor, attempt)).fetchone()
                if (entry is None or _NOTICES.get(entry['state']) != occurrence.notice_class
                        or _entry_digest(entry) != occurrence.evidence_digest
                        or _timestamp(entry['occurred_at']) != occurrence.occurred_at):
                    return self._page(status='partial', warning='evidence_unavailable')
                later = conn.execute(f'SELECT state_transition_sequence,state FROM {_ENTRIES} '
                    'INDEXED BY idx_platform_workbench_run_attempt_sequence WHERE owner_id=? '
                    'AND run_id=? AND attempt=? AND state_transition_sequence>? '
                    'ORDER BY state_transition_sequence LIMIT 1',
                    (actor, occurrence.source_id, attempt, sequence)).fetchone()
                if later is not None and later['state'] != entry['state']:
                    resolution = InboxResolution('platform', occurrence.source_id,
                        occurrence.occurrence_revision, occurrence.notice_class, 'state_transition',
                        f"attempt-{attempt}:transition-{later['state_transition_sequence']}",
                        occurrence.evidence_digest)
                    return self._page(resolutions=(resolution,))
                latest = conn.execute(f'SELECT state_transition_sequence FROM {_ENTRIES} '
                    'WHERE run_id=? ORDER BY state_transition_sequence DESC LIMIT 1',
                    (occurrence.source_id,)).fetchone()
                revision = 'revision-' + canonical_digest([current['run_id'], current['attempt'],
                    current['state'], current['updated_at'], latest[0] if latest else None])
                if (current['attempt'] == attempt and current['state'] == entry['state']
                        and latest is not None and latest[0] == sequence):
                    return self._page((_occurrence(entry, revision),))
                return self._page(status='partial', warning='evidence_unavailable')
        except (sqlite3.Error, PlatformRepositoryError):
            return self._page(status='unavailable', warning='source_unavailable')
