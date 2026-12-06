"""Local retained-authority plumbing; these fixtures prove no Linux confinement."""
from __future__ import annotations

import copy
import os
from dataclasses import replace
from pathlib import Path

import pytest

from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits
from fleet_core.workflow.node_sandbox_identity import (
    SandboxSlotObservation,
    qualification_identity,
)
from tools.platform import workflow_sandbox_qualification as sandbox


class FixtureController(sandbox.SandboxControllerHandle):
    """A local real-FD fixture, deliberately not a production Linux controller."""

    def __init__(self, root, control: Path):
        super().__init__(scope_id="fixture-scope-a")
        self.root = root
        self.fd = os.open(control, os.O_RDONLY | os.O_DIRECTORY)
        self.stops = self.confirms = self.releases = 0
        self.closure_error = False
        self.changes = {}
        self.closure_transform = lambda value: value

    def fileno(self):
        return self.fd

    def observe(self):
        observation = SandboxSlotObservation(
            "a" * 64, "b" * 64, "c" * 64, self.root.identity,
            "d" * 64, "e" * 64, "f" * 64, "1" * 64,
            DagFixedTestResourceLimits("linux", False, 1024, 1024, 4, 30, 30))
        return replace(observation, **self.changes)

    def stop(self):
        self.stops += 1

    def confirm_closed(self):
        self.confirms += 1
        if self.closure_error:
            raise OSError("fixture closure remains unknown")
        evidence = self._record_closed(control_domain_digest=self.observe().control_domain_digest,
            observation_digest=qualification_identity(self.observe())[2],
            process_close_digest="7" * 64, resource_close_digest="8" * 64)
        return self.closure_transform(evidence)

    def release(self):
        self.releases += 1
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class FixtureObservationProvider(sandbox.SandboxObservationProvider):
    def __init__(self, control):
        self.control = control
        self.handle = None

    def acquire(self, root):
        self.handle = FixtureController(root, self.control)
        return self.handle


@pytest.fixture
def composition(tmp_path, monkeypatch):
    # This explicit fixture bypass permits FD/identity testing on macOS; it is
    # not a platform capability result or a live sandbox qualification.
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    monkeypatch.setattr(sandbox, "_supported_controller", lambda controller: type(controller) is FixtureController)
    root = tmp_path / "slot"
    root.mkdir()
    control = tmp_path / "control"
    control.mkdir()
    observer = FixtureObservationProvider(control)
    clock = [100.0]
    provider = sandbox.NodeSandboxQualificationProvider(
        node_id="node-a", node_boot_id="boot-a", slot_root=root,
        host_ref="host-a", namespace_ref="ns-a", observation_provider=observer,
        clock=lambda: clock[0])
    yield provider, observer, clock, root, control
    # Tests may intentionally retain an unknown pin; test teardown closes only
    # fixture FDs without claiming resource closure or clearing production state.
    provider._release_handles()


def qualification(provider, **changes):
    arguments = {"qualified_at": 90.0, "valid_until": 110.0,
        "evidence": (ArtifactReference("evidence-a", "2" * 64, 16),)}
    arguments.update(changes)
    return provider.qualify(**arguments)


def binding(**changes):
    result = {"node_id": "node-a", "node_boot_id": "boot-a", "context_digest": "3" * 64,
        "command_digest": "4" * 64}
    result.update(changes)
    return result


def pin(provider):
    return provider.pin(qualification=qualification(provider), **binding())


def test_no_platform_or_no_real_controller_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: False)
    with pytest.raises(sandbox.SandboxQualificationUnavailable, match="sandbox_qualification_unavailable"):
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=tmp_path, host_ref="host-a", namespace_ref="ns-a")
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    with pytest.raises(sandbox.SandboxQualificationUnavailable, match="sandbox_qualification_unavailable"):
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=tmp_path, host_ref="host-a", namespace_ref="ns-a")


def test_existing_command_scope_does_not_supply_sandbox_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    from fleet_core.process.command_scope import CommandScope

    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=tmp_path, host_ref="host-a", namespace_ref="ns-a",
            observation_provider=object.__new__(CommandScope))


def test_qualification_is_deterministic_and_normalizes_evidence(composition):
    provider, observer, _, _, _ = composition
    second = ArtifactReference("evidence-z", "5" * 64, 18)
    first = ArtifactReference("evidence-a", "2" * 64, 16)
    one = qualification(provider, evidence=(second, first))
    two = qualification(provider, evidence=(first, second))
    assert one.canonical_bytes == two.canonical_bytes
    assert one.qualification_digest == two.qualification_digest
    assert one.resource_limits.network_enabled is False
    assert observer.handle.root.identity.lineage[0].inode > 0
    assert len(observer.handle.root.identity.lineage) == len(Path(observer.handle.root.identity.canonical_root).parts)


@pytest.mark.parametrize("changes", [
    {"qualified_at": True}, {"valid_until": float("nan")}, {"valid_until": 100.0},
    {"qualified_at": 101.0}, {"qualified_at": 111.0}, {"evidence": ()},
    {"evidence": (True,)}, {"evidence": (ArtifactReference("bad/ref", "2" * 64, 16),)},
])
def test_invalid_or_expired_qualification_returns_no_pin(composition, changes):
    provider, _, _, _, _ = composition
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        qualification(provider, **changes)
    assert provider.active_pin is None


@pytest.mark.parametrize("field", ["launcher_digest", "profile_digest", "runtime_digest",
    "namespace_identity_digest", "control_domain_digest", "host_identity_digest"])
def test_changed_controller_facts_break_qualification_and_pin(composition, field):
    provider, observer, _, _, _ = composition
    qualified = qualification(provider)
    observer.handle.changes[field] = "6" * 64
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        provider.pin(qualification=qualified, **binding())
    assert provider.active_pin is None


def test_original_pin_object_is_required_for_execution_and_close(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    for copied in (copy.copy(original), replace(original)):
        assert copied == original and copied is not original
        with pytest.raises(sandbox.SandboxPinUnavailable):
            provider.verify_pin(copied, **binding())
        with pytest.raises(sandbox.SandboxPinUnavailable):
            provider.close(copied, **binding())
    assert observer.handle.stops == observer.handle.confirms == 0
    provider.verify_pin(original, **binding())
    provider.close(original, **binding())
    assert observer.handle.stops == observer.handle.confirms == 1
    assert provider.available is False


@pytest.mark.parametrize("changes", [
    {"node_id": "node-b"}, {"node_boot_id": "boot-b"}, {"context_digest": "7" * 64},
    {"command_digest": "8" * 64}, {"context_digest": True},
])
def test_changed_binding_cannot_retrieve_retained_authority(composition, changes):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    for operation in (provider.verify_pin, provider.close):
        with pytest.raises(sandbox.SandboxPinUnavailable):
            operation(original, **binding(**changes))
    assert observer.handle.stops == 0
    provider.verify_pin(original, **binding())


def test_mutated_original_pin_object_does_not_retrieve_authority(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    object.__setattr__(original, "command_digest", "8" * 64)
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.verify_pin(original, **binding(command_digest="8" * 64))
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.close(original, **binding(command_digest="8" * 64))
    assert observer.handle.stops == 0


def test_reconstructed_provider_has_no_authority_for_old_pin(composition):
    provider, observer, clock, root, control = composition
    original = pin(provider)
    other = sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
        slot_root=root, host_ref="host-a", namespace_ref="ns-a",
        observation_provider=FixtureObservationProvider(control), clock=lambda: clock[0])
    try:
        qualification(other)
        with pytest.raises(sandbox.SandboxPinUnavailable):
            other.verify_pin(original, **binding())
        with pytest.raises(sandbox.SandboxPinUnavailable):
            other.close(original, **binding())
        assert observer.handle.stops == 0
    finally:
        other.shutdown()


def test_root_path_replacement_fences_execution_and_close_remains_unknown(composition):
    provider, observer, _, root, _ = composition
    original = pin(provider)
    root.rename(root.with_name("retained-old-slot"))
    root.mkdir()
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.verify_pin(original, **binding())
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert observer.handle.stops == observer.handle.confirms == 1
    assert provider.active_pin is original


def test_root_symlink_rebinding_is_unavailable(composition):
    provider, _, _, root, _ = composition
    qualified = qualification(provider)
    root.rename(root.with_name("original-slot"))
    root.symlink_to(root.with_name("original-slot"), target_is_directory=True)
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        provider.pin(qualification=qualified, **binding())


def test_lost_controller_descriptor_prevents_execution_and_closure(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    os.close(observer.handle.fd)
    observer.handle.fd = -1
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.verify_pin(original, **binding())
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert provider.active_pin is original


def test_failed_close_retains_unknown_and_can_only_retry_original_closure(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    observer.handle.closure_error = True
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.verify_pin(original, **binding())
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.shutdown()
    assert provider.active_pin is original
    observer.handle.closure_error = False
    provider.close(original, **binding())
    provider.close(original, **binding())
    assert observer.handle.stops == observer.handle.confirms == 2


def test_expiry_fences_execution_but_allows_original_domain_close(composition):
    provider, observer, clock, _, _ = composition
    original = pin(provider)
    clock[0] = 110.0
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.verify_pin(original, **binding())
    provider.close(original, **binding())
    assert observer.handle.confirms == 1


def test_second_pin_and_requalification_cannot_replace_original_authority(composition):
    provider, observer, _, _, _ = composition
    qualified = qualification(provider)
    original = provider.pin(qualification=qualified, **binding())
    with pytest.raises(sandbox.SandboxPinUnavailable):
        provider.pin(qualification=qualified, **binding(command_digest="8" * 64))
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        qualification(provider)
    assert provider.active_pin is original
    assert observer.handle.stops == 0


def test_live_linux_controller_is_explicitly_unavailable_without_implementation():
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        sandbox.live_linux_observation_provider()


def test_abstract_adapter_cannot_report_production_available(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    control = tmp_path / "controller"
    control.mkdir()
    observer = FixtureObservationProvider(control)
    with pytest.raises(sandbox.SandboxQualificationUnavailable) as caught:
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=tmp_path, host_ref="host-a", namespace_ref="ns-a", observation_provider=observer)
    # The abstract fixture intentionally has no production closure authority.
    caught.value.retained_provider._release_handles()


@pytest.mark.parametrize("transform", [lambda value: True, lambda value: None,
    lambda value: copy.copy(value), lambda value: replace(value)])
def test_boolean_or_equal_reconstructed_closure_is_not_original_authority(composition, transform):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    observer.handle.closure_transform = transform
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert provider.active_pin is original


def test_mutated_original_closure_evidence_is_rejected(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)

    def mutate(evidence):
        object.__setattr__(evidence, "process_close_digest", "9" * 64)
        return evidence

    observer.handle.closure_transform = mutate
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert provider.active_pin is original


def test_another_controller_original_closure_is_rejected(composition):
    provider, observer, _, _, control = composition
    original = pin(provider)
    other = FixtureController(observer.handle.root, control)
    try:
        evidence = other.confirm_closed()
        observer.handle.closure_transform = lambda _: evidence
        with pytest.raises(sandbox.SandboxClosureUnconfirmed):
            provider.close(original, **binding())
        assert provider.active_pin is original
    finally:
        other.release()


def test_real_controller_descriptor_replacement_is_fenced(composition, tmp_path):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    replacement = tmp_path / "replaced-controller"
    replacement.mkdir()
    descriptor = os.open(replacement, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.dup2(descriptor, observer.handle.fd)
        with pytest.raises(sandbox.SandboxPinUnavailable):
            provider.verify_pin(original, **binding())
        with pytest.raises(sandbox.SandboxClosureUnconfirmed):
            provider.close(original, **binding())
        assert observer.handle.stops == 0
        assert provider.active_pin is original
    finally:
        os.close(descriptor)


def test_real_retained_root_descriptor_replacement_is_fenced(composition, tmp_path):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    replacement = tmp_path / "replaced-root"
    replacement.mkdir()
    descriptor = os.open(replacement, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.dup2(descriptor, observer.handle.root.fileno())
        with pytest.raises(sandbox.SandboxPinUnavailable):
            provider.verify_pin(original, **binding())
        with pytest.raises(sandbox.SandboxClosureUnconfirmed):
            provider.close(original, **binding())
        assert provider.active_pin is original
    finally:
        os.close(descriptor)


@pytest.mark.parametrize("field,value", [("launcher_digest", ""), ("profile_digest", ""),
    ("runtime_digest", None), ("control_domain_digest", True)])
def test_missing_launcher_profile_runtime_or_controller_observation_is_typed(composition, field, value):
    provider, observer, _, _, _ = composition
    observer.handle.changes[field] = value
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        qualification(provider)
    assert provider.active_pin is None


@pytest.mark.parametrize("field,value", [("network_enabled", True), ("timeout_seconds", 31)])
def test_unsupported_limits_are_rejected_before_pin(composition, field, value):
    provider, observer, _, _, _ = composition
    limits = observer.handle.observe().resource_limits
    object.__setattr__(limits, field, value)
    observer.handle.changes["resource_limits"] = limits
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        qualification(provider)
    assert provider.active_pin is None


def test_missing_nested_observation_slot_is_typed(composition):
    provider, observer, _, _, _ = composition
    limits = observer.handle.observe().resource_limits
    object.__delattr__(limits, "memory_bytes")
    observer.handle.changes["resource_limits"] = limits
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        qualification(provider)
    assert provider.active_pin is None


def test_incomplete_live_root_lineage_is_rejected(composition):
    provider, observer, _, _, _ = composition
    broken = observer.handle.root.identity
    object.__setattr__(broken, "lineage", broken.lineage[1:])
    observer.handle.changes["slot_root"] = broken
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        qualification(provider)
    assert provider.active_pin is None


def test_closed_result_is_structured_original_controller_evidence(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    result = provider.close(original, **binding())
    assert type(result) is sandbox.SandboxControllerClosure
    assert result is observer.handle._closure
    assert provider.close(original, **binding()) is result


def test_scope_id_change_before_close_does_not_stop_another_domain(composition):
    provider, observer, _, _, _ = composition
    original = pin(provider)
    observer.handle._scope_id = "different-scope"
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert observer.handle.stops == 0
    assert provider.active_pin is original


@pytest.mark.parametrize("value", [True, object(), None])
def test_invalid_acquired_controller_is_typed_and_never_authority(tmp_path, monkeypatch, value):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)

    class InvalidObserver(sandbox.SandboxObservationProvider):
        def acquire(self, root):
            return value

    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=tmp_path, host_ref="host-a", namespace_ref="ns-a", observation_provider=InvalidObserver())


@pytest.mark.parametrize("failure", ["unsupported", "observation", "descriptor"])
def test_failed_construction_after_acquire_retains_uncertain_domain(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    monkeypatch.setattr(sandbox, "_supported_controller", lambda controller: failure != "unsupported")
    root, control = tmp_path / "slot", tmp_path / "control"
    root.mkdir()
    control.mkdir()

    class FailedAcquireObservation(FixtureObservationProvider):
        def acquire(self, root):
            handle = super().acquire(root)
            if failure == "observation":
                monkeypatch.setattr(handle, "observe", lambda: (_ for _ in ()).throw(OSError("unavailable")))
            elif failure == "descriptor":
                monkeypatch.setattr(handle, "fileno", lambda: -1)
            return handle

    observer = FailedAcquireObservation(control)
    retained = None
    try:
        with pytest.raises(sandbox.SandboxQualificationUnavailable) as caught:
            sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
                slot_root=root, host_ref="host-a", namespace_ref="ns-a", observation_provider=observer)
        assert observer.handle.releases == 0
        retained = caught.value.retained_provider
        assert type(retained) is sandbox.NodeSandboxQualificationProvider
        assert caught.value.uncertain is True
        assert retained.available is False
        os.fstat(observer.handle.fd)
        os.fstat(observer.handle.root.fileno())
        assert retained._controller is observer.handle
    finally:
        # Fixture-only teardown: no production reconciliation assertion.
        if retained is not None:
            retained._release_handles()


def test_shutdown_failure_before_pin_fences_execution_and_retains_handles(composition):
    provider, observer, _, _, _ = composition
    qualified = qualification(provider)
    observer.handle.closure_error = True
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.shutdown()
    assert observer.handle.releases == 0
    os.fstat(observer.handle.fd)
    assert provider.available is False
    with pytest.raises(sandbox.SandboxQualificationUnavailable):
        provider.pin(qualification=qualified, **binding())
    observer.handle.closure_error = False
    provider.shutdown()
    assert observer.handle.releases == 1


@pytest.mark.parametrize("with_pin", [False, True])
@pytest.mark.parametrize("released_before_error", [False, True])
def test_failed_release_retains_original_authority_for_shutdown_retry(
        composition, monkeypatch, with_pin, released_before_error):
    provider, observer, _, _, _ = composition
    handle = observer.handle
    original = pin(provider) if with_pin else None
    evidence = provider.close(original, **binding()) if with_pin else None
    retained_root = provider._root
    retained_fd = provider._controller_fd
    root_fds = tuple(retained_root._fds)
    release = handle.release
    attempts = []

    def fail_once():
        attempts.append(True)
        if len(attempts) == 1:
            if released_before_error:
                release()
            raise OSError("fixture release failed")
        release()

    monkeypatch.setattr(handle, "release", fail_once)
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.shutdown()
    assert provider._controller is handle
    assert provider._root is retained_root
    assert provider._controller_fd == retained_fd
    os.fstat(retained_fd)
    for descriptor in root_fds:
        os.fstat(descriptor)
    assert provider.available is False
    assert handle.stops == handle.confirms == 1

    provider.shutdown()
    assert len(attempts) == 2
    assert provider._controller is provider._root is provider._controller_fd is None
    assert handle.fd == -1
    assert handle.stops == handle.confirms == 1
    if original is not None:
        assert provider.close(original, **binding()) is evidence
    provider.shutdown()
    assert len(attempts) == 2


def destroying_fixture(composition, monkeypatch):
    """FD teardown fixture; no namespace/cgroup confinement is being tested."""
    provider, observer, _, _, _ = composition
    handle = observer.handle
    original_observation = handle.observe()
    stopped = [False]

    def observe():
        if stopped[0]:
            raise OSError("original namespace domain has been destroyed")
        return original_observation

    def stop():
        handle.stops += 1
        if not stopped[0]:
            os.close(handle.fd)
            handle.fd = -1
            stopped[0] = True

    def confirm_closed():
        handle.confirms += 1
        if handle.closure_error:
            raise OSError("closure remains unconfirmed after teardown")
        return handle._record_closed(control_domain_digest=original_observation.control_domain_digest,
            observation_digest=qualification_identity(original_observation)[2],
            process_close_digest="7" * 64, resource_close_digest="8" * 64)

    monkeypatch.setattr(handle, "observe", observe)
    monkeypatch.setattr(handle, "stop", stop)
    monkeypatch.setattr(handle, "confirm_closed", confirm_closed)
    return provider, handle


def test_original_domain_can_close_after_actual_handle_teardown(composition, monkeypatch):
    provider, handle = destroying_fixture(composition, monkeypatch)
    original = pin(provider)
    evidence = provider.close(original, **binding())
    assert evidence is handle._closure
    assert handle.fd == -1
    assert provider.close(original, **binding()) is evidence
    provider.shutdown()
    assert provider.close(original, **binding()) is evidence


def test_unknown_teardown_preserves_authority_and_can_retry_closure(composition, monkeypatch):
    provider, handle = destroying_fixture(composition, monkeypatch)
    original = pin(provider)
    handle.closure_error = True
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert handle.fd == -1
    assert handle.releases == 0
    assert provider.active_pin is original
    handle.closure_error = False
    evidence = provider.close(original, **binding())
    assert evidence is handle._closure
    assert provider.active_pin is None


def test_shutdown_before_pin_can_retry_after_handle_teardown(composition, monkeypatch):
    provider, handle = destroying_fixture(composition, monkeypatch)
    handle.closure_error = True
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.shutdown()
    assert handle.fd == -1
    assert handle.releases == 0
    assert provider.available is False
    handle.closure_error = False
    provider.shutdown()
    assert handle.releases == 1


def test_retained_initial_observation_failure_can_reconcile_only_closure(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    monkeypatch.setattr(sandbox, "_supported_controller", lambda controller: type(controller) is FixtureController)
    root, control = tmp_path / "slot", tmp_path / "control"
    root.mkdir()
    control.mkdir()

    class FailOnceObserver(FixtureObservationProvider):
        def acquire(self, root):
            handle = super().acquire(root)
            observe = handle.observe
            attempts = [0]

            def fail_once():
                attempts[0] += 1
                if attempts[0] == 1:
                    raise OSError("first observation failed")
                return observe()

            monkeypatch.setattr(handle, "observe", fail_once)
            return handle

    observer = FailOnceObserver(control)
    with pytest.raises(sandbox.SandboxQualificationUnavailable) as caught:
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=root, host_ref="host-a", namespace_ref="ns-a", observation_provider=observer)
    retained = caught.value.retained_provider
    try:
        assert retained.available is False
        with pytest.raises(sandbox.SandboxQualificationUnavailable):
            qualification(retained)
        assert observer.handle.releases == 0
        retained.shutdown()
        assert observer.handle.stops == observer.handle.confirms == observer.handle.releases == 1
        assert retained.available is False
    finally:
        retained._release_handles()


def test_uncomparable_acquired_controller_retains_authority_when_reconcile_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "_linux_runtime", lambda: True)
    root, control = tmp_path / "slot", tmp_path / "control"
    root.mkdir()
    control.mkdir()
    observer = FixtureObservationProvider(control)
    with pytest.raises(sandbox.SandboxQualificationUnavailable) as caught:
        sandbox.NodeSandboxQualificationProvider(node_id="node-a", node_boot_id="boot-a",
            slot_root=root, host_ref="host-a", namespace_ref="ns-a", observation_provider=observer)
    retained = caught.value.retained_provider
    try:
        with pytest.raises(sandbox.SandboxClosureUnconfirmed):
            retained.shutdown()
        assert observer.handle.releases == 0
        os.fstat(observer.handle.fd)
        assert retained.available is False
    finally:
        retained._release_handles()


def test_idempotent_closed_evidence_rejects_mutation_after_fd_release(composition):
    provider, _, _, _, _ = composition
    original = pin(provider)
    evidence = provider.close(original, **binding())
    provider.shutdown()
    object.__setattr__(evidence, "resource_close_digest", "9" * 64)
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())


def test_replaced_original_root_during_teardown_never_becomes_closed(composition, monkeypatch):
    provider, observer, _, root, _ = composition
    original = pin(provider)
    old = root.with_name("retained-root")
    root.rename(old)
    root.mkdir()
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert observer.handle.stops == observer.handle.confirms == 1
    root.rename(root.with_name("replacement-root"))
    old.rename(root)
    with pytest.raises(sandbox.SandboxClosureUnconfirmed):
        provider.close(original, **binding())
    assert observer.handle.stops == observer.handle.confirms == 2
    assert provider.active_pin is original
