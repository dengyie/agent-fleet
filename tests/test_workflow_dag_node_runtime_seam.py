"""Schema-2 commands pass Node capability preflight but remain non-executable."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_capability_router import definition
from test_workflow_dag_fixed_test_contract import request as dag_request

from fleet_core.capability import BoundCapability, CapabilityError, TargetBinding
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import (
    PlatformCommand,
    args_hash,
    sign_command,
    verify_command,
)
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION, RemoteTestRequest
from fleet_core.workflow.contract_types import CatalogRef
from tools.platform import workflow_remote_test as consumer_module
from tools.platform.node_capabilities import (
    LocalCapability,
    NodeCapabilityConfig,
    NodeCapabilityFacts,
    NodeCapabilityService,
)
from tools.platform.node_executor import NodeToolExecutor
from tools.platform.workflow_remote_test import NodeRemoteTestExecutor


def _runtime_seam():
    private_key, public_key = generate_ed25519_keypair()
    capability = definition(
        capability_id="coding.test",
        adapter_id="fixed-tests",
        risk="workspace_read",
        retry_class="manual_only",
    )
    action_set = (REMOTE_TEST_ACTION,)
    config = NodeCapabilityConfig(
        1,
        (LocalCapability(capability, action_set),),
        (CatalogRef("coding.test", 1),),
    )
    service = NodeCapabilityService(
        config,
        node_id="node-a",
        observer=lambda: NodeCapabilityFacts("linux", "x86_64", (), 0, 0),
        # The capability was bound while available. The consumer's live
        # availability is tested separately from identity/policy validation.
        available_actions=lambda: frozenset(action_set),
    )

    request = dag_request()
    offer = service.offer(now=100)
    binding = TargetBinding(
        request.node_id,
        offer.offer_revision,
        offer.config_digest,
        "b" * 64,
        (BoundCapability("coding.test", 1, capability.digest),),
        request.payload_hash,
        "e" * 64,
        0,
        0,
    )
    request = replace(request, binding_digest=hashlib.sha256(binding.snapshot).hexdigest())
    context = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    arguments = {**request.payload(), CAPABILITY_ARGUMENT: json.loads(context.snapshot)}
    command = PlatformCommand.create(
        command_id=request.command_id,
        target_node=request.node_id,
        resource_id="workspace-a",
        action=REMOTE_TEST_ACTION,
        arguments=arguments,
        retry_class="manual_only",
        expires_at=150,
        run_id=None,
    ).signed(private_key).as_dict()
    receiver = SimpleNamespace(node_id=request.node_id, public_key=public_key, available=True)
    consumer = NodeRemoteTestExecutor(
        receiver,
        launcher=(),
        clock=lambda: 100,
        should_cancel=lambda: False,
    )
    return SimpleNamespace(
        capability=capability,
        command=command,
        consumer=consumer,
        context=context,
        private_key=private_key,
        request=request,
        service=service,
    )


def _legacy_command(seam):
    request = seam.request
    legacy = RemoteTestRequest(
        request.workflow_id,
        request.generation,
        request.dispatch_token,
        request.payload_hash,
        request.binding_digest,
        request.source_revision,
        request.subject_digest,
        request.receive_receipt.payload(),
    )
    command = PlatformCommand.create(
        command_id=request.command_id,
        target_node=request.node_id,
        resource_id="workspace-a",
        action=REMOTE_TEST_ACTION,
        arguments=legacy.payload(),
        retry_class="manual_only",
        expires_at=150,
        run_id="wf-run-" + request.dispatch_token,
    )
    return seam.context.bind(command).signed(seam.private_key).as_dict()


def _resign(seam, command):
    command["args_hash"] = args_hash(command["arguments"])
    command["signature"] = sign_command(command, seam.private_key)
    return command


def test_schema2_capability_preflight_strips_context_without_rewriting_signed_input():
    seam = _runtime_seam()

    prepared = seam.service.prepare(seam.command, now=100)

    assert CAPABILITY_ARGUMENT not in prepared["arguments"]
    assert prepared["arguments"] == seam.request.payload()
    assert CAPABILITY_ARGUMENT in seam.command["arguments"]


def test_schema2_consumer_runs_identity_validation_even_when_unavailable(monkeypatch):
    seam = _runtime_seam()
    assert seam.consumer.available is False

    async def forbidden_run(*args, **kwargs):
        pytest.fail("schema-2 request reached the legacy fixed-test runner")

    monkeypatch.setattr(seam.consumer, "_run", forbidden_run)
    monkeypatch.setattr(seam.consumer.runner, "run", forbidden_run)
    checked_commands = []

    def verify_original(command, public_key):
        checked_commands.append(command)
        assert command is seam.command
        assert CAPABILITY_ARGUMENT in command["arguments"]
        return verify_command(command, public_key)

    monkeypatch.setattr(consumer_module, "verify_command", verify_original)
    tool = NodeToolExecutor(
        None,
        capability_prepare=lambda command: seam.service.prepare(command, now=100),
        workflow_test_executor=seam.consumer,
    )

    result = tool(seam.command)

    assert result["state"] == "failed"
    assert result["error_code"] == "dag_fixed_test_execution_unavailable"
    assert checked_commands == [seam.command]


def test_legacy_v1_capability_preflight_remains_available_with_nonempty_run_id():
    seam = _runtime_seam()
    command = _legacy_command(seam)

    prepared = seam.service.prepare(command, now=100)

    assert prepared["arguments"]["schema_version"] == 1
    assert CAPABILITY_ARGUMENT not in prepared["arguments"]
    assert command["run_id"] == "wf-run-" + seam.request.dispatch_token


def test_unavailable_consumer_keeps_legacy_v1_capability_unavailable(monkeypatch):
    seam = _runtime_seam()
    calls = []

    def forbidden_execute(command, **kwargs):
        calls.append(command)
        pytest.fail("unavailable schema-1 command should retain the old short circuit")

    monkeypatch.setattr(seam.consumer, "execute", forbidden_execute)
    tool = NodeToolExecutor(
        None,
        capability_prepare=lambda command: seam.service.prepare(command, now=100),
        workflow_test_executor=seam.consumer,
    )

    result = tool(_legacy_command(seam))

    assert result["error_code"] == "capability_unavailable"
    assert calls == []


@pytest.mark.parametrize("marker", [
    {"schema_version": 1}, {"schema_version": True}, {"schema_version": 3},
    {"protocol": "future-protocol"}, {"context_digest": "bad"},
])
@pytest.mark.parametrize("run_id", [None, "wf-run-legacy"])
def test_malformed_schema2_does_not_fall_back_to_v1_when_unavailable(monkeypatch, marker, run_id):
    seam = _runtime_seam()
    command = dict(seam.command)
    command["run_id"] = run_id
    command["arguments"] = dict(command["arguments"])
    command["arguments"].update(marker)
    _resign(seam, command)
    monkeypatch.setattr(RemoteTestRequest, "parse", lambda *args: pytest.fail("malformed DAG fell back to schema 1"))
    tool = NodeToolExecutor(
        None,
        capability_prepare=lambda value: dict(value),
        workflow_test_executor=seam.consumer,
    )

    result = tool(command)

    assert result["state"] == "failed"
    assert result["error_code"].startswith("invalid_dag_fixed_test_")


def test_schema2_preflight_rejects_wrong_fixed_test_adapter_before_stripping():
    seam = _runtime_seam()
    context = CapabilityExecutionContext("coding.test", "other-adapter", seam.context.binding)
    command = dict(seam.command)
    command["arguments"] = dict(command["arguments"])
    command["arguments"][CAPABILITY_ARGUMENT] = json.loads(context.snapshot)

    with pytest.raises(CapabilityError):
        seam.service.prepare(command, now=100)


@pytest.mark.parametrize("field,value", [
    ("schema_version", True), ("schema_version", 3), ("protocol", "unknown"),
    ("context_digest", "bad"), ("argv", ["sh", "-c", "true"]),
])
def test_run_id_none_requires_an_exact_schema2_request_at_capability_preflight(field, value):
    seam = _runtime_seam()
    command = dict(seam.command)
    command["arguments"] = dict(command["arguments"])
    command["arguments"][field] = value

    with pytest.raises(CapabilityError):
        seam.service.prepare(command, now=100)


@pytest.mark.parametrize("change", ["offer", "allowlist", "definition", "action", "health", "retry", "target"])
def test_schema2_preflight_keeps_live_capability_checks(change):
    seam = _runtime_seam()
    service = seam.service
    command = dict(seam.command)
    config = service.config
    observer = service.observer
    actions = service.available_actions
    if change == "offer":
        config = replace(config, offer_revision=2)
    elif change == "allowlist":
        config = replace(config, local_allowed_capabilities=())
    elif change == "definition":
        changed = replace(seam.capability, result_limit_bytes=1024)
        config = replace(config, registrations=(LocalCapability(changed, (REMOTE_TEST_ACTION,)),))
    elif change == "action":
        def actions():
            return frozenset()
    elif change == "health":
        def observer():
            return NodeCapabilityFacts("linux", "x86_64", (), 0, 0, "degraded")
    elif change == "retry":
        command["retry_class"] = "read_only"
    else:
        command["target_node"] = "node-b"
    current = NodeCapabilityService(config, node_id="node-a", observer=observer, available_actions=actions)

    with pytest.raises(CapabilityError):
        current.prepare(command, now=100)


def test_unavailable_schema2_consumer_rejects_an_invalid_signature(monkeypatch):
    seam = _runtime_seam()
    command = dict(seam.command)
    command["signature"] = "invalid"
    tool = NodeToolExecutor(
        None,
        capability_prepare=lambda value: seam.service.prepare(value, now=100),
        workflow_test_executor=seam.consumer,
    )

    result = tool(command)

    assert result["state"] == "failed"
    assert result["error_code"] == "invalid_signature"


def test_schema2_executor_return_cannot_be_reported_as_success():
    seam = _runtime_seam()
    executor = SimpleNamespace(available=False, execute=lambda command: {"passed": True})
    tool = NodeToolExecutor(
        None,
        capability_prepare=lambda command: seam.service.prepare(command, now=100),
        workflow_test_executor=executor,
    )

    result = tool(seam.command)

    assert result == {
        "state": "failed", "result": {}, "error_code": "dag_fixed_test_execution_unavailable",
        "command_id": seam.command["command_id"],
    }


def test_available_legacy_consumer_still_uses_the_existing_v1_path(monkeypatch):
    seam = _runtime_seam()
    monkeypatch.setattr(NodeRemoteTestExecutor, "available", property(lambda self: True))
    calls = []

    async def legacy_run(request, workspace, cancelled):
        calls.append((request.workflow_id, workspace, cancelled()))
        return {"legacy": "result"}

    monkeypatch.setattr(seam.consumer, "_run", legacy_run)
    tool = NodeToolExecutor(
        None,
        capability_prepare=lambda command: seam.service.prepare(command, now=100),
        workflow_test_executor=seam.consumer,
    )

    result = tool(_legacy_command(seam))

    assert result["state"] == "succeeded"
    assert result["result"] == {"legacy": "result"}
    assert calls == [(seam.request.workflow_id, "workspace-a", False)]
