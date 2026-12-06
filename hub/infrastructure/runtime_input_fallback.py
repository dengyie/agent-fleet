"""One explicit rejected-steer handoff, inside the original command writer.

The reserved queue primary key is an injective mapping of the original ri ID;
the original queue token UNIQUE prevents aliases across requests. Audit lives
in the existing queue events, but recovery never scans event/audit histories.
Neither original schema version nor existing command/message JSON is changed.
"""
from __future__ import annotations

import hmac
import sqlite3

from cryptography.exceptions import InvalidTag

from fleet_core.prompt_queue import QueueError, parse_submission, token_digest
from fleet_core.runtime_input import RuntimeInputError
from hub.domain.prompt_queue import QueueScope
from hub.domain.runtime_input import BODY_RETENTION_S, canonical_digest, validate_request_id, validate_token
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository, _QUEUE_WRITER


_OPERATION_COLUMNS = ('request_id,command_id,session_id,operation,runtime_generation,created_s,'
    'actor_id,machine_id,attempt_id,target_digest,account_digest,workspace_digest,'
    'content_digest,binding_digest')
_ITEM_COLUMNS = ('item_id,operator_id,session_id,machine_id,attempt_id,submission_token_digest,'
                 'state,command_id')


def _original(conn, scope, request_id):
    row = conn.execute('SELECT '+_OPERATION_COLUMNS+' FROM runtime_input_operations '
        'WHERE request_id=? AND actor_id=? AND session_id=?',
        (request_id, scope.actor, scope.session_id)).fetchone()
    if row is None:
        raise RuntimeInputError('runtime_input_not_found', 404)
    return row


def _item_id(request_id):
    return 'pqi_ri_'+request_id[3:]


def _associated(conn, original, token, *, lookup=False):
    item = conn.execute('SELECT '+_ITEM_COLUMNS+' FROM prompt_queue_items WHERE item_id=?',
                        (_item_id(original['request_id']),)).fetchone()
    if item is not None and (any(item[left] != original[right] for left, right in (
            ('operator_id', 'actor_id'), ('session_id', 'session_id'),
            ('machine_id', 'machine_id'), ('attempt_id', 'attempt_id')))
            or not hmac.compare_digest(item['submission_token_digest'], token_digest(token))):
        raise RuntimeInputError('runtime_input_not_found' if lookup else 'idempotency_conflict',
                                404 if lookup else 409)
    return item


def _response(repository, conn, original, item, *, replayed):
    lane = conn.execute('SELECT revision FROM prompt_queue_sessions WHERE session_id=?',
                        (original['session_id'],)).fetchone()
    if lane is None:
        raise RuntimeInputError('runtime_input_unavailable', 503)
    return {'receipt': repository._dto(conn, original, replayed=replayed),
        'queue': {'item_id': item['item_id'], 'state': item['state'],
                  'command_id': item['command_id'], 'revision': str(lane['revision'])},
        'replayed': replayed}


def lookup(repository, scope, request_id, client_token):
    repository._scope(scope)
    validate_request_id(request_id)
    validate_token(client_token)
    # A constructor has no I/O and requires no body key. Recovery survives
    # queue/native body expiry and never calls a queue service or writable read.
    queue = PromptQueueRepository(repository.db_path, key=None)
    with repository._transaction() as conn:
        original = _original(conn, scope, request_id)
        queue._validate_transaction(conn)
        item = _associated(conn, original, client_token, lookup=True)
        if item is None:
            raise RuntimeInputError('runtime_input_not_found', 404)
        return _response(repository, conn, original, item, replayed=True)


def _text(repository, conn, original):
    repository._require_key()
    age = repository._now() - original['created_s']
    if age < 0:
        raise RuntimeInputError('runtime_input_unavailable', 503)
    if age >= BODY_RETENTION_S:
        raise RuntimeInputError('runtime_input_body_unavailable', 503)
    body = conn.execute('SELECT body_cipher FROM runtime_input_operations WHERE request_id=?',
                        (original['request_id'],)).fetchone()
    try:
        if body is None or body['body_cipher'] is None:
            raise ValueError()
        text = repository._box.decrypt(body['body_cipher'], repository._aad(original)).decode('utf-8')
        binding = canonical_digest({'actor': original['actor_id'], 'session': original['session_id'],
            'operation': 'steer', 'text': text, 'runtime_generation': original['runtime_generation']})
        if (not hmac.compare_digest(canonical_digest(text), original['content_digest'])
                or not hmac.compare_digest(binding, original['binding_digest'])):
            raise ValueError()
        return text
    except (InvalidTag, ValueError, TypeError, UnicodeError):
        raise RuntimeInputError('runtime_input_body_unavailable', 503) from None


def submit(repository, scope, request_id, client_token, queue, admission):
    repository._scope(scope)
    validate_request_id(request_id)
    validate_token(client_token)
    if not isinstance(queue, PromptQueueRepository) or not callable(admission):
        raise QueueError('queue_unavailable', 503)
    with repository._transaction(write=True) as conn:
        original = _original(conn, scope, request_id)
        queue._validate_transaction(conn, writer=_QUEUE_WRITER, write=True)
        associated = _associated(conn, original, client_token)
        if associated is not None:
            return _response(repository, conn, original, associated, replayed=True)
        outcome = conn.execute('SELECT state FROM runtime_input_outcomes WHERE request_id=?',
                               (request_id,)).fetchone()
        if original['operation'] != 'steer' or outcome is None or outcome['state'] != 'rejected':
            raise RuntimeInputError('queue_fallback_unavailable', 409)
        lane = conn.execute('SELECT * FROM runtime_input_lanes WHERE session_id=?',
                            (scope.session_id,)).fetchone()
        if lane is None or lane['state'] != 'rejected' or any(lane[key] != original[key]
                for key in ('session_id', 'command_id', 'request_id', 'runtime_generation')):
            raise RuntimeInputError('writer_busy', 409)

        def protect(action, first, _second, _database, _trigger):
            if action == sqlite3.SQLITE_TRANSACTION and first in {'COMMIT', 'ROLLBACK', 'BEGIN'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        # Source adapters and the protected queue port may use savepoints, but
        # cannot accidentally commit a half-created item/association/release.
        conn.set_authorizer(protect)
        try:
            current, queue_scope = admission(conn)
            repository._scope(current)
            if (not current.can_control or current.actor != original['actor_id']
                    or any(getattr(current, key) != original[key] for key in
                           ('session_id', 'machine_id', 'attempt_id', 'target_digest',
                            'account_digest', 'workspace_digest'))):
                raise RuntimeInputError('authorization_revoked', 403)
            if (type(queue_scope) is not QueueScope or queue_scope.actor != original['actor_id']
                    or any(getattr(queue_scope, key) != original[key]
                           for key in ('session_id', 'machine_id', 'attempt_id'))):
                raise QueueError('queue_target_changed', 409)
            # Queue and runtime target digests intentionally bind different
            # contracts. The queue owner validates its own current identity.
            queue._readable(queue_scope)
            queue._enqueueable(queue_scope)
            value = parse_submission({'client_token': client_token, 'text': _text(repository, conn, original)})
            permit = queue._issue_rejected_runtime_fallback_permit(conn,
                request_id=request_id, session_id=original['session_id'], _writer=_QUEUE_WRITER)
            result = queue._submit_in_transaction(conn, queue_scope, value,
                _writer=_QUEUE_WRITER, item_id=_item_id(request_id), _fallback_permit=permit)
            if result['replayed']:
                raise RuntimeInputError('idempotency_conflict', 409)
            item = conn.execute('SELECT '+_ITEM_COLUMNS+' FROM prompt_queue_items WHERE item_id=?',
                                (_item_id(request_id),)).fetchone()
            queue._event(conn, queue_scope, item, 'runtime_input_fallback', request_id)
            released = conn.execute("DELETE FROM runtime_input_lanes WHERE session_id=? AND request_id=? "
                "AND command_id=? AND runtime_generation=? AND state='rejected'",
                (original['session_id'], request_id, original['command_id'],
                 original['runtime_generation'])).rowcount
            if released != 1:
                raise RuntimeInputError('writer_busy', 409)
            return _response(repository, conn, original, item, replayed=False)
        finally:
            conn.set_authorizer(None)
