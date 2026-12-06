"""Optional runtime ledger in the original Supervisor command database.

Submission owns one SQLite writer transaction including the signed outbox
callback. Read-only recovery never negotiates WAL or initializes a repository.
Native outcomes remain immutable; independent, exact completion evidence owns
writer release. No method calls a node, model, protocol adapter, or permit issuer.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing, contextmanager
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import time

from fleet_core.prompt_queue import canonical_bytes
from fleet_core.runtime_input import (
    InterruptOutcome, RuntimeInputError, SteeringOutcome,
    validate_interrupt_payload, validate_steering_payload,
)
from fleet_core.session.crypto import AeadBox
from hub.domain.runtime_input import (
    BODY_RETENTION_S, FRESHNESS_S, GLOBAL_CAPACITY, MAX_OBSERVATIONS, OPERATIONS,
    RATE_LIMIT, RATE_WINDOW_S, RuntimeCompletionEvidence, RuntimeInputScope,
    RuntimeObservation, canonical_digest, generation, identifier, token_digest,
)
from hub.infrastructure import runtime_input_schema as schema


_PUBLIC_COLUMNS = ('request_id,command_id,session_id,operation,runtime_generation,created_s')


class RuntimeInputRepository:
    def __init__(self, db_path: Path, *, key: bytes | None, clock=time.time):
        self.db_path = Path(db_path)
        self._box = AeadBox(key) if isinstance(key, bytes) and len(key) == 32 else None
        self._clock = clock

    def _now(self):
        try:
            raw = self._clock()
            if type(raw) not in (int, float):
                raise TypeError()
            now = float(raw)
        except (ValueError, TypeError, OverflowError):
            raise RuntimeInputError('runtime_input_unavailable', 503) from None
        if not math.isfinite(now) or not 0 <= now < 9007199254740992:
            raise RuntimeInputError('runtime_input_unavailable', 503)
        return now

    def _require_key(self):
        if self._box is None:
            raise RuntimeInputError('runtime_input_key_unavailable', 503)

    def _connect(self, *, read_only):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise RuntimeInputError('runtime_input_unavailable', 503)
        if read_only:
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
        from hub.infrastructure.supervisor_command_repository import (
            SupervisorCommandRepository, SupervisorCommandRepositoryError,
        )
        try:
            return SupervisorCommandRepository(self.db_path)._connect()
        except SupervisorCommandRepositoryError:
            raise RuntimeInputError('runtime_input_unavailable', 503) from None

    @contextmanager
    def _transaction(self, *, write=False, initialized=True):
        conn = None
        try:
            conn = self._connect(read_only=not write)
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            installed = schema.inspect_optional_schema(conn)
            if initialized and not installed:
                raise RuntimeInputError('runtime_input_unavailable', 503)
            yield conn
            conn.commit()
        except (sqlite3.Error, OSError):
            raise RuntimeInputError('runtime_input_unavailable', 503) from None
        finally:
            if conn is not None:
                if conn.in_transaction:
                    conn.rollback()
                conn.close()

    def _backup(self, destination):
        target = Path(destination)
        if target.exists() or target.is_symlink():
            raise RuntimeInputError('runtime_input_backup_unavailable', 503)
        try:
            target.mkdir(parents=True, exist_ok=False, mode=0o700)
            os.chmod(target, 0o700)
            if target.is_symlink() or target.stat().st_uid != os.getuid():
                raise RuntimeInputError('runtime_input_backup_unavailable', 503)
            backup = target / 'commands.db'
            with closing(self._connect(read_only=True)) as source, closing(sqlite3.connect(backup)) as saved:
                source.backup(saved)
                if (saved.execute('PRAGMA integrity_check').fetchall() != [('ok',)]
                        or saved.execute('PRAGMA foreign_key_check').fetchone()):
                    raise RuntimeInputError('runtime_input_backup_invalid', 503)
                saved.commit()
            os.chmod(backup, 0o600)
            checksum = hashlib.sha256()
            with backup.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    checksum.update(block)
            manifest = target / 'manifest.json'
            manifest.write_text(json.dumps({'schema': 'runtime_input_v1',
                'source': str(self.db_path.resolve()), 'created_s': self._now(),
                'database': 'commands.db', 'size': backup.stat().st_size,
                'sha256': checksum.hexdigest(), 'integrity_check': 'ok',
                'foreign_key_check': []}, sort_keys=True, separators=(',', ':'),
                allow_nan=False) + '\n', encoding='utf-8')
            os.chmod(manifest, 0o600)
            for path in (target, backup, manifest):
                stat = path.stat()
                if path.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                    raise RuntimeInputError('runtime_input_backup_unavailable', 503)
                descriptor = os.open(path, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        except (OSError, ValueError, sqlite3.Error):
            raise RuntimeInputError('runtime_input_backup_unavailable', 503) from None

    def migrate(self, *, enabled=False, backup_root=None):
        if enabled is False:
            return False
        if enabled is not True:
            raise RuntimeInputError('invalid_runtime_input_migration_gate')
        self._require_key()
        with self._transaction(initialized=False) as conn:
            if schema.inspect_optional_schema(conn):
                return False
        # Reinspect after original-store writer admission. A separate reader
        # backs up the last committed snapshot while this writer excludes DDL.
        with self._transaction(write=True, initialized=False) as conn:
            if schema.inspect_optional_schema(conn):
                return False
            if backup_root is None:
                raise RuntimeInputError('runtime_input_backup_required', 503)
            if (any(row[0] != 'ok' for row in conn.execute('PRAGMA integrity_check'))
                    or conn.execute('PRAGMA foreign_key_check').fetchone()):
                raise RuntimeInputError('runtime_input_unavailable', 503)
            self._backup(backup_root)
            return schema.install(conn)

    @staticmethod
    def _scope(scope, *, readable=True):
        if type(scope) is not RuntimeInputScope:
            raise RuntimeInputError('invalid_runtime_input_scope')
        scope.__post_init__()
        if readable and not scope.can_read:
            raise RuntimeInputError('runtime_input_not_found', 404)

    def _validate_connection(self, conn):
        if not isinstance(conn, sqlite3.Connection) or not conn.in_transaction:
            raise RuntimeInputError('runtime_input_unavailable', 503)
        main = [row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main']
        if len(main) != 1 or Path(main[0]).resolve() != self.db_path.resolve():
            raise RuntimeInputError('runtime_input_unavailable', 503)
        if not schema.inspect_optional_schema(conn):
            raise RuntimeInputError('runtime_input_unavailable', 503)

    def lane_guard(self, conn, session_id):
        """Same-connection port; callers gate it before touching optional DDL."""
        if not identifier(session_id):
            raise RuntimeInputError('invalid_runtime_input_scope')
        self._validate_connection(conn)
        row = conn.execute('SELECT session_id,command_id,request_id,state,runtime_generation,updated_s '
                           'FROM runtime_input_lanes WHERE session_id=?', (session_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _aad(row):
        return canonical_bytes({'schema': 'runtime_input_v1', 'request_id': row['request_id'],
            'actor': row['actor_id'], 'session_id': row['session_id'],
            'content_digest': row['content_digest'], 'binding_digest': row['binding_digest']})

    def _dto(self, conn, row, *, replayed=False):
        outcome = conn.execute('SELECT state,reason_code,completion_observed,observed_s '
            'FROM runtime_input_outcomes WHERE request_id=?', (row['request_id'],)).fetchone()
        lane = conn.execute('SELECT 1 FROM runtime_input_lanes WHERE request_id=?',
                            (row['request_id'],)).fetchone()
        result = {key: row[key] for key in ('request_id', 'command_id', 'session_id',
            'operation', 'runtime_generation', 'created_s')}
        result.update(state=outcome['state'] if outcome else 'pending',
            reason_code=outcome['reason_code'] if outcome else 'command_pending',
            writer_blocked=lane is not None, replayed=replayed)
        if outcome and outcome['completion_observed'] is not None:
            result['completion_observed'] = bool(outcome['completion_observed'])
        return result

    def _observation(self, conn, scope):
        row = conn.execute('SELECT o.*,m.received_s AS machine_received_s FROM runtime_input_observations o '
            'JOIN runtime_input_boots b ON b.machine_id=o.machine_id AND b.node_boot_id=o.node_boot_id '
            'JOIN runtime_input_machines m ON m.machine_id=o.machine_id AND m.node_boot_id=o.node_boot_id '
            'WHERE o.session_id=? AND b.retired=0', (scope.session_id,)).fetchone()
        if row is None or any(row[field] != getattr(scope, field) for field in
                ('machine_id', 'attempt_id', 'target_digest', 'account_digest', 'workspace_digest')):
            return None
        if scope.runtime_generation and row['runtime_generation'] != scope.runtime_generation:
            return None
        now = self._now()
        age = now - row['received_s']
        if now < row['machine_received_s'] or not 0 <= age <= FRESHNESS_S:
            return None
        return row

    def observation(self, scope):
        self._scope(scope)
        with self._transaction() as conn:
            row = self._observation(conn, scope)
            if row is None:
                return None
            return {**{key: row[key] for key in ('machine_id', 'session_id', 'attempt_id',
                'node_boot_id', 'sequence', 'runtime_generation', 'target_digest', 'account_digest',
                'workspace_digest', 'runtime_protocol', 'protocol_version', 'received_s')},
                'capabilities': tuple(op for op in OPERATIONS if row[op])}

    def _admit(self, conn, scope, operation, expected_generation):
        if not scope.can_control:
            raise RuntimeInputError('control_unavailable', 403)
        if (not generation(scope.runtime_generation) or expected_generation != scope.runtime_generation):
            raise RuntimeInputError('stale_runtime_generation', 409)
        if operation not in scope.capabilities:
            raise RuntimeInputError(scope.reason_code or 'unsupported_version', 409)
        observation = self._observation(conn, scope)
        if observation is None:
            raise RuntimeInputError('source_unavailable', 409)
        if not observation[operation]:
            raise RuntimeInputError('unsupported_version', 409)
        if self.lane_guard(conn, scope.session_id):
            raise RuntimeInputError('writer_busy', 409)
        self._assert_original_lane(conn, scope)
        if conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] >= GLOBAL_CAPACITY:
            raise RuntimeInputError('runtime_input_capacity', 429)
        now = self._now()
        # Any persisted future operation proves this clock went backwards.
        if conn.execute('SELECT 1 FROM runtime_input_operations WHERE created_s>? LIMIT 1', (now,)).fetchone():
            raise RuntimeInputError('runtime_input_unavailable', 503)
        window = int(now) // RATE_WINDOW_S * RATE_WINDOW_S
        old = conn.execute('SELECT used FROM runtime_input_rate_windows WHERE actor_id=? '
                           'AND window_start_s=?', (scope.actor, window)).fetchone()
        if old and old['used'] >= RATE_LIMIT:
            raise RuntimeInputError('runtime_input_rate_limited', 429)
        conn.execute('DELETE FROM runtime_input_rate_windows WHERE window_start_s<?', (window-RATE_WINDOW_S,))
        conn.execute('INSERT INTO runtime_input_rate_windows VALUES(?,?,1) '
            'ON CONFLICT(actor_id,window_start_s) DO UPDATE SET used=used+1', (scope.actor, window))

    @staticmethod
    def _assert_original_lane(conn, scope):
        """Reverse fence under the original outbox writer transaction.

        Old runtime commands whose exact proof already released their lane
        must not become owners again because delivery metadata still says
        queued. Ordinary append needs its independent original completion
        record; an acknowledgement alone never frees the native writer.
        """
        queue_version = conn.execute("SELECT value FROM supervisor_meta WHERE key='prompt_queue_schema'").fetchone()
        queue_parts = conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'prompt_queue_%' LIMIT 1").fetchone()
        if queue_version is None and queue_parts is not None:
            raise RuntimeInputError('runtime_input_unavailable', 503)
        if queue_version is not None:
            if queue_version['value'] != '1':
                raise RuntimeInputError('runtime_input_unavailable', 503)
            from hub.infrastructure.prompt_queue_schema import DDL, INDEXES
            from hub.infrastructure.runtime_input_schema import _normalise
            for name, ddl in {**DDL, **INDEXES}.items():
                stored = conn.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
                if stored is None or _normalise(stored['sql']) != _normalise(ddl):
                    raise RuntimeInputError('runtime_input_unavailable', 503)
            lane = conn.execute('SELECT barrier_code,target_digest FROM prompt_queue_sessions WHERE session_id=?',
                                (scope.session_id,)).fetchone()
            # Queue and live-runtime bindings intentionally hash different
            # source contracts. A completed queue's old digest is not a
            # runtime barrier; only unresolved ownership or an actual barrier
            # may fence this writer.
            if lane and lane['barrier_code']:
                raise RuntimeInputError('writer_busy', 409)
            if conn.execute("SELECT 1 FROM prompt_queue_items WHERE session_id=? "
                    "AND state IN ('committed','running','unknown') LIMIT 1", (scope.session_id,)).fetchone():
                raise RuntimeInputError('writer_busy', 409)
            if conn.execute("SELECT 1 FROM prompt_queue_items WHERE session_id=? "
                    "AND state IN ('pending','paused','blocked') LIMIT 1", (scope.session_id,)).fetchone():
                raise RuntimeInputError('queue_pending', 409)
        owner = conn.execute("SELECT 1 FROM supervisor_commands c "
            "LEFT JOIN runtime_input_operations r ON r.command_id=c.command_id "
            "WHERE c.session_id=? AND c.status IN ('queued','delivered','accepted','executing') "
            "AND r.command_id IS NULL LIMIT 1", (scope.session_id,)).fetchone()
        if owner:
            raise RuntimeInputError('writer_busy', 409)
        completion_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                       "AND name='native_followup_completions'").fetchone()
        if completion_table:
            # Match queue completion against its original command/attempt and
            # queue binding, never against the distinct runtime target digest.
            queue_proof = (
                " OR (c.idempotency_key LIKE 'prompt-queue:%' AND NOT EXISTS("
                "SELECT 1 FROM prompt_queue_items q WHERE q.command_id=c.command_id "
                "AND q.session_id=c.session_id AND q.machine_id=c.machine_id "
                "AND q.attempt_id IS c.attempt_id AND q.target_digest=f.target_digest "
                "AND q.state=f.execution AND q.state IN ('succeeded','failed','rejected')))"
            ) if queue_version is not None else ''
            prior = conn.execute("SELECT 1 FROM supervisor_commands c LEFT JOIN native_followup_completions f "
                "ON f.command_id=c.command_id WHERE c.session_id=? AND c.action='append_user_turn' "
                "AND (f.command_id IS NULL OR c.machine_id<>? OR c.attempt_id IS NOT ? "
                "OR f.execution NOT IN ('succeeded','failed','rejected') OR "
                "(f.execution IN ('failed','rejected') AND f.acknowledged<>1)"
                + queue_proof + ') LIMIT 1',
                (scope.session_id, scope.machine_id, scope.attempt_id)).fetchone()
        else:
            prior = conn.execute("SELECT 1 FROM supervisor_commands WHERE session_id=? "
                "AND action='append_user_turn' LIMIT 1", (scope.session_id,)).fetchone()
        if prior:
            raise RuntimeInputError('writer_busy', 409)

    @staticmethod
    def _verify_outbox(conn, scope, operation, payload, envelope):
        if (not isinstance(envelope, Mapping) or not identifier(envelope.get('command_id'))):
            raise RuntimeInputError('runtime_input_command_conflict', 409)
        row = conn.execute('SELECT * FROM supervisor_commands WHERE command_id=?',
                           (envelope['command_id'],)).fetchone()
        try:
            if row is None or not isinstance(row['wire_json'], str) or len(row['wire_json']) > 32768:
                raise ValueError()
            wire = json.loads(row['wire_json'])
            if (not isinstance(wire, dict) or wire != dict(envelope)
                    or wire.get('command_id') != row['command_id']
                    or row['action'] != OPERATIONS[operation] or wire.get('action') != OPERATIONS[operation]
                    or wire.get('payload') != payload
                    or wire.get('target') != {'machine_id': scope.machine_id,
                        'session_id': scope.session_id, 'attempt_id': scope.attempt_id}
                    or any(row[key] != getattr(scope, key) for key in
                           ('machine_id', 'session_id', 'attempt_id'))
                    or not isinstance(wire.get('signature'), str) or not wire['signature']
                    or row['status'] != 'queued'):
                raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise RuntimeInputError('runtime_input_command_conflict', 409) from None
        return row['command_id']

    def submit(self, scope, operation, client_token, text, expected_generation, enqueue):
        self._scope(scope, readable=False)
        self._require_key()
        if not isinstance(operation, str) or operation not in OPERATIONS or not callable(enqueue):
            raise RuntimeInputError('invalid_runtime_input_operation')
        payload = {'request_id': 'ri_' + secrets.token_hex(16),
                   'expected_runtime_generation': expected_generation}
        if operation == 'steer':
            payload['text'] = text
            validate_steering_payload(payload)
        else:
            if text is not None:
                raise RuntimeInputError('invalid_payload')
            validate_interrupt_payload(payload)
        token = token_digest(client_token)
        binding = canonical_digest({'actor': scope.actor, 'session': scope.session_id,
            'operation': operation, 'text': text, 'runtime_generation': expected_generation})
        with self._transaction(write=True) as conn:
            old = conn.execute('SELECT * FROM runtime_input_operations WHERE token_digest=?', (token,)).fetchone()
            if old:
                if old['binding_digest'] != binding:
                    raise RuntimeInputError('idempotency_conflict', 409)
                self._scope(scope)
                return self._dto(conn, old, replayed=True)
            self._scope(scope)
            self._admit(conn, scope, operation, expected_generation)
            now = self._now()
            row = {'request_id': payload['request_id'], 'actor_id': scope.actor,
                'session_id': scope.session_id, 'content_digest': canonical_digest(text),
                'binding_digest': binding}
            cipher = self._box.encrypt(text.encode('utf-8'), self._aad(row)) if operation == 'steer' else None
            # Copy protects the frozen request from callback mutation.
            # The callback may use nested savepoints, but may not terminate the
            # original transaction. Reject COMMIT/ROLLBACK before SQLite acts.
            def transaction_authorizer(action, first, _second, _database, _trigger):
                if action == sqlite3.SQLITE_TRANSACTION and first in {'COMMIT', 'ROLLBACK', 'BEGIN'}:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            conn.set_authorizer(transaction_authorizer)
            try:
                envelope = enqueue(conn, scope, operation, dict(payload), payload['request_id'])
            finally:
                conn.set_authorizer(None)
            command_id = self._verify_outbox(conn, scope, operation, payload, envelope)
            if not conn.in_transaction:
                raise RuntimeInputError('runtime_input_unavailable', 503)
            conn.execute('INSERT INTO runtime_input_operations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (row['request_id'], command_id, token, scope.actor, scope.session_id, scope.machine_id,
                 scope.attempt_id, operation, scope.target_digest, scope.account_digest, scope.workspace_digest,
                 row['content_digest'], binding, cipher, expected_generation, now))
            conn.execute('INSERT INTO runtime_input_lanes VALUES(?,?,?,?,?,?)',
                (scope.session_id, command_id, row['request_id'], 'pending', expected_generation, now))
            saved = conn.execute('SELECT * FROM runtime_input_operations WHERE request_id=?',
                                 (row['request_id'],)).fetchone()
            return self._dto(conn, saved)

    def lookup(self, scope, client_token):
        self._scope(scope)
        token = token_digest(client_token)
        with self._transaction() as conn:
            row = conn.execute(f'SELECT {_PUBLIC_COLUMNS} FROM runtime_input_operations WHERE token_digest=? '
                'AND actor_id=? AND session_id=?', (token, scope.actor, scope.session_id)).fetchone()
            return self._dto(conn, row, replayed=True) if row else None

    def queue_fallback(self, scope, request_id, client_token, queue, admission):
        from hub.infrastructure.runtime_input_fallback import submit
        return submit(self, scope, request_id, client_token, queue, admission)

    def lookup_queue_fallback(self, scope, request_id, client_token):
        from hub.infrastructure.runtime_input_fallback import lookup
        return lookup(self, scope, request_id, client_token)

    def lane_status(self, scope):
        """Read an existing session fence without body, key or writable init.

        A prior generation's unresolved operation still owns this session;
        comparing the caller's newer digest/generation would hide that fence.
        Source authorization belongs to the service before this read.
        """
        self._scope(scope)
        with self._transaction() as conn:
            row = conn.execute('SELECT session_id,command_id,request_id,state,'
                'runtime_generation,updated_s FROM runtime_input_lanes WHERE session_id=?',
                (scope.session_id,)).fetchone()
            return dict(row) if row else None

    def command_binding(self, machine_id, command_id):
        if not identifier(machine_id) or not identifier(command_id):
            raise RuntimeInputError('invalid_runtime_input_operation')
        with self._transaction() as conn:
            row = conn.execute('SELECT o.request_id,o.command_id,o.actor_id,o.session_id,o.machine_id,'
                'o.attempt_id,o.operation,o.target_digest,o.account_digest,o.workspace_digest,'
                'o.runtime_generation,o.created_s,o.content_digest,c.status,c.expires_s,c.issued_s,c.dispatched_s,'
                'c.receipt_status,c.receipt_reason,c.action,c.wire_json FROM runtime_input_operations o '
                'JOIN supervisor_commands c ON c.command_id=o.command_id '
                'AND c.machine_id=o.machine_id AND c.session_id=o.session_id AND c.attempt_id=o.attempt_id '
                'WHERE o.machine_id=? AND o.command_id=?', (machine_id, command_id)).fetchone()
            if row is None or row['action'] != OPERATIONS[row['operation']]:
                return None
            try:
                if not isinstance(row['wire_json'], str) or len(row['wire_json']) > 32768:
                    raise ValueError()
                wire = json.loads(row['wire_json'])
                payload = wire['payload']
                validator = validate_steering_payload if row['operation'] == 'steer' else validate_interrupt_payload
                validator(payload)
                if (wire.get('command_id') != command_id or wire.get('action') != row['action']
                        or wire.get('target') != {key: row[key] for key in
                            ('machine_id', 'session_id', 'attempt_id')}
                        or payload['request_id'] != row['request_id']
                        or payload['expected_runtime_generation'] != row['runtime_generation']
                        or canonical_digest(payload.get('text')) != row['content_digest']
                        or not isinstance(wire.get('signature'), str) or not wire['signature']
                        or any(type(row[key]) not in (int, float)
                               or not math.isfinite(row[key]) or row[key] < 0
                               for key in ('issued_s', 'expires_s', 'dispatched_s'))):
                    raise ValueError()
            except (ValueError, TypeError, KeyError, RecursionError):
                raise RuntimeInputError('runtime_input_command_conflict', 409) from None
            return {key: row[key] for key in row.keys() if key not in {'wire_json', 'content_digest'}}

    @staticmethod
    def _operation(conn, machine_id, command_id, request_id):
        row = conn.execute('SELECT * FROM runtime_input_operations WHERE machine_id=? '
                           'AND command_id=? AND request_id=?',
                           (machine_id, command_id, request_id)).fetchone()
        if row is None:
            raise RuntimeInputError('runtime_input_not_found', 404)
        return row

    def record_outcome(self, machine_id, command_id, outcome):
        if not isinstance(outcome, (SteeringOutcome, InterruptOutcome)):
            raise RuntimeInputError('invalid_runtime_input_outcome')
        outcome.__post_init__()
        with self._transaction(write=True) as conn:
            row = self._operation(conn, machine_id, command_id, outcome.request_id)
            if (row['operation'] == 'interrupt') != isinstance(outcome, InterruptOutcome):
                raise RuntimeInputError('invalid_runtime_input_outcome')
            completion = int(outcome.completion_observed) if isinstance(outcome, InterruptOutcome) else None
            old = conn.execute('SELECT * FROM runtime_input_outcomes WHERE request_id=?', (outcome.request_id,)).fetchone()
            if old:
                if (old['state'], old['reason_code'], old['completion_observed']) != (outcome.state, outcome.reason_code, completion):
                    raise RuntimeInputError('runtime_input_receipt_conflict', 409)
                return self._dto(conn, row, replayed=True)
            now = self._now()
            if now < row['created_s']:
                raise RuntimeInputError('runtime_input_unavailable', 503)
            conn.execute('INSERT INTO runtime_input_outcomes VALUES(?,?,?,?,?,?)',
                (outcome.request_id, command_id, outcome.state, outcome.reason_code, completion, now))
            conn.execute('UPDATE runtime_input_lanes SET state=?,updated_s=? WHERE request_id=?',
                         (outcome.state, now, outcome.request_id))
            # Completion evidence may race the immutable receipt. Re-evaluate
            # only after accepted/unknown is durable; rejected remains blocked.
            if outcome.state in {'accepted', 'unknown'}:
                proof = conn.execute("SELECT evidence_id FROM runtime_input_evidence "
                    "WHERE request_id=? AND evidence_kind='completion' "
                    "AND releases_writer=1 LIMIT 1", (outcome.request_id,)).fetchone()
                if proof:
                    conn.execute('DELETE FROM runtime_input_lanes WHERE request_id=? AND command_id=? '
                                 'AND runtime_generation=?',
                                 (outcome.request_id, command_id, row['runtime_generation']))
            return self._dto(conn, row)

    def append_evidence(self, machine_id, evidence):
        if type(evidence) is not RuntimeCompletionEvidence:
            raise RuntimeInputError('invalid_runtime_input_evidence')
        evidence.__post_init__()
        with self._transaction(write=True) as conn:
            row = self._operation(conn, machine_id, evidence.command_id, evidence.request_id)
            if any(row[key] != getattr(evidence, key) for key in
                   ('machine_id', 'session_id', 'runtime_generation', 'target_digest')):
                raise RuntimeInputError('runtime_input_evidence_conflict', 409)
            now = self._now()
            if now < row['created_s']:
                raise RuntimeInputError('runtime_input_unavailable', 503)
            outcome = conn.execute('SELECT state FROM runtime_input_outcomes WHERE request_id=?',
                                   (evidence.request_id,)).fetchone()
            # A rejected native receipt is deliberately conservative: the
            # first version has no independent "definitely never wrote"
            # proof, so even otherwise complete-looking evidence cannot clear
            # its lane. Unknown may clear only with the separate exact proof.
            # Preserve proof quality even when the first receipt has not
            # arrived; record_outcome performs the second, state-aware gate.
            releases = evidence.releases_writer
            inserted = conn.execute('INSERT OR IGNORE INTO runtime_input_evidence('
                'request_id,evidence_kind,evidence_digest,releases_writer,observed_s) VALUES(?,?,?,?,?)',
                (evidence.request_id, 'completion', canonical_digest(asdict(evidence)),
                 int(releases), now)).rowcount
            if releases and outcome is not None and outcome['state'] in {'accepted', 'unknown'}:
                conn.execute('DELETE FROM runtime_input_lanes WHERE request_id=? AND command_id=? '
                    'AND runtime_generation=?', (evidence.request_id, evidence.command_id, evidence.runtime_generation))
            return bool(inserted)

    def record_transport_unknown(self, machine_id, command_id, request_id):
        with self._transaction(write=True) as conn:
            row = self._operation(conn, machine_id, command_id, request_id)
            now = self._now()
            if now < row['created_s']:
                raise RuntimeInputError('runtime_input_unavailable', 503)
            for kind in ('completion_unknown', 'writer_blocked'):
                conn.execute('INSERT OR IGNORE INTO runtime_input_evidence('
                    'request_id,evidence_kind,evidence_digest,releases_writer,observed_s) VALUES(?,?,?,0,?)',
                    (request_id, kind, canonical_digest({'request': request_id, 'kind': kind}), now))
            conn.execute("UPDATE runtime_input_lanes SET state='unknown',updated_s=? WHERE request_id=?", (now, request_id))
            return self._dto(conn, row)

    def observe(self, machine_id, observations):
        if (not identifier(machine_id) or type(observations) is not tuple
                or len(observations) > MAX_OBSERVATIONS
                or any(type(value) is not RuntimeObservation for value in observations)):
            raise RuntimeInputError('invalid_runtime_input_observation')
        for value in observations:
            value.__post_init__()
        if (any(value.machine_id != machine_id for value in observations)
                or len({value.session_id for value in observations}) != len(observations)
                or len({value.node_boot_id for value in observations}) > 1):
            raise RuntimeInputError('invalid_runtime_input_observation')
        if not observations:
            return 0
        with self._transaction(write=True) as conn:
            now, boot = self._now(), observations[0].node_boot_id
            machine = conn.execute('SELECT * FROM runtime_input_machines WHERE machine_id=?', (machine_id,)).fetchone()
            if machine and now < machine['received_s']:
                raise RuntimeInputError('runtime_input_unavailable', 503)
            known = conn.execute('SELECT retired FROM runtime_input_boots WHERE machine_id=? '
                                 'AND node_boot_id=?', (machine_id, boot)).fetchone()
            if known and known['retired']:
                raise RuntimeInputError('runtime_input_retired_boot', 409)
            if known is None:
                conn.execute('UPDATE runtime_input_boots SET retired=1 WHERE machine_id=?', (machine_id,))
                conn.execute('INSERT INTO runtime_input_boots VALUES(?,?,0)', (machine_id, boot))
            conn.execute('INSERT INTO runtime_input_machines VALUES(?,?,?) ON CONFLICT(machine_id) '
                'DO UPDATE SET node_boot_id=excluded.node_boot_id,received_s=excluded.received_s', (machine_id, boot, now))
            changed = 0
            for value in observations:
                old = conn.execute('SELECT * FROM runtime_input_observations WHERE session_id=?', (value.session_id,)).fetchone()
                fingerprint = canonical_digest(asdict(value))
                if old and old['machine_id'] != machine_id:
                    raise RuntimeInputError('runtime_input_target_changed', 409)
                if old and old['node_boot_id'] == boot and value.sequence <= old['sequence']:
                    if value.sequence == old['sequence'] and fingerprint == old['observation_digest']:
                        continue  # Idempotent retry never refreshes received_s.
                    raise RuntimeInputError('runtime_input_observation_conflict', 409)
                values = (value.session_id, machine_id, value.attempt_id, boot, value.sequence,
                    value.runtime_generation, value.target_digest, value.account_digest, value.workspace_digest,
                    int('steer' in value.capabilities), int('interrupt' in value.capabilities),
                    value.runtime_protocol, value.protocol_version, fingerprint, now)
                conn.execute('INSERT INTO runtime_input_observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) '
                    'ON CONFLICT(session_id) DO UPDATE SET machine_id=excluded.machine_id,attempt_id=excluded.attempt_id,'
                    'node_boot_id=excluded.node_boot_id,sequence=excluded.sequence,runtime_generation=excluded.runtime_generation,'
                    'target_digest=excluded.target_digest,account_digest=excluded.account_digest,workspace_digest=excluded.workspace_digest,'
                    'steer=excluded.steer,interrupt=excluded.interrupt,runtime_protocol=excluded.runtime_protocol,'
                    'protocol_version=excluded.protocol_version,observation_digest=excluded.observation_digest,received_s=excluded.received_s', values)
                changed += 1
            return changed

    def maintain(self, *, limit=100):
        self._require_key()
        if type(limit) is not int or not 1 <= limit <= 100:
            raise RuntimeInputError('invalid_runtime_input_operation')
        with self._transaction(write=True) as conn:
            rows = conn.execute("SELECT o.request_id FROM runtime_input_operations o "
                "JOIN runtime_input_outcomes r ON r.request_id=o.request_id "
                "WHERE o.body_cipher IS NOT NULL AND o.created_s<=? AND r.state IN ('accepted','rejected') "
                "AND NOT EXISTS(SELECT 1 FROM runtime_input_lanes l WHERE l.request_id=o.request_id) "
                "AND EXISTS(SELECT 1 FROM runtime_input_evidence e WHERE e.request_id=o.request_id "
                "AND e.evidence_kind='completion' AND e.releases_writer=1) "
                "ORDER BY o.created_s,o.request_id LIMIT ?", (self._now()-BODY_RETENTION_S, limit)).fetchall()
            for row in rows:
                conn.execute('UPDATE runtime_input_operations SET body_cipher=NULL WHERE request_id=?', (row['request_id'],))
            return len(rows)
