"""Pure Muse workbench contracts; encrypted refs are never source authority."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from collections.abc import Mapping

from hub.domain.workbench import (
    FILTER_DIGEST, WorkbenchError, WorkbenchSessionRef, WorkbenchSessionSummary,
    WorkbenchTokenCodec, actor_scope,
)

MAX_SAFE_INTEGER = (1 << 53) - 1
MAX_CATALOG_CURSOR = (1 << 63) - 1
MUSE_WARNING_CODES = frozenset({
    'upstream_pagination_unverified', 'catalog_stale', 'upstream_response_bounded',
    'upstream_items_bounded', 'upstream_item_invalid', 'upstream_unavailable',
    'catalog_capacity_reached', 'refresh_failed', 'refresh_interrupted',
    'account_inventory_bounded',
})
PROTOCOLS = frozenset({'muse_send_v1', 'muse_cancel_v1', 'muse_decision_v1'})


class MuseWorkbenchError(WorkbenchError):
    pass


def validate_text(value, *, maximum=254, byte_limit=1024, code='invalid_muse_value', whitespace=False):
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise MuseWorkbenchError(code)
    try:
        size = len(value.encode('utf-8'))
    except UnicodeError:
        raise MuseWorkbenchError(code) from None
    if size > byte_limit or any((ord(c) < 32 and not (whitespace and c in '\t\r\n')) or ord(c) == 127 for c in value):
        raise MuseWorkbenchError(code)
    return value


def validate_actor(value):
    try:
        validate_text(value, code='unauthorized')
        actor_scope(value)
    except WorkbenchError:
        raise MuseWorkbenchError('unauthorized', 401) from None
    return value


def validate_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,180}', value) or value in {'.', '..'}:
        raise MuseWorkbenchError('invalid_muse_identifier')
    return value


def validate_binding_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'wmb_[a-f0-9]{32}', value):
        raise MuseWorkbenchError('invalid_muse_binding')
    return value


def validate_revision(value):
    return validate_sequence(value, positive=True)


def validate_sequence(value, *, positive=False):
    if (not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,16}', value)
            or str(int(value)) != value or not int(positive) <= int(value) <= MAX_SAFE_INTEGER):
        raise MuseWorkbenchError('invalid_muse_revision')
    return value


def validate_timestamp(value, *, nullable=False):
    if value is None and nullable:
        return None
    validate_text(value, maximum=40, byte_limit=40, code='invalid_muse_timestamp')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None or 'T' not in value:
            raise ValueError()
    except (ValueError, OverflowError):
        raise MuseWorkbenchError('invalid_muse_timestamp') from None
    return value


def validate_request_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._~-]{0,127}', value):
        raise MuseWorkbenchError('invalid_request_id')
    return value


def validate_digest(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value):
        raise MuseWorkbenchError('invalid_muse_digest')
    return value


def validate_limit(value):
    if type(value) is not int or not 1 <= value <= 50:
        raise MuseWorkbenchError('invalid_limit')
    return value


def validate_capabilities(value):
    if not isinstance(value, Mapping) or set(value) != {'read', 'message', 'control'} or any(type(v) is not bool for v in value.values()):
        raise MuseWorkbenchError('invalid_muse_capabilities')
    return dict(value)


def display_title(value):
    """Normalize source text without allowing identifiers or HTML as structure."""
    if not isinstance(value, str) or not value.strip():
        return 'Muse session'
    try:
        validate_text(value, maximum=120, byte_limit=512)
    except MuseWorkbenchError:
        return 'Muse session'
    return value


@dataclass(frozen=True)
class MuseWorkbenchBinding:
    binding_id: str
    owner_id: str
    account_id: str
    connection_revision: str
    upstream_session_id: str
    catalog_generation: int
    created_at: str

    def __post_init__(self):
        validate_binding_id(self.binding_id)
        validate_actor(self.owner_id)
        validate_identifier(self.account_id)
        validate_revision(self.connection_revision)
        validate_identifier(self.upstream_session_id)
        if type(self.catalog_generation) is not int or not 1 <= self.catalog_generation <= MAX_SAFE_INTEGER:
            raise MuseWorkbenchError('invalid_muse_generation')
        validate_timestamp(self.created_at)


class MuseWorkbenchTokenCodec(WorkbenchTokenCodec):
    """Named purpose boundaries keep account, paging and approval tokens apart."""
    def _muse_decode(self, purpose, token, actor, fields, *, code='invalid_muse_token'):
        validate_actor(actor)
        try:
            value = self._decode(purpose, token, code)
            if (set(value) != fields | {'actor_scope', 'schema_version'}
                    or type(value['schema_version']) is not int or value['schema_version'] != 1
                    or value['actor_scope'] != actor_scope(actor)):
                raise MuseWorkbenchError(code)
            return value
        except WorkbenchError:
            raise MuseWorkbenchError(code) from None

    def _muse_encode(self, purpose, actor, fields):
        validate_actor(actor)
        return self._encode(purpose, {'actor_scope': actor_scope(actor), 'schema_version': 1, **fields})

    def encode_muse_account(self, actor, account_id, connection_revision):
        return self._muse_encode('muse-account-v1', actor, {
            'account_id': validate_identifier(account_id), 'connection_revision': validate_revision(connection_revision)})

    def decode_muse_account(self, token, *, actor):
        value = self._muse_decode('muse-account-v1', token, actor, {'account_id', 'connection_revision'})
        return {'account_id': validate_identifier(value['account_id']), 'connection_revision': validate_revision(value['connection_revision'])}

    def encode_muse_catalog_cursor(self, actor, account_ref, *, snapshot, before, limit):
        self.decode_muse_account(account_ref, actor=actor)
        self._catalog_position(snapshot, before)
        return self._muse_encode('muse-catalog-cursor-v1', actor, {
            'account_digest': hashlib.sha256(account_ref.encode('ascii')).hexdigest(),
            'snapshot': snapshot, 'before': before, 'limit': validate_limit(limit), 'filter_digest': FILTER_DIGEST})

    @staticmethod
    def _catalog_position(snapshot, before):
        if type(snapshot) is not int or type(before) is not int or not 1 <= before <= snapshot <= MAX_CATALOG_CURSOR:
            raise MuseWorkbenchError('invalid_cursor')

    def decode_muse_catalog_cursor(self, token, *, actor, account_ref, limit):
        self.decode_muse_account(account_ref, actor=actor)
        validate_limit(limit)
        value = self._muse_decode('muse-catalog-cursor-v1', token, actor,
                                 {'account_digest', 'snapshot', 'before', 'limit', 'filter_digest'}, code='invalid_cursor')
        self._catalog_position(value['snapshot'], value['before'])
        if (type(value['limit']) is not int or value['limit'] != limit or value['filter_digest'] != FILTER_DIGEST
                or value['account_digest'] != hashlib.sha256(account_ref.encode('ascii')).hexdigest()):
            raise MuseWorkbenchError('invalid_cursor')
        return {key: value[key] for key in ('snapshot', 'before', 'limit')}

    def encode_muse_history_cursor(self, actor, binding_id, *, before_seq):
        return self._muse_encode('muse-history-cursor-v1', actor, {
            'binding_id': validate_binding_id(binding_id), 'direction': 'before', 'before_seq': validate_sequence(before_seq)})

    def decode_muse_history_cursor(self, token, *, actor, binding_id):
        validate_binding_id(binding_id)
        value = self._muse_decode('muse-history-cursor-v1', token, actor, {'binding_id', 'direction', 'before_seq'})
        if value['binding_id'] != binding_id or value['direction'] != 'before':
            raise MuseWorkbenchError('invalid_cursor')
        return validate_sequence(value['before_seq'])

    def encode_muse_approval(self, actor, binding_id, approval_id, *, message_revision):
        return self._muse_encode('muse-approval-v1', actor, {
            'binding_id': validate_binding_id(binding_id), 'approval_id': validate_identifier(approval_id),
            'message_revision': validate_sequence(message_revision)})

    def decode_muse_approval(self, token, *, actor, binding_id):
        validate_binding_id(binding_id)
        value = self._muse_decode('muse-approval-v1', token, actor, {'binding_id', 'approval_id', 'message_revision'})
        if value['binding_id'] != binding_id:
            raise MuseWorkbenchError('invalid_muse_approval')
        return {'approval_id': validate_identifier(value['approval_id']), 'message_revision': validate_sequence(value['message_revision'])}


def validate_muse_request(protocol, raw):
    if not isinstance(protocol, str) or protocol not in PROTOCOLS or not isinstance(raw, dict):
        raise MuseWorkbenchError('invalid_muse_request')
    expected = {'schema_version', 'request_id'}
    if protocol == 'muse_send_v1':
        expected |= {'text'}
    elif protocol == 'muse_decision_v1':
        expected |= {'approval_ref', 'decision'}
    if set(raw) != expected or type(raw['schema_version']) is not int or raw['schema_version'] != 1:
        raise MuseWorkbenchError('invalid_muse_request')
    request = validate_request_id(raw['request_id'])
    payload = {}
    if protocol == 'muse_send_v1':
        text = validate_text(raw['text'], maximum=30000, byte_limit=32768, code='invalid_muse_text', whitespace=True)
        if not text.strip():
            raise MuseWorkbenchError('invalid_muse_text')
        payload = {'text': text}
    elif protocol == 'muse_decision_v1':
        approval = validate_text(raw['approval_ref'], maximum=2048, byte_limit=2048, code='invalid_muse_approval')
        if not re.fullmatch(r'wb1_[A-Za-z0-9_-]{36,2044}', approval) or raw['decision'] not in ('allow_once', 'deny'):
            raise MuseWorkbenchError('invalid_muse_decision')
        payload = {'approval_ref': approval, 'decision': raw['decision']}
    return {'request_id': request, 'payload': payload}


def operation_digest(ref, protocol, request_id, payload):
    validate_text(ref, maximum=2048, byte_limit=2048, code='invalid_ref')
    expected_payload = {'muse_send_v1': {'text'}, 'muse_cancel_v1': set(),
                        'muse_decision_v1': {'approval_ref', 'decision'}}
    if (not isinstance(protocol, str) or protocol not in expected_payload
            or not isinstance(payload, dict) or set(payload) != expected_payload[protocol]):
        raise MuseWorkbenchError('invalid_muse_request')
    parsed = validate_muse_request(protocol, {'schema_version': 1, 'request_id': request_id, **payload})
    raw = {'schema_version': 1, 'ref': ref, 'protocol': protocol,
           'request_id': parsed['request_id'], 'payload': parsed['payload']}
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def catalog_summary(binding, ref: WorkbenchSessionRef, metadata, *, capabilities):
    if type(binding) is not MuseWorkbenchBinding or type(ref) is not WorkbenchSessionRef or ref.kind != 'muse':
        raise MuseWorkbenchError('invalid_muse_summary')
    state = metadata.get('activity_state')
    status = metadata.get('source_status')
    if state not in ('running', 'idle', 'unknown') or status not in ('partial', 'unavailable'):
        raise MuseWorkbenchError('invalid_muse_summary')
    return WorkbenchSessionSummary(ref, display_title(metadata.get('display_name')), None, 'muse', None, None,
        validate_timestamp(metadata.get('activity_at'), nullable=True), state, validate_capabilities(capabilities),
        None, '/workbench?kind=muse&ref=' + ref.id, status)


def serialize_catalog_page(page):
    if (not isinstance(page, dict) or set(page) != {'items', 'next_cursor', 'source_status', 'warning_codes', 'refreshed_at'}
            or not isinstance(page['items'], (list, tuple)) or len(page['items']) > 50
            or page['source_status'] not in ('partial', 'unavailable')
            or not isinstance(page['warning_codes'], (list, tuple)) or len(page['warning_codes']) > 10
            or any(type(code) is not str or code not in MUSE_WARNING_CODES for code in page['warning_codes'])
            or len(set(page['warning_codes'])) != len(page['warning_codes'])):
        raise MuseWorkbenchError('invalid_muse_catalog')
    validate_timestamp(page['refreshed_at'], nullable=True)
    if page['next_cursor'] is not None:
        validate_text(page['next_cursor'], maximum=2048, byte_limit=2048)
    if any(type(item) is not WorkbenchSessionSummary or item.ref.kind != 'muse' for item in page['items']):
        raise MuseWorkbenchError('invalid_muse_catalog')
    return {'schema_version': 1, 'items': [item.to_dict() for item in page['items']],
            **{key: page[key] for key in ('next_cursor', 'source_status', 'refreshed_at')},
            'warning_codes': list(page['warning_codes'])}
