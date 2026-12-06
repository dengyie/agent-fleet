"""Optional, source-owned evidence for metadata-only queue inbox observers.

Installation is explicit and backs up this command database independently.
Only the original queue reconciliation writer records transitions. Reads use
neither the queue maintenance connection nor retained encrypted prompt bodies.
"""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3

from hub.domain.workbench_inbox import (
    InboxError, InboxOccurrence, InboxResolution, canonical_digest, validate_actor,
)
from hub.infrastructure import prompt_queue_schema


SCHEMA_VERSION = 1
MINIMUM_READER_VERSION = 1
MARKER = 'supervisor_workbench_inbox_meta'
EVIDENCE = 'prompt_queue_inbox_evidence'
DDL = {
    MARKER: '''CREATE TABLE supervisor_workbench_inbox_meta (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(typeof(schema_version)='integer' AND schema_version>=1),
        minimum_reader_version INTEGER NOT NULL CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version>=1))''',
    EVIDENCE: f'''CREATE TABLE prompt_queue_inbox_evidence (
        entry_event_id INTEGER NOT NULL PRIMARY KEY REFERENCES prompt_queue_events(event_id),
        item_id TEXT NOT NULL REFERENCES prompt_queue_items(item_id),
        operator_id TEXT NOT NULL CHECK(length(operator_id) BETWEEN 1 AND 256),
        session_id TEXT NOT NULL REFERENCES prompt_queue_sessions(session_id),
        machine_id TEXT NOT NULL CHECK(length(machine_id) BETWEEN 1 AND 256),
        command_id TEXT NOT NULL REFERENCES supervisor_commands(command_id),
        attempt_id TEXT NOT NULL CHECK(length(attempt_id) BETWEEN 1 AND 256),
        target_digest TEXT NOT NULL {prompt_queue_schema.digest('target_digest')},
        entry_revision INTEGER NOT NULL CHECK(typeof(entry_revision)='integer' AND entry_revision>=1),
        entered_s REAL NOT NULL {prompt_queue_schema.timestamp('entered_s')},
        resolution_event_id INTEGER REFERENCES prompt_queue_events(event_id),
        resolution_revision INTEGER,
        resolution_state TEXT,
        resolved_s REAL,
        CHECK((resolution_event_id IS NULL AND resolution_revision IS NULL AND resolution_state IS NULL AND resolved_s IS NULL)
            OR (resolution_event_id IS NOT NULL AND resolution_event_id>entry_event_id
                AND typeof(resolution_revision)='integer' AND resolution_revision>entry_revision
                AND resolution_state IS NOT NULL AND resolution_state IN ('running','succeeded','failed','rejected')
                AND typeof(resolved_s) IN ('integer','real') AND resolved_s>=0 AND resolved_s<9007199254740992)))''',
    'idx_prompt_queue_inbox_owner': '''CREATE INDEX idx_prompt_queue_inbox_owner
        ON prompt_queue_inbox_evidence(operator_id,entry_event_id)''',
    'uq_prompt_queue_inbox_active': '''CREATE UNIQUE INDEX uq_prompt_queue_inbox_active
        ON prompt_queue_inbox_evidence(item_id) WHERE resolution_event_id IS NULL''',
}


def _normalise(sql):
    if not isinstance(sql, str):
        return None
    # Normalize only SQL syntax, never quoted CHECK literals. Removing all
    # whitespace (including literal content) could accept weakened schemas.
    parts = re.split(r"('(?:[^']|'')*')", sql)
    return ''.join(part if index % 2 else re.sub(r'\s+', ' ', part).lower()
                   for index, part in enumerate(parts)).strip().rstrip(';')


def inspect_optional_schema(connection):
    """Inspect without writes, including unknown fragments and attached triggers."""
    rows = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE "
        "instr(lower(name),'prompt_queue_inbox')>0 OR "
        "instr(lower(name),'supervisor_workbench_inbox')>0 OR "
        "instr(lower(tbl_name),'prompt_queue_inbox')>0 OR "
        "instr(lower(tbl_name),'supervisor_workbench_inbox')>0").fetchall()
    if not rows:
        return False
    if {row['name'] for row in rows} != set(DDL) or len(rows) != len(DDL):
        raise sqlite3.DatabaseError('partial queue inbox schema')
    for row in rows:
        expected_type = 'table' if row['name'] in {MARKER, EVIDENCE} else 'index'
        if row['type'] != expected_type or _normalise(row['sql']) != _normalise(DDL[row['name']]):
            raise sqlite3.DatabaseError('invalid queue inbox declaration')
    marker = connection.execute(
        'SELECT singleton,schema_version,minimum_reader_version FROM supervisor_workbench_inbox_meta LIMIT 2').fetchall()
    if len(marker) != 1 or tuple(marker[0]) != (1, SCHEMA_VERSION, MINIMUM_READER_VERSION):
        raise sqlite3.DatabaseError('unsupported queue inbox reader')
    _base_schema(connection)
    return True


def _base_schema(connection):
    expected = {'schema_version': '2', 'dispatch_schema': '1', 'prompt_queue_schema': '1'}
    stored = dict(connection.execute('SELECT key,value FROM supervisor_meta'))
    if any(stored.get(key) != value for key, value in expected.items()):
        raise sqlite3.DatabaseError('unsupported queue inbox authority')
    # The queue's full validator writes rollback probes; read paths only inspect
    # its exact declarations. No repair, table scans or constraint probes here.
    for name, ddl in {**prompt_queue_schema.DDL, **prompt_queue_schema.INDEXES}.items():
        row = connection.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
        if row is None or _normalise(row[0]) != _normalise(ddl):
            raise sqlite3.DatabaseError('invalid queue inbox authority')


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
        _base_schema(connection)
        if not inspect_optional_schema(connection):
            raise InboxError('inbox_source_unavailable', 503)
    except (OSError, sqlite3.Error, ValueError):
        if connection is not None:
            connection.close()
        raise InboxError('inbox_source_unavailable', 503) from None
    try:
        # Errors raised by the observer (especially invalid sealed cursors)
        # retain their bounded domain code; never convert user input to a
        # generic source-availability warning.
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
        backup = target / 'commands.db'
        # A separate reader copies the complete last committed database while
        # caller holds writer admission. Backing up that writer can deadlock.
        with closing(_connect(path, read_only=True)) as source, closing(sqlite3.connect(backup)) as saved:
            source.backup(saved)
            if saved.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or saved.execute('PRAGMA foreign_key_check').fetchall():
                raise InboxError('inbox_backup_invalid', 503)
            saved.commit()
        os.chmod(backup, 0o600)
        if backup.is_symlink() or backup.stat().st_uid != os.getuid() or backup.stat().st_mode & 0o077:
            raise InboxError('inbox_backup_unavailable', 503)
        checksum = hashlib.sha256()
        with backup.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                checksum.update(block)
        manifest = {'schema': 'supervisor_workbench_inbox_v1', 'source': str(Path(path).resolve()),
                    'created_s': float(clock()), 'database': 'commands.db',
                    'size': backup.stat().st_size, 'sha256': checksum.hexdigest(),
                    'integrity_check': 'ok', 'foreign_key_check': []}
        manifest_path = target / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                           allow_nan=False, separators=(',', ':')) + '\n', encoding='utf-8')
        os.chmod(manifest_path, 0o600)
        if manifest_path.is_symlink() or manifest_path.stat().st_uid != os.getuid() or manifest_path.stat().st_mode & 0o077:
            raise InboxError('inbox_backup_unavailable', 503)
        for file in (backup, manifest_path):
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


def migrate(path, *, enabled=False, backup_root=None, clock):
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
                if (connection.execute('PRAGMA integrity_check').fetchall()[0][0] != 'ok'
                        or connection.execute('PRAGMA foreign_key_check').fetchone()):
                    raise InboxError('inbox_source_unavailable', 503)
                if backup_root is None:
                    raise InboxError('inbox_backup_required', 503)
                _backup(path, backup_root, clock)
                for ddl in DDL.values():
                    connection.execute(ddl)
                connection.execute('INSERT INTO supervisor_workbench_inbox_meta VALUES(1,1,1)')
                inspect_optional_schema(connection)
                if connection.execute('PRAGMA foreign_key_check(prompt_queue_inbox_evidence)').fetchone():
                    raise InboxError('inbox_source_unavailable', 503)
                connection.commit()
                return True
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise
    except (OSError, sqlite3.Error):
        raise InboxError('inbox_source_unavailable', 503) from None


def record_transition(connection, item, execution, event_id):
    """Caller owns original _reconcile writer transaction; absent stays absent."""
    if not inspect_optional_schema(connection):
        return
    if item['state'] == execution:
        return
    event = connection.execute(
        "SELECT event_id,session_id,item_id,revision,created_s,kind FROM prompt_queue_events WHERE event_id=?", (event_id,)).fetchone()
    if (event is None or event['session_id'] != item['session_id'] or event['item_id'] != item['item_id']
            or event['kind'] != 'reconciled'):
        raise sqlite3.DatabaseError('invalid queue inbox transition')
    if execution == 'unknown':
        connection.execute(
            'INSERT INTO prompt_queue_inbox_evidence(entry_event_id,item_id,operator_id,session_id,machine_id,'
            'command_id,attempt_id,target_digest,entry_revision,entered_s) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (event_id, item['item_id'], item['operator_id'], item['session_id'], item['machine_id'],
             item['command_id'], item['attempt_id'], item['target_digest'], event['revision'], event['created_s']))
    elif item['state'] == 'unknown' and execution in {'running', 'succeeded', 'failed', 'rejected'}:
        # No entry means legacy evidence is unavailable. Never invent one.
        connection.execute(
            'UPDATE prompt_queue_inbox_evidence SET resolution_event_id=?,resolution_revision=?,resolution_state=?,resolved_s=? '
            'WHERE item_id=? AND operator_id=? AND session_id=? AND machine_id=? AND command_id=? '
            'AND attempt_id=? AND target_digest=? AND resolution_event_id IS NULL',
            (event_id, event['revision'], execution, event['created_s'], item['item_id'], item['operator_id'],
             item['session_id'], item['machine_id'], item['command_id'], item['attempt_id'], item['target_digest']))


@dataclass(frozen=True, repr=False)
class QueueInboxCandidate:
    item_id: str
    session_id: str
    machine_id: str
    attempt_id: str
    target_digest: str
    occurrence: InboxOccurrence


@dataclass(frozen=True, repr=False)
class QueueInboxBatch:
    candidates: tuple[QueueInboxCandidate, ...]
    next_scan_cursor: str | None
    snapshot_watermark: str
    source_status: str
    warning_code: str | None


@dataclass(frozen=True, repr=False)
class QueueInboxInspection:
    candidate: QueueInboxCandidate | None
    resolution: InboxResolution | None
    snapshot_watermark: str
    source_status: str
    warning_code: str | None


def _watermark(connection):
    row = connection.execute('SELECT event_id FROM prompt_queue_events ORDER BY event_id DESC LIMIT 1').fetchone()
    return row[0] if row else 0


def _cursor(key, actor, data):
    raw = json.dumps({'v': 1, 'actor': hashlib.sha256(actor.encode()).hexdigest(), **data},
                     sort_keys=True, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw + hmac.digest(key, b'queue-inbox-scan-v1\0' + raw, 'sha256')).rstrip(b'=').decode('ascii')


def _uncursor(key, actor, token):
    try:
        if (not isinstance(token, str) or not 1 <= len(token) <= 2048
                or re.fullmatch(r'[A-Za-z0-9_-]+', token) is None):
            raise ValueError()
        raw = base64.b64decode(token + '=' * (-len(token) % 4), altchars=b'-_', validate=True)
        if base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii') != token:
            raise ValueError()
        payload, signature = raw[:-32], raw[-32:]
        if not hmac.compare_digest(signature, hmac.digest(key, b'queue-inbox-scan-v1\0' + payload, 'sha256')):
            raise ValueError()
        data = json.loads(payload)
        if (set(data) != {'v', 'actor', 'after', 'watermark', 'gap'} or type(data['v']) is not int or data['v'] != 1
                or data['actor'] != hashlib.sha256(actor.encode()).hexdigest()
                or not isinstance(data['after'], str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}', data['after']) is None
                or type(data['watermark']) is not int or not 0 <= data['watermark'] < 2**63
                or type(data['gap']) is not bool):
            raise ValueError()
        return data
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        raise InboxError('invalid_inbox_cursor') from None


_INSPECT_SQL = '''SELECT e.entry_event_id,e.item_id,e.operator_id,e.session_id,e.machine_id,e.command_id,
    e.attempt_id,e.target_digest,e.entry_revision,e.entered_s,e.resolution_event_id,e.resolution_revision,
    e.resolution_state,e.resolved_s,q.operator_id AS live_owner,q.session_id AS live_session,
    q.machine_id AS live_machine,q.command_id AS live_command,q.attempt_id AS live_attempt,
    q.target_digest AS live_target,q.state AS live_state,s.revision AS source_revision,
    a.item_id AS entry_item,a.session_id AS entry_session,a.revision AS actual_entry_revision,
    a.kind AS entry_kind,a.created_s AS actual_entered_s,
    z.item_id AS resolution_item,z.session_id AS resolution_session,z.revision AS actual_resolution_revision,
    z.kind AS resolution_kind,z.created_s AS actual_resolved_s,
    c.machine_id AS command_machine,c.session_id AS command_session,c.attempt_id AS command_attempt,c.action AS command_action
    FROM prompt_queue_inbox_evidence e
    JOIN prompt_queue_items q ON q.item_id=e.item_id
    JOIN prompt_queue_sessions s ON s.session_id=e.session_id
    JOIN supervisor_commands c ON c.command_id=e.command_id
    LEFT JOIN prompt_queue_events a ON a.event_id=e.entry_event_id
    LEFT JOIN prompt_queue_events z ON z.event_id=e.resolution_event_id
    WHERE e.operator_id=? AND e.entry_event_id=?'''


def _candidate(row):
    if (any(row[stored] != row[live] for stored, live in (
            ('operator_id', 'live_owner'), ('session_id', 'live_session'), ('machine_id', 'live_machine'),
            ('command_id', 'live_command'), ('attempt_id', 'live_attempt'), ('target_digest', 'live_target'),
            ('machine_id', 'command_machine'), ('session_id', 'command_session'), ('attempt_id', 'command_attempt'),
            ('item_id', 'entry_item'), ('session_id', 'entry_session'),
            ('entry_revision', 'actual_entry_revision'), ('entered_s', 'actual_entered_s')))
            or row['entry_kind'] != 'reconciled' or row['command_action'] != 'append_user_turn'
            or row['source_revision'] < row['entry_revision']):
        raise InboxError('inbox_source_unavailable', 503)
    digest = canonical_digest({'item': row['item_id'], 'owner': row['operator_id'], 'session': row['session_id'],
                               'command': row['command_id'], 'attempt': row['attempt_id'],
                               'target': row['target_digest'], 'event': row['entry_event_id']})
    occurrence = InboxOccurrence(row['operator_id'], 'queue', row['item_id'],
        f"qu1:{row['entry_event_id']}:{digest}", f"qr1:{row['source_revision']}", 'queue_unknown',
        datetime.fromtimestamp(row['entered_s'], tz=timezone.utc).isoformat().replace('+00:00', 'Z'),
        'queue_unknown', digest)
    return QueueInboxCandidate(row['item_id'], row['session_id'], row['machine_id'],
                               row['attempt_id'], row['target_digest'], occurrence)


def observe(connection, actor, *, after_cursor=None, limit=32, key):
    validate_actor(actor)
    if type(limit) is not int or not 1 <= limit <= 32:
        raise InboxError('invalid_inbox_limit')
    if not isinstance(key, bytes):
        raise InboxError('inbox_source_unavailable', 503)
    current = _watermark(connection)
    position = _uncursor(key, actor, after_cursor) if after_cursor is not None else {
        'after': '', 'watermark': current, 'gap': False}
    rows = connection.execute(
        "SELECT q.item_id,e.entry_event_id FROM prompt_queue_items q INDEXED BY idx_prompt_queue_owner "
        "LEFT JOIN prompt_queue_inbox_evidence e INDEXED BY uq_prompt_queue_inbox_active "
        "ON e.item_id=q.item_id AND e.resolution_event_id IS NULL "
        "WHERE q.operator_id=? AND q.state='unknown' AND q.item_id>? ORDER BY q.item_id LIMIT ?",
        (actor, position['after'], limit)).fetchall()
    candidates, gap = [], position['gap']
    for row in rows:
        evidence = connection.execute(_INSPECT_SQL, (actor, row['entry_event_id'])).fetchone() if row['entry_event_id'] is not None else None
        if evidence is None:
            gap = True
            continue
        try:
            candidates.append(_candidate(evidence))
        except (InboxError, ValueError, OverflowError, OSError):
            gap = True
    more = len(rows) == limit  # bounded proof; no +1 candidate or fill loop
    changed = current != position['watermark']
    next_cursor = _cursor(key, actor, {'after': rows[-1]['item_id'], 'watermark': position['watermark'],
                                     'gap': gap or changed}) if more else None
    warning = ('evidence_unavailable' if gap else 'source_changed' if changed else 'scan_incomplete' if more else None)
    return QueueInboxBatch(tuple(candidates), next_cursor, f"queue:{position['watermark']}",
                           'partial' if gap or changed or more else 'ok', warning)


def inspect_occurrence(connection, actor, occurrence):
    validate_actor(actor)
    watermark = f'queue:{_watermark(connection)}'
    if (type(occurrence) is not InboxOccurrence or occurrence.owner_id != actor
            or occurrence.source_kind != 'queue' or occurrence.notice_class != 'queue_unknown'):
        return QueueInboxInspection(None, None, watermark, 'ok', None)
    match = re.fullmatch(r'qu1:([1-9][0-9]{0,18}):([a-f0-9]{64})', occurrence.occurrence_revision)
    if match is None or int(match[1]) >= 2**63:
        return QueueInboxInspection(None, None, watermark, 'partial', 'evidence_unavailable')
    row = connection.execute(_INSPECT_SQL, (actor, int(match[1]))).fetchone()
    if row is None:
        return QueueInboxInspection(None, None, watermark, 'ok', None)
    try:
        candidate = _candidate(row)
        if (candidate.occurrence.key != occurrence.key
                or candidate.occurrence.evidence_digest != occurrence.evidence_digest):
            return QueueInboxInspection(None, None, watermark, 'partial', 'evidence_unavailable')
        resolution = None
        if row['resolution_event_id'] is not None:
            if (row['resolution_event_id'] <= row['entry_event_id']
                    or row['resolution_revision'] <= row['entry_revision']
                    or row['resolution_revision'] > row['source_revision']
                    or row['resolution_state'] not in {'running', 'succeeded', 'failed', 'rejected'}
                    or row['resolution_kind'] != 'reconciled'
                    or any(row[stored] != row[actual] for stored, actual in (
                        ('item_id', 'resolution_item'), ('session_id', 'resolution_session'),
                        ('resolution_revision', 'actual_resolution_revision'), ('resolved_s', 'actual_resolved_s')))):
                raise InboxError('inbox_source_unavailable', 503)
            resolution = InboxResolution('queue', occurrence.source_id, occurrence.occurrence_revision,
                'queue_unknown', 'exact_reconciliation', f"qe1:{row['resolution_event_id']}:{row['resolution_revision']}",
                occurrence.evidence_digest)
        elif row['live_state'] != 'unknown':
            raise InboxError('inbox_source_unavailable', 503)
        return QueueInboxInspection(candidate, resolution, watermark, 'ok', None)
    except (InboxError, ValueError, OverflowError, OSError, TypeError):
        return QueueInboxInspection(None, None, watermark, 'partial', 'evidence_unavailable')
