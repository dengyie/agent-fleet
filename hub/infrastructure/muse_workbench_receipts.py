"""Optional W5 proof index inside the original private Muse receipt authority.

Recovery never enters the lazy credential/decryption path. The immutable index
contains only hashes and original receipt keys; execution state stays in the
original receipt/tombstone tables.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from cryptography.fernet import Fernet, InvalidToken

from hub.domain.workbench_muse import (
    PROTOCOLS, MuseWorkbenchError, display_title,
    validate_actor, validate_binding_id, validate_digest, validate_identifier,
    validate_revision,
)
from hub.integrations.muse.client import MuseError

MAX_PROOFS_PER_ACCOUNT = 10000
_SCHEMA = (
    ('table', 'muse_workbench_receipt_meta', '''CREATE TABLE muse_workbench_receipt_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL,
        minimum_reader_version INTEGER NOT NULL)'''),
    ('table', 'workbench_muse_receipt_bindings', '''CREATE TABLE workbench_muse_receipt_bindings (
        owner TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision INTEGER NOT NULL,
        binding_id TEXT NOT NULL, protocol TEXT NOT NULL, token_digest TEXT NOT NULL,
        payload_digest TEXT NOT NULL, source_request_id TEXT NOT NULL,
        source_action TEXT NOT NULL, source_fingerprint TEXT NOT NULL, created REAL NOT NULL,
        PRIMARY KEY(owner,account_id,connection_revision,protocol,token_digest))'''),
    ('index', 'idx_muse_workbench_proof_source', '''CREATE INDEX idx_muse_workbench_proof_source
        ON workbench_muse_receipt_bindings(owner,account_id,source_request_id)'''),
    ('trigger', 'muse_workbench_proof_no_update', '''CREATE TRIGGER muse_workbench_proof_no_update
        BEFORE UPDATE ON workbench_muse_receipt_bindings BEGIN SELECT RAISE(ABORT,'immutable muse proof'); END'''),
    ('trigger', 'muse_workbench_proof_no_delete', '''CREATE TRIGGER muse_workbench_proof_no_delete
        BEFORE DELETE ON workbench_muse_receipt_bindings BEGIN SELECT RAISE(ABORT,'immutable muse proof'); END'''),
)


def _error(code='muse_store_unavailable', status=503):
    return MuseError(code, 'Muse 工作台回执暂时无法核实。', status)


def _sql(value):
    parts = re.split(r"('(?:[^']|'')*')", value or '')
    return ''.join(part if i % 2 else re.sub(r'\s+', ' ', part).lower()
                   for i, part in enumerate(parts)).strip().rstrip(';')


def inspect_muse_workbench_receipts(conn, *, allow_missing=False):
    try:
        rows = conn.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND "
            "(name GLOB 'muse_workbench_*' OR name GLOB 'workbench_muse_*' "
            "OR name GLOB 'idx_muse_workbench_*' OR tbl_name='workbench_muse_receipt_bindings')").fetchall()
        if not rows and allow_missing:
            return False
        expected = {name: (kind, _sql(sql)) for kind, name, sql in _SCHEMA}
        actual = {row[1]: (row[0], _sql(row[2])) for row in rows}
        if len(rows) != len(expected) or actual != expected:
            raise _error('muse_schema_unsupported')
        versions = conn.execute('SELECT singleton,schema_version,minimum_reader_version '
                                'FROM muse_workbench_receipt_meta LIMIT 2').fetchall()
        if len(versions) != 1 or tuple(versions[0]) != (1, 1, 1):
            raise _error('muse_schema_unsupported')
        return True
    except sqlite3.Error:
        raise _error('muse_schema_unsupported') from None


@dataclass(frozen=True)
class MuseReceiptBinding:
    binding_id: str
    protocol: str
    token_digest: str
    payload_digest: str

    def __post_init__(self):
        try:
            validate_binding_id(self.binding_id)
            validate_digest(self.token_digest)
            validate_digest(self.payload_digest)
            if self.protocol not in PROTOCOLS:
                raise ValueError()
        except (MuseWorkbenchError, TypeError, ValueError):
            raise _error('invalid_muse_proof', 400) from None


def _source_row(conn, owner, account, request):
    columns = 'connection_revision,fingerprint,action,state,created'
    rows = []
    for table in ('receipts', 'receipt_tombstones'):
        row = conn.execute(f'SELECT {columns} FROM {table} WHERE owner=? AND account_id=? AND request_id=?',
                           (owner, account, request)).fetchone()
        if row is not None:
            rows.append(row)
    if len(rows) > 1:
        raise _error('muse_receipt_ambiguous')
    return rows[0] if rows else None


def claim_workbench_proof(conn, owner, account, revision, request, action, fingerprint, binding):
    """Called inside the original claim transaction, after legacy pruning."""
    if type(binding) is not MuseReceiptBinding:
        raise _error('invalid_muse_proof', 400)
    inspect_muse_workbench_receipts(conn)
    expected_action = {'muse_send_v1': 'send', 'muse_cancel_v1': 'cancel', 'muse_decision_v1': 'approval'}
    if expected_action[binding.protocol] != action:
        raise _error('muse_request_conflict', 409)
    key = (owner, account, revision, binding.protocol, binding.token_digest)
    existing = conn.execute('SELECT binding_id,payload_digest,source_request_id,source_action,source_fingerprint '
        'FROM workbench_muse_receipt_bindings WHERE owner=? AND account_id=? AND connection_revision=? '
        'AND protocol=? AND token_digest=?', key).fetchone()
    expected = (binding.binding_id, binding.payload_digest, request, action, fingerprint)
    if existing is not None:
        if tuple(existing) != expected:
            raise _error('muse_request_conflict', 409)
        source = _source_row(conn, owner, account, request)
        if source is None:
            raise _error('muse_receipt_evidence_lost', 410)
        if tuple(source[:3]) != (revision, fingerprint, action):
            raise _error('muse_request_conflict', 409)
        return
    retained = conn.execute('SELECT connection_revision,source_action,source_fingerprint,binding_id,protocol '
        'FROM workbench_muse_receipt_bindings INDEXED BY idx_muse_workbench_proof_source '
        'WHERE owner=? AND account_id=? AND source_request_id=? LIMIT 1',
        (owner, account, request)).fetchone()
    if retained is not None:
        source = _source_row(conn, owner, account, request)
        if source is None:
            raise _error('muse_receipt_evidence_lost', 410)
        if (tuple(retained) != (revision, action, fingerprint, binding.binding_id, binding.protocol)
                or tuple(source[:3]) != (revision, fingerprint, action)):
            raise _error('muse_request_conflict', 409)
    count = conn.execute('SELECT count(*) FROM workbench_muse_receipt_bindings '
                         'WHERE owner=? AND account_id=?', (owner, account)).fetchone()[0]
    if count >= MAX_PROOFS_PER_ACCOUNT:
        raise _error('muse_receipt_capacity')
    conn.execute('INSERT INTO workbench_muse_receipt_bindings '
        '(owner,account_id,connection_revision,binding_id,protocol,token_digest,payload_digest,'
        'source_request_id,source_action,source_fingerprint,created) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
        (owner, account, revision, binding.binding_id, binding.protocol, binding.token_digest,
         binding.payload_digest, request, action, fingerprint, time.time()))


class MuseWorkbenchReceiptStore:
    """Narrow mixin, with no dependency on credential decryption or lazy init."""

    def _workbench_paths(self, *, key=False):
        try:
            directory = self.directory.lstat()
            database = self.path.lstat()
            if (not stat.S_ISDIR(directory.st_mode) or directory.st_mode & 0o077
                    or not stat.S_ISREG(database.st_mode) or database.st_mode & 0o077):
                raise _error()
            if key:
                mode = (self.directory / 'credentials.key').lstat().st_mode
                if not stat.S_ISREG(mode) or mode & 0o077:
                    raise _error()
        except OSError:
            raise _error() from None

    def assert_workbench_live_ready(self):
        self._workbench_paths(key=True)
        with self._workbench_read_connection() as conn:
            return inspect_muse_workbench_receipts(conn)

    @staticmethod
    def _workbench_base(conn):
        required = {
            'accounts': {'owner', 'account_id', 'revision', 'label'},
            'receipts': {'owner', 'account_id', 'request_id', 'fingerprint', 'action', 'state', 'created', 'connection_revision'},
            'receipt_tombstones': {'owner', 'account_id', 'request_id', 'fingerprint', 'action', 'state', 'created', 'connection_revision'},
        }
        for table, columns in required.items():
            if not columns <= {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}:
                raise _error('muse_schema_unsupported')

    @contextmanager
    def _workbench_read_connection(self, *, require_proofs=True):
        self._workbench_paths()
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10,
                                         isolation_level=None)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute('PRAGMA query_only=ON')
                conn.execute('BEGIN')
                try:
                    self._workbench_base(conn)
                    inspect_muse_workbench_receipts(conn, allow_missing=not require_proofs)
                    yield conn
                finally:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
        except (sqlite3.Error, OSError, ValueError):
            raise _error() from None

    def inspect_workbench_receipts(self):
        if not self.path.exists() and not self.path.is_symlink():
            return False
        with self._workbench_read_connection(require_proofs=False) as conn:
            return inspect_muse_workbench_receipts(conn, allow_missing=True)

    @staticmethod
    def _workbench_account(row):
        if row is None:
            return None
        try:
            account = validate_identifier(row['account_id'])
            if type(row['revision']) is not int:
                raise ValueError()
            revision = validate_revision(str(row['revision']))
        except (MuseWorkbenchError, ValueError):
            raise _error('muse_schema_unsupported') from None
        return {'account_id': account, 'revision': revision, 'label': display_title(row['label'])}

    def account_metadata_readonly(self, owner, account_id):
        validate_actor(owner)
        validate_identifier(account_id)
        with self._workbench_read_connection(require_proofs=False) as conn:
            return self._workbench_account(conn.execute('SELECT account_id,revision,label FROM accounts '
                'WHERE owner=? AND account_id=?', (owner, account_id)).fetchone())

    def list_account_metadata_readonly(self, owner, limit=100):
        validate_actor(owner)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise _error('invalid_limit', 400)
        with self._workbench_read_connection(require_proofs=False) as conn:
            rows = conn.execute('SELECT account_id,revision,label FROM accounts WHERE owner=? '
                                'ORDER BY account_id LIMIT ?', (owner, limit + 1)).fetchall()
            return {'accounts': [self._workbench_account(row) for row in rows[:limit]], 'has_more': len(rows) > limit}

    def workbench_receipt_readonly(self, owner, account_id, revision, binding_id, protocol, token_digest, payload_digest):
        validate_actor(owner)
        validate_identifier(account_id)
        validate_revision(revision)
        binding = MuseReceiptBinding(binding_id, protocol, token_digest, payload_digest)
        with self._workbench_read_connection() as conn:
            account = self._workbench_account(conn.execute('SELECT account_id,revision,label FROM accounts '
                'WHERE owner=? AND account_id=?', (owner, account_id)).fetchone())
            if account is None or account['revision'] != revision:
                raise _error('muse_connection_changed', 409)
            row = conn.execute('SELECT binding_id,payload_digest,source_request_id,source_action,source_fingerprint '
                'FROM workbench_muse_receipt_bindings WHERE owner=? AND account_id=? AND connection_revision=? '
                'AND protocol=? AND token_digest=?', (owner, account_id, int(revision), protocol, token_digest)).fetchone()
            if row is None:
                raise _error('muse_receipt_not_found', 404)
            if (row['binding_id'], row['payload_digest']) != (binding.binding_id, binding.payload_digest):
                raise _error('muse_request_conflict', 409)
            source = _source_row(conn, owner, account_id, row['source_request_id'])
            if source is None:
                raise _error('muse_receipt_evidence_lost', 410)
            if tuple(source[:3]) != (int(revision), row['source_fingerprint'], row['source_action']):
                raise _error('muse_request_conflict', 409)
            state = source['state']
            if state not in ('confirmed', 'rejected', 'unknown', 'retryable', 'dispatching'):
                raise _error('muse_schema_unsupported')
            if state == 'dispatching' and time.time() - source['created'] > self._DISPATCH_STALE_SECONDS:
                state = 'unknown'
            return {'state': state, 'recovery_state': state if state in ('confirmed', 'rejected') else 'unknown'}

    def _workbench_backup(self, target):
        self._workbench_paths(key=True)
        key_path = self.directory / 'credentials.key'
        fd = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            key = stream.read(45)
        try:
            if len(key) != 44:
                raise ValueError()
            cipher = Fernet(key)
            # Migration may decrypt solely to prove this unit is restorable.
            # Local receipt recovery never enters this backup path.
            with self._workbench_read_connection(require_proofs=False) as source:
                for row in source.execute('SELECT login FROM accounts'):
                    cipher.decrypt(row[0])
        except (ValueError, TypeError, InvalidToken):
            raise _error('muse_backup_failed') from None
        target = Path(target)
        target.mkdir(mode=0o700)
        with self._workbench_read_connection(require_proofs=False) as source:
            if source.execute('PRAGMA integrity_check').fetchall()[0][0] != 'ok':
                raise _error('muse_backup_failed')
            fd = os.open(target / 'muse.db', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with closing(sqlite3.connect(target / 'muse.db')) as destination:
                source.backup(destination)
                if destination.execute('PRAGMA integrity_check').fetchall()[0][0] != 'ok':
                    raise _error('muse_backup_failed')
        with os.fdopen(os.open(target / 'credentials.key', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as stream:
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
        hashes = {name: hashlib.sha256((target / name).read_bytes()).hexdigest() for name in ('muse.db', 'credentials.key')}
        manifest = json.dumps({'schema_version': 1, 'sha256': hashes}, sort_keys=True, separators=(',', ':'))
        with os.fdopen(os.open(target / 'manifest.json', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as stream:
            stream.write(manifest)
            stream.flush()
            os.fsync(stream.fileno())

    def migrate_workbench_receipts(self, *, enabled=False, backup_root=None):
        if enabled is not True:
            raise _error('muse_migration_disabled')
        with self._workbench_read_connection(require_proofs=False) as conn:
            if inspect_muse_workbench_receipts(conn, allow_missing=True):
                return False
        if backup_root is None:
            raise _error('muse_backup_required')
        self._workbench_paths(key=True)
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=rw', uri=True,
                                         timeout=15, isolation_level=None)) as conn:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    self._workbench_base(conn)
                    if inspect_muse_workbench_receipts(conn, allow_missing=True):
                        return False
                    self._workbench_backup(backup_root)
                    for _, _, sql in _SCHEMA:
                        conn.execute(sql)
                    conn.execute('INSERT INTO muse_workbench_receipt_meta VALUES(1,1,1)')
                    inspect_muse_workbench_receipts(conn)
                    conn.execute('COMMIT')
                    return True
                finally:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
        except (sqlite3.Error, OSError, ValueError, TypeError):
            raise _error('muse_migration_failed') from None
