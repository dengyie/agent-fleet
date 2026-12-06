"""Pure bounded workbench DTOs and authenticated opaque routing tokens.

Tokens are encryption envelopes, never client-selected authority. Every ref
resolution still returns to its source's authorization boundary.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Literal, Mapping, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


SourceKind = Literal['platform', 'native', 'muse']
DirectoryKind = Literal['platform', 'native']
SourceStatus = Literal['ok', 'partial', 'unavailable']
_MAX_SEQUENCE = (1 << 63) - 1
_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]+$')
FILTER_DIGEST = hashlib.sha256(b'{}').hexdigest()


class WorkbenchError(RuntimeError):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status, self.detail = code, status, ''
        super().__init__(code)


@dataclass(frozen=True)
class WorkbenchSessionRef:
    kind: SourceKind
    id: str


@dataclass(frozen=True)
class WorkbenchCursor:
    actor_scope: str
    kind: DirectoryKind
    filter_digest: str
    snapshot: str
    before: int | None
    schema_version: int = 1


@dataclass(frozen=True)
class WorkbenchSessionSummary:
    ref: WorkbenchSessionRef
    display_name: str
    project_ref: str | None
    agent_family: str | None
    node_ref: str | None
    node_display_name: str | None
    activity_at: str | None
    activity_state: Literal['running', 'idle', 'unknown']
    capabilities: Mapping[str, bool]
    waiting_reason: str | None
    deep_link: str
    source_status: SourceStatus

    def to_dict(self) -> dict:
        # Explicit allowlist: future source fields never become public DTOs.
        return {'ref': {'kind': self.ref.kind, 'id': self.ref.id},
                'display_name': self.display_name, 'project_ref': self.project_ref,
                'agent_family': self.agent_family, 'node_ref': self.node_ref,
                'node_display_name': self.node_display_name,
                'activity_at': self.activity_at, 'activity_state': self.activity_state,
                'capabilities': dict(self.capabilities), 'waiting_reason': self.waiting_reason,
                'deep_link': self.deep_link, 'source_status': self.source_status}


@dataclass(frozen=True)
class WorkbenchPage:
    items: tuple[WorkbenchSessionSummary, ...]
    next_cursor: str | None
    source_status: SourceStatus
    partial_sources: tuple[SourceKind, ...]

    def to_dict(self) -> dict:
        return {'items': [item.to_dict() for item in self.items],
                'next_cursor': self.next_cursor, 'source_status': self.source_status,
                'partial_sources': list(self.partial_sources)}


class WorkbenchSourceAdapter(Protocol):
    def page(self, *, actor: str, limit: int, cursor: WorkbenchCursor | None) -> WorkbenchPage: ...


def actor_scope(actor: str) -> str:
    if not isinstance(actor, str) or not actor or len(actor) > 254 or any(ord(c) < 32 for c in actor):
        raise WorkbenchError('unauthorized', 401)
    return hashlib.sha256(actor.encode('utf-8')).hexdigest()


class WorkbenchTokenCodec:
    """Stable AES-SIV envelopes bind scope/kind without leaking source IDs."""
    def __init__(self, key: bytes):
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError('invalid workbench key')
        # Domain separation keeps the configured transcript key out of this
        # protocol. SIV gives deterministic authenticated encryption without
        # inventing nonce derivation, making source refs stable after restart.
        token_key = HKDF(algorithm=hashes.SHA256(), length=64, salt=None,
                         info=b'fleet-workbench-token-v1').derive(key)
        self._cipher = AESSIV(token_key)
        self._scope_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                               info=b'fleet-workbench-reference-v1').derive(key)

    def _encode(self, purpose: str, value: dict) -> str:
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')
        sealed = self._cipher.encrypt(raw, [('fleet-workbench-v1:' + purpose).encode('ascii')])
        return 'wb1_' + base64.urlsafe_b64encode(sealed).rstrip(b'=').decode('ascii')

    def _decode(self, purpose: str, token: str, code: str) -> dict:
        if (not isinstance(token, str) or not token.startswith('wb1_')
                or not 40 <= len(token) <= 2048 or not _TOKEN_RE.fullmatch(token)):
            raise WorkbenchError(code)
        try:
            encoded = token[4:]
            raw = base64.b64decode(encoded + '=' * (-len(encoded) % 4), altchars=b'-_', validate=True)
            if base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii') != encoded:
                raise ValueError()
            plain = self._cipher.decrypt(raw, [('fleet-workbench-v1:' + purpose).encode('ascii')])
            value = json.loads(plain)
            if (not isinstance(value, dict) or
                    json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii') != plain):
                raise ValueError()
            return value
        except Exception:
            raise WorkbenchError(code) from None

    def encode_cursor(self, cursor: WorkbenchCursor) -> str:
        return self._encode('cursor', {'actor_scope': cursor.actor_scope, 'kind': cursor.kind,
            'filter_digest': cursor.filter_digest, 'snapshot': cursor.snapshot,
            'before': cursor.before, 'schema_version': cursor.schema_version})

    def decode_cursor(self, token: str, *, actor: str, kind: DirectoryKind) -> WorkbenchCursor:
        value = self._decode('cursor', token, 'invalid_cursor')
        if (set(value) != {'actor_scope', 'kind', 'filter_digest', 'snapshot', 'before', 'schema_version'}
                or type(value['schema_version']) is not int or value['schema_version'] != 1
                or value['actor_scope'] != actor_scope(actor) or value['kind'] != kind
                or value['filter_digest'] != FILTER_DIGEST
                or not isinstance(value['snapshot'], str) or not value['snapshot'].isascii()
                or not value['snapshot'].isdigit() or str(int(value['snapshot'])) != value['snapshot']
                or not 0 <= int(value['snapshot']) <= _MAX_SEQUENCE
                or type(value['before']) is not int
                or not 1 <= value['before'] <= int(value['snapshot'])):
            raise WorkbenchError('invalid_cursor')
        return WorkbenchCursor(**value)

    def encode_ref(self, actor: str, kind: SourceKind, source_id: str) -> WorkbenchSessionRef:
        return WorkbenchSessionRef(kind, self._encode('ref', {'actor_scope': actor_scope(actor),
            'kind': kind, 'source_id': source_id, 'schema_version': 1}))

    def decode_ref(self, actor: str, kind: SourceKind, token: str) -> str:
        value = self._decode('ref', token, 'invalid_ref')
        if (set(value) != {'actor_scope', 'kind', 'source_id', 'schema_version'}
                or type(value['schema_version']) is not int or value['schema_version'] != 1
                or value['actor_scope'] != actor_scope(actor) or value['kind'] != kind
                or not isinstance(value['source_id'], str)
                or not re.fullmatch(r'[A-Za-z0-9._~-]{1,128}', value['source_id'])
                or value['source_id'] in {'.', '..'}):
            raise WorkbenchError('invalid_ref')
        return value['source_id']

    def opaque_reference(self, actor: str, category: str, source_id: str | None) -> str | None:
        if not source_id: return None
        import hmac
        value = '\0'.join((actor_scope(actor), category, source_id)).encode('utf-8')
        return 'wbr_' + hmac.new(self._scope_key, value, hashlib.sha256).hexdigest()
