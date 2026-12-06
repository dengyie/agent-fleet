"""RFC vectors, independent recipient crypto and no-network TLS boundaries."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import socket
import ssl
import struct
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from hub.domain.notifications import NotificationError, notification_payload
from hub.domain.workbench_inbox import SUMMARIES
from hub.infrastructure.notification_repository import NotificationSend
from hub.infrastructure.web_push import WebPushTransport, _PinnedHTTPSConnection, encrypt_push

ORIGIN = 'https://push.example.test'
HOST = 'push.example.test'
NOW = 1796173200
VECTOR = json.loads((Path(__file__).parent / 'fixtures/web_push_rfc8291.json').read_text('utf-8'))


def decode(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def encode(value):
    return base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')


def private(value):
    return ec.derive_private_key(int.from_bytes(value, 'big'), ec.SECP256R1())


def public(key):
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def material():
    return NotificationSend('ntf_' + '1' * 32,
        {'endpoint': ORIGIN + '/send/PRIVATE-token?key=PRIVATE', 'keys': {
            'p256dh': VECTOR['receiver_public'], 'auth': VECTOR['auth_secret']}},
        notification_payload('ntf_' + '1' * 32, 'wbi_' + '2' * 32, 'platform_failed', preview=False), 60)


def addresses(*ips):
    return [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM,
        socket.IPPROTO_TCP, '', (ip, 443, 0, 0) if ':' in ip else (ip, 443)) for ip in ips]


class Response:
    def __init__(self, status=201):
        self.status, self.closed = status, False

    def read(self, *_):
        raise AssertionError('provider body must never be read')

    def close(self):
        self.closed = True


class Connection:
    def __init__(self, host, *, peer, deadline, context, status=201):
        self.host, self.peer, self.deadline, self.context = host, peer, deadline, context
        self.response, self.requests, self.closed = Response(status), [], False

    def request(self, method, path, body, headers):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class Network:
    def __init__(self, *, status=201, ips=('8.8.8.8',)):
        self.status, self.ips, self.lookups, self.connections = status, ips, [], []

    def resolve(self, *args, **kwargs):
        self.lookups.append((args, kwargs))
        return addresses(*self.ips)

    def connect(self, *args, **kwargs):
        connection = Connection(*args, **kwargs, status=self.status)
        self.connections.append(connection)
        return connection

    def transport(self, **overrides):
        options = dict(private_key=b'\x01' * 32, subject='mailto:push@example.test',
            allowed_origins=(ORIGIN,), clock=lambda: NOW, resolver=self.resolve,
            connection_factory=self.connect)
        options.update(overrides)
        return WebPushTransport(**options)


def recipient_decrypt(body):
    # Deliberately independent of production HKDF: RFC5869 extract/expand
    # written as HMAC for the three one-block expansions in RFC8291 3.4.
    salt, record_size, key_length = struct.unpack('!16sIB', body[:21])
    assert record_size == 4096 and key_length == 65
    sender = body[21:86]
    receiver = private(decode(VECTOR['receiver_private']))
    shared = receiver.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
    digest = lambda key, data: hmac.new(key, data, hashlib.sha256).digest()
    ikm = digest(digest(decode(VECTOR['auth_secret']), shared),
        b'WebPush: info\x00' + public(receiver) + sender + b'\x01')
    prk = digest(salt, ikm)
    cek = digest(prk, b'Content-Encoding: aes128gcm\x00\x01')[:16]
    nonce = digest(prk, b'Content-Encoding: nonce\x00\x01')[:12]
    plaintext = AESGCM(cek).decrypt(nonce, body[86:], b'')
    assert plaintext[-1:] == b'\x02'
    return plaintext[:-1], shared, ikm, cek, nonce


def verify_vapid(token, signing):
    protected, claims, signature = token.split('.')
    assert json.loads(decode(protected)) == {'typ': 'JWT', 'alg': 'ES256'}
    raw = decode(signature)
    assert len(raw) == 64
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(signing))
    der = utils.encode_dss_signature(int.from_bytes(raw[:32], 'big'), int.from_bytes(raw[32:], 'big'))
    key.verify(der, (protected + '.' + claims).encode(), ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        key.verify(der, (protected + '.' + encode(b'{}')).encode(), ec.ECDSA(hashes.SHA256()))
    return json.loads(decode(claims))


def test_rfc8292_published_signature_fixes_independent_verifier_to_known_bytes():
    vector = json.loads((Path(__file__).parent / 'fixtures/web_push_rfc8292.json').read_text('utf-8'))
    assert verify_vapid(vector['token'], vector['public_key']) == {
        name: vector[name] for name in ('aud', 'exp', 'sub')}


def test_rfc8291_section5_exact_published_body_and_appendix_values():
    body = encrypt_push(VECTOR['plaintext'].encode(), decode(VECTOR['receiver_public']),
        decode(VECTOR['auth_secret']), salt=decode(VECTOR['salt']),
        private_key=private(decode(VECTOR['sender_private'])))
    # RFC Editor reported editorial erratum 5230 corrects 145 to 144. The
    # published base64url body itself is unchanged and matches byte for byte.
    assert len(body) == 144 and encode(body) == VECTOR['body']
    plaintext, shared, ikm, cek, nonce = recipient_decrypt(body)
    assert plaintext.decode() == VECTOR['plaintext']
    for value, name in ((shared, 'shared_secret'), (ikm, 'ikm'), (cek, 'cek'), (nonce, 'nonce')):
        assert encode(value) == VECTOR[name]


def test_send_encrypts_generic_schema_with_fresh_salt_and_ecdh_key_and_verified_vapid():
    network = Network()
    transport = network.transport()
    assert network.lookups == network.connections == []
    assert transport.send(material()) == transport.send(material()) == 'accepted'
    bodies = []
    for connection in network.connections:
        method, path, body, headers = connection.requests[0]
        bodies.append(body)
        assert method == 'POST' and path == '/send/PRIVATE-token?key=PRIVATE'
        assert headers['Content-Encoding'] == 'aes128gcm' and headers['TTL'] == '60'
        assert headers['Content-Type'] == 'application/octet-stream'
        assert headers['Content-Length'] == str(len(body))
        assert len(body) < 4096 and recipient_decrypt(body)[0] == json.dumps(
            material().payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()
        assert b'PRIVATE' not in body
        authorization = headers['Authorization']
        assert authorization.startswith('vapid t=') and authorization.count(',k=') == 1
        token, signing = authorization[len('vapid t='):].split(',k=')
        assert verify_vapid(token, signing) == {'aud': ORIGIN, 'exp': NOW + 43200, 'sub': 'mailto:push@example.test'}
        assert signing == transport.public_key and decode(signing) != body[21:86]
        assert connection.closed and connection.response.closed
        assert connection.context.check_hostname and connection.context.verify_mode == ssl.CERT_REQUIRED
    assert bodies[0][:16] != bodies[1][:16] and bodies[0][21:86] != bodies[1][21:86]
    broken = bytearray(bodies[0]); broken[-1] ^= 1
    with pytest.raises(InvalidTag):
        recipient_decrypt(bytes(broken))


@pytest.mark.parametrize('status,outcome', [(201, 'accepted'), (202, 'accepted'), (404, 'gone'),
    (410, 'gone'), (200, 'failed'), (204, 'failed'), (301, 'failed'), (302, 'failed'),
    (307, 'failed'), (308, 'failed'), (400, 'failed'), (401, 'failed'), (403, 'failed'),
    (413, 'failed'), (429, 'failed'), (500, 'failed'), (503, 'failed')])
def test_status_only_no_redirect_no_provider_body_no_internal_retry(status, outcome, monkeypatch, caplog):
    monkeypatch.setenv('HTTPS_PROXY', 'http://PRIVATE-proxy.invalid:8443')
    monkeypatch.setenv('ALL_PROXY', 'socks5://PRIVATE-proxy.invalid:1080')
    network = Network(status=status)
    assert network.transport().send(material()) == outcome
    assert len(network.lookups) == len(network.connections) == 1
    assert len(network.connections[0].requests) == 1
    assert network.connections[0].peer[-1] == ('8.8.8.8', 443)
    assert 'PRIVATE' not in caplog.text


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.1', '192.168.1.1', '172.16.0.1',
    '169.254.169.254', '100.64.0.1', '0.0.0.0', '224.0.0.1', '192.0.2.1',
    '::1', '::', 'fc00::1', 'fe80::1', 'ff02::1', '2001:db8::1', '::ffff:8.8.8.8',
    '2002:0a00:0001::1'])
def test_every_dns_candidate_must_be_public_even_after_valid_first_candidate(ip):
    network = Network(ips=('8.8.8.8', ip))
    assert network.transport().send(material()) == 'failed'
    assert len(network.lookups) == 1 and not network.connections


def test_once_validated_ipv6_is_pinned_without_second_lookup():
    network = Network(ips=('2001:4860:4860::8888', '8.8.8.8'))
    assert network.transport().send(material()) == 'accepted'
    assert len(network.lookups) == 1
    assert network.connections[0].peer == (socket.AF_INET6, socket.SOCK_STREAM,
        socket.IPPROTO_TCP, '', ('2001:4860:4860::8888', 443, 0, 0))


@pytest.mark.parametrize('endpoint', ['http://push.example.test/send', 'https://127.0.0.1/send',
    'https://[::1]/send', 'https://localhost/send', 'https://push.example.test:444/send',
    'https://user:secret@push.example.test/send', 'https://evil.example.test/send',
    'https://push.example.test/send#fragment', 'https://push.example.test/send#',
    'https://push.example.test/send\r\nX: PRIVATE', 'https://push.example.test\\@evil.test/send'])
def test_invalid_or_non_allowlisted_endpoint_never_resolves(endpoint):
    network = Network()
    subscription = {**material().subscription, 'endpoint': endpoint}
    assert network.transport().send(replace(material(), subscription=subscription)) == 'failed'
    assert network.lookups == network.connections == []


@pytest.mark.parametrize('ttl', [0, -1, 86401, True, '60', 60.0, None])
def test_ttl_is_strict_and_bounded_before_dns(ttl):
    network = Network()
    assert network.transport().send(replace(material(), ttl=ttl)) == 'failed'
    assert network.lookups == network.connections == []


@pytest.mark.parametrize('change', [{'body': 'PRIVATE model output'}, {'extra': 'PRIVATE'},
    {'url': '/approval/accept'}, {'item_id': 'wbi_' + '3' * 32}, {'title': 'PRIVATE'},
    {'notification_id': 'ntf_' + 'f' * 32}, {'schema_version': True}])
def test_transport_accepts_only_exact_generic_payload_not_arbitrary_model_text(change):
    network = Network()
    assert network.transport().send(replace(material(), payload=material().payload | change)) == 'failed'
    assert network.lookups == network.connections == []


@pytest.mark.parametrize('subject', ['', 'http://example.test/contact', 'mailto:',
    'mailto:a@example.test?body=PRIVATE', 'mailto:a@example.test\r\nX:PRIVATE',
    'mailto:a@localhost', 'https://user:secret@example.test/contact',
    'https://example.test/contact#fragment', 'https://127.0.0.1/contact',
    'https://push.localhost/contact', 'mailto:a@push.localhost',
    'mailto:a..b@example.test', 'mailto:a.@example.test'])
def test_invalid_subject_configuration_is_rejected_without_network(subject):
    network = Network()
    with pytest.raises(NotificationError, match='invalid_web_push_configuration'):
        network.transport(subject=subject)
    assert network.lookups == network.connections == []


@pytest.mark.parametrize('key', [None, b'', b'x' * 31, b'x' * 33, b'\0' * 32, b'\xff' * 32, 'secret'])
def test_invalid_signing_key_is_not_generated_or_silently_replaced(key):
    with pytest.raises(NotificationError, match='invalid_web_push_configuration'):
        Network().transport(private_key=key)


@pytest.mark.parametrize('origins', [(), [], (ORIGIN, ORIGIN), ('http://push.example.test',),
    ('https://push.localhost',), ('https://push..example.test',), ('https://-push.example.test',),
    ('https://push.-example.test',), ('https://' + 'a' * 64 + '.example.test',)])
def test_origin_configuration_rejects_ambiguous_hosts_and_localhost_without_dns(origins):
    network = Network()
    with pytest.raises(NotificationError, match='invalid_web_push_configuration'):
        network.transport(allowed_origins=origins)
    assert not network.connections and not network.lookups


@pytest.mark.parametrize('notice_class', sorted(SUMMARIES))
def test_only_original_notice_class_fixed_preview_strings_can_be_sent(notice_class):
    network = Network()
    payload = notification_payload(material().notification_id, material().payload['item_id'], notice_class, preview=True)
    assert network.transport().send(replace(material(), payload=payload)) == 'accepted'
    assert json.loads(recipient_decrypt(network.connections[0].requests[0][2])[0]) == payload


def test_dns_failure_or_timeout_is_bounded_and_no_connection_occurs():
    network = Network()
    release = threading.Event()

    def blocked(*_args, **_kwargs):
        release.wait(1)
        return addresses('8.8.8.8')

    started = time.monotonic()
    try:
        assert network.transport(resolver=blocked, timeout_s=0.04).send(material()) == 'failed'
        assert time.monotonic() - started < 0.5
        assert not network.connections
    finally:
        release.set()


@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf'), True, -1, 'now', 253402300799])
def test_clock_must_be_finite_safe_numeric_before_dns(value):
    network = Network()
    assert network.transport(clock=lambda: value).send(material()) == 'failed'
    assert not network.lookups and not network.connections


@pytest.mark.parametrize('value', [0, -1, True, '10', float('nan'), float('inf'), 11])
def test_total_timeout_has_a_strict_bounded_configuration(value):
    with pytest.raises(NotificationError, match='invalid_web_push_configuration'):
        Network().transport(timeout_s=value)


def test_explicit_port443_https_contact_and_ttl86400_keep_canonical_audience():
    network = Network()
    transport = network.transport(subject='https://contact.example.test/push')
    subscription = material().subscription | {'endpoint': 'https://push.example.test:443/send'}
    assert transport.send(replace(material(), subscription=subscription, ttl=86400)) == 'accepted'
    headers = network.connections[0].requests[0][3]
    token, signing = headers['Authorization'][len('vapid t='):].split(',k=')
    assert verify_vapid(token, signing) == {'aud': ORIGIN, 'exp': NOW + 43200,
        'sub': 'https://contact.example.test/push'}
    assert headers['Host'] == HOST and headers['TTL'] == '86400'


def test_signing_key_can_never_be_reused_as_ecdh_key(monkeypatch):
    network = Network()
    signing = private(b'\x01' * 32)
    monkeypatch.setattr(ec, 'generate_private_key', lambda _: signing)
    assert network.transport().send(material()) == 'failed'
    assert not network.lookups and not network.connections


def test_imported_constructor_creates_no_dns_socket_tls_or_clock_side_effect(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail('network or clock invoked during construction')

    monkeypatch.setattr(socket, 'socket', unexpected)
    monkeypatch.setattr(socket, 'getaddrinfo', unexpected)
    monkeypatch.setattr(ssl, 'create_default_context', unexpected)
    transport = WebPushTransport(b'\x01' * 32, 'mailto:push@example.test', (ORIGIN,),
        clock=unexpected, resolver=unexpected)
    assert len(decode(transport.public_key)) == 65


@pytest.mark.parametrize('phase', ['wrap', 'handshake'])
def test_certificate_verification_failure_closes_current_socket_owner(monkeypatch, phase):
    network = Network()
    raw = type('Socket', (), {})()
    raw.closed, raw.peers, raw.names = False, [], []
    raw.settimeout = lambda _: None
    raw.connect = raw.peers.append
    raw.close = lambda: setattr(raw, 'closed', True)
    raw.shutdown = lambda _: None
    wrapped = type('TLSSocket', (), {})()
    wrapped.closed = False
    wrapped.settimeout = lambda _: None
    wrapped.close = lambda: setattr(wrapped, 'closed', True)
    wrapped.shutdown = lambda _: None

    def handshake():
        raise ssl.SSLCertVerificationError('PRIVATE wrong hostname certificate')

    wrapped.do_handshake = handshake

    class Context:
        check_hostname = True
        verify_mode = ssl.CERT_REQUIRED

        def wrap_socket(self, _socket, *, server_hostname, do_handshake_on_connect):
            raw.names.append(server_hostname)
            assert do_handshake_on_connect is False
            if phase == 'wrap':
                raise ssl.SSLCertVerificationError('PRIVATE wrong hostname certificate')
            return wrapped

    monkeypatch.setattr(socket, 'socket', lambda *_: raw)
    monkeypatch.setattr(ssl, 'create_default_context', Context)
    assert network.transport(connection_factory=_PinnedHTTPSConnection).send(material()) == 'failed'
    assert raw.peers == [('8.8.8.8', 443)] and raw.names == [HOST]
    assert raw.closed if phase == 'wrap' else wrapped.closed


@pytest.mark.parametrize('phase', ['connect', 'read'])
def test_deadline_actually_interrupts_registered_socket_in_network_phase(phase, monkeypatch):
    network = Network()
    interrupted = threading.Event()
    raw = type('Socket', (), {})()
    raw.closed = False
    raw.close = lambda: setattr(raw, 'closed', True)
    raw.shutdown = lambda _: interrupted.set()

    class Blocked(Connection):
        def request(self, *args):
            self.deadline.sock = raw
            super().request(*args)
            if phase == 'connect':
                assert interrupted.wait(1)
                raise TimeoutError('PRIVATE socket timeout')

        def getresponse(self):
            assert phase == 'read' and interrupted.wait(1)
            raise TimeoutError('PRIVATE socket timeout')

    def connect(*args, **kwargs):
        result = Blocked(*args, **kwargs)
        network.connections.append(result)
        return result

    started = time.monotonic()
    assert network.transport(connection_factory=connect, timeout_s=0.15).send(material()) == 'failed'
    assert time.monotonic() - started < 1.5
    assert interrupted.is_set() and raw.closed and network.connections[0].closed


@pytest.mark.parametrize('error', [OSError('PRIVATE endpoint'), http.client.HTTPException('PRIVATE response')])
def test_network_error_is_single_failed_attempt_with_owned_resources_closed(error, caplog):
    network = Network()

    class Broken(Connection):
        def getresponse(self):
            raise error

    def connect(*args, **kwargs):
        result = Broken(*args, **kwargs)
        network.connections.append(result)
        return result

    assert network.transport(connection_factory=connect).send(material()) == 'failed'
    assert len(network.connections) == len(network.lookups) == 1 and network.connections[0].closed
    assert 'PRIVATE' not in caplog.text


@pytest.mark.parametrize('phase', ['response', 'connection'])
def test_cleanup_network_error_cannot_change_known_status_or_skip_other_cleanup(phase, caplog):
    network = Network()

    def connect(*args, **kwargs):
        connection = Connection(*args, **kwargs)
        original = connection.response.close if phase == 'response' else connection.close

        def close():
            original()
            raise OSError('PRIVATE cleanup endpoint')

        if phase == 'response':
            connection.response.close = close
        else:
            connection.close = close
        network.connections.append(connection)
        return connection

    assert network.transport(connection_factory=connect).send(material()) == 'accepted'
    assert network.connections[0].closed and network.connections[0].response.closed
    assert 'PRIVATE' not in caplog.text


def test_dns_candidate_budget_and_socket_metadata_are_checked_before_connection():
    bad = [[], addresses(*(['8.8.8.8'] * 33)), [(socket.AF_INET, socket.SOCK_DGRAM, 0, '', ('8.8.8.8', 443))],
        [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 80))],
        [(socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('2001:4860::1', 443, 0, 1))],
        [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('::1', 443))]]
    for answer in bad:
        network = Network()
        assert network.transport(resolver=lambda *_, value=answer, **__: value).send(material()) == 'failed'
        assert not network.connections


def test_default_connection_uses_validated_peer_hostname_verification_and_one_total_deadline(monkeypatch):
    from fleet_core.http_transport import _Deadline
    raw = type('Socket', (), {})()
    raw.timeouts, raw.connected, raw.closed, raw.handshake = [], [], False, False
    raw.settimeout = raw.timeouts.append
    raw.connect = raw.connected.append
    raw.close = lambda: setattr(raw, 'closed', True)
    raw.shutdown = lambda _: None
    raw.do_handshake = lambda: setattr(raw, 'handshake', True)
    creations, wraps = [], []
    monkeypatch.setattr(socket, 'socket', lambda *args: creations.append(args) or raw)
    context = ssl.create_default_context()
    original_wrap = context.wrap_socket

    def wrap(sock, *, server_hostname, do_handshake_on_connect):
        wraps.append((sock, server_hostname, do_handshake_on_connect))
        return raw

    monkeypatch.setattr(context, 'wrap_socket', wrap)
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *_args, **_kwargs: pytest.fail('second DNS lookup'))
    deadline = _Deadline(1)
    try:
        connection = _PinnedHTTPSConnection(HOST, peer=addresses('8.8.8.8')[0], deadline=deadline, context=context)
        connection.connect()
        assert raw.connected == [('8.8.8.8', 443)] and creations == [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)]
        assert wraps == [(raw, HOST, False)] and raw.handshake
        assert context.check_hostname is True and context.verify_mode == ssl.CERT_REQUIRED
        assert all(0 < timeout <= 1 for timeout in raw.timeouts)
        assert raw.timeouts[-1] <= raw.timeouts[0]
        assert original_wrap is not None
    finally:
        deadline.close()
    assert raw.closed


@pytest.mark.parametrize('phase', ['connect', 'headers'])
def test_single_total_deadline_interrupts_slow_network_and_always_closes(phase):
    network = Network()

    class Slow(Connection):
        def request(self, *args):
            super().request(*args)
            if phase == 'connect':
                time.sleep(0.20)

        def getresponse(self):
            if phase == 'headers':
                time.sleep(0.20)
            return super().getresponse()

    def connect(*args, **kwargs):
        result = Slow(*args, **kwargs)
        network.connections.append(result)
        return result

    assert network.transport(connection_factory=connect, timeout_s=0.15).send(material()) == 'failed'
    assert network.connections[0].closed


def test_encrypt_payload_is_single_record_and_has_strict_2048_byte_bound():
    receiver, auth = decode(VECTOR['receiver_public']), decode(VECTOR['auth_secret'])
    body = encrypt_push(b'x' * 2048, receiver, auth)
    assert len(body) == 86 + 2048 + 1 + 16 and recipient_decrypt(body)[0] == b'x' * 2048
    with pytest.raises(NotificationError):
        encrypt_push(b'x' * 2049, receiver, auth)
