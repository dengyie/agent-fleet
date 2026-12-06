"""No-provider refusal for the schema-2 Node consumer.

This fixture uses the existing signed schema-2 DTO and real Node first-claim
path. It intentionally omits a concrete retained provider: the Node must
refuse execution before any runner invocation. The positive concrete-provider
path is covered by ``test_workflow_fixed_test_node_provider_integration``.

The current development host is macOS. ``NodeFixture``'s launcher overrides
platform availability for existing test plumbing; even once the runner path
is connected, this test cannot establish Linux sandbox qualification.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

from fleet_core.capability import BoundCapability, TargetBinding
from fleet_core.capability_execution import CAPABILITY_ARGUMENT, CapabilityExecutionContext
from fleet_core.platform_command import PlatformCommand, args_hash
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.dag_fixed_test_contract import (
    DagFixedTestInput,
    DagFixedTestReceiveReceipt,
    NodeSandboxQualification,
)
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from hub.infrastructure.command_repository import CommandRepository
from test_workflow_dag_fixed_test_contract import admitted
from tools.platform.node_client import NodeClient
from tools.platform.node_executor import NodeToolExecutor
from test_remote_workflow_test_node import NodeFixture
from test_workflow_repository import OWNER


def _signed_admitted_command(fixture: NodeFixture):
    private_key, public_key = fixture.private, fixture.public
    base = admitted()
    receive_receipt = DagFixedTestReceiveReceipt(**fixture.receipt)
    source_input = DagFixedTestInput("source", fixture.revision, receive_receipt)
    qualified = replace(NodeSandboxQualification.parse(base.qualification_snapshot),
        qualified_at=90, valid_until=150)
    context = replace(base, owner_id="owner", workspace_id="workspace", source_input=source_input,
        source_subject_digest=fixture.request.subject_digest,
        resolved_digest=fixture.request.input_digest,
        dispatch_payload_hash=fixture.request.input_digest,
        qualification_snapshot=qualified.canonical_bytes,
        qualification_digest=qualified.qualification_digest)
    binding = TargetBinding(
        context.node_id,
        1,
        "a" * 64,
        "b" * 64,
        (BoundCapability("coding.test", 1, "d" * 64),),
        context.resolved_digest,
        "e" * 64,
        0,
        0,
    )
    context = replace(context, binding_digest=hashlib.sha256(binding.snapshot).hexdigest())
    request = DagFixedTestRequest.from_context(context)
    capability_context = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    arguments = {
        **request.payload(),
        CAPABILITY_ARGUMENT: json.loads(capability_context.snapshot),
    }
    pending = PlatformCommand.create(
        command_id=request.command_id,
        target_node=request.node_id,
        owner_id=OWNER,
        resource_id="workspace",
        action=REMOTE_TEST_ACTION,
        retry_class="manual_only",
        expires_at=150,
        run_id=None,
        grant_id=None,
        arguments=request.payload(),
    )

    def prepare(_connection, command):
        prepared_arguments = {**command.arguments, CAPABILITY_ARGUMENT: arguments[CAPABILITY_ARGUMENT]}
        return replace(command, arguments=prepared_arguments, args_digest=args_hash(prepared_arguments),
            signature=None).signed(private_key)

    return pending, prepare, public_key, request


def test_admitted_dag_command_without_provider_fails_closed(tmp_path, monkeypatch):
    fixture_path = tmp_path / "node-fixture"
    fixture_path.mkdir()
    fixture = NodeFixture(fixture_path)
    pending, prepare, public_key, request = _signed_admitted_command(fixture)
    commands = CommandRepository(Path(tmp_path / "hub-commands.db"), clock=lambda: 100)
    commands.init()
    commands.capability_guard = lambda _connection, _command, _now: None
    queued = commands.enqueue(pending, idempotency_key=request.dispatch_token,
        require_signature=True, prepare=prepare)
    replay = commands.enqueue(pending, idempotency_key=request.dispatch_token,
        require_signature=True, prepare=prepare)
    consumer = fixture.executor
    consumer_calls = []
    original_execute = consumer.execute

    def record_execute(command, **kwargs):
        consumer_calls.append(command)
        return original_execute(command, **kwargs)

    monkeypatch.setattr(consumer, "execute", record_execute)
    runner_calls = []
    original_run = consumer.runner.run

    async def record_run(*args, **kwargs):
        runner_calls.append((args, kwargs))
        return await original_run(*args, **kwargs)

    monkeypatch.setattr(consumer.runner, "run", record_run)
    tool = NodeToolExecutor(None, workflow_test_executor=consumer,
        capability_prepare=lambda value: dict(value))
    journal = fixture.journal

    class LocalCommandTransport:
        """Use the original CommandRepository claim and receipt operations."""

        def __init__(self):
            self.receipts = []

        def post_json(self, url, body, _headers):
            if url.endswith("/api/platform/v1/nodes/poll"):
                claimed = commands.claim_for_node(request.node_id, body["worker_id"],
                    owner_id=OWNER, limit=body["limit"], lease_s=body["lease_s"])
                return 200, {"ok": True, "commands": claimed}
            if url.endswith("/api/platform/v1/nodes/receipts"):
                self.receipts.append(dict(body))
                saved = commands.record_receipt(body["command_id"], body["status"],
                    result=body.get("result"), worker_id=body["worker_id"],
                    owner_id=OWNER, node_id=request.node_id)
                return 200, {"ok": True, "receipt": saved}
            raise AssertionError(f"unexpected NodeClient request: {url}")

    transport = LocalCommandTransport()
    client = NodeClient(
        journal,
        executor=tool,
        clock=lambda: 100,
        node_id=request.node_id,
        credential="test-node-credential",
        hub_url="https://hub.test",
        transport=transport,
        public_key=public_key,
        should_cancel=lambda: False,
    )

    poll_result = client.poll_once(limit=1)
    terminal_receipt = commands.get(request.command_id)
    outbox = commands.claim_outbox("outbox-worker", limit=2)

    assert queued["command_id"] == replay["command_id"] == request.command_id
    assert len(outbox) == 1 and outbox[0]["command_id"] == request.command_id
    assert poll_result == {"ok": True, "commands": 1, "receipts": 1}
    assert len(consumer_calls) == 1
    assert consumer_calls[0]["args_hash"] == queued["args_hash"]
    assert len(transport.receipts) == 1
    assert journal.get(request.command_id)["receipt_pending"] is False

    observed_code = transport.receipts[0]["result"].get("error_code")
    if observed_code is None:
        observed_code = journal.get(request.command_id)["result"].get("error_code")
    assert terminal_receipt["status"] == "failed"
    assert observed_code == "dag_fixed_test_execution_unavailable"
    assert runner_calls == []
    assert journal.get(request.command_id)["state"] == "failed"
