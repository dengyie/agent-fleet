"""Read-only receipt proofs from the original independently owned stores.

No maintenance reader, snapshot projection, decryption or command dispatch is
called here. A receipt proves a committed submission, never execution success.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import hmac
from pathlib import Path
import re
import sqlite3

from hub.domain.workbench import WorkbenchError

_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_COMMAND_STATES = frozenset({'queued', 'pending', 'delivered', 'accepted', 'executing',
    'succeeded', 'already_finished', 'failed', 'rejected', 'expired'})
_RUN_STATES = frozenset({'queued', 'running', 'waiting_node', 'waiting_task', 'waiting_approval',
    'paused', 'cancelling', 'succeeded', 'failed', 'unknown', 'cancelled'})
_QUEUE_STATES = frozenset({'pending', 'paused', 'blocked', 'committed', 'running', 'unknown',
    'succeeded', 'failed', 'rejected', 'cancelled', 'expired'})
PLATFORM_TOKEN_BUDGET = 256
_MUTATION_ERRORS = {'queue_changed': 409, 'queue_rate_limited': 429,
    'invalid_queue_action': 409, 'queue_item_not_found': 404,
    'queue_already_committed': 409, 'queue_target_changed': 409}


@dataclass(frozen=True)
class ReceiptProof:
    algorithm: str
    digest: str
    execution_state: str | None
    accepted: bool = True
    http_status: int | None = None
    error_code: str | None = None
    proof_scope: str | None = None
    machine_id: str | None = None
    attempt_id: str | None = None
    target_digest: str | None = None


def unavailable():
    return WorkbenchError('receipt_unavailable', 503)


def not_found():
    return WorkbenchError('receipt_not_found', 404)


@contextmanager
def read(path):
    connection = None
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise unavailable()
        connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True,
                                     isolation_level=None, timeout=1)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN')
        yield connection
    except WorkbenchError:
        raise
    except (OSError, ValueError, sqlite3.Error):
        raise unavailable() from None
    finally:
        if connection is not None:
            if connection.in_transaction:
                connection.rollback()
            connection.close()


def _digest(value):
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise unavailable()
    return value


def platform_authority(connection, actor, session_id):
    row = connection.execute('SELECT owner_id FROM conversations WHERE conversation_id=? AND owner_id=?',
                             (session_id, actor)).fetchone()
    if row is None:
        raise not_found()


def platform_receipt(connection, actor, session_id, token_digest):
    platform_authority(connection, actor, session_id)
    # The source currently retains the raw token, with no digest index. Seek a
    # finite newest metadata window using its immutable turn order. A miss in a
    # saturated window is unavailable, not false evidence of non-submission.
    rows = connection.execute('SELECT message_id,length(client_token) AS token_size,'
        'CASE WHEN length(client_token)<=256 THEN client_token ELSE NULL END AS client_token,role FROM messages '
        'INDEXED BY idx_message_turn_order WHERE conversation_id=? AND owner_id=? '
        'ORDER BY turn_sequence DESC LIMIT ?', (session_id, actor, PLATFORM_TOKEN_BUDGET)).fetchall()
    matches = []
    for row in rows:
        token = row['client_token']
        if row['token_size'] is not None and not 1 <= row['token_size'] <= 256:
            raise unavailable()
        if token is None:
            continue
        if not isinstance(token, str) or not 1 <= len(token) <= 256:
            raise unavailable()
        if hmac.compare_digest(hashlib.sha256(token.encode('utf-8')).hexdigest(), token_digest):
            if row['role'] != 'user':
                raise unavailable()
            matches.append(row['message_id'])
    if len(matches) > 1:
        raise unavailable()
    if not matches:
        raise unavailable() if len(rows) == PLATFORM_TOKEN_BUDGET else not_found()
    # Load only the exact matching owner's user text, never prior history,
    # assistant results, event payloads, credentials or model configuration.
    row = connection.execute('SELECT CASE WHEN length(m.content)<=32768 THEN m.content ELSE NULL END AS content,'
        'm.content_ref,r.run_id,r.owner_id AS run_owner,'
        'r.conversation_id AS run_session,r.trigger_message_id,r.state,'
        "json_type(r.config_snapshot,'$.memory_context') AS memory_context,"
        "json_type(r.config_snapshot,'$.tool_policy') AS tool_policy "
        'FROM messages m LEFT JOIN runs r INDEXED BY idx_runs_owner_trigger '
        'ON r.owner_id=m.owner_id AND r.trigger_message_id=m.message_id '
        'WHERE m.message_id=? AND m.owner_id=? AND m.conversation_id=? LIMIT 2',
        (matches[0], actor, session_id)).fetchall()
    if len(row) != 1:
        raise unavailable()
    row = row[0]
    if (row['run_id'] is None or row['run_owner'] != actor or row['run_session'] != session_id
            or row['trigger_message_id'] != matches[0] or row['content_ref'] != 'inline'
            or row['state'] not in _RUN_STATES or not isinstance(row['content'], str)
            or not 1 <= len(row['content'].encode('utf-8')) <= 32768):
        raise unavailable()
    if row['memory_context'] is not None or row['tool_policy'] is not None:
        raise WorkbenchError('receipt_unsupported', 409)
    # This proof deliberately covers only the source's text-and-token protocol.
    # Request overrides are not retained by the legacy writer; clients must
    # keep any richer original operation explicitly unsupported.
    return ReceiptProof('sha256-utf8-text-v1', hashlib.sha256(row['content'].encode('utf-8')).hexdigest(),
                        row['state'], proof_scope='text_and_token_v1')


def native_message_receipt(connection, actor, session_id, token_digest):
    row = connection.execute('SELECT o.token_digest,o.operator_id,o.session_id,o.operation,o.content_digest,'
        'o.command_id,c.action,c.session_id AS command_session,c.machine_id,c.attempt_id,'
        'c.idempotency_key,c.status FROM session_message_operations o '
        'LEFT JOIN supervisor_commands c ON c.command_id=o.command_id '
        'WHERE o.token_digest=? AND o.operator_id=? AND o.session_id=?',
        (token_digest, actor, session_id)).fetchone()
    if row is None:
        raise not_found()
    if (row['command_id'] is None or row['action'] != 'append_user_turn'
            or row['operation'] != 'append_user_turn' or row['command_session'] != session_id
            or row['idempotency_key'] != 'session-message:' + token_digest
            or row['status'] not in _COMMAND_STATES):
        raise unavailable()
    return ReceiptProof('sha256-ascii-json-text-v1', _digest(row['content_digest']), row['status'],
                        machine_id=row['machine_id'], attempt_id=row['attempt_id'])


def queue_submission_receipt(connection, actor, session_id, token_digest):
    row = connection.execute('SELECT q.item_id,q.session_id,q.operator_id,q.machine_id,q.attempt_id,'
        'q.target_digest,q.initial_content_digest,q.state,q.command_id,c.action,'
        'c.session_id AS command_session,c.machine_id AS command_machine,c.attempt_id AS command_attempt,'
        'c.idempotency_key,c.status AS command_status FROM prompt_queue_items q '
        'LEFT JOIN supervisor_commands c ON c.command_id=q.command_id '
        'WHERE q.submission_token_digest=? AND q.operator_id=? AND q.session_id=?',
        (token_digest, actor, session_id)).fetchone()
    if row is None:
        raise not_found()
    if row['state'] not in _QUEUE_STATES:
        raise unavailable()
    if row['command_id'] is not None and (row['action'] != 'append_user_turn'
            or row['command_session'] != session_id or row['command_machine'] != row['machine_id']
            or row['command_attempt'] != row['attempt_id'] or row['command_status'] not in _COMMAND_STATES
            or row['idempotency_key'] != 'prompt-queue:' + row['item_id']):
        raise unavailable()
    if row['state'] in {'committed', 'running', 'unknown', 'succeeded', 'failed', 'rejected'} and row['command_id'] is None:
        raise unavailable()
    return ReceiptProof('sha256-utf8-text-v1', _digest(row['initial_content_digest']), row['state'],
        machine_id=row['machine_id'], attempt_id=row['attempt_id'], target_digest=_digest(row['target_digest']))


def queue_mutation_receipt(connection, actor, session_id, token_digest):
    # The writer binds this digest to actor, session, request id, revision and
    # exact action in the same transaction as its accepted/rejected outcome.
    # The client reconstructs those original facts independently; this reader
    # must never accept a caller-supplied expected digest or replay the action.
    row = connection.execute('SELECT request_digest,outcome,http_status,error_code '
        'FROM prompt_queue_mutations WHERE token_digest=? AND operator_id=? AND session_id=?',
        (token_digest, actor, session_id)).fetchone()
    if row is None:
        raise not_found()
    if type(row['http_status']) is not int:
        raise unavailable()
    accepted = row['outcome'] == 'accepted'
    if accepted:
        if row['http_status'] != 200 or row['error_code'] != '':
            raise unavailable()
    elif (row['outcome'] != 'rejected' or not isinstance(row['error_code'], str)
            or _MUTATION_ERRORS.get(row['error_code']) != row['http_status']):
        raise unavailable()
    return ReceiptProof('sha256-utf8-json-queue-mutation-v1', _digest(row['request_digest']), None,
        accepted=accepted, http_status=None if accepted else row['http_status'],
        error_code=None if accepted else row['error_code'])
