"""Exact runtime file mounts; local fixtures do not qualify a Linux sandbox."""
from __future__ import annotations

import os
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from fleet_core.process import linux_sandbox_controller as sandbox
from fleet_core.process import linux_sandbox_keeper_exec as helper
from tests.test_linux_sandbox_controller import bare_controller


def test_runtime_file_hash_is_repeatable_and_offset_independent(tmp_path):
    path = tmp_path / "lib.so"
    path.write_bytes(b"first-native-runtime")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.read(descriptor, 5)
        first = sandbox._runtime_content_digest(descriptor, target=str(path), allowed_roots=(str(path),))
        assert os.lseek(descriptor, 0, os.SEEK_CUR) == 5
        assert sandbox._runtime_content_digest(descriptor, target=str(path), allowed_roots=(str(path),)) == first
        path.write_bytes(b"other-native-runtime")
        assert sandbox._runtime_content_digest(descriptor, target=str(path), allowed_roots=(str(path),)) != first
    finally:
        os.close(descriptor)


def test_runtime_file_hash_rejects_hardlinks(tmp_path):
    path = tmp_path / "lib.so"
    path.write_bytes(b"runtime")
    os.link(path, tmp_path / "alias.so")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="sandbox_source_hardlink"):
            sandbox._runtime_content_digest(descriptor, target=str(path), allowed_roots=(str(path),))
    finally:
        os.close(descriptor)


def test_runtime_file_hash_rejects_concurrent_content_change(tmp_path, monkeypatch):
    path = tmp_path / "lib.so"
    path.write_bytes(b"runtime")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    original = os.pread
    changed = False

    def changing_read(fd, count, offset):
        nonlocal changed
        data = original(fd, count, offset)
        if fd == descriptor and not changed:
            changed = True
            path.write_bytes(b"changed runtime")
        return data

    monkeypatch.setattr(os, "pread", changing_read)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="sandbox_runtime_changed"):
            sandbox._runtime_content_digest(descriptor, target=str(path), allowed_roots=(str(path),))
    finally:
        os.close(descriptor)


def test_runtime_digest_preserves_directory_symlink_confinement(tmp_path):
    (tmp_path / "escape").symlink_to("/etc/passwd")
    descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="sandbox_symlink_escape"):
            sandbox._runtime_content_digest(descriptor, target=str(tmp_path), allowed_roots=(str(tmp_path),))
    finally:
        os.close(descriptor)


def test_runtime_file_target_creates_only_exclusive_placeholder(tmp_path):
    runtime = tmp_path / "lib.so"
    runtime.write_bytes(b"native-runtime")
    root = tmp_path / "private-root"
    root.mkdir()
    descriptor = os.open(runtime, os.O_RDONLY | os.O_NOFOLLOW)
    target = root / "usr/lib/libexample.so"
    try:
        helper._prepare_runtime_target(str(root), "/usr/lib/libexample.so", descriptor)
        assert target.is_file() and target.read_bytes() == b""
        with pytest.raises((helper.KeeperExecError, FileExistsError)):
            helper._prepare_runtime_target(str(root), "/usr/lib/libexample.so", descriptor)
    finally:
        os.close(descriptor)


def test_runtime_file_target_rejects_parent_symlink(tmp_path):
    root = tmp_path / "private-root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "usr").symlink_to(outside, target_is_directory=True)
    runtime = tmp_path / "lib.so"
    runtime.write_bytes(b"native-runtime")
    descriptor = os.open(runtime, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        with pytest.raises(helper.KeeperExecError, match="keeper_mount_target_invalid"):
            helper._prepare_runtime_target(str(root), "/usr/lib/libexample.so", descriptor)
        assert not list(outside.iterdir())
    finally:
        os.close(descriptor)


@pytest.fixture
def runtime_config(tmp_path, monkeypatch):
    with ExitStack() as stack:
        def retain(path, *, directory=False):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                         | (os.O_DIRECTORY if directory else 0))
            stack.callback(os.close, fd)
            return fd

        for name in ("source", "scratch", "python"):
            (tmp_path / name).mkdir()
        library = tmp_path / "libexample.so"
        library.write_bytes(b"runtime")
        null_fd = retain(os.devnull)
        monkeypatch.setattr(helper.os, "makedev", lambda major, minor: os.fstat(null_fd).st_rdev)
        config = {
            "op": "configure", "profile_digest": "a" * 64,
            "source_fd": retain(tmp_path / "source", directory=True),
            "null_fd": null_fd,
            "scratch_fd": retain(tmp_path / "scratch", directory=True),
            "scratch_path": str(tmp_path / "scratch"),
            "runtime_mounts": [
                {"fd": retain(tmp_path / "python", directory=True), "target": "/opt/python"},
                {"fd": retain(library), "target": "/usr/lib/libexample.so"},
            ],
            "runtime_aliases": [{"path": "/lib/libexample.so", "target": "/usr/lib/libexample.so"}],
            "budgets": {name: 1 << 20 for name in ("home", "temp", "cache", "junit")},
            "root_bytes": 1 << 20, "cpu_seconds": 30, "timeout_seconds": 30,
        }
        yield config, retain(tmp_path, directory=True), retain


def test_keeper_accepts_bounded_mixed_runtime_inventory(runtime_config, tmp_path):
    config, control_fd, retain = runtime_config
    for number in range(17):
        path = tmp_path / f"native{number}.so"
        path.write_bytes(b"runtime")
        config["runtime_mounts"].append({"fd": retain(path), "target": f"/usr/lib/{path.name}"})
    helper._validate_config(config, control_fd)


def test_keeper_rejects_file_descendant_alias(runtime_config):
    config, control_fd, _retain = runtime_config
    config["runtime_aliases"][0]["target"] += "/child"
    with pytest.raises(helper.KeeperExecError, match="keeper_runtime_alias_invalid"):
        helper._validate_config(config, control_fd)


def test_keeper_rejects_hardlinked_runtime_file(runtime_config, tmp_path):
    config, control_fd, _retain = runtime_config
    os.link(tmp_path / "libexample.so", tmp_path / "hardlink.so")
    with pytest.raises(helper.KeeperExecError, match="keeper_fd_invalid"):
        helper._validate_config(config, control_fd)


@pytest.mark.parametrize("target", ["/usr/lib/libexample.so/child", "/.old-root", "/.old-root/lib.so"])
def test_keeper_rejects_runtime_file_overlap_and_reserved_target(runtime_config, tmp_path, target):
    config, control_fd, retain = runtime_config
    path = tmp_path / "other.so"
    path.write_bytes(b"other")
    config["runtime_mounts"].append({"fd": retain(path), "target": target})
    with pytest.raises(helper.KeeperExecError):
        helper._validate_config(config, control_fd)


def test_controller_checks_exact_private_runtime_alias(tmp_path):
    proc = tmp_path / "proc"
    (proc / "root/lib").mkdir(parents=True)
    alias = proc / "root/lib/libexample.so"
    alias.symlink_to("/usr/lib/libexample.so")
    descriptor = os.open(proc, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    controller = bare_controller()
    controller._observer = SimpleNamespace(fileno=lambda: descriptor)
    controller._runtime_aliases = (("/lib/libexample.so", "/usr/lib/libexample.so"),)
    try:
        controller._check_runtime_alias_objects()
        alias.rename(alias.with_name("original.so"))
        alias.symlink_to("/etc/passwd")
        with pytest.raises(sandbox.SandboxControllerError, match="sandbox_runtime_alias_changed"):
            controller._check_runtime_alias_objects()
    finally:
        os.close(descriptor)


def test_runtime_special_file_rejected_without_read(tmp_path):
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    descriptor = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="sandbox_runtime_type_invalid"):
            sandbox._runtime_content_digest(descriptor, target=str(pipe), allowed_roots=(str(pipe),))
    finally:
        os.close(descriptor)


def test_inventory_retains_only_portable_prefix_and_exact_native_files(tmp_path, monkeypatch):
    prefix = tmp_path / "python"
    (prefix / "bin").mkdir(parents=True)
    executable = prefix / "bin/python3"
    executable.write_bytes(b"fixture-interpreter")
    library = tmp_path / "native/libexample.so"
    library.parent.mkdir()
    library.write_bytes(b"fixture-library")
    alias = tmp_path / "loader/libexample.so"
    alias.parent.mkdir()
    alias.symlink_to(library)
    (library.parent / "unrelated-secret").write_text("must not be retained", encoding="utf-8")
    monkeypatch.setattr(sandbox.sys, "prefix", str(prefix))
    monkeypatch.setattr(sandbox.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sandbox.sys, "executable", str(executable))
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_runtime_dependencies",
        staticmethod(lambda **_kwargs: ((str(alias), str(library)),)), raising=False)
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_open_runtime_descriptor",
        staticmethod(lambda target, *, directory=True: os.open(target, os.O_RDONLY | os.O_NOFOLLOW
            | (os.O_DIRECTORY if directory else os.O_NONBLOCK))))
    controller = bare_controller()
    try:
        controller._open_runtime_roots()
        assert {item[0] for item in controller._runtime} == {str(prefix), str(library)}
        assert controller._runtime_aliases == ((str(alias), str(library)),)
        assert all(len(item[3]) == 64 for item in controller._runtime)
    finally:
        controller._close_owned_observation_fds()


@pytest.mark.parametrize("prefix", ["/usr", "/usr/local", "/"])
def test_inventory_refuses_broad_system_runtime_before_open(prefix, monkeypatch):
    monkeypatch.setattr(sandbox.sys, "prefix", prefix)
    monkeypatch.setattr(sandbox.sys, "base_prefix", prefix)
    monkeypatch.setattr(sandbox.sys, "executable", prefix.rstrip("/") + "/bin/python3")
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_open_runtime_descriptor",
        staticmethod(lambda *_args, **_kwargs: pytest.fail("broad runtime must not be opened")))
    with pytest.raises(sandbox.SandboxControllerError, match="sandbox_portable_runtime_required"):
        bare_controller()._open_runtime_roots()


def test_closed_runtime_rechecks_alias_provenance_before_releasing_files(tmp_path):
    library = tmp_path / "libexample.so"
    library.write_bytes(b"runtime")
    descriptor = os.open(library, os.O_RDONLY | os.O_NOFOLLOW)
    controller = bare_controller()
    identity = sandbox._fd_identity(descriptor)
    content = sandbox._runtime_content_digest(descriptor, target=str(library), allowed_roots=(str(library),))
    controller._runtime = [(str(library), descriptor, identity, content)]
    controller._runtime_digest = sandbox._digest({
        "mounts": [[str(library), list(identity), content]], "aliases": [],
    })
    controller._runtime_aliases = (("/lib/libexample.so", str(library)),)
    try:
        with pytest.raises(sandbox.SandboxControllerError, match="sandbox_runtime_changed"):
            controller._confirm_kernel_closed()
        assert sandbox._fd_identity(descriptor) == identity
        assert controller._closure_facts is None
    finally:
        controller._close_owned_observation_fds()


@pytest.mark.parametrize("kind", ["regular", "other-device"])
def test_keeper_refuses_non_null_device_authority(runtime_config, tmp_path, monkeypatch, kind):
    config, control_fd, retain = runtime_config
    if kind == "regular":
        config["null_fd"] = retain(tmp_path / "libexample.so")
    else:
        monkeypatch.setattr(helper.os, "makedev", lambda major, minor: os.fstat(config["null_fd"]).st_rdev + 1)
    with pytest.raises(helper.KeeperExecError, match="null_device_invalid"):
        helper._validate_config(config, control_fd)
