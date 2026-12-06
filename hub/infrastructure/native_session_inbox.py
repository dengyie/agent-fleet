"""Optional source-owned native inbox evidence; observers read metadata only.

The session store owns every transition. Installation is an explicit, separately
backed-up migration; readers neither repair evidence nor inspect transcripts.
"""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from hub.domain.workbench_inbox import (
    InboxError, InboxOccurrence, InboxResolution, canonical_digest, validate_actor,
)

MARKER = 'session_workbench_inbox_meta'
CLOCK = 'native_session_inbox_clock'
EVIDENCE = 'native_session_inbox_evidence'
_TRUSTED = frozenset({'hook', 'supervisor', 'structured_stream', 'native_transcript'})
_COLUMNS = {
    'sessions': {'state_entry_sequence': "INTEGER NOT NULL DEFAULT 0 CHECK(typeof(state_entry_sequence)='integer' AND state_entry_sequence>=0)"},
    'interaction_requests': {
        'resolution_kind': "TEXT CHECK(resolution_kind IS NULL OR resolution_kind IN ('interaction_response','session_close_expiry'))",
        'resolution_sequence': "INTEGER CHECK((resolution_kind IS NULL AND resolution_sequence IS NULL) OR (resolution_kind IS NOT NULL AND typeof(resolution_sequence)='integer' AND resolution_sequence>=sequence))",
    },
}
DDL = {
    MARKER: '''CREATE TABLE session_workbench_inbox_meta (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(typeof(schema_version)='integer' AND schema_version>=1),
        minimum_reader_version INTEGER NOT NULL CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version>=1))''',
    CLOCK: '''CREATE TABLE native_session_inbox_clock (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
        revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=0))''',
    EVIDENCE: '''CREATE TABLE native_session_inbox_evidence (
        entry_id INTEGER NOT NULL PRIMARY KEY CHECK(entry_id>=1),
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        machine_id TEXT NOT NULL, attempt_id TEXT, process_group_id TEXT,
        notice_class TEXT NOT NULL CHECK(notice_class IN ('native_unknown','native_failed','native_pending_question')),
        authority_kind TEXT NOT NULL CHECK(authority_kind IN ('agent_state','terminal_status','interaction_request')),
        request_id TEXT, entry_sequence INTEGER NOT NULL CHECK(typeof(entry_sequence)='integer' AND entry_sequence>=1),
        entered_at TEXT NOT NULL, entry_source TEXT NOT NULL, entry_confidence TEXT NOT NULL,
        source_revision INTEGER NOT NULL CHECK(typeof(source_revision)='integer' AND source_revision>=entry_id),
        source_sequence INTEGER NOT NULL CHECK(typeof(source_sequence)='integer' AND source_sequence>=entry_sequence),
        conflict INTEGER NOT NULL DEFAULT 0 CHECK(conflict IN (0,1)),
        resolution_kind TEXT, resolution_sequence INTEGER, resolution_revision INTEGER,
        CHECK((authority_kind='interaction_request' AND request_id IS NOT NULL AND notice_class='native_pending_question')
            OR (authority_kind='agent_state' AND request_id IS NULL AND notice_class IN ('native_unknown','native_failed'))
            OR (authority_kind='terminal_status' AND request_id IS NULL AND notice_class='native_failed')),
        CHECK((resolution_kind IS NULL AND resolution_sequence IS NULL AND resolution_revision IS NULL)
            OR (resolution_kind IS NOT NULL AND resolution_kind IN ('state_transition','terminal_replacement','interaction_response','session_close_expiry')
                AND typeof(resolution_sequence)='integer' AND resolution_sequence>entry_sequence
                AND typeof(resolution_revision)='integer' AND resolution_revision>entry_id AND resolution_revision<=source_revision)))''',
    'uq_native_session_inbox_state': '''CREATE UNIQUE INDEX uq_native_session_inbox_state
        ON native_session_inbox_evidence(session_id) WHERE request_id IS NULL AND resolution_revision IS NULL''',
    'uq_native_session_inbox_question': '''CREATE UNIQUE INDEX uq_native_session_inbox_question
        ON native_session_inbox_evidence(session_id,request_id) WHERE request_id IS NOT NULL''',
    'idx_native_session_inbox_active': '''CREATE INDEX idx_native_session_inbox_active
        ON native_session_inbox_evidence(entry_id) WHERE resolution_revision IS NULL''',
    'idx_native_session_inbox_state_scan': '''CREATE INDEX idx_native_session_inbox_state_scan
        ON sessions(current_state,session_id)''',
    'idx_native_session_inbox_terminal_scan': '''CREATE INDEX idx_native_session_inbox_terminal_scan
        ON sessions(status,session_id)''',
}


def _normalise(sql):
    if not isinstance(sql, str):
        return None
    return ''.join(part if i % 2 else re.sub(r'\s+', ' ', part).lower()
                   for i, part in enumerate(re.split(r"('(?:[^']|'')*')", sql))).strip().rstrip(';')


def _declarations(sql):
    """Split CREATE column clauses without normalizing quoted CHECK literals."""
    body = sql[sql.index('(') + 1:sql.rindex(')')]
    parts, start, depth, quote, index = [], 0, 0, None, 0
    while index < len(body):
        char = body[index]
        if quote:
            if char == quote:
                if index + 1 < len(body) and body[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in "'\"":
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
        elif char == ',' and depth == 0:
            parts.append(body[start:index].strip())
            start = index + 1
        index += 1
    parts.append(body[start:].strip())
    return {part.split(None, 1)[0]: part for part in parts if part}


def _base_schema(connection):
    row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if row is None or row[0] != '7':
        raise sqlite3.DatabaseError('unsupported native inbox authority')
    required = {
        'sessions': {'session_id': ('TEXT', 0, None, 1), 'machine_id': ('TEXT', 1, None, 0),
            'managed': ('INTEGER', 1, '0', 0), 'capture_quality': ('TEXT', 1, "'unknown'", 0),
            'status': ('TEXT', 1, "'unknown'", 0), 'attempt_id': ('TEXT', 0, None, 0),
            'process_group_id': ('TEXT', 0, None, 0), 'current_state': ('TEXT', 1, "'unknown'", 0),
            'state_source': ('TEXT', 1, "'unknown'", 0), 'state_confidence': ('TEXT', 1, "'low'", 0),
            'state_sequence': ('INTEGER', 1, '0', 0), 'lifecycle_sequence': ('INTEGER', 1, '0', 0)},
        'interaction_requests': {'session_id': ('TEXT', 1, None, 1), 'request_id': ('TEXT', 1, None, 2),
            'sequence': ('INTEGER', 1, None, 0), 'status': ('TEXT', 1, "'pending'", 0)},
        'stream_state': {'session_id': ('TEXT', 0, None, 1), 'capabilities': ('TEXT', 1, "'[]'", 0)},
    }
    for table, columns in required.items():
        actual = {row['name']: (row['type'].upper(), row['notnull'], row['dflt_value'], row['pk'])
                  for row in connection.execute(f'PRAGMA table_info({table})')}
        if any(actual.get(name) != value for name, value in columns.items()):
            raise sqlite3.DatabaseError('invalid native inbox authority')
        if table == 'interaction_requests' and any(name in actual for name in {'rowid', '_rowid_', 'oid'}):
            raise sqlite3.DatabaseError('invalid native inbox scan identity')
    # The original composite-key table has an indexed SQLite rowid. A bounded
    # integer continuation avoids embedding two 256-character Unicode IDs.
    connection.execute('SELECT rowid FROM interaction_requests LIMIT 0')


def inspect_optional_schema(connection):
    rows = connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE "
        "instr(lower(name),'native_session_inbox')>0 OR instr(lower(name),'session_workbench_inbox')>0 OR "
        "instr(lower(tbl_name),'native_session_inbox')>0 OR instr(lower(tbl_name),'session_workbench_inbox')>0").fetchall()
    installed_columns = {}
    for table, declarations in _COLUMNS.items():
        actual = {row['name']: row for row in connection.execute(f'PRAGMA table_info({table})')}
        installed_columns[table] = {name: actual[name] for name in declarations if name in actual}
    if not rows and not any(installed_columns.values()):
        return False
    if {row['name'] for row in rows} != set(DDL) or len(rows) != len(DDL):
        raise sqlite3.DatabaseError('partial native inbox schema')
    for row in rows:
        expected_type = 'table' if row['name'] in {MARKER, CLOCK, EVIDENCE} else 'index'
        if row['type'] != expected_type or _normalise(row['sql']) != _normalise(DDL[row['name']]):
            raise sqlite3.DatabaseError('invalid native inbox declaration')
    for table, declarations in _COLUMNS.items():
        sql = connection.execute('SELECT sql FROM sqlite_master WHERE type=\'table\' AND name=?', (table,)).fetchone()
        if sql is None or set(installed_columns[table]) != set(declarations):
            raise sqlite3.DatabaseError('partial native inbox columns')
        actual = _declarations(sql[0])
        for name, declaration in declarations.items():
            col = installed_columns[table][name]
            if (_normalise(actual.get(name)) != _normalise(name + ' ' + declaration)
                    or col['type'].upper() != declaration.split()[0] or col['pk'] != 0
                    or col['notnull'] != (1 if name == 'state_entry_sequence' else 0)
                    or col['dflt_value'] != ('0' if name == 'state_entry_sequence' else None)):
                raise sqlite3.DatabaseError('invalid native inbox columns')
    marker = connection.execute('SELECT singleton,schema_version,minimum_reader_version FROM session_workbench_inbox_meta LIMIT 2').fetchall()
    if len(marker) != 1 or tuple(marker[0]) != (1, 1, 1):
        raise sqlite3.DatabaseError('unsupported native inbox reader')
    clock = connection.execute('SELECT singleton,revision FROM native_session_inbox_clock LIMIT 2').fetchall()
    if len(clock) != 1 or clock[0][0] != 1 or type(clock[0][1]) is not int or not 0 <= clock[0][1] < 2**63:
        raise sqlite3.DatabaseError('invalid native inbox clock')
    _base_schema(connection)
    return True


def _connect(path, *, read_only):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise InboxError('inbox_source_unavailable', 503)
    connection = sqlite3.connect(path.resolve().as_uri() + ('?mode=ro' if read_only else '?mode=rw'),
                                 uri=True, isolation_level=None, timeout=1)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        if read_only:
            connection.execute('PRAGMA query_only=ON')
        return connection
    except BaseException:
        connection.close()
        raise


@contextmanager
def read(path):
    connection = None
    try:
        connection = _connect(path, read_only=True)
        connection.execute('BEGIN')
        if not inspect_optional_schema(connection):
            raise InboxError('inbox_source_unavailable', 503)
    except (OSError, ValueError, sqlite3.Error):
        if connection is not None:
            connection.close()
        raise InboxError('inbox_source_unavailable', 503) from None
    try:
        yield connection
    finally:
        if connection.in_transaction:
            connection.rollback()
        connection.close()


def validate_connection(connection, path):
    if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
        raise InboxError('inbox_source_unavailable', 503)
    main = [row[2] for row in connection.execute('PRAGMA database_list') if row[1] == 'main']
    if (len(main) != 1 or Path(main[0]).resolve() != Path(path).resolve()
            or connection.execute('PRAGMA query_only').fetchone()[0] != 1):
        raise InboxError('inbox_source_unavailable', 503)


def _backup(path, destination, clock):
    target = Path(destination)
    if target.exists() or target.is_symlink():
        raise InboxError('inbox_backup_unavailable', 503)
    try:
        target.mkdir(parents=True, exist_ok=False, mode=0o700)
        os.chmod(target, 0o700)
        if target.is_symlink() or target.stat().st_uid != os.getuid() or target.stat().st_mode & 0o077:
            raise InboxError('inbox_backup_unavailable', 503)
        backup = target / 'sessions.db'
        with closing(_connect(path, read_only=True)) as source, closing(sqlite3.connect(backup)) as saved:
            source.backup(saved)
            if saved.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or saved.execute('PRAGMA foreign_key_check').fetchall():
                raise InboxError('inbox_backup_invalid', 503)
            saved.commit()
        os.chmod(backup, 0o600)
        checksum = hashlib.sha256()
        with backup.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                checksum.update(block)
        manifest = {'schema': 'session_workbench_inbox_v1', 'source': str(Path(path).resolve()),
            'created_s': float(clock()), 'database': 'sessions.db', 'size': backup.stat().st_size,
            'sha256': checksum.hexdigest(), 'integrity_check': 'ok', 'foreign_key_check': []}
        manifest_path = target / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
            allow_nan=False, separators=(',', ':')) + '\n', encoding='utf-8')
        os.chmod(manifest_path, 0o600)
        for file in (backup, manifest_path):
            if file.is_symlink() or file.stat().st_uid != os.getuid() or file.stat().st_mode & 0o077:
                raise InboxError('inbox_backup_unavailable', 503)
            with file.open('rb') as stream:
                os.fsync(stream.fileno())
        descriptor = os.open(target, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except InboxError:
        raise
    except (OSError, ValueError, sqlite3.Error):
        raise InboxError('inbox_backup_unavailable', 503) from None


def migrate(path, *, enabled=False, backup_root=None, clock=time.time):
    if enabled is False:
        return False
    if enabled is not True:
        raise InboxError('invalid_inbox_migration_gate')
    try:
        with closing(_connect(path, read_only=True)) as preflight:
            _base_schema(preflight)
            if inspect_optional_schema(preflight):
                return False
        with closing(_connect(path, read_only=False)) as connection:
            connection.execute('BEGIN IMMEDIATE')
            try:
                _base_schema(connection)
                if inspect_optional_schema(connection):
                    connection.rollback()
                    return False
                if (connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
                        or connection.execute('PRAGMA foreign_key_check').fetchone()):
                    raise InboxError('inbox_source_unavailable', 503)
                if backup_root is None:
                    raise InboxError('inbox_backup_required', 503)
                _backup(path, backup_root, clock)
                for table, columns in _COLUMNS.items():
                    for name, declaration in columns.items():
                        connection.execute(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}')
                for ddl in DDL.values():
                    connection.execute(ddl)
                connection.execute('INSERT INTO session_workbench_inbox_meta VALUES(1,1,1)')
                connection.execute('INSERT INTO native_session_inbox_clock VALUES(1,0)')
                inspect_optional_schema(connection)
                connection.commit()
                return True
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise
    except (OSError, sqlite3.Error):
        raise InboxError('inbox_source_unavailable', 503) from None


def _revision(connection):
    row = connection.execute('SELECT revision FROM native_session_inbox_clock WHERE singleton=1').fetchone()
    if row is None or type(row[0]) is not int or not 0 <= row[0] < 2**63 - 1:
        raise sqlite3.DatabaseError('invalid native inbox clock')
    revision = row[0] + 1
    connection.execute('UPDATE native_session_inbox_clock SET revision=? WHERE singleton=1', (revision,))
    return revision


def _identity(row, *, state=False):
    return bool(row and row['capture_quality'] in {'exact', 'structured'}
        and (not state or row['managed'] == 1 and row['attempt_id'] and row['process_group_id']))


def _active_state(connection, session_id):
    return connection.execute('SELECT * FROM native_session_inbox_evidence INDEXED BY uq_native_session_inbox_state '
        'WHERE session_id=? AND request_id IS NULL AND resolution_revision IS NULL', (session_id,)).fetchone()


def _resolve(connection, evidence, kind, sequence, revision):
    if sequence <= evidence['entry_sequence']:
        connection.execute('UPDATE native_session_inbox_evidence SET conflict=1,source_revision=? WHERE entry_id=?',
                           (revision, evidence['entry_id']))
        return False
    connection.execute('UPDATE native_session_inbox_evidence SET resolution_kind=?,resolution_sequence=?,resolution_revision=?,source_revision=?,source_sequence=? WHERE entry_id=?',
        (kind, sequence, revision, revision, sequence, evidence['entry_id']))
    return True


def _enter(connection, row, notice, authority, sequence, revision, now, request_id=None):
    connection.execute('INSERT INTO native_session_inbox_evidence(entry_id,session_id,machine_id,attempt_id,process_group_id,notice_class,authority_kind,request_id,entry_sequence,entered_at,entry_source,entry_confidence,source_revision,source_sequence) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (revision, row['session_id'], row['machine_id'], row['attempt_id'], row['process_group_id'], notice,
         authority, request_id, sequence, now, row['state_source'] if authority == 'agent_state' else authority,
         row['state_confidence'] if authority == 'agent_state' else 'high', revision, sequence))


def record_state(connection, before, after, sequence, now):
    """Called only for an accepted state write in its original transaction."""
    if not inspect_optional_schema(connection):
        return
    active = _active_state(connection, after['session_id'])
    trusted = (_identity(after, state=True) and after['state_source'] in _TRUSTED and sequence >= 1)
    changed = before['current_state'] != after['current_state']
    if not trusted:
        return
    revision = _revision(connection)
    if changed:
        connection.execute('UPDATE sessions SET state_entry_sequence=? WHERE session_id=?', (sequence, after['session_id']))
    if active is not None:
        # A terminal authority survives state telemetry until ordered reopen.
        if active['authority_kind'] == 'terminal_status':
            if after['status'] in {'closed', 'failed'}:
                connection.execute('UPDATE native_session_inbox_evidence SET source_revision=? WHERE entry_id=?', (revision, active['entry_id']))
                return
            if not _resolve(connection, active, 'terminal_replacement', sequence, revision):
                return
        elif changed:
            if not _resolve(connection, active, 'state_transition', sequence, revision):
                return
        else:
            connection.execute('UPDATE native_session_inbox_evidence SET source_revision=?,source_sequence=? WHERE entry_id=?',
                               (revision, sequence, active['entry_id']))
            return
    # Default/legacy unknown and same-state refresh are never fabricated entry.
    if changed and after['status'] not in {'closed', 'failed'} and after['current_state'] in {'failed', 'unknown'}:
        _enter(connection, after, 'native_' + after['current_state'], 'agent_state', sequence, revision, now)


def record_terminal(connection, before, after, sequence, now):
    if not inspect_optional_schema(connection):
        return
    if not _identity(after, state=True):
        return
    active = _active_state(connection, after['session_id'])
    if sequence is None:
        if active is not None:
            revision = _revision(connection)
            connection.execute('UPDATE native_session_inbox_evidence SET conflict=1,source_revision=? WHERE entry_id=?', (revision, active['entry_id']))
        return
    revision = _revision(connection)
    if active is not None:
        if sequence <= active['entry_sequence']:
            _resolve(connection, active, 'terminal_replacement', sequence, revision)
            return
        if after['status'] == 'failed' and active['notice_class'] == 'native_failed':
            connection.execute('UPDATE native_session_inbox_evidence SET source_revision=?,source_sequence=? WHERE entry_id=?', (revision, sequence, active['entry_id']))
            return
        if not _resolve(connection, active, 'terminal_replacement', sequence, revision):
            return
    if after['status'] == 'failed' and before['status'] != 'failed':
        _enter(connection, after, 'native_failed', 'terminal_status', sequence, revision, now)


def record_interaction(connection, session_id, sequence, kind, payload, before, now):
    if not inspect_optional_schema(connection):
        return
    row = connection.execute('SELECT session_id,machine_id,attempt_id,process_group_id,managed,capture_quality,state_source,state_confidence FROM sessions WHERE session_id=?', (session_id,)).fetchone()
    if row is None:
        return
    if kind == 'interaction_request':
        if before is None and _identity(row):
            revision = _revision(connection)
            _enter(connection, row, 'native_pending_question', 'interaction_request', sequence, revision, now, payload['request_id'])
        return
    if kind == 'interaction_response':
        request_id = payload['request_id']
        actual = connection.execute('SELECT sequence,resolution_kind FROM interaction_requests WHERE session_id=? AND request_id=?', (session_id, request_id)).fetchone()
        if (actual is None or actual['sequence'] > sequence or actual['resolution_kind'] is not None
                or before is not None and actual['sequence'] == sequence):
            return
        # A response-before-request sentinel is real negative evidence too.
        connection.execute("UPDATE interaction_requests SET resolution_kind='interaction_response',resolution_sequence=? WHERE session_id=? AND request_id=? AND resolution_kind IS NULL", (sequence, session_id, request_id))
        active = connection.execute('SELECT * FROM native_session_inbox_evidence INDEXED BY uq_native_session_inbox_question WHERE session_id=? AND request_id=? AND request_id IS NOT NULL', (session_id, request_id)).fetchone()
        if active is not None and active['resolution_revision'] is None and sequence > active['entry_sequence']:
            _resolve(connection, active, 'interaction_response', sequence, _revision(connection))
    elif kind == 'session_close':
        connection.execute("UPDATE interaction_requests SET resolution_kind='session_close_expiry',resolution_sequence=? WHERE session_id=? AND sequence<? AND resolution_kind IS NULL", (sequence, session_id, sequence))
        # A single original close event resolves all older questions atomically.
        # This is source work, never observer fill-page work.
        active = connection.execute('SELECT entry_id,entry_sequence FROM native_session_inbox_evidence WHERE session_id=? AND request_id IS NOT NULL AND resolution_revision IS NULL AND entry_sequence<?', (session_id, sequence)).fetchall()
        if active:
            revision = _revision(connection)
            connection.execute("UPDATE native_session_inbox_evidence SET resolution_kind='session_close_expiry',resolution_sequence=?,resolution_revision=?,source_revision=?,source_sequence=? WHERE session_id=? AND request_id IS NOT NULL AND resolution_revision IS NULL AND entry_sequence<?", (sequence, revision, revision, sequence, session_id, sequence))


@dataclass(frozen=True, repr=False)
class NativeInboxCandidate:
    session_id: str
    machine_id: str
    attempt_id: str | None
    process_group_id: str | None
    occurrence: InboxOccurrence


@dataclass(frozen=True, repr=False)
class NativeInboxBatch:
    candidates: tuple[NativeInboxCandidate, ...]
    next_scan_cursor: str | None
    snapshot_watermark: str
    source_status: str
    warning_code: str | None


@dataclass(frozen=True, repr=False)
class NativeInboxInspection:
    candidate: NativeInboxCandidate | None
    resolution: InboxResolution | None
    snapshot_watermark: str
    source_status: str
    warning_code: str | None


def _watermark(connection):
    row = connection.execute('SELECT revision FROM native_session_inbox_clock WHERE singleton=1').fetchone()
    if row is None or type(row[0]) is not int or not 0 <= row[0] < 2**63:
        raise InboxError('inbox_source_unavailable', 503)
    return row[0]


def _cursor(key, actor, data):
    raw = json.dumps({'v': 1, 'actor': hashlib.sha256(actor.encode()).hexdigest(), **data},
                     ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw + hmac.digest(key, b'native-inbox-scan-v1\0' + raw, 'sha256')).rstrip(b'=').decode('ascii')


def _uncursor(key, actor, token):
    try:
        if not isinstance(token, str) or not 1 <= len(token) <= 2048 or re.fullmatch(r'[A-Za-z0-9_-]+', token) is None:
            raise ValueError()
        raw = base64.b64decode(token + '=' * (-len(token) % 4), altchars=b'-_', validate=True)
        payload, signature = raw[:-32], raw[-32:]
        if (base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii') != token
                or not hmac.compare_digest(signature, hmac.digest(key, b'native-inbox-scan-v1\0' + payload, 'sha256'))):
            raise ValueError()
        data = json.loads(payload)
        if (set(data) != {'v', 'actor', 'phase', 'after', 'watermark', 'gap'} or type(data['v']) is not int or data['v'] != 1
                or data['actor'] != hashlib.sha256(actor.encode()).hexdigest()
                or type(data['phase']) is not int or not 0 <= data['phase'] <= 4
                or type(data['watermark']) is not int or not 0 <= data['watermark'] < 2**63 or type(data['gap']) is not bool):
            raise ValueError()
        after = data['after']
        if data['phase'] in {0, 4}:
            if type(after) is not int or not 0 <= after < 2**63:
                raise ValueError()
        elif not isinstance(after, str) or len(after) > 256:
            raise ValueError()
        return data
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        raise InboxError('invalid_inbox_cursor') from None


_INSPECT_SQL = '''SELECT e.*,s.session_id AS live_session,s.machine_id AS live_machine,
    s.attempt_id AS live_attempt,s.process_group_id AS live_group,s.managed,s.capture_quality,
    s.current_state,s.state_source,s.state_confidence,s.state_sequence,s.state_entry_sequence,s.status AS session_status,
    q.sequence AS question_sequence,q.resolution_kind AS question_resolution,q.resolution_sequence AS question_resolved_sequence
    FROM native_session_inbox_evidence e JOIN sessions s ON s.session_id=e.session_id
    LEFT JOIN interaction_requests q ON q.session_id=e.session_id AND q.request_id=e.request_id
    WHERE e.entry_id=?'''


def _candidate(row, actor, watermark):
    if (any(row[a] != row[b] for a, b in (('session_id', 'live_session'), ('machine_id', 'live_machine'),
            ('attempt_id', 'live_attempt'), ('process_group_id', 'live_group')))
            or row['capture_quality'] not in {'exact', 'structured'} or row['conflict'] != 0
            or not 1 <= row['entry_id'] <= row['source_revision'] <= watermark
            or row['entry_sequence'] < 1 or row['source_sequence'] < row['entry_sequence']):
        raise InboxError('inbox_source_unavailable', 503)
    question = row['notice_class'] == 'native_pending_question'
    if question:
        if (row['authority_kind'] != 'interaction_request' or row['question_sequence'] != row['entry_sequence']
                or row['request_id'] is None or row['entry_source'] != 'interaction_request'
                or row['entry_confidence'] != 'high'):
            raise InboxError('inbox_source_unavailable', 503)
        if row['resolution_revision'] is None and row['question_resolution'] is not None:
            raise InboxError('inbox_source_unavailable', 503)
    else:
        if row['managed'] != 1 or not row['attempt_id'] or not row['process_group_id']:
            raise InboxError('inbox_source_unavailable', 503)
        if row['authority_kind'] == 'agent_state':
            if row['entry_source'] not in _TRUSTED or row['entry_confidence'] not in {'low', 'medium', 'high'}:
                raise InboxError('inbox_source_unavailable', 503)
            if row['resolution_revision'] is None and (row['current_state'] != row['notice_class'][7:]
                    or row['state_source'] not in _TRUSTED or row['state_entry_sequence'] != row['entry_sequence']):
                raise InboxError('inbox_source_unavailable', 503)
        elif (row['authority_kind'] != 'terminal_status' or row['notice_class'] != 'native_failed'
                or row['entry_source'] != 'terminal_status' or row['entry_confidence'] != 'high'):
            raise InboxError('inbox_source_unavailable', 503)
        elif row['resolution_revision'] is None and row['session_status'] != 'failed':
            raise InboxError('inbox_source_unavailable', 503)
    digest = canonical_digest({'entry': row['entry_id'], 'session': row['session_id'], 'machine': row['machine_id'],
        'attempt': row['attempt_id'], 'group': row['process_group_id'], 'authority': row['authority_kind'],
        'request': row['request_id'], 'sequence': row['entry_sequence'], 'notice': row['notice_class'],
        'source': row['entry_source'], 'confidence': row['entry_confidence']})
    source_id = ('nq_' if question else 'ns_') + canonical_digest([row['session_id'], row['request_id']])[:48]
    occurrence = InboxOccurrence(actor, 'native', source_id, f"ni1:{row['entry_id']}:{digest}",
        f"nsr1:{row['source_revision']}", row['notice_class'], row['entered_at'], row['notice_class'], digest)
    return NativeInboxCandidate(row['session_id'], row['machine_id'], row['attempt_id'], row['process_group_id'], occurrence)


def observe(connection, actor, *, after_cursor=None, limit=32, key=None):
    validate_actor(actor)
    if type(limit) is not int or not 1 <= limit <= 32:
        raise InboxError('invalid_inbox_limit')
    current = _watermark(connection)
    if not isinstance(key, bytes) or len(key) != 32:
        return NativeInboxBatch((), None, f'native:{current}', 'partial', 'evidence_unavailable')
    position = _uncursor(key, actor, after_cursor) if after_cursor is not None else {
        'phase': 0, 'after': 0, 'watermark': current, 'gap': False}
    phase, after = position['phase'], position['after']
    candidates, gap = [], position['gap']
    if phase == 0:
        rows = connection.execute('SELECT entry_id FROM native_session_inbox_evidence INDEXED BY idx_native_session_inbox_active WHERE resolution_revision IS NULL AND entry_id>? ORDER BY entry_id LIMIT ?', (after, limit)).fetchall()
        for row in rows:
            evidence = connection.execute(_INSPECT_SQL, (row['entry_id'],)).fetchone()
            try:
                if evidence is None:
                    gap = True
                else:
                    candidates.append(_candidate(evidence, actor, current))
            except (InboxError, ValueError, TypeError, OverflowError):
                gap = True
        last = rows[-1]['entry_id'] if rows else 0
    elif phase in {1, 2, 3}:
        column, value, index = ('status', 'failed', 'idx_native_session_inbox_terminal_scan') if phase == 3 else (
            'current_state', 'unknown' if phase == 1 else 'failed', 'idx_native_session_inbox_state_scan')
        rows = connection.execute(f'SELECT s.session_id,s.managed,s.capture_quality,s.attempt_id,s.process_group_id,s.state_sequence,s.state_source,s.status,e.entry_id FROM sessions s INDEXED BY {index} LEFT JOIN native_session_inbox_evidence e INDEXED BY uq_native_session_inbox_state ON e.session_id=s.session_id AND e.request_id IS NULL AND e.resolution_revision IS NULL WHERE s.{column}=? AND s.session_id>? ORDER BY s.session_id LIMIT ?', (value, after, limit)).fetchall()
        gap = gap or any(row['entry_id'] is None and _identity(row, state=True)
            and (phase == 3 or row['state_sequence'] > 0 and row['state_source'] in _TRUSTED
                 and row['status'] not in {'closed', 'failed'}) for row in rows)
        last = rows[-1]['session_id'] if rows else ''
    else:
        # Indexed integer primary-key seeks cover legacy missing-evidence checks
        # without reading payload/answer columns or serializing private IDs.
        rows = connection.execute('SELECT q.rowid AS scan_rowid,q.session_id,q.request_id,q.sequence,q.status,q.resolution_kind,e.entry_id FROM interaction_requests q LEFT JOIN native_session_inbox_evidence e INDEXED BY uq_native_session_inbox_question ON e.session_id=q.session_id AND e.request_id=q.request_id AND e.request_id IS NOT NULL WHERE q.rowid>? ORDER BY q.rowid LIMIT ?', (after, limit)).fetchall()
        gap = gap or any(row['entry_id'] is None and row['resolution_kind'] is None for row in rows)
        last = rows[-1]['scan_rowid'] if rows else 0
    changed, full = current != position['watermark'], len(rows) == limit
    more = full or phase < 4
    next_cursor = None
    if more:
        next_phase = phase if full else phase + 1
        next_after = last if full else (0 if next_phase == 4 else '')
        next_cursor = _cursor(key, actor, {'phase': next_phase, 'after': next_after,
            'watermark': position['watermark'], 'gap': gap or changed})
    warning = 'evidence_unavailable' if gap else 'source_changed' if changed else 'scan_incomplete' if more else None
    return NativeInboxBatch(tuple(candidates), next_cursor, f"native:{position['watermark']}",
                            'partial' if gap or changed or more else 'ok', warning)


def inspect_occurrence(connection, actor, occurrence):
    validate_actor(actor)
    current = _watermark(connection)
    watermark = f'native:{current}'
    if type(occurrence) is not InboxOccurrence or occurrence.owner_id != actor or occurrence.source_kind != 'native':
        return NativeInboxInspection(None, None, watermark, 'ok', None)
    match = re.fullmatch(r'ni1:([1-9][0-9]{0,18}):([a-f0-9]{64})', occurrence.occurrence_revision)
    if match is None or int(match[1]) >= 2**63:
        return NativeInboxInspection(None, None, watermark, 'partial', 'evidence_unavailable')
    row = connection.execute(_INSPECT_SQL, (int(match[1]),)).fetchone()
    if row is None:
        return NativeInboxInspection(None, None, watermark, 'ok', None)
    try:
        candidate = _candidate(row, actor, current)
        if candidate.occurrence.key != occurrence.key or candidate.occurrence.evidence_digest != occurrence.evidence_digest:
            raise InboxError('inbox_source_unavailable', 503)
        resolution = None
        if row['resolution_revision'] is not None:
            if not (row['entry_id'] < row['resolution_revision'] <= row['source_revision']
                    and row['resolution_sequence'] > row['entry_sequence']):
                raise InboxError('inbox_source_unavailable', 503)
            if row['notice_class'] == 'native_pending_question' and (
                    row['question_resolution'] != row['resolution_kind'] or row['question_resolved_sequence'] != row['resolution_sequence']):
                raise InboxError('inbox_source_unavailable', 503)
            resolution = InboxResolution('native', occurrence.source_id, occurrence.occurrence_revision,
                occurrence.notice_class, row['resolution_kind'], f"ne1:{row['resolution_revision']}:{row['resolution_sequence']}", occurrence.evidence_digest)
        return NativeInboxInspection(candidate, resolution, watermark, 'ok', None)
    except (InboxError, ValueError, TypeError, OverflowError):
        return NativeInboxInspection(None, None, watermark, 'partial', 'evidence_unavailable')


def session_metadata(connection, session_id):
    """Exact metadata authority; no payload, title, answer or transcript columns."""
    row = connection.execute('SELECT session_id,machine_id,managed,capture_quality,status,process_group_id,attempt_id,agent_family,current_state,state_source,state_confidence,state_sequence,launch_origin,terminal_kind,native_identity_state,runtime_protocol FROM sessions WHERE session_id=?', (session_id,)).fetchone()
    if row is None:
        return None
    row = dict(row)
    capabilities = connection.execute('SELECT capabilities FROM stream_state WHERE session_id=?', (session_id,)).fetchone()
    encoded = capabilities[0] if capabilities is not None else '[]'
    if not isinstance(encoded, str) or len(encoded) > 65536:
        raise InboxError('inbox_source_unavailable', 503)
    try:
        values = json.loads(encoded)
    except (ValueError, RecursionError):
        raise InboxError('inbox_source_unavailable', 503) from None
    if not isinstance(values, list) or len(values) > 256 or any(not isinstance(value, str) or len(value) > 128 for value in values):
        raise InboxError('inbox_source_unavailable', 503)
    row['capabilities'] = values
    return row
