"""Pure notification policy over independently authorized inbox facts.

No source state, subscription secret, clock or transport is available here.
Decisions do not approve, retry, accept, or resolve the original work.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass

from hub.domain.workbench_inbox import (
    NOTICE_CLASSES,
    SOURCE_KINDS,
    SUMMARIES,
    InboxError,
    InboxOccurrence,
    canonical_digest,
    validate_actor,
    validate_item_id,
)

MAX_ATTEMPTS = 8
MAX_EVENT_AGE_S = 86400
MAX_BATCH = 32
MAX_DEVICES = 16
MAX_REVISION = 2**53 - 1
_NOTICE = re.compile(r"ntf_[a-f0-9]{32}\Z")
_DEVICE = re.compile(r"nd_[a-f0-9]{32}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_REVISION = re.compile(r"[1-9][0-9]{0,15}\Z")
_ZONE = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+){0,3}\Z")
_REASONS = frozenset(
    {
        "notification_forbidden",
        "notification_device_revoked",
        "notification_disabled",
        "notification_class_disabled",
        "notification_muted",
        "notification_resolved",
        "notification_read",
        "notification_source_unavailable",
        "notification_expired",
        "notification_quiet_hours",
    }
)


class NotificationError(ValueError):
    def __init__(self, code="invalid_notification", status=400):
        self.code, self.status = code, status
        super().__init__(code)


def _match(pattern, value):
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise NotificationError()
    return value


def _owner(value):
    try:
        return validate_actor(value)
    except InboxError:
        raise NotificationError() from None


def _item(value):
    try:
        return validate_item_id(value)
    except InboxError:
        raise NotificationError() from None


def _bool(value):
    if type(value) is not bool:
        raise NotificationError()


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise NotificationError()


def _time(value):
    if (
        type(value) not in (int, float)
        or not 0 <= value <= 253402300799
        or not math.isfinite(value)
    ):
        raise NotificationError()
    return float(value)


def validate_device_id(value):
    return _match(_DEVICE, value)


def validate_notification_id(value):
    return _match(_NOTICE, value)


def validate_revision(value):
    _match(_REVISION, value)
    if int(value) > MAX_REVISION:
        raise NotificationError()
    return value


def _notice_class(value):
    if type(value) is not str or value not in NOTICE_CLASSES:
        raise NotificationError()


def source_event_id(
    owner_id, source_kind, source_id, occurrence_revision, notice_class
):
    """Bind only stable occurrence identity, never mutable source_revision."""
    try:
        occurrence = InboxOccurrence(
            owner_id,
            source_kind,
            source_id,
            occurrence_revision,
            occurrence_revision,
            notice_class,
            "2000-01-01T00:00:00Z",
            notice_class,
            None,
        )
        return canonical_digest(occurrence.key)
    except InboxError:
        raise NotificationError() from None


def source_scope_id(owner_id, source_kind, source_id):
    """Stable owner/source scope used for mute preferences."""
    try:
        if (
            type(source_kind) is not str
            or source_kind not in SOURCE_KINDS
            or type(source_id) is not str
        ):
            raise ValueError()
        # Reuse the original source grammar without adding a second identity
        # dialect. A representative fixed class validates only this scope.
        notice_class = next(
            value
            for value in sorted(NOTICE_CLASSES)
            if value.startswith(source_kind + "_")
        )
        source_event_id(owner_id, source_kind, source_id, "1", notice_class)
        return canonical_digest((owner_id, source_kind, source_id))
    except (InboxError, ValueError, TypeError):
        raise NotificationError() from None


@dataclass(frozen=True, slots=True)
class NotificationPreferences:
    owner_id: str
    enabled: bool = False
    preview: bool = False
    notice_classes: tuple[str, ...] = tuple(sorted(NOTICE_CLASSES))
    muted_sources: tuple[str, ...] = ()
    quiet_enabled: bool = False
    quiet_start_minute: int = 1320
    quiet_end_minute: int = 480
    timezone: str = "UTC"

    def __post_init__(self):
        _owner(self.owner_id)
        for value in (self.enabled, self.preview, self.quiet_enabled):
            _bool(value)
        if (
            type(self.notice_classes) is not tuple
            or len(self.notice_classes) > len(NOTICE_CLASSES)
            or any(
                type(value) is not str or value not in NOTICE_CLASSES
                for value in self.notice_classes
            )
            or len(set(self.notice_classes)) != len(self.notice_classes)
        ):
            raise NotificationError()
        if (
            type(self.muted_sources) is not tuple
            or len(self.muted_sources) > 256
            or any(
                type(value) is not str or _DIGEST.fullmatch(value) is None
                for value in self.muted_sources
            )
            or len(set(self.muted_sources)) != len(self.muted_sources)
        ):
            raise NotificationError()
        _integer(self.quiet_start_minute, 0, 1439)
        _integer(self.quiet_end_minute, 0, 1439)
        if self.quiet_enabled and self.quiet_start_minute == self.quiet_end_minute:
            raise NotificationError()
        if (
            type(self.timezone) is not str
            or len(self.timezone) > 128
            or _ZONE.fullmatch(self.timezone) is None
        ):
            raise NotificationError()
        # The service verifies this name against zoneinfo before saving. The
        # pure policy receives the correctly calculated current local minute;
        # it never reads system timezone files or guesses a fixed UTC offset.


@dataclass(frozen=True, slots=True)
class NotificationFacts:
    notification_id: str
    owner_id: str
    device_id: str
    device_revision: str
    item_id: str
    source_event_id: str
    source_scope_id: str
    notice_class: str
    occurred_s: float
    actor_authorized: bool
    source_authorized: bool
    source_current: bool
    unresolved: bool
    unread: bool
    device_enabled: bool
    local_minute: int

    def __post_init__(self):
        validate_notification_id(self.notification_id)
        _owner(self.owner_id)
        validate_device_id(self.device_id)
        validate_revision(self.device_revision)
        _item(self.item_id)
        _match(_DIGEST, self.source_event_id)
        _match(_DIGEST, self.source_scope_id)
        _notice_class(self.notice_class)
        object.__setattr__(self, "occurred_s", _time(self.occurred_s))
        for value in (
            self.actor_authorized,
            self.source_authorized,
            self.source_current,
            self.unresolved,
            self.unread,
            self.device_enabled,
        ):
            _bool(value)
        _integer(self.local_minute, 0, 1439)


@dataclass(frozen=True, slots=True)
class NotificationDecision:
    action: str
    reason_code: str = ""
    not_before_s: float | None = None

    def __post_init__(self):
        if (
            self.action not in ("send", "suppress", "defer")
            or type(self.action) is not str
        ):
            raise NotificationError()
        if self.action == "send":
            if self.reason_code != "" or self.not_before_s is not None:
                raise NotificationError()
        elif type(self.reason_code) is not str or self.reason_code not in _REASONS:
            raise NotificationError()
        elif self.action == "defer":
            _time(self.not_before_s)
        elif self.not_before_s is not None:
            raise NotificationError()


def assess_notification(facts, preferences, *, now):
    if (
        type(facts) is not NotificationFacts
        or type(preferences) is not NotificationPreferences
    ):
        raise NotificationError()
    now = _time(now)
    if (
        facts.owner_id != preferences.owner_id
        or not facts.actor_authorized
        or not facts.source_authorized
    ):
        return NotificationDecision("suppress", "notification_forbidden")
    if not facts.device_enabled:
        return NotificationDecision("suppress", "notification_device_revoked")
    if not preferences.enabled:
        return NotificationDecision("suppress", "notification_disabled")
    if facts.notice_class not in preferences.notice_classes:
        return NotificationDecision("suppress", "notification_class_disabled")
    if facts.source_scope_id in preferences.muted_sources:
        return NotificationDecision("suppress", "notification_muted")
    if not facts.unresolved:
        return NotificationDecision("suppress", "notification_resolved")
    if not facts.unread:
        return NotificationDecision("suppress", "notification_read")
    expires = facts.occurred_s + MAX_EVENT_AGE_S
    if now >= expires:
        return NotificationDecision("suppress", "notification_expired")
    if not facts.source_current or now < facts.occurred_s:
        return NotificationDecision(
            "defer", "notification_source_unavailable", min(now + 30, expires)
        )
    start, end, minute = (
        preferences.quiet_start_minute,
        preferences.quiet_end_minute,
        facts.local_minute,
    )
    quiet = start <= minute < end if start < end else minute >= start or minute < end
    if preferences.quiet_enabled and quiet:
        # Re-evaluate local wall time at least every minute, including DST
        # changes; never invent a UTC end time by adding local clock hours.
        return NotificationDecision(
            "defer", "notification_quiet_hours", min(now + 60, expires)
        )
    return NotificationDecision("send")


def next_attempt_s(notification_id, attempt, *, now, expires_s):
    validate_notification_id(notification_id)
    _integer(attempt, 1, MAX_ATTEMPTS)
    now, expires_s = _time(now), _time(expires_s)
    if attempt == MAX_ATTEMPTS or now >= expires_s:
        return None
    delay = min(30 * 2 ** (attempt - 1), 3600)
    seed = hashlib.sha256(
        (notification_id + ":" + str(attempt)).encode("ascii")
    ).digest()
    delay += int.from_bytes(seed[:2], "big") % (delay // 4 + 1)
    candidate = now + delay
    return candidate if candidate < expires_s else None


def notification_payload(notification_id, item_id, notice_class, *, preview):
    validate_notification_id(notification_id)
    _item(item_id)
    _notice_class(notice_class)
    _bool(preview)
    return {
        "schema_version": 1,
        "notification_id": notification_id,
        "item_id": item_id,
        "title": "Agent Fleet",
        "body": SUMMARIES[notice_class]
        if preview
        else "有一项工作需要处理，登录后查看最新状态。",
        "url": "/workbench?inbox=" + item_id,
    }
