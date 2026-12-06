"""Independent Pi JSONL evidence; exact-turn Fleet controls remain unsupported."""
from __future__ import annotations

import concurrent.futures
import dataclasses
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from tools.providers import pi_rpc as pi

PEER = Path(__file__).parent / "fixtures" / "providers" / "pi_rpc_peer.py"


def peer(mode="accepted", *, log=None, **kwargs):
    argv = [sys.executable, "-u", str(PEER), mode]
    if log is not None:
        argv.append(str(log))
    return pi.PiRpcTransport(argv, request_timeout=kwargs.pop("request_timeout", 0.5),
        write_timeout=kwargs.pop("write_timeout", 0.3), close_timeout=0.15, **kwargs)


def wait_until(predicate, timeout=1):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("bounded private observation did not arrive")
        time.sleep(0.005)


def test_exact_literal_serializers_and_fixed_command_allowlist():
    assert pi.CLIENT_COMMANDS == frozenset({"steer", "abort", "get_state"})
    assert pi.steer_command("ri_1", "补充\u2028第二行\u2029") == {
        "id": "ri_1", "type": "steer", "message": "补充\u2028第二行\u2029",
    }
    assert pi.abort_command("ri_2") == {"id": "ri_2", "type": "abort"}
    assert pi.state_command("ri_3") == {"id": "ri_3", "type": "get_state"}
    frame = pi.encode_command("ri_1", "steer", {"message": "补充\n\u2028\u2029"})
    assert frame.count(b"\n") == 1 and frame.endswith(b"\n")
    assert json.loads(frame)["message"] == "补充\n\u2028\u2029"
    assert b"jsonrpc" not in frame and b"streamingBehavior" not in frame


@pytest.mark.parametrize("command,params", [
    ("prompt", {"message": "x", "streamingBehavior": "steer"}), ("follow_up", {"message": "x"}),
    ("clear_queue", {}), ("bash", {"command": "echo x"}), ("set_model", {}),
    ("abort", {"expectedTurnId": "native-turn"}), ("get_state", {"sessionId": "private"}),
    ("steer", {"message": "x", "expectedTurnId": "private"}), ([], {}),
    ("steer", {"message": ""}), ("steer", {"message": "\ud800"}),
    ("steer", {"message": 1}),
])
def test_unsupported_commands_and_extra_authority_fields_never_serialize(command, params):
    with pytest.raises(pi.PiRpcError):
        pi.encode_command("ri_1", command, params)


@pytest.mark.parametrize("request_id", [None, True, 1, "", "a" * 129, "white space", "\ud800"])
def test_request_id_is_a_bounded_explicit_string(request_id):
    with pytest.raises(pi.PiRpcError, match="invalid_request_id"):
        pi.encode_command(request_id, "get_state")


@pytest.mark.parametrize("frame", [
    b"{}", b"[]\n", b"null\n", b"\xef\xbb\xbf{}\n", b'{"type":"x","type":"y"}\n',
    b'{"type":"x","value":NaN}\n', b'{"type":"x","value":1e999}\n',
    b'{"type":"x","value":"\\ud800"}\n', b'{"type":"x","value":"\xff"}\n',
    b'{"type":\n"agent_start"}\n', b'{}\n{}\n',
])
def test_decoder_rejects_non_utf8_duplicate_keys_nonfinite_and_non_jsonl(frame):
    with pytest.raises(pi.PiRpcError, match="invalid_frame"):
        pi.decode_frame(frame)


def test_decoder_splits_only_lf_and_accepts_crlf():
    frame = '{"type":"message_end","text":"one\u2028two\u2029three"}\r\n'.encode()
    assert pi.decode_frame(frame)["text"] == "one\u2028two\u2029three"


def test_frame_limit_is_one_mebibyte_including_lf():
    assert pi.MAX_FRAME_BYTES == 1 << 20
    with pytest.raises(pi.PiRpcError, match="frame_too_large"):
        pi.decode_frame(b"{" + b" " * pi.MAX_FRAME_BYTES + b"}\n")
    with pytest.raises(pi.PiRpcError, match="frame_too_large"):
        pi.encode_command("ri_1", "steer", {"message": "x" * pi.MAX_FRAME_BYTES})


@pytest.mark.parametrize("disposition", ["queued", "handled"])
def test_wire_ack_disposition_is_not_completion_or_writer_release(disposition):
    with peer("handled" if disposition == "handled" else "accepted") as transport:
        reply = transport.steer("ri_1", "hello")
        assert (reply.request_id, reply.command, reply.state, reply.disposition) == (
            "ri_1", "steer", "accepted", disposition)
        assert reply.reason_code == "native_ack"
        assert reply.completion_observed is False and reply.writer_released is False
        with pytest.raises(dataclasses.FrozenInstanceError):
            reply.state = "unknown"


def test_native_error_is_correlated_rejected_receipt_without_sensitive_message():
    with peer("native-error") as transport:
        reply = transport.steer("ri_1", "secret input")
        assert reply.state == "rejected" and reply.reason_code == "native_error"
        assert "secret" not in repr(reply) and "/private" not in repr(reply)
        assert transport.ready is True


def test_async_response_reorder_correlates_id_and_command():
    with peer("reorder") as transport:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(transport.steer, "ri_1", "first")
            second = pool.submit(transport.get_state, "ri_2")
            first, second = first.result(), second.result()
        assert (first.request_id, first.command) == ("ri_1", "steer")
        assert (second.request_id, second.command) == ("ri_2", "get_state")
        assert second.snapshot.pending_message_count == 1


@pytest.mark.parametrize("mode", ["wrong-command", "wrong-id", "numeric-id", "missing-id",
    "invalid-success", "missing-disposition", "started-disposition", "extension-ui"])
def test_bad_response_or_unsupported_interaction_fails_unknown_without_fallback(mode, tmp_path):
    log = tmp_path / "wire.jsonl"
    with peer(mode, log=log) as transport:
        with pytest.raises(pi.PiRpcError) as caught:
            transport.steer("ri_1", "secret input")
        assert caught.value.phase == "unknown"
        assert "secret" not in str(caught.value)
        assert len(log.read_bytes().splitlines()) == 1


def test_begin_returns_after_bounded_write_and_waiter_never_replays():
    with peer("late-ack") as transport:
        started = time.monotonic()
        waiter = transport.begin_request("ri_1", "steer", {"message": "one input"})
        assert callable(waiter) and time.monotonic() - started < 0.15
        reply = waiter()
        assert time.monotonic() - started >= 0.16
        assert waiter() is reply


@pytest.mark.parametrize("mode", ["ack-then-disconnect", "duplicate-response", "malformed-after-ack"])
def test_first_observed_ack_is_immutable_even_before_waiter_runs(mode):
    with peer(mode) as transport:
        waiter = transport.begin_request("ri_1", "steer", {"message": "hello"})
        wait_until(lambda: not transport.ready)
        first = waiter()
        assert first.state == "accepted" and waiter() is first


def test_timeout_first_receipt_stays_unknown_and_never_retries(tmp_path):
    log = tmp_path / "wire.jsonl"
    with peer("late-ack", log=log, request_timeout=0.05) as transport:
        waiter = transport.begin_request("ri_1", "steer", {"message": "once"})
        for _ in range(2):
            with pytest.raises(pi.PiRpcError) as caught:
                waiter()
            assert caught.value.code == "request_timeout" and caught.value.phase == "unknown"
        assert len(log.read_bytes().splitlines()) == 1


def test_delayed_waiter_cannot_accept_a_response_that_arrived_after_its_deadline():
    with peer("late-ack", request_timeout=0.05) as transport:
        waiter = transport.begin_request("ri_1", "steer", {"message": "once"})
        time.sleep(0.24)
        with pytest.raises(pi.PiRpcError, match="request_timeout") as caught:
            waiter()
        assert caught.value.phase == "unknown"


def test_delayed_waiter_retains_a_response_observed_before_its_deadline():
    with peer(request_timeout=0.05) as transport:
        waiter = transport.begin_request("ri_1", "steer", {"message": "once"})
        time.sleep(0.09)
        assert waiter().state == "accepted"


@pytest.mark.parametrize("mode", ["fragmented", "crlf"])
def test_actual_pipe_fragmentation_utf8_unicode_separators_and_crlf(mode):
    with peer(mode) as transport:
        assert transport.get_state("ri_1").snapshot.message_count == 5
        assert transport.steer("ri_2", "补充\u2028消息\u2029").state == "accepted"


@pytest.mark.parametrize("mode,code", [("partial-frame", "partial_frame"), ("oversized-frame", "frame_too_large")])
def test_reader_enforces_bounded_stream_buffer_before_a_complete_record(mode, code):
    with peer(mode) as transport:
        with pytest.raises(pi.PiRpcError, match=code) as caught:
            transport.steer("ri_1", "hello")
        assert caught.value.phase == "unknown"


def test_disconnect_before_write_has_zero_native_bytes():
    with peer("disconnect-before-write") as transport:
        wait_until(lambda: not transport.ready)
        with pytest.raises(pi.PiRpcError) as caught:
            transport.steer("ri_1", "do not write")
        assert caught.value.phase == "before_write" and caught.value.bytes_written == 0


def test_disconnect_after_write_is_unknown(tmp_path):
    log = tmp_path / "wire.jsonl"
    with peer("disconnect-after-write", log=log) as transport:
        with pytest.raises(pi.PiRpcError) as caught:
            transport.steer("ri_1", "once")
        assert caught.value.phase == "unknown" and caught.value.bytes_written > 0
        assert len(log.read_bytes().splitlines()) == 1


def test_blocked_pipe_write_has_bounded_uncertainty_and_no_retry():
    with peer("stall-stdin", request_timeout=0.2, write_timeout=0.05) as transport:
        started = time.monotonic()
        with pytest.raises(pi.PiRpcError) as caught:
            transport.steer("ri_1", "x" * 700_000)
        assert caught.value.code == "write_timeout"
        assert caught.value.phase in {"partial_write", "unknown"}
        assert time.monotonic() - started < 0.8


def test_echo_state_and_agent_events_never_supply_missing_steer_receipt():
    with peer("events-only", request_timeout=0.06) as transport:
        with pytest.raises(pi.PiRpcError, match="request_timeout") as caught:
            transport.steer("ri_1", "echoed input")
        assert caught.value.phase == "unknown"


def test_events_are_private_sanitized_observations_and_not_command_correlations():
    events = []
    with peer("events-before-ack", notification_sink=events.append) as transport:
        reply = transport.steer("ri_1", "hello")
        wait_until(lambda: len(events) == 2)
        assert reply.state == "accepted" and reply.completion_observed is False
        assert [event.kind for event in events] == ["tool_execution_start", "agent_end"]
        assert all(event.completion_observed is False for event in events)
        assert "secret" not in repr(events) and "/private" not in repr(events)


@pytest.mark.parametrize("mode", ["notification-count-overflow", "notification-byte-overflow"])
def test_notification_buffer_has_bounded_count_and_aggregate_bytes(mode):
    release = threading.Event()
    def blocked_observer(_event):
        release.wait(1)
    transport = peer(mode, notification_sink=blocked_observer)
    try:
        transport.start()
        with pytest.raises(pi.PiRpcError, match="notification_overflow"):
            transport.get_state("ri_1")
    finally:
        release.set()
        transport.close()


def test_observer_error_is_redacted_and_fails_closed():
    def fail(_event):
        raise RuntimeError("secret callback /private/path")
    with peer("events-only", notification_sink=fail) as transport:
        with pytest.raises(pi.PiRpcError, match="notification_delivery_failed") as caught:
            transport.steer("ri_1", "input")
        assert "secret" not in str(caught.value)


def test_get_state_is_sanitized_snapshot_and_cannot_prove_input_receipt():
    with peer() as transport:
        reply = transport.get_state("ri_1")
        assert reply.command == "get_state" and reply.disposition is None
        assert dataclasses.asdict(reply.snapshot) == {
            "is_streaming": False, "is_compacting": False,
            "message_count": 5, "pending_message_count": 1,
        }
        assert reply.completion_observed is False and reply.writer_released is False
        assert "private" not in repr(reply) and not hasattr(reply.snapshot, "session_id")


def test_invalid_state_schema_cannot_be_used_for_reconcile():
    with peer("invalid-state") as transport:
        with pytest.raises(pi.PiRpcError) as caught:
            transport.get_state("ri_1")
        assert caught.value.phase == "unknown"


def test_duplicate_request_ids_and_bounded_history_reject_before_write(monkeypatch, tmp_path):
    monkeypatch.setattr(pi, "MAX_REQUEST_IDS", 2)
    log = tmp_path / "wire.jsonl"
    with peer(log=log) as transport:
        transport.get_state("ri_1")
        with pytest.raises(pi.PiRpcError, match="duplicate_request_id") as caught:
            transport.abort("ri_1")
        assert caught.value.phase == "before_write"
        transport.get_state("ri_2")
        with pytest.raises(pi.PiRpcError, match="request_limit"):
            transport.get_state("ri_3")
        assert len(log.read_bytes().splitlines()) == 2


def test_inflight_limit_does_not_write_an_additional_command(monkeypatch, tmp_path):
    monkeypatch.setattr(pi, "MAX_INFLIGHT", 1)
    log = tmp_path / "wire.jsonl"
    with peer("events-only", log=log) as transport:
        transport.begin_request("ri_1", "get_state")
        with pytest.raises(pi.PiRpcError, match="inflight_limit") as caught:
            transport.abort("ri_2")
        assert caught.value.phase == "before_write"
        wait_until(log.exists)
        assert len(log.read_bytes().splitlines()) == 1


def test_abort_ack_idle_end_settled_and_child_end_never_release_writer_or_clear_queue(tmp_path):
    events, log = [], tmp_path / "wire.jsonl"
    with peer("abort-queue", log=log, notification_sink=events.append) as transport:
        assert transport.steer("ri_1", "queued text").disposition == "queued"
        interrupted = transport.abort("ri_2")
        wait_until(lambda: any(event.kind == "tool_execution_end" for event in events))
        assert interrupted.state == "accepted"
        assert interrupted.completion_observed is False and interrupted.writer_released is False
        commands = [json.loads(line)["type"] for line in log.read_bytes().splitlines()]
        assert commands == ["steer", "abort"]
        assert any(event.kind == "agent_start" for event in events)
        assert any(event.kind == "agent_settled" for event in events)


@pytest.mark.parametrize("version", ["1.1.0", "0.84.4", "9.0.0", "unknown"])
def test_probe_cannot_enable_exact_turn_without_native_compare_and_swap(version):
    probe = pi.probe_pi_rpc(version, "--mode <mode> Output mode: text (default), json, or rpc")
    assert probe.rpc_mode_observed is True
    assert probe.exact_turn_eligible is False
    assert probe.steer is False and probe.interrupt is False
    assert pi.PI_RPC_ENABLE_ALLOWLIST == frozenset()


def test_fleet_adapter_is_unsupported_and_does_not_even_call_readonly_probe(tmp_path):
    log = tmp_path / "wire.jsonl"
    with peer("abort-queue", log=log) as transport:
        adapter = pi.PiRpcAdapter(transport)
        assert adapter.capabilities("public-session") == frozenset()
        steer = adapter.steer("public-session", adapter.active_handle, "ri_1", "never native")
        abort = adapter.interrupt("public-session", adapter.active_handle, "ri_2")
        assert (steer.state, steer.reason_code) == ("rejected", "unsupported_version")
        assert (abort.state, abort.reason_code, abort.completion_observed) == (
            "rejected", "unsupported_version", False)
        assert adapter.reconcile("public-session", "ri_1") == {
            "request_id": "ri_1", "state": "rejected", "reason_code": "unsupported_version",
        }
        assert adapter.completion_observed("ri_1") is False and adapter.writer_released() is False
        assert not log.exists()


def test_no_raw_prompt_or_clear_queue_can_escape_to_stdin(tmp_path):
    log = tmp_path / "wire.jsonl"
    with peer(log=log) as transport:
        for command in ("prompt", "clear_queue", "bash", "new_session"):
            with pytest.raises(pi.PiRpcError, match="unsupported_command") as caught:
                transport.begin_request("ri_1", command)
            assert caught.value.phase == "before_write" and caught.value.bytes_written == 0
        assert not log.exists()


def test_observed_source_hashes_document_evidence_but_do_not_enable_any_version():
    assert pi.PI_RPC_OBSERVED_VERSION == "1.1.0"
    assert set(pi.PI_RPC_SOURCE_SHA256) == {"package.json", "docs/rpc.md", "docs/rpc-commands.md",
        "dist/modes/rpc/rpc-mode.js", "dist/modes/rpc/rpc-types.js", "dist/modes/rpc/rpc-types.d.ts",
        "dist/core/agent-session.js"}
    assert all(len(value) == 64 and all(c in "0123456789abcdef" for c in value)
        for value in pi.PI_RPC_SOURCE_SHA256.values())
    assert not pi.PI_RPC_ENABLE_ALLOWLIST


def test_close_is_bounded_idempotent_and_startup_cannot_be_reused():
    transport = peer()
    transport.start()
    with pytest.raises(pi.PiRpcError, match="already_started"):
        transport.start()
    transport.close()
    transport.close()
    with pytest.raises(pi.PiRpcError, match="already_started"):
        transport.start()


def test_spawn_failure_does_not_echo_the_private_executable_path():
    transport = pi.PiRpcTransport(["/private/no-such-pi-executable"])
    try:
        with pytest.raises(pi.PiRpcError, match="spawn_failed") as caught:
            transport.start()
        assert "private" not in str(caught.value)
    finally:
        transport.close()


@pytest.mark.parametrize("kwargs", [
    {"command_argv": "pi --mode rpc"}, {"command_argv": []}, {"command_argv": ["pi", "\x00"]},
    {"command_argv": ["pi"], "request_timeout": True},
    {"command_argv": ["pi"], "write_timeout": float("nan")},
    {"command_argv": ["pi"], "request_timeout": 10 ** 1000},
    {"command_argv": ["pi"], "notification_sink": "callback"},
])
def test_invalid_startup_settings_reject_without_starting_any_cli(kwargs):
    with pytest.raises(pi.PiRpcError):
        pi.PiRpcTransport(**kwargs)
