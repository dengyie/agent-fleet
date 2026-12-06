"""Pure Codex app-server notification to sanitized capture mapping."""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import socket
import subprocess

import pytest


def context(**changes):
    from tools.session.capture.codex_app_server import CodexCaptureContext

    value = {
        "stream_id": "stream_codex_1",
        "machine_id": "machine_1",
        "session_id": "session_1",
        "sequence": 7,
        "event_id": "evt_public_1",
        "emitted_at": "2026-12-02T10:00:00Z",
        "validated": True,
        "text_is_public": True,
        "expected_thread_id": "thread-private-1",
        "expected_turn_id": "turn-private-1",
        "expected_item_id": "item-private-1",
        "public_message_id": "message_public_1",
        "public_call_id": "call_public_1",
    }
    value.update(changes)
    return CodexCaptureContext(**value)


def delta(*, text="hello 🌲", **changes):
    return {
        "delta": text,
        "itemId": "item-private-1",
        "threadId": "thread-private-1",
        "turnId": "turn-private-1",
        **changes,
    }


def item(kind="agentMessage", *, item_id="item-private-1", **changes):
    if kind == "agentMessage":
        value = {"id": item_id, "type": kind, "text": "final answer"}
    elif kind == "commandExecution":
        value = {
            "id": item_id,
            "type": kind,
            "command": "cat /private/file",
            "commandActions": [],
            "cwd": "/private/workspace",
            "status": "inProgress",
        }
    else:
        value = {"id": item_id, "type": kind}
    value.update(changes)
    return value


def notification(method, *, value=None, completed=False, **changes):
    if method == "item/agentMessage/delta":
        params = delta(**(value or {}))
    else:
        params = {
            "item": item(**(value or {})),
            "threadId": "thread-private-1",
            "turnId": "turn-private-1",
            "completedAtMs" if completed else "startedAtMs": 1700000000000,
        }
    params.update(changes)
    return method, params


def mapper():
    from tools.session.capture.codex_app_server import CodexAppServerCaptureMapper
    return CodexAppServerCaptureMapper()


def test_context_is_frozen_and_private_native_identity_never_appears_in_repr():
    value = context()
    with pytest.raises(dataclasses.FrozenInstanceError):
        value.text_is_public = False
    assert "thread-private-1" not in repr(value)
    assert "turn-private-1" not in repr(value)
    assert "item-private-1" not in repr(value)


@pytest.mark.parametrize("changes", [{"text_is_public": False}, {"validated": False}])
def test_delta_without_caller_public_attestation_is_dropped(changes):
    method, params = notification("item/agentMessage/delta")
    assert mapper().map_notification(method, params, context=context(**changes)) == ()


def test_public_agent_delta_maps_to_existing_structured_event():
    method, params = notification("item/agentMessage/delta")
    result = mapper().map_notification(method, params, context=context())
    assert len(result) == 1
    event = result[0]
    assert event["kind"] == "assistant_message"
    assert event["source"] == "structured_stream"
    assert event["capture_quality"] == "structured"
    assert event["payload"] == {
        "text": "hello 🌲", "is_complete": False,
        "message_id": "message_public_1", "content_mode": "delta",
    }
    assert event["event_id"] == "evt_public_1"
    for private in ("thread-private-1", "turn-private-1", "item-private-1"):
        assert private not in json.dumps(event, ensure_ascii=False)


def test_completed_agent_snapshot_uses_only_caller_public_message_id():
    method, params = notification("item/completed", value={"text": "final answer"}, completed=True)
    result = mapper().map_notification(method, params, context=context())
    assert result[0]["payload"] == {
        "text": "final answer", "is_complete": True,
        "message_id": "message_public_1", "content_mode": "snapshot",
    }


@pytest.mark.parametrize("method", ["item/started", "item/completed"])
def test_tool_metadata_is_public_allowlist_and_raw_fields_never_persist(method):
    method, params = notification(method, value={
        "kind": "commandExecution",
        "status": "completed" if method == "item/completed" else "inProgress",
        "aggregatedOutput": "PRIVATE TOOL OUTPUT sk-secret-token",
        "processId": "private-pty", "command": "rm -rf /private",
    }, completed=method == "item/completed")
    result = mapper().map_notification(method, params, context=context())
    assert len(result) == 1
    payload = result[0]["payload"]
    assert payload["call_id"] == "call_public_1"
    assert payload["tool_name"] == "command_execution"
    assert payload["arguments"] == ""
    assert payload["result"] == ""
    assert payload["status"] == ("ok" if method == "item/completed" else "running")
    encoded = json.dumps(result, ensure_ascii=False)
    for private in ("PRIVATE TOOL OUTPUT", "sk-secret-token", "/private", "private-pty",
                    "item-private-1", "turn-private-1"):
        assert private not in encoded


@pytest.mark.parametrize("method,changes", [
    ("item/agentMessage/delta", {"threadId": "other-thread"}),
    ("item/agentMessage/delta", {"turnId": "other-turn"}),
    ("item/agentMessage/delta", {"itemId": "other-item"}),
    ("item/completed", {"threadId": "other-thread"}),
    ("item/completed", {"turnId": "other-turn"}),
])
def test_cross_turn_or_early_notification_requires_exact_caller_context(method, changes):
    if method == "item/agentMessage/delta":
        params = delta(**changes)
    else:
        params = notification(method, completed=True, value={})[1]
        params.update(changes)
    assert mapper().map_notification(method, params, context=context()) == ()


@pytest.mark.parametrize("method", ["unknown/method", "thread/started", "turn/completed"])
def test_unknown_notification_is_fail_closed_without_capture_event(method):
    assert mapper().map_notification(method, {}, context=context()) == ()


@pytest.mark.parametrize("value", [
    {"delta": "hello", "itemId": "item-private-1", "threadId": "thread-private-1",
     "turnId": "turn-private-1", "unexpected": True},
    {"delta": 1, "itemId": "item-private-1", "threadId": "thread-private-1", "turnId": "turn-private-1"},
])
def test_known_delta_schema_mismatch_raises_fixed_capture_error(value):
    from tools.session.capture.codex_app_server import CodexCaptureError
    with pytest.raises(CodexCaptureError, match="invalid_notification"):
        mapper().map_notification("item/agentMessage/delta", value, context=context())


def test_unknown_item_schema_is_rejected_without_projecting_hidden_reasoning():
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/completed", value={"type": "reasoning", "text": "private thought"}, completed=True)
    with pytest.raises(CodexCaptureError, match="unsupported_item"):
        mapper().map_notification(method, params, context=context())


@pytest.mark.parametrize("raw", [
    b"\xff\n", b"null\n", b"[]\n", b"{\"delta\":1,\"delta\":2}\n",
    b"{\"delta\":NaN}\n", b"{\"delta\":\"x\"}\n" + b" " * (1 << 20),
], ids=["invalid-utf8", "null", "array", "duplicate-key", "nan", "oversized"])
def test_frame_parser_is_strict_utf8_json_duplicate_and_one_mib_bounded(raw):
    assert mapper().map_frame(raw, context=context()) == ()


def test_frame_parser_maps_one_literal_schema_notification():
    method, params = notification("item/agentMessage/delta")
    raw = json.dumps({"method": method, "params": params}, ensure_ascii=False).encode() + b"\n"
    result = mapper().map_frame(raw, context=context())
    assert result[0]["payload"]["text"] == "hello 🌲"


def test_text_and_event_budget_fail_closed_without_truncating():
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/agentMessage/delta", value={"delta": "x" * 70000})
    with pytest.raises(CodexCaptureError, match="event_too_large"):
        mapper().map_notification(method, params, context=context())


@pytest.mark.parametrize("field,value", [("validated", 1), ("text_is_public", 1),
    ("text_is_public", None), ("sequence", True)])
def test_context_rejects_polluted_or_non_boolean_attestation(field, value):
    from tools.session.capture.codex_app_server import CodexCaptureError
    with pytest.raises(CodexCaptureError, match="invalid_context"):
        context(**{field: value})


def test_public_text_attestation_defaults_to_false_for_deltas_and_snapshots():
    from tools.session.capture.codex_app_server import CodexCaptureContext
    values = {field.name: getattr(context(), field.name)
              for field in dataclasses.fields(context())}
    values.pop("text_is_public")
    untrusted = CodexCaptureContext(**values)
    assert untrusted.text_is_public is False
    for method, params in [
        notification("item/agentMessage/delta"),
        notification("item/completed", completed=True),
    ]:
        assert mapper().map_notification(method, params, context=untrusted) == ()


@pytest.mark.parametrize("field,value", [
    ("stream_id", "bad/id"), ("machine_id", "token=abc"),
    ("session_id", ""), ("event_id", "evt\n1"),
    ("public_message_id", "message_" + "x" * 129),
    ("public_call_id", "/path/call"), ("sequence", 0),
    ("sequence", 1.0), ("sequence", 1 << 63), ("emitted_at", "yesterday"),
    ("protocol_version", "0.161.0"), ("expected_thread_id", ""),
    ("expected_turn_id", 1), ("expected_item_id", "x" * 257),
])
def test_context_validates_public_envelope_and_reviewed_protocol(field, value):
    from tools.session.capture.codex_app_server import CodexCaptureError
    with pytest.raises(CodexCaptureError, match="^invalid_context$"):
        context(**{field: value})


@pytest.mark.parametrize("field", [
    "stream_id", "machine_id", "session_id", "event_id",
    "public_message_id", "public_call_id",
])
def test_public_ids_cannot_encode_caller_private_native_reference(field):
    from tools.session.capture.codex_app_server import CodexCaptureError
    with pytest.raises(CodexCaptureError, match="^invalid_context$"):
        context(expected_thread_id="native_123", **{field: "prefix_native_123"})


@pytest.mark.parametrize("method,changes", [
    ("item/started", {"startedAtMs": True}),
    ("item/started", {"startedAtMs": 1.5}),
    ("item/completed", {"completedAtMs": 1 << 63}),
    ("item/completed", {"completedAtMs": None}),
    ("item/completed", {"unexpected": "raw"}),
])
def test_lifecycle_notification_requires_exact_reviewed_integer_timestamp(method, changes):
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification(method, completed=method == "item/completed", **changes)
    with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
        mapper().map_notification(method, params, context=context())


@pytest.mark.parametrize("status,result", [("completed", "ok"), ("failed", "error"),
                                            ("declined", "error")])
def test_completed_command_status_is_fixed_public_metadata(status, result):
    method, params = notification("item/completed", completed=True,
                                  value={"kind": "commandExecution", "status": status})
    mapped = mapper().map_notification(method, params, context=context())[0]
    assert mapped["kind"] == "tool_result"
    assert mapped["payload"]["status"] == result
    assert mapped["payload"]["digest"] == ""


@pytest.mark.parametrize("changes", [
    {"status": "new-status"}, {"status": "inProgress"},
    {"exitCode": True}, {"durationMs": 1.0}, {"commandActions": {}},
    {"commandActions": [{"type": "unknown", "command": "pwd", "raw": "no"}]},
    {"commandActions": [{"type": "read", "command": "cat", "path": "/a"}]},
    {"source": "futureSource"}, {"aggregatedOutput": {}}, {"hidden": "raw"},
])
def test_command_schema_drift_or_nonterminal_completion_is_rejected(changes):
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/completed", completed=True,
                                  value={"kind": "commandExecution", "status": "completed", **changes})
    with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
        mapper().map_notification(method, params, context=context())


def test_raw_tool_metadata_is_dropped_without_changing_the_input():
    method, params = notification("item/completed", completed=True, value={
        "kind": "commandExecution", "status": "completed", "exitCode": 0,
        "durationMs": 30, "pluginId": "internal_plugin", "scriptPath": "secret.sh",
        "processId": "pid-1", "aggregatedOutput": "private-account@host token=raw",
        "commandActions": [{"type": "search", "command": "rg password", "path": "/private",
                            "query": "private credential"}],
    })
    before = copy.deepcopy(params)
    result = mapper().map_notification(method, params, context=context())
    assert params == before
    assert result[0]["payload"] == {
        "tool_name": "command_execution", "call_id": "call_public_1", "status": "ok",
        "arguments": "", "result": "", "digest": "",
    }


def test_public_text_has_defense_in_depth_secret_path_and_native_id_redaction():
    method, params = notification("item/agentMessage/delta", value={"text":
        "Visible text /Users/example/.ssh/id_rsa thread-private-1 turn-private-1 "
        "item-private-1 ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"})
    result = mapper().map_notification(method, params, context=context())[0]
    text = result["payload"]["text"]
    assert "Visible text" in text
    for raw in ("/Users/example", "thread-private-1", "turn-private-1", "item-private-1",
                "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"):
        assert raw not in json.dumps(result)
    assert "[REDACTED:" in text


def test_completed_agent_private_metadata_is_validated_then_dropped():
    method, params = notification("item/completed", completed=True, value={
        "phase": "final_answer", "delivery": "async",
        "questions": [{"title": "private-question", "options": ["private-choice"]}],
        "memoryCitation": {"threadIds": ["other-private-thread"], "entries": [{
            "lineStart": 1, "lineEnd": 2, "note": "private-note", "path": "/private/note"}]},
    })
    result = mapper().map_notification(method, params, context=context())[0]
    encoded = json.dumps(result)
    assert "private-" not in encoded
    assert set(result["payload"]) == {"text", "is_complete", "message_id", "content_mode"}


@pytest.mark.parametrize("text", ["\ud800", "x" * (262144 + 1)],
                         ids=["unpaired-surrogate", "text-byte-cap"])
def test_invalid_unicode_or_oversized_input_text_is_rejected(text):
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/agentMessage/delta", value={"text": text})
    with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
        mapper().map_notification(method, params, context=context())


def test_event_budget_counts_json_escaping_and_never_splits_or_generates_ids():
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/agentMessage/delta", value={"text": "🌲" * 6000})
    with pytest.raises(CodexCaptureError, match="^event_too_large$"):
        mapper().map_notification(method, params, context=context())


def test_duplicate_completed_notification_is_stateless_and_never_claims_release():
    method, params = notification("item/completed", completed=True)
    capture = mapper()
    first = capture.map_notification(method, params, context=context())
    assert first == capture.map_notification(method, params, context=context())
    assert len(first) == 1
    assert first[0]["kind"] == "assistant_message"
    assert not ({"writer_released", "agent_state", "native_thread_id", "native_turn_id"}
                & set(first[0]))


@pytest.mark.parametrize("changes", [
    {"id": "native-request"}, {"jsonrpc": "2.0"}, {"raw": "private"},
])
def test_frame_accepts_only_notification_envelope_without_request_ids(changes):
    method, params = notification("item/agentMessage/delta")
    raw = json.dumps({"method": method, "params": params, **changes})
    assert mapper().map_frame(raw, context=context()) == ()


def test_native_reference_collision_with_fixed_public_fields_is_fail_closed():
    from tools.session.capture.codex_app_server import CodexCaptureError
    private = "assistant_message"
    method, params = notification("item/agentMessage/delta", threadId=private)
    with pytest.raises(CodexCaptureError, match="^invalid_context$"):
        mapper().map_notification(method, params, context=context(expected_thread_id=private))


def test_mapper_has_no_io_or_generated_identity(monkeypatch):
    capture = mapper()
    caller = context()
    method, params = notification("item/agentMessage/delta")
    raw = json.dumps({"method": method, "params": params}).encode()

    def forbidden(*args, **kwargs):
        raise AssertionError("capture mapping must remain pure")

    with monkeypatch.context() as guarded:
        guarded.setattr("builtins.open", forbidden)
        guarded.setattr(os, "open", forbidden)
        guarded.setattr(os, "urandom", forbidden)
        guarded.setattr(subprocess, "Popen", forbidden)
        guarded.setattr(socket, "socket", forbidden)
        direct = capture.map_notification(method, params, context=caller)
        framed = capture.map_frame(raw, context=caller)
    assert direct == framed
    assert direct[0]["event_id"] == caller.event_id


def test_duplicate_unicode_json_key_is_rejected_and_parser_errors_are_bounded():
    assert mapper().map_frame('{"method":"unknown","params":{},"\\u006dethod":"x"}',
                              context=context()) == ()
    assert mapper().map_frame("[" * 10000, context=context()) == ()


def test_cyclic_or_unsupported_python_input_fails_closed_without_repr():
    from tools.session.capture.codex_app_server import CodexCaptureError

    class Poison:
        def __repr__(self):
            raise AssertionError("private repr must not be inspected")

    cyclic = delta()
    cyclic["unexpected"] = cyclic
    for params in (cyclic, delta(text=Poison())):
        with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
            mapper().map_notification("item/agentMessage/delta", params, context=context())


def test_plain_wire_types_prevent_python_subclass_identity_comparison_override():
    from tools.session.capture.codex_app_server import CodexCaptureError

    class EqualString(str):
        def __ne__(self, other):
            return False

    with pytest.raises(CodexCaptureError, match="^invalid_context$"):
        context(expected_thread_id=EqualString("foreign"))
    method, params = notification("item/agentMessage/delta", threadId=EqualString("foreign"))
    with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
        mapper().map_notification(method, params, context=context())


def test_schema_failure_has_no_raw_exception_cause_or_context_text():
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/agentMessage/delta", value={"text": {"secret": "/private"}})
    try:
        mapper().map_notification(method, params, context=context())
    except CodexCaptureError as error:
        assert str(error) == "invalid_notification"
        assert error.__cause__ is None
        assert error.__context__ is None
    else:
        pytest.fail("invalid notification accepted")


def test_raw_parser_and_mapper_report_schema_errors_consistently():
    from tools.session.capture.codex_app_server import CodexCaptureError
    method, params = notification("item/agentMessage/delta", value={"delta": 1})
    with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
        mapper().map_frame(json.dumps({"method": method, "params": params}), context=context())


def test_direct_python_input_total_text_bound_is_checked_before_serialization(monkeypatch):
    from tools.session.capture.codex_app_server import CodexCaptureError
    caller = context()
    params = delta()
    params["oversized"] = ["x" * 2000] * 1024
    original = json.dumps

    def bounded_dumps(value, *args, **kwargs):
        assert value is not params, "oversized private input reached serialization"
        return original(value, *args, **kwargs)

    monkeypatch.setattr(json, "dumps", bounded_dumps)
    with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
        mapper().map_notification("item/agentMessage/delta", params, context=caller)


def test_invalid_unicode_dictionary_key_and_unbounded_integer_are_rejected():
    from tools.session.capture.codex_app_server import CodexCaptureError
    for params in (delta(**{"\ud800": "raw"}), delta(unknown=1 << 100000)):
        with pytest.raises(CodexCaptureError, match="^invalid_notification$"):
            mapper().map_notification("item/agentMessage/delta", params, context=context())
