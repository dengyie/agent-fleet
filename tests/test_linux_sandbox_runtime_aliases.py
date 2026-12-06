"""Usr-merge path semantics with local directories, not kernel qualification."""
from __future__ import annotations

import os

import pytest

from fleet_core.process import linux_sandbox_controller as sandbox
from fleet_core.process import linux_sandbox_keeper_exec as helper
from tests.test_linux_sandbox_controller import limits


def test_inventory_preserves_usrmerge_parent_relative_links(tmp_path, monkeypatch):
    prefix = tmp_path / "usr"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin/python3").write_bytes(b"fixture-interpreter")
    (prefix / "lib/bfd-plugins").mkdir(parents=True)
    (prefix / "libexec/gcc").mkdir(parents=True)
    (prefix / "libexec/gcc/plugin.so").write_bytes(b"fixture-library")
    (prefix / "lib/bfd-plugins/plugin.so").symlink_to("../../libexec/gcc/plugin.so")
    alias = tmp_path / "lib"
    alias.symlink_to("usr/lib", target_is_directory=True)
    # Preserve a real absolute library link via the external lexical alias.
    plugin_alias = alias / "bfd-plugins/plugin.so"
    (prefix / "bin/plugin").symlink_to(str(plugin_alias))
    monkeypatch.setattr(sandbox.sys, "prefix", str(prefix))
    monkeypatch.setattr(sandbox.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sandbox.sys, "executable", str(prefix / "bin/python3"))
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_runtime_dependencies",
        staticmethod(lambda **_kwargs: ((str(plugin_alias), str(prefix / "libexec/gcc/plugin.so")),)))
    # The test host may be macOS. Only the procfs descriptor confirmation is
    # substituted; real descriptor opening and tree hashing still run.
    monkeypatch.setattr(sandbox.LinuxSandboxController, "_open_runtime_descriptor",
        staticmethod(lambda target, *, directory=True: os.open(target,
            os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else os.O_NONBLOCK))))
    controller = sandbox.LinuxSandboxController(sandbox.FixedTestControllerProfile(limits()))
    try:
        controller._open_runtime_roots()
        assert [item[0] for item in controller._runtime] == [str(prefix)]
        assert controller._runtime_aliases == ((str(plugin_alias), str(prefix / "libexec/gcc/plugin.so")),)
        assert len(controller._runtime_digest) == 64
    finally:
        for _target, descriptor, _identity, _digest in controller._runtime:
            os.close(descriptor)


def test_private_aliases_keep_parent_relative_library_resolution(tmp_path):
    (tmp_path / "usr/lib/bfd-plugins").mkdir(parents=True)
    (tmp_path / "usr/libexec/gcc").mkdir(parents=True)
    expected = tmp_path / "usr/libexec/gcc/plugin.so"
    expected.write_bytes(b"fixture-library")
    (tmp_path / "usr/lib/bfd-plugins/plugin.so").symlink_to("../../libexec/gcc/plugin.so")
    helper._setup_runtime_aliases(str(tmp_path), [{"path": "/lib", "target": "/usr/lib"}])
    assert (tmp_path / "lib").is_symlink()
    # The target is interpreted after pivot_root, where /usr/lib is the
    # canonical bind mount. On the host this absolute target would resolve to
    # the host's /usr, so assert the retained private-root spelling directly.
    assert os.readlink(tmp_path / "lib") == "/usr/lib"
    assert (tmp_path / "usr/lib/bfd-plugins/plugin.so").resolve() == expected


@pytest.mark.parametrize("aliases", [
    [{"path": "/lib", "target": "/etc"}],
    [{"path": "/fleet", "target": "/usr/lib"}],
    [{"path": "/fleet/source", "target": "/usr/lib"}],
    [{"path": "/.old-root", "target": "/usr/lib"}],
    [{"path": "/usr/lib", "target": "/usr/lib"}],
    [{"path": "/lib", "target": "/usr/lib"}, {"path": "/lib/inner", "target": "/usr/lib"}],
    [{"path": "/lib", "target": "/lib64"}, {"path": "/lib64", "target": "/lib"}],
    [{"path": "/lib/../escape", "target": "/usr/lib"}],
    [{"path": "/lib", "target": "/usr/../etc"}],
    [{"path": "/lib", "target": "/usr/lib", "extra": True}],
    [{"path": f"/lib{number}", "target": "/usr/lib"} for number in range(129)],
])
def test_keeper_rejects_alias_escape_overlap_cycles_and_unbounded_config(aliases):
    with pytest.raises(helper.KeeperExecError):
        helper._validate_runtime_aliases(aliases, ["/usr"])


def test_keeper_accepts_only_aliases_to_retained_canonical_mounts():
    helper._validate_runtime_aliases([
        {"path": "/lib", "target": "/usr/lib"},
        {"path": "/lib64", "target": "/usr/lib64"},
    ], ["/usr"])
