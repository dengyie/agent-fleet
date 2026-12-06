"""Stdlib HTTP with one deadline, explicit ownership and no redirects/replay."""
from __future__ import annotations

import http.client
import socket
import ssl
import time
from collections.abc import Callable
from threading import TIMEOUT_MAX, Condition, Event, Lock, Thread, Timer, current_thread
from types import TracebackType
from typing import Any
from urllib.error import URLError
from urllib.request import (
    HTTPErrorProcessor,
    HTTPHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

AddressInfo = tuple[int, int, int, str, tuple[Any, ...]]
AddressPolicy = Callable[[str, int, tuple[Any, ...]], bool]


class HttpRequestCancelled(OSError):
    """The caller's shared HTTP cancellation Event was observed."""


def _remaining(deadline: float) -> float:
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise TimeoutError('http_deadline_exceeded')
    return budget


class _Lookup:
    def __init__(self) -> None:
        self.done = Event()
        self.result: list[AddressInfo] = []
        self.error: Exception | None = None


class _Resolver:
    """Bound stuck libc lookups globally; abandoned work can only resolve DNS."""

    def __init__(self, capacity: int = 8) -> None:
        self.capacity = capacity
        self.pending: dict[tuple[str, int], _Lookup] = {}
        self.condition = Condition()

    def resolve(self, address: tuple[str, int], deadline: float) -> list[AddressInfo]:
        with self.condition:
            while address not in self.pending and len(self.pending) >= self.capacity:
                self.condition.wait(_remaining(deadline))
            _remaining(deadline)
            lookup = self.pending.get(address)
            if lookup is None:
                lookup = _Lookup()
                self.pending[address] = lookup
                thread = Thread(target=self._resolve, args=(address, lookup), name='fleet-http-dns', daemon=True)
                try:
                    thread.start()
                except Exception:
                    del self.pending[address]
                    self.condition.notify_all()
                    raise
        if not lookup.done.wait(_remaining(deadline)):
            raise TimeoutError('http_deadline_exceeded')
        _remaining(deadline)
        if lookup.error is not None:
            raise lookup.error
        return lookup.result

    def resolve_absolute(self, address: tuple[str, int], deadline: _AbsoluteDeadline) -> list[AddressInfo]:
        """Wait for shared DNS work without giving it a new time budget."""
        with self.condition:
            while address not in self.pending and len(self.pending) >= self.capacity:
                wait_s = min(deadline.remaining(), 0.05)
                self.condition.wait(wait_s)
                deadline.remaining()
            deadline.remaining()
            lookup = self.pending.get(address)
            if lookup is None:
                deadline.remaining()
                lookup = _Lookup()
                self.pending[address] = lookup
                thread = Thread(target=self._resolve, args=(address, lookup), name='fleet-http-dns', daemon=True)
                try:
                    thread.start()
                except Exception:
                    del self.pending[address]
                    self.condition.notify_all()
                    raise
            else:
                deadline.remaining()
        while not lookup.done.is_set():
            wait_s = min(deadline.remaining(), 0.05)
            lookup.done.wait(wait_s)
            deadline.remaining()
        deadline.remaining()
        if lookup.error is not None:
            raise lookup.error
        return lookup.result

    def _resolve(self, address: tuple[str, int], lookup: _Lookup) -> None:
        try:
            lookup.result = socket.getaddrinfo(*address, 0, socket.SOCK_STREAM)
        except Exception as exc:
            lookup.error = exc
        finally:
            with self.condition:
                del self.pending[address]
                lookup.done.set()
                self.condition.notify_all()


_RESOLVER = _Resolver()


class _Deadline:
    def __init__(self, timeout_s: float, *, address_policy: AddressPolicy | None = None) -> None:
        self.expires = time.monotonic() + timeout_s
        self.lock = Lock()
        self.sock: socket.socket | None = None
        self.address_policy = address_policy
        self.timer = Timer(self.remaining(), self._interrupt)
        self.timer.name = 'fleet-http-deadline'
        self.timer.daemon = True
        self.timer.start()

    def remaining(self) -> float:
        return _remaining(self.expires)

    def _resolve(self, address: tuple[str, int]) -> list[AddressInfo]:
        return _RESOLVER.resolve(address, self.expires)

    def _interrupt(self) -> None:
        with self.lock:
            if self.sock is not None:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    # The peer/HTTP parser may already have closed the socket.
                    return

    def connect(self, address: tuple[str, int], timeout: float,
                source_address: tuple[str, int] | None = None) -> socket.socket:
        last_error = OSError('no resolved addresses')
        for family, socktype, proto, _, sockaddr in self._resolve(address):
            self.remaining()
            if self.address_policy is not None:
                try:
                    allowed = self.address_policy(address[0], family, sockaddr)
                except Exception as exc:
                    raise OSError("address_policy_failed") from exc
                if allowed is not True:
                    last_error = OSError("address_forbidden")
                    continue
            sock = socket.socket(family, socktype, proto)
            try:
                with self.lock:
                    sock.settimeout(self.remaining())
                    self.sock = sock
                if source_address:
                    sock.bind(source_address)
                sock.connect(sockaddr)
                sock.settimeout(self.remaining())
                return sock
            except OSError as exc:
                last_error = exc
                with self.lock:
                    if self.sock is sock:
                        self.sock = None
                sock.close()
        self.remaining()
        raise last_error

    def wrap_tls(self, sock: socket.socket, context: ssl.SSLContext, hostname: str) -> ssl.SSLSocket:
        # wrap_socket detaches the raw fd. Register its new owner before any
        # blocking handshake, so deadline expiry always interrupts the live fd.
        with self.lock:
            self.remaining()
            wrapped = context.wrap_socket(sock, server_hostname=hostname, do_handshake_on_connect=False)
            self.sock = wrapped
            wrapped.settimeout(self.remaining())
        wrapped.do_handshake()
        self.remaining()
        return wrapped

    def close(self) -> None:
        self.timer.cancel()
        self.timer.join()
        with self.lock:
            if self.sock is not None:
                self.sock.close()
                self.sock = None


class _AbsoluteDeadline:
    """Own a fixed caller deadline, cancellation Event and active socket."""

    def __init__(self, absolute_deadline_ns: int, cancel_event: Event | None,
                 *, address_policy: AddressPolicy | None = None) -> None:
        self.absolute_deadline_ns = absolute_deadline_ns
        self.cancel_event = cancel_event
        self.address_policy = address_policy
        self.lock = Lock()
        self.sock: socket.socket | None = None
        self._stop = Event()
        self._started = False
        self._observer = Thread(target=self._observe, name='fleet-http-absolute-deadline', daemon=True)

    def remaining_ns(self) -> int:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise HttpRequestCancelled('http_request_cancelled')
        remaining_ns = self.absolute_deadline_ns - time.monotonic_ns()
        if remaining_ns <= 0:
            raise TimeoutError('http_deadline_exceeded')
        return remaining_ns

    def remaining(self) -> float:
        # Keep all decisions in integer nanoseconds; convert only for APIs that
        # accept float seconds. TIMEOUT_MAX avoids platform overflow for an
        # otherwise valid, very distant int64 deadline.
        return min(self.remaining_ns() / 1_000_000_000, TIMEOUT_MAX)

    def check(self) -> None:
        self.remaining_ns()

    def start(self) -> None:
        self.remaining_ns()
        try:
            self._observer.start()
        finally:
            # If startup fails after native thread creation, cleanup must still
            # stop and join the observer. Normal stdlib failures happen before it.
            self._started = self._observer.ident is not None

    def _observe(self) -> None:
        while not self._stop.is_set():
            try:
                remaining = self.remaining()
            except (HttpRequestCancelled, TimeoutError):
                self._interrupt()
                return
            if self._stop.wait(min(remaining, 0.05)):
                return

    def _interrupt(self) -> None:
        with self.lock:
            if self.sock is not None:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    # Close/peer shutdown may race with the observer.
                    pass

    def _resolve(self, address: tuple[str, int]) -> list[AddressInfo]:
        return _RESOLVER.resolve_absolute(address, self)

    def connect(self, address: tuple[str, int], timeout: float,
                source_address: tuple[str, int] | None = None) -> socket.socket:
        last_error = OSError('no resolved addresses')
        for family, socktype, proto, _, sockaddr in self._resolve(address):
            self.remaining_ns()
            if self.address_policy is not None:
                try:
                    allowed = self.address_policy(address[0], family, sockaddr)
                except Exception as exc:
                    self.remaining_ns()
                    raise OSError('address_policy_failed') from exc
                self.remaining_ns()
                if allowed is not True:
                    last_error = OSError('address_forbidden')
                    continue
            self.remaining_ns()
            sock = socket.socket(family, socktype, proto)
            try:
                with self.lock:
                    self.remaining_ns()
                    self.sock = sock
                    sock.settimeout(self.remaining())
                self.remaining_ns()
                if source_address:
                    sock.bind(source_address)
                sock.connect(sockaddr)
                sock.settimeout(self.remaining())
                return sock
            except BaseException as exc:
                with self.lock:
                    if self.sock is sock:
                        self.sock = None
                try:
                    sock.close()
                except OSError:
                    pass
                self.remaining_ns()
                if not isinstance(exc, OSError):
                    raise
                last_error = exc
        self.remaining_ns()
        raise last_error

    def wrap_tls(self, sock: socket.socket, context: ssl.SSLContext, hostname: str) -> ssl.SSLSocket:
        # wrap_socket detaches the raw descriptor. Swap ownership before the
        # blocking handshake so the observer always interrupts the live socket.
        with self.lock:
            self.remaining_ns()
            wrapped = context.wrap_socket(sock, server_hostname=hostname, do_handshake_on_connect=False)
            self.sock = wrapped
            wrapped.settimeout(self.remaining())
        wrapped.do_handshake()
        self.remaining_ns()
        return wrapped

    def close(self) -> None:
        self._stop.set()
        if self._started and self._observer is not current_thread():
            self._observer.join()
        with self.lock:
            sock, self.sock = self.sock, None
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


_TransportDeadline = _Deadline | _AbsoluteDeadline


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, *, deadline: _TransportDeadline, **kwargs: Any) -> None:
        super().__init__(host, **kwargs)
        self._create_connection = deadline.connect


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, *, deadline: _TransportDeadline, **kwargs: Any) -> None:
        super().__init__(host, **kwargs)
        self._create_connection = deadline.connect
        self.deadline = deadline

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)  # Includes a configured proxy CONNECT.
        self.sock = self.deadline.wrap_tls(self.sock, self._context, self._tunnel_host or self.host)


class _HTTPHandler(HTTPHandler):
    def __init__(self, deadline: _TransportDeadline) -> None:
        super().__init__()
        self.deadline = deadline

    def http_open(self, request: Request) -> http.client.HTTPResponse:
        return self.do_open(lambda host, **kw: _HTTPConnection(host, deadline=self.deadline, **kw), request)


class _HTTPSHandler(HTTPSHandler):
    def __init__(self, deadline: _TransportDeadline) -> None:
        super().__init__()
        self.deadline = deadline

    def https_open(self, request: Request) -> http.client.HTTPResponse:
        return self.do_open(lambda host, **kw: _HTTPSConnection(host, deadline=self.deadline, **kw), request)


class _ReturnStatus(HTTPErrorProcessor):
    def http_response(self, request: Request, response: http.client.HTTPResponse) -> http.client.HTTPResponse:
        # Do not enter urllib's error/redirect dispatch at all. Even relative
        # redirects must remain a visible, single HTTP attempt.
        return response

    https_response = http_response


class DeadlineResponse:
    """Own the response and timer even when the caller never starts reading."""

    def __init__(self, response: http.client.HTTPResponse, deadline: _TransportDeadline) -> None:
        self.response = response
        self.deadline = deadline
        self.status = response.status
        self.headers = response.headers
        self.closed = False

    def _read(self, size: int, *, incremental: bool) -> bytes:
        self.deadline.remaining()
        try:
            data = self.response.read1(size) if incremental else self.response.read(size)
        except (OSError, http.client.HTTPException) as exc:
            try:
                self.deadline.remaining()
            except (HttpRequestCancelled, TimeoutError) as stopped:
                if type(exc) is type(stopped) and str(exc) == str(stopped):
                    raise
                raise stopped from exc
            raise
        self.deadline.remaining()  # Shutdown may look like EOF to the parser.
        return data

    def read(self, size: int) -> bytes:
        return self._read(size, incremental=False)

    def read1(self, size: int) -> bytes:
        return self._read(size, incremental=True)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.response.close()
        finally:
            self.deadline.close()

    def __enter__(self) -> DeadlineResponse:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()


def open_http(request: Request, *, timeout_s: float, use_proxy: bool = True,
              address_policy: AddressPolicy | None = None) -> DeadlineResponse:
    deadline = _Deadline(timeout_s, address_policy=address_policy)
    transferred = False
    try:
        proxy = ProxyHandler() if use_proxy else ProxyHandler({})
        opener = build_opener(proxy, _HTTPHandler(deadline), _HTTPSHandler(deadline), _ReturnStatus())
        response = opener.open(request, timeout=deadline.remaining())
        try:
            deadline.remaining()
        except TimeoutError:
            response.close()
            raise
        owned = DeadlineResponse(response, deadline)
        transferred = True
        return owned
    except (OSError, URLError, http.client.HTTPException) as exc:
        try:
            deadline.remaining()
        except TimeoutError as expired:
            raise expired from exc
        raise
    finally:
        # Successful ownership passes to DeadlineResponse; all other paths
        # reclaim the timer/socket before returning to the synchronous caller.
        if not transferred:
            deadline.close()


def open_http_absolute(request: Request, *, absolute_deadline_ns: int,
                       cancel_event: Event | None = None, use_proxy: bool = True,
                       address_policy: AddressPolicy | None = None) -> DeadlineResponse:
    """Open one HTTP attempt using the caller's one fixed nanosecond budget."""
    if type(absolute_deadline_ns) is not int or not 0 <= absolute_deadline_ns <= 2**63 - 1:
        raise ValueError('invalid_http_absolute_deadline')
    if cancel_event is not None and type(cancel_event) is not Event:
        raise ValueError('invalid_http_cancel_event')

    deadline = _AbsoluteDeadline(absolute_deadline_ns, cancel_event, address_policy=address_policy)
    deadline.remaining_ns()
    response: http.client.HTTPResponse | None = None
    transferred = False
    try:
        deadline.start()
        proxy = ProxyHandler() if use_proxy else ProxyHandler({})
        opener = build_opener(proxy, _HTTPHandler(deadline), _HTTPSHandler(deadline), _ReturnStatus())
        response = opener.open(request, timeout=deadline.remaining())
        deadline.remaining_ns()
        owned = DeadlineResponse(response, deadline)
        transferred = True
        return owned
    except BaseException as exc:
        if response is not None:
            try:
                response.close()
            except OSError:
                pass
        try:
            deadline.remaining_ns()
        except (HttpRequestCancelled, TimeoutError) as stopped:
            if type(exc) is type(stopped) and str(exc) == str(stopped):
                raise
            raise stopped from exc
        raise
    finally:
        if not transferred:
            deadline.close()
