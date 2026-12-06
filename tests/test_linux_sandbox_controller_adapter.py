"""Fail-closed bridge tests for the retained Linux controller adapter.

The controller is represented by a descriptor/root fixture and a patched
retained snapshot.  This proves identity wiring only; it is not a Linux
qualification run and never enables the fixed-test execution provider gate.
"""
from __future__ import annotations

import os
import copy
import stat
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_core.process.linux_sandbox_controller import (
    FixedTestControllerProfile,
    LinuxSandboxController,
    LinuxSandboxRetainedSlotSnapshot,
    LinuxSandboxSlotFacts,
    SandboxClosureEvidence,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits
from fleet_core.workflow.contract_types import ArtifactReference
from tools.platform.linux_sandbox_controller_adapter import (
    LinuxSandboxControllerAdapterError,
    LinuxSandboxControllerHandleAdapter,
)
from tools.platform.linux_sandbox_slot_authority import LinuxSandboxSlotAnchors
from tools.platform.workflow_sandbox_qualification import (
    RetainedSandboxRoot,
    SandboxControllerClosure,
)


def _facts() -> LinuxSandboxSlotFacts:
    limits = DagFixedTestResourceLimits("linux", False, 1024, 8 * 1024 * 1024, 4, 10, 10)
    return LinuxSandboxSlotFacts(
        "linux-sandbox-scope", "boot-a", "1" * 64, "2" * 64,
        FixedTestControllerProfile(limits).digest, "4" * 64, "5" * 64, limits,
    )


def _anchors() -> LinuxSandboxSlotAnchors:
    return LinuxSandboxSlotAnchors(
        "node-a", "boot-a", "host-a", "ns-a", "6" * 64, "7" * 64, "1" * 64,
    )


@pytest.fixture
def controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root_path = tmp_path / "slot"
    root_path.mkdir()
    root = RetainedSandboxRoot(root_path, host_ref="host-a", namespace_ref="ns-a")
    descriptor = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    value = LinuxSandboxController(FixedTestControllerProfile(
        DagFixedTestResourceLimits("linux", False, 1024, 8 * 1024 * 1024, 4, 10, 10)
    ))
    value._root = root
    value._scope_id = "linux-sandbox-scope"
    value._closed = False
    value._cgroup = SimpleNamespace(fileno=lambda: descriptor)
    identity = os.fstat(descriptor)
    snapshot = LinuxSandboxRetainedSlotSnapshot(
        root, root.identity,
        (identity.st_dev, identity.st_ino, stat.S_IFMT(identity.st_mode), identity.st_mode & 0o7777),
        _facts(),
    )
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda _self: snapshot)
    yield value
    os.close(descriptor)
    root._close()


def _closure() -> SandboxClosureEvidence:
    return SandboxClosureEvidence("linux-sandbox-scope", "a" * 64, "b" * 64, "c" * 64, "d" * 64)


def test_adapter_binds_exact_controller_and_rechecks_observation(controller):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    observation = adapter.observe()
    assert observation.resource_anchor_digest == "6" * 64
    assert observation.control_domain_digest == "5" * 64
    object.__setattr__(controller, "_scope_id", "foreign-scope")
    with pytest.raises(LinuxSandboxControllerAdapterError, match="authority_changed"):
        adapter.observe()


def test_adapter_rejects_copied_or_lookalike_controller(controller):
    with pytest.raises(LinuxSandboxControllerAdapterError, match="controller_invalid"):
        LinuxSandboxControllerHandleAdapter(object(), _anchors())
    with pytest.raises(LinuxSandboxControllerAdapterError, match="authority_unavailable"):
        LinuxSandboxControllerHandleAdapter(object.__new__(LinuxSandboxController), _anchors())
    with pytest.raises(LinuxSandboxControllerAdapterError, match="anchors_invalid"):
        LinuxSandboxControllerHandleAdapter(controller, object())


def test_adapter_translates_exact_closure_and_requires_it_before_release(controller, monkeypatch):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    evidence = _closure()
    stopped = []
    released = []
    monkeypatch.setattr(LinuxSandboxController, "stop", lambda _self: stopped.append(True))
    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", lambda _self: evidence)
    monkeypatch.setattr(LinuxSandboxController, "release", lambda _self: released.append(True))
    adapter.stop()
    closure = adapter.confirm_closed()
    assert stopped == [True]
    assert closure.scope_id == adapter.scope_id
    assert closure.control_domain_digest == "5" * 64
    assert closure.observation_digest == adapter._baseline_digest
    adapter.release()
    assert released == [True]
    with pytest.raises(LinuxSandboxControllerAdapterError, match="released"):
        adapter.observe()


def test_adapter_rejects_non_exact_closure_evidence(controller, monkeypatch):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", lambda _self: object())
    with pytest.raises(LinuxSandboxControllerAdapterError, match="closure_invalid"):
        adapter.confirm_closed()


def test_adapter_serializes_closure_and_rejects_changed_evidence(controller, monkeypatch):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    first, second = _closure(), _closure()
    calls = []

    def confirm(_self):
        calls.append(True)
        return first if len(calls) == 1 else second

    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", confirm)
    results = []

    def close():
        try:
            results.append(adapter.confirm_closed())
        except LinuxSandboxControllerAdapterError as exc:
            results.append(exc)

    threads = [threading.Thread(target=close) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 2
    assert sum(type(value) is SandboxControllerClosure for value in results) == 1
    assert sum(isinstance(value, LinuxSandboxControllerAdapterError) for value in results) == 1


def test_adapter_requires_closure_before_release(controller):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    with pytest.raises(LinuxSandboxControllerAdapterError, match="closure_required"):
        adapter.release()


def test_exact_adapter_support_requires_current_platform_and_facts(monkeypatch, controller):
    from tools.platform import workflow_sandbox_qualification as qualification

    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    monkeypatch.setattr(qualification, "_linux_runtime", lambda: True)
    assert qualification._supported_controller(adapter) is True
    monkeypatch.setattr(qualification, "_linux_runtime", lambda: False)
    assert qualification._supported_controller(adapter) is False


def test_qualification_accepts_exact_adapter_and_keeps_same_lifecycle(monkeypatch, controller):
    """Real qualifier/pin/close with L2 controller ports; no support-gate patch."""
    from tools.platform import workflow_sandbox_qualification as qualification

    original_root = controller._root
    descriptor = controller.fileno()
    identity = os.fstat(descriptor)
    events = []
    evidence = _closure()

    def snapshot(value):
        assert value is controller
        root = value._root
        return LinuxSandboxRetainedSlotSnapshot(root, root.identity,
            (identity.st_dev, identity.st_ino, stat.S_IFMT(identity.st_mode), identity.st_mode & 0o7777),
            _facts())

    class ObservationProvider(qualification.SandboxObservationProvider):
        def acquire(self, root):
            events.append("acquire")
            controller._root = root
            return LinuxSandboxControllerHandleAdapter(controller, _anchors())

    def stop(value):
        assert value is controller
        value._fenced = True
        events.append("stop")

    monkeypatch.setattr(qualification, "_linux_runtime", lambda: True)
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", snapshot)
    monkeypatch.setattr(LinuxSandboxController, "stop", stop)
    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", lambda value: evidence)
    monkeypatch.setattr(LinuxSandboxController, "release", lambda value: events.append("release"))
    provider = None
    try:
        provider = qualification.NodeSandboxQualificationProvider(
            node_id="node-a", node_boot_id="boot-a", slot_root=Path(original_root.identity.canonical_root),
            host_ref="host-a", namespace_ref="ns-a", observation_provider=ObservationProvider(),
            clock=lambda: 100.0)
        qualified = provider.qualify(qualified_at=90.0, valid_until=110.0,
            evidence=(ArtifactReference("qualification-evidence", "a" * 64, 16),))
        binding = dict(node_id="node-a", node_boot_id="boot-a", context_digest="b" * 64,
            command_digest="c" * 64)
        pin = provider.pin(qualification=qualified, **binding)
        provider.verify_pin(pin, **binding)
        closure = provider.close(pin, **binding)
        assert provider.close(pin, **binding) is closure
        assert provider._controller._controller is controller
        provider.shutdown()
        assert events == ["acquire", "stop", "release"]
        assert provider.available is False
        with pytest.raises(qualification.SandboxQualificationUnavailable):
            qualification.live_linux_observation_provider()
    except qualification.SandboxQualificationUnavailable as exc:
        # Only dispose test FDs on RED; this is not production reconciliation.
        retained = exc.retained_provider
        if retained is not None:
            if retained._controller_fd is not None:
                os.close(retained._controller_fd)
                retained._controller_fd = None
            if retained._root is not None:
                retained._root._close()
                retained._root = None
        raise
    finally:
        if provider is not None and provider._root is not None:
            provider._release_handles()
        controller._root = original_root


def test_adapter_support_rejects_copies_subclasses_and_replaced_controller(monkeypatch, controller):
    from tools.platform import workflow_sandbox_qualification as qualification

    monkeypatch.setattr(qualification, "_linux_runtime", lambda: True)
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    assert qualification._supported_controller(copy.copy(adapter)) is False
    assert qualification._supported_controller(adapter) is True

    class Derived(LinuxSandboxControllerHandleAdapter):
        pass

    assert qualification._supported_controller(Derived(controller, _anchors())) is False
    adapter._controller = copy.copy(controller)
    assert qualification._supported_controller(adapter) is False


def test_adapter_rejects_mutated_node_anchor(monkeypatch, controller):
    from tools.platform import workflow_sandbox_qualification as qualification

    monkeypatch.setattr(qualification, "_linux_runtime", lambda: True)
    anchors = _anchors()
    adapter = LinuxSandboxControllerHandleAdapter(controller, anchors)
    object.__setattr__(anchors, "node_id", "foreign-node")
    assert qualification._supported_controller(adapter) is False


@pytest.mark.parametrize("change", ["scope", "mutated"])
def test_adapter_closure_rejects_foreign_scope_or_mutated_original(controller, monkeypatch, change):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    evidence = _closure()
    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", lambda value: evidence)
    if change == "scope":
        object.__setattr__(evidence, "scope_id", "foreign-scope")
    else:
        adapter.confirm_closed()
        object.__setattr__(evidence, "resource_digest", "e" * 64)
    with pytest.raises(LinuxSandboxControllerAdapterError, match="closure"):
        adapter.confirm_closed()


@pytest.mark.parametrize("field,value", [("node_id", "other-node"), ("node_boot_id", "other-boot")])
def test_adapter_qualification_binding_requires_original_node(controller, field, value):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    binding = dict(root=controller.root_authority, node_id="node-a", node_boot_id="boot-a")
    binding[field] = value
    with pytest.raises(LinuxSandboxControllerAdapterError, match="qualification_scope"):
        adapter.assert_qualification_binding(**binding)


def test_adapter_qualification_binding_rejects_equivalent_root_object(controller):
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    original_root = controller.root_authority
    copied_root = RetainedSandboxRoot(Path(original_root.identity.canonical_root),
        host_ref="host-a", namespace_ref="ns-a")
    try:
        assert copied_root.identity == original_root.identity
        with pytest.raises(LinuxSandboxControllerAdapterError, match="qualification_scope"):
            adapter.assert_qualification_binding(root=copied_root, node_id="node-a", node_boot_id="boot-a")
    finally:
        copied_root._close()


def test_adapter_rejects_profile_facts_that_do_not_match_retained_controller(monkeypatch, controller):
    original = controller.retained_slot_snapshot()
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda value:
        replace(original, facts=replace(original.facts, profile_digest="f" * 64)))
    with pytest.raises(LinuxSandboxControllerAdapterError, match="profile"):
        LinuxSandboxControllerHandleAdapter(controller, _anchors())


def test_supported_adapter_reobserves_facts_and_remains_fenced_after_drift(monkeypatch, controller):
    from tools.platform import workflow_sandbox_qualification as qualification

    monkeypatch.setattr(qualification, "_linux_runtime", lambda: True)
    original = controller.retained_slot_snapshot()
    adapter = LinuxSandboxControllerHandleAdapter(controller, _anchors())
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda value:
        replace(original, facts=replace(original.facts, runtime_digest="e" * 64)))
    assert qualification._supported_controller(adapter) is False
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda value: original)
    assert qualification._supported_controller(adapter) is False
