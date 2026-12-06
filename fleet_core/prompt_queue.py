"""Bounded public prompt queue contract; no storage or runtime authority."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata
from types import MappingProxyType

from fleet_core.control import validated_control_payload

SCHEMA_VERSION = 1
SESSION_CAPACITY = 50
ACTOR_CAPACITY = 500
GLOBAL_CAPACITY = 10000
RATE_LIMIT = 60
RATE_WINDOW_S = 60
ITEM_TTL_S = 86400
BODY_RETENTION_S = 7 * 86400
FRESHNESS_S = 120
MAX_BATCH_SESSIONS = 32
MUTABLE_STATES = frozenset({'pending', 'paused', 'blocked'})
ACTIVE_STATES = frozenset({'committed', 'running', 'unknown'})
TERMINAL_STATES = frozenset({'succeeded', 'failed', 'rejected', 'cancelled', 'expired'})


class QueueError(ValueError):
    """A bounded error safe to expose without reflecting user plaintext."""
    def __init__(self, code: str, status: int = 400, *, retry_after: int | None = None,
                 receipt: dict | None = None):
        self.code, self.status = code, status
        self.retry_after, self.receipt = retry_after, receipt
        super().__init__(code)


@dataclass(frozen=True)
class QueueSubmission:
    client_token: str
    text: str


@dataclass(frozen=True)
class QueueMutation:
    request_id: str
    expected_revision: str
    action: Mapping[str, object]


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def validate_token(value: object, *, code: str = 'invalid_queue_action') -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or value != value.strip()
            or any(unicodedata.category(c) in {'Cc', 'Cs'} for c in value)):
        raise QueueError(code, 400)
    return value


def validate_text(value: object) -> str:
    try:
        text = validated_control_payload('append_user_turn', {'text': value})['text']
        if len(text.encode('utf-8')) > 8000:
            raise ValueError('invalid_payload')
        return text
    except (ValueError, TypeError, UnicodeError):
        raise QueueError('invalid_message', 400) from None


def parse_submission(raw: Mapping[str, object]) -> QueueSubmission:
    if not isinstance(raw, Mapping) or set(raw) != {'client_token', 'text'}:
        raise QueueError('invalid_queue_action', 400)
    return QueueSubmission(validate_token(raw['client_token']), validate_text(raw['text']))


def parse_mutation(raw: Mapping[str, object]) -> QueueMutation:
    if not isinstance(raw, Mapping) or set(raw) != {'request_id', 'expected_revision', 'action'}:
        raise QueueError('invalid_queue_action', 400)
    token = validate_token(raw['request_id'])
    revision = raw['expected_revision']
    if (not isinstance(revision, str) or len(revision) > 19
            or not re.fullmatch('[1-9][0-9]*', revision)
            or int(revision) > 9223372036854775807):
        raise QueueError('invalid_queue_action', 400)
    action = raw['action']
    fields = {'edit': {'type', 'item_id', 'text'}, 'cancel': {'type', 'item_id'},
              'pause': {'type', 'item_id'}, 'resume': {'type', 'item_id'},
              'move': {'type', 'item_id', 'before_id'},
              'acknowledge_failure': {'type', 'command_id'}}
    if (not isinstance(action, Mapping) or not isinstance(action.get('type'), str)
            or action['type'] not in fields or set(action) != fields[action['type']]):
        raise QueueError('invalid_queue_action', 400)
    clean = dict(action)
    for name in ('item_id', 'command_id', 'before_id'):
        if name in clean and not (name == 'before_id' and clean[name] is None):
            validate_token(clean[name])
    if clean['type'] == 'edit':
        clean['text'] = validate_text(clean['text'])
    return QueueMutation(token, revision, MappingProxyType(clean))


def content_digest(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def submission_digest(actor: str, session_id: str, text: str) -> str:
    return _digest({'actor': actor, 'session_id': session_id, 'initial_text': text})


def mutation_digest(actor: str, session_id: str, mutation: QueueMutation) -> str:
    return _digest({'actor': actor, 'session_id': session_id,
                    'request_id': mutation.request_id,
                    'expected_revision': mutation.expected_revision, 'action': dict(mutation.action)})
