"""Optional, bounded Muse catalog over the existing platform database.

Construction and GETs never create stores, bindings, receipts or schemas. The
source service authorizes the exact account revision before every invocation.
Refresh is explicitly split around network I/O: claim and complete each hold
one short SQLite transaction and never consult the Muse source themselves.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import sqlite3
import time

from hub.infrastructure.platform_db_base import PlatformRepositoryError

from hub.domain.workbench_muse import (
    MAX_CATALOG_CURSOR, MAX_SAFE_INTEGER, MUSE_WARNING_CODES, MuseWorkbenchBinding,
    MuseWorkbenchError, validate_actor, validate_binding_id, validate_digest,
    validate_identifier, validate_limit, validate_request_id, validate_revision,
    validate_text, validate_timestamp,
)

MAX_ACCOUNTS_PER_OWNER = 100
MAX_BINDINGS_PER_REVISION = 200
MAX_BINDINGS_PER_OWNER = 10000
MAX_REFRESH_RECEIPTS_PER_OWNER = 10000

_SCHEMA = (
    ('table', 'workbench_muse_schema_meta', '''CREATE TABLE workbench_muse_schema_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL,
        minimum_reader_version INTEGER NOT NULL)'''),
    ('table', 'workbench_muse_bindings', '''CREATE TABLE workbench_muse_bindings (
        binding_id TEXT PRIMARY KEY NOT NULL, owner_id TEXT NOT NULL,
        account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
        upstream_session_id TEXT NOT NULL, catalog_generation INTEGER NOT NULL CHECK(catalog_generation>=1),
        created_at TEXT NOT NULL, UNIQUE(owner_id,account_id,connection_revision,upstream_session_id))'''),
    ('index', 'idx_workbench_muse_bindings_owner', '''CREATE INDEX idx_workbench_muse_bindings_owner
        ON workbench_muse_bindings(owner_id,binding_id)'''),
    ('trigger', 'workbench_muse_bindings_no_update', '''CREATE TRIGGER workbench_muse_bindings_no_update
        BEFORE UPDATE ON workbench_muse_bindings BEGIN SELECT RAISE(ABORT,'immutable muse binding'); END'''),
    ('trigger', 'workbench_muse_bindings_no_delete', '''CREATE TRIGGER workbench_muse_bindings_no_delete
        BEFORE DELETE ON workbench_muse_bindings BEGIN SELECT RAISE(ABORT,'immutable muse binding'); END'''),
    ('table', 'workbench_muse_catalog', '''CREATE TABLE workbench_muse_catalog (
        catalog_cursor INTEGER PRIMARY KEY AUTOINCREMENT,
        binding_id TEXT NOT NULL UNIQUE REFERENCES workbench_muse_bindings(binding_id),
        owner_id TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
        display_name TEXT NOT NULL, activity_at TEXT,
        activity_state TEXT NOT NULL CHECK(activity_state IN ('unknown','idle','running')),
        refreshed_at TEXT NOT NULL, source_status TEXT NOT NULL CHECK(source_status IN ('partial','unavailable')))'''),
    ('index', 'idx_workbench_muse_catalog_owner_account_cursor', '''CREATE INDEX idx_workbench_muse_catalog_owner_account_cursor
        ON workbench_muse_catalog(owner_id,account_id,connection_revision,catalog_cursor)'''),
    ('table', 'workbench_muse_refresh_state', '''CREATE TABLE workbench_muse_refresh_state (
        owner_id TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK(generation>=1),
        state TEXT NOT NULL CHECK(state IN ('refreshing','partial','unavailable')),
        warning_code TEXT, refreshed_at TEXT, request_id_digest TEXT, request_digest TEXT,
        PRIMARY KEY(owner_id,account_id,connection_revision))'''),
    ('table', 'workbench_muse_refresh_receipts', '''CREATE TABLE workbench_muse_refresh_receipts (
        owner_id TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
        request_id_digest TEXT NOT NULL, request_digest TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK(generation>=1),
        state TEXT NOT NULL CHECK(state IN ('refreshing','partial','unavailable')), created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,account_id,connection_revision,request_id_digest))'''),
    ('index', 'idx_workbench_muse_refresh_owner_request', '''CREATE INDEX idx_workbench_muse_refresh_owner_request
        ON workbench_muse_refresh_receipts(owner_id,request_id_digest)'''),
)
_TABLES = tuple(name for kind, name, _ in _SCHEMA if kind == 'table')


def _sql(value):
    parts = re.split(r"('(?:[^']|'')*')", value or '')
    return ''.join(part if index % 2 else re.sub(r'\s+', ' ', part).lower()
                   for index, part in enumerate(parts)).strip().rstrip(';')


def inspect_workbench_muse_schema(connection, *, allow_missing=False):
    """Reject partial/future domains, missing constraints and added triggers."""
    try:
        rows = connection.execute(
            'SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND '
            "(name GLOB 'workbench_muse_*' OR name GLOB 'idx_workbench_muse_*' OR tbl_name IN ("
            + ','.join('?' for _ in _TABLES) + '))', _TABLES).fetchall()
        if not rows and allow_missing:
            return False
        actual = {row[1]: (row[0], _sql(row[2])) for row in rows}
        expected = {name: (kind, _sql(sql)) for kind, name, sql in _SCHEMA}
        if len(rows) != len(expected) or actual != expected:
            raise MuseWorkbenchError('muse_schema_unsupported', 503)
        versions = connection.execute(
            'SELECT singleton,schema_version,minimum_reader_version FROM workbench_muse_schema_meta LIMIT 2').fetchall()
        if len(versions) != 1 or tuple(versions[0]) != (1, 1, 1):
            raise MuseWorkbenchError('muse_schema_unsupported', 503)
        return True
    except sqlite3.Error:
        raise MuseWorkbenchError('muse_schema_unsupported', 503) from None


def apply_workbench_muse_schema(connection):
    """Only the explicit guarded migration calls this DDL helper."""
    for _, _, sql in _SCHEMA:
        connection.execute(sql)
    connection.execute('INSERT INTO workbench_muse_schema_meta VALUES(1,1,1)')


def migrate_platform_muse(platform, *, enabled=False, artifact_root=None, backup_root=None):
    """Freeze platform writes across verified DB+artifact prebackup and DDL."""
    if enabled is not True:
        raise MuseWorkbenchError('muse_migration_disabled', 503)
    repository = WorkbenchMuseRepository(platform.db_path)
    try:
        with closing(repository._connect(read_only=True)) as connection:
            repository._base_schema(connection)
            if inspect_workbench_muse_schema(connection, allow_missing=True):
                return False
        if artifact_root is None or backup_root is None:
            raise MuseWorkbenchError('muse_backup_required', 503)
        from hub.infrastructure.platform_backup import PlatformBackupService
        from hub.platform.artifact_lock import artifact_snapshot_barrier
        with artifact_snapshot_barrier(Path(artifact_root)):
            with closing(platform._connect()) as connection:
                connection.execute('BEGIN IMMEDIATE')
                try:
                    repository._base_schema(connection)
                    if inspect_workbench_muse_schema(connection, allow_missing=True):
                        return False
                    platform._inspect_reader_schemas(connection)
                    try:
                        PlatformBackupService()._create_backup_under_barrier(
                            platform.db_path, Path(artifact_root), Path(backup_root))
                    except Exception:
                        raise MuseWorkbenchError('muse_backup_failed', 503) from None
                    apply_workbench_muse_schema(connection)
                    inspect_workbench_muse_schema(connection)
                    platform._inspect_reader_schemas(connection)
                    connection.execute('COMMIT')
                    return True
                finally:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
    except MuseWorkbenchError:
        raise
    except (sqlite3.Error, PlatformRepositoryError, OSError, TypeError, ValueError):
        raise MuseWorkbenchError('muse_migration_failed', 503) from None


class WorkbenchMuseRepository:
    def __init__(self, db_path, *, clock=time.time):
        self.db_path, self.clock = Path(db_path), clock

    def _connect(self, *, read_only=False):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise MuseWorkbenchError('muse_store_unavailable', 503)
        connection = sqlite3.connect(self.db_path.resolve().as_uri() + ('?mode=ro' if read_only else '?mode=rw'),
                                     uri=True, timeout=10, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            if read_only:
                connection.execute('PRAGMA query_only=ON')
            return connection
        except BaseException:
            connection.close()
            raise

    @staticmethod
    def _base_schema(connection):
        row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None or row[0] not in ('3', '4', '5'):
            raise MuseWorkbenchError('muse_platform_schema_required', 503)
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('runs','conversations','messages')")}
        if tables != {'runs', 'conversations', 'messages'}:
            raise MuseWorkbenchError('muse_platform_schema_required', 503)

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            with closing(self._connect(read_only=not write)) as connection:
                connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                try:
                    self._base_schema(connection)
                    inspect_workbench_muse_schema(connection)
                    yield connection
                    if write:
                        connection.execute('COMMIT')
                finally:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
        except (sqlite3.Error, OSError):
            raise MuseWorkbenchError('muse_store_unavailable', 503) from None

    def inspect(self):
        try:
            if not self.db_path.exists() and not self.db_path.is_symlink():
                return False
            with closing(self._connect(read_only=True)) as connection:
                connection.execute('BEGIN')
                self._base_schema(connection)
                return inspect_workbench_muse_schema(connection, allow_missing=True)
        except (sqlite3.Error, OSError):
            raise MuseWorkbenchError('muse_store_unavailable', 503) from None

    def _now(self):
        try:
            now = self.clock()
            if type(now) not in (int, float) or not math.isfinite(now) or not 0 <= now <= 253402300799:
                raise ValueError()
            return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        except (ValueError, TypeError, OverflowError, OSError):
            raise MuseWorkbenchError('muse_clock_unavailable', 503) from None

    @staticmethod
    def _scope(owner, account, revision):
        return validate_actor(owner), validate_identifier(account), validate_revision(revision)

    @staticmethod
    def _stored_binding(row):
        if row is None:
            return None
        try:
            return MuseWorkbenchBinding(**dict(row))
        except (MuseWorkbenchError, TypeError, ValueError):
            raise MuseWorkbenchError('muse_record_invalid', 503) from None

    def get_binding(self, owner, binding_id):
        validate_actor(owner)
        validate_binding_id(binding_id)
        with self._transaction() as connection:
            row = connection.execute(
                'SELECT binding_id,owner_id,account_id,connection_revision,upstream_session_id,catalog_generation,created_at '
                'FROM workbench_muse_bindings WHERE owner_id=? AND binding_id=?', (owner, binding_id)).fetchone()
            return self._stored_binding(row)

    @staticmethod
    def _warnings(value):
        if value is None:
            return []
        try:
            if not isinstance(value, str) or len(value.encode('utf-8')) > 512:
                raise ValueError()
            warnings = json.loads(value)
            if (not isinstance(warnings, list) or len(warnings) > 10
                    or any(type(code) is not str or code not in MUSE_WARNING_CODES for code in warnings)
                    or len(set(warnings)) != len(warnings)
                    or json.dumps(warnings, separators=(',', ':')) != value):
                raise ValueError()
            return warnings
        except (ValueError, TypeError, UnicodeError):
            raise MuseWorkbenchError('muse_record_invalid', 503) from None

    @staticmethod
    def _elapsed(now, previous):
        try:
            validate_timestamp(previous)
            return (datetime.fromisoformat(now.replace('Z', '+00:00'))
                    - datetime.fromisoformat(previous.replace('Z', '+00:00'))).total_seconds()
        except (MuseWorkbenchError, ValueError, TypeError, OverflowError):
            raise MuseWorkbenchError('muse_record_invalid', 503) from None

    def page(self, owner, account_id, revision, *, limit=16, snapshot=None, before=None):
        scope = self._scope(owner, account_id, revision)
        validate_limit(limit)
        if snapshot is not None and (type(snapshot) is not int or not 0 <= snapshot <= MAX_CATALOG_CURSOR):
            raise MuseWorkbenchError('invalid_cursor')
        if before is not None and (type(before) is not int or snapshot is None or not 1 <= before <= snapshot):
            raise MuseWorkbenchError('invalid_cursor')
        now = self._now()
        with self._transaction() as connection:
            high = connection.execute('SELECT COALESCE(MAX(catalog_cursor),0) FROM workbench_muse_catalog '
                'WHERE owner_id=? AND account_id=? AND connection_revision=?', scope).fetchone()[0]
            if snapshot is None:
                snapshot = high
            if snapshot > high:
                raise MuseWorkbenchError('invalid_cursor')
            seek, parameters = ('', ()) if before is None else (' AND catalog_cursor<?', (before,))
            rows = connection.execute('SELECT catalog_cursor,binding_id,display_name,activity_at,activity_state,source_status,'
                '(SELECT COUNT(*) FROM workbench_muse_bindings b WHERE b.binding_id=workbench_muse_catalog.binding_id '
                'AND b.owner_id=workbench_muse_catalog.owner_id AND b.account_id=workbench_muse_catalog.account_id '
                'AND b.connection_revision=workbench_muse_catalog.connection_revision) AS binding_valid '
                'FROM workbench_muse_catalog INDEXED BY idx_workbench_muse_catalog_owner_account_cursor '
                'WHERE owner_id=? AND account_id=? AND connection_revision=? AND catalog_cursor<=?' + seek +
                ' ORDER BY catalog_cursor DESC LIMIT ?', (*scope, snapshot, *parameters, limit)).fetchall()
            state = connection.execute('SELECT state,warning_code,refreshed_at FROM workbench_muse_refresh_state '
                'WHERE owner_id=? AND account_id=? AND connection_revision=?', scope).fetchone()
            items = []
            try:
                for row in rows:
                    if row['binding_valid'] != 1:
                        raise MuseWorkbenchError('muse_record_invalid', 503)
                    validate_binding_id(row['binding_id'])
                    validate_text(row['display_name'], maximum=120, byte_limit=512)
                    validate_timestamp(row['activity_at'], nullable=True)
                    if row['activity_state'] not in ('unknown', 'idle', 'running') or row['source_status'] not in ('partial', 'unavailable'):
                        raise MuseWorkbenchError('muse_record_invalid', 503)
                    items.append({key: row[key] for key in ('binding_id', 'display_name', 'activity_at', 'activity_state', 'source_status')})
                warnings = self._warnings(state['warning_code']) if state else []
                refreshed_at = validate_timestamp(state['refreshed_at'], nullable=True) if state else None
                if state and state['state'] not in ('refreshing', 'partial', 'unavailable'):
                    raise MuseWorkbenchError('muse_record_invalid', 503)
            except MuseWorkbenchError:
                raise MuseWorkbenchError('muse_record_invalid', 503) from None
            status = 'unavailable' if state is None or state['state'] == 'unavailable' else 'partial'
            if 'upstream_pagination_unverified' not in warnings:
                warnings.append('upstream_pagination_unverified')
            if refreshed_at is not None and self._elapsed(now, refreshed_at) > 60 and 'catalog_stale' not in warnings:
                warnings.append('catalog_stale')
            has_more = bool(rows) and bool(connection.execute('SELECT 1 FROM workbench_muse_catalog '
                'WHERE owner_id=? AND account_id=? AND connection_revision=? AND catalog_cursor<? LIMIT 1',
                (*scope, rows[-1]['catalog_cursor'])).fetchone())
            return {'items': items, 'snapshot': snapshot, 'next_before': rows[-1]['catalog_cursor'] if has_more else None,
                    'has_more': has_more, 'source_status': status, 'warning_codes': warnings, 'refreshed_at': refreshed_at}

    @staticmethod
    def _receipt(connection, owner, account, revision, request_id_digest, request_digest):
        rows = connection.execute('SELECT account_id,connection_revision,request_id_digest,request_digest,generation,state,created_at '
            'FROM workbench_muse_refresh_receipts INDEXED BY idx_workbench_muse_refresh_owner_request '
            'WHERE owner_id=? AND request_id_digest=? LIMIT 2', (owner, request_id_digest)).fetchall()
        if not rows:
            return None
        if (len(rows) != 1 or rows[0]['account_id'] != account or rows[0]['connection_revision'] != revision
                or rows[0]['request_digest'] != request_digest):
            raise MuseWorkbenchError('muse_refresh_conflict', 409)
        row = rows[0]
        if (type(row['generation']) is not int or not 1 <= row['generation'] <= MAX_SAFE_INTEGER
                or row['state'] not in ('refreshing', 'partial', 'unavailable')):
            raise MuseWorkbenchError('muse_record_invalid', 503)
        try:
            validate_timestamp(row['created_at'])
        except MuseWorkbenchError:
            raise MuseWorkbenchError('muse_record_invalid', 503) from None
        return row

    @staticmethod
    def _result(row, *, claimed=False):
        return {'generation': row['generation'], 'state': row['state'],
                'request_id_digest': row['request_id_digest'], 'claimed': claimed}

    @staticmethod
    def _request(owner, account, revision, request_id, request_digest):
        scope = WorkbenchMuseRepository._scope(owner, account, revision)
        validate_request_id(request_id)
        validate_digest(request_digest)
        return scope, hashlib.sha256(request_id.encode('ascii')).hexdigest()

    def claim_refresh(self, owner, account_id, revision, request_id, request_digest):
        scope, request_hash = self._request(owner, account_id, revision, request_id, request_digest)
        now = self._now()
        with self._transaction(write=True) as connection:
            receipt = self._receipt(connection, *scope, request_hash, request_digest)
            if receipt is not None:
                return self._result(receipt)
            # Examine at most one current state per retained revision; a bounded
            # owner has at most 10000 retained receipt/binding generations.
            active = connection.execute('SELECT s.connection_revision,s.request_id_digest,r.created_at,r.state AS receipt_state,'
                'r.request_digest AS receipt_digest,s.request_digest '
                'FROM workbench_muse_refresh_state s LEFT JOIN workbench_muse_refresh_receipts r '
                'ON r.owner_id=s.owner_id AND r.account_id=s.account_id AND r.connection_revision=s.connection_revision '
                'AND r.request_id_digest=s.request_id_digest AND r.generation=s.generation '
                "WHERE s.owner_id=? AND s.account_id=? AND s.state='refreshing' LIMIT 2", (owner, account_id)).fetchall()
            if (len(active) > 1 or any(row['receipt_state'] != 'refreshing' or row['created_at'] is None
                    or row['receipt_digest'] != row['request_digest'] for row in active)):
                raise MuseWorkbenchError('muse_record_invalid', 503)
            if active and self._elapsed(now, active[0]['created_at']) <= 90:
                raise MuseWorkbenchError('muse_refresh_inflight', 409)
            latest = connection.execute('SELECT MAX(created_at) FROM workbench_muse_refresh_receipts '
                'WHERE owner_id=? AND account_id=?', (owner, account_id)).fetchone()[0]
            if latest is not None and self._elapsed(now, latest) < 30:
                raise MuseWorkbenchError('muse_refresh_rate_limited', 429)
            if connection.execute('SELECT COUNT(*) FROM workbench_muse_refresh_receipts WHERE owner_id=?', (owner,)).fetchone()[0] >= MAX_REFRESH_RECEIPTS_PER_OWNER:
                raise MuseWorkbenchError('muse_refresh_capacity', 409)
            known = connection.execute('SELECT 1 FROM workbench_muse_refresh_state WHERE owner_id=? AND account_id=? LIMIT 1', (owner, account_id)).fetchone()
            if not known and connection.execute('SELECT COUNT(DISTINCT account_id) FROM workbench_muse_refresh_state WHERE owner_id=?', (owner,)).fetchone()[0] >= MAX_ACCOUNTS_PER_OWNER:
                raise MuseWorkbenchError('muse_account_capacity', 409)
            previous = connection.execute('SELECT generation,refreshed_at,warning_code FROM workbench_muse_refresh_state '
                'WHERE owner_id=? AND account_id=? AND connection_revision=?', scope).fetchone()
            generation = previous['generation'] + 1 if previous else 1
            if type(generation) is not int or not 1 <= generation <= MAX_SAFE_INTEGER:
                raise MuseWorkbenchError('muse_generation_exhausted', 409)
            if active:
                old_revision, old_request = active[0]['connection_revision'], active[0]['request_id_digest']
                connection.execute("UPDATE workbench_muse_refresh_receipts SET state='unavailable' WHERE owner_id=? AND account_id=? AND connection_revision=? AND request_id_digest=? AND state='refreshing'",
                                   (owner, account_id, old_revision, old_request))
                connection.execute("UPDATE workbench_muse_refresh_state SET state='unavailable',warning_code=? WHERE owner_id=? AND account_id=? AND connection_revision=? AND request_id_digest=? AND state='refreshing'",
                                   (json.dumps(['refresh_interrupted'], separators=(',', ':')), owner, account_id, old_revision, old_request))
            connection.execute('INSERT INTO workbench_muse_refresh_receipts VALUES(?,?,?,?,?,?,?,?)',
                (*scope, request_hash, request_digest, generation, 'refreshing', now))
            connection.execute('INSERT INTO workbench_muse_refresh_state VALUES(?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(owner_id,account_id,connection_revision) DO UPDATE SET generation=excluded.generation,state=excluded.state,'
                'request_id_digest=excluded.request_id_digest,request_digest=excluded.request_digest',
                (*scope, generation, 'refreshing', previous['warning_code'] if previous else None,
                 previous['refreshed_at'] if previous else None, request_hash, request_digest))
            return {'generation': generation, 'state': 'refreshing', 'request_id_digest': request_hash, 'claimed': True}

    @staticmethod
    def _observation(observation):
        if (not isinstance(observation, dict)
                or set(observation) != {'items', 'source_status', 'warning_codes', 'observed_at', 'complete'}
                or observation['complete'] is not False or observation['source_status'] not in ('partial', 'unavailable')
                or not isinstance(observation['items'], (list, tuple)) or len(observation['items']) > MAX_BINDINGS_PER_REVISION
                or not isinstance(observation['warning_codes'], (list, tuple)) or len(observation['warning_codes']) > 10
                or any(type(code) is not str or code not in MUSE_WARNING_CODES for code in observation['warning_codes'])
                or len(set(observation['warning_codes'])) != len(observation['warning_codes'])
                or len(json.dumps(observation['warning_codes'], separators=(',', ':')).encode('utf-8')) > 512):
            raise MuseWorkbenchError('invalid_muse_observation')
        validate_timestamp(observation['observed_at'])
        if observation['source_status'] == 'unavailable' and observation['items']:
            raise MuseWorkbenchError('invalid_muse_observation')
        identifiers = set()
        for item in observation['items']:
            if not isinstance(item, dict) or set(item) != {'upstream_session_id', 'display_name', 'activity_at', 'activity_state'}:
                raise MuseWorkbenchError('invalid_muse_observation')
            validate_identifier(item['upstream_session_id'])
            validate_text(item['display_name'], maximum=120, byte_limit=512)
            validate_timestamp(item['activity_at'], nullable=True)
            if item['activity_state'] not in ('unknown', 'idle', 'running') or item['upstream_session_id'] in identifiers:
                raise MuseWorkbenchError('invalid_muse_observation')
            identifiers.add(item['upstream_session_id'])
        return observation

    def complete_refresh(self, owner, account_id, revision, request_id, request_digest, generation, observation):
        scope, request_hash = self._request(owner, account_id, revision, request_id, request_digest)
        if type(generation) is not int or not 1 <= generation <= MAX_SAFE_INTEGER:
            raise MuseWorkbenchError('invalid_muse_generation')
        observation = self._observation(observation)
        with self._transaction(write=True) as connection:
            receipt = self._receipt(connection, *scope, request_hash, request_digest)
            if receipt is None or receipt['generation'] != generation:
                raise MuseWorkbenchError('muse_refresh_conflict', 409)
            if receipt['state'] != 'refreshing':
                return self._result(receipt)
            state = connection.execute('SELECT generation,state,request_id_digest,request_digest FROM workbench_muse_refresh_state '
                'WHERE owner_id=? AND account_id=? AND connection_revision=?', scope).fetchone()
            if (state is None or state['generation'] != generation or state['state'] != 'refreshing'
                    or state['request_id_digest'] != request_hash or state['request_digest'] != request_digest):
                raise MuseWorkbenchError('muse_refresh_conflict', 409)
            # Capacity checks precede all catalog writes. Bindings never move,
            # disappear or get reused after a source revision changes.
            existing = connection.execute('SELECT binding_id,owner_id,account_id,connection_revision,upstream_session_id,catalog_generation,created_at '
                'FROM workbench_muse_bindings WHERE owner_id=? AND account_id=? AND connection_revision=? LIMIT ?',
                (*scope, MAX_BINDINGS_PER_REVISION + 1)).fetchall()
            if len(existing) > MAX_BINDINGS_PER_REVISION:
                raise MuseWorkbenchError('muse_record_invalid', 503)
            bindings = [self._stored_binding(row) for row in existing]
            by_source = {binding.upstream_session_id: binding for binding in bindings}
            new_count = sum(item['upstream_session_id'] not in by_source for item in observation['items'])
            owner_count = connection.execute('SELECT COUNT(*) FROM workbench_muse_bindings WHERE owner_id=?', (owner,)).fetchone()[0]
            if len(existing) + new_count > MAX_BINDINGS_PER_REVISION or owner_count + new_count > MAX_BINDINGS_PER_OWNER:
                raise MuseWorkbenchError('muse_catalog_capacity', 409)
            for item in observation['items']:
                binding = by_source.get(item['upstream_session_id'])
                if binding is None:
                    binding = MuseWorkbenchBinding('wmb_' + secrets.token_hex(16), *scope,
                        item['upstream_session_id'], generation, observation['observed_at'])
                    connection.execute('INSERT INTO workbench_muse_bindings VALUES(?,?,?,?,?,?,?)',
                        (binding.binding_id, binding.owner_id, binding.account_id, binding.connection_revision,
                         binding.upstream_session_id, binding.catalog_generation, binding.created_at))
                connection.execute('INSERT INTO workbench_muse_catalog(binding_id,owner_id,account_id,connection_revision,'
                    'display_name,activity_at,activity_state,refreshed_at,source_status) VALUES(?,?,?,?,?,?,?,?,?) '
                    'ON CONFLICT(binding_id) DO UPDATE SET display_name=excluded.display_name,activity_at=excluded.activity_at,'
                    'activity_state=excluded.activity_state,refreshed_at=excluded.refreshed_at,source_status=excluded.source_status',
                    (binding.binding_id, *scope, item['display_name'], item['activity_at'], item['activity_state'],
                     observation['observed_at'], observation['source_status']))
            warnings = list(dict.fromkeys(observation['warning_codes']))
            if observation['source_status'] == 'partial' and 'upstream_pagination_unverified' not in warnings:
                warnings.append('upstream_pagination_unverified')
            connection.execute('UPDATE workbench_muse_refresh_state SET state=?,warning_code=?,refreshed_at=? '
                'WHERE owner_id=? AND account_id=? AND connection_revision=?',
                (observation['source_status'], json.dumps(warnings, separators=(',', ':')), observation['observed_at'], *scope))
            connection.execute('UPDATE workbench_muse_refresh_receipts SET state=? '
                'WHERE owner_id=? AND account_id=? AND connection_revision=? AND request_id_digest=?',
                (observation['source_status'], *scope, request_hash))
            return {'generation': generation, 'state': observation['source_status'], 'request_id_digest': request_hash, 'claimed': False}
