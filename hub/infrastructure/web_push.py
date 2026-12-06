"""RFC8291/8188 encryption, RFC8292 VAPID and one pinned HTTPS attempt.

No provider, account or source state is read here. DNS, sockets and deadlines
reuse the existing fleet transport ownership model; no network starts at import
or construction. RFC8030 receipt acceptance is not user-agent delivery proof.
"""
from __future__ import annotations

import base64
import http.client
import ipaddress
import math
import re
import secrets
import socket
import ssl
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from fleet_core.http_transport import _Deadline, _Resolver
from hub.domain.notifications import (
    MAX_EVENT_AGE_S,
    NotificationError,
    notification_payload,
    validate_notification_id,
)
from hub.domain.workbench_inbox import SUMMARIES, InboxError, validate_item_id
from hub.infrastructure.notification_codec import canonical_json, parse_subscription, validate_push_origin
from hub.infrastructure.notification_repository import NotificationSend

_PAYLOAD_FIELDS = frozenset({'schema_version', 'notification_id', 'item_id', 'title', 'body', 'url'})
_MAILTO = re.compile(r'mailto:[A-Za-z0-9][A-Za-z0-9._+\-]{0,63}@([a-z0-9.-]{1,253})\Z')
_DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z')
_MAX_PLAINTEXT = 2048
_MAX_DNS_CANDIDATES = 32


def _encode(value):
    return base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')


def _decode(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def _origin(value):
    origin = validate_push_origin(value)
    host = urlsplit(origin).hostname
    if (len(host) > 253 or host == 'localhost' or host.endswith('.localhost')
            or any(_DNS_LABEL.fullmatch(label) is None for label in host.split('.'))):
        raise NotificationError('invalid_notification_push_origin')
    return origin


def _public(key):
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def _hkdf(key, salt, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(key)


def encrypt_push(plaintext, receiver_public, auth_secret, *, salt=None, private_key=None):
    """One RFC8291 record; explicit key/salt exist only for published vectors.

    Production callers omit both, getting a fresh P-256 ephemeral key and salt
    for every attempt. The maintained VAPID signing key is never used for ECDH.
    """
    if (type(plaintext) is not bytes or len(plaintext) > _MAX_PLAINTEXT
            or type(receiver_public) is not bytes or len(receiver_public) != 65
            or receiver_public[:1] != b'\x04'
            or type(auth_secret) is not bytes or len(auth_secret) != 16):
        raise NotificationError('invalid_web_push_payload')
    salt = secrets.token_bytes(16) if salt is None else salt
    private_key = ec.generate_private_key(ec.SECP256R1()) if private_key is None else private_key
    if (type(salt) is not bytes or len(salt) != 16
            or not isinstance(private_key, ec.EllipticCurvePrivateKey)
            or not isinstance(private_key.curve, ec.SECP256R1)):
        raise NotificationError('invalid_web_push_payload')
    try:
        receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver_public)
        sender_public = _public(private_key)
        shared = private_key.exchange(ec.ECDH(), receiver)
        ikm = _hkdf(shared, auth_secret, b'WebPush: info\x00' + receiver_public + sender_public, 32)
        cek = _hkdf(ikm, salt, b'Content-Encoding: aes128gcm\x00', 16)
        nonce = _hkdf(ikm, salt, b'Content-Encoding: nonce\x00', 12)
        header = struct.pack('!16sIB', salt, 4096, 65) + sender_public
        return header + AESGCM(cek).encrypt(nonce, plaintext + b'\x02', None)
    except (ValueError, TypeError):
        raise NotificationError('invalid_web_push_payload') from None


class _PushResolver(_Resolver):
    """Keep bounded abandoned libc lookups, with a test-injected DNS function."""
    def __init__(self, resolver):
        super().__init__(capacity=4)
        self._resolver = resolver

    def _resolve(self, address, lookup):
        try:
            lookup.result = self._resolver(*address, 0, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        except Exception as exc:
            lookup.error = exc
        finally:
            with self.condition:
                del self.pending[address]
                lookup.done.set()
                self.condition.notify_all()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """A single prevalidated address, original-host SNI and certificate check."""
    def __init__(self, host, *, peer, deadline, context):
        if context.check_hostname is not True or context.verify_mode != ssl.CERT_REQUIRED:
            raise NotificationError('web_push_tls_required', 503)
        super().__init__(host, 443, timeout=deadline.remaining(), context=context)
        self._peer, self._deadline = peer, deadline

    def connect(self):
        if self._tunnel_host is not None:
            raise OSError('web_push_proxy_forbidden')
        family, socktype, protocol, _canonical, sockaddr = self._peer
        raw = socket.socket(family, socktype, protocol)
        with self._deadline.lock:
            self._deadline.sock = raw
            raw.settimeout(self._deadline.remaining())
        raw.connect(sockaddr)
        self._deadline.remaining()
        self.sock = self._deadline.wrap_tls(raw, self._context, self.host)


def _validated_peer(answer):
    if type(answer) not in (tuple, list) or not 1 <= len(answer) <= _MAX_DNS_CANDIDATES:
        raise NotificationError('web_push_address_unavailable', 503)
    peers = []
    # Validate every answer before connecting to any one address. A mixed
    # public/private DNS response is rejected, never filtered into a grant.
    for row in answer:
        if type(row) not in (tuple, list) or len(row) != 5:
            raise NotificationError('web_push_address_unavailable', 503)
        family, kind, protocol, _canonical, sockaddr = row
        if (family not in (socket.AF_INET, socket.AF_INET6) or kind != socket.SOCK_STREAM
                or protocol not in (0, socket.IPPROTO_TCP) or type(sockaddr) is not tuple
                or len(sockaddr) != (2 if family == socket.AF_INET else 4)
                or sockaddr[1] != 443 or type(sockaddr[0]) is not str or '%' in sockaddr[0]
                or family == socket.AF_INET6 and sockaddr[2:] != (0, 0)):
            raise NotificationError('web_push_address_unavailable', 503)
        address = ipaddress.ip_address(sockaddr[0])
        if ((address.version == 4) != (family == socket.AF_INET)
                or not address.is_global or address.is_private or address.is_reserved
                or address.is_multicast or address.is_unspecified or address.is_link_local
                or address.is_loopback or isinstance(address, ipaddress.IPv6Address)
                and (address.ipv4_mapped is not None or address.sixtofour is not None
                    or address.teredo is not None)):
            raise NotificationError('web_push_address_forbidden', 503)
        normalized = (str(address), 443) if family == socket.AF_INET else (str(address), 443, 0, 0)
        peers.append((family, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', normalized))
    return peers[0]


def _subject(value):
    if (type(value) is not str or not 1 <= len(value) <= 1024
            or any(not 33 <= ord(char) <= 126 for char in value) or '#' in value):
        raise ValueError()
    mail = _MAILTO.fullmatch(value)
    if mail:
        local = value[len('mailto:'):].split('@', 1)[0]
        if '..' in local or local.endswith('.'):
            raise ValueError()
        _origin('https://' + mail[1])
        return value
    parsed = urlsplit(value)
    origin = 'https://' + (parsed.hostname or '')
    _origin(origin)
    if (parsed.scheme != 'https' or parsed.netloc not in (parsed.hostname, parsed.hostname + ':443')
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or '\\' in value
            or parsed.path and not parsed.path.startswith('/')):
        raise ValueError()
    return value


def _payload(material):
    validate_notification_id(material.notification_id)
    payload = material.payload
    if type(payload) is not dict or set(payload) != _PAYLOAD_FIELDS:
        raise NotificationError('invalid_web_push_payload')
    validate_item_id(payload['item_id'])
    generic = notification_payload(material.notification_id, payload['item_id'], 'platform_failed', preview=False)
    bodies = frozenset(SUMMARIES.values()) | {generic['body']}
    if (type(payload['schema_version']) is not int or payload['schema_version'] != 1
            or payload['notification_id'] != material.notification_id
            or payload['title'] != generic['title'] or type(payload['body']) is not str
            or payload['body'] not in bodies or payload['url'] != generic['url']):
        raise NotificationError('invalid_web_push_payload')
    encoded = canonical_json(payload).encode('ascii')
    if len(encoded) > _MAX_PLAINTEXT:
        raise NotificationError('invalid_web_push_payload')
    return encoded


def _close_network(resource):
    if resource is not None:
        try:
            resource.close()
        except (OSError, http.client.HTTPException):
            # Closing a known response is not another attempt and must never
            # leak provider text or prevent the remaining owners from closing.
            pass


class WebPushTransport:
    def __init__(self, private_key, subject, allowed_origins, *, clock=time.time,
                 resolver=socket.getaddrinfo, connection_factory=_PinnedHTTPSConnection, timeout_s=10):
        try:
            if (type(private_key) is not bytes or len(private_key) != 32
                    or type(allowed_origins) is not tuple or not 1 <= len(allowed_origins) <= 32
                    or len(set(allowed_origins)) != len(allowed_origins)
                    or type(timeout_s) not in (int, float) or not math.isfinite(timeout_s)
                    or not 0 < timeout_s <= 10 or not callable(clock) or not callable(resolver)
                    or not callable(connection_factory)):
                raise ValueError()
            self._key = ec.derive_private_key(int.from_bytes(private_key, 'big'), ec.SECP256R1())
            self.public_key = _encode(_public(self._key))
            self.subject = _subject(subject)
            self.allowed_origins = tuple(_origin(value) for value in allowed_origins)
        except (NotificationError, ValueError, TypeError, OverflowError):
            raise NotificationError('invalid_web_push_configuration', 503) from None
        self.clock, self.timeout_s, self._factory = clock, float(timeout_s), connection_factory
        self._dns = _PushResolver(resolver)

    def _authorization(self, origin):
        now = self.clock()
        if (type(now) not in (int, float) or not math.isfinite(now)
                or not 0 <= now <= 253402300799 - 43200):
            raise NotificationError('web_push_clock_unavailable', 503)
        protected = _encode(canonical_json({'typ': 'JWT', 'alg': 'ES256'}).encode('ascii'))
        claims = _encode(canonical_json({'aud': origin, 'exp': int(now) + 43200, 'sub': self.subject}).encode('ascii'))
        signed = (protected + '.' + claims).encode('ascii')
        r, s = utils.decode_dss_signature(self._key.sign(signed, ec.ECDSA(hashes.SHA256())))
        signature = _encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
        return 'vapid t=' + protected + '.' + claims + '.' + signature + ',k=' + self.public_key

    def send(self, material):
        deadline = connection = response = None
        try:
            if type(material) is not NotificationSend or type(material.ttl) is not int or not 1 <= material.ttl <= MAX_EVENT_AGE_S:
                raise NotificationError('invalid_web_push_payload')
            subscription = parse_subscription(material.subscription, allowed_origins=self.allowed_origins)
            endpoint = subscription['endpoint']
            parsed = urlsplit(endpoint)
            host = parsed.hostname
            if '#' in endpoint or parsed.netloc not in (host, host + ':443'):
                raise NotificationError('invalid_web_push_payload')
            plaintext = _payload(material)
            deadline = _Deadline(self.timeout_s)
            body = encrypt_push(plaintext, _decode(subscription['keys']['p256dh']), _decode(subscription['keys']['auth']))
            if body[21:86] == _public(self._key):
                raise NotificationError('web_push_key_reuse', 503)
            origin = 'https://' + host
            headers = {'Host': host, 'TTL': str(material.ttl), 'Content-Encoding': 'aes128gcm',
                'Content-Type': 'application/octet-stream', 'Content-Length': str(len(body)),
                'Authorization': self._authorization(origin), 'Connection': 'close'}
            peer = _validated_peer(self._dns.resolve((host, 443), deadline.expires))
            deadline.remaining()
            context = ssl.create_default_context()
            connection = self._factory(host, peer=peer, deadline=deadline, context=context)
            deadline.remaining()
            path = parsed.path + ('?' + parsed.query if parsed.query else '')
            connection.request('POST', path, body, headers)
            deadline.remaining()
            response = connection.getresponse()
            deadline.remaining()
            status = response.status
            if type(status) is not int:
                return 'failed'
            return 'accepted' if status in (201, 202) else 'gone' if status in (404, 410) else 'failed'
        except (NotificationError, InboxError, OSError, http.client.HTTPException, ValueError, TypeError, OverflowError):
            return 'failed'
        finally:
            # No response body or headers are consumed or logged, including on
            # redirects/errors. A new attempt belongs to the durable ledger.
            try:
                _close_network(response)
            finally:
                try:
                    _close_network(connection)
                finally:
                    _close_network(deadline)
