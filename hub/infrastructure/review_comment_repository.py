"""Versioned review bodies and queue association in one original-store writer."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import time

from cryptography.exceptions import InvalidTag

from fleet_core.prompt_queue import canonical_bytes, parse_submission
from fleet_core.session.crypto import AeadBox
from hub.domain.prompt_queue import QueueScope
from hub.domain.result_review import ReviewSelection
from hub.domain.review_comments import (
    BODY_RETENTION_S, MAX_BODY_BYTES, MAX_BODY_CHARS, MAX_UNSENT,
    CreateComment, DeliverComments, EditComment, ReviewCommentError, ReviewScope,
    canonical_digest, token_digest, validate_body, validate_comment_id,
)
from hub.infrastructure import review_comment_schema as schema
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository, _QUEUE_WRITER

_COMMENT_COLUMNS = ('comment_id,owner_id,session_id,command_id,machine_id,attempt_id,'
    'source_digest,queue_target_digest,result_digest,file_key,hunk_digest,side,start_line,'
    'end_line,quote_digest,latest_revision,created_s,updated_s')
_OP_COLUMNS = ('token_digest,owner_id,session_id,command_id,source_digest,kind,binding_digest,'
               'comment_id,revision,delivery_id,created_s')


class ReviewCommentRepository:
    def __init__(self, db_path, *, key, clock=time.time):
        self.db_path = Path(db_path)
        self._box = AeadBox(key) if type(key) is bytes and len(key) == 32 else None
        self._clock = clock

    def _now(self):
        try:
            value = self._clock()
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value < 2**53:
                raise ValueError()
            return float(value)
        except (ValueError, TypeError, OverflowError):
            raise ReviewCommentError('review_unavailable', 503) from None

    def _require_key(self):
        if self._box is None:
            raise ReviewCommentError('review_key_unavailable', 503)

    def _connect(self, *, read_only):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise ReviewCommentError('review_unavailable', 503)
        if not read_only:
            from hub.infrastructure.supervisor_command_repository import (
                SupervisorCommandRepository, SupervisorCommandRepositoryError,
            )
            try:
                return SupervisorCommandRepository(self.db_path)._connect()
            except SupervisorCommandRepositoryError:
                raise ReviewCommentError('review_unavailable', 503) from None
        conn = sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro',
                               uri=True, isolation_level=None, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('PRAGMA query_only=ON')
            return conn
        except BaseException:
            conn.close()
            raise

    @contextmanager
    def _transaction(self, *, write=False, initialized=True):
        conn = None
        try:
            conn = self._connect(read_only=not write)
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            installed = schema.inspect_optional_schema(conn)
            if initialized and not installed:
                raise ReviewCommentError('review_unavailable', 503)
            yield conn
            conn.commit()
        except (sqlite3.Error, OSError):
            raise ReviewCommentError('review_unavailable', 503) from None
        finally:
            if conn is not None:
                if conn.in_transaction:
                    conn.rollback()
                conn.close()

    def validate_read(self):
        with self._transaction():
            return True

    def _backup(self, destination):
        path = Path(destination)
        if path.exists() or path.is_symlink():
            raise ReviewCommentError('review_backup_unavailable', 503)
        try:
            path.mkdir(parents=True, exist_ok=False, mode=0o700)
            os.chmod(path, 0o700)
            if path.is_symlink() or path.stat().st_uid != os.getuid():
                raise ReviewCommentError('review_backup_unavailable', 503)
            backup = path / 'commands.db'
            with closing(self._connect(read_only=True)) as source, closing(sqlite3.connect(backup)) as saved:
                source.backup(saved)
                if (saved.execute('PRAGMA integrity_check').fetchall() != [('ok',)]
                        or saved.execute('PRAGMA foreign_key_check').fetchone()):
                    raise ReviewCommentError('review_backup_invalid', 503)
                saved.commit()
            os.chmod(backup, 0o600)
            checksum = hashlib.sha256()
            with backup.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    checksum.update(block)
            manifest = path / 'manifest.json'
            manifest.write_text(json.dumps({'schema': 'review_comment_v1',
                'source': str(self.db_path.resolve()), 'created_s': self._now(),
                'database': 'commands.db', 'size': backup.stat().st_size,
                'sha256': checksum.hexdigest(), 'integrity_check': 'ok',
                'foreign_key_check': []}, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n',
                encoding='utf-8')
            os.chmod(manifest, 0o600)
            for target in (path, backup, manifest):
                info = target.stat()
                if target.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ReviewCommentError('review_backup_unavailable', 503)
                descriptor = os.open(target, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        except (OSError, ValueError, sqlite3.Error):
            raise ReviewCommentError('review_backup_unavailable', 503) from None

    def migrate(self, *, enabled=False, backup_root=None):
        if enabled is False:
            return False
        if enabled is not True:
            raise ReviewCommentError('invalid_review_migration_gate')
        self._require_key()
        with self._transaction(initialized=False) as conn:
            if schema.inspect_optional_schema(conn):
                return False
        with self._transaction(write=True, initialized=False) as conn:
            if schema.inspect_optional_schema(conn):
                return False
            if backup_root is None:
                raise ReviewCommentError('review_backup_required', 503)
            if (any(row[0] != 'ok' for row in conn.execute('PRAGMA integrity_check'))
                    or conn.execute('PRAGMA foreign_key_check').fetchone()):
                raise ReviewCommentError('review_unavailable', 503)
            self._backup(backup_root)
            return schema.install(conn)

    def purge_expired_bodies(self, *, limit=50):
        """Explicit bounded ciphertext maintenance, independent of body keys.

        Revision identities, digests, operation tombstones and delivery members
        remain immutable. Read-only recovery never calls this writer operation.
        """
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ReviewCommentError('invalid_review_maintenance_limit')
        cutoff = self._now() - BODY_RETENTION_S
        with self._transaction(write=True) as conn:
            rows = conn.execute('SELECT comment_id,revision FROM review_comment_revisions '
                'WHERE created_s<=? AND payload_cipher IS NOT NULL '
                'ORDER BY created_s,comment_id,revision LIMIT ?', (cutoff, limit)).fetchall()
            conn.executemany('UPDATE review_comment_revisions SET payload_cipher=NULL '
                'WHERE comment_id=? AND revision=?',
                [(row['comment_id'], row['revision']) for row in rows])
            return len(rows)

    @staticmethod
    def _scope(scope):
        if type(scope) is not ReviewScope:
            raise ReviewCommentError('invalid_review_scope')
        scope.__post_init__()

    @staticmethod
    def _source(conn, scope):
        row = conn.execute('SELECT machine_id,session_id,attempt_id,action,dispatched_s '
                           'FROM supervisor_commands WHERE command_id=?', (scope.command_id,)).fetchone()
        if (row is None or row['action'] != 'append_user_turn' or row['dispatched_s'] <= 0
                or any(row[key] != getattr(scope, key) for key in
                       ('machine_id', 'session_id', 'attempt_id'))):
            raise ReviewCommentError('review_not_found', 404)

    def validate_source(self, scope):
        self._scope(scope)
        with self._transaction() as conn:
            self._source(conn, scope)

    @staticmethod
    def _protect(action, first, _second, _database, _trigger):
        if action == sqlite3.SQLITE_TRANSACTION and first in {'COMMIT', 'ROLLBACK', 'BEGIN'}:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @contextmanager
    def _admission(self, conn, scope, admission):
        if not callable(admission):
            raise ReviewCommentError('review_unavailable', 503)
        conn.set_authorizer(self._protect)
        try:
            fresh = admission(conn)
            self._scope(fresh)
            if fresh != scope:
                raise ReviewCommentError('review_target_changed', 409)
            self._source(conn, scope)
            yield
            # Encryption, queue insertion and source adapters are arbitrary
            # internal callbacks. Recheck the current grant before committing
            # their writes so mid-admission revocation rolls the whole unit back.
            fresh = admission(conn)
            self._scope(fresh)
            if fresh != scope:
                raise ReviewCommentError('review_target_changed', 409)
            self._source(conn, scope)
        finally:
            conn.set_authorizer(None)

    @staticmethod
    def _matches(row, scope):
        return (row['owner_id'] == scope.actor and row['session_id'] == scope.session_id
                and row['command_id'] == scope.command_id and row['source_digest'] == scope.source_digest)

    def _comment(self, conn, scope, comment_id):
        row = conn.execute('SELECT ' + _COMMENT_COLUMNS + ' FROM review_comments WHERE comment_id=?',
                           (comment_id,)).fetchone()
        if row is None or not self._matches(row, scope):
            raise ReviewCommentError('review_not_found', 404)
        return row

    def _operation(self, conn, scope, token, binding=None):
        row = conn.execute('SELECT ' + _OP_COLUMNS + ' FROM review_comment_operations WHERE token_digest=?',
                           (token_digest(token),)).fetchone()
        if row is not None and (not self._matches(row, scope)
                or binding is not None and not hmac.compare_digest(row['binding_digest'], binding)):
            raise ReviewCommentError('idempotency_conflict' if binding is not None else 'review_not_found',
                                     409 if binding is not None else 404)
        return row

    @staticmethod
    def _binding(kind, scope, value, comment_id=None):
        payload = asdict(value)
        payload.pop('client_token')
        return canonical_digest({'kind': kind, 'actor': scope.actor, 'session_id': scope.session_id,
            'command_id': scope.command_id, 'source_digest': scope.source_digest,
            'comment_id': comment_id, 'payload': payload})

    def _record(self, conn, scope, kind, token, binding, *, comment_id=None, revision=None, delivery_id=None):
        conn.execute('INSERT INTO review_comment_operations(' + _OP_COLUMNS + ') VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (token_digest(token), scope.actor, scope.session_id, scope.command_id, scope.source_digest,
             kind, binding, comment_id, revision, delivery_id, self._now()))

    @staticmethod
    def _aad(comment, revision, body_digest):
        return canonical_bytes({'schema': 'review_comment_v1', 'comment_id': comment['comment_id'],
            'owner_id': comment['owner_id'], 'session_id': comment['session_id'],
            'command_id': comment['command_id'], 'source_digest': comment['source_digest'],
            'result_digest': comment['result_digest'], 'file_key': comment['file_key'],
            'hunk_digest': comment['hunk_digest'], 'quote_digest': comment['quote_digest'],
            'machine_id': comment['machine_id'], 'attempt_id': comment['attempt_id'],
            'queue_target_digest': comment['queue_target_digest'],
            'side': comment['side'], 'start_line': comment['start_line'], 'end_line': comment['end_line'],
            'revision': revision, 'body_digest': body_digest})

    def _save_revision(self, conn, comment, revision, body, quote):
        self._require_key()
        body_digest = canonical_digest(body)
        cipher = self._box.encrypt(canonical_bytes({'body': body, 'quote': quote}),
                                   self._aad(comment, revision, body_digest))
        conn.execute('INSERT INTO review_comment_revisions VALUES(?,?,?,?,?)',
                     (comment['comment_id'], revision, body_digest, cipher, self._now()))

    def _payload(self, conn, comment, revision):
        self._require_key()
        row = conn.execute('SELECT body_digest,created_s,length(payload_cipher) AS cipher_size,'
                           'CASE WHEN length(payload_cipher)<=716800 THEN payload_cipher ELSE NULL END AS payload_cipher '
                           'FROM review_comment_revisions '
                           'WHERE comment_id=? AND revision=?', (comment['comment_id'], revision)).fetchone()
        try:
            if (row is None or row['payload_cipher'] is None or type(row['cipher_size']) is not int
                    or not 28 <= row['cipher_size'] <= 716800
                    or not 0 <= self._now() - row['created_s'] < BODY_RETENTION_S):
                raise ValueError()
            value = json.loads(self._box.decrypt(row['payload_cipher'],
                self._aad(comment, revision, row['body_digest'])).decode('utf-8'))
            if (type(value) is not dict or set(value) != {'body', 'quote'} or type(value['quote']) is not str
                    or len(value['quote'].encode('utf-8')) > 100 * 1024
                    or not hmac.compare_digest(canonical_digest(validate_body(value['body'])), row['body_digest'])
                    or canonical_digest({'result_digest': comment['result_digest'], 'file_key': comment['file_key'],
                        'hunk_digest': comment['hunk_digest'], 'side': comment['side'],
                        'start_line': comment['start_line'], 'end_line': comment['end_line'],
                        'quote': value['quote']}) != comment['quote_digest']):
                raise ValueError()
            return value
        except (InvalidTag, ValueError, TypeError, UnicodeError, RecursionError):
            raise ReviewCommentError('review_body_unavailable', 503) from None

    @staticmethod
    def _membership(conn, comment_id, revision):
        return conn.execute('SELECT d.item_id FROM review_comment_delivery_members m '
            'JOIN review_comment_deliveries d ON d.delivery_id=m.delivery_id '
            'WHERE m.comment_id=? AND m.revision=?', (comment_id, revision)).fetchone()

    def _dto(self, conn, comment, revision=None):
        revision = comment['latest_revision'] if revision is None else revision
        sent = self._membership(conn, comment['comment_id'], revision)
        reason = '' if comment['queue_target_digest'] else 'review_target_unverified'
        body = quote = None
        state = 'delivered' if sent else 'draft'
        try:
            payload = self._payload(conn, comment, revision)
            body, quote = payload['body'], payload['quote']
        except ReviewCommentError as exc:
            reason, state = exc.code, 'body_unavailable'
        value = {key: comment[key] for key in ('comment_id', 'owner_id', 'session_id', 'command_id',
            'result_digest', 'file_key', 'hunk_digest', 'side', 'start_line', 'end_line', 'created_s', 'updated_s')}
        value.update(quoted_text_digest=comment['quote_digest'], quoted_text=quote, body=body,
            revision=str(revision), state=state, delivery_item_id=sent['item_id'] if sent else None,
            reason_code=reason)
        return value

    def metadata(self, scope, comment_id):
        self._scope(scope)
        validate_comment_id(comment_id)
        with self._transaction() as conn:
            self._source(conn, scope)
            return dict(self._comment(conn, scope, comment_id))

    def list(self, scope):
        self._scope(scope)
        with self._transaction() as conn:
            self._source(conn, scope)
            rows = conn.execute('SELECT ' + _COMMENT_COLUMNS + ' FROM review_comments '
                'WHERE owner_id=? AND session_id=? AND command_id=? AND source_digest=? '
                'ORDER BY updated_s DESC,comment_id LIMIT 51',
                (scope.actor, scope.session_id, scope.command_id, scope.source_digest)).fetchall()
            return {'comments': [self._dto(conn, row) for row in rows[:50]], 'has_more': len(rows) > 50}

    @staticmethod
    def _capacity(conn, scope, *, replacing=None):
        count = conn.execute('SELECT count(*) FROM review_comments c WHERE c.owner_id=? '
            'AND c.session_id=? AND c.command_id=? AND NOT EXISTS(SELECT 1 FROM review_comment_delivery_members m '
            'WHERE m.comment_id=c.comment_id AND m.revision=c.latest_revision)',
            (scope.actor, scope.session_id, scope.command_id)).fetchone()[0]
        if count >= MAX_UNSENT and (replacing is None or ReviewCommentRepository._membership(
                conn, replacing['comment_id'], replacing['latest_revision']) is not None):
            raise ReviewCommentError('review_capacity', 429)

    def create(self, scope, value, selection, admission):
        self._scope(scope)
        if type(value) is not CreateComment or type(selection) is not ReviewSelection:
            raise ReviewCommentError('invalid_review_comment')
        value.__post_init__()
        self._selection(value, selection)
        binding = self._binding('create', scope, value)
        with self._transaction(write=True) as conn:
            self._source(conn, scope)
            old = self._operation(conn, scope, value.client_token, binding)
            if old is not None:
                return {'comment': self._dto(conn, self._comment(conn, scope, old['comment_id']), old['revision']),
                        'replayed': True}
            with self._admission(conn, scope, admission):
                self._capacity(conn, scope)
                now = self._now()
                comment = dict(comment_id='rc_' + secrets.token_hex(16), owner_id=scope.actor,
                    session_id=scope.session_id, command_id=scope.command_id, machine_id=scope.machine_id,
                    attempt_id=scope.attempt_id, source_digest=scope.source_digest,
                    queue_target_digest=scope.queue_target_digest or None, result_digest=value.result_digest,
                    file_key=value.file_key, hunk_digest=value.hunk_digest, side=value.side,
                    start_line=value.start_line, end_line=value.end_line, quote_digest=selection.quote_digest,
                    latest_revision=1, created_s=now, updated_s=now)
                conn.execute('INSERT INTO review_comments(' + _COMMENT_COLUMNS + ') VALUES(' + ','.join('?' for _ in comment) + ')',
                             tuple(comment.values()))
                self._save_revision(conn, comment, 1, value.body, selection.quote)
                self._record(conn, scope, 'create', value.client_token, binding,
                             comment_id=comment['comment_id'], revision=1)
                return {'comment': self._dto(conn, comment), 'replayed': False}

    @staticmethod
    def _selection(value, selection):
        if any(getattr(value, key) != getattr(selection, key) for key in
               ('result_digest', 'file_key', 'hunk_digest', 'side', 'start_line', 'end_line')):
            raise ReviewCommentError('review_selection_changed', 409)

    def edit(self, scope, comment_id, value, selection, admission):
        self._scope(scope)
        validate_comment_id(comment_id)
        if type(value) is not EditComment or type(selection) is not ReviewSelection:
            raise ReviewCommentError('invalid_review_comment')
        value.__post_init__()
        binding = self._binding('edit', scope, value, comment_id)
        with self._transaction(write=True) as conn:
            self._source(conn, scope)
            comment = self._comment(conn, scope, comment_id)
            old = self._operation(conn, scope, value.client_token, binding)
            if old is not None:
                return {'comment': self._dto(conn, comment, old['revision']), 'replayed': True}
            with self._admission(conn, scope, admission):
                if comment['latest_revision'] != int(value.expected_revision):
                    raise ReviewCommentError('review_changed', 409)
                if any(comment[key] != getattr(selection, key) for key in
                       ('result_digest', 'file_key', 'hunk_digest', 'side', 'start_line', 'end_line', 'quote_digest')):
                    raise ReviewCommentError('review_selection_changed', 409)
                self._capacity(conn, scope, replacing=comment)
                revision = comment['latest_revision'] + 1
                if revision >= 2**53:
                    raise ReviewCommentError('review_capacity', 429)
                self._save_revision(conn, comment, revision, value.body, selection.quote)
                conn.execute('UPDATE review_comments SET latest_revision=?,updated_s=? WHERE comment_id=?',
                             (revision, self._now(), comment_id))
                self._record(conn, scope, 'edit', value.client_token, binding,
                             comment_id=comment_id, revision=revision)
                return {'comment': self._dto(conn, self._comment(conn, scope, comment_id)), 'replayed': False}

    def _queue_metadata(self, conn, item_id):
        # A delivery recovery validates the original queue declarations through
        # their read-only port; no key, maintenance or body hydration occurs.
        PromptQueueRepository(self.db_path, key=None)._validate_transaction(conn)
        row = conn.execute('SELECT q.item_id,q.state,q.command_id,s.revision FROM prompt_queue_items q '
            'JOIN prompt_queue_sessions s ON s.session_id=q.session_id WHERE q.item_id=?', (item_id,)).fetchone()
        if row is None:
            raise ReviewCommentError('review_unavailable', 503)
        return {'item_id': row['item_id'], 'state': row['state'],
                'command_id': row['command_id'], 'revision': str(row['revision'])}

    def _delivery(self, conn, delivery_id):
        header = conn.execute('SELECT delivery_id,item_id,created_s FROM review_comment_deliveries '
                              'WHERE delivery_id=?', (delivery_id,)).fetchone()
        if header is None:
            raise ReviewCommentError('review_unavailable', 503)
        members = conn.execute('SELECT comment_id,revision FROM review_comment_delivery_members '
                               'WHERE delivery_id=? ORDER BY position LIMIT 50', (delivery_id,)).fetchall()
        return {**dict(header), 'comments': [{'comment_id': row['comment_id'], 'revision': str(row['revision'])}
                                           for row in members]}

    def _associate(self, conn, scope, delivery_id, item_id, comments):
        conn.execute('INSERT INTO review_comment_deliveries VALUES(?,?,?,?,?,?,?)',
            (delivery_id, scope.actor, scope.session_id, scope.command_id, scope.source_digest, item_id, self._now()))
        conn.executemany('INSERT INTO review_comment_delivery_members VALUES(?,?,?,?)',
            [(delivery_id, pos, value.comment_id, int(value.revision)) for pos, value in enumerate(comments, 1)])

    def deliver(self, scope, value, queue, admission):
        self._scope(scope)
        if type(value) is not DeliverComments or not isinstance(queue, PromptQueueRepository):
            raise ReviewCommentError('review_queue_unavailable', 503)
        value.__post_init__()
        binding = self._binding('deliver', scope, value)
        with self._transaction(write=True) as conn:
            self._source(conn, scope)
            old = self._operation(conn, scope, value.client_token, binding)
            if old is not None:
                delivery = self._delivery(conn, old['delivery_id'])
                return {'delivery': delivery, 'queue': self._queue_metadata(conn, delivery['item_id']), 'replayed': True}
            queue._validate_transaction(conn, writer=_QUEUE_WRITER, write=True)

            def current(connection):
                fresh, target = admission(connection)
                if (type(target) is not QueueScope or target.actor != scope.actor
                        or any(getattr(target, key) != getattr(scope, key) for key in
                               ('session_id', 'machine_id', 'attempt_id'))
                        or target.target_digest != scope.queue_target_digest):
                    raise ReviewCommentError('review_target_changed', 409)
                current.target = target
                return fresh

            with self._admission(conn, scope, current):
                if not scope.queue_target_digest:
                    raise ReviewCommentError('review_target_unverified', 409)
                sections = []
                for member in value.comments:
                    comment = self._comment(conn, scope, member.comment_id)
                    if not comment['queue_target_digest']:
                        raise ReviewCommentError('review_target_unverified', 409)
                    if comment['queue_target_digest'] != scope.queue_target_digest:
                        raise ReviewCommentError('review_target_changed', 409)
                    if self._membership(conn, member.comment_id, int(member.revision)) is not None:
                        raise ReviewCommentError('review_already_delivered', 409)
                    if comment['latest_revision'] != int(member.revision):
                        raise ReviewCommentError('review_changed', 409)
                    payload = self._payload(conn, comment, int(member.revision))
                    sections.append(f"[{comment['file_key']} {comment['side']}:{comment['start_line']}-{comment['end_line']}]\n"
                                    + payload['quote'] + '\n' + payload['body'])
                text = f'Review {scope.command_id}\n' + '\n\n'.join(sections)
                if len(text) > MAX_BODY_CHARS or len(text.encode('utf-8')) > MAX_BODY_BYTES:
                    raise ReviewCommentError('review_delivery_too_large', 409)
                token = 'review-delivery:' + token_digest(value.client_token)
                result = queue._submit_in_transaction(conn, current.target,
                    parse_submission({'client_token': token, 'text': text}), _writer=_QUEUE_WRITER)
                if result['replayed']:
                    raise ReviewCommentError('idempotency_conflict', 409)
                item_id = result['item']['item_id']
                delivery_id = 'rcd_' + secrets.token_hex(16)
                self._associate(conn, scope, delivery_id, item_id, value.comments)
                queue._event(conn, current.target, {'item_id': item_id, 'operator_id': scope.actor},
                             'review_comment_delivery', delivery_id)
                self._record(conn, scope, 'deliver', value.client_token, binding, delivery_id=delivery_id)
                return {'delivery': self._delivery(conn, delivery_id),
                        'queue': self._queue_metadata(conn, item_id), 'replayed': False}

    def lookup(self, scope, token):
        self._scope(scope)
        token_digest(token)
        with self._transaction() as conn:
            self._source(conn, scope)
            operation = self._operation(conn, scope, token)
            if operation is None:
                raise ReviewCommentError('review_not_found', 404)
            if operation['kind'] == 'deliver':
                delivery = self._delivery(conn, operation['delivery_id'])
                return {'operation': {'kind': 'deliver', **delivery},
                        'queue': self._queue_metadata(conn, delivery['item_id']), 'replayed': True}
            return {'operation': {'kind': operation['kind'], 'comment_id': operation['comment_id'],
                'revision': str(operation['revision']), 'created_s': operation['created_s']}, 'replayed': True}
