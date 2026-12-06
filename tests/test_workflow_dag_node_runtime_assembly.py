"""Real NodeRuntime assembly keeps capability revocation fail-closed.

This deliberately exercises the runtime wiring instead of injecting a custom
``available_actions`` callback.  A binding made while the fixed-test consumer
was available must be revoked when the consumer becomes unavailable; the
revocation is a capability change and must happen before the schema-2 consumer
checkpoint is considered.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_capability_router import definition
from test_workflow_dag_fixed_test_contract import request as dag_request

from fleet_core.capability import BoundCapability, TargetBinding
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import PlatformCommand
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.contract_types import CatalogRef
from tools.platform.artifact_transfer import InputDirectory
from tools.platform.node_capabilities import (
    LocalCapability,
    NodeCapabilityConfig,
    NodeCapabilityFacts,
)
from tools.platform.node_runtime import NodeRuntime, NodeRuntimeConfig
from tools.platform.workflow_remote_test import NodeRemoteTestExecutor


def _runtime_config(tmp_path: Path, public_key: bytes) -> NodeRuntimeConfig:
    workspace = tmp_path / "workspace"
    inputs = tmp_path / "inputs"
    workspace.mkdir()
    inputs.mkdir()
    capability = definition(
        capability_id="coding.test",
        adapter_id="fixed-tests",
        risk="workspace_read",
        retry_class="manual_only",
    )
    return NodeRuntimeConfig(
        node_id="node-a",
        credential="node-a:secret",
        workspace_root=workspace,
        workspace_id="workspace",
        journal_path=tmp_path / "node.db",
        hub_url="https://hub.test",
        public_key=public_key,
        capabilities=frozenset({"artifact.receive", REMOTE_TEST_ACTION}),
        artifact_inputs=(("source", InputDirectory(inputs)),),
        sandbox_launcher=("/usr/bin/env",),
        capability_config=NodeCapabilityConfig(
            offer_revision=1,
            registrations=(LocalCapability(capability, (REMOTE_TEST_ACTION,)),),
            local_allowed_capabilities=(CatalogRef("coding.test", 1),),
        ),
        workflow_test_enabled=True,
    )


def _schema2_command(node: NodeRuntime, private_key: bytes, offer) -> dict:
    request = dag_request()
    binding = TargetBinding(
        node_id="node-a",
        offer_revision=offer.offer_revision,
        offer_digest=offer.config_digest,
        policy_digest="b" * 64,
        capabilities=(BoundCapability("coding.test", 1, node.capability_service.registrations[CatalogRef("coding.test", 1)].definition.digest),),
        input_digest=request.payload_hash,
        requirements_digest="e" * 64,
        memory_bytes=0,
        disk_bytes=0,
    )
    request = replace(request, binding_digest=hashlib.sha256(binding.snapshot).hexdigest())
    context = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    arguments = {**request.payload(), CAPABILITY_ARGUMENT: json.loads(context.snapshot)}
    return PlatformCommand.create(
        command_id=request.command_id,
        target_node="node-a",
        resource_id="workspace",
        action=REMOTE_TEST_ACTION,
        retry_class="manual_only",
        expires_at=150,
        run_id=None,
        arguments=arguments,
    ).signed(private_key).as_dict()


def test_runtime_revokes_old_schema2_binding_before_unavailable_consumer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An unavailable consumer must not weaken the live capability revocation fence."""
    private_key, public_key = generate_ed25519_keypair()
    config = _runtime_config(tmp_path, public_key)

    # Build the historical binding from a real NodeRuntime offer while the
    # consumer is available, then simulate a later local capability loss.
    monkeypatch.setattr(NodeRemoteTestExecutor, "available", property(lambda self: True))
    node = NodeRuntime(
        config,
        clock=lambda: 100,
        capability_observer=lambda: NodeCapabilityFacts("linux", "x86_64", (), 0, 0),
    )
    try:
        old_offer = node.capability_service.offer(now=100)
        assert old_offer.capabilities == (CatalogRef("coding.test", 1),)
        command = _schema2_command(node, private_key, old_offer)

        consumer_calls: list[dict] = []
        node.workflow_test_executor.execute = lambda value, **kwargs: consumer_calls.append(value)  # type: ignore[method-assign]
        monkeypatch.setattr(NodeRemoteTestExecutor, "available", property(lambda self: False))

        result = node.executor(command)

        assert result["state"] == "failed"
        assert result["error_code"] == "capability_changed"
        assert result["command_id"] == command["command_id"]
        assert consumer_calls == []
        assert node.capability_service.offer(now=100).capabilities == ()
    finally:
        node.close_all()


def test_runtime_offer_config_digest_stays_stable_for_health_and_resources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Offer config identity excludes diagnostic resource refresh fields."""
    _, public_key = generate_ed25519_keypair()
    config = _runtime_config(tmp_path, public_key)
    monkeypatch.setattr(NodeRemoteTestExecutor, "available", property(lambda self: True))
    node = NodeRuntime(
        config,
        clock=lambda: 100,
        capability_observer=lambda: NodeCapabilityFacts("linux", "x86_64", (), 1000, 2000),
    )
    try:
        first = node.capability_service.offer(now=100)
        node.capability_service.observer = lambda: NodeCapabilityFacts("linux", "x86_64", (), 2000, 4000, "degraded")
        second = node.capability_service.offer(now=101)
        assert first.config_digest == second.config_digest
        assert (first.memory_bytes, first.disk_bytes, first.health) == (1000, 2000, "healthy")
        assert (second.memory_bytes, second.disk_bytes, second.health) == (2000, 4000, "degraded")
    finally:
        node.close_all()


def test_runtime_injects_only_explicit_typed_fixed_test_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class Provider:
        available = True

        def prepare(self, **_kwargs):
            raise AssertionError("assembly probe never executes a command")

        def verify_admission(self, **_kwargs):
            raise AssertionError("assembly probe never verifies admission")

        def execute(self, **_kwargs):
            raise AssertionError("assembly probe never executes a command")

    _, public_key = generate_ed25519_keypair()
    provider = Provider()
    config = replace(_runtime_config(tmp_path, public_key), workflow_test_enabled=True,
        fixed_test_execution_provider=provider)
    monkeypatch.setattr(NodeRemoteTestExecutor, "available", property(lambda self: True))
    node = NodeRuntime(config, clock=lambda: 100,
        capability_observer=lambda: NodeCapabilityFacts("linux", "x86_64", (), 1000, 2000))
    try:
        assert node.workflow_test_executor.provider is provider
        assert node.workflow_test_executor.expected_fixed_test_journal is node.journal
        assert node.workflow_test_executor.dag_available is True
    finally:
        node.close_all()
