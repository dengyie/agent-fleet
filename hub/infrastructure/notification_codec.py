"""Strict persisted notification metadata and encrypted subscription codecs."""

from __future__ import annotations

import base64
import ipaddress
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.hazmat.primitives.asymmetric import ec

from hub.domain.notifications import (
    NotificationError,
    NotificationPreferences,
    validate_device_id,
    validate_revision,
)

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\Z")
PREFERENCE_FIELDS = frozenset(
    {
        "enabled",
        "preview",
        "notice_classes",
        "muted_sources",
        "quiet_enabled",
        "quiet_start_minute",
        "quiet_end_minute",
        "timezone",
    }
)


def canonical_json(value):
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def parse_json(value):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ValueError()
            result[key] = item
        return result

    return json.loads(
        value,
        object_pairs_hook=pairs,
        parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
    )


def validate_push_origin(value):
    try:
        if type(value) is not str or len(value) > 260:
            raise ValueError()
        parsed = urlsplit(value)
        host = parsed.hostname
        if (
            parsed.scheme != "https"
            or not host
            or _HOST.fullmatch(host) is None
            or "." not in host
            or ".." in host
            or host.endswith(".")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or value != "https://" + host
        ):
            raise ValueError()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return value
        raise ValueError()
    except (ValueError, TypeError):
        raise NotificationError("invalid_notification_push_origin") from None


def parse_subscription(value, *, allowed_origins=None):
    try:
        if (
            type(value) is not dict
            or set(value) != {"endpoint", "keys"}
            or type(value["keys"]) is not dict
            or set(value["keys"]) != {"p256dh", "auth"}
        ):
            raise ValueError()
        endpoint = value["endpoint"]
        if type(endpoint) is not str or not 1 <= len(endpoint) <= 2048:
            raise ValueError()
        parsed = urlsplit(endpoint)
        origin = "https://" + (parsed.hostname or "")
        validate_push_origin(origin)
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or not parsed.path.startswith("/")
            or parsed.port not in (None, 443)
            or (allowed_origins is not None and origin not in allowed_origins)
            or "\\" in endpoint
            or any(not 33 <= ord(char) <= 126 for char in endpoint)
        ):
            raise ValueError()
        decoded = {}
        for name, length in (("p256dh", 65), ("auth", 16)):
            encoded = value["keys"][name]
            if type(encoded) is not str or not re.fullmatch(r"[A-Za-z0-9_-]+", encoded):
                raise ValueError()
            raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            if (
                len(raw) != length
                or base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != encoded
            ):
                raise ValueError()
            decoded[name] = raw
        if decoded["p256dh"][0] != 4:
            raise ValueError()
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decoded["p256dh"])
        return {"endpoint": endpoint, "keys": dict(value["keys"])}
    except (ValueError, TypeError, KeyError):
        raise NotificationError("invalid_notification_subscription") from None


def preferences_snapshot(preferences):
    return {key: getattr(preferences, key) for key in sorted(PREFERENCE_FIELDS)}


def decode_preferences(owner, value):
    try:
        if type(value) is not dict or set(value) != PREFERENCE_FIELDS:
            raise ValueError()
        fields = dict(value)
        for name in ("notice_classes", "muted_sources"):
            if type(fields[name]) not in (list, tuple):
                raise ValueError()
            fields[name] = tuple(fields[name])
        preferences = NotificationPreferences(owner, **fields)
        try:
            ZoneInfo(preferences.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise NotificationError("invalid_notification_timezone") from None
        return preferences
    except (ValueError, TypeError, KeyError):
        raise NotificationError("notification_record_invalid", 503) from None


def validate_preferences(preferences):
    try:
        ZoneInfo(preferences.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise NotificationError("invalid_notification_timezone") from None


def decode_receipt(owner, kind, value):
    """No arbitrary JSON can cross an operation lookup, even after DB damage."""
    try:
        data = parse_json(value)
        if kind in ("bind", "revoke"):
            if type(data) is not dict or set(data) != {"device"}:
                raise ValueError()
            device = data["device"]
            if type(device) is not dict or set(device) != {
                "device_id",
                "revision",
                "enabled",
                "created_s",
                "updated_s",
            }:
                raise ValueError()
            validate_device_id(device["device_id"])
            validate_revision(device["revision"])
            if type(device["enabled"]) is not bool or device["enabled"] is not (
                kind == "bind"
            ):
                raise ValueError()
            for field in ("created_s", "updated_s"):
                if (
                    type(device[field]) not in (int, float)
                    or not 0 <= device[field] <= 253402300799
                ):
                    raise ValueError()
            if device["updated_s"] < device["created_s"]:
                raise ValueError()
        elif kind == "preferences":
            if type(data) is not dict or set(data) != {"preferences"}:
                raise ValueError()
            pref = data["preferences"]
            if (
                type(pref) is not dict
                or set(pref) != PREFERENCE_FIELDS | {"owner_id", "revision"}
                or pref["owner_id"] != owner
            ):
                raise ValueError()
            validate_revision(pref["revision"])
            decode_preferences(owner, {key: pref[key] for key in PREFERENCE_FIELDS})
        else:
            raise ValueError()
        return data
    except (ValueError, TypeError, KeyError):
        raise NotificationError("notification_record_invalid", 503) from None
