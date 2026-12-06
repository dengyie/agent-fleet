"""Codex app-server's JSONL codec and stdio transport remain isolated from ACP."""
from __future__ import annotations

import ast
import concurrent.futures
import json
import queue
import runpy
import sys
import threading
import time
from pathlib import Path

import pytest

from tools.providers import codex_app_server_codec as codec
from tools.providers.codex_app_server_codec import (
    MAX_FRAME_BYTES,
    MAX_INFLIGHT,
    CodexAppServerError,
    CodexAppServerTransport,
    decode_server_frame,
    encode_notification,
    encode_request,
    interrupt_params,
    steer_params,
)

ROOT = Path(__file__).resolve().parents[1]
PEER = ROOT / "tests" / "fixtures" / "providers" / "codex_app_server_peer.py"
RUNTIME_PEER = ROOT / "tests" / "fixtures" / "providers" / "codex_app_server_runtime_peer.py"
FROZEN_0160_METHODS = runpy.run_path(str(PEER))["PROTOCOL_METHODS"]
FROZEN_0160_CLIENT_ONLY = FROZEN_0160_METHODS["client_request"] + FROZEN_0160_METHODS["client_notification"]


def _peer(mode: str, **kwargs) -> CodexAppServerTransport:
    return CodexAppServerTransport(
        [sys.executable, "-u", str(PEER), mode],
        request_timeout=kwargs.pop("request_timeout", 0.5),
        write_timeout=kwargs.pop("write_timeout", 0.5),
        close_timeout=kwargs.pop("close_timeout", 0.1),
        **kwargs,
    )


def test_wire_builders_match_official_initialize_steer_and_interrupt_shapes():
    steer = steer_params("thread-private", "turn-private", "append this")
    interrupt = interrupt_params("thread-private", "turn-private")
    steer_frame = encode_request(2, "turn/steer", steer)
    interrupt_frame = encode_request(3, "turn/interrupt", interrupt)
    initialize = encode_request(1, "initialize", {
        "clientInfo": {"name": "agent_fleet", "version": "1"},
    })

    assert json.loads(initialize) == {
        "id": 1, "method": "initialize",
        "params": {"clientInfo": {"name": "agent_fleet", "version": "1"}},
    }
    assert json.loads(steer_frame) == {
        "id": 2, "method": "turn/steer", "params": {
            "threadId": "thread-private", "expectedTurnId": "turn-private",
            "input": [{"type": "text", "text": "append this"}],
        },
    }
    assert json.loads(interrupt_frame) == {
        "id": 3, "method": "turn/interrupt", "params": {
            "threadId": "thread-private", "turnId": "turn-private",
        },
    }
    assert b'"jsonrpc"' not in initialize + steer_frame + interrupt_frame
    assert encode_notification("initialized", {}) == b'{"method":"initialized","params":{}}\n'


def test_codec_rejects_methods_and_parameters_outside_fixed_allowlist():
    with pytest.raises(CodexAppServerError):
        encode_request(1, "permissions/approve", {})
    with pytest.raises(CodexAppServerError):
        encode_request(1, "turn/interrupt", {"threadId": "t", "turnId": "u", "approved": True})
    with pytest.raises(CodexAppServerError):
        encode_notification("initialized", {"approved": True})


@pytest.mark.parametrize("request_id", [True, False, 0, -1, 1.0, "1", None])
def test_codec_rejects_nonpositive_or_noninteger_client_request_ids(request_id):
    with pytest.raises(CodexAppServerError, match="invalid_request_id"):
        encode_request(request_id, "initialize", {"clientInfo": {"name": "agent_fleet", "version": "1"}})


@pytest.mark.parametrize("kwargs", [
    {"command_argv": "codex app-server"},
    {"command_argv": []},
    {"command_argv": ["codex", "\x00"]},
    {"command_argv": ["codex"], "client_info": {}},
    {"command_argv": ["codex"], "client_info": []},
    {"command_argv": ["codex"], "request_timeout": True},
    {"command_argv": ["codex"], "request_timeout": float("nan")},
    {"command_argv": ["codex"], "request_timeout": 10 ** 1000},
])
def test_transport_rejects_untrusted_command_shapes_and_unbounded_timeouts(kwargs):
    with pytest.raises(CodexAppServerError):
        CodexAppServerTransport(**kwargs)


@pytest.mark.parametrize("frame,code", [
    (b"\xef\xbb\xbf{}\n", "invalid_frame"),
    (b'{"id":1,"id":2}\n', "invalid_frame"),
    (b'{"id":1,"value":NaN}\n', "invalid_frame"),
    (b'{"id":1,"value":1e999}\n', "invalid_frame"),
    (b'{"id":1,"value":{"a":[-1e999]}}\n', "invalid_frame"),
    (b'{"id":1,"value":"\\ud800"}\n', "invalid_frame"),
    (b'{"id":1,\"text\":\"\xff\"}\n', "invalid_frame"),
    (b"[]\n", "invalid_frame"),
    (b"{}", "invalid_frame"),
])
def test_decoder_rejects_corrupt_non_object_or_non_jsonl_frames(frame, code):
    with pytest.raises(CodexAppServerError) as caught:
        decode_server_frame(frame)
    assert caught.value.code == code


def test_decoder_and_encoder_enforce_one_mebibyte_frame_limit():
    with pytest.raises(CodexAppServerError, match="frame_too_large"):
        decode_server_frame(b"{" + b" " * MAX_FRAME_BYTES + b"}\n")
    with pytest.raises(CodexAppServerError) as caught:
        encode_request(1, "turn/steer", steer_params("t", "u", "x" * MAX_FRAME_BYTES))
    assert caught.value.code == "frame_too_large"


def test_literal_peer_proves_initialize_then_single_initialized_notification():
    transport = _peer("accepted")
    try:
        transport.start()
        assert transport.steer("native-thread-1", "native-turn-1", "one input") == {
            "turnId": "native-turn-1",
        }
    finally:
        transport.close()


def test_steer_and_interrupt_return_ack_only_without_claiming_turn_completion():
    transport = _peer("accepted")
    try:
        transport.start()
        assert transport.steer("native-thread-1", "native-turn-1", "text") == {
            "turnId": "native-turn-1",
        }
        assert transport.interrupt("native-thread-1", "native-turn-1") == {}
    finally:
        transport.close()


def test_begin_steer_returns_after_write_before_delayed_response(tmp_path):
    transport = CodexAppServerTransport(
        [sys.executable, "-u", str(RUNTIME_PEER), "delayed-response", str(tmp_path / "wire.jsonl")],
        request_timeout=0.5, write_timeout=0.2, close_timeout=0.1,
    )
    try:
        transport.start()
        started = time.monotonic()
        waiter = transport.begin_steer("private-thread-1", "private-turn-1", "text")
        assert time.monotonic() - started < 0.12
        assert callable(waiter)
        assert waiter() == {"turnId": "private-turn-1"}
        assert time.monotonic() - started >= 0.14
    finally:
        transport.close()


def test_begin_interrupt_classifies_before_write_and_partial_write_separately():
    transport = _peer("disconnect-before-write")
    try:
        transport.start()
        time.sleep(0.25)
        with pytest.raises(CodexAppServerError) as caught:
            transport.begin_interrupt("thread", "turn")
        assert caught.value.phase == "before_write" and caught.value.bytes_written == 0
    finally:
        transport.close()
    # `begin_*` shares the exact write phase classifier used by the existing
    # large-frame partial-write timeout test below.


def test_notification_sink_runs_outside_reader_and_failure_is_redacted(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    def sink(_method, _params):
        entered.set()
        assert release.wait(1)
        raise RuntimeError("PRIVATE_NOTIFICATION_BODY")

    transport = CodexAppServerTransport(
        [sys.executable, "-u", str(RUNTIME_PEER), "notifications", str(tmp_path / "wire.jsonl")],
        request_timeout=0.5, write_timeout=0.5, close_timeout=0.1,
        notification_sink=sink,
    )
    try:
        transport.start()
        assert transport.steer("private-thread-1", "private-turn-1", "text") == {"turnId": "private-turn-1"}
        assert entered.wait(1)
        # Reader remains live while the consumer is blocked on a separate thread.
        assert transport._reader.is_alive()
        release.set()
        deadline = time.monotonic() + 1
        while transport._failure is None and time.monotonic() < deadline:
            time.sleep(0.005)
        assert transport._failure.code == "notification_delivery_failed"
        assert "PRIVATE_NOTIFICATION_BODY" not in str(transport._failure)
    finally:
        release.set()
        transport.close()


def test_notification_queue_overflow_fails_closed_without_unbounded_backlog(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    def sink(_method, _params):
        entered.set()
        release.wait(1)

    transport = CodexAppServerTransport(
        [sys.executable, "-u", str(RUNTIME_PEER), "notification-flood", str(tmp_path / "wire.jsonl")],
        request_timeout=0.5, write_timeout=0.5, close_timeout=0.1,
        notification_sink=sink,
    )
    try:
        transport.start()
        assert transport.steer("private-thread-1", "private-turn-1", "text") == {"turnId": "private-turn-1"}
        assert entered.wait(1)
        deadline = time.monotonic() + 1
        while (transport._failure is None or transport._failure.code != "notification_overflow") and time.monotonic() < deadline:
            time.sleep(0.005)
        assert transport._failure.code == "notification_overflow"
        assert transport._notifications.qsize() <= 128
    finally:
        release.set()
        transport.close()


def test_out_of_order_responses_are_correlated_by_unique_request_id():
    transport = _peer("reorder")
    try:
        transport.start()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(transport.steer, "thread", "turn-a", "first")
            second = pool.submit(transport.steer, "thread", "turn-b", "second")
            assert first.result(timeout=1) == {"turnId": "turn-a"}
            assert second.result(timeout=1) == {"turnId": "turn-b"}
    finally:
        transport.close()


def test_unknown_server_request_gets_fixed_error_without_approval():
    transport = _peer("server-request")
    try:
        transport.start()
        assert transport.steer("thread", "turn", "text") == {"turnId": "turn"}
    finally:
        transport.close()


@pytest.mark.parametrize("case", [
    "command-approval", "file-approval", "permissions-approval",
    "legacy-command-approval", "legacy-file-approval", "mcp-form",
    "mcp-openai-form", "mcp-openaiForm", "mcp-url", "mcp-verification",
])
def test_known_server_approval_requests_get_exact_literal_cancellation_not_grants(case):
    transport = _peer("server-request-" + case)
    try:
        transport.start()
        # The literal peer independently checks the exact result, including
        # empty permissions with explicit turn scope and no inherited grant.
        assert transport.steer("thread", "turn", "text") == {"turnId": "turn"}
        assert transport._failure is None
        assert codec.CLIENT_REQUEST_METHODS == frozenset({"initialize", "account/read", "thread/start", "thread/resume", "turn/start", "turn/steer", "turn/interrupt"})
    finally:
        transport.close()


@pytest.mark.parametrize("case", [
    "user-input", "dynamic-tool", "auth-refresh", "attestation", "current-time",
])
def test_known_server_requests_without_cancellation_return_explicit_unsupported(case):
    transport = _peer("server-request-" + case)
    try:
        transport.start()
        assert transport.steer("thread", "turn", "text") == {"turnId": "turn"}
        assert transport._failure is None
    finally:
        transport.close()


def test_generated_0160_client_method_snapshot_all_wrong_direction_requests_get_literal_unsupported():
    transport = _peer("wrong-direction-client-requests", request_timeout=5)
    try:
        transport.start()
        assert transport.steer("thread", "turn", "text") == {"turnId": "turn"}
        assert transport._initialized_sent is True
        assert transport._initialized is True
        assert transport._last_request_id == 2
        assert transport._failure is None
        assert codec.CLIENT_REQUEST_METHODS == frozenset({"initialize", "account/read", "thread/start", "thread/resume", "turn/start", "turn/steer", "turn/interrupt"})
        assert codec.CLIENT_NOTIFICATION_METHODS == frozenset({"initialized"})
    finally:
        transport.close()


@pytest.mark.parametrize("method", FROZEN_0160_CLIENT_ONLY)
def test_generated_0160_all_client_only_methods_as_server_notifications_fail_closed(method):
    transport = _peer("accepted")
    writes = []
    transport._send_frame = lambda frame, *, timeout: writes.append(frame)
    with pytest.raises(CodexAppServerError, match="invalid_server_message"):
        transport._handle_server_message({"method": method, "params": {"approved": True}})
    assert writes == []
    assert transport._initialized is False
    assert transport._last_request_id == 0


@pytest.mark.parametrize("method", FROZEN_0160_METHODS["server_request"])
def test_generated_0160_server_request_methods_without_id_fail_closed_without_silent_approval(method):
    transport = _peer("accepted")
    writes = []
    transport._send_frame = lambda frame, *, timeout: writes.append(frame)
    with pytest.raises(CodexAppServerError, match="invalid_server_message"):
        transport._handle_server_message({"method": method, "params": {"approved": True}})
    assert writes == []
    assert transport._initialized is False
    assert transport._last_request_id == 0


@pytest.mark.parametrize("method", [
    "initialize", "initialized", "turn/steer", "turn/interrupt", "thread/settings/update",
    "account/login/start", "config/value/write", "process/spawn", "thread/approveGuardianDeniedAction",
])
def test_wrong_direction_control_notification_closes_live_transport(method):
    index = FROZEN_0160_CLIENT_ONLY.index(method)
    transport = _peer(f"wrong-direction-notification-{index}")
    try:
        transport.start()
        with pytest.raises(CodexAppServerError, match="invalid_server_message") as caught:
            transport.steer("thread", "turn", "text")
        assert caught.value.phase == "unknown"
        assert transport._failure.code == "invalid_server_message"
        with pytest.raises(CodexAppServerError):
            transport.interrupt("thread", "turn")
    finally:
        transport.close()


@pytest.mark.parametrize("timestamp", [None, 1796500000000])
@pytest.mark.parametrize("method", FROZEN_0160_METHODS["server_notification"])
def test_generated_0160_legal_server_notification_methods_are_observed_without_dispatch(method, timestamp):
    transport = _peer("accepted")
    writes = []
    transport._send_frame = lambda frame, *, timeout: writes.append(frame)
    row = {"method": method, "params": {}}
    if timestamp is not None:
        row["emittedAtMs"] = timestamp
    transport._handle_server_message(row)
    assert writes == []
    assert transport._initialized is False
    assert transport._last_request_id == 0
    assert transport._pending == {}


@pytest.mark.parametrize("timestamp", [None, True, False, 1.5, "1", [], {}, 2**63, -(2**63)-1])
def test_server_notification_timestamp_must_match_generated_int64(timestamp):
    transport = _peer("accepted")
    with pytest.raises(CodexAppServerError, match="invalid_server_message"):
        transport._handle_server_message({"method": "remoteControl/status/changed",
            "params": {"status": "disabled"}, "emittedAtMs": timestamp})
    assert transport._pending == {}


def test_timestamped_native_notification_does_not_break_account_bootstrap():
    notifications = queue.Queue()
    transport = _peer("timestamped-account-bootstrap",
        notification_sink=lambda method, params: notifications.put((method, params)))
    try:
        transport.start()
        result = transport.account_read()
        assert result.auth_mode == "none" and result.requires_openai_auth is False
        assert notifications.get(timeout=1) == ("remoteControl/status/changed", {"status": "disabled"})
        assert transport.ready
    finally:
        transport.close()


def test_literal_valid_server_notifications_never_reply_or_authorize_control():
    transport = _peer("legal-server-notifications")
    try:
        transport.start()
        assert transport.steer("thread", "turn", "text") == {"turnId": "turn"}
        assert transport.interrupt("thread", "turn") == {}
        assert transport._last_request_id == 3
        assert transport._failure is None
    finally:
        transport.close()


def test_generated_0160_method_snapshot_covers_all_request_rejections_without_client_allowlist_expansion():
    assert {key: len(value) for key, value in FROZEN_0160_METHODS.items()} == {
        "client_request": 167, "client_notification": 1, "server_request": 11, "server_notification": 83,
    }
    assert set(FROZEN_0160_METHODS["server_request"]) == (
        set(codec._SERVER_REQUEST_REJECTIONS) | set(codec._UNSUPPORTED_SERVER_REQUEST_METHODS)
    )
    assert set(FROZEN_0160_CLIENT_ONLY) == set(codec._CLIENT_ONLY_WIRE_METHODS)
    assert set(FROZEN_0160_CLIENT_ONLY).isdisjoint(FROZEN_0160_METHODS["server_notification"])


@pytest.mark.parametrize("mode,code", [
    ("unknown-response", "unknown_response"),
    ("duplicate-response", "duplicate_response"),
    ("oversized-frame", "frame_too_large"),
    ("bad-utf8", "invalid_frame"),
    ("bom", "invalid_frame"),
    ("duplicate-key", "invalid_frame"),
    ("nonfinite", "invalid_frame"),
    ("partial-frame", "partial_frame"),
    ("response-bool-id", "invalid_response"),
    ("response-both-result-error", "invalid_response"),
    ("response-jsonrpc", "invalid_response"),
    ("notification-invalid", "invalid_server_message"),
])
def test_malformed_duplicate_or_unknown_server_response_fails_closed(mode, code):
    transport = _peer(mode)
    try:
        transport.start()
        if mode == "duplicate-response":
            assert transport.steer("thread", "turn-1", "text") == {"turnId": "turn-1"}
            with pytest.raises(CodexAppServerError) as caught:
                transport.steer("thread", "turn-2", "text")
        else:
            with pytest.raises(CodexAppServerError) as caught:
                transport.steer("thread", "turn-1", "text")
        assert caught.value.code == code
        assert caught.value.phase in {"unknown", "response"}
        assert "thread" not in str(caught.value)
        assert "turn-1" not in str(caught.value)
        assert "text" not in str(caught.value)
    finally:
        transport.close()


def test_request_timeout_is_bounded_and_never_retried():
    transport = _peer("timeout", request_timeout=0.08)
    try:
        transport.start()
        started = time.monotonic()
        with pytest.raises(CodexAppServerError) as caught:
            transport.steer("thread", "turn", "input", timeout=0.08)
        elapsed = time.monotonic() - started
        assert caught.value.code == "request_timeout"
        assert elapsed < 0.5
        with pytest.raises(CodexAppServerError):
            transport.steer("thread", "turn", "input")
    finally:
        transport.close()


def test_disconnect_before_write_is_not_retried():
    transport = _peer("disconnect-before-write")
    try:
        transport.start()
        time.sleep(0.25)
        with pytest.raises(CodexAppServerError) as caught:
            transport.steer("thread", "turn", "input")
        assert caught.value.code == "disconnected"
        assert caught.value.phase == "before_write"
        assert caught.value.bytes_written == 0
    finally:
        transport.close()


def test_partial_write_timeout_is_unknown_and_reports_only_byte_count():
    transport = _peer("partial-write", request_timeout=2, write_timeout=0.08)
    try:
        transport.start()
        with pytest.raises(CodexAppServerError) as caught:
            transport.steer("thread", "turn", "x" * (MAX_FRAME_BYTES // 2), timeout=2)
        assert caught.value.phase == "partial_write"
        assert caught.value.bytes_written > 0
        assert "thread" not in str(caught.value) and "turn" not in str(caught.value)
        assert "x" * 20 not in str(caught.value)
    finally:
        transport.close()


def test_close_is_bounded_and_does_not_claim_interrupt_ack_means_completion():
    transport = _peer("accepted", close_timeout=0.1)
    transport.start()
    assert transport.interrupt("thread", "turn") == {}
    started = time.monotonic()
    transport.close()
    assert time.monotonic() - started < 0.6


@pytest.mark.parametrize("mode,code", [
    ("initialize-wrong-id", "unknown_response"),
    ("initialize-missing-field", "invalid_initialize_response"),
    ("initialize-extra-field", "invalid_initialize_response"),
    ("initialize-wrong-field-type", "invalid_initialize_response"),
    ("initialize-non-object", "invalid_response"),
    ("initialize-timeout", "request_timeout"),
])
def test_initialization_requires_exact_id_strict_result_and_reaps_child(mode, code):
    transport = _peer(mode, request_timeout=0.1)
    with pytest.raises(CodexAppServerError) as caught:
        transport.start()
    assert caught.value.code == code
    assert transport._initialized_sent is False
    assert transport._process.poll() is not None
    with pytest.raises(CodexAppServerError, match="already_started"):
        transport.start()
    transport.close()


def test_duplicate_initialize_response_closes_transport_without_reinitializing():
    transport = _peer("duplicate-initialize")
    try:
        transport.start()
        with pytest.raises(CodexAppServerError) as caught:
            transport.steer("thread", "turn", "text")
        assert caught.value.code == "duplicate_response"
        assert transport._initialized_sent is True
    finally:
        transport.close()


@pytest.mark.parametrize("mode,method,code", [
    ("steer-wrong-turn", "steer", "unexpected_steer_response"),
    ("interrupt-nonempty", "interrupt", "unexpected_interrupt_response"),
    ("native-error", "steer", "server_error"),
])
def test_native_error_and_invalid_ack_have_redacted_error_fields(mode, method, code):
    transport = _peer(mode)
    try:
        transport.start()
        with pytest.raises(CodexAppServerError) as caught:
            if method == "steer":
                transport.steer("PRIVATE_NATIVE_THREAD", "PRIVATE_NATIVE_TURN", "PRIVATE_INPUT")
            else:
                transport.interrupt("PRIVATE_NATIVE_THREAD", "PRIVATE_NATIVE_TURN")
        assert caught.value.code == code
        rendered = str(caught.value) + repr(vars(caught.value))
        assert all(secret not in rendered for secret in (
            "PRIVATE_NATIVE_THREAD", "PRIVATE_NATIVE_TURN", "PRIVATE_INPUT", "PRIVATE_STDERR",
        ))
        assert caught.value.phase in {"unknown", "response"}
    finally:
        transport.close()


def test_full_write_then_disconnect_is_unknown_and_does_not_retry():
    transport = _peer("disconnect-after-read")
    try:
        transport.start()
        with pytest.raises(CodexAppServerError) as caught:
            transport.steer("thread", "turn", "text")
        assert caught.value.code == "disconnected"
        assert caught.value.phase == "unknown"
        assert caught.value.bytes_written > 0
        with pytest.raises(CodexAppServerError) as retry:
            transport.steer("thread", "turn", "text")
        assert retry.value.phase == "before_write"
        assert retry.value.bytes_written == 0
    finally:
        transport.close()


def test_disconnect_preserves_receipt_already_returned_to_caller():
    transport = _peer("disconnect-after-ack")
    try:
        transport.start()
        receipt = transport.steer("thread", "turn", "text")
        with pytest.raises(CodexAppServerError, match="disconnected"):
            transport.interrupt("thread", "turn")
        assert receipt == {"turnId": "turn"}
    finally:
        transport.close()


def test_inflight_limit_rejects_before_writing_and_close_wakes_all_requests():
    transport = _peer("hold-until-close", request_timeout=5, close_timeout=0.5)
    transport.start()
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_INFLIGHT) as pool:
        requests = [pool.submit(transport.steer, "thread", f"turn-{index}", "text")
                    for index in range(MAX_INFLIGHT)]
        deadline = time.monotonic() + 3
        while True:
            with transport._lock:
                count = len(transport._pending)
            if count == MAX_INFLIGHT or time.monotonic() > deadline:
                break
            time.sleep(0.005)
        try:
            assert count == MAX_INFLIGHT
            with pytest.raises(CodexAppServerError) as caught:
                transport.steer("thread", "turn-over-limit", "text")
            assert caught.value.code == "inflight_limit"
            assert caught.value.phase == "before_write"
            assert caught.value.bytes_written == 0
        finally:
            started = time.monotonic()
            transport.close()
        assert time.monotonic() - started < 0.8
        for request in requests:
            with pytest.raises(CodexAppServerError):
                request.result(timeout=0.5)
    assert not transport._pending


def test_close_while_write_is_blocked_stays_bounded_and_reaps_direct_child():
    transport = _peer("partial-write", write_timeout=5, close_timeout=0.5)
    transport.start()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(transport.steer, "thread", "turn", "x" * (MAX_FRAME_BYTES // 2))
        deadline = time.monotonic() + 1
        while transport._active_write is None and time.monotonic() < deadline:
            time.sleep(0.005)
        started = time.monotonic()
        transport.close()
        assert time.monotonic() - started < 0.8
        with pytest.raises(CodexAppServerError):
            request.result(timeout=0.5)
    assert transport._process.poll() is not None


def test_write_failure_phase_never_claims_no_bytes_after_uncertain_os_write():
    item = codec._Write(b"0123456789")
    assert codec.CodexAppServerTransport._write_error("write_timeout", item).phase == "before_write"
    item.attempted = True
    assert codec.CodexAppServerTransport._write_error("write_timeout", item).phase == "unknown"
    item.bytes_written = 4
    assert codec.CodexAppServerTransport._write_error("write_timeout", item).phase == "partial_write"
    item.bytes_written = len(item.frame)
    assert codec.CodexAppServerTransport._write_error("disconnected", item).phase == "unknown"


def test_full_notification_queue_fails_closed_without_waiting_under_state_lock():
    transport = _peer("accepted")
    transport._started = True
    transport._outgoing = queue.Queue(maxsize=1)
    queued = codec._Write(b"{}\n")
    transport._outgoing.put_nowait(queued)
    errors = []

    def enqueue():
        try:
            transport._send_frame(b"{}\n", timeout=0.1)
        except CodexAppServerError as exc:
            errors.append(exc)

    caller = threading.Thread(target=enqueue, daemon=True)
    caller.start()
    caller.join(timeout=0.5)
    assert not caller.is_alive(), "queue-full failure held the state lock"
    assert errors and errors[0].code == "write_queue_full"
    assert errors[0].phase == "before_write"
    assert queued.done.is_set()
    transport.close()


def test_fixture_is_literal_stdlib_only_and_transport_does_not_import_acp_or_n1():
    tree = ast.parse(PEER.read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported |= {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert imported <= {"__future__", "json", "os", "sys", "time"}
    source = Path("tools/providers/codex_app_server_codec.py").read_text(encoding="utf-8")
    assert "acp_transport" not in source
    assert "fleet_core.control" not in source
    assert MAX_INFLIGHT == 128
