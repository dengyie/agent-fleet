"""Strict adapter tests for retained Linux controller slot facts.

These tests exercise identity and authority wiring with a real retained root
and descriptor fixture. They do not qualify Linux or enable the provider gate.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_core.process.linux_sandbox_controller import (
    FixedTestControllerProfile,
    LinuxSandboxController,
    LinuxSandboxRetainedSlotSnapshot,
    LinuxSandboxSlotFacts,
    SandboxControllerError,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits
from fleet_core.workflow.node_sandbox_identity import SandboxSlotObservation
from tools.platform.linux_sandbox_slot_authority import (
    LinuxSandboxSlotAnchors,
    LinuxSandboxSlotAuthorityError,
    observe_retained_linux_slot,
)
from tools.platform.workflow_sandbox_qualification import RetainedSandboxRoot


def _facts() -> LinuxSandboxSlotFacts:
    return LinuxSandboxSlotFacts(
        "linux-sandbox-scope", "boot-a", "1" * 64, "2" * 64, "3" * 64,
        "4" * 64, "5" * 64,
        DagFixedTestResourceLimits("linux", False, 1024, 1024, 4, 10, 10),
    )


def _anchors() -> LinuxSandboxSlotAnchors:
    return LinuxSandboxSlotAnchors(
        "node-a", "boot-a", "host-a", "ns-a", "6" * 64, "7" * 64, "1" * 64,
    )


@pytest.fixture
def retained(tmp_path: Path, monkeypatch):
    slot = tmp_path / "slot"
    slot.mkdir()
    root = RetainedSandboxRoot(slot, host_ref="host-a", namespace_ref="ns-a")
    fd = os.open(slot, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = LinuxSandboxController(FixedTestControllerProfile(
        DagFixedTestResourceLimits("linux", False, 1024, 8 * 1024 * 1024, 4, 10, 10)
    ))
    controller._root = root
    controller._scope_id = "linux-sandbox-scope"
    controller._closed = False
    controller._cgroup = SimpleNamespace(fileno=lambda: fd)
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot",
        lambda _self: LinuxSandboxRetainedSlotSnapshot(
            root, root.identity, (os.fstat(fd).st_dev, os.fstat(fd).st_ino,
                                   stat.S_IFMT(os.fstat(fd).st_mode), os.fstat(fd).st_mode & 0o7777), _facts()))
    yield controller, root, fd
    os.close(fd)
    root._close()


def test_exact_controller_facts_bind_to_pure_slot_observation(retained):
    controller, root, _fd = retained
    result = observe_retained_linux_slot(controller, _anchors())
    assert type(result) is SandboxSlotObservation
    assert result.slot_root == root.identity
    assert result.profile_digest == "3" * 64
    assert result.control_domain_digest == "5" * 64


@pytest.mark.parametrize("value", [object(), SimpleNamespace(), "keeper-proc-dto"])
def test_keeper_observation_or_lookalike_controller_is_rejected(value):
    with pytest.raises(LinuxSandboxSlotAuthorityError, match="controller_invalid"):
        observe_retained_linux_slot(value, _anchors())


@pytest.mark.parametrize("field, value, code", [
    ("node_boot_id", "boot-other", "boot_conflict"),
    ("namespace_identity_digest", "8" * 64, "namespace_conflict"),
    ("host_ref", "host-other", "root_scope_conflict"),
])
def test_stale_or_foreign_anchors_fail_closed(retained, field, value, code):
    from dataclasses import replace

    controller, _root, _fd = retained
    with pytest.raises(LinuxSandboxSlotAuthorityError, match=code):
        observe_retained_linux_slot(controller, replace(_anchors(), **{field: value}))


def test_controller_slot_fact_drift_fails_closed(retained, monkeypatch):
    controller, root, fd = retained
    snapshot = LinuxSandboxRetainedSlotSnapshot(
        root, object(),
        (os.fstat(fd).st_dev, os.fstat(fd).st_ino, stat.S_IFMT(os.fstat(fd).st_mode),
         os.fstat(fd).st_mode & 0o7777), _facts())
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda _self: snapshot)
    with pytest.raises(LinuxSandboxSlotAuthorityError, match="authority_changed"):
        observe_retained_linux_slot(controller, _anchors())


def test_mutated_fact_dto_is_revalidated(retained, monkeypatch):
    controller, root, fd = retained
    fact = _facts()
    object.__setattr__(fact, "runtime_digest", True)
    snapshot = LinuxSandboxRetainedSlotSnapshot(
        root, root.identity,
        (os.fstat(fd).st_dev, os.fstat(fd).st_ino, stat.S_IFMT(os.fstat(fd).st_mode),
         os.fstat(fd).st_mode & 0o7777), _facts())
    object.__setattr__(snapshot, "facts", fact)
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda _self: snapshot)
    with pytest.raises(LinuxSandboxSlotAuthorityError, match="facts_invalid"):
        observe_retained_linux_slot(controller, _anchors())


def test_missing_controller_slot_fact_method_fails_closed(retained, monkeypatch):
    controller, _root, _fd = retained
    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", lambda _self: None)
    with pytest.raises(LinuxSandboxSlotAuthorityError, match="snapshot_invalid"):
        observe_retained_linux_slot(controller, _anchors())


def test_slot_facts_rejects_uncertain_or_fenced_controller_before_observation(monkeypatch):
    controller = LinuxSandboxController(FixedTestControllerProfile(
        DagFixedTestResourceLimits("linux", False, 1024, 8 * 1024 * 1024, 4, 10, 10)
    ))
    observed = []
    monkeypatch.setattr(controller, "_observe_kernel", lambda: observed.append(True))
    for field in ("_uncertain", "_fenced"):
        setattr(controller, field, True)
        with pytest.raises(SandboxControllerError, match="slot_facts_unavailable"):
            controller.slot_facts()
        setattr(controller, field, False)
    assert observed == []


def test_root_authority_rejects_closed_uncertain_or_fenced_controller(retained):
    controller, root, _fd = retained
    assert controller.root_authority is root
    for field in ("_uncertain", "_fenced"):
        setattr(controller, field, True)
        with pytest.raises(SandboxControllerError, match="root_authority_unavailable"):
            _ = controller.root_authority
        setattr(controller, field, False)
    controller._closed = True
    with pytest.raises(SandboxControllerError, match="controller_closed"):
        _ = controller.root_authority
