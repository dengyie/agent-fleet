"""Production HTTP boundary regressions using disposable loopback peers."""
from __future__ import annotations

import json
import logging
import select
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request

import pytest

from hub.platform.providers.openai_compatible import (
    OpenAICompatibleProvider,
    ProviderError,
    ProviderFactory,
)

REPLY = b'{"choices":[{"message":{"content":"done"}}]}'


def test_absolute_entry_rejects_invalid_and_pre_stopped_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleet_core import http_transport
    from fleet_core.http_transport import HttpRequestCancelled, open_http_absolute

    monkeypatch.setattr(http_transport, "build_opener", lambda *args: pytest.fail("opener built"))
    request = Request("http://127.0.0.1:1/")
    now = time.monotonic_ns()
    class IntSubclass(int):
        pass

    for value in (True, 1.0, -1, 2**63, IntSubclass(now)):
        with pytest.raises(ValueError, match="invalid_http_absolute_deadline"):
            open_http_absolute(request, absolute_deadline_ns=value)

    with pytest.raises(ValueError, match="invalid_http_cancel_event"):
        open_http_absolute(request, absolute_deadline_ns=now + 1_000_000_000, cancel_event=object())

    cancelled = Event()
    cancelled.set()
    with pytest.raises(HttpRequestCancelled, match="http_request_cancelled"):
        open_http_absolute(request, absolute_deadline_ns=now + 1_000_000_000, cancel_event=cancelled)

    with pytest.raises(TimeoutError, match="http_deadline_exceeded"):
        open_http_absolute(request, absolute_deadline_ns=time.monotonic_ns() - 1)

    class EventSubclass(Event):
        pass

    with pytest.raises(ValueError, match='invalid_http_cancel_event'):
        open_http_absolute(request, absolute_deadline_ns=now + 1_000_000_000, cancel_event=EventSubclass())

    expired_and_cancelled = Event()
    expired_and_cancelled.set()
    with pytest.raises(HttpRequestCancelled):
        open_http_absolute(request, absolute_deadline_ns=time.monotonic_ns() - 1,
                           cancel_event=expired_and_cancelled)


def test_absolute_deadline_keeps_nanosecond_precision(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleet_core import http_transport

    now = 2**53
    deadline = http_transport._AbsoluteDeadline(now + 1, None)
    monkeypatch.setattr(http_transport.time, 'monotonic_ns', lambda: now)
    assert deadline.remaining_ns() == 1
    monkeypatch.setattr(http_transport.time, 'monotonic_ns', lambda: now + 1)
    with pytest.raises(TimeoutError, match='http_deadline_exceeded'):
        deadline.remaining_ns()


def test_absolute_http_response_uses_one_fixed_deadline() -> None:
    from fleet_core.http_transport import open_http_absolute

    seen: list[str] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(200)
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'ok')

    event = Event()
    with serve(Target) as origin:
        request = Request(f'http://127.0.0.1:{origin.server_port}/absolute')
        with open_http_absolute(request, absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                                cancel_event=event, use_proxy=False) as response:
            assert response.status == 200
            assert response.read(2) == b'ok'
    assert seen == ['/absolute']
    assert not event.is_set(), 'transport must never mutate the caller Event'


def test_absolute_pre_header_cancel_interrupts_one_request() -> None:
    from fleet_core.http_transport import HttpRequestCancelled, open_http_absolute

    request_seen, peer_closed = Event(), Event()
    count: list[bool] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            count.append(True)
            request_seen.set()
            try:
                self.connection.settimeout(1)
                if self.connection.recv(1) == b'':
                    peer_closed.set()
            except OSError:
                peer_closed.set()

    cancelled = Event()
    errors: list[Exception] = []
    with serve(Target) as origin:
        def run() -> None:
            try:
                open_http_absolute(Request(f'http://127.0.0.1:{origin.server_port}/wait'),
                    absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                    cancel_event=cancelled, use_proxy=False)
            except OSError as exc:
                errors.append(exc)

        caller = Thread(target=run)
        caller.start()
        try:
            assert request_seen.wait(1)
            cancelled.set()
            caller.join(1)
            assert not caller.is_alive()
            assert len(errors) == 1 and isinstance(errors[0], HttpRequestCancelled)
            assert peer_closed.wait(1)
        finally:
            cancelled.set()
            caller.join(1)
    assert len(count) == 1
    assert cancelled.is_set()


@pytest.mark.parametrize('method', ['read', 'read1'])
def test_absolute_body_cancel_is_normalized_and_response_closes(method: str) -> None:
    from fleet_core.http_transport import HttpRequestCancelled, open_http_absolute

    release = Event()
    class Target(QuietHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header('Content-Length', '4')
            self.end_headers()
            release.wait(2)
            try:
                self.wfile.write(b'done')
            except OSError:
                pass

    cancelled = Event()
    with serve(Target) as origin:
        response = open_http_absolute(Request(f'http://127.0.0.1:{origin.server_port}/body'),
            absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
            cancel_event=cancelled, use_proxy=False)
        def cancel() -> None:
            time.sleep(.05)
            cancelled.set()
        setter = Thread(target=cancel)
        setter.start()
        try:
            with pytest.raises(HttpRequestCancelled, match='http_request_cancelled'):
                getattr(response, method)(4)
        finally:
            response.close()
            release.set()
            setter.join(1)
    assert cancelled.is_set()


@pytest.mark.parametrize('status', [301, 302, 303, 307, 308, 503])
def test_absolute_redirect_is_returned_without_following(status: int) -> None:
    from fleet_core.http_transport import open_http_absolute

    followed: list[bool] = []
    attempts: list[int] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            followed.append(True)
            self.reply()
    with serve(Target) as target:
        class Redirect(QuietHandler):
            def do_GET(self) -> None:
                attempts.append(status)
                self.send_response(status)
                self.send_header('Location', f'http://127.0.0.1:{target.server_port}/followed')
                self.end_headers()
        with serve(Redirect) as origin, open_http_absolute(
                Request(f'http://127.0.0.1:{origin.server_port}/redirect'),
                absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000, use_proxy=False) as response:
            assert response.status == status
            assert response.read(10) == b''
    assert followed == [] and attempts == [status]


def test_absolute_dns_inflight_cancel_cannot_dispatch_late(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleet_core import http_transport
    from fleet_core.http_transport import HttpRequestCancelled

    resolver = http_transport._Resolver(capacity=1)
    monkeypatch.setattr(http_transport, '_RESOLVER', resolver)
    entered, release = Event(), Event()
    real_getaddrinfo = socket.getaddrinfo
    dispatched: list[bool] = []

    def stalled(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        release.wait(2)
        return real_getaddrinfo('127.0.0.1', args[1], 0, socket.SOCK_STREAM)

    monkeypatch.setattr(http_transport.socket, 'getaddrinfo', stalled)

    class Target(QuietHandler):
        def do_GET(self) -> None:
            dispatched.append(True)
            self.reply()

    cancelled = Event()
    errors: list[Exception] = []
    with serve(Target) as origin:
        caller = Thread(target=lambda: _run_absolute_dns_call(
            Request(f'http://late-absolute.invalid:{origin.server_port}/'), cancelled, errors,
            time.monotonic_ns() + 2_000_000_000))
        caller.start()
        try:
            assert entered.wait(1)
            cancelled.set()
            caller.join(.5)
            assert not caller.is_alive()
            assert len(errors) == 1 and isinstance(errors[0], HttpRequestCancelled)
            assert dispatched == []
        finally:
            cancelled.set()
            release.set()
            caller.join(1)
            with resolver.condition:
                assert resolver.condition.wait_for(lambda: not resolver.pending, timeout=1)
    assert dispatched == []


def test_absolute_dns_capacity_wait_is_interruptible_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleet_core import http_transport
    from fleet_core.http_transport import HttpRequestCancelled

    resolver = http_transport._Resolver(capacity=1)
    monkeypatch.setattr(http_transport, '_RESOLVER', resolver)
    entered, release, wait_started = Event(), Event(), Event()
    real_getaddrinfo = socket.getaddrinfo
    original_wait = resolver.condition.wait
    wait_intervals: list[float] = []
    calls: list[str] = []

    def tracked_wait(timeout: float | None = None) -> bool:
        wait_started.set()
        if timeout is not None:
            wait_intervals.append(timeout)
        return original_wait(timeout)

    resolver.condition.wait = tracked_wait

    def stalled(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[0])
        entered.set()
        release.wait(2)
        return real_getaddrinfo('127.0.0.1', args[1], 0, socket.SOCK_STREAM)

    monkeypatch.setattr(socket, 'getaddrinfo', stalled)
    completed: list[bool] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            completed.append(True)
            self.reply()

    with serve(Target) as origin:
        first_errors: list[Exception] = []
        first = Thread(target=lambda: _run_absolute_dns_call(
            Request(f'http://dns-first.invalid:{origin.server_port}/'), Event(), first_errors,
            time.monotonic_ns() + 3_000_000_000))
        first.start()
        assert entered.wait(1)

        cancelled = Event()
        second_errors: list[Exception] = []
        second = Thread(target=lambda: _run_absolute_dns_call(
            Request(f'http://dns-second.invalid:{origin.server_port}/'), cancelled, second_errors,
            time.monotonic_ns() + 3_000_000_000))
        second.start()
        try:
            assert wait_started.wait(1)
            cancelled.set()
            second.join(.5)
            assert not second.is_alive()
            assert len(second_errors) == 1 and isinstance(second_errors[0], HttpRequestCancelled)
            assert calls == ['dns-first.invalid']
            assert wait_intervals and max(wait_intervals) <= .05
        finally:
            cancelled.set()
            release.set()
            first.join(1)
            second.join(1)
            with resolver.condition:
                assert resolver.condition.wait_for(lambda: not resolver.pending, timeout=1)
    assert first_errors == [] and completed == [True]


def _run_absolute_dns_call(request: Request, cancelled: Event, errors: list[Exception], deadline_ns: int) -> None:
    from fleet_core.http_transport import open_http_absolute
    try:
        with open_http_absolute(request, absolute_deadline_ns=deadline_ns,
                                cancel_event=cancelled, use_proxy=False):
            pass
    except OSError as exc:
        errors.append(exc)


def test_absolute_tls_handshake_uses_remaining_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleet_core.http_transport import open_http_absolute

    accepted, release = Event(), Event()
    real_getaddrinfo = socket.getaddrinfo

    def delayed(*args: Any, **kwargs: Any) -> Any:
        time.sleep(.12)
        return real_getaddrinfo(*args, **kwargs)

    monkeypatch.setattr('fleet_core.http_transport.socket.getaddrinfo', delayed)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()

        def peer() -> None:
            sock, _ = listener.accept()
            with sock:
                accepted.set()
                release.wait(2)

        peer_thread = Thread(target=peer, daemon=True)
        peer_thread.start()
        start = time.monotonic()
        try:
            with pytest.raises(TimeoutError, match='http_deadline_exceeded'):
                open_http_absolute(Request(f'https://127.0.0.1:{listener.getsockname()[1]}/'),
                    absolute_deadline_ns=time.monotonic_ns() + 350_000_000, use_proxy=False)
            elapsed = time.monotonic() - start
            assert accepted.is_set() and elapsed < .7
        finally:
            release.set()
            peer_thread.join(1)


def test_absolute_tls_handshake_cancel_interrupts_without_sending() -> None:
    from fleet_core.http_transport import HttpRequestCancelled

    accepted, release = Event(), Event()
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()

        def peer() -> None:
            sock, _ = listener.accept()
            with sock:
                accepted.set()
                release.wait(2)

        peer_thread = Thread(target=peer, daemon=True)
        peer_thread.start()
        cancelled = Event()
        errors: list[Exception] = []
        caller = Thread(target=lambda: _run_absolute_dns_call(
            Request(f'https://127.0.0.1:{listener.getsockname()[1]}/'), cancelled, errors,
            time.monotonic_ns() + 2_000_000_000))
        caller.start()
        try:
            assert accepted.wait(1)
            cancelled.set()
            caller.join(1)
            assert not caller.is_alive()
            assert len(errors) == 1 and isinstance(errors[0], HttpRequestCancelled)
        finally:
            cancelled.set()
            release.set()
            caller.join(1)
            peer_thread.join(1)


@pytest.mark.parametrize('phase', ['headers', 'body'])
def test_absolute_trickle_cannot_renew_deadline(phase: str) -> None:
    from fleet_core.http_transport import open_http_absolute

    stop = Event()
    attempts: list[bool] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            attempts.append(True)
            if phase == 'body':
                self.send_response(200)
                self.send_header('Content-Length', '1000')
                self.end_headers()
                chunks = [b'x'] * 100
            else:
                chunks = [b'HTTP/1.1 200 OK\r\nX-Trickle: '] + [b'x'] * 100
            for chunk in chunks:
                try:
                    self.connection.sendall(chunk)
                except OSError:
                    return
                if stop.wait(.025):
                    return

    with serve(Target) as origin:
        start = time.monotonic()
        try:
            with pytest.raises(TimeoutError, match='http_deadline_exceeded'), open_http_absolute(
                    Request(f'http://127.0.0.1:{origin.server_port}/trickle'),
                    absolute_deadline_ns=time.monotonic_ns() + 250_000_000, use_proxy=False) as response:
                response.read(1000)
            assert .15 < time.monotonic() - start < .43
        finally:
            stop.set()
    assert attempts == [True]


def test_absolute_idle_response_close_is_idempotent_and_reclaims_observer() -> None:
    from threading import enumerate as threads

    from fleet_core.http_transport import open_http_absolute

    disconnected = Event()
    class Target(QuietHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header('Content-Length', '100')
            self.end_headers()
            self.connection.settimeout(1)
            if self.connection.recv(1) == b'':
                disconnected.set()

    caller_event = Event()
    with serve(Target) as origin:
        for _ in range(3):
            disconnected.clear()
            response = open_http_absolute(Request(f'http://127.0.0.1:{origin.server_port}/idle'),
                absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                cancel_event=caller_event, use_proxy=False)
            observer = response.deadline._observer
            response.close()
            response.close()
            assert disconnected.wait(.5)
            assert not observer.is_alive()
    assert not caller_event.is_set()
    assert not any(t.name == 'fleet-http-absolute-deadline' for t in threads())


@pytest.mark.parametrize(('trusted', 'hostname'), [(True, 'localhost'), (False, 'localhost'), (True, '127.0.0.1')])
def test_absolute_tls_keeps_certificate_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     trusted: bool, hostname: str) -> None:
    import ssl
    from urllib.error import URLError

    from test_http_transport import tls_server

    from fleet_core.http_transport import open_http_absolute

    seen: list[bool] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            seen.append(True)
            self.reply()

    with tls_server(tmp_path, monkeypatch, Target, trusted=trusted) as origin:
        request = Request(f'https://{hostname}:{origin.server_port}/tls')
        if trusted and hostname == 'localhost':
            with open_http_absolute(request, absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                                    use_proxy=False) as response:
                assert response.read(1000) == REPLY
            assert seen == [True]
        else:
            with pytest.raises(URLError) as caught:
                open_http_absolute(request, absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                                   use_proxy=False)
            assert isinstance(caught.value.reason, ssl.SSLCertVerificationError)
            assert seen == []


@pytest.mark.parametrize('secure', [False, True])
def test_absolute_system_proxy_preserves_origin_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                           secure: bool) -> None:
    from test_http_transport import tls_server

    from fleet_core.http_transport import open_http_absolute

    origin_headers: list[dict[str, str]] = []

    class Target(QuietHandler):
        def do_POST(self) -> None:
            self.drain()
            origin_headers.append(dict(self.headers))
            self.reply()

    target = tls_server(tmp_path, monkeypatch, Target) if secure else serve(Target)
    caller_event = Event()
    with target as origin, _absolute_loopback_proxy(monkeypatch, origin, secure=secure) as proxy:
        scheme = 'https' if secure else 'http'
        request = Request(f'{scheme}://localhost:{origin.server_port}/probe', data=b'{}',
                          headers={'Authorization': 'Bearer fixture'})
        with open_http_absolute(request, absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                                cancel_event=caller_event) as response:
            assert response.status == 200
            assert response.read(1000) == REPLY
        assert not response.deadline._observer.is_alive() and response.deadline.sock is None
        assert len(proxy.requests) == 1
        method, path, headers = proxy.requests[0]
        assert 'Proxy-Authorization' in headers
        if secure:
            assert method == 'CONNECT' and path == f'localhost:{origin.server_port}'
            assert 'Authorization' not in headers
        else:
            assert method == 'POST' and path == request.full_url
            assert headers['Authorization'] == 'Bearer fixture'
    assert len(origin_headers) == 1
    assert origin_headers[0]['Authorization'] == 'Bearer fixture'
    assert 'Proxy-Authorization' not in origin_headers[0]
    assert not caller_event.is_set()


@pytest.mark.parametrize('secure', [False, True])
@pytest.mark.parametrize('status', [302, 503])
def test_absolute_proxy_does_not_redirect_or_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  secure: bool, status: int) -> None:
    from test_http_transport import tls_server

    from fleet_core.http_transport import open_http_absolute

    seen: list[str] = []
    scheme = 'https' if secure else 'http'

    class Target(QuietHandler):
        def do_POST(self) -> None:
            self.drain()
            seen.append(self.path)
            if self.path == '/followed':
                self.reply()
                return
            self.send_response(status)
            self.send_header('Location', f'{scheme}://localhost:{origin.server_port}/followed')
            self.send_header('Content-Length', '0')
            self.end_headers()

        do_GET = do_POST

    target = tls_server(tmp_path, monkeypatch, Target) if secure else serve(Target)
    with target as origin, _absolute_loopback_proxy(monkeypatch, origin, secure=secure) as proxy:
        with open_http_absolute(Request(f'{scheme}://localhost:{origin.server_port}/status', data=b'{}'),
                                absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000) as response:
            assert response.status == status
            assert response.read(10) == b''
        assert len(proxy.requests) == 1
    assert seen == ['/status']


@pytest.mark.parametrize('phase', ['headers', 'body'])
def test_absolute_connect_and_origin_share_one_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       phase: str) -> None:
    from threading import enumerate as threads

    from test_http_transport import tls_server

    from fleet_core.http_transport import open_http_absolute

    release, origin_received = Event(), Event()
    seen: list[str] = []

    class Target(QuietHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            origin_received.set()
            if phase == 'body':
                self.send_response(200)
                self.send_header('Content-Length', str(len(REPLY)))
                self.end_headers()
            if release.wait(.5):
                return
            try:
                if phase == 'headers':
                    self.reply()
                else:
                    self.wfile.write(REPLY)
            except OSError:
                pass

    caller_event = Event()
    with tls_server(tmp_path, monkeypatch, Target) as origin, _absolute_loopback_proxy(
            monkeypatch, origin, secure=True, connect_delay_s=.3) as proxy:
        # A renewed 650 ms budget after CONNECT would allow the 500 ms origin wait.
        started = time.monotonic()
        try:
            with pytest.raises(TimeoutError, match='http_deadline_exceeded'), open_http_absolute(
                    Request(f'https://localhost:{origin.server_port}/budget'),
                    absolute_deadline_ns=time.monotonic_ns() + 650_000_000,
                    cancel_event=caller_event) as response:
                response.read(1000)
            assert origin_received.is_set()
            assert .45 < time.monotonic() - started < 1.1
            assert len(proxy.requests) == 1
        finally:
            release.set()
    assert seen == ['/budget'] and not caller_event.is_set()
    assert not any(thread.name == 'fleet-http-absolute-deadline' for thread in threads())


@pytest.mark.parametrize('phase', ['connect_response', 'tls_handshake'])
def test_absolute_cancel_interrupts_blocked_proxy_tunnel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       phase: str) -> None:
    from threading import enumerate as threads

    from test_http_transport import tls_server

    from fleet_core.http_transport import HttpRequestCancelled, open_http_absolute

    gate, cancelled = Event(), Event()
    seen: list[str] = []
    errors: list[Exception] = []

    class Target(QuietHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.reply()

    connect_gate = gate if phase == 'connect_response' else None
    relay_gate = gate if phase == 'tls_handshake' else None
    with tls_server(tmp_path, monkeypatch, Target) as origin, _absolute_loopback_proxy(
            monkeypatch, origin, secure=True, connect_gate=connect_gate, relay_gate=relay_gate) as proxy:
        def run() -> None:
            try:
                with open_http_absolute(Request(f'https://localhost:{origin.server_port}/cancel'),
                                        absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
                                        cancel_event=cancelled) as response:
                    response.read(1000)
            except OSError as exc:
                errors.append(exc)

        caller = Thread(target=run)
        caller.start()
        try:
            assert proxy.received.wait(1)
            if phase == 'tls_handshake':
                assert proxy.tunnel_opened.wait(1)
                assert proxy.tunnel_data_received.wait(1)
            cancelled.set()
            caller.join(1)
            assert not caller.is_alive()
            assert len(errors) == 1 and isinstance(errors[0], HttpRequestCancelled)
            assert proxy.peer_closed.wait(1)
            assert len(proxy.requests) == 1 and seen == []
        finally:
            cancelled.set()
            gate.set()
            caller.join(1)
    assert seen == [] and cancelled.is_set()
    assert not any(thread.name == 'fleet-http-absolute-deadline' for thread in threads())


@pytest.mark.parametrize(('trusted', 'hostname'), [(False, 'localhost'), (True, '127.0.0.1')])
def test_absolute_connect_still_verifies_target_certificate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          trusted: bool, hostname: str) -> None:
    import ssl
    from urllib.error import URLError

    from test_http_transport import tls_server

    from fleet_core.http_transport import open_http_absolute

    seen: list[str] = []

    class Target(QuietHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.reply()

    with tls_server(tmp_path, monkeypatch, Target, trusted=trusted) as origin, _absolute_loopback_proxy(
            monkeypatch, origin, secure=True) as proxy:
        with pytest.raises(URLError) as caught, open_http_absolute(
                Request(f'https://{hostname}:{origin.server_port}/certificate'),
                absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000):
            pass
        assert isinstance(caught.value.reason, ssl.SSLCertVerificationError)
        assert len(proxy.requests) == 1
        assert proxy.requests[0][:2] == ('CONNECT', f'{hostname}:{origin.server_port}')
    assert seen == []


@pytest.mark.parametrize('failure_stage', ['build', 'open', 'response'])
def test_absolute_open_exception_reclaims_response_and_observer(monkeypatch: pytest.MonkeyPatch,
                                                              failure_stage: str) -> None:
    from fleet_core import http_transport

    response_closed: list[bool] = []
    owners: list[Any] = []
    failure = RuntimeError('fixture construction failure')
    class Reply:
        status = 200
        headers = None
        def close(self) -> None:
            response_closed.append(True)
    class Opener:
        def open(self, *args: Any, **kwargs: Any) -> Reply:
            if failure_stage == 'open':
                raise failure
            return Reply()

    def build(*handlers: Any) -> Opener:
        owners.append(handlers[1].deadline)
        if failure_stage == 'build':
            raise failure
        return Opener()

    monkeypatch.setattr(http_transport, 'build_opener', build)
    if failure_stage == 'response':
        monkeypatch.setattr(http_transport, 'DeadlineResponse', lambda *args: (_ for _ in ()).throw(failure))
    with pytest.raises(RuntimeError) as caught:
        http_transport.open_http_absolute(Request('http://fixture.invalid/'),
            absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000, use_proxy=False)
    assert caught.value is failure
    assert len(owners) == 1 and not owners[0]._observer.is_alive()
    assert owners[0].sock is None
    assert response_closed == ([True] if failure_stage == 'response' else [])


def test_absolute_observer_start_failure_does_not_open_or_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleet_core import http_transport

    failure = RuntimeError('fixture thread start failure')
    monkeypatch.setattr(http_transport.Thread, 'start', lambda self: (_ for _ in ()).throw(failure))
    monkeypatch.setattr(http_transport, 'build_opener', lambda *args: pytest.fail('opener after start failure'))
    with pytest.raises(RuntimeError) as caught:
        http_transport.open_http_absolute(Request('http://fixture.invalid/'),
            absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000, use_proxy=False)
    assert caught.value is failure


def test_absolute_address_policy_failure_happens_before_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    from urllib.error import URLError

    from fleet_core import http_transport

    monkeypatch.setattr(http_transport.socket, 'socket', lambda *args: pytest.fail('socket after policy denial'))
    failure = RuntimeError('fixture policy failure')

    def reject(*args: Any) -> bool:
        raise failure

    with pytest.raises(OSError, match='address_policy_failed') as caught:
        http_transport.open_http_absolute(Request('http://127.0.0.1:1/'),
            absolute_deadline_ns=time.monotonic_ns() + 2_000_000_000,
            use_proxy=False, address_policy=reject)
    assert isinstance(caught.value, URLError)
    assert caught.value.reason.__cause__ is failure


def test_absolute_close_failure_still_reclaims_owner_and_is_idempotent() -> None:
    from fleet_core.http_transport import DeadlineResponse, _AbsoluteDeadline

    closes: list[bool] = []
    class Reply:
        status = 200
        headers = None
        def close(self) -> None:
            closes.append(True)
            raise OSError('fixture response close failure')

    owner = _AbsoluteDeadline(time.monotonic_ns() + 2_000_000_000, None)
    owner.start()
    response = DeadlineResponse(Reply(), owner)
    with pytest.raises(OSError, match='fixture response close failure'):
        response.close()
    response.close()
    assert closes == [True] and not owner._observer.is_alive() and owner.sock is None


def test_absolute_tls_registers_wrapped_socket_before_handshake() -> None:
    from fleet_core.http_transport import _AbsoluteDeadline

    cancelled = Event()
    owner = _AbsoluteDeadline(time.monotonic_ns() + 2_000_000_000, cancelled)
    interrupted = Event()
    operations: list[str] = []
    class Wrapped:
        def settimeout(self, value: float) -> None:
            assert owner.sock is self
        def do_handshake(self) -> None:
            assert owner.sock is self
            cancelled.set()
            assert interrupted.wait(1)
            raise OSError('handshake interrupted')
        def shutdown(self, mode: int) -> None:
            operations.append('wrapped-shutdown')
            interrupted.set()
        def close(self) -> None:
            operations.append('wrapped-close')
    wrapped = Wrapped()
    class Context:
        def wrap_socket(self, raw: Any, **kwargs: Any) -> Wrapped:
            assert kwargs['do_handshake_on_connect'] is False
            return wrapped

    owner.start()
    try:
        with pytest.raises(OSError, match='handshake interrupted'):
            owner.wrap_tls(object(), Context(), 'fixture.invalid')
    finally:
        owner.close()
    assert operations == ['wrapped-shutdown', 'wrapped-close']


def test_absolute_close_expiry_race_cannot_deadlock() -> None:
    from fleet_core.http_transport import DeadlineResponse, _AbsoluteDeadline

    entered_shutdown, release_shutdown = Event(), Event()
    closed: list[bool] = []
    class Sock:
        def shutdown(self, how: int) -> None:
            entered_shutdown.set()
            assert release_shutdown.wait(1)
        def close(self) -> None:
            closed.append(True)
    class Reply:
        status = 200
        headers = None
        def close(self) -> None:
            pass

    owner = _AbsoluteDeadline(time.monotonic_ns() + 80_000_000, None)
    owner.sock = Sock()
    owner.start()
    response = DeadlineResponse(Reply(), owner)
    assert entered_shutdown.wait(1)
    closer = Thread(target=response.close)
    closer.start()
    release_shutdown.set()
    closer.join(1)
    assert not closer.is_alive() and not owner._observer.is_alive() and closed == [True]


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        return

    def drain(self) -> None:
        self.rfile.read(int(self.headers.get('Content-Length', '0')))

    def reply(self) -> None:
        self.send_response(200)
        self.send_header('Content-Length', str(len(REPLY)))
        self.end_headers()
        self.wfile.write(REPLY)


@contextmanager
def serve(handler: type[BaseHTTPRequestHandler]) -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


@dataclass
class _LoopbackProxy:
    requests: list[tuple[str, str, dict[str, str]]]
    received: Event
    tunnel_opened: Event
    tunnel_data_received: Event
    peer_closed: Event


@contextmanager
def _absolute_loopback_proxy(monkeypatch: pytest.MonkeyPatch, origin: ThreadingHTTPServer, *,
                             secure: bool, connect_delay_s: float = 0,
                             connect_gate: Event | None = None,
                             relay_gate: Event | None = None) -> Iterator[_LoopbackProxy]:
    """Forward actual loopback HTTP or CONNECT bytes, with controllable stalls."""
    state = _LoopbackProxy([], Event(), Event(), Event(), Event())
    stop = Event()

    class Proxy(QuietHandler):
        def record(self) -> None:
            state.requests.append((self.command, self.path, dict(self.headers)))
            state.received.set()

        def wait_gate(self, gate: Event | None, *, data_received: Event | None = None) -> bytes | None:
            buffered = bytearray()
            while gate is not None and not gate.is_set():
                if stop.is_set():
                    return None
                ready, _, _ = select.select([self.connection], [], [], .02)
                if ready:
                    data = self.connection.recv(8192)
                    if not data:
                        state.peer_closed.set()
                        return None
                    buffered.extend(data)
                    if data_received is not None:
                        data_received.set()
            return bytes(buffered)

        def do_GET(self) -> None:
            self.record()
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            target = urlsplit(self.path)
            path = target.path or '/'
            if target.query:
                path += '?' + target.query
            headers = {key: value for key, value in self.headers.items()
                       if key.lower() != 'proxy-authorization'}
            upstream = HTTPConnection('127.0.0.1', origin.server_port, timeout=2)
            try:
                upstream.request(self.command, path, body=body, headers=headers)
                response = upstream.getresponse()
                payload = response.read()
                self.send_response(response.status)
                for key, value in response.getheaders():
                    if key.lower() not in {'connection', 'content-length', 'transfer-encoding'}:
                        self.send_header(key, value)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (OSError, HTTPException):
                return
            finally:
                upstream.close()

        do_POST = do_GET

        def do_CONNECT(self) -> None:
            self.record()
            try:
                pending = self.wait_gate(connect_gate)
                if pending is None or stop.wait(connect_delay_s):
                    return
                with socket.create_connection(('127.0.0.1', origin.server_port), timeout=2) as upstream:
                    self.send_response(200)
                    self.end_headers()
                    state.tunnel_opened.set()
                    buffered = self.wait_gate(relay_gate, data_received=state.tunnel_data_received)
                    if buffered is None:
                        return
                    if pending or buffered:
                        upstream.sendall(pending + buffered)
                    peers = [self.connection, upstream]
                    while not stop.is_set():
                        ready, _, _ = select.select(peers, [], [], .02)
                        for peer in ready:
                            data = peer.recv(8192)
                            if not data:
                                if peer is self.connection:
                                    state.peer_closed.set()
                                return
                            (upstream if peer is self.connection else self.connection).sendall(data)
            except OSError:
                return

    with serve(Proxy) as server:
        scheme = 'https' if secure else 'http'
        monkeypatch.setenv(f'{scheme}_proxy',
                           f'http://proxy-user:proxy-password@127.0.0.1:{server.server_port}')
        monkeypatch.setenv('no_proxy', '')
        monkeypatch.delenv('NO_PROXY', raising=False)
        try:
            yield state
        finally:
            stop.set()


def provider(server: ThreadingHTTPServer, **kwargs: Any) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(model='fixture', api_key='private-boundary-sentinel',
        endpoint=f'http://127.0.0.1:{server.server_port}/v1/chat/completions',
        allow_network=True, timeout_s=1, **kwargs)


def test_real_http_short_deltas_publish_before_next_read(monkeypatch) -> None:
    from types import SimpleNamespace

    from hub.platform.providers import observation
    monkeypatch.setattr(observation, 'time', SimpleNamespace(monotonic=lambda: 0.0))
    seen = [Event(), Event()]
    observed, acknowledged = [], []
    class Peer(QuietHandler):
        def do_POST(self) -> None:
            self.drain()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for index, text in enumerate(('first', 'second')):
                self.wfile.write(('data: ' + json.dumps({
                    'choices': [{'delta': {'content': text}}]}) + '\n\n').encode())
                self.wfile.flush()
                acknowledged.append(seen[index].wait(2))
                if not acknowledged[-1]:
                    return
            self.wfile.write(b'data: [DONE]\n\n')
            self.wfile.flush()
    def observe(kind, data):
        if kind == 'assistant_text_delta':
            observed.append(data['text'])
            seen[len(observed) - 1].set()
    with serve(Peer) as server:
        p = OpenAICompatibleProvider(model='fixture', api_key='fixture',
            endpoint=f'http://127.0.0.1:{server.server_port}/v1/chat/completions',
            allow_network=True, timeout_s=3, stream=True)
        assert p.complete([], [], request_observer=observe).text == 'firstsecond'
    assert acknowledged == [True, True]
    assert observed == ['first', 'second']


def test_real_http_retry_retains_each_gateway_request_id() -> None:
    events, attempts = [], []
    class Peer(QuietHandler):
        def do_POST(self) -> None:
            self.drain()
            attempts.append(self.headers.get('X-Oneapi-Request-Id'))
            self.send_response(503 if len(attempts) == 1 else 200)
            self.send_header('X-Oneapi-Request-Id', f'gateway-{len(attempts)}')
            self.send_header('X-Upstream-Request-Id', f'upstream-{len(attempts)}')
            self.send_header('Set-Cookie', 'private-response-cookie')
            body = b'{}' if len(attempts) == 1 else REPLY
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    with serve(Peer) as server:
        result = provider(server, max_retries=1, sleeper=lambda _: None).complete([], [],
            request_observer=lambda kind, data: events.append((kind, data)))
    finished = [data for kind, data in events if kind == 'provider_request_finished']
    assert [item.get('gateway_request_id') for item in finished] == ['gateway-1', 'gateway-2']
    assert [item.get('upstream_request_id') for item in finished] == ['upstream-1', 'upstream-2']
    assert [item['http_status'] for item in finished] == [503, 200]
    assert result.metadata['gateway_request_id'] == 'gateway-2'
    assert attempts == [None, None], 'response identifiers must not pin later requests'
    assert 'private-response-cookie' not in json.dumps(events)


def test_error_body_timeout_keeps_received_request_ids(monkeypatch) -> None:
    from hub.platform.providers import openai_compatible as adapter
    events, closed = [], []
    class SlowError:
        status = 503
        headers = {'X-Oneapi-Request-Id': 'gateway-error-body',
                   'X-Upstream-Request-Id': 'upstream-error-body'}
        def read(self, size):
            raise TimeoutError('private read detail')
        def close(self):
            closed.append(True)
    monkeypatch.setattr(adapter, 'open_http', lambda *args, **kwargs: SlowError())
    p = OpenAICompatibleProvider(model='fixture', api_key='private-boundary-sentinel',
        endpoint='http://fixture', allow_network=True, max_retries=0)
    with pytest.raises(ProviderError) as caught:
        p.complete([], [], request_observer=lambda kind, data: events.append((kind, data)))
    assert caught.value.diagnostic()['gateway_request_id'] == 'gateway-error-body'
    assert events[-1][1]['upstream_request_id'] == 'upstream-error-body'
    assert events[-1][1]['http_status'] == 503 and closed == [True]
    assert len(events) == 2, 'no retry is configured for this correlation check'
    assert 'private read detail' not in json.dumps(events)


@pytest.mark.parametrize('failure', [TimeoutError('private-body-failure'),
    OSError('private-body-failure'), HTTPException('private-body-failure')],
    ids=['timeout', 'connection', 'http-body'])
def test_rejected_http_body_failure_still_retries_transient_status(monkeypatch, failure) -> None:
    from hub.platform.providers import openai_compatible as adapter
    events, closed, calls, waits = [], [], [], []
    class Reply:
        def __init__(self, status, index):
            self.status, self.index = status, index
            self.headers = {'X-Oneapi-Request-Id': f'gateway-{index}'}
        def read(self, size):
            raise failure
        def close(self):
            closed.append(self.index)
    class Body:
        def __init__(self):
            self.sent = False
        def read1(self, size):
            if self.sent:
                return b''
            self.sent = True
            return REPLY
        def close(self):
            closed.append(2)
        status = 200
        headers = {'X-Oneapi-Request-Id': 'gateway-2'}
    def send(*args, **kwargs):
        calls.append(True)
        return Reply(503, 1) if len(calls) == 1 else Body()
    monkeypatch.setattr(adapter, 'open_http', send)
    p = OpenAICompatibleProvider(model='fixture', api_key='private-boundary-sentinel',
        endpoint='http://fixture', allow_network=True, max_retries=1, sleeper=waits.append)
    assert p.complete([], [], request_observer=lambda k, d: events.append((k, d))).text == 'done'
    finished = [data for kind, data in events if kind == 'provider_request_finished']
    assert [data['http_status'] for data in finished] == [503, 200]
    assert [data['status'] for data in finished] == ['failed', 'succeeded']
    assert finished[0]['provider_error'] == 'transient_http' and finished[0]['retryable'] is True
    assert [data['gateway_request_id'] for data in finished] == ['gateway-1', 'gateway-2']
    assert len(calls) == 2 and closed == [1, 2] and waits == [.1]
    assert 'private-body-failure' not in json.dumps(events)


@pytest.mark.parametrize(('status', 'code', 'retryable'), [
    (400, 'request_rejected', False), (401, 'auth_error', False), (403, 'auth_error', False),
    (429, 'rate_limit', True), (503, 'transient_http', True)])
def test_rejected_http_body_failure_keeps_status_classification_and_cause(monkeypatch, status, code, retryable) -> None:
    from hub.platform.providers import openai_compatible as adapter
    failure = TimeoutError('private-body-failure')
    closed = []
    class Rejected:
        headers = {'X-Oneapi-Request-Id': 'gateway-rejected'}
        def read(self, size):
            raise failure
        def close(self):
            closed.append(True)
    reply = Rejected()
    reply.status = status
    monkeypatch.setattr(adapter, 'open_http', lambda *args, **kwargs: reply)
    p = OpenAICompatibleProvider(model='fixture', api_key='fixture', endpoint='http://fixture',
        allow_network=True, max_retries=0)
    with pytest.raises(ProviderError) as caught:
        p.complete([], [])
    assert caught.value.code == code and caught.value.retryable is retryable
    assert caught.value.status == status and caught.value.__cause__ is failure
    assert caught.value.diagnostic()['gateway_request_id'] == 'gateway-rejected'
    assert closed == [True]


@pytest.mark.parametrize('status', [429, 503])
def test_real_http_retries_after_rejection_body_deadline(status) -> None:
    attempts, observed, stop = [], [], Event()
    class Peer(QuietHandler):
        def do_POST(self):
            self.drain()
            attempts.append(True)
            if len(attempts) > 1:
                self.reply()
                return
            self.send_response(status)
            self.send_header('X-Oneapi-Request-Id', 'gateway-body-deadline')
            self.send_header('Content-Length', '100')
            self.end_headers()
            self.wfile.write(b'{')
            self.wfile.flush()
            stop.wait(3)
    with serve(Peer) as server:
        try:
            assert provider(server, max_retries=1, sleeper=lambda _: None).complete([], [],
                request_observer=lambda k, d: observed.append((k, d))).text == 'done'
        finally:
            stop.set()
    finished = [d for k, d in observed if k == 'provider_request_finished']
    assert [d['http_status'] for d in finished] == [status, 200]
    assert finished[0]['gateway_request_id'] == 'gateway-body-deadline'
    assert len(attempts) == 2


def test_real_http_stream_error_does_not_commit_a_partial_tool() -> None:
    attempts, observed = [], []
    class Peer(QuietHandler):
        def do_POST(self):
            self.drain()
            attempts.append(True)
            body = (b'data: {"choices":[{"delta":{"content":"partial","tool_calls":[{"index":0,'
                b'"function":{"name":"workspace_list","arguments":"{}"}}]}}]}\n\n'
                b'data: {"error":{"message":"private-stream-error"}}\n\ndata: [DONE]\n\n')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('X-Oneapi-Request-Id', 'gateway-stream-error')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    with serve(Peer) as server:
        with pytest.raises(ProviderError, match='provider_stream_error'):
            provider(server, stream=True, max_retries=3).complete([], [{'name': 'workspace.list'}],
                request_observer=lambda k, d: observed.append((k, d)))
    assert len(attempts) == 1 and observed[-1][1]['status'] == 'unknown'
    assert observed[-1][1]['gateway_request_id'] == 'gateway-stream-error'
    assert ''.join(d['text'] for k, d in observed if k == 'assistant_text_delta') == 'partial'
    assert 'private-stream-error' not in json.dumps(observed)


@pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
def test_redirect_never_forwards_credentials_or_replays(status: int) -> None:
    destinations: list[str | None] = []
    attempts: list[bool] = []
    events: list[dict[str, Any]] = []
    class Target(QuietHandler):
        def do_GET(self) -> None:
            destinations.append(self.headers.get('Authorization'))
            self.reply()
        def do_POST(self) -> None:
            self.drain()
            self.do_GET()
    with serve(Target) as target:
        class Redirect(QuietHandler):
            def do_POST(self) -> None:
                self.drain()
                attempts.append(True)
                self.send_response(status)
                self.send_header('Location', f'http://localhost:{target.server_port}/untrusted')
                self.send_header('Content-Length', '0')
                self.end_headers()
        with serve(Redirect) as origin:
            with pytest.raises(ProviderError) as caught:
                provider(origin, max_retries=2, sleeper=lambda _: None).complete([], [],
                    request_observer=lambda kind, data: events.append(data))
    assert destinations == [] and len(attempts) == 1
    assert caught.value.code == 'redirect_rejected' and not caught.value.retryable
    assert len(events) == 2 and events[-1]['http_status'] == status
    assert 'private-boundary-sentinel' not in json.dumps(events)


def test_chunked_done_finishes_before_http_eof_and_closes_socket() -> None:
    disconnected = Event()
    class Done(QuietHandler):
        protocol_version = 'HTTP/1.1'
        def do_POST(self) -> None:
            self.drain()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            raw = b'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            self.wfile.write(f'{len(raw):x}\r\n'.encode() + raw + b'\r\n')
            self.wfile.flush()
            self.connection.settimeout(2)
            if self.connection.recv(1) == b'':
                disconnected.set()
    with serve(Done) as origin:
        start = time.monotonic()
        assert provider(origin, stream=True).complete([], []).text == 'done'
        assert time.monotonic() - start < .75
        assert disconnected.wait(.5)


def test_real_http_stream_observes_thinking_and_text_before_next_chunk() -> None:
    thinking, text_seen = Event(), Event()
    stages = []
    class Streaming(QuietHandler):
        protocol_version = 'HTTP/1.1'
        def do_POST(self) -> None:
            self.drain()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            def send(delta):
                raw = ('data: ' + json.dumps({'choices': [{'delta': delta}]}) + '\n\n').encode()
                self.wfile.write(f'{len(raw):x}\r\n'.encode() + raw + b'\r\n')
                self.wfile.flush()
            send({'reasoning_content': 'raw-reasoning-http-sentinel'})
            stages.append(thinking.wait(.5))
            send({'content': 'first'})
            stages.append(text_seen.wait(.5))
            raw = b'data: {"choices":[{"delta":{"content":" second"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            self.wfile.write(f'{len(raw):x}\r\n'.encode() + raw + b'\r\n0\r\n\r\n')
            self.wfile.flush()
    observed = []
    def observe(kind, data):
        observed.append((kind, data))
        if kind == 'assistant_activity' and data['phase'] == 'thinking': thinking.set()
        if kind == 'assistant_text_delta': text_seen.set()
    with serve(Streaming) as origin:
        assert provider(origin, stream=True).complete([], [], request_observer=observe).text == 'first second'
    assert stages == [True, True], 'a later upstream chunk must not be needed to flush the first phase/text'
    assert 'raw-reasoning-http-sentinel' not in json.dumps(observed)


@pytest.mark.parametrize('stage', ['headers', 'body'])
def test_trickle_is_bounded_by_configured_attempt_deadlines(stage: str) -> None:
    stop = Event()
    attempts: list[bool] = []
    events: list[dict[str, Any]] = []
    class Trickle(QuietHandler):
        def do_POST(self) -> None:
            self.drain()
            attempts.append(True)
            raw = REPLY
            if stage == 'headers':
                raw = b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(REPLY)).encode() + b'\r\n\r\n' + REPLY
            else:
                self.send_response(200)
                self.send_header('Content-Length', str(len(REPLY)))
                self.end_headers()
            try:
                for offset in range(0, len(raw), 4):
                    self.wfile.write(raw[offset:offset + 4])
                    self.wfile.flush()
                    if stop.wait(.15):
                        return
            except OSError:
                return  # The deadline deliberately closes this peer.
    with serve(Trickle) as origin:
        start = time.monotonic()
        try:
            with pytest.raises(ProviderError) as caught:
                provider(origin, max_retries=2, sleeper=lambda _: None).complete([], [],
                    request_observer=lambda kind, data: events.append(data))
            assert caught.value.code == 'timeout'
            assert time.monotonic() - start < 4.5
            assert len(attempts) == 3
            assert len([e for e in events if e.get('status') == 'unknown']) == 3
            assert events[-1]['status'] == 'unknown'
        finally:
            stop.set()


def test_worker_secret_failure_retains_safe_cause_chain(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from test_request_metadata_api import OWNER, setup
    app, _, client, _, run = setup(tmp_path)
    class BrokenBroker:
        def resolve(self, secret_ref: str) -> str | None:
            raise OSError('private-boundary-sentinel')
    worker = app.extensions['fleet']['services']['platform_worker']
    worker.provider_factory = ProviderFactory(secret_broker=BrokenBroker())
    with caplog.at_level(logging.WARNING):
        assert worker.run_once(OWNER)['state'] == 'failed'
    records = [json.loads(r.message) for r in caplog.records if r.name == 'hub.application.run_worker_service']
    failure = next(r for r in records if r['event'] == 'platform_run_failure')
    assert failure['exception_chain'] == ['RuntimeError', 'ProviderUnavailable', 'OSError']
    assert any(frame['function'] == 'resolve' for frame in failure['frames'])
    result = client.get(f"/api/platform/v1/runs/{run['run_id']}").get_json()
    events = client.get(f"/api/platform/v1/runs/{run['run_id']}/events").get_json()
    assert 'private-boundary-sentinel' not in caplog.text + json.dumps(result) + json.dumps(events)


@pytest.mark.parametrize('max_retries', [0, 1])
def test_request_timeout_releases_scheduler_slot_and_next_run_executes(tmp_path: Path, max_retries) -> None:
    from threading import enumerate as threads

    from test_platform_run_scheduler import OWNER_A, _queued, _scheduler

    from hub.infrastructure.platform_db import PlatformRepository
    stop = Event()
    attempts: list[bool] = []
    class Trickle(QuietHandler):
        def do_POST(self) -> None:
            self.drain()
            attempts.append(True)
            if len(attempts) > max_retries + 1:
                self.reply()
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(REPLY)))
            self.end_headers()
            try:
                for byte in REPLY:
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    if stop.wait(.15):
                        return
            except OSError:
                return
    with serve(Trickle) as origin:
        repo = PlatformRepository(tmp_path / 'platform.db')
        repo.init()
        _queued(repo, OWNER_A, 'run-slow', 'home', tmp_path / 'work')
        scheduler = _scheduler(repo, provider_factory=lambda profile: provider(origin, max_retries=max_retries))
        try:
            start = time.monotonic()
            assert scheduler.run_once()[0]['state'] == 'unknown'
            assert time.monotonic() - start < 1.6 * (max_retries + 1)
            _queued(repo, OWNER_A, 'run-next', 'home', tmp_path / 'work')
            assert scheduler.run_once()[0]['state'] == 'succeeded'
            assert len(attempts) == max_retries + 2
        finally:
            stop.set()
            if scheduler._pool is not None:
                scheduler._pool.shutdown(wait=True)
    assert not any(t.name in ('fleet-http-deadline', 'platform-run-heartbeat') or t.name.startswith('run-lease-') for t in threads())
