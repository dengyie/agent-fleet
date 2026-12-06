"""Notification policy cannot acquire authority or contain business actions."""

import json
from dataclasses import replace

import pytest

from hub.domain.notifications import (
    NotificationError,
    NotificationFacts,
    NotificationPreferences,
    assess_notification,
    next_attempt_s,
    notification_payload,
    source_event_id,
    source_scope_id,
)
from hub.domain.workbench_inbox import NOTICE_CLASSES

OWNER = "owner@example.test"
NOTICE = "ntf_" + "1" * 32
DEVICE = "nd_" + "2" * 32
ITEM = "wbi_" + "3" * 32


def preferences(**changes):
    return NotificationPreferences(OWNER, **{"enabled": True, **changes})


def facts(**changes):
    values = {
        "notification_id": NOTICE,
        "owner_id": OWNER,
        "device_id": DEVICE,
        "device_revision": "1",
        "item_id": ITEM,
        "source_event_id": "4" * 64,
        "source_scope_id": "5" * 64,
        "notice_class": "native_pending_question",
        "occurred_s": 100.0,
        "actor_authorized": True,
        "source_authorized": True,
        "source_current": True,
        "unresolved": True,
        "unread": True,
        "device_enabled": True,
        "local_minute": 720,
    }
    return NotificationFacts(**{**values, **changes})


def test_default_preferences_and_payload_are_private_and_explicit():
    value = NotificationPreferences(OWNER)
    assert value.enabled is False and value.preview is False
    assert set(value.notice_classes) == NOTICE_CLASSES
    generic = notification_payload(
        NOTICE, ITEM, "native_pending_question", preview=False
    )
    assert generic["url"] == "/workbench?inbox=" + ITEM
    assert generic["notification_id"] == NOTICE and generic["schema_version"] == 1
    assert "问题" not in generic["body"]
    preview = notification_payload(
        NOTICE, ITEM, "native_pending_question", preview=True
    )
    assert preview["body"] == "原生会话有待处理的问题"
    assert not {"owner", "endpoint", "instruction", "approve", "answer", "token"} & set(
        generic
    )
    assert OWNER not in json.dumps(generic)


@pytest.mark.parametrize(
    "kind,source", [("other", "id"), ("native", "../secret"), ("native", "x" * 129)]
)
def test_mute_scope_uses_original_inbox_source_grammar(kind, source):
    with pytest.raises(NotificationError):
        source_scope_id(OWNER, kind, source)


@pytest.mark.parametrize(
    "changes",
    [
        {"enabled": 1},
        {"preview": "true"},
        {"notice_classes": []},
        {"notice_classes": ("foreign",)},
        {"notice_classes": ("native_failed", "native_failed")},
        {"muted_sources": ("private-source",)},
        {"quiet_start_minute": True},
        {"quiet_end_minute": 1440},
        {"quiet_enabled": True, "quiet_start_minute": 30, "quiet_end_minute": 30},
        {"timezone": "../secret"},
        {"timezone": ""},
        {"timezone": "x" * 129},
    ],
)
def test_preferences_reject_implicit_or_unbounded_policy(changes):
    with pytest.raises(NotificationError):
        NotificationPreferences(OWNER, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"notification_id": "foreign"},
        {"device_id": "../device"},
        {"device_revision": "01"},
        {"device_revision": "9007199254740992"},
        {"item_id": "private"},
        {"source_event_id": "not-a-digest"},
        {"notice_class": "success"},
        {"occurred_s": True},
        {"occurred_s": -1},
        {"occurred_s": float("nan")},
        {"actor_authorized": 1},
        {"source_authorized": "yes"},
        {"unread": 1},
        {"source_current": None},
        {"device_enabled": 1},
        {"local_minute": 1440},
    ],
)
def test_facts_are_strict_trusted_inputs(changes):
    with pytest.raises(NotificationError):
        facts(**changes)


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"owner_id": "foreign"}, "notification_forbidden"),
        ({"actor_authorized": False}, "notification_forbidden"),
        ({"source_authorized": False}, "notification_forbidden"),
        ({"device_enabled": False}, "notification_device_revoked"),
        ({"unresolved": False}, "notification_resolved"),
        ({"unread": False}, "notification_read"),
    ],
)
def test_authority_read_and_resolution_suppress_without_mutation(changes, reason):
    decision = assess_notification(facts(**changes), preferences(), now=200.0)
    assert decision.action == "suppress" and decision.reason_code == reason
    assert decision.not_before_s is None


def test_disabled_class_and_mute_prevent_send():
    assert (
        assess_notification(
            facts(), NotificationPreferences(OWNER), now=200
        ).reason_code
        == "notification_disabled"
    )
    assert (
        assess_notification(
            facts(), preferences(notice_classes=()), now=200
        ).reason_code
        == "notification_class_disabled"
    )
    muted = preferences(muted_sources=("5" * 64,))
    assert (
        assess_notification(facts(), muted, now=200).reason_code == "notification_muted"
    )
    assert (
        assess_notification(facts(source_event_id="6" * 64), muted, now=200).reason_code
        == "notification_muted"
    )


def test_expiry_and_future_evidence_never_look_fresh():
    assert (
        assess_notification(facts(), preferences(), now=100 + 86400 - 0.001).action
        == "send"
    )
    assert (
        assess_notification(facts(), preferences(), now=100 + 86400).reason_code
        == "notification_expired"
    )
    assert (
        assess_notification(facts(), preferences(), now=99).reason_code
        == "notification_source_unavailable"
    )
    uncertain = assess_notification(facts(source_current=False), preferences(), now=200)
    assert uncertain.action == "defer" and uncertain.not_before_s == 230
    assert uncertain.reason_code == "notification_source_unavailable"
    expired = assess_notification(
        facts(source_current=False), preferences(), now=100 + 86400
    )
    assert (
        expired.action == "suppress" and expired.reason_code == "notification_expired"
    )


@pytest.mark.parametrize(
    "start,end,minute,quiet",
    [
        (1320, 480, 1319, False),
        (1320, 480, 1320, True),
        (1320, 480, 0, True),
        (1320, 480, 479, True),
        (1320, 480, 480, False),
        (600, 660, 600, True),
        (600, 660, 659, True),
        (600, 660, 660, False),
    ],
)
def test_quiet_hours_use_explicit_local_minute_and_reevaluate_within_a_minute(
    start, end, minute, quiet
):
    policy = preferences(
        quiet_enabled=True, quiet_start_minute=start, quiet_end_minute=end
    )
    result = assess_notification(facts(local_minute=minute), policy, now=200)
    assert result.action == ("defer" if quiet else "send")
    if quiet:
        assert (
            result.reason_code == "notification_quiet_hours"
            and result.not_before_s == 260
        )


def test_retry_is_deterministic_bounded_and_cannot_cross_ttl_or_attempt_cap():
    times = [
        next_attempt_s(NOTICE, attempt, now=100, expires_s=86500)
        for attempt in range(1, 9)
    ]
    assert times[-1] is None
    assert all(100 < value <= 100 + 4500 for value in times[:-1])
    assert times == [
        next_attempt_s(NOTICE, attempt, now=100, expires_s=86500)
        for attempt in range(1, 9)
    ]
    assert next_attempt_s(NOTICE, 1, now=100, expires_s=101) is None
    for attempt in (True, 0, 9, "1"):
        with pytest.raises(NotificationError):
            next_attempt_s(NOTICE, attempt, now=100, expires_s=1000)


def test_source_event_identity_is_stable_scope_bound_and_opaque():
    original = source_event_id(
        OWNER, "native", "private-session", "occurrence-1", "native_failed"
    )
    assert original == source_event_id(
        OWNER, "native", "private-session", "occurrence-1", "native_failed"
    )
    assert len(original) == 64 and "private" not in original
    assert original != source_event_id(
        "other", "native", "private-session", "occurrence-1", "native_failed"
    )
    assert original != source_event_id(
        OWNER, "native", "private-session", "occurrence-2", "native_failed"
    )
    scope = source_scope_id(OWNER, "native", "private-session")
    assert scope != source_scope_id("foreign", "native", "private-session")
    assert scope != source_scope_id(OWNER, "native", "other-session")
    with pytest.raises(NotificationError):
        source_event_id(
            OWNER, "native", "private-session", "occurrence-1", "workflow_failed"
        )


def test_generic_payload_rejects_untrusted_links_and_implicit_preview():
    for value in ("https://evil.test/", "../session", ITEM + "?answer=yes"):
        with pytest.raises(NotificationError):
            notification_payload(NOTICE, value, "native_failed", preview=False)
    with pytest.raises(NotificationError):
        notification_payload(NOTICE, ITEM, "native_failed", preview=1)


def test_decision_has_no_ambient_io_or_clock(monkeypatch):
    import builtins
    import socket
    import sqlite3
    import time

    def forbidden(*_args, **_kwargs):
        pytest.fail("pure notification policy performed ambient I/O")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    assert assess_notification(facts(), preferences(), now=200).action == "send"
    assert replace(facts(), unread=False).unread is False
