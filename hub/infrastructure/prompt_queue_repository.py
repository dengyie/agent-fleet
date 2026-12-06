"""Encrypted prompt queue in the real Supervisor command transaction domain.

No public operation calls a node or a model. Promotion issues exactly one
original command inside the same writer transaction that freezes its item.
"""
from __future__ import annotations

import base64
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time

from cryptography.exceptions import InvalidTag

from fleet_core.prompt_queue import (
    ACTOR_CAPACITY, BODY_RETENTION_S, GLOBAL_CAPACITY, ITEM_TTL_S, MUTABLE_STATES,
    RATE_LIMIT, RATE_WINDOW_S, SESSION_CAPACITY, QueueError, canonical_bytes, content_digest, mutation_digest,
    parse_mutation, parse_submission, token_digest, validate_token,
)
from fleet_core.result_files import redact_content
from fleet_core.session.crypto import AeadBox
from hub.application.prompt_queue_telemetry import PromptQueueTelemetry, record
from hub.domain.prompt_queue import QueueScope
from hub.domain.prompt_queue_ports import QueueSourceReleaseError
from hub.infrastructure import prompt_queue_schema as schema


# Private capability for the two repository owners which establish the
# original BEGIN IMMEDIATE transaction. This is never a service/HTTP value.
_QUEUE_WRITER = object()
_FALLBACK_SEAL = object()


@dataclass(frozen=True, slots=True)
class _RejectedRuntimeFallbackPermit:
    """Internal exact-source capability; never parsed from a request body."""
    seal: object
    connection: sqlite3.Connection
    request_id: str
    session_id: str
    command_id: str
    runtime_generation: str
    actor_id: str
    machine_id: str
    attempt_id: str


@dataclass
class _TransactionOutcome:
    committed: bool | None = None


class PromptQueueRepository:
    def __init__(self, db_path: Path, *, key: bytes | None, clock=time.time, telemetry=None):
        self.db_path = Path(db_path)
        self._box = AeadBox(key) if isinstance(key, bytes) and len(key) == 32 else None
        self._cursor_key = hashlib.sha256(b'prompt-queue-cursor-v1\0'+key).digest() if self._box else None
        self._clock = clock
        self.telemetry = telemetry if telemetry is not None else PromptQueueTelemetry()

    def _now(self):
        now = float(self._clock())
        if not math.isfinite(now) or not 0 <= now < 9007199254740992 - ITEM_TTL_S:
            raise QueueError('queue_unavailable', 503)
        return now

    def _require_key(self):
        if self._box is None:
            raise QueueError('queue_key_unavailable', 503)

    def _connect(self, *, initialized=True):
        # Never silently create a second store or initialize Supervisor itself.
        if not self.db_path.is_file() or self.db_path.is_symlink():
            raise QueueError('queue_unavailable', 503)
        from hub.infrastructure.supervisor_command_repository import (
            SupervisorCommandRepository, SupervisorCommandRepositoryError,
        )
        conn = None
        try:
            conn = SupervisorCommandRepository(self.db_path)._connect()
            expected = {'schema_version': '2', 'dispatch_schema': '1'}
            if initialized:
                expected['prompt_queue_schema'] = '1'
            stored = dict(conn.execute('SELECT key,value FROM supervisor_meta'))
            if any(stored.get(key) != value for key, value in expected.items()):
                raise QueueError('queue_unavailable', 503)
            return conn
        except (sqlite3.Error, SupervisorCommandRepositoryError, QueueError) as exc:
            if conn is not None:
                conn.close()
            if isinstance(exc, QueueError):
                raise
            raise QueueError('queue_unavailable', 503) from exc

    @contextmanager
    def _transaction(self, *, write=False, initialized=True, _outcome=None):
        conn = self._connect(initialized=initialized)
        try:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield conn
            conn.commit()
            if _outcome is not None:
                _outcome.committed = True
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.rollback()
                if _outcome is not None:
                    _outcome.committed = False
            raise QueueError('queue_unavailable', 503) from exc
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
                if _outcome is not None:
                    _outcome.committed = False
            raise
        finally:
            conn.close()

    @contextmanager
    def _writer_transaction(self):
        """Own S before source resources, retaining them through S close.

        Callers enter any source fence into the yielded resource stack only
        after the Supervisor writer has begun. Source contexts see the real
        transaction exception but cannot suppress it. No source is entered by
        ordinary queue traffic; this seam grants no native delegation ability.
        """
        resources = ExitStack()
        outcome = _TransactionOutcome()
        failure = (None, None, None)
        try:
            with self._transaction(write=True, _outcome=outcome) as connection:
                yield connection, resources
        except BaseException:
            failure = sys.exc_info()
            raise
        finally:
            try:
                # The inner owner has already committed/rolled back and closed
                # S. A cleanup error cannot be mistaken for a rollback of S.
                resources.__exit__(*failure)
            except BaseException:
                raise QueueSourceReleaseError(committed=outcome.committed) from None

    @staticmethod
    def _rejected_runtime_fallback_lane(conn, request_id, session_id):
        """Only the original rejected steer and its exact current lane qualify."""
        from hub.infrastructure import runtime_input_schema
        if not runtime_input_schema.inspect_optional_schema(conn):
            raise QueueError('writer_busy', 409)
        row = conn.execute('SELECT o.request_id,o.session_id,o.command_id,o.runtime_generation,'
            'o.actor_id,o.machine_id,o.attempt_id FROM main.runtime_input_operations o '
            'JOIN main.runtime_input_outcomes x ON x.request_id=o.request_id AND x.command_id=o.command_id '
            'JOIN main.runtime_input_lanes l ON l.request_id=o.request_id '
            'AND l.session_id=o.session_id AND l.command_id=o.command_id '
            'AND l.runtime_generation=o.runtime_generation '
            "WHERE o.request_id=? AND o.session_id=? AND o.operation='steer' "
            "AND x.state='rejected' AND l.state='rejected'",
            (request_id, session_id)).fetchone()
        if row is None:
            raise QueueError('writer_busy', 409)
        return row

    def _issue_rejected_runtime_fallback_permit(self, conn, *, request_id, session_id, _writer=None):
        """Private original N fallback owner only, inside its active S writer."""
        self._validate_transaction(conn, writer=_writer, write=True)
        if type(request_id) is not str or re.fullmatch(r'ri_[a-f0-9]{32}', request_id) is None:
            raise QueueError('invalid_queue_action', 400)
        row = self._rejected_runtime_fallback_lane(conn, request_id, session_id)
        return _RejectedRuntimeFallbackPermit(_FALLBACK_SEAL, conn,
            *(row[key] for key in ('request_id', 'session_id', 'command_id', 'runtime_generation',
                                   'actor_id', 'machine_id', 'attempt_id')))

    def _validate_fallback_permit(self, conn, scope, item_id, permit):
        if (type(permit) is not _RejectedRuntimeFallbackPermit or permit.seal is not _FALLBACK_SEAL
                or permit.connection is not conn or item_id != 'pqi_ri_' + permit.request_id[3:]
                or (scope.session_id, scope.actor, scope.machine_id, scope.attempt_id)
                != (permit.session_id, permit.actor_id, permit.machine_id, permit.attempt_id)):
            raise QueueError('invalid_queue_action', 400)
        row = self._rejected_runtime_fallback_lane(conn, permit.request_id, permit.session_id)
        if any(row[key] != getattr(permit, key) for key in (
                'request_id', 'session_id', 'command_id', 'runtime_generation',
                'actor_id', 'machine_id', 'attempt_id')):
            raise QueueError('writer_busy', 409)

    @staticmethod
    def _require_free_runtime_lane(conn, scope):
        try:
            from hub.infrastructure import runtime_input_schema
            installed = runtime_input_schema.inspect_optional_schema(conn)
            if installed and conn.execute(
                    'SELECT 1 FROM main.runtime_input_lanes WHERE session_id=? LIMIT 1',
                    (scope.session_id,)).fetchone() is not None:
                raise QueueError('writer_busy', 409)
        except QueueError:
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError):
            raise QueueError('queue_unavailable', 503) from None

    def _validate_transaction(self, conn, *, writer=None, write=False):
        """Check an internal original-store port without DDL or repair probes.

        SQLite's public Python API cannot attest BEGIN IMMEDIATE from
        in_transaction alone. Writers must also present the private capability
        held only by the repository code which owns that transaction.
        """
        if (not isinstance(conn, sqlite3.Connection) or not conn.in_transaction
                or write and writer is not _QUEUE_WRITER):
            raise QueueError('queue_unavailable', 503)
        main = [row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main']
        if (len(main) != 1 or Path(main[0]).resolve() != self.db_path.resolve()
                or write and conn.execute('PRAGMA query_only').fetchone()[0] != 0):
            raise QueueError('queue_unavailable', 503)
        expected = {'schema_version': '2', 'dispatch_schema': '1', 'prompt_queue_schema': '1'}
        stored = dict(conn.execute('SELECT key,value FROM supervisor_meta'))
        if any(stored.get(key) != value for key, value in expected.items()):
            raise QueueError('queue_unavailable', 503)
        for name, ddl in {**schema.DDL, **schema.INDEXES}.items():
            found = conn.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
            if found is None or schema._normalise(found[0]) != schema._normalise(ddl):
                raise QueueError('queue_unavailable', 503)

    def init(self):
        self._require_key()
        with self._transaction(write=True, initialized=False) as conn:
            from hub.infrastructure.prompt_queue_inbox import inspect_optional_schema
            inspect_optional_schema(conn)
            schema.migrate(conn)

    def migrate_inbox(self, *, enabled=False, backup_root=None):
        from hub.infrastructure.prompt_queue_inbox import migrate
        return migrate(self.db_path, enabled=enabled, backup_root=backup_root, clock=self._clock)

    def inbox_read(self):
        from hub.infrastructure.prompt_queue_inbox import read
        return read(self.db_path)

    def observe_inbox(self, actor, *, after_cursor=None, limit=32, connection=None):
        from hub.infrastructure.prompt_queue_inbox import observe, validate_connection
        if connection is None:
            with self.inbox_read() as conn:
                return self.observe_inbox(actor, after_cursor=after_cursor, limit=limit, connection=conn)
        validate_connection(connection, self.db_path)
        return observe(connection, actor, after_cursor=after_cursor, limit=limit, key=self._cursor_key)

    def inspect_inbox(self, actor, occurrence, *, connection=None):
        from hub.infrastructure.prompt_queue_inbox import inspect_occurrence, validate_connection
        if connection is None:
            with self.inbox_read() as conn:
                return self.inspect_inbox(actor, occurrence, connection=conn)
        validate_connection(connection, self.db_path)
        return inspect_occurrence(connection, actor, occurrence)

    @staticmethod
    def _readable(scope):
        if not isinstance(scope, QueueScope) or not scope.can_read:
            raise QueueError('queue_not_found', 404)

    @staticmethod
    def _controllable(scope):
        if not (scope.can_control if scope.can_control is not None else scope.can_enqueue):
            raise QueueError('control_unavailable', 403)

    def _enqueueable(self, scope):
        self._controllable(scope)
        if not scope.can_enqueue:
            status = 503 if scope.reason_code in {'queue_unavailable', 'queue_key_unavailable'} else 409
            raise QueueError(scope.reason_code or 'queue_unsupported', status)
        if (not scope.actor or not scope.session_id or not scope.machine_id or not scope.attempt_id
                or len(scope.target_digest) != 64):
            raise QueueError('queue_unsupported', 409)

    def _lane(self, conn, scope, *, create=False):
        lane = conn.execute('SELECT * FROM prompt_queue_sessions WHERE session_id=?', (scope.session_id,)).fetchone()
        if lane is None and create:
            conn.execute('INSERT INTO prompt_queue_sessions(session_id,target_digest,revision,next_position,updated_s) VALUES(?,?,?,?,?)',
                         (scope.session_id, scope.target_digest, 1, 1, self._now()))
            lane = conn.execute('SELECT * FROM prompt_queue_sessions WHERE session_id=?', (scope.session_id,)).fetchone()
        return lane

    def _event(self, conn, scope, item, kind, reason='', *, barrier=None, barrier_command_id=None):
        now = self._now()
        if barrier is None:
            conn.execute('UPDATE prompt_queue_sessions SET revision=revision+1,updated_s=? WHERE session_id=?',
                         (now, scope.session_id))
        else:
            conn.execute('UPDATE prompt_queue_sessions SET revision=revision+1,updated_s=?,barrier_code=?,barrier_command_id=? WHERE session_id=?',
                         (now, barrier, barrier_command_id, scope.session_id))
        revision = conn.execute('SELECT revision FROM prompt_queue_sessions WHERE session_id=?', (scope.session_id,)).fetchone()[0]
        conn.execute('INSERT INTO prompt_queue_events(session_id,revision,item_id,kind,reason_code,actor_id,submitter_id,created_s) VALUES(?,?,?,?,?,?,?,?)',
                     (scope.session_id, revision, item['item_id'] if item else None, kind, reason,
                      scope.actor, item['operator_id'] if item else '', now))
        return str(revision)

    def _aad(self, item):
        return canonical_bytes({'schema': 1, 'session_id': item['session_id'], 'item_id': item['item_id'],
                                'operator_id': item['operator_id'], 'body_revision': item['body_revision']})

    def _decrypt(self, item):
        self._require_key()
        try:
            if item['body_cipher'] is None:
                raise ValueError('missing body')
            text = self._box.decrypt(item['body_cipher'], self._aad(item)).decode('utf-8')
            if not hmac.compare_digest(content_digest(text), item['current_content_digest']):
                raise ValueError('body digest')
            return text
        except (InvalidTag, ValueError, TypeError, UnicodeError):
            raise QueueError('queue_body_unavailable', 503) from None

    @staticmethod
    def _iso(value):
        if value is None:
            return None
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat().replace('+00:00', 'Z')

    def _dto(self, row, scope):
        controls = scope.can_control if scope.can_control is not None else scope.can_enqueue
        actions = []
        if controls and row['state'] in MUTABLE_STATES:
            actions.append('cancel')
            if scope.can_enqueue and row['operator_id'] == scope.actor:
                if row['state'] in {'pending', 'paused'}:
                    actions.extend(['edit', 'move', 'pause' if row['state'] == 'pending' else 'resume'])
        text, reason = None, row['reason_code']
        try:
            text = redact_content(self._decrypt(row))[0] if row['body_cipher'] is not None else None
        except QueueError as exc:
            if exc.code == 'queue_key_unavailable':
                raise
            reason = 'queue_body_unavailable'
            actions = ['cancel'] if 'cancel' in actions else []
        return {'item_id': row['item_id'], 'state': row['state'], 'text': text,
                'body_revision': row['body_revision'], 'command_id': row['command_id'],
                'receipt_status': row['receipt_status'] if 'receipt_status' in row.keys() else '',
                'created_at': self._iso(row['created_s']), 'updated_at': self._iso(row['updated_s']),
                'expires_at': self._iso(row['expires_s']), 'terminal_at': self._iso(row['terminal_s']),
                'reason_code': reason, 'allowed_actions': sorted(actions),
                'submitted_by': row['operator_id']}

    def _snapshot(self, conn, scope):
        lane = self._lane(conn, scope)
        rows = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.MUTABLE}) ORDER BY position,item_id LIMIT 50',
                            (scope.session_id,)).fetchall()
        active = conn.execute(f'SELECT q.*,coalesce(c.receipt_status,\'\') AS receipt_status FROM prompt_queue_items q LEFT JOIN supervisor_commands c ON c.command_id=q.command_id WHERE q.session_id=? AND q.state IN ({schema.ACTIVE})',
                              (scope.session_id,)).fetchone()
        control = scope.can_control if scope.can_control is not None else scope.can_enqueue
        barrier = lane['barrier_code'] if lane else ''
        barrier = barrier or (active['state'] if active else '') or (rows[0]['reason_code'] or rows[0]['state'] if rows and rows[0]['state'] in {'paused', 'blocked'} else '') or scope.reason_code
        return {'schema_version': 1, 'session_id': scope.session_id,
                'revision': str(lane['revision']) if lane else '1',
                'capabilities': {'enqueue': scope.can_enqueue, 'cancel': bool(control),
                                 **{key: bool(control and scope.can_enqueue) for key in ('edit','move','pause','resume')},
                                 'acknowledge_failure': bool(control and scope.can_enqueue and lane and lane['barrier_code']=='review_required' and active is None)},
                'barrier': {'code': barrier, 'command_id': lane['barrier_command_id'] if lane else None},
                'active': self._dto(active, scope) if active else None,
                'items': [self._dto(row, scope) for row in rows]}

    def _block_unreadable(self, conn, scope):
        rows = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.MUTABLE})',
                            (scope.session_id,)).fetchall()
        for row in rows:
            try:
                self._decrypt(row)
            except QueueError as exc:
                if exc.code != 'queue_body_unavailable':
                    raise
                if row['state'] != 'blocked' or row['reason_code'] != 'queue_body_unavailable':
                    conn.execute("UPDATE prompt_queue_items SET state='blocked',reason_code='queue_body_unavailable',updated_s=? WHERE item_id=?",
                                 (self._now(),row['item_id']))
                    self._event(conn,scope,row,'blocked','queue_body_unavailable')

    def snapshot(self, scope):
        self._readable(scope)
        self._require_key()
        with self._transaction(write=True) as conn:
            self._expire(conn,scope)
            self._block_unreadable(conn,scope)
            self._purge_terminal_bodies(conn,scope=scope,limit=50)
            return self._snapshot(conn, scope)

    def _purge_terminal_bodies(self, conn, *, scope=None, limit=50):
        # Never forget an operation token or any unresolved execution evidence.
        # Queue text is a retained copy, independent of signed command policy.
        has_ledger = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_followup_completions'").fetchone()
        clause, args = (' AND q.session_id=?', [scope.session_id]) if scope else ('', [])
        release = (" AND (q.command_id IS NULL OR EXISTS(SELECT 1 FROM native_followup_completions f WHERE f.command_id=q.command_id AND f.execution IN ('succeeded','failed','rejected')))"
                   if has_ledger else ' AND q.command_id IS NULL')
        items = conn.execute(f'SELECT q.* FROM prompt_queue_items q WHERE q.state IN ({schema.TERMINAL}) AND q.body_cipher IS NOT NULL AND q.terminal_s<=?'+release+clause+' ORDER BY q.terminal_s,q.item_id LIMIT ?',
                             (self._now()-BODY_RETENTION_S,*args,limit)).fetchall()
        for item in items:
            conn.execute('UPDATE prompt_queue_items SET body_cipher=NULL,updated_s=? WHERE item_id=?',
                         (self._now(),item['item_id']))
            event_scope = scope or QueueScope('',item['session_id'],item['machine_id'],item['attempt_id'],
                                             item['target_digest'],True,False,'')
            self._event(conn,event_scope,item,'body_purged')
        return len(items)

    def maintain(self, limit=100):
        """Bounded global ciphertext cleanup; tombstones and ledgers survive."""
        self._require_key()
        if type(limit) is not int or not 1<=limit<=100:
            raise QueueError('invalid_queue_action',400)
        with self._transaction(write=True) as conn:
            return self._purge_terminal_bodies(conn,limit=limit)

    def _charge(self, conn, scope):
        now = self._now()
        window = int(now)//RATE_WINDOW_S*RATE_WINDOW_S
        conn.execute('DELETE FROM prompt_queue_rate_windows WHERE window_start_s<?', (window-RATE_WINDOW_S,))
        row = conn.execute('SELECT used FROM prompt_queue_rate_windows WHERE operator_id=? AND window_start_s=?',
                           (scope.actor, window)).fetchone()
        if row and row['used'] >= RATE_LIMIT:
            raise QueueError('queue_rate_limited', 429, retry_after=max(1, math.ceil(window+RATE_WINDOW_S-now)))
        conn.execute('INSERT INTO prompt_queue_rate_windows(operator_id,window_start_s,used) VALUES(?,?,1) ON CONFLICT(operator_id,window_start_s) DO UPDATE SET used=used+1',
                     (scope.actor, window))

    def _expire(self, conn, scope):
        expired = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.MUTABLE}) AND expires_s<=? ORDER BY position,item_id',
                               (scope.session_id, self._now())).fetchall()
        for item in expired:
            conn.execute("UPDATE prompt_queue_items SET state='expired',reason_code='queue_expired',updated_s=?,terminal_s=? WHERE item_id=?",
                         (self._now(), self._now(), item['item_id']))
            self._event(conn, scope, item, 'expired', 'queue_expired')

    def submit(self, scope, submission):
        self._readable(scope)
        self._require_key()
        # Frozen dataclasses are internal values, but still reject malformed construction.
        submission = parse_submission({'client_token': submission.client_token, 'text': submission.text})
        with self._transaction(write=True) as conn:
            return self._submit_in_transaction(conn, scope, submission, _writer=_QUEUE_WRITER)

    def _submit_in_transaction(self, conn, scope, submission, *, _writer=None, item_id=None,
                               _fallback_permit=None):
        """Protected submit seam for an original-store BEGIN IMMEDIATE owner.

        The caller may freeze a reserved identity for an atomic association;
        ordinary submissions retain their random pqi_<hex> namespace. The
        method neither starts nor ends the owning transaction.
        """
        self._validate_transaction(conn, writer=_writer, write=True)
        self._readable(scope)
        self._require_key()
        submission = parse_submission({'client_token': submission.client_token, 'text': submission.text})
        if item_id is not None and (type(item_id) is not str
                or re.fullmatch(r'pqi_ri_[a-f0-9]{32}', item_id) is None):
            raise QueueError('invalid_queue_action', 400)
        if _fallback_permit is not None:
            self._validate_fallback_permit(conn, scope, item_id, _fallback_permit)
        elif item_id is not None:
            # A reserved ID is not even a receipt-recovery credential. Only
            # the original N owner can supply it; ordinary token replay below
            # still retains its existing read-only lane-independent behavior.
            self._require_free_runtime_lane(conn, scope)
            raise QueueError('invalid_queue_action', 400)
        digest = token_digest(submission.client_token)
        old = conn.execute('SELECT * FROM prompt_queue_items WHERE submission_token_digest=?', (digest,)).fetchone()
        if old:
            if (old['operator_id'] != scope.actor or old['session_id'] != scope.session_id
                    or old['initial_content_digest'] != content_digest(submission.text)
                    or item_id is not None and old['item_id'] != item_id):
                raise QueueError('idempotency_conflict', 409)
            lane = self._lane(conn, scope)
            result = {'item': self._dto(old, scope), 'revision': str(lane['revision']), 'replayed': True}
            record(self.telemetry, 'increment', 'recovered_operation')
            return result
        # Runtime-input lanes and prompt-queue items share one writer fence.
        # A reserved identity conveys no authority. Only the original fallback
        # owner's typed exact-source permit can exempt that one rejected lane.
        if _fallback_permit is None:
            self._require_free_runtime_lane(conn, scope)
        self._enqueueable(scope)
        lane = self._lane(conn, scope, create=True)
        if lane['target_digest'] != scope.target_digest:
            raise QueueError('queue_target_changed', 409)
        self._expire(conn, scope)
        for clause, args, maximum in (
            ('session_id=?', (scope.session_id,), SESSION_CAPACITY),
            ('operator_id=?', (scope.actor,), ACTOR_CAPACITY), ('1', (), GLOBAL_CAPACITY),
        ):
            count = conn.execute(f'SELECT count(*) FROM prompt_queue_items WHERE state IN ({schema.MUTABLE}) AND ({clause})', args).fetchone()[0]
            if count >= maximum:
                raise QueueError('queue_capacity', 429,retry_after=60)
        self._charge(conn, scope)
        now = self._now()
        item = {'item_id': item_id if item_id is not None else 'pqi_'+secrets.token_hex(16),
                'session_id': scope.session_id, 'operator_id': scope.actor,
                'machine_id': scope.machine_id, 'attempt_id': scope.attempt_id,
                'target_digest': scope.target_digest, 'body_revision': 1}
        cipher = self._box.encrypt(submission.text.encode('utf-8'), self._aad(item))
        conn.execute('INSERT INTO prompt_queue_items(item_id,session_id,operator_id,machine_id,attempt_id,target_digest,submission_token_digest,initial_content_digest,current_content_digest,body_cipher,body_revision,position,state,created_s,updated_s,expires_s,reason_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (item['item_id'], scope.session_id, scope.actor, scope.machine_id, scope.attempt_id, scope.target_digest,
                      digest, content_digest(submission.text), content_digest(submission.text), cipher, 1,
                      lane['next_position'], 'pending', now, now, now+ITEM_TTL_S, ''))
        conn.execute('UPDATE prompt_queue_sessions SET next_position=next_position+1 WHERE session_id=?', (scope.session_id,))
        revision = self._event(conn, scope, item, 'submitted')
        saved = conn.execute('SELECT * FROM prompt_queue_items WHERE item_id=?', (item['item_id'],)).fetchone()
        return {'item': self._dto(saved, scope), 'revision': revision, 'replayed': False}

    @staticmethod
    def _receipt(row, request_id):
        receipt = {'request_id': request_id, 'outcome': row['outcome'], 'applied_revision': str(row['applied_revision'])}
        if row['outcome'] == 'rejected':
            receipt['error'] = {'code': row['error_code'], 'status': row['http_status']}
        return receipt

    def _mutation_replay(self, conn, scope, row, request_id):
        receipt = self._receipt(row, request_id)
        if row['outcome'] == 'rejected':
            retry = max(1, math.ceil((int(row['created_s'])//RATE_WINDOW_S+1)*RATE_WINDOW_S-self._now())) if row['error_code']=='queue_rate_limited' else None
            record(self.telemetry, 'increment', 'recovered_operation')
            raise QueueError(row['error_code'], row['http_status'], receipt=receipt,retry_after=retry)
        result = {'receipt': receipt, 'snapshot': self._snapshot(conn, scope)}
        record(self.telemetry, 'increment', 'recovered_operation')
        return result

    def mutate(self, scope, mutation):
        self._readable(scope)
        self._require_key()
        mutation = parse_mutation({'request_id': mutation.request_id, 'expected_revision': mutation.expected_revision,
                                   'action': mutation.action})
        digest, request_digest = token_digest(mutation.request_id), mutation_digest(scope.actor, scope.session_id, mutation)
        error, result = None, None
        with self._transaction(write=True) as conn:
            old = conn.execute('SELECT * FROM prompt_queue_mutations WHERE token_digest=?', (digest,)).fetchone()
            if old:
                if old['operator_id'] != scope.actor or old['session_id'] != scope.session_id or old['request_digest'] != request_digest:
                    raise QueueError('idempotency_conflict', 409)
                return self._mutation_replay(conn, scope, old, mutation.request_id)
            self._controllable(scope)
            if mutation.action['type'] == 'acknowledge_failure':
                self._enqueueable(scope)
            lane = self._lane(conn, scope, create=True)
            action = mutation.action
            item = None
            if 'item_id' in action:
                item = conn.execute('SELECT * FROM prompt_queue_items WHERE session_id=? AND item_id=?',
                                    (scope.session_id, action['item_id'])).fetchone()
                if item and action['type'] != 'cancel' and item['operator_id'] != scope.actor:
                    raise QueueError('control_unavailable', 403)
            self._expire(conn, scope)
            lane = self._lane(conn, scope)
            try:
                self._charge(conn, scope)
                if str(lane['revision']) != mutation.expected_revision:
                    raise QueueError('queue_changed', 409)
                if action['type'] == 'acknowledge_failure':
                    if lane['barrier_code'] != 'review_required' or lane['barrier_command_id'] != action['command_id']:
                        raise QueueError('invalid_queue_action', 409)
                    known = conn.execute("SELECT * FROM prompt_queue_items WHERE session_id=? AND command_id=? AND state IN ('failed','rejected')",
                                         (scope.session_id, action['command_id'])).fetchone()
                    has_ledger = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_followup_completions'").fetchone() is not None
                    direct = None
                    if has_ledger:
                        direct = conn.execute("SELECT f.* FROM native_followup_completions f JOIN supervisor_commands c ON c.command_id=f.command_id WHERE f.command_id=? AND f.execution IN ('failed','rejected') AND f.target_digest=? AND c.session_id=? AND c.attempt_id=?",
                                              (action['command_id'], lane['target_digest'], scope.session_id, scope.attempt_id)).fetchone()
                    if known is None and (direct is None or scope.target_digest != lane['target_digest']):
                        raise QueueError('invalid_queue_action', 409)
                    if direct is not None:
                        conn.execute('UPDATE native_followup_completions SET acknowledged=1 WHERE command_id=?', (action['command_id'],))
                    revision = self._event(conn, scope, known, 'failure_acknowledged', barrier='')
                else:
                    # Expiry may have changed an item during the transaction.
                    item = conn.execute('SELECT * FROM prompt_queue_items WHERE session_id=? AND item_id=?',
                                        (scope.session_id, action['item_id'])).fetchone()
                    if item is None:
                        raise QueueError('queue_item_not_found', 404)
                    if item['state'] not in MUTABLE_STATES:
                        raise QueueError('queue_already_committed' if item['command_id'] else 'invalid_queue_action', 409)
                    kind = action['type']
                    permitted = {'pending': {'edit','cancel','pause','move'},
                                 'paused': {'edit','cancel','resume','move'}, 'blocked': {'cancel'}}
                    if kind not in permitted[item['state']]:
                        raise QueueError('invalid_queue_action', 409)
                    if kind != 'cancel' and (not scope.can_enqueue or item['target_digest'] != scope.target_digest):
                        raise QueueError('queue_target_changed', 409)
                    now = self._now()
                    if kind == 'edit':
                        updated = dict(item)
                        updated['body_revision'] += 1
                        cipher = self._box.encrypt(action['text'].encode('utf-8'), self._aad(updated))
                        conn.execute('UPDATE prompt_queue_items SET body_revision=?,body_cipher=?,current_content_digest=?,updated_s=? WHERE item_id=?',
                                     (updated['body_revision'], cipher, content_digest(action['text']), now, item['item_id']))
                    elif kind == 'move':
                        ordered = [r['item_id'] for r in conn.execute(f'SELECT item_id FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.MUTABLE}) ORDER BY position,item_id', (scope.session_id,))]
                        before = action['before_id']
                        if before == item['item_id'] or (before is not None and before not in ordered):
                            raise QueueError('invalid_queue_action', 409)
                        ordered.remove(item['item_id'])
                        ordered.insert(len(ordered) if before is None else ordered.index(before), item['item_id'])
                        for position, item_id in enumerate(ordered, 1):
                            conn.execute('UPDATE prompt_queue_items SET position=?,updated_s=? WHERE item_id=?', (position, now, item_id))
                        conn.execute('UPDATE prompt_queue_sessions SET next_position=? WHERE session_id=?', (len(ordered)+1, scope.session_id))
                    else:
                        state = {'cancel': 'cancelled', 'pause': 'paused', 'resume': 'pending'}[kind]
                        conn.execute('UPDATE prompt_queue_items SET state=?,reason_code=?,updated_s=?,terminal_s=? WHERE item_id=?',
                                     (state, 'operator_cancelled' if kind == 'cancel' else '', now, now if kind == 'cancel' else None, item['item_id']))
                    revision = self._event(conn, scope, item, kind)
            except QueueError as exc:
                if exc.code in {'queue_unavailable','queue_key_unavailable','control_unavailable'}:
                    raise
                error, revision = exc, str(self._lane(conn, scope)['revision'])
            conn.execute('INSERT INTO prompt_queue_mutations(token_digest,operator_id,session_id,request_digest,outcome,http_status,error_code,applied_revision,created_s) VALUES(?,?,?,?,?,?,?,?,?)',
                         (digest, scope.actor, scope.session_id, request_digest,
                          'rejected' if error else 'accepted', error.status if error else 200,
                          error.code if error else '', int(revision), self._now()))
            receipt = {'request_id': mutation.request_id, 'outcome': 'rejected' if error else 'accepted', 'applied_revision': revision}
            if error:
                receipt['error'] = {'code': error.code, 'status': error.status}
                error.receipt = receipt
            else:
                result = {'receipt': receipt, 'snapshot': self._snapshot(conn, scope)}
        if error:
            if error.code == 'queue_changed':
                record(self.telemetry, 'increment', 'mutation_conflict')
            raise error
        return result

    def find_operation(self, scope, *, client_token=None, request_id=None):
        self._readable(scope)
        self._require_key()
        if (client_token is None) == (request_id is None):
            raise QueueError('invalid_queue_action', 400)
        value = validate_token(client_token if client_token is not None else request_id)
        with self._transaction() as conn:
            if client_token is not None:
                item = conn.execute('SELECT * FROM prompt_queue_items WHERE submission_token_digest=? AND operator_id=? AND session_id=?',
                                    (token_digest(value), scope.actor, scope.session_id)).fetchone()
                if item is None:
                    raise QueueError('queue_operation_not_found', 404)
                return {'item': self._dto(item, scope), 'revision': str(self._lane(conn, scope)['revision']), 'replayed': True}
            row = conn.execute('SELECT * FROM prompt_queue_mutations WHERE token_digest=? AND operator_id=? AND session_id=?',
                               (token_digest(value), scope.actor, scope.session_id)).fetchone()
            if row is None:
                raise QueueError('queue_operation_not_found', 404)
            return {'receipt': self._receipt(row, request_id), 'snapshot': self._snapshot(conn, scope)}

    def _cursor(self, scope, kind, value):
        body = canonical_bytes({'schema': 1, 'session': scope.session_id, 'kind': kind, 'value': value})
        signature = hmac.new(self._cursor_key, body, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(body+signature).decode().rstrip('=')

    def _uncursor(self, scope, kind, cursor):
        try:
            if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048:
                raise ValueError()
            raw = base64.b64decode(cursor+'='*(-len(cursor)%4), altchars=b'-_', validate=True)
            body, signature = raw[:-32], raw[-32:]
            if not hmac.compare_digest(hmac.new(self._cursor_key, body, hashlib.sha256).digest(), signature):
                raise ValueError()
            value = json.loads(body)
            if set(value) != {'schema','session','kind','value'} or value['schema'] != 1 or value['session'] != scope.session_id or value['kind'] != kind:
                raise ValueError()
            return value['value']
        except (ValueError, TypeError, UnicodeError):
            raise QueueError('invalid_cursor', 400) from None

    def history(self, scope, limit=20, before=None):
        self._readable(scope)
        self._require_key()
        if type(limit) is not int or not 1 <= limit <= 50:
            raise QueueError('invalid_cursor', 400)
        cursor = self._uncursor(scope, 'history', before) if before is not None else None
        clause, args = '', [scope.session_id]
        if cursor is not None:
            if (not isinstance(cursor, list) or len(cursor) != 2 or type(cursor[0]) not in (int,float)
                    or not math.isfinite(cursor[0]) or cursor[0]<0 or not isinstance(cursor[1],str)):
                raise QueueError('invalid_cursor', 400)
            clause = ' AND (terminal_s<? OR (terminal_s=? AND item_id<?))'
            args.extend([cursor[0], cursor[0], cursor[1]])
        with self._transaction() as conn:
            rows = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.TERMINAL})'+clause+' ORDER BY terminal_s DESC,item_id DESC LIMIT ?', (*args, limit+1)).fetchall()
            items = rows[:limit]
            next_cursor = self._cursor(scope, 'history', [items[-1]['terminal_s'], items[-1]['item_id']]) if len(rows)>limit else None
            return {'schema_version': 1, 'session_id': scope.session_id, 'items': [self._dto(row, scope) for row in items], 'next_cursor': next_cursor}

    def events(self, scope, after=None, limit=100):
        self._readable(scope)
        self._require_key()
        if type(limit) is not int or not 1 <= limit <= 100:
            raise QueueError('invalid_cursor', 400)
        value = self._uncursor(scope, 'events', after) if after is not None else None
        if value is not None and (type(value) is not int or value < 0):
            raise QueueError('invalid_cursor', 400)
        with self._transaction() as conn:
            latest = conn.execute('SELECT coalesce(max(event_id),0) FROM prompt_queue_events WHERE session_id=?', (scope.session_id,)).fetchone()[0]
            if value is not None and value>latest:
                raise QueueError('invalid_cursor', 400)
            rows = conn.execute('SELECT * FROM prompt_queue_events WHERE session_id=? AND event_id>? ORDER BY event_id LIMIT ?',
                                (scope.session_id, value if value is not None else latest, limit)).fetchall()
            return {'schema_version': 1, 'session_id': scope.session_id,
                    'events': [{'event_id': str(r['event_id']), 'revision': str(r['revision']), 'item_id': r['item_id'],
                                'kind': r['kind'], 'reason_code': r['reason_code'], 'created_at': self._iso(r['created_s'])} for r in rows],
                    'next_cursor': self._cursor(scope, 'events', rows[-1]['event_id'] if rows else latest),
                    'reset_required': after is None}

    def dispatch_candidates(self, limit=32, after=None):
        if type(limit) is not int or not 1<=limit<=32 or (after is not None and not isinstance(after,str)):
            raise QueueError('invalid_queue_action', 400)
        with self._transaction() as conn:
            return [r[0] for r in conn.execute(f'SELECT DISTINCT session_id FROM prompt_queue_items WHERE state IN ({schema.MUTABLE},{schema.ACTIVE}) AND session_id>? ORDER BY session_id LIMIT ?', (after or '',limit))]

    def telemetry_gauges(self, *, limit=GLOBAL_CAPACITY):
        """Read at most two fixed index windows, without bodies or identities.

        Existing indexes order by session/position, not age. Take a bounded
        window in that order and compute the age only when the whole mutable
        set was observed. LIMIT does not hide an unbounded SQL sort or COUNT.
        Unknowns are counted from a bounded active-index window, so a large
        number of non-unknown active items cannot cause an unbounded scan.
        """
        if type(limit) is not int or not 1 <= limit <= GLOBAL_CAPACITY:
            raise ValueError('invalid queue gauge limit')
        now = self._now()
        with self._transaction() as conn:
            pending = conn.execute(
                f'SELECT created_s FROM prompt_queue_items INDEXED BY idx_prompt_queue_pending '
                f'WHERE state IN ({schema.MUTABLE}) ORDER BY session_id,position,item_id LIMIT ?',
                (limit + 1,)).fetchall()
            active = conn.execute(
                f'SELECT state FROM prompt_queue_items INDEXED BY uq_prompt_queue_active '
                f'WHERE state IN ({schema.ACTIVE}) ORDER BY session_id LIMIT ?',
                (limit + 1,)).fetchall()
        pending_complete, active_complete = len(pending) <= limit, len(active) <= limit
        return {'pending_count': len(pending) if pending_complete else None,
                'oldest_pending_age': (max(0.0, now - min(row['created_s'] for row in pending))
                                       if pending_complete and pending else 0.0 if pending_complete else None),
                'unknown_count': sum(row['state'] == 'unknown' for row in active) if active_complete else None,
                'gauges_complete': pending_complete and active_complete}

    def _binding(self, session_id, states):
        with self._transaction() as conn:
            row = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({states}) ORDER BY position,item_id LIMIT 1', (session_id,)).fetchone()
            return {key: row[key] for key in ('item_id','session_id','operator_id','machine_id','attempt_id','target_digest','command_id','state')} if row else None

    def dispatch_binding(self, session_id):
        return self._binding(session_id, schema.MUTABLE)

    def active_binding(self, session_id):
        return self._binding(session_id, schema.ACTIVE)

    def _reconcile(self, conn, scope, evidence):
        active = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.ACTIVE})', (scope.session_id,)).fetchone()
        if active is None:
            return None
        exact = (evidence.session_id == active['session_id'] and evidence.command_id == active['command_id']
                 and evidence.attempt_id == active['attempt_id'] and evidence.target_digest == active['target_digest'])
        if not exact:
            return None
        execution = evidence.execution
        if execution == 'succeeded' and not evidence.fresh:
            return None
        if execution == 'idle' or (execution == 'unknown' and evidence.reason_code == 'command_pending'):
            return None
        if execution not in {'succeeded','failed','rejected','unknown','running'}:
            return None
        if execution == active['state'] and evidence.reason_code == active['reason_code']:
            return None
        terminal = execution in {'succeeded','failed','rejected'}
        conn.execute('UPDATE prompt_queue_items SET state=?,reason_code=?,updated_s=?,terminal_s=? WHERE item_id=?',
                     (execution, evidence.reason_code, self._now(), self._now() if terminal else None, active['item_id']))
        if execution in {'failed','rejected'}:
            self._event(conn, scope, active, 'reconciled', evidence.reason_code, barrier='review_required', barrier_command_id=active['command_id'])
        else:
            # Existing stop/quarantine/review barriers must never be cleared by
            # merely finishing the active native turn.
            self._event(conn, scope, active, 'reconciled', evidence.reason_code)
        from hub.infrastructure.prompt_queue_inbox import record_transition
        record_transition(conn, active, execution, conn.execute('SELECT last_insert_rowid()').fetchone()[0])
        updated = conn.execute('SELECT * FROM prompt_queue_items WHERE item_id=?', (active['item_id'],)).fetchone()
        return self._dto(updated, scope)

    def reconcile(self, scope, evidence):
        self._readable(scope)
        self._require_key()
        with self._transaction(write=True) as conn:
            return self._reconcile(conn, scope, evidence)

    def promote(self, scope, evidence, enqueue):
        self._readable(scope)
        self._require_key()
        with self._writer_transaction() as (conn, _source_resources):
            lane = self._lane(conn, scope)
            if lane is None:
                return None
            self._reconcile(conn, scope, evidence)
            self._expire(conn, scope)
            lane = self._lane(conn, scope)
            if lane['barrier_code']:
                return None
            if conn.execute(f'SELECT 1 FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.ACTIVE})', (scope.session_id,)).fetchone():
                return None
            head = conn.execute(f'SELECT * FROM prompt_queue_items WHERE session_id=? AND state IN ({schema.MUTABLE}) ORDER BY position,item_id LIMIT 1', (scope.session_id,)).fetchone()
            if head is None or head['state'] != 'pending':
                return None
            if (not scope.can_enqueue or scope.actor != head['operator_id']
                    or head['target_digest'] != scope.target_digest
                    or head['machine_id'] != scope.machine_id or head['attempt_id'] != scope.attempt_id):
                # A dispatcher must construct scope as the original submitter.
                # Actor mismatch alone is an integration error, not revocation.
                if scope.actor != head['operator_id']:
                    return None
                reason = 'queue_target_changed' if head['target_digest'] != scope.target_digest else scope.reason_code or 'control_unavailable'
                conn.execute("UPDATE prompt_queue_items SET state='blocked',reason_code=?,updated_s=? WHERE item_id=?", (reason, self._now(), head['item_id']))
                self._event(conn, scope, head, 'blocked', reason)
                return None
            if (not evidence.fresh or evidence.session_id != scope.session_id
                    or evidence.attempt_id != scope.attempt_id or evidence.target_digest != scope.target_digest
                    or evidence.execution not in {'idle','succeeded'}):
                return None
            if evidence.execution == 'succeeded' and evidence.command_id is None:
                return None
            try:
                text = self._decrypt(head)
            except QueueError as exc:
                if exc.code != 'queue_body_unavailable':
                    raise
                conn.execute("UPDATE prompt_queue_items SET state='blocked',reason_code='queue_body_unavailable',updated_s=? WHERE item_id=?", (self._now(), head['item_id']))
                self._event(conn, scope, head, 'blocked', 'queue_body_unavailable')
                return None
            from hub.application.supervisor_service import SupervisorServiceError
            # Only an existing durable command plus a different durable result
            # proves a duplicate. Ordinary idempotent reuse must remain zero.
            existing_command_id = None
            try:
                existing = conn.execute('SELECT command_id FROM supervisor_commands WHERE idempotency_key=?',
                                        ('prompt-queue:' + head['item_id'],)).fetchone()
                existing_command_id = existing['command_id'] if existing else None
            except Exception:
                pass  # An observational probe cannot gate native issuance.
            try:
                wire = enqueue(conn, scope, text, head['item_id'])
            except SupervisorServiceError as exc:
                # The command guard rereads the newest observation under this
                # same writer lock. Sampling before the transaction may have
                # raced a busy update or a target/account replacement.
                if exc.code == 'queue_target_changed':
                    conn.execute("UPDATE prompt_queue_items SET state='blocked',reason_code='queue_target_changed',updated_s=? WHERE item_id=?",
                                 (self._now(),head['item_id']))
                    self._event(conn,scope,head,'blocked','queue_target_changed')
                    return None
                if exc.code in {'session_busy','queue_changed','queue_pending'}:
                    return None
                raise
            command_id = wire.get('command_id') if isinstance(wire, Mapping) else None
            command = conn.execute('SELECT session_id,attempt_id,machine_id,action FROM supervisor_commands WHERE command_id=?', (command_id,)).fetchone()
            if (not command_id or command is None or command['session_id'] != scope.session_id
                    or command['machine_id'] != scope.machine_id or command['attempt_id'] != scope.attempt_id
                    or command['action'] != 'append_user_turn' or not conn.in_transaction):
                raise QueueError('queue_unavailable', 503)
            conn.execute("UPDATE prompt_queue_items SET state='committed',command_id=?,reason_code='',updated_s=? WHERE item_id=?", (command_id, self._now(), head['item_id']))
            self._event(conn, scope, head, 'committed')
            updated = conn.execute('SELECT * FROM prompt_queue_items WHERE item_id=?', (head['item_id'],)).fetchone()
            result = {'item_id': head['item_id'], 'command_id': command_id, 'item': self._dto(updated, scope)}
            created_s = head['created_s']
            duplicate = False
            if existing_command_id is not None and existing_command_id != command_id:
                try:
                    duplicate = conn.execute('SELECT 1 FROM supervisor_commands WHERE command_id=?',
                                             (existing_command_id,)).fetchone() is not None
                except Exception:
                    pass
        # The surrounding queue/command transaction has committed. Rollback,
        # including a failure after Supervisor insertion, contributes nothing.
        try:
            record(self.telemetry, 'promoted', max(0.0, self._now() - created_s))
        except Exception:
            pass
        if duplicate:
            record(self.telemetry, 'increment', 'duplicate_command_created')
        return result
