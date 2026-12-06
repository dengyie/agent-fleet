"""Fixed 0.160.0 bootstrap methods are private protocol primitives, not gates."""
from __future__ import annotations

import json
import queue
import sys
from pathlib import Path

import pytest

from tools.providers import codex_app_server_codec as codec

ROOT = Path(__file__).resolve().parents[1]
PEER = ROOT / "tests/fixtures/providers/codex_app_server_peer.py"


def _peer(mode, *, log=None, **kwargs):
    argv = [sys.executable, "-u", str(PEER), "bootstrap-" + mode]
    if log is not None:
        argv.append(str(log))
    return codec.CodexAppServerTransport(
        argv, request_timeout=kwargs.pop("request_timeout", .5),
        write_timeout=.5, close_timeout=.1, **kwargs,
    )


def test_fixed_bootstrap_builders_have_no_refresh_history_or_turn_overrides(tmp_path):
    cwd = str(tmp_path.resolve())
    assert codec.account_read_params() == {"refreshToken": False}
    start = codec.thread_start_params(cwd, "on-request", "workspace-write", model="model-1", model_provider="provider_1")
    assert start == {"cwd": cwd, "approvalPolicy": "on-request", "sandbox": "workspace-write", "model": "model-1", "modelProvider": "provider_1"}
    assert codec.thread_resume_params("private-thread", cwd, "never", "read-only") == {
        "threadId": "private-thread", "cwd": cwd, "approvalPolicy": "never", "sandbox": "read-only", "excludeTurns": True,
    }
    assert codec.turn_start_params("private-thread", "private prompt") == {
        "threadId": "private-thread", "input": [{"type": "text", "text": "private prompt"}],
    }
    for method, params in [("account/read", codec.account_read_params()), ("thread/start", start),
                           ("turn/start", codec.turn_start_params("t", "x"))]:
        assert json.loads(codec.encode_request(7, method, params)) == {"id": 7, "method": method, "params": params}


@pytest.mark.parametrize("method,params", [
    ("account/read", {}), ("account/read", {"refreshToken": True}),
    ("account/read", {"refreshToken": False, "login": True}),
    ("thread/start", {"cwd": "/private", "approvalPolicy": "never", "sandbox": "read-only", "config": {}}),
    ("thread/resume", {"threadId": "t", "cwd": "/private", "approvalPolicy": "never", "sandbox": "read-only", "excludeTurns": True, "history": []}),
    ("thread/resume", {"threadId": "t", "cwd": "/private", "approvalPolicy": "never", "sandbox": "read-only", "excludeTurns": True, "path": "/private/x"}),
    ("turn/start", {"threadId": "t", "input": [{"type": "text", "text": "x"}], "model": "m"}),
    ("turn/start", {"threadId": "t", "input": [{"type": "text", "text": "x"}], "cwd": "/private"}),
    ("turn/start", {"threadId": "t", "input": [{"type": "text", "text": "x"}], "sandboxPolicy": {"type": "dangerFullAccess"}}),
    ("account/login/start", {}), ("model/list", {}),
])
def test_bootstrap_rejects_general_rpc_shapes_without_writing(method, params):
    with pytest.raises(codec.CodexAppServerError):
        codec.encode_request(2, method, params)


@pytest.mark.parametrize("field,value", [
    ("cwd", "relative"), ("cwd", "/private/../tmp"), ("cwd", "/private//tmp"),
    ("cwd", "/private\x00x"), ("cwd", "/private/\ud800"),
    ("approval_policy", "always"), ("approval_policy", {"granular": {}}),
    ("sandbox", "externalSandbox"), ("sandbox", None),
    ("model", ""), ("model", " model"), ("model", "m\nconfig=true"),
    ("model", "../m"), ("model", "a" * 257), ("model_provider", "https://secret"),
])
def test_thread_recipe_is_canonical_and_strict(tmp_path, field, value):
    params = {"cwd": str(tmp_path.resolve()), "approval_policy": "never", "sandbox": "read-only", "model": "model-1", "model_provider": "openai"}
    params[field] = value
    with pytest.raises(codec.CodexAppServerError, match="invalid_params"):
        codec.thread_start_params(**params)


def test_thread_recipe_rejects_symlink_alias_instead_of_silently_rebinding(tmp_path):
    directory = tmp_path / "real"
    directory.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    with pytest.raises(codec.CodexAppServerError, match="invalid_params"):
        codec.thread_start_params(str(alias), "never", "read-only")


def test_thread_bootstrap_preserves_provider_qualified_model_name(tmp_path):
    transport = _peer("thread-start")
    try:
        transport.start()
        result = transport.start_thread(str(tmp_path.resolve()), "never", "read-only",
            model="vendor/model-1", model_provider="provider_1")
        assert result.model == "vendor/model-1"
    finally:
        transport.close()


@pytest.mark.parametrize("model", ["/model", "vendor/", "vendor//model", "vendor/../model", "vendor/./model"])
def test_qualified_model_requires_nonempty_nonrelative_segments(tmp_path, model):
    with pytest.raises(codec.CodexAppServerError, match="invalid_params"):
        codec.thread_start_params(str(tmp_path.resolve()), "never", "read-only", model=model)


@pytest.mark.parametrize("mode,auth_mode,requires", [
    ("account-api", "apiKey", True), ("account-chatgpt", "chatgpt", True),
    ("account-bedrock", "amazonBedrock", False), ("account-none", "none", True),
    ("account-absent", "none", False),
])
def test_account_read_observes_only_sanitized_auth_mode(mode, auth_mode, requires, capsys):
    transport = _peer(mode)
    try:
        transport.start()
        result = transport.account_read()
        assert isinstance(result, codec.CodexAuthModeObservation)
        assert result.auth_mode == auth_mode
        assert result.requires_openai_auth is requires
        assert not hasattr(result, "account_id") and not hasattr(result, "raw")
        assert not hasattr(result, "email") and not hasattr(result, "workspace_routing")
        assert "PRIVATE" not in repr(result)
        assert capsys.readouterr() == ("", "")
    finally:
        transport.close()


@pytest.mark.parametrize("mode", ["account-bad-bool", "account-bad-type", "account-bad-email", "account-bad-plan", "account-bad-bedrock", "account-bad-routing"])
def test_account_malformed_reply_is_redacted_and_poisons_transport(mode):
    transport = _peer(mode)
    try:
        transport.start()
        with pytest.raises(codec.CodexAppServerError, match="unexpected_account_response") as caught:
            transport.account_read()
        assert caught.value.phase == "unknown"
        assert "PRIVATE" not in str(caught.value)
        assert not transport.ready
    finally:
        transport.close()


@pytest.mark.parametrize("action", ["start", "resume"])
@pytest.mark.parametrize("sandbox", ["read-only", "workspace-write", "danger-full-access"])
def test_thread_bootstrap_binds_recipe_and_returns_private_typed_metadata(tmp_path, action, sandbox, capsys):
    transport = _peer("thread-" + action)
    cwd = str(tmp_path.resolve())
    try:
        transport.start()
        kwargs = {"model": "model-1", "model_provider": "provider_1"}
        if action == "start":
            result = transport.start_thread(cwd, "on-request", sandbox, **kwargs)
        else:
            result = transport.resume_thread("PRIVATE_THREAD", cwd, "on-request", sandbox, **kwargs)
        assert isinstance(result, codec.CodexThreadBootstrap)
        assert (result.thread_id, result.cwd, result.model, result.model_provider) == ("PRIVATE_THREAD", cwd, "model-1", "provider_1")
        assert (result.approval_policy, result.sandbox, result.thread_status) == ("on-request", sandbox, "idle")
        assert result.can_accept_direct_input is True
        assert "PRIVATE" not in repr(result) and cwd not in repr(result)
        assert not hasattr(result, "raw") and not hasattr(result, "preview") and not hasattr(result, "session_id")
        assert capsys.readouterr() == ("", "")
    finally:
        transport.close()


@pytest.mark.parametrize("fault", [
    "cwd", "nested-cwd", "approval", "sandbox", "network", "roots", "provider", "nested-provider", "model",
    "missing-id", "empty-id", "thread-type", "missing-required", "direct-input", "turns", "status", "source", "runtime-roots",
])
def test_thread_reply_cannot_rebind_requested_recipe(tmp_path, fault):
    transport = _peer("thread-bad-" + fault)
    try:
        transport.start()
        with pytest.raises(codec.CodexAppServerError, match="unexpected_thread_response") as caught:
            transport.start_thread(str(tmp_path.resolve()), "on-request", "workspace-write", model="model-1", model_provider="provider_1")
        assert caught.value.phase == "unknown" and "PRIVATE" not in repr(caught.value)
        assert not transport.ready
    finally:
        transport.close()


def test_resume_requires_exact_original_thread_id_even_with_valid_recipe(tmp_path):
    transport = _peer("thread-resume-wrong-id")
    try:
        transport.start()
        with pytest.raises(codec.CodexAppServerError, match="unexpected_thread_response"):
            transport.resume_thread("PRIVATE_THREAD", str(tmp_path.resolve()), "never", "read-only")
    finally:
        transport.close()


def test_old_creation_version_and_original_cli_source_do_not_fake_live_identity(tmp_path):
    transport = _peer("thread-resume-old")
    try:
        transport.start()
        result = transport.resume_thread("PRIVATE_THREAD", str(tmp_path.resolve()), "never", "read-only")
        assert result.thread_id == "PRIVATE_THREAD" and result.can_accept_direct_input is None
    finally:
        transport.close()


@pytest.mark.parametrize("status", ["inProgress", "completed", "interrupted", "failed"])
def test_turn_start_is_exact_thread_ack_and_does_not_claim_completion(status, capsys):
    transport = _peer("turn-" + status)
    try:
        transport.start()
        result = transport.start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        assert isinstance(result, codec.CodexTurnBootstrap)
        assert (result.thread_id, result.turn_id, result.status) == ("PRIVATE_THREAD", "PRIVATE_TURN", status)
        assert result.item_count == 0 and result.items_view == "full"
        assert not hasattr(result, "completed") and not hasattr(result, "writer_released")
        assert not hasattr(result, "raw") and "PRIVATE" not in repr(result)
        assert capsys.readouterr() == ("", "")
    finally:
        transport.close()


def test_early_turn_notifications_use_existing_single_reader_sink():
    events = queue.Queue()
    transport = _peer("turn-early", notification_sink=lambda method, params: events.put((method, params)))
    try:
        transport.start()
        waiter = transport.begin_start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        result = waiter()
        assert result.turn_id == "PRIVATE_TURN"
        for method in ["turn/started", "turn/completed"]:
            observed, params = events.get(timeout=.5)
            assert observed == method
            assert params["threadId"] == result.thread_id and params["turn"]["id"] == result.turn_id
        assert transport._reader.name == "codex-app-server-stdout"
    finally:
        transport.close()


@pytest.mark.parametrize("fault", ["missing-turn", "empty-id", "bad-status", "items", "items-view", "timestamp", "error", "extra-thread"])
def test_turn_malformed_reply_never_becomes_bootstrap_binding(fault):
    transport = _peer("turn-bad-" + fault)
    try:
        transport.start()
        with pytest.raises(codec.CodexAppServerError, match="unexpected_turn_response"):
            transport.start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        assert not transport.ready
    finally:
        transport.close()


def test_bootstrap_full_write_disconnect_is_unknown_and_never_replayed(tmp_path):
    log = tmp_path / "wire.jsonl"
    transport = _peer("disconnect", log=log)
    try:
        transport.start()
        waiter = transport.begin_start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        for _ in range(2):
            with pytest.raises(codec.CodexAppServerError) as caught:
                waiter()
            assert caught.value.code == "disconnected" and caught.value.phase == "unknown"
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        transport.close()


def test_bootstrap_first_receipt_is_immutable_after_disconnect_and_no_replay(tmp_path):
    log = tmp_path / "wire.jsonl"
    transport = _peer("receipt-disconnect", log=log)
    try:
        transport.start()
        waiter = transport.begin_start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        first = waiter()
        assert first.turn_id == "PRIVATE_TURN"
        transport._reader.join(timeout=.5)
        assert not transport.ready
        assert waiter() is first
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        transport.close()


def test_bootstrap_native_error_is_redacted_without_fallback(tmp_path):
    log = tmp_path / "wire.jsonl"
    transport = _peer("native-error", log=log)
    try:
        transport.start()
        waiter = transport.begin_start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        for _ in range(2):
            with pytest.raises(codec.CodexAppServerError) as caught:
                waiter()
            assert caught.value.code == "server_error" and "PRIVATE" not in str(caught.value)
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        transport.close()


def test_bootstrap_waiter_timeout_is_unknown_and_never_replayed(tmp_path):
    log = tmp_path / "wire.jsonl"
    transport = _peer("turn-timeout", log=log, request_timeout=.05)
    try:
        transport.start()
        waiter = transport.begin_start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        for _ in range(2):
            with pytest.raises(codec.CodexAppServerError) as caught:
                waiter()
            assert caught.value.code == "request_timeout" and caught.value.phase == "unknown"
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        transport.close()


def test_bootstrap_first_response_is_immutable_before_late_duplicate(tmp_path):
    log = tmp_path / "wire.jsonl"
    transport = _peer("receipt-duplicate", log=log)
    try:
        transport.start()
        waiter = transport.begin_start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT")
        first = waiter()
        assert first.turn_id == "PRIVATE_TURN"
        transport._reader.join(timeout=.5)
        assert waiter() is first
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        transport.close()
