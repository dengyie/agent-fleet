"""NodeRuntime-to-Hub integration for the opt-in retained fixed-test provider.

The retained controller is a trusted fixture port. Its registered pytest
recipe runs as a real subprocess; poll, journal claim/fence, receipt upload,
and the CommandRepository writer remain the original implementations.
"""
from __future__ import annotations

import base64
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from test_capability_router import definition
from test_workflow_fixed_test_provider import retained as retained_fixture

from fleet_core.capability import CatalogRef
from fleet_core.capability_execution import CAPABILITY_ARGUMENT
from fleet_core.platform_command import (
    PlatformCommand,
)
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.dag_fixed_test_codec import (
    parse_dag_fixed_test_result,
)
from fleet_core.workflow.identity import canonical_json
from fleet_core.workflow.validators import FixedTestRunner
from hub.infrastructure.command_repository import CommandRepository
from tools.platform.node_capabilities import (
    LocalCapability,
    NodeCapabilityConfig,
    NodeCapabilityFacts,
)
from tools.platform.node_runtime import NodeRuntime, NodeRuntimeConfig
from tools.platform.workflow_fixed_test_provider import RetainedLinuxFixedTestProvider


class LocalHubTransport:
    """Original repository poll/receipt operations behind NodeClient."""

    def __init__(self, commands, *, owner_id, node_id, clock):
        self.commands = commands
        self.owner_id = owner_id
        self.node_id = node_id
        self.clock = clock
        self.polls = 0
        self.receipts = []
        self.fail_receipts = False

    def request_bounded_json(self, method, url, body, headers, *, deadline,
                             should_cancel, max_response_bytes=65536):
        del headers, deadline, max_response_bytes
        assert method == "POST" and not should_cancel()
        payload = json.loads(body)
        assert url.endswith("/api/platform/v1/nodes/capability-offers")
        return 200, {"ok": True, "offer": {
            "node_id": self.node_id,
            "offer_revision": payload["offer_revision"],
            "received_at": "1970-01-01T00:01:40Z",
        }}

    def post_json(self, url, body, _headers):
        if url.endswith("/api/platform/v1/nodes/poll"):
            self.polls += 1
            commands = self.commands.claim_for_node(
                self.node_id, body["worker_id"], owner_id=self.owner_id,
                limit=body["limit"], lease_s=body["lease_s"],
            )
            return 200, {"ok": True, "commands": commands}
        if url.endswith("/api/platform/v1/nodes/receipts"):
            self.receipts.append(dict(body))
            if self.fail_receipts:
                return 503, {"ok": False}
            saved = self.commands.record_receipt(
                body["command_id"], body["status"], result=body.get("result"),
                worker_id=body["worker_id"], owner_id=self.owner_id,
                node_id=self.node_id, journal_receipt=body.get("journal_receipt"),
                **({
                    "closure_bytes": base64.b64decode(body["closure_publication"]["closure_bytes"], validate=True),
                    "closure_digest": body["closure_publication"]["closure_digest"],
                    "closure_size": body["closure_publication"]["closure_size"],
                    "source_receipt_digest": body["closure_publication"]["source_receipt_digest"],
                    "publication_state": body["closure_publication"]["publication_state"],
                } if "closure_publication" in body else {}),
            )
            return 200, {"ok": True, "receipt": saved}
        raise AssertionError(url)


def _retained_value(tmp_path, monkeypatch):
    """Use the existing concrete provider fixture, then assemble NodeRuntime."""
    generator = retained_fixture.__wrapped__(tmp_path, monkeypatch)
    value = next(generator)
    fixture = value.fixture
    prepared = value.command

    # Replace the retained fixture's canned controller port with the actual
    # registered fixed recipe. The provider still owns the controller and
    # validates the resulting bytes through FixedTestRunner.validate_captured.
    captures = []
    validations = []
    def execute_recipe(controller):
        value.events.append("execute-live")
        home, temp = tmp_path / "recipe-home", tmp_path / "recipe-tmp"
        home.mkdir(exist_ok=True)
        temp.mkdir(exist_ok=True)
        environment = dict(controller.profile.environment)
        environment.update({
            "HOME": str(home),
            "TMPDIR": str(temp),
            "PYTHONPATH": str(Path(pytest.__file__).resolve().parents[1]),
        })
        completed = subprocess.run(
            controller.profile.argv, cwd=value.root_path, env=environment,
            capture_output=True, check=False,
            timeout=controller.profile.limits.timeout_seconds,
        )
        junit = (value.root_path / ".fleet-workflow-results.xml").read_bytes()
        from fleet_core.process.linux_sandbox_controller import FixedTestProcessResult
        capture = FixedTestProcessResult(completed.returncode, completed.stdout,
            completed.stderr, junit)
        captures.append(capture)
        return capture
    monkeypatch.setattr("fleet_core.process.linux_sandbox_controller.LinuxSandboxController.execute", execute_recipe)
    original_validate = FixedTestRunner.validate_captured

    def validate_captured(runner, *args, **kwargs):
        validations.append((args, kwargs))
        return original_validate(runner, *args, **kwargs)

    monkeypatch.setattr(FixedTestRunner, "validate_captured", validate_captured)

    commands = CommandRepository(tmp_path / "hub.db", clock=lambda: 100)
    commands.init()
    commands.capability_guard = lambda _connection, _command, _now: None
    command_arguments = dict(prepared["arguments"])
    pending = PlatformCommand.create(
        command_id=prepared["command_id"], owner_id="owner",
        target_node=prepared["target_node"], resource_id=prepared["resource_id"],
        action=prepared["action"], retry_class=prepared["retry_class"],
        expires_at=prepared["expires_at"], arguments={
            key: item for key, item in command_arguments.items()
            if key != CAPABILITY_ARGUMENT
        },
    )

    def prepare(_connection, command):
        return PlatformCommand.create(
            command_id=command.command_id, owner_id=command.owner_id,
            target_node=command.target_node, resource_id=command.resource_id,
            action=command.action, retry_class=command.retry_class,
            expires_at=command.expires_at, arguments=command_arguments,
            signature=prepared["signature"],
        )

    queued = commands.enqueue(
        pending, idempotency_key=value.request.dispatch_token,
        require_signature=True, prepare=prepare,
    )

    provider_state = {}

    def provider_factory(journal, receiver):
        provider = RetainedLinuxFixedTestProvider(
            source=value.provider._source,
            controller=value.controller,
            anchors=value.anchors,
            receiver=receiver,
            journal=journal,
            publisher=value.provider._publisher,
            issuer=value.provider._issuer,
            staging_directory=tmp_path / "runtime-provider-staging",
            clock=lambda: 100,
            enabled=True,
        )
        provider_state["provider"] = provider
        return provider

    transport = LocalHubTransport(
        commands, owner_id="owner", node_id=prepared["target_node"], clock=lambda: 100,
    )
    capability = definition(
        capability_id="coding.test", adapter_id="fixed-tests", retry_class="manual_only",
    )
    config = NodeRuntimeConfig(
        node_id=prepared["target_node"], credential=fixture.receiver.credential,
        worker_id=fixture.receiver.worker_id, workspace_id=prepared["resource_id"],
        workspace_root=tmp_path / "runtime-workspace", journal_path=fixture.journal.path,
        hub_url="https://hub.test", public_key=fixture.public,
        capabilities=frozenset({"artifact.receive", REMOTE_TEST_ACTION}),
        artifact_inputs=tuple(fixture.receiver.inputs.items()),
        artifact_journal_path=fixture.receiver.journal.path,
        sandbox_launcher=("/usr/bin/env",), workflow_test_enabled=True,
        capability_config=NodeCapabilityConfig(
            1, (LocalCapability(capability, (REMOTE_TEST_ACTION,)),),
            (CatalogRef("coding.test", 1),),
        ),
        fixed_test_execution_provider_factory=provider_factory,
    )
    runtime = NodeRuntime(
        config, transport=transport, clock=lambda: 100,
        capability_observer=lambda: NodeCapabilityFacts(
            "linux", "x86_64", (), 1, 1,
        ),
    )
    # This is the existing test capability preflight seam. It keeps this L2
    # fixture independent of a Hub capability catalog while preserving the
    # signed command and schema-2 Node consumer path.
    runtime.executor.capability_prepare = lambda command: dict(command)
    value.runtime = runtime
    value.commands = commands
    value.transport = transport
    value.queued = queued
    value.provider = provider_state["provider"]
    value.captures = captures
    value.validations = validations
    value.prepared = prepared
    value.generator = generator
    return value


def _close(value):
    value.runtime.close_all()
    try:
        next(value.generator)
    except StopIteration:
        pass


def test_runtime_poll_executes_fixed_recipe_and_records_hub_receipt(tmp_path, monkeypatch):
    value = _retained_value(tmp_path, monkeypatch)
    try:
        recovered = value.runtime.client.recover_fixed_test(value.prepared)
        assert recovered["status"] == "unknown"
        assert recovered["deferred"] is True
        assert recovered["execution_authorized"] is False
        assert recovered["occupancy_retained"] is True
        assert value.runtime.journal.get(value.request.command_id) is None

        result = value.runtime.poll_once(limit=1)
        row = value.commands.get(value.request.command_id)
        journal_row = value.runtime.journal.get(value.request.command_id)
        assert result == {"ok": True, "commands": 1, "receipts": 1}
        fixed_receipts = [item for item in value.transport.receipts
                          if item["command_id"] == value.request.command_id]
        assert value.transport.polls == 1 and len(fixed_receipts) == 1
        assert row["status"] == "succeeded"
        assert journal_row["state"] == "succeeded"
        assert journal_row["receipt_pending"] is False
        assert value.provider._journal is value.runtime.journal
        assert value.runtime.workflow_test_executor.expected_fixed_test_journal is value.runtime.journal
        assert value.provider.outcome.state == "completed"
        assert value.provider.outcome.occupancy_retained is True
        assert value.events[:4] == ["open", "seal", "execute-live", "stop"]
        assert value.events.count("execute-live") == 1
        assert len(value.validations) == 1

        parsed = parse_dag_fixed_test_result(
            canonical_json(row["result"]["result"]), request=value.request,
        )
        assert parsed.test_result.passed
        assert b"test_delivery" in parsed.test_result.junit
        assert b"1 passed" in value.captures[0].stdout
        assert fixed_receipts[0]["journal_receipt"] == value.runtime.journal.terminal_receipt(
            value.request.command_id,
        )
        lineage = value.runtime.journal.fixed_test_closure_lineage(value.request.command_id)
        closure = fixed_receipts[0]["closure_publication"]
        closure_bytes = base64.b64decode(closure["closure_bytes"], validate=True)
        from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
        assert closure["source_receipt_digest"] == DagFixedTestJournalReceipt(
            **fixed_receipts[0]["journal_receipt"]).receipt_digest
        assert (closure_bytes, closure["closure_digest"], closure["closure_size"],
                closure["source_receipt_digest"], closure["publication_state"]) == (
                    value.provider._publisher.artifact_store.read(
                        value.provider._source.admitted_context.owner_id,
                        value.provider._source.admitted_context.workspace_id,
                        lineage.artifact_id,
                    ), lineage.artifact_digest, lineage.artifact_size,
                    closure["source_receipt_digest"], "published")
        assert lineage.source_receipt_digest != closure["source_receipt_digest"]

        # A terminal Node replay remains lookup-only and never invokes pytest.
        replay = value.runtime.client.handle(value.prepared)
        assert replay["status"] == "succeeded"
        assert value.events.count("execute-live") == 1
    finally:
        _close(value)


def test_manual_only_missing_lookup_stays_deferred_and_never_runs_pytest(tmp_path, monkeypatch):
    value = _retained_value(tmp_path, monkeypatch)
    try:
        recovered = value.runtime.client.recover_fixed_test(value.prepared)
        assert recovered["status"] == "unknown"
        assert recovered["deferred"] is True
        assert recovered["occupancy_retained"] is True
        assert value.events == []
        assert value.captures == []
    finally:
        _close(value)


def test_closure_artifact_identity_mismatch_keeps_success_receipt_pending(tmp_path, monkeypatch):
    value = _retained_value(tmp_path, monkeypatch)
    journal = value.runtime.journal
    original = journal.fixed_test_receipt_evidence
    tampered = []

    def corrupt_persisted_closure(command_id):
        if not tampered:
            with sqlite3.connect(journal.path) as connection:
                connection.execute(
                    "UPDATE fixed_test_closure_receipt SET closure_payload=? WHERE command_id=?",
                    (b"different-closure-bytes", command_id),
                )
            tampered.append(command_id)
        return original(command_id)

    monkeypatch.setattr(journal, "fixed_test_receipt_evidence", corrupt_persisted_closure)
    try:
        result = value.runtime.poll_once(limit=1)
        saved = value.runtime.journal.get(value.request.command_id)
        assert result == {"ok": True, "commands": 1, "receipts": 0}
        assert tampered == [value.request.command_id]
        assert saved["state"] == "succeeded" and saved["receipt_pending"] is True
        assert value.commands.get(value.request.command_id)["status"] == "leased"
        assert value.provider.outcome.occupancy_retained is True
        assert value.events.count("execute-live") == 1
    finally:
        _close(value)


def test_hub_receipt_upload_failure_retains_local_occupancy_and_outbox(tmp_path, monkeypatch):
    value = _retained_value(tmp_path, monkeypatch)
    value.transport.fail_receipts = True
    try:
        result = value.runtime.poll_once(limit=1)
        saved = value.runtime.journal.get(value.request.command_id)
        assert result == {"ok": True, "commands": 1, "receipts": 0}
        assert saved["state"] == "succeeded" and saved["receipt_pending"] is True
        assert value.provider.outcome.occupancy_retained is True
        assert value.events.count("execute-live") == 1
    finally:
        _close(value)
