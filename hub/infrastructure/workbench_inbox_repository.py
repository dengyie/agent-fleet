"""Optional inbox projection in platform.db; construction performs no I/O.

This repository is not a source observer or an authorization service. Callers
must freshly authorize source records. Reconciliation consumes a bounded,
validated observation envelope; absence, read markers and incomplete scans
never resolve source work. No routes or workers are enabled by this module.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import secrets
import sqlite3
import time

from hub.domain.workbench_inbox import (
    InboxError, InboxObservationPage, InboxOccurrence, MAX_INBOX_SEQUENCE,
    SOURCE_KINDS, StoredInboxItem, canonical_digest, validate_actor,
    validate_item_id, validate_request_id, validate_timestamp,
)

_SCHEMA = (
    ('table', 'workbench_inbox_schema_meta', '''CREATE TABLE workbench_inbox_schema_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL,
        minimum_reader_version INTEGER NOT NULL)'''),
    ('table', 'workbench_inbox_items', '''CREATE TABLE workbench_inbox_items (
        inbox_cursor INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id TEXT NOT NULL UNIQUE, owner_id TEXT NOT NULL, source_kind TEXT NOT NULL
            CHECK(source_kind IN ('platform','native','queue','workflow')),
        source_id TEXT NOT NULL, occurrence_revision TEXT NOT NULL, source_revision TEXT NOT NULL,
        notice_class TEXT NOT NULL, occurred_at TEXT NOT NULL, summary_code TEXT NOT NULL,
        evidence_digest TEXT, source_status TEXT NOT NULL CHECK(source_status IN ('ok','partial','unavailable')),
        read_at TEXT, resolved_at TEXT, resolution_kind TEXT, resolution_revision TEXT, resolution_digest TEXT,
        UNIQUE(owner_id,source_kind,source_id,occurrence_revision,notice_class),
        CHECK((resolved_at IS NULL AND resolution_kind IS NULL AND resolution_revision IS NULL AND resolution_digest IS NULL)
           OR (resolved_at IS NOT NULL AND resolution_kind IS NOT NULL AND resolution_revision IS NOT NULL)))'''),
    ('index', 'idx_workbench_inbox_owner_cursor', '''CREATE INDEX idx_workbench_inbox_owner_cursor
        ON workbench_inbox_items(owner_id,inbox_cursor)'''),
    ('index', 'idx_workbench_inbox_owner_read', '''CREATE INDEX idx_workbench_inbox_owner_read
        ON workbench_inbox_items(owner_id,read_at,inbox_cursor)'''),
    ('index', 'idx_workbench_inbox_owner_resolved', '''CREATE INDEX idx_workbench_inbox_owner_resolved
        ON workbench_inbox_items(owner_id,resolved_at,inbox_cursor)'''),
    ('table', 'workbench_inbox_read_receipts', '''CREATE TABLE workbench_inbox_read_receipts (
        owner_id TEXT NOT NULL, request_id_digest TEXT NOT NULL, request_digest TEXT NOT NULL,
        item_id TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,request_id_digest),
        FOREIGN KEY(item_id) REFERENCES workbench_inbox_items(item_id))'''),
    ('table', 'workbench_inbox_projection_state', '''CREATE TABLE workbench_inbox_projection_state (
        owner_id TEXT NOT NULL, source_kind TEXT NOT NULL
            CHECK(source_kind IN ('platform','native','queue','workflow')),
        revision INTEGER NOT NULL CHECK(revision>=1), scan_cursor TEXT, snapshot_watermark TEXT NOT NULL,
        source_status TEXT NOT NULL CHECK(source_status IN ('ok','partial','unavailable')),
        last_success_at TEXT, warning_code TEXT,
        PRIMARY KEY(owner_id,source_kind))'''),
)
_NAMES = tuple(name for _, name, _ in _SCHEMA)
_TABLES = tuple(name for kind, name, _ in _SCHEMA if kind == 'table')
_MAX_REVISION = (1 << 53) - 1


def _sql(value):
    parts = re.split(r"('(?:[^']|'')*')", value or '')
    return ''.join(part if index % 2 else re.sub(r'\s+', ' ', part).lower()
                   for index, part in enumerate(parts)).strip().rstrip(';')


def inspect_inbox_schema(connection, *, allow_missing=False):
    """Read-only inspection, including constraints and unexpected triggers."""
    rows = connection.execute(
        'SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND '
        "(name GLOB 'workbench_inbox_*' OR name GLOB 'idx_workbench_inbox_*' OR tbl_name IN ("
        + ','.join('?' for _ in _TABLES) + '))', _TABLES).fetchall()
    if not rows and allow_missing:
        return False
    objects = {row[1]: (row[0], _sql(row[2])) for row in rows}
    expected = {name: (kind, _sql(sql)) for kind, name, sql in _SCHEMA}
    if objects != expected:
        raise InboxError('inbox_schema_unsupported', 503)
    if connection.execute('SELECT 1 FROM sqlite_master WHERE type=\'trigger\' AND tbl_name IN (' +
                          ','.join('?' for _ in _TABLES) + ') LIMIT 1', _TABLES).fetchone():
        raise InboxError('inbox_schema_unsupported', 503)
    versions = connection.execute(
        'SELECT singleton,schema_version,minimum_reader_version FROM workbench_inbox_schema_meta LIMIT 2').fetchall()
    if len(versions) != 1 or tuple(versions[0]) != (1, 1, 1):
        raise InboxError('inbox_schema_unsupported', 503)
    return True


class WorkbenchInboxRepository:
    def __init__(self, db_path, *, clock=time.time):
        self.db_path, self.clock = Path(db_path), clock

    def _connect(self, *, read_only=False):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise InboxError('inbox_store_unavailable', 503)
        connection = sqlite3.connect(self.db_path.resolve().as_uri() + ('?mode=ro' if read_only else '?mode=rw'),
                                     uri=True, timeout=10, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            return connection
        except BaseException:
            connection.close()
            raise

    @staticmethod
    def _base_schema(connection):
        row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None or row[0] not in ('3', '4', '5'):
            raise InboxError('inbox_platform_schema_required', 503)
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('runs','conversations','messages')")}
        if tables != {'runs', 'conversations', 'messages'}:
            raise InboxError('inbox_platform_schema_required', 503)

    def _now(self):
        try:
            now = self.clock()
            if type(now) not in (int, float) or not 0 <= now <= 253402300799 or not math.isfinite(now):
                raise ValueError()
            return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        except (ValueError, TypeError, OverflowError, OSError):
            raise InboxError('inbox_clock_unavailable', 503) from None

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            with closing(self._connect(read_only=not write)) as connection:
                connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                try:
                    self._base_schema(connection)
                    inspect_inbox_schema(connection)
                    yield connection
                    if write:
                        connection.execute('COMMIT')
                finally:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
        except sqlite3.Error:
            raise InboxError('inbox_store_unavailable', 503) from None

    @staticmethod
    def _apply_schema(connection):
        for _, _, sql in _SCHEMA:
            connection.execute(sql)
        connection.execute('INSERT INTO workbench_inbox_schema_meta VALUES(1,1,1)')

    def migrate(self, *, enabled=False, artifact_root=None, backup_root=None):
        """Install only after platform DB+artifacts prebackup.

        The deployment coordinator must freeze platform writers across backup
        and migration. BEGIN IMMEDIATE revalidates after writer admission;
        there is no claim of a transaction with session/command databases.
        """
        if enabled is not True:
            raise InboxError('inbox_migration_disabled', 503)
        try:
            with closing(self._connect(read_only=True)) as connection:
                self._base_schema(connection)
                if inspect_inbox_schema(connection, allow_missing=True):
                    return False
            if artifact_root is None or backup_root is None:
                raise InboxError('inbox_backup_required', 503)
            from hub.infrastructure.platform_backup import PlatformBackupService
            try:
                PlatformBackupService().create_backup(self.db_path, Path(artifact_root), Path(backup_root))
            except Exception:
                raise InboxError('inbox_backup_failed', 503) from None
            with closing(self._connect()) as connection:
                connection.execute('BEGIN IMMEDIATE')
                try:
                    self._base_schema(connection)
                    if inspect_inbox_schema(connection, allow_missing=True):
                        return False
                    self._apply_schema(connection)
                    inspect_inbox_schema(connection)
                    connection.execute('COMMIT')
                    return True
                finally:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
        except sqlite3.Error:
            raise InboxError('inbox_store_unavailable', 503) from None

    @staticmethod
    def _source_kind(kind):
        if not isinstance(kind, str) or kind not in SOURCE_KINDS:
            raise InboxError('invalid_inbox_source')
        return kind

    @staticmethod
    def _stored(row):
        if row is None:
            raise InboxError('inbox_item_not_found', 404)
        try:
            occurrence = InboxOccurrence(**{key: row[key] for key in (
                'owner_id', 'source_kind', 'source_id', 'occurrence_revision', 'source_revision',
                'notice_class', 'occurred_at', 'summary_code', 'evidence_digest')})
            return StoredInboxItem(row['item_id'], row['inbox_cursor'], occurrence,
                                   row['source_status'], row['read_at'], row['resolved_at'])
        except (InboxError, KeyError, IndexError, TypeError):
            raise InboxError('inbox_record_invalid', 503) from None

    @staticmethod
    def _scan_state(connection, actor, kind):
        row = connection.execute(
            'SELECT revision,scan_cursor,snapshot_watermark,source_status,last_success_at,warning_code '
            'FROM workbench_inbox_projection_state WHERE owner_id=? AND source_kind=?', (actor, kind)).fetchone()
        if row is None:
            return {'revision': 0, 'scan_cursor': None, 'snapshot_watermark': None,
                    'source_status': 'unavailable', 'last_success_at': None, 'warning_code': None}
        if type(row['revision']) is not int or not 1 <= row['revision'] <= _MAX_REVISION:
            raise InboxError('inbox_record_invalid', 503)
        try:
            InboxObservationPage((), (), row['scan_cursor'], row['snapshot_watermark'],
                                 row['source_status'], row['warning_code'])
            if row['last_success_at'] is not None:
                validate_timestamp(row['last_success_at'])
        except InboxError:
            raise InboxError('inbox_record_invalid', 503) from None
        return dict(row)

    def projection_state(self, actor, source_kind):
        validate_actor(actor)
        self._source_kind(source_kind)
        with self._transaction() as connection:
            return self._scan_state(connection, actor, source_kind)

    def reconcile_page(self, actor, source_kind, page: InboxObservationPage, *, expected_scan_revision=0):
        return self._reconcile_page(actor, source_kind, page,
            expected_scan_revision=expected_scan_revision, advance_scan=True)

    def reconcile_occurrence(self, actor, source_kind, page: InboxObservationPage, *, expected_scan_revision=0):
        """Apply a freshly inspected occurrence without replacing sweep progress."""
        if type(page) is not InboxObservationPage or page.next_scan_cursor is not None:
            raise InboxError('invalid_inbox_observation')
        return self._reconcile_page(actor, source_kind, page,
            expected_scan_revision=expected_scan_revision, advance_scan=False)

    def _reconcile_page(self, actor, source_kind, page, *, expected_scan_revision, advance_scan):
        validate_actor(actor)
        self._source_kind(source_kind)
        if (type(page) is not InboxObservationPage or type(expected_scan_revision) is not int
                or not 0 <= expected_scan_revision < _MAX_REVISION
                or any(row.owner_id != actor or row.source_kind != source_kind for row in page.occurrences)
                or any(row.source_kind != source_kind for row in page.resolutions)
                or len({row.key for row in page.occurrences}) != len(page.occurrences)
                or len({row.key for row in page.resolutions}) != len(page.resolutions)):
            raise InboxError('invalid_inbox_observation')
        now = self._now()
        with self._transaction(write=True) as connection:
            state = self._scan_state(connection, actor, source_kind)
            if state['revision'] != expected_scan_revision:
                raise InboxError('inbox_scan_conflict', 409)
            for item in page.occurrences:
                row = connection.execute(
                    'SELECT * FROM workbench_inbox_items WHERE owner_id=? AND source_kind=? '
                    'AND source_id=? AND occurrence_revision=? AND notice_class=?', item.key).fetchone()
                if row is None:
                    connection.execute(
                        'INSERT INTO workbench_inbox_items(item_id,owner_id,source_kind,source_id,occurrence_revision,'
                        'source_revision,notice_class,occurred_at,summary_code,evidence_digest,source_status) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?,?)', ('wbi_' + secrets.token_hex(16), item.owner_id,
                            item.source_kind, item.source_id, item.occurrence_revision, item.source_revision,
                            item.notice_class, item.occurred_at, item.summary_code, item.evidence_digest, page.source_status))
                else:
                    original = self._stored(row)
                    if original.occurrence.evidence_digest != item.evidence_digest:
                        raise InboxError('inbox_occurrence_conflict', 409)
                    # Read/resolved state and first occurrence time survive an
                    # observer refresh, including stale unresolved evidence.
                    if original.resolved_at is None:
                        connection.execute('UPDATE workbench_inbox_items SET source_revision=?,source_status=? '
                            'WHERE inbox_cursor=?', (item.source_revision, page.source_status, original.inbox_cursor))
            for evidence in page.resolutions:
                row = connection.execute(
                    'SELECT * FROM workbench_inbox_items WHERE owner_id=? AND source_kind=? AND source_id=? '
                    'AND occurrence_revision=? AND notice_class=?', (actor, *evidence.key)).fetchone()
                if row is None:
                    continue
                item = self._stored(row)
                if item.resolved_at is not None:
                    if (row['resolution_kind'], row['resolution_revision'], row['resolution_digest']) != (
                            evidence.evidence_kind, evidence.evidence_revision, evidence.evidence_digest):
                        raise InboxError('inbox_resolution_conflict', 409)
                    continue
                if (item.occurrence.evidence_digest != evidence.evidence_digest
                        or item.occurrence.source_revision == evidence.evidence_revision):
                    raise InboxError('inbox_resolution_conflict', 409)
                if item.resolved_at is None:
                    connection.execute('UPDATE workbench_inbox_items SET resolved_at=?,source_revision=?,source_status=\'ok\','
                        'resolution_kind=?,resolution_revision=?,resolution_digest=? WHERE inbox_cursor=?',
                        (now, evidence.evidence_revision, evidence.evidence_kind, evidence.evidence_revision,
                         evidence.evidence_digest, item.inbox_cursor))
            if advance_scan:
                connection.execute('INSERT INTO workbench_inbox_projection_state '
                    '(owner_id,source_kind,revision,scan_cursor,snapshot_watermark,source_status,last_success_at,warning_code) '
                    'VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(owner_id,source_kind) DO UPDATE SET '
                    'revision=excluded.revision,scan_cursor=excluded.scan_cursor,snapshot_watermark=excluded.snapshot_watermark,'
                    'source_status=excluded.source_status,last_success_at=excluded.last_success_at,warning_code=excluded.warning_code',
                    (actor, source_kind, expected_scan_revision + 1, page.next_scan_cursor, page.snapshot_watermark,
                     page.source_status, now if page.source_status == 'ok' else state['last_success_at'], page.warning_code))
            return {'revision': expected_scan_revision + int(advance_scan), 'observed': len(page.occurrences),
                    'resolution_evidence': len(page.resolutions)}

    def page(self, actor, *, limit=50, snapshot_cursor=None, before_cursor=None):
        validate_actor(actor)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise InboxError('invalid_inbox_limit')
        if (snapshot_cursor is not None and (type(snapshot_cursor) is not int or not 0 <= snapshot_cursor <= MAX_INBOX_SEQUENCE)
                or before_cursor is not None and (type(before_cursor) is not int or snapshot_cursor is None
                                                  or not 1 <= before_cursor <= snapshot_cursor)):
            raise InboxError('invalid_inbox_cursor')
        with self._transaction() as connection:
            high = connection.execute(
                'SELECT COALESCE(MAX(inbox_cursor),0) FROM workbench_inbox_items WHERE owner_id=?', (actor,)).fetchone()[0]
            snapshot = high if snapshot_cursor is None else snapshot_cursor
            if snapshot > high:
                raise InboxError('invalid_inbox_cursor')
            seek = '' if before_cursor is None else ' AND inbox_cursor<?'
            values = (actor, snapshot) + (() if before_cursor is None else (before_cursor,)) + (limit,)
            rows = connection.execute('SELECT * FROM workbench_inbox_items INDEXED BY idx_workbench_inbox_owner_cursor '
                'WHERE owner_id=? AND inbox_cursor<=?' + seek + ' ORDER BY inbox_cursor DESC LIMIT ?', values).fetchall()
            next_before = rows[-1]['inbox_cursor'] if len(rows) == limit and rows[-1]['inbox_cursor'] > 1 else None
            return {'items': tuple(self._stored(row) for row in rows), 'snapshot_cursor': snapshot,
                    'next_before_cursor': next_before}

    def get(self, actor, item_id):
        validate_actor(actor)
        validate_item_id(item_id)
        with self._transaction() as connection:
            return self._stored(connection.execute(
                'SELECT * FROM workbench_inbox_items WHERE owner_id=? AND item_id=?', (actor, item_id)).fetchone())

    def mark_read(self, actor, item_id, request_id, *, now=None):
        validate_actor(actor)
        validate_item_id(item_id)
        validate_request_id(request_id)
        now = self._now() if now is None else validate_timestamp(now)
        request_id_digest = canonical_digest(request_id)
        digest = canonical_digest([actor, item_id, request_id])
        with self._transaction(write=True) as connection:
            row = connection.execute('SELECT * FROM workbench_inbox_items WHERE owner_id=? AND item_id=?',
                                     (actor, item_id)).fetchone()
            self._stored(row)
            prior = connection.execute('SELECT request_digest FROM workbench_inbox_read_receipts '
                'WHERE owner_id=? AND request_id_digest=?', (actor, request_id_digest)).fetchone()
            if prior is not None and prior['request_digest'] != digest:
                raise InboxError('idempotency_conflict', 409)
            if prior is None:
                connection.execute('INSERT INTO workbench_inbox_read_receipts VALUES(?,?,?,?,?)',
                                   (actor, request_id_digest, digest, item_id, now))
                connection.execute('UPDATE workbench_inbox_items SET read_at=COALESCE(read_at,?) '
                                   'WHERE owner_id=? AND item_id=?', (now, actor, item_id))
            return self._stored(connection.execute('SELECT * FROM workbench_inbox_items WHERE owner_id=? AND item_id=?',
                                                   (actor, item_id)).fetchone())
