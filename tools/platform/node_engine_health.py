"""Explicit, metadata-only AGY health reporting from a platform Node."""
from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from fleet_core.engine_health import parse_engine_account_health
from fleet_core.provider_accounts import account_id as validate_provider_account_id
from tools.providers.agy_accounts import read_agy_state_readonly


_MAX_ACCOUNTS = 32
_MAX_REQUEST_BYTES = 4096
_MAX_RESPONSE_BYTES = 4096
_MAX_REVISION = 2**53 - 1
_ACCOUNT_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_BOOT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REVISION = re.compile(r"[1-9][0-9]{0,15}\Z")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z\Z")


def _bounded_text(value: object, pattern: re.Pattern[str], code: str) -> str:
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise ValueError(code)
    return value


@dataclass(frozen=True, slots=True)
class NodeEngineHealthRegistration:
    """Trusted local binding between an opaque reference and one AGY account."""

    account_ref: str
    account_id: str
    owner_digest: str = field(repr=False)
    revision: int
    generation: int
    boot_id: str

    def __post_init__(self) -> None:
        _bounded_text(self.account_ref, _ACCOUNT_REF, "invalid_engine_health_registration")
        try:
            validate_provider_account_id(self.account_id)
        except ValueError:
            raise ValueError("invalid_engine_health_registration") from None
        if (type(self.owner_digest) is not str or len(self.owner_digest) != 64
                or any(char not in "0123456789abcdef" for char in self.owner_digest)):
            raise ValueError("invalid_engine_health_registration")
        if (type(self.revision) is not int or not 1 <= self.revision <= 2**53
                or type(self.generation) is not int or not 1 <= self.generation <= 2**53):
            raise ValueError("invalid_engine_health_registration")
        _bounded_text(self.boot_id, _BOOT_ID, "invalid_engine_health_registration")


@dataclass(frozen=True, slots=True)
class NodeEngineHealthConfig:
    root: Path
    registrations: tuple[NodeEngineHealthRegistration, ...]
    boot_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.root, (str, Path)) or not str(self.root) or "\x00" in str(self.root):
            raise ValueError("invalid_engine_health_configuration")
        _bounded_text(self.boot_id, _BOOT_ID, "invalid_engine_health_configuration")
        if (type(self.registrations) is not tuple or not 1 <= len(self.registrations) <= _MAX_ACCOUNTS
                or any(type(item) is not NodeEngineHealthRegistration for item in self.registrations)
                or any(item.boot_id != self.boot_id for item in self.registrations)
                or len({item.account_ref for item in self.registrations}) != len(self.registrations)
                or len({item.account_id for item in self.registrations}) != len(self.registrations)):
            raise ValueError("invalid_engine_health_configuration")
        object.__setattr__(self, "root", Path(self.root).expanduser().absolute())


@dataclass(frozen=True, slots=True)
class NodeEngineHealthObservation:
    account_ref: str
    auth_state: str
    generation: int

    @property
    def owner_digest(self) -> None:
        """Ownership is checked locally and is never part of an observation."""
        return None


def observe_registered_agy_account(root: Path, registration: NodeEngineHealthRegistration, *,
                                   should_cancel: Callable[[], bool] | None = None) -> NodeEngineHealthObservation:
    """Read one explicitly registered AGY state without initializing its store."""
    if type(registration) is not NodeEngineHealthRegistration:
        raise ValueError("invalid_engine_health_registration")
    try:
        state = read_agy_state_readonly(root, registration.account_id, should_cancel=should_cancel)
    except ValueError as exc:
        if str(exc) in {"provider_account_store", "provider_account_unavailable",
                        "provider_account_observation_cancelled"}:
            raise
        raise ValueError("provider_account_store") from None
    except Exception:
        raise ValueError("provider_account_store") from None
    if (state["account_id"] != registration.account_id
            or state["owner_digest"] != registration.owner_digest
            or state["revision"] != registration.revision
            or state["generation"] != registration.generation):
        raise ValueError("provider_account_registration_changed")

    account_state, logged_in = state["state"], state["logged_in"]
    if ((account_state == "ready" and not logged_in)
            or (account_state == "signed_out" and logged_in)
            or (account_state in {"starting", "waiting", "verifying", "failed"} and logged_in)):
        raise ValueError("provider_account_store")
    auth_state = "ready" if account_state == "ready" else "signed_out" if account_state == "signed_out" else "unknown"
    return NodeEngineHealthObservation(registration.account_ref, auth_state, state["generation"])


class NodeEngineHealthTransport(Protocol):
    def request_bounded_json(self, method: str, url: str, body: bytes | None, headers: dict[str, str], *,
                             deadline: float, should_cancel: Callable[[], bool],
                             max_response_bytes: int = 65536) -> tuple[int, dict[str, Any]]: ...


class NodeEngineHealthReportError(RuntimeError):
    """A safe fixed-code diagnostic; exception text never contains account data."""

    def __init__(self, code: str, *, status: int | None = None) -> None:
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class NodeEngineHealthReceipt:
    node_id: str
    family: str
    account_ref: str
    revision: str
    received_at: str

    def __post_init__(self) -> None:
        if (type(self.node_id) is not str or not 1 <= len(self.node_id) <= 128
                or any(ord(char) < 0x20 or ord(char) == 0x7f for char in self.node_id)
                or self.family != "agy"):
            raise ValueError("invalid_engine_health_receipt")
        _bounded_text(self.account_ref, _ACCOUNT_REF, "invalid_engine_health_receipt")
        if (type(self.revision) is not str or _REVISION.fullmatch(self.revision) is None
                or int(self.revision) > _MAX_REVISION):
            raise ValueError("invalid_engine_health_receipt")
        _validate_utc(self.received_at)


def _validate_utc(value: object) -> str:
    if type(value) is not str or _UTC.fullmatch(value) is None or int(value[11:13]) > 23:
        raise ValueError("invalid_engine_health_utc")
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")  # noqa: FURB162 - Python 3.10 UTC parsing
    except ValueError:
        raise ValueError("invalid_engine_health_utc") from None
    return value


def _report_origin(value: str) -> str:
    if type(value) is not str or len(value) > 4096 or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("invalid_engine_health_hub_origin")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("invalid_engine_health_hub_origin") from None
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or port == 0):
        raise ValueError("invalid_engine_health_hub_origin")
    return value.rstrip("/")


def _observed_at(now: object) -> str:
    if type(now) not in (int, float) or not math.isfinite(now) or not 0 <= now <= 253402300799:
        raise ValueError("invalid_engine_health_clock")
    try:
        value = datetime.fromtimestamp(now, timezone.utc)  # noqa: UP017 - Python 3.10 has no datetime.UTC
    except (OverflowError, OSError, ValueError):
        raise ValueError("invalid_engine_health_clock") from None
    result = value.isoformat(timespec="microseconds").replace("+00:00", "Z")
    if value.microsecond == 0:
        result = result.replace(".000000Z", "Z")
    else:
        result = result[:-1].rstrip("0").rstrip(".") + "Z"
    return result


class NodeEngineHealthReporter:
    def __init__(self, config: NodeEngineHealthConfig, *, node_id: str, credential: str, hub_url: str,
                 transport: NodeEngineHealthTransport, should_cancel: Callable[[], bool],
                 wall_clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if (type(config) is not NodeEngineHealthConfig
                or not callable(getattr(transport, "request_bounded_json", None))
                or not all(callable(port) for port in (should_cancel, wall_clock, monotonic))):
            raise ValueError("invalid_engine_health_configuration")
        if (type(node_id) is not str or not 1 <= len(node_id) <= 128
                or any(ord(char) < 0x20 or ord(char) == 0x7f for char in node_id)):
            raise ValueError("invalid_engine_health_node")
        if (type(credential) is not str or len(credential) > 4096 or not credential.startswith(node_id + ":")
                or not credential.partition(":")[2] or ":" in credential.partition(":")[2]
                or any(ord(char) < 32 or ord(char) == 127 for char in credential)):
            raise ValueError("invalid_engine_health_credential")
        self.config = config
        self.node_id = node_id
        self.credential = credential
        self.url = _report_origin(hub_url) + "/api/platform/v1/nodes/engine-health"
        self.transport = transport
        self.should_cancel = should_cancel
        self.wall_clock = wall_clock
        self.monotonic = monotonic
        self._cursor = 0

    def _payload(self, registration: NodeEngineHealthRegistration, observation: NodeEngineHealthObservation,
                 observed_at: str) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "family": "agy",
            "account_ref": observation.account_ref,
            "observed_at": observed_at,
            "boot_id": registration.boot_id,
            "auth_state": observation.auth_state,
            "health_state": "unknown",
            "quota_state": "unknown",
            "active_slots": 0,
            "capacity": 0,
        }

    def report_next(self) -> NodeEngineHealthReceipt:
        if self.should_cancel():
            raise NodeEngineHealthReportError("node_stopped")
        try:
            started = self.monotonic()
            if type(started) not in (int, float) or not math.isfinite(started) or started < 0:
                raise ValueError()
            deadline = started + 15
        except Exception:
            raise NodeEngineHealthReportError("engine_health_deadline") from None
        registration = self.config.registrations[self._cursor]
        # Advance before observing or sending so one stale/unsafe registration
        # cannot starve the following explicitly configured account.
        self._cursor = (self._cursor + 1) % len(self.config.registrations)
        try:
            observation = observe_registered_agy_account(self.config.root, registration,
                should_cancel=lambda: self._cancel_observation(deadline))
            observed_at = _observed_at(self.wall_clock())
        except Exception as exc:
            self._check_window(deadline)
            raise NodeEngineHealthReportError("engine_health_observation") from exc
        self._check_window(deadline)
        payload = self._payload(registration, observation, observed_at)
        try:
            body = json.dumps(payload, ensure_ascii=True, allow_nan=False,
                separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, UnicodeError):
            raise NodeEngineHealthReportError("engine_health_request_invalid") from None
        if len(body) > _MAX_REQUEST_BYTES:
            raise NodeEngineHealthReportError("engine_health_request_too_large")
        try:
            parse_engine_account_health(payload)
        except ValueError:
            raise NodeEngineHealthReportError("engine_health_request_invalid") from None
        self._check_window(deadline)
        try:
            status, response = self.transport.request_bounded_json(
                "POST", self.url, body,
                {"Content-Type": "application/json", "X-Platform-Node-Credential": self.credential},
                deadline=deadline, should_cancel=self.should_cancel,
                max_response_bytes=_MAX_RESPONSE_BYTES,
            )
        except Exception as exc:
            self._check_window(deadline)
            raise NodeEngineHealthReportError("engine_health_transport") from exc
        self._check_window(deadline)
        if type(status) is not int or status != 200:
            raise NodeEngineHealthReportError("engine_health_rejected", status=status if type(status) is int else None)
        receipt = self._receipt(response, observation.account_ref)
        try:
            encoded_response = json.dumps(response, ensure_ascii=True, allow_nan=False,
                separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, UnicodeError):
            raise NodeEngineHealthReportError("invalid_engine_health_receipt") from None
        if len(encoded_response) > _MAX_RESPONSE_BYTES:
            raise NodeEngineHealthReportError("invalid_engine_health_receipt")
        self._check_window(deadline)
        return receipt

    def _cancel_observation(self, deadline: float) -> bool:
        self._check_window(deadline)
        return False

    def _check_window(self, deadline: float) -> None:
        if self.should_cancel():
            raise NodeEngineHealthReportError("node_stopped")
        try:
            now = self.monotonic()
        except Exception:
            raise NodeEngineHealthReportError("engine_health_deadline") from None
        if type(now) not in (int, float) or not math.isfinite(now) or now >= deadline:
            raise NodeEngineHealthReportError("engine_health_deadline")

    def _receipt(self, payload: object, account_ref: str) -> NodeEngineHealthReceipt:
        if type(payload) is not dict or set(payload) != {"ok", "report"} or payload["ok"] is not True:
            raise NodeEngineHealthReportError("invalid_engine_health_receipt")
        report = payload["report"]
        if type(report) is not dict or set(report) != {"node_id", "family", "account_ref", "revision", "received_at"}:
            raise NodeEngineHealthReportError("invalid_engine_health_receipt")
        try:
            receipt = NodeEngineHealthReceipt(**report)
        except (TypeError, ValueError):
            raise NodeEngineHealthReportError("invalid_engine_health_receipt") from None
        if receipt.node_id != self.node_id or receipt.family != "agy" or receipt.account_ref != account_ref:
            raise NodeEngineHealthReportError("invalid_engine_health_receipt")
        return receipt


__all__ = [
    "NodeEngineHealthConfig",
    "NodeEngineHealthObservation",
    "NodeEngineHealthReceipt",
    "NodeEngineHealthRegistration",
    "NodeEngineHealthReportError",
    "NodeEngineHealthReporter",
    "observe_registered_agy_account",
]
