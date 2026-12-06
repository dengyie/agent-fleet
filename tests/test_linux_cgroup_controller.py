"""FD-relative cgroup controller tests.

The default fixture suite uses regular temporary directories only. Tests marked
live require an administrator-delegated Linux cgroup and are not run on macOS.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from fleet_core.process import linux_cgroup_controller as cgroup
from fleet_core.process import linux_cgroup_exec as trampoline


def _write(path: Path, value: str = "") -> None:
    path.write_text(value, encoding="ascii")


def _control_set(path: Path, *, child: bool = False) -> None:
    _write(path / "cgroup.type", "domain\n")
    _write(path / "cgroup.controllers", "cpu memory pids\n")
    _write(path / "cgroup.subtree_control", "cpu memory pids\n")
    _write(path / "cgroup.procs")
    _write(path / "cgroup.events", "populated 0\n")
    _write(path / "cgroup.kill")
    _write(path / "memory.max", "0000000\n" if child else "max\n")
    _write(path / "memory.swap.max", "0\n" if child else "max\n")
    _write(path / "pids.max", "0\n" if child else "max\n")
    _write(path / "cpu.max", "1000 100000\n" if child else "max 100000\n")


@pytest.fixture
def fake_parent(tmp_path, monkeypatch):
    parent = tmp_path / "delegated"
    parent.mkdir()
    _control_set(parent)
    # Explicitly model a local filesystem fixture. Production validation has
    # no environment bypass and remains strict Linux cgroup2/fstatfs.
    monkeypatch.setattr(cgroup, "_validate_linux_parent", lambda fd: None)
    monkeypatch.setattr(cgroup, "_is_cgroup2", lambda fd: True)
    monkeypatch.setattr(trampoline, "_validate_linux_fd", lambda fd: None)
    real_mkdir = cgroup.os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, mode, dir_fd=dir_fd)
        if dir_fd is not None:
            child = parent / path
            _control_set(child, child=True)

    monkeypatch.setattr(cgroup.os, "mkdir", mkdir)
    real_rmdir = cgroup.os.rmdir
    controls = (
        "cgroup.type", "cgroup.controllers", "cgroup.subtree_control", "cgroup.procs",
        "cgroup.events", "cgroup.kill", "memory.max", "memory.swap.max", "pids.max", "cpu.max",
    )

    def rmdir(path, *, dir_fd=None):
        child = parent / path
        if dir_fd is not None and child.parent == parent and child.is_dir():
            for control in controls:
                target = child / control
                if target.is_symlink() or target.is_file():
                    target.unlink()
        real_rmdir(path, dir_fd=dir_fd)

    monkeypatch.setattr(cgroup.os, "rmdir", rmdir)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    yield parent, fd
    os.close(fd)


def limits():
    return cgroup.LinuxCgroupLimits(1024 * 1024, 8, 1000, 100000)


@pytest.fixture
def retained_authority(fake_parent, monkeypatch):
    parent, fd = fake_parent
    real_open = cgroup.os.open
    failed = {"value": False}

    def fail_child_once(path, flags, mode=0o777, *, dir_fd=None):
        if path == "child" and dir_fd is not None and not failed["value"]:
            failed["value"] = True
            raise OSError("injected child open failure")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cgroup.os, "open", fail_child_once)
    with pytest.raises(cgroup.CgroupControllerError, match="cgroup_child_authority_unavailable") as raised:
        cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    authority = raised.value.retained_authority
    assert isinstance(authority, cgroup.RetainedCgroupAuthority)
    yield parent, fd, authority
    if not authority._consumed:
        if authority.child_fd is not None and authority.child_fd >= 0:
            os.close(authority.child_fd)
        if authority.parent_fd >= 0:
            os.close(authority.parent_fd)


def test_limits_reject_bool_bounds_and_unbounded_values():
    with pytest.raises(cgroup.CgroupControllerError, match="invalid_cgroup_limits"):
        cgroup.LinuxCgroupLimits(True, 8, 1000, 100000)
    with pytest.raises(cgroup.CgroupControllerError, match="invalid_cgroup_limits"):
        cgroup.LinuxCgroupLimits(1024, 0, 1000, 100000)
    with pytest.raises(cgroup.CgroupControllerError, match="invalid_cgroup_limits"):
        cgroup.LinuxCgroupLimits(1024, 8, 1000, 0)


@pytest.mark.parametrize("name", ["", ".", "..", "/tmp", "bad/name", "bad\nname", type("S", (str,), {})("child")])
def test_child_name_is_exact_bounded_identifier(fake_parent, name):
    _, fd = fake_parent
    with pytest.raises(cgroup.CgroupControllerError, match="invalid_cgroup_name"):
        cgroup.LinuxCgroupController.open(fd, name=name, limits=limits())


def test_parent_fd_must_be_directory_with_empty_processes(tmp_path):
    regular = tmp_path / "file"
    regular.write_text("", encoding="ascii")
    fd = os.open(regular, os.O_RDONLY)
    try:
        with pytest.raises(cgroup.CgroupControllerError, match="invalid_cgroup_parent"):
            cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    finally:
        os.close(fd)


def test_nonempty_parent_is_rejected_without_child_creation(tmp_path):
    parent = tmp_path / "delegated"
    parent.mkdir()
    _control_set(parent)
    _write(parent / "cgroup.procs", "123\n")
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    original_validate = cgroup._validate_linux_parent
    cgroup._validate_linux_parent = lambda fd: None
    try:
        with pytest.raises(cgroup.CgroupControllerError, match="cgroup_parent_not_empty"):
            cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
        assert not (parent / "child").exists()
    finally:
        cgroup._validate_linux_parent = original_validate
        os.close(fd)


def test_local_fixture_writes_controls_and_reads_back_limits(fake_parent):
    parent, fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    assert controller.fileno() >= 0
    assert controller.scope_id.startswith("cg-")
    assert controller.uncertain is False
    assert (parent / "child" / "memory.max").read_text() == "1048576\n"
    assert (parent / "child" / "memory.swap.max").read_text() == "0\n"
    assert (parent / "child" / "pids.max").read_text() == "8\n"
    assert (parent / "child" / "cpu.max").read_text() == "1000 100000\n"
    controller.close()
    assert controller.closed is True
    assert not (parent / "child").exists()


def test_child_open_failure_retains_typed_authority_for_recovery(retained_authority):
    parent, _fd, authority = retained_authority
    assert authority.child_fd is None
    assert authority.child_identity is not None
    controller = authority.recover_controller(limits())
    assert controller.uncertain is False
    _write(parent / "child" / "cgroup.events", "populated 0\n")
    controller.close()
    assert authority._consumed is True


@pytest.mark.parametrize("failure_stage", ["write", "readback"])
@pytest.mark.parametrize("safety_check", ["uncertainty", "execution_fence"])
def test_recovery_limit_failure_retains_uncertain_fenced_controller(
    retained_authority, monkeypatch, failure_stage, safety_check,
):
    _parent, _fd, authority = retained_authority
    original_write = cgroup._write
    original_read = cgroup._read
    memory_written = False

    def write_limit(fd, control, value):
        nonlocal memory_written
        if control == "memory.max" and failure_stage == "write":
            raise cgroup.CgroupControllerError("cgroup_control_write_failed")
        original_write(fd, control, value)
        if control == "memory.max":
            memory_written = True

    def read_limit(fd, control, **kwargs):
        if control == "memory.max" and memory_written:
            return "0\n"
        return original_read(fd, control, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(cgroup, "_write", write_limit)
        fault.setattr(cgroup, "_read", read_limit)
        with pytest.raises(cgroup.CgroupControllerError, match="cgroup_limits_unavailable") as raised:
            authority.recover_controller(limits())
    controller = raised.value.retained_controller
    assert controller is not None
    try:
        assert authority._consumed is True
        assert raised.value.retained_authority is None
        assert raised.value.__cause__.code == (
            "cgroup_control_write_failed" if failure_stage == "write" else "cgroup_limit_readback_failed"
        )
        os.fstat(controller.fileno())
        if safety_check == "uncertainty":
            assert controller.uncertain is True
            assert controller._execution_fenced is True
        else:
            popen_calls = []

            def unexpected_popen(*args, **kwargs):
                popen_calls.append((args, kwargs))
                raise AssertionError("failed limit setup must reject spawn before Popen")

            monkeypatch.setattr(cgroup.subprocess, "Popen", unexpected_popen)
            with pytest.raises(cgroup.CgroupClosureUnconfirmed, match="cgroup_controller_unavailable"):
                controller.spawn(["true"], cwd=str(Path("/")))
            assert popen_calls == []
    finally:
        controller.close()


def test_recovery_rejects_replacement_child_inode(retained_authority):
    parent, _fd, authority = retained_authority
    assert authority.child_identity is not None
    (parent / "child").rename(parent / "original-child")
    (parent / "child").mkdir()
    _control_set(parent / "child", child=True)
    replacement = os.stat(parent / "child")
    assert (replacement.st_dev, replacement.st_ino) != authority.child_identity
    with pytest.raises(cgroup.CgroupClosureUnconfirmed, match="cgroup_identity_changed"):
        authority.recover_controller(limits())
    assert authority._consumed is False
    assert (parent / "child" / "memory.max").read_text() == "0000000\n"


def test_recovery_refuses_when_original_child_identity_was_not_captured(fake_parent, monkeypatch):
    parent, fd = fake_parent
    real_open = cgroup.os.open
    real_stat = cgroup.os.stat

    def fail_child_identity(path, *, dir_fd=None, follow_symlinks=True):
        if path == "child" and dir_fd is not None and not follow_symlinks:
            raise OSError("injected fstatat failure")
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(cgroup.os, "stat", fail_child_identity)
    real_mkdir = cgroup.os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, mode, dir_fd=dir_fd)
        if path == "child" and dir_fd is not None:
            _control_set(parent / path, child=True)

    monkeypatch.setattr(cgroup.os, "mkdir", mkdir)
    with pytest.raises(cgroup.CgroupControllerError, match="cgroup_child_identity_unavailable") as raised:
        cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    authority = raised.value.retained_authority
    assert authority is not None and authority.child_identity is None
    opened: list[str] = []

    def track_open(path, flags, mode=0o777, *, dir_fd=None):
        if path == "child" and dir_fd == authority.parent_fd:
            opened.append(path)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cgroup.os, "open", track_open)
    with pytest.raises(cgroup.CgroupClosureUnconfirmed, match="cgroup_child_identity_unavailable"):
        authority.recover_controller(limits())
    assert opened == []
    os.close(authority.parent_fd)


def test_retained_authority_concurrent_recovery_transfers_once(retained_authority, monkeypatch):
    _parent, _fd, authority = retained_authority
    original_identity = cgroup._identity
    first_entered = threading.Event()
    release_first = threading.Event()
    identity_calls = 0
    calls_lock = threading.Lock()

    def block_first_parent_identity(fd, *, code="invalid_cgroup_identity"):
        nonlocal identity_calls
        if fd == authority.parent_fd:
            with calls_lock:
                identity_calls += 1
                first = identity_calls == 1
            if first:
                first_entered.set()
                assert release_first.wait(2)
        return original_identity(fd, code=code)

    monkeypatch.setattr(cgroup, "_identity", block_first_parent_identity)
    results: list[object] = []

    def recover():
        try:
            results.append(authority.recover_controller(limits()))
        except (cgroup.CgroupControllerError, cgroup.CgroupClosureUnconfirmed, OSError) as exc:
            # Capture expected typed failures so both threads are observable.
            results.append(exc)

    first = threading.Thread(target=recover)
    second = threading.Thread(target=recover)
    first.start()
    assert first_entered.wait(2)
    second.start()
    time.sleep(0.02)
    release_first.set()
    first.join(2)
    second.join(2)
    assert not first.is_alive() and not second.is_alive()
    controllers = [item for item in results if isinstance(item, cgroup.LinuxCgroupController)]
    failures = [item for item in results if isinstance(item, cgroup.CgroupClosureUnconfirmed)]
    assert len(controllers) == 1
    assert len(failures) == 1
    controllers[0].close()


def test_symlink_control_and_child_replacement_fail_closed(fake_parent):
    parent, fd = fake_parent
    real_mkdir = cgroup.os.mkdir

    def mkdir_without_controls(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, mode, dir_fd=dir_fd)
        child = parent / path
        _control_set(child)
        (child / "memory.max").unlink()
        (child / "memory.max").symlink_to(parent / "cgroup.events")

    cgroup.os.mkdir = mkdir_without_controls
    try:
        with pytest.raises(cgroup.CgroupControllerError, match="cgroup_limits_unavailable") as raised:
            cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
        controller = raised.value.retained_controller
        assert controller is not None and controller.uncertain
        (parent / "child" / "memory.max").unlink()
        _write(parent / "child" / "memory.max", "1048576\n")
        controller.close()
    finally:
        cgroup.os.mkdir = real_mkdir
    assert not (parent / "child").exists() or (parent / "child").is_dir()


def test_stop_timeout_keeps_uncertain_controller_and_descriptors(fake_parent, monkeypatch):
    parent, fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits(), closure_timeout_s=.01)
    _write(parent / "child" / "cgroup.events", "populated 1\n")
    with pytest.raises(cgroup.CgroupClosureUnconfirmed):
        controller.stop()
    assert controller.uncertain is True
    assert controller.closed is False
    os.fstat(controller.fileno())
    with pytest.raises(cgroup.CgroupClosureUnconfirmed):
        controller.release()
    _write(parent / "child" / "cgroup.events", "populated 0\n")
    controller.close()


def test_close_requires_closure_evidence_and_is_idempotent(fake_parent):
    parent, fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    evidence = controller.close()
    assert type(evidence) is cgroup.CgroupClosureEvidence
    assert controller.closed is True
    assert controller.close() is evidence
    assert not (parent / "child").exists()


def test_release_without_confirmed_closure_is_rejected(fake_parent):
    parent, fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    with pytest.raises(cgroup.CgroupClosureUnconfirmed):
        controller.release()
    assert controller.uncertain is True
    assert (parent / "child").exists()
    controller.close()


def test_trampoline_claim_writes_and_verifies_pid(tmp_path, monkeypatch):
    cgroup_dir = tmp_path / "child"
    cgroup_dir.mkdir()
    _write(cgroup_dir / "cgroup.procs")
    fd = os.open(cgroup_dir, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(trampoline.os, "getpid", lambda: 42)
    monkeypatch.setattr(trampoline.os, "getppid", lambda: 7)
    monkeypatch.setattr(trampoline, "_validate_linux_fd", lambda fd: None)
    try:
        trampoline.claim_self(fd, pid=42, expected_parent_pid=7)
        assert (cgroup_dir / "cgroup.procs").read_text() == "42\n"
    finally:
        os.close(fd)


def test_control_write_partial_is_fail_closed_without_retry(fake_parent, monkeypatch):
    parent, fd = fake_parent
    writes: list[bytes] = []
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    real_write = cgroup.os.write

    def short_write(descriptor, payload):
        writes.append(bytes(payload))
        if len(writes) == 1:
            return max(0, len(payload) - 1)
        return real_write(descriptor, payload)

    monkeypatch.setattr(cgroup.os, "write", short_write)
    with pytest.raises(cgroup.CgroupControllerError, match="cgroup_control_write_failed"):
        cgroup._write(controller.fileno(), "memory.max", "123\n")
    assert len(writes) == 1
    _write(parent / "child" / "cgroup.events", "populated 0\n")
    # Restore the injected write before closing the fixture controls.
    monkeypatch.setattr(cgroup.os, "write", real_write)
    controller.close()


def test_trampoline_partial_claim_is_fail_closed_without_retry(tmp_path, monkeypatch):
    cgroup_dir = tmp_path / "child"
    cgroup_dir.mkdir()
    _write(cgroup_dir / "cgroup.procs")
    fd = os.open(cgroup_dir, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(trampoline, "_validate_linux_fd", lambda fd: None)
    monkeypatch.setattr(trampoline.os, "getpid", lambda: 42)
    monkeypatch.setattr(trampoline.os, "getppid", lambda: 7)
    real_write = trampoline.os.write
    writes: list[bytes] = []

    def short_write(descriptor, payload):
        writes.append(bytes(payload))
        return max(0, len(payload) - 1)

    monkeypatch.setattr(trampoline.os, "write", short_write)
    try:
        with pytest.raises(trampoline.CgroupExecError, match="cgroup_claim_failed"):
            trampoline.claim_self(fd, pid=42, expected_parent_pid=7)
        assert len(writes) == 1
    finally:
        trampoline.os.write = real_write
        os.close(fd)


def test_handshake_failure_helper_is_rekilled_reaped_before_closure(fake_parent, monkeypatch):
    parent, fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits(), closure_timeout_s=.01)

    class Helper:
        def __init__(self):
            self.kill_calls = 0
            self.wait_calls = 0
            self.reaped = False

        def kill(self):
            self.kill_calls += 1

        def wait(self, timeout=None):
            self.wait_calls += 1
            if not self.reaped:
                raise cgroup.subprocess.TimeoutExpired("helper", timeout)
            return -9

        def poll(self):
            return -9 if self.reaped else None

    helper = Helper()
    monkeypatch.setattr(cgroup.subprocess, "Popen", lambda *args, **kwargs: helper)
    monkeypatch.setattr(cgroup.select, "select", lambda *args, **kwargs: ([], [], []))
    with pytest.raises(cgroup.CgroupClosureUnconfirmed, match="cgroup_claim_unconfirmed"):
        controller.spawn(["true"], cwd=str(Path("/")))
    assert helper.kill_calls == 1 and helper.wait_calls == 1
    _write(parent / "child" / "cgroup.events", "populated 0\n")
    with pytest.raises(cgroup.CgroupClosureUnconfirmed, match="cgroup_unclaimed_helper_not_reaped"):
        controller.stop()
    assert helper.kill_calls == 2 and helper.wait_calls == 2
    with pytest.raises(cgroup.CgroupClosureUnconfirmed):
        controller.confirm_closed()
    with pytest.raises(cgroup.CgroupClosureUnconfirmed, match="cgroup_closure_evidence_required"):
        controller.release()
    assert (parent / "child").exists()
    helper.reaped = True
    controller.stop()
    assert helper.kill_calls == 4 and helper.wait_calls == 4
    controller.close()


def test_stop_waits_for_inflight_spawn_handshake(fake_parent, monkeypatch):
    _parent, fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(fd, name="child", limits=limits())
    launched = threading.Event()
    send_ready = threading.Event()
    stopped = threading.Event()

    class Child:
        def poll(self):
            return 0

        def kill(self):
            return None

        def wait(self, timeout=None):
            return 0

    def fake_popen(*args, **kwargs):
        launched.set()
        assert send_ready.wait(2)
        os.write(kwargs["pass_fds"][1], b"1")
        return Child()

    monkeypatch.setattr(cgroup.subprocess, "Popen", fake_popen)
    outcomes: list[object] = []

    def spawn():
        try:
            outcomes.append(controller.spawn(["true"], cwd=str(Path("/"))))
        except (cgroup.CgroupControllerError, cgroup.CgroupClosureUnconfirmed, OSError) as exc:
            outcomes.append(exc)

    def stop():
        controller.stop()
        stopped.set()

    spawner = threading.Thread(target=spawn)
    spawner.start()
    assert launched.wait(2)
    stopper = threading.Thread(target=stop)
    stopper.start()
    time.sleep(0.02)
    assert not stopped.is_set()
    send_ready.set()
    spawner.join(2)
    stopper.join(2)
    assert not spawner.is_alive() and not stopper.is_alive()
    assert len(outcomes) == 1 and not isinstance(outcomes[0], Exception)
    assert stopped.is_set()
    controller.close()


@pytest.mark.parametrize("kind", ["parent", "child", "duplicate", "bool", "closed"])
def test_spawn_rejects_invalid_or_ancestor_pass_fds_before_launch(fake_parent, monkeypatch, kind):
    _parent, parent_fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(parent_fd, name="child", limits=limits())
    descriptor = os.open(os.devnull, os.O_RDONLY)
    values = {"parent": (controller._parent_fd,), "child": (controller._child_fd,),
        "duplicate": (descriptor, descriptor), "bool": (True,)}
    if kind == "closed":
        os.close(descriptor)
        values[kind] = (descriptor,)
    launched = []
    def launch(*_args, **_kwargs):
        launched.append(True)
        raise AssertionError("invalid inherited authority must never reach Popen")
    monkeypatch.setattr(cgroup.subprocess, "Popen", launch)
    try:
        with pytest.raises(cgroup.CgroupClosureUnconfirmed):
            controller.spawn(["true"], cwd="/", pass_fds=values[kind])
        assert launched == []
    finally:
        if kind != "closed":
            os.close(descriptor)
        controller.close()


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("cwd", ["/", Path("/")])
def test_spawn_preserves_valid_pass_fd_without_changing_default(fake_parent, monkeypatch, explicit, cwd):
    _parent, parent_fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(parent_fd, name="child", limits=limits())
    descriptor = os.open(os.devnull, os.O_RDONLY)
    seen = []
    child = type("Child", (), {"poll": lambda self: 0, "wait": lambda self, timeout=None: 0})()

    def launch(*_args, **kwargs):
        seen.append(kwargs["pass_fds"])
        os.write(kwargs["pass_fds"][1], b"1")
        return child

    monkeypatch.setattr(cgroup.subprocess, "Popen", launch)
    try:
        controller.spawn(["true"], cwd=cwd, **({"pass_fds": (descriptor,)} if explicit else {}))
        assert seen[0][0] == controller._child_fd
        assert (descriptor in seen[0][2:]) is explicit
        os.fstat(descriptor)
    finally:
        os.close(descriptor)
        controller.close()


@pytest.mark.parametrize("args", [[], ["x"], ["-1", "7"], ["3", "bad"], ["3", "7"]])
def test_trampoline_main_rejects_bounded_invalid_argv(args):
    assert trampoline.main(args) == 126


def test_trampoline_parent_race_returns_126(tmp_path, monkeypatch):
    cgroup_dir = tmp_path / "child"
    cgroup_dir.mkdir()
    _write(cgroup_dir / "cgroup.procs")
    fd = os.open(cgroup_dir, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(trampoline.os, "getpid", lambda: 42)
    parents = iter([7, 8])
    monkeypatch.setattr(trampoline.os, "getppid", lambda: next(parents))
    monkeypatch.setattr(trampoline, "_validate_linux_fd", lambda fd: None)
    try:
        with pytest.raises(trampoline.CgroupExecError, match="cgroup_parent_changed"):
            trampoline.claim_self(fd, pid=42, expected_parent_pid=7)
    finally:
        os.close(fd)


@pytest.mark.skipif(sys.platform != "linux" or os.environ.get("FLEET_LIVE_CGROUP_TESTS") != "1",
                    reason="requires authorized delegated Linux cgroup parent")
def test_live_linux_cgroup_controller_requires_external_delegated_parent():
    delegated_fd = os.environ.get("FLEET_DELEGATED_CGROUP_FD")
    if delegated_fd is None:
        pytest.skip("FLEET_DELEGATED_CGROUP_FD is not supplied")
    fd = int(delegated_fd)
    controller = cgroup.LinuxCgroupController.open(fd, name=f"fleet-live-{uuid.uuid4().hex[:12]}", limits=limits())
    try:
        code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"
        process = controller.spawn([sys.executable, "-c", code], cwd=str(Path("/")))
        assert process.poll() is None
        members = cgroup._processes(cgroup._read(controller.fileno(), "cgroup.procs"))
        assert members
        controller.stop()
        assert not cgroup._populated(cgroup._read(controller.fileno(), "cgroup.events"))
        assert controller.close().scope_id == controller.scope_id
    finally:
        if not controller.closed:
            controller.close()


def test_trampoline_script_entry_rejects_missing_claim_arguments():
    # spawn executes this file with -I, not the imported main() function.
    # An absent entry point exits zero before claiming the cgroup or sending
    # readiness, which only a real subprocess invocation can expose.
    process = subprocess.run([sys.executable, "-I", str(Path(trampoline.__file__).resolve())],
        capture_output=True, timeout=5, check=False)
    assert process.returncode == 126


@pytest.mark.parametrize("count,accepted", [(132, True), (133, False)])
def test_spawn_supports_bounded_exact_runtime_inventory(fake_parent, monkeypatch, count, accepted):
    _parent, parent_fd = fake_parent
    controller = cgroup.LinuxCgroupController.open(parent_fd, name="child", limits=limits())
    descriptors = tuple(os.open(os.devnull, os.O_RDONLY) for _ in range(count))
    seen = []
    child = type("Child", (), {"poll": lambda self: 0, "wait": lambda self, timeout=None: 0})()

    def launch(*_args, **kwargs):
        seen.append(kwargs["pass_fds"])
        os.write(kwargs["pass_fds"][1], b"1")
        return child

    monkeypatch.setattr(cgroup.subprocess, "Popen", launch)
    try:
        if accepted:
            controller.spawn(["true"], cwd="/", pass_fds=descriptors)
            assert seen[0][2:] == descriptors
        else:
            with pytest.raises(cgroup.CgroupClosureUnconfirmed):
                controller.spawn(["true"], cwd="/", pass_fds=descriptors)
            assert not seen
    finally:
        for fd in descriptors:
            os.close(fd)
        controller.close()
