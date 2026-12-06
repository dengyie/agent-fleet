"""Bounded inbox projection contracts, with no source-state mutation authority.

Observers must verify their own monotonic source evidence and authorization.
These DTOs distinguish one occurrence from its current authority revision;
neither a read marker nor an incomplete observation can resolve an occurrence.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Literal, Protocol

from hub.domain.workbench import WorkbenchError, WorkbenchTokenCodec

MAX_SOURCE_CANDIDATES = 32
MAX_INBOX_SEQUENCE = (1 << 63) - 1
SOURCE_KINDS = frozenset({'platform', 'native', 'queue', 'workflow'})
SOURCE_STATUSES = frozenset({'ok', 'partial', 'unavailable'})
SUMMARIES = {
    'native_pending_question': '原生会话有待处理的问题',
    'native_failed': '原生会话执行失败',
    'native_unknown': '原生会话结果待核实',
    'platform_failed': '平台执行失败',
    'platform_unknown': '平台执行结果待核实',
    'platform_waiting_approval': '平台执行正在等待批准',
    'queue_unknown': '排队消息的执行结果待核实',
    'workflow_failed': '协作步骤执行失败',
    'workflow_unknown': '协作步骤结果待核实',
    'workflow_waiting_acceptance': '协作交付正在等待验收',
}
NOTICE_CLASSES = frozenset(SUMMARIES)
WARNING_CODES = frozenset({'source_partial', 'source_unavailable', 'scan_incomplete',
    'evidence_unavailable', 'source_changed', 'authorization_unavailable'})
RESOLUTION_KINDS = {
    'native_pending_question': frozenset({'interaction_response', 'session_close_expiry'}),
    'native_failed': frozenset({'state_transition', 'terminal_replacement'}),
    'native_unknown': frozenset({'state_transition', 'terminal_replacement'}),
    'platform_failed': frozenset({'state_transition', 'terminal_resolution'}),
    'platform_unknown': frozenset({'state_transition', 'terminal_resolution'}),
    'platform_waiting_approval': frozenset({'state_transition', 'terminal_resolution'}),
    'queue_unknown': frozenset({'exact_reconciliation'}),
    'workflow_failed': frozenset({'step_transition'}),
    'workflow_unknown': frozenset({'step_transition'}),
    'workflow_waiting_acceptance': frozenset({'delivery_accepted', 'delivery_rejected', 'delivery_invalidated'}),
}
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}\Z')
_REVISION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,255}\Z')
_SCAN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,2047}\Z')
_REQUEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9._~-]{0,127}\Z')
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_ITEM = re.compile(r'wbi_[a-f0-9]{32}\Z')
_TOKEN = re.compile(r'wb1_[A-Za-z0-9_-]{36,2044}\Z')
_STAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z')


class InboxError(ValueError):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_actor(actor):
    if (not isinstance(actor, str) or not actor.strip() or len(actor) > 254
            or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in actor)):
        raise InboxError('invalid_inbox_actor')
    return actor


def actor_scope(actor):
    return hashlib.sha256(validate_actor(actor).encode('utf-8')).hexdigest()


def canonical_digest(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise InboxError('invalid_inbox_value') from None
    if len(raw) > 16384:
        raise InboxError('invalid_inbox_value')
    return hashlib.sha256(raw).hexdigest()


def validate_item_id(value):
    if not _match(_ITEM, value):
        raise InboxError('invalid_inbox_item')
    return value


def validate_request_id(value):
    if not _match(_REQUEST, value):
        raise InboxError('invalid_inbox_request')
    return value


def validate_timestamp(value):
    if not _match(_STAMP, value):
        raise InboxError('invalid_inbox_timestamp')
    try:
        datetime.fromisoformat(value[:-1] + '+00:00')
    except ValueError:
        raise InboxError('invalid_inbox_timestamp') from None
    return value


def _source(kind, source_id, revision, notice_class):
    if (not isinstance(kind, str) or kind not in SOURCE_KINDS or not _match(_ID, source_id)
            or not _match(_REVISION, revision) or not isinstance(notice_class, str)
            or notice_class not in NOTICE_CLASSES or not notice_class.startswith(kind + '_')):
        raise InboxError('invalid_inbox_occurrence')


def _digest_or_none(value):
    if value is not None and not _match(_DIGEST, value):
        raise InboxError('invalid_inbox_evidence')


@dataclass(frozen=True, repr=False)
class InboxOccurrence:
    owner_id: str
    source_kind: Literal['platform', 'native', 'queue', 'workflow']
    source_id: str
    occurrence_revision: str
    source_revision: str
    notice_class: str
    occurred_at: str
    summary_code: str
    evidence_digest: str | None

    def __post_init__(self):
        validate_actor(self.owner_id)
        _source(self.source_kind, self.source_id, self.occurrence_revision, self.notice_class)
        if not _match(_REVISION, self.source_revision) or self.summary_code != self.notice_class:
            raise InboxError('invalid_inbox_occurrence')
        validate_timestamp(self.occurred_at)
        _digest_or_none(self.evidence_digest)

    @property
    def key(self):
        return (self.owner_id, self.source_kind, self.source_id, self.occurrence_revision, self.notice_class)


@dataclass(frozen=True, repr=False)
class InboxResolution:
    source_kind: str
    source_id: str
    occurrence_revision: str
    notice_class: str
    evidence_kind: str
    evidence_revision: str
    evidence_digest: str | None

    def __post_init__(self):
        _source(self.source_kind, self.source_id, self.occurrence_revision, self.notice_class)
        if (not isinstance(self.evidence_kind, str)
                or self.evidence_kind not in RESOLUTION_KINDS[self.notice_class]
                or not _match(_REVISION, self.evidence_revision)):
            raise InboxError('invalid_inbox_resolution')
        _digest_or_none(self.evidence_digest)
        if self.source_kind in {'queue', 'workflow'} and self.evidence_digest is None:
            raise InboxError('invalid_inbox_evidence')

    @property
    def key(self):
        return (self.source_kind, self.source_id, self.occurrence_revision, self.notice_class)


@dataclass(frozen=True, repr=False)
class InboxObservationPage:
    occurrences: tuple[InboxOccurrence, ...]
    resolutions: tuple[InboxResolution, ...]
    next_scan_cursor: str | None
    snapshot_watermark: str
    source_status: str
    warning_code: str | None

    def __post_init__(self):
        if (type(self.occurrences) is not tuple or type(self.resolutions) is not tuple
                or len(self.occurrences) + len(self.resolutions) > MAX_SOURCE_CANDIDATES
                or any(type(row) is not InboxOccurrence for row in self.occurrences)
                or any(type(row) is not InboxResolution for row in self.resolutions)
                or not isinstance(self.source_status, str) or self.source_status not in SOURCE_STATUSES
                or self.next_scan_cursor is not None and not _match(_SCAN, self.next_scan_cursor)
                or not _match(_REVISION, self.snapshot_watermark)
                or self.warning_code is not None and (not isinstance(self.warning_code, str)
                                                      or self.warning_code not in WARNING_CODES)
                or self.source_status != 'ok' and self.resolutions
                or self.source_status == 'unavailable' and self.occurrences):
            raise InboxError('invalid_inbox_observation')


@dataclass(frozen=True, repr=False)
class StoredInboxItem:
    item_id: str
    inbox_cursor: int
    occurrence: InboxOccurrence
    source_status: str
    read_at: str | None
    resolved_at: str | None

    def __post_init__(self):
        validate_item_id(self.item_id)
        if (type(self.inbox_cursor) is not int or not 1 <= self.inbox_cursor <= MAX_INBOX_SEQUENCE
                or type(self.occurrence) is not InboxOccurrence
                or not isinstance(self.source_status, str) or self.source_status not in SOURCE_STATUSES):
            raise InboxError('invalid_inbox_item')
        for value in (self.read_at, self.resolved_at):
            if value is not None:
                validate_timestamp(value)


@dataclass(frozen=True)
class InboxCursor:
    actor_scope: str
    filter_digest: str
    snapshot_cursor: int
    before_cursor: int
    schema_version: int = 1

    def __post_init__(self):
        if (not _match(_DIGEST, self.actor_scope) or not _match(_DIGEST, self.filter_digest)
                or type(self.schema_version) is not int or self.schema_version != 1
                or type(self.snapshot_cursor) is not int or not 1 <= self.snapshot_cursor <= MAX_INBOX_SEQUENCE
                or type(self.before_cursor) is not int or not 1 <= self.before_cursor <= self.snapshot_cursor):
            raise InboxError('invalid_inbox_cursor')


@dataclass(frozen=True)
class InboxItem:
    item_id: str
    source_kind: str
    source_ref: str
    occurrence_revision: str
    source_revision: str
    notice_class: str
    summary: str
    deep_link: str
    state: str
    resolved: bool
    occurred_at: str
    read_at: str | None
    resolved_at: str | None
    source_status: str

    def __post_init__(self):
        validate_item_id(self.item_id)
        if (not isinstance(self.notice_class, str) or self.notice_class not in NOTICE_CLASSES
                or self.source_kind != self.notice_class.split('_', 1)[0]
                or self.summary != SUMMARIES[self.notice_class]
                or any(not _match(_TOKEN, value) for value in
                       (self.source_ref, self.occurrence_revision, self.source_revision))
                or self.deep_link != '/workbench?inbox=' + self.item_id
                or self.state != ('read' if self.read_at is not None else 'unread')
                or type(self.resolved) is not bool or self.resolved != (self.resolved_at is not None)
                or not isinstance(self.source_status, str) or self.source_status not in SOURCE_STATUSES):
            raise InboxError('invalid_inbox_item')
        validate_timestamp(self.occurred_at)
        for value in (self.read_at, self.resolved_at):
            if value is not None:
                validate_timestamp(value)

    def to_dict(self):
        return {'item_id': self.item_id, 'source_kind': self.source_kind, 'source_ref': self.source_ref,
            'occurrence_revision': self.occurrence_revision, 'source_revision': self.source_revision,
            'notice_class': self.notice_class, 'summary': self.summary, 'deep_link': self.deep_link,
            'state': self.state, 'resolved': self.resolved, 'occurred_at': self.occurred_at,
            'read_at': self.read_at, 'resolved_at': self.resolved_at, 'source_status': self.source_status}


@dataclass(frozen=True)
class InboxPage:
    items: tuple[InboxItem, ...]
    next_cursor: str | None
    source_status: str
    partial_sources: tuple[str, ...]
    warning_codes: tuple[str, ...]

    def __post_init__(self):
        if (type(self.items) is not tuple or len(self.items) > 100
                or any(type(row) is not InboxItem for row in self.items)
                or self.next_cursor is not None and not _match(_TOKEN, self.next_cursor)
                or type(self.partial_sources) is not tuple or len(self.partial_sources) > 4
                or any(not isinstance(kind, str) or kind not in SOURCE_KINDS for kind in self.partial_sources)
                or type(self.warning_codes) is not tuple or len(self.warning_codes) > len(WARNING_CODES)
                or any(not isinstance(code, str) or code not in WARNING_CODES for code in self.warning_codes)
                or not isinstance(self.source_status, str) or self.source_status not in SOURCE_STATUSES
                or self.source_status == 'ok' and self.partial_sources):
            raise InboxError('invalid_inbox_page')

    def to_dict(self):
        return {'items': [row.to_dict() for row in self.items], 'next_cursor': self.next_cursor,
            'source_status': self.source_status, 'partial_sources': list(self.partial_sources),
            'warning_codes': list(self.warning_codes)}


class InboxTokenCodec:
    """Reuse W1's authenticated envelope primitive with inbox-only purposes."""
    def __init__(self, key: bytes):
        self._codec = WorkbenchTokenCodec(key)

    def encode_cursor(self, cursor: InboxCursor):
        if type(cursor) is not InboxCursor:
            raise InboxError('invalid_inbox_cursor')
        return self._codec._encode('inbox-cursor', {
            'actor_scope': cursor.actor_scope, 'filter_digest': cursor.filter_digest,
            'snapshot_cursor': cursor.snapshot_cursor, 'before_cursor': cursor.before_cursor,
            'schema_version': cursor.schema_version})

    def decode_cursor(self, token, *, actor, filter_digest=None):
        try:
            raw = self._codec._decode('inbox-cursor', token, 'invalid_inbox_cursor')
            result = InboxCursor(**raw)
            if result.actor_scope != actor_scope(actor) or result.filter_digest != (
                    canonical_digest({}) if filter_digest is None else filter_digest):
                raise ValueError()
            return result
        except (WorkbenchError, TypeError, ValueError):
            raise InboxError('invalid_inbox_cursor') from None

    def decode_source_ref(self, actor, kind, token):
        try:
            raw = self._codec._decode('inbox-source', token, 'invalid_inbox_ref')
            if (set(raw) != {'actor_scope', 'kind', 'source_id', 'schema_version'}
                    or raw['actor_scope'] != actor_scope(actor) or raw['kind'] != kind
                    or kind not in SOURCE_KINDS or type(raw['schema_version']) is not int
                    or raw['schema_version'] != 1 or not _match(_ID, raw['source_id'])):
                raise ValueError()
            return raw['source_id']
        except (WorkbenchError, TypeError, ValueError):
            raise InboxError('invalid_inbox_ref') from None

    def public_item(self, actor, stored: StoredInboxItem):
        if type(stored) is not StoredInboxItem or stored.occurrence.owner_id != validate_actor(actor):
            raise InboxError('inbox_item_not_found', 404)
        item = stored.occurrence
        base = {'actor_scope': actor_scope(actor), 'kind': item.source_kind,
                'source_id': item.source_id, 'schema_version': 1}
        occurrence_version = self._codec._encode('inbox-occurrence', {
            'actor_scope': base['actor_scope'], 'digest': canonical_digest(item.key)})
        source_version = self._codec._encode('inbox-authority', {
            'actor_scope': base['actor_scope'],
            'digest': canonical_digest([item.source_kind, item.source_id, item.source_revision])})
        return InboxItem(stored.item_id, item.source_kind, self._codec._encode('inbox-source', base),
            occurrence_version, source_version, item.notice_class, SUMMARIES[item.summary_code],
            '/workbench?inbox=' + stored.item_id, 'read' if stored.read_at else 'unread',
            stored.resolved_at is not None, item.occurred_at, stored.read_at, stored.resolved_at,
            stored.source_status)


class InboxObserver(Protocol):
    def observe(self, actor: str, *, after_cursor: str | None, limit: int) -> InboxObservationPage: ...
    def authorize_item(self, actor: str, occurrence: InboxOccurrence) -> bool: ...
    def inspect_occurrence(self, actor: str, occurrence: InboxOccurrence) -> InboxObservationPage: ...
