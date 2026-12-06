"""Concrete controller fixtures; live Linux confinement is a separate opt-in."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time
from copy import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fleet_core.process import linux_sandbox_controller as sandbox
from fleet_core.process import linux_sandbox_keeper_exec as helper
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits

_REAL_EXECUTE_KERNEL = sandbox.LinuxSandboxController._execute_kernel


def limits(**changes):
    values = {"os": "linux", "network_enabled": False, "memory_bytes": 256 * 1024 * 1024,
        "disk_bytes": 32 * 1024 * 1024, "process_count": 32, "cpu_seconds": 10, "timeout_seconds": 10}
    values.update(changes)
    return DagFixedTestResourceLimits(**values)


def test_profile_is_fixed_and_accounts_for_every_writable_byte():
    profile = sandbox.FixedTestControllerProfile(limits())
    assert profile.recipe == "coding-delivery-tests@1"
    assert profile.argv == (sys.executable, "-m", "pytest", "-q", "--junitxml=.fleet-workflow-results.xml")
    assert sum(value for _name, value in profile.writable_budgets) + profile.root_bytes <= profile.limits.disk_bytes
    assert profile.environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert "PYTHONPATH" not in profile.environment and "PYTEST_ADDOPTS" not in profile.environment
    assert profile.digest == sandbox.FixedTestControllerProfile(limits()).digest
    assert profile.digest != sandbox.FixedTestControllerProfile(limits(disk_bytes=64 * 1024 * 1024)).digest


@pytest.mark.parametrize("changes", [{"os": "windows"}, {"network_enabled": True},
    {"disk_bytes": 1024}, {"process_count": 1}])
def test_profile_refuses_unsupported_resource_domain(changes):
    with pytest.raises((sandbox.SandboxControllerError, ValueError)):
        sandbox.FixedTestControllerProfile(limits(**changes))


def test_controller_exposes_no_caller_argv_path_or_environment():
    import inspect

    assert tuple(inspect.signature(sandbox.LinuxSandboxController.execute).parameters) == ("self",)
    assert "preexec_fn" not in inspect.getsource(sandbox.LinuxSandboxController)


def test_deferred_materialization_seals_one_retained_source_window(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(descriptor)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    original_source_fd = controller._source_fd
    original_source_identity = controller._source_identity
    monkeypatch.setattr(type(controller), "_observe_kernel", lambda _self: "sealed-observation")
    try:
        with controller.open_source_materialization() as material:
            assert sandbox._fd_identity(material.fileno()) == controller._source_identity
            created = os.open("test_example.py", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
                              0o600, dir_fd=material.fileno())
            os.write(created, b"def test_fixed(): pass\n")
            os.close(created)
        with pytest.raises(sandbox.SandboxControllerError, match="already_attempted"):
            controller.open_source_materialization()
        controller.seal_source()
        assert controller._source_sealed is True
        assert controller._source_entries == 3
        assert controller._source_fd == original_source_fd
        assert controller._source_identity == original_source_identity
        assert sandbox._fd_identity(controller._source_fd) == original_source_identity
        with pytest.raises(sandbox.SandboxControllerError, match="already_attempted"):
            controller.open_source_materialization()
    finally:
        os.close(controller._source_fd)
        os.close(descriptor)


def test_materialization_handle_copy_and_forgery_cannot_borrow_authority(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(descriptor)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    handle = controller.open_source_materialization()
    leaked = None
    forged_fd = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="invalid"):
            copy(handle).fileno()
        with pytest.raises(sandbox.SandboxControllerError, match="invalid"):
            copy(handle).close()
        original_fd = handle._descriptor
        object.__setattr__(handle, "_descriptor", forged_fd)
        with pytest.raises(sandbox.SandboxControllerError, match="invalid"):
            handle.fileno()
        object.__setattr__(handle, "_descriptor", original_fd)
        leaked = handle.fileno()
        handle.close()
        with pytest.raises(OSError):
            os.fstat(leaked)
        with pytest.raises(sandbox.SandboxControllerError, match="invalid"):
            object.__setattr__(handle, "_closed", False)
            handle.fileno()
        object.__setattr__(handle, "_closed", True)
        with pytest.raises(AttributeError):
            object.__setattr__(handle, "_new_capability", True)
    finally:
        try:
            os.close(forged_fd)
        except OSError:
            pass
        os.close(controller._source_fd)
        os.close(descriptor)


def test_materialization_rejects_source_fd_replacement_after_pin(tmp_path):
    source = tmp_path / "source"
    replacement = tmp_path / "replacement"
    source.mkdir()
    replacement.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    (replacement / ".pytest_cache").mkdir()
    (replacement / ".fleet-workflow-results.xml").write_bytes(b"")
    source_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    replacement_fd = os.open(replacement, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(source_fd)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    original_fd = controller._source_fd
    try:
        os.close(controller._source_fd)
        controller._source_fd = os.dup(replacement_fd)
        with pytest.raises(sandbox.SandboxControllerError, match="identity_changed"):
            controller.open_source_materialization()
        assert controller._source_identity != sandbox._fd_identity(controller._source_fd)
    finally:
        os.close(controller._source_fd)
        os.close(source_fd)
        os.close(replacement_fd)
        try:
            os.close(original_fd)
        except OSError:
            pass


def test_materialization_close_race_has_one_owner_and_no_reopen(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(descriptor)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    handle = controller.open_source_materialization()
    barrier = threading.Barrier(3)
    results = []

    def close_handle():
        barrier.wait()
        try:
            handle.close()
            results.append("closed")
        except sandbox.SandboxControllerError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=close_handle) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()
    try:
        assert results.count("closed") == 1
        assert results.count("sandbox_materialization_handle_invalid") == 1
        assert len(results) == 2
        assert controller._materialization_open is None
        with pytest.raises(sandbox.SandboxControllerError, match="already_attempted"):
            controller.open_source_materialization()
    finally:
        os.close(controller._source_fd)
        os.close(descriptor)


def test_deferred_materialization_rejects_open_handle_and_empty_seal(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(descriptor)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    try:
        handle = controller.open_source_materialization()
        with pytest.raises(sandbox.SandboxControllerError, match="handle_open"):
            controller.seal_source()
        handle.close()
        with pytest.raises(sandbox.SandboxControllerError, match="empty"):
            controller.seal_source()
    finally:
        os.close(controller._source_fd)
        os.close(descriptor)


def test_deferred_controller_cannot_execute_before_or_after_unobserved_seal(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(descriptor)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    monkeypatch.setattr(type(controller), "_observe_kernel", lambda _self: "sealed-observation")
    monkeypatch.setattr(type(controller), "_execute_kernel", lambda _self: sandbox.FixedTestProcessResult(0, b"", b"", b"x"))
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="source_not_sealed"):
            controller.execute()
        with controller.open_source_materialization() as material:
            created = os.open("test_example.py", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
                              0o600, dir_fd=material.fileno())
            os.write(created, b"def test_fixed(): pass\n")
            os.close(created)
        controller.seal_source()
        assert controller.execute().returncode == 0
    finally:
        os.close(controller._source_fd)
        os.close(descriptor)


class FakeCgroup:
    def __init__(self):
        self.stops = 0
        self.releases = 0
        self.populated = True
        self.scope_id = "fixture-cgroup"
        self.uncertain = False
        self.fd = os.open(os.devnull, os.O_RDONLY)

    def fileno(self):
        return self.fd

    def stop(self):
        self.stops += 1
        self.populated = False

    def confirm_closed(self):
        if self.populated:
            raise sandbox.SandboxControllerError("sandbox_cgroup_populated")
        return ("fixture-cgroup-closure",)

    def release(self):
        assert not self.populated
        self.releases += 1

    @staticmethod
    def _evidence_tuple(value):
        return value


@pytest.fixture
def controller_fixture(monkeypatch):
    instances = []

    def acquire_domain(self, root, delegated_parent_fd):
        self._cgroup = FakeCgroup()
        self._root = root
        self._source_digest = "1" * 64
        self._runtime_digest = "2" * 64
        self._control_digest = "3" * 64
        self._observation_digest = "4" * 64
        self._fixture_closed = False
        instances.append(self)

    monkeypatch.setattr(sandbox.LinuxSandboxController, "_acquire_kernel", acquire_domain)
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_observe_kernel", lambda self: "fixture-observation")
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_execute_kernel", lambda self: sandbox.FixedTestProcessResult(
        0, b"1 passed\n", b"", b"<testsuite tests='1'/>"))
    def confirm(self):
        self._fixture_closed = True
        self._cgroup.confirm_closed()
        return ("a" * 64, "b" * 64, "c" * 64)

    monkeypatch.setattr(sandbox.LinuxSandboxController, "_confirm_kernel_closed", confirm)
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_release_kernel", lambda self: None)
    controller = sandbox.LinuxSandboxController.acquire(SimpleNamespace(assert_current=lambda: None),
        delegated_parent_fd=4, limits=limits())
    yield controller
    for value in instances:
        os.close(value._cgroup.fd)


def test_full_lifecycle_and_exact_original_evidence(controller_fixture):
    controller = controller_fixture
    assert controller.observe() == "fixture-observation"
    assert controller.execute().returncode == 0
    with pytest.raises(sandbox.SandboxControllerError, match="already_attempted"):
        controller.execute()
    with pytest.raises(sandbox.SandboxControllerError, match="closure_required"):
        controller.release()
    controller.stop()
    evidence = controller.confirm_closed()
    assert controller.confirm_closed() is evidence
    assert controller._fixture_closed
    controller.release()
    controller.release()
    assert controller._cgroup.releases == 1


def test_lost_execution_response_cannot_rerun_and_retains_domain(controller_fixture, monkeypatch):
    controller = controller_fixture

    def lost(_self):
        raise OSError("lost keeper connection")

    monkeypatch.setattr(type(controller), "_execute_kernel", lost)
    with pytest.raises(sandbox.SandboxControllerError) as raised:
        controller.execute()
    assert raised.value.retained_controller is controller and controller.uncertain
    with pytest.raises(sandbox.SandboxControllerError):
        controller.execute()
    controller.stop()
    controller.confirm_closed()
    controller.release()


def test_observation_failure_fences_execution_and_retains_domain(controller_fixture, monkeypatch):
    controller = controller_fixture
    monkeypatch.setattr(type(controller), "_observe_kernel", lambda _self: (_ for _ in ()).throw(ValueError("namespace changed")))
    with pytest.raises(sandbox.SandboxControllerError) as raised:
        controller.observe()
    assert raised.value.retained_controller is controller
    with pytest.raises(sandbox.SandboxControllerError):
        controller.execute()
    assert controller._cgroup.releases == 0


def test_stop_and_closure_failures_retain_original_resources(controller_fixture, monkeypatch):
    controller = controller_fixture
    original_stop = controller._cgroup.stop
    monkeypatch.setattr(controller._cgroup, "stop", lambda: (_ for _ in ()).throw(OSError("kill denied")))
    with pytest.raises(sandbox.SandboxControllerError) as raised:
        controller.stop()
    assert raised.value.retained_controller is controller and controller._cgroup.releases == 0
    monkeypatch.setattr(controller._cgroup, "stop", original_stop)
    controller.stop()
    monkeypatch.setattr(type(controller), "_confirm_kernel_closed", lambda _self: (_ for _ in ()).throw(OSError("namespace FD close failed")))
    with pytest.raises(sandbox.SandboxControllerError) as raised:
        controller.confirm_closed()
    assert raised.value.retained_controller is controller
    with pytest.raises(sandbox.SandboxControllerError):
        controller.release()
    assert controller._cgroup.releases == 0


def test_copied_or_mutated_closure_cannot_release(controller_fixture):
    controller = controller_fixture
    controller.stop()
    evidence = controller.confirm_closed()
    original = controller._closure
    controller._closure = replace(evidence)
    with pytest.raises(sandbox.SandboxControllerError):
        controller.release()
    controller._closure = original
    object.__setattr__(evidence, "resource_digest", "f" * 64)
    with pytest.raises(sandbox.SandboxControllerError):
        controller.release()


def test_partial_acquisition_preserves_controller(monkeypatch):
    allocated = []

    def fail(self, _root, _parent):
        allocated.append(self)
        self._cgroup = FakeCgroup()
        raise OSError("keeper ready lost")

    monkeypatch.setattr(sandbox.LinuxSandboxController, "_acquire_kernel", fail)
    try:
        with pytest.raises(sandbox.SandboxControllerError) as raised:
            sandbox.LinuxSandboxController.acquire(SimpleNamespace(assert_current=lambda: None),
                delegated_parent_fd=4, limits=limits())
        assert raised.value.retained_controller is allocated[0]
        assert allocated[0]._cgroup.releases == 0
    finally:
        for controller in allocated:
            os.close(controller._cgroup.fd)


def mount_inventory(*, propagation=()):
    def mount(index, parent, target, device, writable, *, runtime=False):
        options = tuple(sorted(("rw" if writable else "ro", "nosuid", "nodev") + (() if runtime else ("noexec",))))
        return sandbox.keeper.MountInfo(index, parent, 0, device, "/", target, options,
            propagation if target == "/" else (), "tmpfs", "tmpfs", ("rw",))

    return (mount(1, 99, "/", 1, False), mount(2, 1, "/fleet/source", 2, False),
        mount(3, 1, "/runtime", 3, False, runtime=True),
        mount(4, 1, "/fleet/home", 4, True), mount(5, 1, "/fleet/tmp", 5, True),
        mount(6, 2, "/fleet/source/.pytest_cache", 6, True),
        mount(7, 2, "/fleet/source/.fleet-workflow-results.xml", 7, True))


def bare_controller():
    return sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))


def test_mount_manifest_accounts_role_budget_for_all_writes(monkeypatch):
    controller = bare_controller()
    controller._runtime = [("/runtime", 9, (1, 2, 0, 0), "1" * 64)]
    monkeypatch.setattr(sandbox, "_read_file_at", lambda *_args: b"inventory")
    monkeypatch.setattr(sandbox.keeper, "parse_mountinfo", lambda _raw: mount_inventory())
    manifest = controller._read_mount_manifest(8)
    budgets = dict(controller.profile.writable_budgets)
    assert {item.role: item.writable_bytes for item in manifest.mounts if item.mount.writable} == {
        "home": budgets["home"], "temp": budgets["temp"], "cache": budgets["cache"], "report": budgets["junit"]}


@pytest.mark.parametrize("propagation", [("shared:3",), ("master:2",), ("propagate_from:2",)])
def test_mount_manifest_refuses_propagation(monkeypatch, propagation):
    controller = bare_controller()
    controller._runtime = [("/runtime", 9, (1, 2, 0, 0), "1" * 64)]
    monkeypatch.setattr(sandbox, "_read_file_at", lambda *_args: b"inventory")
    monkeypatch.setattr(sandbox.keeper, "parse_mountinfo", lambda _raw: mount_inventory(propagation=propagation))
    with pytest.raises(sandbox.SandboxControllerError, match="mount_propagation"):
        controller._read_mount_manifest(8)


@pytest.mark.parametrize("mutation", ["nosuid", "nodev", "noexec"])
def test_mount_manifest_refuses_missing_fixed_flags(monkeypatch, mutation):
    controller = bare_controller()
    controller._runtime = [("/runtime", 9, (1, 2, 0, 0), "1" * 64)]
    inventory = list(mount_inventory())
    inventory[0] = replace(inventory[0], options=tuple(item for item in inventory[0].options if item != mutation))
    monkeypatch.setattr(sandbox, "_read_file_at", lambda *_args: b"inventory")
    monkeypatch.setattr(sandbox.keeper, "parse_mountinfo", lambda _raw: tuple(inventory))
    with pytest.raises(sandbox.SandboxControllerError, match="mount_flags"):
        controller._read_mount_manifest(8)


@pytest.mark.parametrize("capacity,inodes", [(4096 * 1024, 1024), (1 << 20, 1025), (1 << 20, 0)])
def test_tmpfs_budget_checks_capacity_and_inodes(monkeypatch, capacity, inodes):
    controller = bare_controller()
    monkeypatch.setattr(sandbox.os, "fstatvfs", lambda _fd: SimpleNamespace(
        f_frsize=4096, f_blocks=capacity // 4096, f_files=inodes))
    monkeypatch.setattr(sandbox.keeper, "_require_filesystem", lambda *_args: None)
    with pytest.raises(sandbox.SandboxControllerError, match="tmpfs"):
        controller._check_tmpfs(9, 1 << 20)


def test_stop_never_waits_for_result_socket_lock():
    controller = bare_controller()
    controller._cgroup = FakeCgroup()
    parent, child = socket.socketpair()
    controller._control = parent
    errors = []
    controller._control_lock.acquire()
    stopped = threading.Thread(target=lambda: _capture(errors, controller.stop))
    try:
        stopped.start()
        stopped.join(0.2)
        assert controller._cgroup.stops == 1
        assert not stopped.is_alive()
    finally:
        controller._control_lock.release()
        stopped.join(2)
        parent.close()
        child.close()
        os.close(controller._cgroup.fd)
    assert errors == []


def test_concurrent_confirm_closed_cannot_close_reused_fd(monkeypatch):
    controller = bare_controller()
    controller._cgroup = FakeCgroup()
    controller._cgroup.populated = False
    controller._fenced = True
    controller._closure_facts = ("a" * 64, "b" * 64, "c" * 64)
    descriptor = os.open(os.devnull, os.O_RDONLY)
    controller._source_fd = descriptor
    replacement: list[int] = []
    first_close_started = threading.Event()
    second_close_seen = threading.Event()
    first = True
    real_close = os.close

    def close(value):
        nonlocal first
        if value != descriptor:
            return real_close(value)
        if first:
            first = False
            real_close(value)
            replacement.append(os.open(os.devnull, os.O_RDONLY))
            first_close_started.set()
            second_close_seen.wait(0.5)
            return None
        second_close_seen.set()
        return real_close(value)

    monkeypatch.setattr(sandbox.os, "close", close)
    errors: list[BaseException] = []

    def confirm():
        try:
            controller.confirm_closed()
        except BaseException as exc:  # pragma: no cover - assertion below reports it
            errors.append(exc)

    first_thread = threading.Thread(target=confirm)
    first_thread.start()
    assert first_close_started.wait(1)
    second_thread = threading.Thread(target=confirm)
    second_thread.start()
    first_thread.join(2)
    second_thread.join(2)
    try:
        assert not first_thread.is_alive() and not second_thread.is_alive()
        assert errors == []
        assert replacement
        os.fstat(replacement[0])
    finally:
        for value in replacement:
            try:
                real_close(value)
            except OSError:
                pass
        real_close(controller._cgroup.fd)


def test_concurrent_release_runs_once_and_preserves_lifecycle_ownership(controller_fixture):
    controller = controller_fixture
    controller.stop()
    controller.confirm_closed()
    entered = threading.Event()
    continue_release = threading.Event()
    original_release = controller._release_kernel
    calls = 0

    def release_kernel():
        nonlocal calls
        calls += 1
        entered.set()
        assert continue_release.wait(1)
        original_release()

    controller._release_kernel = release_kernel
    errors: list[BaseException] = []

    def release():
        try:
            controller.release()
        except BaseException as exc:  # pragma: no cover - assertion below reports it
            errors.append(exc)

    first = threading.Thread(target=release)
    second = threading.Thread(target=release)
    first.start()
    assert entered.wait(1)
    second.start()
    time.sleep(0.05)
    assert second.is_alive()
    continue_release.set()
    first.join(2)
    second.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert calls == 1
    assert controller._closed


def _capture(errors, operation):
    try:
        operation()
    except (RuntimeError, OSError, ValueError) as exc:
        errors.append(exc)


def test_pre_cgroup_partial_acquisition_closes_only_owned_fds(tmp_path):
    controller = bare_controller()
    controller._root_fd = os.open(tmp_path, os.O_RDONLY)
    controller._source_fd = os.dup(controller._root_fd)
    retained = (controller._root_fd, controller._source_fd)
    controller.stop()
    evidence = controller.confirm_closed()
    assert evidence.scope_id == controller.scope_id
    controller.release()
    for descriptor in retained:
        with pytest.raises(OSError):
            os.fstat(descriptor)
    assert tmp_path.is_dir()


def test_known_cgroup_recovery_is_consumed_on_same_controller():
    controller = bare_controller()
    group = FakeCgroup()
    calls = []
    controller._cgroup_recovery = SimpleNamespace(recover_controller=lambda value: (calls.append(value), group)[1])
    try:
        controller.stop()
        assert controller._cgroup is group
        assert controller._cgroup_recovery is None
        assert group.stops == 1 and len(calls) == 1
    finally:
        os.close(group.fd)


@pytest.mark.parametrize("other_operation", ["stop", "confirm_closed"])
def test_concurrent_stop_and_closure_consume_recovery_authority_once(other_operation):
    controller = bare_controller()
    group = FakeCgroup()
    group.populated = False
    first_entered = threading.Event()
    second_entered = threading.Event()
    consume_lock = threading.Lock()
    call_lock = threading.Lock()
    consumed = False
    calls = 0

    def recover(_limits):
        nonlocal consumed, calls
        with call_lock:
            calls += 1
            if calls == 2:
                second_entered.set()
        with consume_lock:
            if consumed:
                raise RuntimeError("original recovery authority already consumed")
            first_entered.set()
            # Give the other caller a bounded chance to consume the original
            # authority. A serialized caller must instead use the recovered
            # controller after this first ownership transfer completes.
            second_entered.wait(0.25)
            consumed = True
            return group

    controller._cgroup_recovery = SimpleNamespace(recover_controller=recover)
    errors: list[BaseException] = []
    first = threading.Thread(target=lambda: _capture(errors, controller.stop))
    second = threading.Thread(target=lambda: _capture(errors, getattr(controller, other_operation)))
    try:
        first.start()
        assert first_entered.wait(1)
        second.start()
        first.join(2)
        second.join(2)
        assert not first.is_alive() and not second.is_alive()
        assert errors == []
        assert calls == 1
        assert controller._cgroup is group and controller._cgroup_recovery is None
        assert not controller.uncertain
    finally:
        first.join(2)
        if second.ident is not None:
            second.join(2)
        os.close(group.fd)


def test_report_mount_is_included_in_tmpfs_quota_readbacks(monkeypatch):
    controller = bare_controller()
    controller._source_fd = 11
    controller._source_identity = (2, 3, 0, 0)
    controller._runtime = []
    observed = []
    monkeypatch.setattr(type(controller), "_open_keeper_path", lambda self, target, directory=True:
        (observed.append((target, directory)), 20)[1])
    monkeypatch.setattr(sandbox, "_fd_identity", lambda _fd: (2, 3, 0, 0))
    monkeypatch.setattr(sandbox.os, "close", lambda _fd: None)
    monkeypatch.setattr(type(controller), "_check_tmpfs", lambda *_args: None)
    controller._check_mount_objects()
    assert ("/fleet/source/.fleet-workflow-results.xml", False) in observed


def proc_stat(pid, parent=0, start=100):
    fields = [0] * 49
    fields[0] = parent
    fields[18] = start
    return f"{pid} (keeper) S {' '.join(map(str, fields))}\n".encode()


def proc_status(pid, parent, nspid):
    return (f"Name:\tkeeper\nPid:\t{pid}\nTgid:\t{pid}\nPPid:\t{parent}\nTracerPid:\t0\n"
        f"Uid:\t{os.getuid()} {os.getuid()} {os.getuid()} {os.getuid()}\n"
        f"Gid:\t{os.getgid()} {os.getgid()} {os.getgid()} {os.getgid()}\n"
        f"NSpid:\t{pid} {nspid}\nThreads:\t1\nNoNewPrivs:\t1\nSeccomp:\t2\nSeccomp_filters:\t1\n"
        + "".join(f"{field}:\t0000000000000000\n" for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))).encode()


@pytest.mark.parametrize("parent,nspid,members,credentials,success", [
    (100, 1, "100\n200\n", 200, True), (100, 1, "100\n200\n", 1, True),
    (99, 1, "100\n200\n", 200, False), (100, 2, "100\n200\n", 200, False),
    (100, 1, "200\n", 200, False), (100, 1, "100\n200\n300\n", 200, False),
    (100, 1, "100\n200\n", 987, False)])
def test_host_keeper_requires_original_cgroup_parent_and_namespace_pid1(
        monkeypatch, parent, nspid, members, credentials, success):
    controller = bare_controller()
    controller._helper = SimpleNamespace(pid=100)
    controller._cgroup = SimpleNamespace()
    monkeypatch.setattr(type(controller), "_read_cgroup_control", lambda *_args: members)
    monkeypatch.setattr(sandbox.os, "open", lambda *_args, **_kwargs: 90)
    monkeypatch.setattr(sandbox.os, "dup", lambda _fd: 92)
    monkeypatch.setattr(sandbox.os, "close", lambda _fd: None)
    monkeypatch.setattr(sandbox.os, "pidfd_open", lambda *_args: 91, raising=False)
    monkeypatch.setattr(sandbox.os, "set_inheritable", lambda *_args: None)
    monkeypatch.setattr(type(controller), "_open_observer", lambda _self: None)
    monkeypatch.setattr(sandbox, "_read_file_at", lambda _fd, name:
        proc_status(200, parent, nspid) if name == "status" else proc_stat(200, parent))
    if success:
        controller._resolve_keeper_identity(credentials)
        assert controller._keeper_pid == 200
    else:
        with pytest.raises(sandbox.SandboxControllerError):
            controller._resolve_keeper_identity(credentials)


def test_observer_failure_retains_original_observer(monkeypatch):
    controller = bare_controller()
    controller._keeper_pid = 200
    retained = object()
    monkeypatch.setattr(sandbox.os, "open", lambda *_args, **_kwargs: 90)
    monkeypatch.setattr(sandbox.os, "close", lambda _fd: None)
    monkeypatch.setattr(sandbox.keeper, "_require_procfs", lambda _fd: None)
    monkeypatch.setattr(sandbox.keeper, "parse_proc_stat", lambda _raw: SimpleNamespace(start_time=100, pid=200))
    monkeypatch.setattr(sandbox, "_read_file_at", lambda *_args: proc_stat(200))
    monkeypatch.setattr(type(controller), "_read_mount_manifest", lambda *_args: object())
    monkeypatch.setattr(type(controller), "_cgroup_path", lambda _self: "/scope")
    def fail(*_args, **_kwargs):
        raise sandbox.keeper.KeeperObservationError("keeper_proc_unavailable", retained_observer=retained)
    monkeypatch.setattr(sandbox.RetainedKeeperProcObserver, "open", fail)
    with pytest.raises(sandbox.keeper.KeeperObservationError):
        controller._open_observer()
    assert controller._observer is retained


@pytest.mark.parametrize("flags", [socket.MSG_TRUNC, socket.MSG_CTRUNC])
def test_protocol_rejects_truncated_packets(monkeypatch, flags):
    credentials = [(socket.SOL_SOCKET, getattr(socket, "SCM_CREDENTIALS", 2),
                    struct.pack("3i", 200, os.getuid(), os.getgid()))]
    channel = SimpleNamespace(recvmsg=lambda *_args: (b"payload", credentials, flags, None))
    monkeypatch.setattr(sandbox.select, "select", lambda *_args: ([channel], [], []))
    monkeypatch.setattr(sandbox.socket, "SCM_CREDENTIALS", 2, raising=False)
    with pytest.raises(sandbox.SandboxControllerError, match="packet_invalid"):
        sandbox._recv_packet(channel, 0.1)


def test_protocol_rejects_and_closes_unexpected_rights(monkeypatch, tmp_path):
    descriptor = os.open(tmp_path, os.O_RDONLY)
    ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("i", descriptor))]
    channel = SimpleNamespace(recvmsg=lambda *_args: (b"payload", ancillary, 0, None))
    monkeypatch.setattr(sandbox.select, "select", lambda *_args: ([channel], [], []))
    with pytest.raises(sandbox.SandboxControllerError, match="unexpected_fd"):
        sandbox._recv_packet(channel, 0.1)
    with pytest.raises(OSError):
        os.fstat(descriptor)


def test_protocol_bad_ancillary_before_rights_still_closes_all_fds(monkeypatch, tmp_path):
    descriptors = [os.open(tmp_path, os.O_RDONLY) for _ in range(2)]
    ancillary = [(999, 999, b"bad"),
        (socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("2i", *descriptors))]
    channel = SimpleNamespace(recvmsg=lambda *_args: (b"payload", ancillary, 0, None))
    monkeypatch.setattr(sandbox.select, "select", lambda *_args: ([channel], [], []))
    try:
        with pytest.raises(sandbox.SandboxControllerError):
            sandbox._recv_packet(channel, 0.1)
        for descriptor in descriptors:
            with pytest.raises(OSError):
                os.fstat(descriptor)
    finally:
        for descriptor in descriptors:
            try:
                os.close(descriptor)
            except OSError:
                pass


@pytest.mark.parametrize("link", ["../../etc/passwd", "/etc/passwd", "/fleet/home/file"])
def test_source_inventory_rejects_symlink_escape(tmp_path, link):
    (tmp_path / "alias").symlink_to(link)
    descriptor = os.open(tmp_path, os.O_RDONLY)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="symlink_escape"):
            sandbox._tree_digest(descriptor, content=True)
    finally:
        os.close(descriptor)


def test_source_inventory_allows_internal_link_without_following(tmp_path):
    (tmp_path / "original").write_text("source", encoding="utf-8")
    (tmp_path / "alias").symlink_to("original")
    descriptor = os.open(tmp_path, os.O_RDONLY)
    try:
        digest, count = sandbox._tree_digest(descriptor, content=True)
        assert len(digest) == 64 and count == 2
    finally:
        os.close(descriptor)


def test_runtime_aliases_retain_lexical_and_canonical_mount_targets(tmp_path):
    canonical = tmp_path / "usr" / "lib"
    canonical.mkdir(parents=True)
    lexical = tmp_path / "lib"
    lexical.symlink_to(canonical, target_is_directory=True)
    aliases = sandbox.LinuxSandboxController._runtime_mount_targets(lexical)
    assert aliases == (str(lexical), str(canonical))


def test_runtime_aliases_reject_isolated_target_and_parent_components(tmp_path):
    with pytest.raises(sandbox.SandboxControllerError, match="target_invalid"):
        sandbox.LinuxSandboxController._runtime_mount_targets(Path("/fleet/source/runtime"))
    with pytest.raises(sandbox.SandboxControllerError, match="target_invalid"):
        sandbox.LinuxSandboxController._runtime_mount_targets(tmp_path / ".." / "outside")


def test_runtime_descriptor_rejects_procfs_target_mismatch(monkeypatch, tmp_path):
    descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    monkeypatch.setattr(sandbox.os.path, "realpath", lambda value, *args, **kwargs: "/different"
                        if str(value).startswith("/proc/self/fd/") else str(value))
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="target_changed"):
            sandbox.LinuxSandboxController._open_runtime_descriptor(str(tmp_path))
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


@pytest.mark.parametrize("link,allowed", [("/lib/libpython.so", True), ("/proc/self/root/etc/passwd", False)])
def test_runtime_symlinks_require_retained_mount_boundary(tmp_path, link, allowed):
    (tmp_path / "alias").symlink_to(link)
    descriptor = os.open(tmp_path, os.O_RDONLY)
    try:
        if allowed:
            digest, count = sandbox._tree_digest(descriptor, content=True,
                sandbox_root="/runtime", allowed_roots=("/runtime", "/lib"))
            assert len(digest) == 64 and count == 1
        else:
            with pytest.raises(sandbox.SandboxControllerError, match="symlink_escape"):
                sandbox._tree_digest(descriptor, content=True,
                    sandbox_root="/runtime", allowed_roots=("/runtime", "/lib"))
    finally:
        os.close(descriptor)


def test_execute_inflight_stop_kills_without_waiting_for_receipt(controller_fixture, monkeypatch):
    controller = controller_fixture
    executing = threading.Event()
    continue_receipt = threading.Event()
    errors = []

    def execute(_self):
        with controller._control_lock:
            executing.set()
            assert continue_receipt.wait(2)
            raise OSError("receipt lost after cgroup kill")

    monkeypatch.setattr(type(controller), "_execute_kernel", execute)
    worker = threading.Thread(target=lambda: _capture(errors, controller.execute))
    worker.start()
    try:
        assert executing.wait(1)
        controller.stop()
        assert controller._cgroup.stops == 1 and not controller._cgroup.populated
        assert worker.is_alive()
    finally:
        continue_receipt.set()
        worker.join(2)
    assert len(errors) == 1 and errors[0].retained_controller is controller
    with pytest.raises(sandbox.SandboxControllerError):
        controller.execute()
    controller.stop()
    controller.confirm_closed()
    controller.release()


@pytest.mark.parametrize("reason", ["cancel", "timeout"])
def test_explicit_stop_returns_original_retained_execution_evidence(controller_fixture, monkeypatch, reason):
    controller = controller_fixture
    sent = threading.Event()
    interrupted = threading.Event()
    errors = []
    controller._control = SimpleNamespace(send=lambda raw: sent.set() or len(raw))

    def receive(*_args):
        assert interrupted.wait(2)
        raise sandbox.SandboxControllerError("sandbox_protocol_eof")

    monkeypatch.setattr(type(controller), "_execute_kernel", _REAL_EXECUTE_KERNEL)
    monkeypatch.setattr(sandbox, "_recv_packet", receive)
    worker = threading.Thread(target=lambda: _capture(errors, controller.execute))
    worker.start()
    try:
        assert sent.wait(1)
        controller.request_stop(reason)
    finally:
        interrupted.set()
        worker.join(2)
    assert len(errors) == 1
    evidence = controller.confirm_stopped_execution()
    assert evidence.reason == reason and evidence.scope_id == controller.scope_id
    assert evidence.closure is controller.confirm_closed()
    assert controller.confirm_stopped_execution() is evidence
    controller.validate_stopped_execution(evidence)
    with pytest.raises(sandbox.SandboxControllerError):
        controller.validate_stopped_execution(replace(evidence))
    object.__setattr__(evidence, "reason", "timeout" if reason == "cancel" else "cancel")
    with pytest.raises(sandbox.SandboxControllerError):
        controller.validate_stopped_execution(evidence)


def test_ordinary_stop_or_prior_socket_error_cannot_issue_stopped_execution(controller_fixture, monkeypatch):
    controller = controller_fixture
    monkeypatch.setattr(type(controller), "_execute_kernel",
        lambda _self: (_ for _ in ()).throw(sandbox.SandboxControllerError("sandbox_protocol_eof")))
    with pytest.raises(sandbox.SandboxControllerError):
        controller.execute()
    with pytest.raises(sandbox.SandboxControllerError):
        controller.request_stop("cancel")
    controller.stop()
    controller.confirm_closed()
    with pytest.raises(sandbox.SandboxControllerError):
        controller.confirm_stopped_execution()


def test_result_protocol_wrong_digest_keeps_original_domain(controller_fixture, monkeypatch):
    controller = controller_fixture
    controller._control = SimpleNamespace(send=lambda raw: len(raw))
    controller._credential_pid = 200
    head = {"type": "result", "returncode": 0, "profile_digest": controller.profile.digest,
        "lengths": [1, 0, 1], "sha256": ["a" * 64, "b" * 64, "c" * 64]}
    packets = iter([(sandbox._canonical(head), (200, os.getuid(), os.getgid())),
                    (b"\x00x", (200, os.getuid(), os.getgid()))])
    monkeypatch.setattr(sandbox, "_recv_packet", lambda *_args: next(packets))
    monkeypatch.setattr(type(controller), "_execute_kernel", _REAL_EXECUTE_KERNEL)
    with pytest.raises(sandbox.SandboxControllerError) as raised:
        controller._execute_kernel()
    assert raised.value.code == "sandbox_execution_digest_invalid"


def test_descendant_holding_stdout_hits_bounded_timeout(monkeypatch):
    processes = []
    real_popen = subprocess.Popen
    def descendant(*_args, **kwargs):
        # The first process exits after forking a child that keeps both pipes.
        process = real_popen([sys.executable, "-c", "import os,time; p=os.fork(); time.sleep(2) if p == 0 else None"],
            stdin=kwargs["stdin"], stdout=kwargs["stdout"], stderr=kwargs["stderr"], start_new_session=True)
        processes.append(process)
        return process
    monkeypatch.setattr(helper.subprocess, "Popen", descendant)
    began = time.monotonic()
    try:
        with pytest.raises(helper.KeeperExecError, match="runner_timeout"):
            helper._run_once({"timeout_seconds": 0.1})
        assert time.monotonic() - began < 0.6
    finally:
        for process in processes:
            try:
                os.killpg(process.pid, 9)
            except ProcessLookupError:
                pass
            process.wait(timeout=2)
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()


def test_open_materialization_handle_blocks_stop_closure_and_release(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / ".pytest_cache").mkdir()
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    controller._defer_materialization = True
    controller._source_fd = os.dup(descriptor)
    controller._source_identity = sandbox._fd_identity(controller._source_fd)
    controller._source_digest, controller._source_entries = sandbox._tree_digest(controller._source_fd, content=True)
    handle = controller.open_source_materialization()
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="materialization_handle_open"):
            controller.stop()
        assert controller._fenced is False
        with pytest.raises(sandbox.SandboxControllerError, match="materialization_handle_open"):
            controller.confirm_closed()
        with pytest.raises(sandbox.SandboxControllerError, match="materialization_handle_open"):
            controller.release()
        assert controller._materialization_open is handle
        handle.close()
        with pytest.raises(sandbox.SandboxControllerError, match="closure_required"):
            controller.confirm_closed()
    finally:
        if controller._source_fd is not None:
            os.close(controller._source_fd)
        os.close(descriptor)


@pytest.mark.parametrize("reason", ["cancel", "timeout"])
def test_stop_during_post_result_observation_stays_unknown(controller_fixture, monkeypatch, reason):
    controller = controller_fixture
    post_observe = threading.Event()
    resume = threading.Event()
    errors = []
    observations = 0

    def execute(_self):
        controller._execute_sent = True
        return sandbox.FixedTestProcessResult(0, b"", b"", b"junit")

    def observe(_self):
        nonlocal observations
        observations += 1
        if observations == 2:
            post_observe.set()
            assert resume.wait(2)
        return "fixture-observation"

    monkeypatch.setattr(type(controller), "_execute_kernel", execute)
    monkeypatch.setattr(type(controller), "_observe_kernel", observe)
    worker = threading.Thread(target=lambda: _capture(errors, controller.execute))
    worker.start()
    try:
        assert post_observe.wait(1)
        controller.request_stop(reason)
    finally:
        resume.set()
        worker.join(2)
    assert len(errors) == 1 and errors[0].code == "sandbox_execution_uncertain"
    with pytest.raises(sandbox.SandboxControllerError, match="stopped_execution_unavailable"):
        controller.confirm_stopped_execution()


@pytest.mark.parametrize("failure", ["sandbox_protocol_invalid", "sandbox_execution_sender_invalid",
    "sandbox_execution_digest_invalid", "sandbox_protocol_timeout"])
def test_explicit_stop_does_not_authenticate_unrelated_protocol_failure(controller_fixture, monkeypatch, failure):
    controller = controller_fixture
    sent = threading.Event()
    resume = threading.Event()
    errors = []
    controller._control = SimpleNamespace(send=lambda raw: sent.set() or len(raw))

    def receive(*_args):
        assert resume.wait(2)
        raise sandbox.SandboxControllerError(failure)

    monkeypatch.setattr(type(controller), "_execute_kernel", _REAL_EXECUTE_KERNEL)
    monkeypatch.setattr(sandbox, "_recv_packet", receive)
    worker = threading.Thread(target=lambda: _capture(errors, controller.execute))
    worker.start()
    try:
        assert sent.wait(1)
        controller.request_stop("cancel")
    finally:
        resume.set()
        worker.join(2)
    assert len(errors) == 1
    controller.confirm_closed()
    with pytest.raises(sandbox.SandboxControllerError, match="stopped_execution_unavailable"):
        controller.confirm_stopped_execution()


def test_stop_before_execute_packet_cannot_claim_started_recipe(controller_fixture, monkeypatch):
    controller = controller_fixture
    observing = threading.Event()
    resume = threading.Event()
    errors = []

    def observe(_self):
        observing.set()
        assert resume.wait(2)
        return "fixture-observation"

    monkeypatch.setattr(type(controller), "_observe_kernel", observe)
    worker = threading.Thread(target=lambda: _capture(errors, controller.execute))
    worker.start()
    try:
        assert observing.wait(1)
        with pytest.raises(sandbox.SandboxControllerError, match="stop_request_unavailable"):
            controller.request_stop("cancel")
        assert controller._stop_reason is None and controller._cgroup.stops == 0
        controller.stop()
    finally:
        resume.set()
        worker.join(2)
    assert len(errors) == 1
    with pytest.raises(sandbox.SandboxControllerError, match="stopped_execution_unavailable"):
        controller.confirm_stopped_execution()


@pytest.mark.parametrize("mode", ["failed_stop", "failed_closure", "after_release", "foreign_evidence"])
def test_stopped_evidence_requires_original_successful_stop_and_closure(controller_fixture, monkeypatch, mode):
    controller = controller_fixture
    sent = threading.Event()
    resume = threading.Event()
    errors = []
    controller._control = SimpleNamespace(send=lambda raw: sent.set() or len(raw))

    def receive(*_args):
        assert resume.wait(2)
        raise sandbox.SandboxControllerError("sandbox_protocol_eof")

    monkeypatch.setattr(type(controller), "_execute_kernel", _REAL_EXECUTE_KERNEL)
    monkeypatch.setattr(sandbox, "_recv_packet", receive)
    if mode == "failed_stop":
        monkeypatch.setattr(controller._cgroup, "stop", lambda: (_ for _ in ()).throw(OSError("kill unavailable")))
    worker = threading.Thread(target=lambda: _capture(errors, controller.execute))
    worker.start()
    try:
        assert sent.wait(1)
        if mode == "failed_stop":
            with pytest.raises(sandbox.SandboxControllerError, match="stop_unconfirmed"):
                controller.request_stop("cancel")
        else:
            controller.request_stop("cancel")
    finally:
        resume.set()
        worker.join(2)
    assert len(errors) == 1
    if mode == "failed_stop":
        with pytest.raises(sandbox.SandboxControllerError, match="stopped_execution_unavailable"):
            controller.confirm_stopped_execution()
    elif mode == "failed_closure":
        monkeypatch.setattr(type(controller), "_confirm_kernel_closed",
            lambda _self: (_ for _ in ()).throw(OSError("closure unavailable")))
        with pytest.raises(sandbox.SandboxControllerError, match="closure_unconfirmed"):
            controller.confirm_stopped_execution()
        assert controller._stopped_evidence is None
    else:
        evidence = controller.confirm_stopped_execution()
        if mode == "after_release":
            controller.release()
            with pytest.raises(sandbox.SandboxControllerError, match="evidence_invalid"):
                controller.validate_stopped_execution(evidence)
        else:
            other = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
            with pytest.raises(sandbox.SandboxControllerError, match="evidence_invalid"):
                other.validate_stopped_execution(evidence)


@pytest.mark.parametrize("reason", [None, 1, [], {}, "finished"])
def test_invalid_stop_reason_is_bounded_rejection(controller_fixture, reason):
    with pytest.raises(sandbox.SandboxControllerError, match="stop_request_unavailable"):
        controller_fixture.request_stop(reason)


def test_keeper_native_diagnostic_does_not_disclose_exception_paths():
    assert helper._error_code(OSError(1, "mount")) == "keeper_mount_errno_1"
    assert helper._error_code(OSError(2, "/private/secret/path")) == "keeper_io_errno_2"
    assert helper._error_code(ValueError("private content")) == "keeper_setup_or_execution_failed"
    assert helper._error_code(helper.KeeperExecError("keeper_config_invalid")) == "keeper_config_invalid"


def test_namespace_mount_source_reopens_and_matches_original_inode(tmp_path, monkeypatch):
    source = tmp_path / "runtime.so"
    source.write_bytes(b"runtime")
    fd = os.open(source, os.O_RDONLY)
    original_readlink = helper.os.readlink
    monkeypatch.setattr(helper.os, "readlink", lambda path: str(source.resolve())
        if path == f"/proc/self/fd/{fd}" else original_readlink(path))
    try:
        rebound = helper._mount_source_in_namespace(fd)
        try:
            assert rebound != fd
            assert os.fstat(rebound).st_ino == os.fstat(fd).st_ino
        finally:
            os.close(rebound)
    finally:
        os.close(fd)


@pytest.mark.parametrize("mode", ["replacement", "parent_symlink", "deleted"])
def test_namespace_mount_source_rejects_replaced_or_redirected_paths(tmp_path, monkeypatch, mode):
    directory = tmp_path / "runtime"
    directory.mkdir()
    source = directory / "runtime.so"
    source.write_bytes(b"runtime")
    fd = os.open(source, os.O_RDONLY)
    path = str(source.resolve())
    if mode == "replacement":
        source.rename(directory / "retained.so")
        source.write_bytes(b"replacement")
    elif mode == "parent_symlink":
        directory.rename(tmp_path / "retained")
        directory.symlink_to(tmp_path / "retained", target_is_directory=True)
    else:
        path += " (deleted)"
    monkeypatch.setattr(helper.os, "readlink", lambda _path: path)
    try:
        with pytest.raises(helper.KeeperExecError, match="mount_source"):
            helper._mount_source_in_namespace(fd)
    finally:
        os.close(fd)


@pytest.mark.parametrize("changed", [None, "gateway", "forwardable", "interface", "malformed"])
def test_ipv6_empty_namespace_allows_only_kernel_reject_sentinels(changed):
    fields = ["0" * 32, "00", "0" * 32, "00", "0" * 32,
              "ffffffff", "00000001", "00000000", "00200200", "lo"]
    if changed == "gateway":
        fields[4] = "0" * 31 + "1"
    elif changed == "forwardable":
        fields[8] = "00000001"
    elif changed == "interface":
        fields[9] = "eth0"
    elif changed == "malformed":
        fields.pop()
    payload = ((" ".join(fields) + "\n") * 2).encode("ascii")
    if changed is None:
        sandbox._require_no_ipv6_routes(payload)
        sandbox._require_no_ipv6_routes(b"")
    else:
        with pytest.raises(sandbox.SandboxControllerError, match="network_route"):
            sandbox._require_no_ipv6_routes(payload)


@pytest.mark.parametrize("changed", [None, "writable", "nodev", "other-device"])
def test_mount_manifest_accepts_only_readonly_exact_null_target(monkeypatch, changed):
    controller = bare_controller()
    controller._runtime = [("/runtime", 9, (1, 2, 0, 0), "1" * 64)]
    controller._null_fd = 10
    mount = sandbox.keeper.MountInfo(8, 1, 0, 8, "/null",
        "/dev/zero" if changed == "other-device" else "/dev/null",
        tuple(sorted(("rw" if changed == "writable" else "ro", "nosuid", "noexec")
            + (("nodev",) if changed == "nodev" else ()))),
        (), "devtmpfs", "udev", ("rw",))
    monkeypatch.setattr(sandbox, "_read_file_at", lambda *_args: b"inventory")
    monkeypatch.setattr(sandbox.keeper, "parse_mountinfo", lambda _raw: (*mount_inventory(), mount))
    if changed is None:
        result = controller._read_mount_manifest(8)
        device = next(item for item in result.mounts if item.role == "null-device")
        assert device.writable_bytes is None and not device.mount.writable
    else:
        with pytest.raises(sandbox.SandboxControllerError):
            controller._read_mount_manifest(8)


def test_null_mount_cannot_reopen_regular_runtime_file(tmp_path, monkeypatch):
    source = tmp_path / "ordinary"
    source.write_bytes(b"not a device")
    fd = os.open(source, os.O_RDONLY)
    monkeypatch.setattr(helper.os, "readlink", lambda _path: str(source))
    try:
        with pytest.raises(helper.KeeperExecError, match="mount_source_invalid"):
            helper._mount_source_in_namespace(fd, null_device=True)
    finally:
        os.close(fd)
