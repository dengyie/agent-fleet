"""End-to-end prompt queue wiring across the Hub stores and HTTP boundary.

The lower-level queue tests deliberately use small fakes for receipts.  This
module keeps the cross-store path real: a queue item is promoted to the signed
Supervisor outbox, a machine-authenticated continuation result is persisted by
``ContinuationResultRepository``, and the next queue item is promoted only
after that exact result is observed.
"""
from __future__ import annotations

import importlib
import threading
import time
from pathlib import Path

import pytest

from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.infrastructure.continuation_result_repository import ContinuationResultRepository
from tests.test_prompt_queue_service import OWNER, app, observation  # noqa: F401


def _real_target(app, *, session_id=None):
    """Add a task/session pair whose attempt binding comes from the task store."""
    services = app.extensions["fleet"]["services"]
    account = "pa_" + "a" * 32
    task, created = services["tasks"].task_repo.create_task(
        machine="m1", agent_type="agy", project="fixture",
        instruction="initial turn", requested_by=OWNER,
        provider_account_id=account,
    )
    assert created
    attempt = task["attempt_id"]
    if session_id is None:
        import hashlib
        session_id = "runner_" + hashlib.sha256(b"m1").hexdigest()[:16] + "_" + attempt
    group = "group_queue_integration"
    session_repo = services["sessions"].session_repo
    session_repo.upsert_session({
        "session_id": session_id, "machine_id": "m1", "attempt_id": attempt,
        "process_group_id": group, "managed": True, "agent_family": "agy",
        "capture_quality": "structured",
    })
    session_repo.update_session_metadata(session_id, 1, {
        "runtime_protocol": "acp", "native_identity_state": "verified",
    })
    session_repo.set_capabilities(session_id, ["native_resume"])
    raw = observation()
    raw.update(
        session_id=session_id,
        attempt_id=attempt,
        process_group_id=group,
        provider_account_id=account,
        workspace_registration_identity="c" * 64,
        native_binding_revision="d" * 64,
        node_boot_id="boot_queue_integration",
        observation_sequence=1,
    )
    services["prompt_queue"].ingest_observations("m1", [raw])
    return task, raw


def _ended_result(task, raw, command_id):
    from tests.test_continuation_results import result

    return result(
        command_id=command_id,
        session_id=raw["session_id"],
        task_id=task["task_id"],
        completion={
            "version": 1,
            "machine_id": raw["machine_id"],
            "attempt_id": raw["attempt_id"],
            "process_group_id": raw["process_group_id"],
            "native_binding_revision": raw["native_binding_revision"],
            "node_boot_id": raw["node_boot_id"],
            "end_observed": True,
        },
    )


def test_http_publish_repository_and_dispatcher_promote_one_next_command(app):
    """A real machine result closes one slot and permits exactly one successor."""
    task, raw = _real_target(app)
    services = app.extensions["fleet"]["services"]
    queue = services["prompt_queue"]
    dispatcher = PromptQueueDispatcher(queue, dispatch_enabled=True)
    result_repo = services["continuation_results"].repository
    assert isinstance(result_repo, ContinuationResultRepository)
    # ``tests.test_prompt_queue_service.app`` intentionally configures only
    # supervisor credentials.  Result upload is a runner-authenticated route,
    # so provide the same machine secret at the HTTP auth boundary.
    app.config["RUNNER_CREDENTIALS"] = {"m1": "test-secret"}

    first = queue.submit(raw["session_id"], {"client_token": "integration-q1", "text": "first"}, OWNER)
    second = queue.submit(raw["session_id"], {"client_token": "integration-q2", "text": "second"}, OWNER)
    assert first["item"]["item_id"] != second["item"]["item_id"]
    assert dispatcher.tick().promoted == 1
    commands = services["supervisor"].poll("m1")
    assert len(commands) == 1
    first_command = commands[0]
    assert first_command["reason_code"] == "queued_followup"
    assert first_command["payload"] == {"text": "first"}

    value = _ended_result(task, raw, first_command["command_id"])
    response = app.test_client().post(
        "/api/runner-continuation-results", json=value,
        headers={"X-Runner-Credential": "m1:test-secret"},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json() == {
        "ok": True, "command_id": first_command["command_id"], "stored": True,
    }
    assert result_repo.get(raw["session_id"], first_command["command_id"])["completion"] == value["completion"]

    # The HTTP upload alone cannot prove the node has become idle.  A fresh,
    # ordered machine observation supplies the second half of the boundary.
    queue.ingest_observations("m1", [{**raw, "observation_sequence": 2, "state": "idle", "end_observed": True}])
    assert dispatcher.tick().promoted == 1
    successor = services["supervisor"].poll("m1")
    assert len(successor) == 1
    assert successor[0]["command_id"] != first_command["command_id"]
    assert successor[0]["payload"] == {"text": "second"}
    assert dispatcher.tick().promoted == 0

    # The immutable result repository and the outbox both make retries
    # idempotent; the original command cannot produce another successor.
    replay = app.test_client().post(
        "/api/runner-continuation-results", json=value,
        headers={"X-Runner-Credential": "m1:test-secret"},
    )
    assert replay.status_code == 200 and replay.get_json()["stored"] is False
    assert len(services["supervisor"].poll("m1")) == 0


def test_main_assistant_direct_append_shares_queue_lane(app):
    """The main-assistant adapter uses the same Supervisor lane as queue items."""
    from hub.application.agent_session_service import AgentSessionService
    from hub.application.errors import ApplicationError

    _, raw = _real_target(app)
    services = app.extensions["fleet"]["services"]
    services["prompt_queue"].submit(raw["session_id"], {"client_token": "assistant-q", "text": "queued"}, OWNER)
    assistant = AgentSessionService(
        services["sessions"], observe=services["observe"], supervisor=services["supervisor"],
    )
    with pytest.raises(ApplicationError) as caught:
        assistant.execute(
            tool="session.send_message",
            arguments={"session_id": raw["session_id"], "text": "direct"},
            owner_id=OWNER,
            command_id="assistant-direct-command",
        )
    assert caught.value.code in {"queue_pending", "session_busy"}
    assert services["supervisor"].poll("m1") == []


def test_queue_lifecycle_is_explicit_and_shutdown_reclaims_thread(app):
    """Import/construction is inert; only the explicit lifecycle starts a thread."""
    module = importlib.import_module("hub.application.prompt_queue_dispatcher")
    assert not any(t.name == "prompt-queue-dispatcher" for t in threading.enumerate())
    stop = module.start_prompt_queue_dispatcher(
        app.extensions["fleet"]["services"]["prompt_queue_dispatcher"], interval_s=1,
    )
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not any(
                t.name == "prompt-queue-dispatcher" and t.is_alive()
                for t in threading.enumerate()):
            time.sleep(0.01)
        assert any(t.name == "prompt-queue-dispatcher" and t.is_alive() for t in threading.enumerate())
    finally:
        stop()
    assert not any(t.name == "prompt-queue-dispatcher" and t.is_alive() for t in threading.enumerate())


@pytest.mark.parametrize(
    "queue_enabled,dispatch_enabled,raises",
    [(False, False, False), (True, False, False), (True, True, False), (False, True, True)],
)
def test_from_root_queue_gate_dependency_matrix(tmp_path, queue_enabled, dispatch_enabled, raises):
    kwargs = dict(
        dev_operator=OWNER,
        session_repositories_enabled=queue_enabled,
        supervisor_enabled=queue_enabled,
        supervisor_signing_raw=bytes(range(32)) if queue_enabled else None,
        session_encryption_raw=bytes(range(32)) if queue_enabled else None,
        supervisor_credentials={"m1": "test-secret"} if queue_enabled else None,
        prompt_queue_enabled=queue_enabled,
        prompt_queue_dispatch_enabled=dispatch_enabled,
    )
    if raises:
        with pytest.raises(ValueError, match="prompt queue dispatch requires queue gate"):
            FleetConfig.from_root(tmp_path, **kwargs)
        return
    config = FleetConfig.from_root(tmp_path, **kwargs)
    app = create_app(config)
    services = app.extensions["fleet"]["services"]
    assert ("prompt_queue" in services) is queue_enabled
    if queue_enabled:
        assert services["prompt_queue_dispatcher"].dispatch_enabled is dispatch_enabled


@pytest.mark.parametrize(
    "env,queue_enabled,dispatch_enabled,raises",
    [
        ({}, False, False, False),
        ({"AGENT_FLEET_PROMPT_QUEUE_ENABLED": "1"}, True, False, False),
        ({"AGENT_FLEET_PROMPT_QUEUE_ENABLED": "1", "AGENT_FLEET_PROMPT_QUEUE_DISPATCH_ENABLED": "on"}, True, True, False),
        ({"AGENT_FLEET_PROMPT_QUEUE_DISPATCH_ENABLED": "1"}, False, False, True),
    ],
)
def test_web_env_queue_gate_matrix(monkeypatch, tmp_path, env, queue_enabled, dispatch_enabled, raises):
    import base64
    import json
    from hub import web

    monkeypatch.setattr(web, "FLEET_HOME", Path(tmp_path))
    for key in ("AGENT_FLEET_PROMPT_QUEUE_ENABLED", "AGENT_FLEET_PROMPT_QUEUE_DISPATCH_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(
        "AGENT_FLEET_SUPERVISOR_SIGNING_KEY",
        base64.b64encode(bytes(range(32))).decode("ascii"),
    )
    monkeypatch.setenv("AGENT_FLEET_SUPERVISOR_CREDENTIALS", json.dumps({"m1": "test-secret"}))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    kwargs = dict(
        require_token=False,
        serve_frontend=False,
        dev_operator=OWNER,
        session_repositories_enabled=True,
        supervisor_enabled=True,
        session_encryption_raw=bytes(range(32)),
    )
    if raises:
        with pytest.raises(ValueError, match="prompt queue dispatch requires queue gate"):
            web.make_app(**kwargs)
        return
    result = web.make_app(**kwargs)
    services = result.extensions["fleet"]["services"]
    assert ("prompt_queue" in services) is queue_enabled
    if queue_enabled:
        assert services["prompt_queue_dispatcher"].dispatch_enabled is dispatch_enabled


def test_explicit_from_web_queue_gate_overrides_environment(monkeypatch, tmp_path):
    import base64
    import json
    from hub import web

    monkeypatch.setattr(web, "FLEET_HOME", Path(tmp_path))
    monkeypatch.setenv("AGENT_FLEET_PROMPT_QUEUE_ENABLED", "1")
    monkeypatch.setenv("AGENT_FLEET_PROMPT_QUEUE_DISPATCH_ENABLED", "1")
    monkeypatch.setenv(
        "AGENT_FLEET_SUPERVISOR_SIGNING_KEY",
        base64.b64encode(bytes(range(32))).decode("ascii"),
    )
    monkeypatch.setenv("AGENT_FLEET_SUPERVISOR_CREDENTIALS", json.dumps({"m1": "test-secret"}))
    result = web.make_app(
        require_token=False, serve_frontend=False, dev_operator=OWNER,
        session_repositories_enabled=True, supervisor_enabled=True,
        session_encryption_raw=bytes(range(32)),
        prompt_queue_enabled=False, prompt_queue_dispatch_enabled=False,
    )
    assert "prompt_queue" not in result.extensions["fleet"]["services"]
