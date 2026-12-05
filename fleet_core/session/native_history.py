"""Path-free native payload locators. No files, processes or Hub dependencies."""
from __future__ import annotations

import hashlib
import json
import re

ACTION = 'read_native_history'
MAX_ITEMS = 16
MAX_SOURCE_BYTES = 16 << 20
MAX_REPLY_BYTES = 256 << 10
KINDS = frozenset({'source_record', 'user_message', 'assistant_message', 'tool_call', 'tool_result'})
ERRORS = frozenset({'native_source_missing', 'native_source_changed', 'native_history_unsupported',
                    'native_history_unavailable', 'native_history_budget'})
_HEX = re.compile(r'[a-f0-9]{64}\Z')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def payload_digest(kind, payload):
    return digest([kind, payload])


def locator(value):
    fields = {'version', 'source_id', 'offset', 'length', 'record_hash', 'projection', 'payload_hash'}
    if not isinstance(value, dict) or set(value) != fields or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('invalid_native_ref')
    for key in ('source_id', 'record_hash', 'payload_hash'):
        if not isinstance(value[key], str) or not _HEX.fullmatch(value[key]):
            raise ValueError('invalid_native_ref')
    for key, low, high in (('offset', 0, 2**63 - 1), ('length', 1, MAX_SOURCE_BYTES), ('projection', 0, 20000)):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError('invalid_native_ref')
    return dict(value)


def read_payload(value):
    if not isinstance(value, dict) or set(value) != {'items'} or not isinstance(value['items'], list) or not 1 <= len(value['items']) <= MAX_ITEMS:
        raise ValueError('invalid_history_request')
    result, seen = [], set()
    for item in value['items']:
        if (not isinstance(item, dict) or set(item) != {'event_id', 'ref'}
                or not isinstance(item['event_id'], str) or not 1 <= len(item['event_id']) <= 256
                or item['event_id'] in seen):
            raise ValueError('invalid_history_request')
        seen.add(item['event_id'])
        result.append({'event_id': item['event_id'], 'ref': locator(item['ref'])})
    return {'items': result}
