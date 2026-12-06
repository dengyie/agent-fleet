"""Unit coverage for the operator wrapper; no Linux sandbox is started."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dev import linux_fixed_test_live_probe as probe


def _directory_fd(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)


def test_wrapper_is_fail_closed_on_non_linux(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.sys, "platform", "darwin")
    fd = _directory_fd(tmp_path)
    try:
        with pytest.raises(probe.LiveProbeConfigurationError, match="linux_required"):
            probe.inspect_host(delegated_fd=fd, bwrap="/missing/bwrap", evidence=str(tmp_path))
    finally:
        os.close(fd)


def test_evidence_directory_is_owner_only(tmp_path):
    path, created = probe._evidence_dir(str(tmp_path / "evidence"))
    assert created is True
    assert path.is_dir()
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    path.chmod(0o755)
    with pytest.raises(probe.LiveProbeConfigurationError, match="owner_only"):
        probe._evidence_dir(str(path))


def test_cgroup_fd_requires_directory(tmp_path):
    path = tmp_path / "not-directory"
    path.write_text("x", encoding="utf-8")
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        with pytest.raises(probe.LiveProbeConfigurationError, match="not_directory"):
            probe._fd(str(fd))
    finally:
        os.close(fd)


def test_report_preserves_external_decision_boundary(tmp_path):
    report = {"qualified": False, "execution_authorized": False,
              "qualification_decision": "external_review_required"}
    path = tmp_path / "report.json"
    probe._write_report(path, report)
    assert path.read_bytes() == b'{"execution_authorized":false,"qualification_decision":"external_review_required","qualified":false}'


def test_selectors_are_limited_to_fixed_probe_cases():
    assert probe._validate_selectors([
        "test_live_fixed_recipe_namespace_network_source_and_scratch_boundary",
        "test_live_fixed_recipe_stop_proves_empty_original_domain",
    ]) == (
        "test_live_fixed_recipe_namespace_network_source_and_scratch_boundary",
        "test_live_fixed_recipe_stop_proves_empty_original_domain",
    )
    for value in ("--maxfail=1", "-k", "tests/test_other.py", "unknown_test"):
        with pytest.raises(probe.LiveProbeConfigurationError, match="probe_selector_invalid"):
            probe._validate_selectors([value])


def test_run_does_not_inherit_pytest_options_or_plugins(monkeypatch, tmp_path):
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        Path(command[5].split("=", 1)[1]).write_text(
            '<testsuites><testsuite><testcase name="test_live_failing_pytest_retains_failure_evidence"/></testsuite></testsuites>',
            encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(probe.local_process, "run", fake_run)
    monkeypatch.setenv("PYTEST_ADDOPTS", "--maxfail=1")
    monkeypatch.setenv("PYTEST_PLUGINS", "host_plugin")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "host::test")
    monkeypatch.setenv("PYTHONPATH", "/tmp/host-injection")
    monkeypatch.setenv("PYTHONWARNINGS", "error")
    report = {"runtime": {"python": "/opt/python/bin/python"}, "bwrap": {"path": "/opt/bin/bwrap"}}
    args = SimpleNamespace(
        select=["test_live_failing_pytest_retains_failure_evidence"],
        timeout=30,
    )
    assert probe._run(args, report, 0, tmp_path) == 0
    assert captured["env"]["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert not any(key.startswith("PYTEST_") and key != "PYTEST_DISABLE_PLUGIN_AUTOLOAD"
                   for key in captured["env"])
    assert "PYTHONPATH" not in captured["env"]
    assert "PYTHONWARNINGS" not in captured["env"]
    assert captured["command"][:5] == ["/opt/python/bin/python", "-m", "pytest", "-q", "--tb=short"]
    assert captured["command"][5].startswith("--junitxml=")
    assert captured["command"][6] == f"{probe.LIVE_TEST}::test_live_failing_pytest_retains_failure_evidence"


def test_report_must_stay_inside_owner_only_evidence_directory(tmp_path):
    evidence = tmp_path / "evidence"
    evidence.mkdir(mode=0o700)
    with pytest.raises(probe.LiveProbeConfigurationError, match="report_path_outside_evidence"):
        probe._report_path(str(tmp_path / "outside.json"), evidence)
    link = evidence / "link.json"
    target = tmp_path / "target.json"
    target.write_text("old", encoding="utf-8")
    link.symlink_to(target)
    with pytest.raises(probe.LiveProbeConfigurationError, match="report_path_symlink"):
        probe._report_path(str(link), evidence)
    with pytest.raises(probe.LiveProbeConfigurationError, match="report_path_parent_invalid"):
        probe._report_path(str(evidence / "nested" / "report.json"), evidence)


def test_report_writer_uses_owner_only_nofollow_file(tmp_path):
    report_path = tmp_path / "report.json"
    probe._write_report(report_path, {"qualified": False})
    assert stat.S_IMODE(report_path.stat().st_mode) == 0o600
    assert report_path.read_bytes() == b'{"qualified":false}'
    with pytest.raises(probe.LiveProbeConfigurationError):
        probe._write_report(report_path, {"qualified": True})


def test_controller_check_requires_cgroup2_and_intersection(monkeypatch):
    monkeypatch.setattr(probe, "_is_cgroup2", lambda _fd: False)
    with pytest.raises(probe.LiveProbeConfigurationError, match="delegated_cgroup_not_cgroup2"):
        probe._require_cgroup2(42)
    with pytest.raises(probe.LiveProbeConfigurationError, match="delegated_cgroup_controller_missing"):
        probe._require_delegated_controllers({"cpu", "memory", "pids"}, set())


def test_missing_runtime_dependencies_fail_closed(monkeypatch, tmp_path):
    with pytest.raises(probe.LiveProbeConfigurationError, match="bwrap_unavailable"):
        probe._absolute_executable(str(tmp_path / "missing-bwrap"), name="bwrap")
    monkeypatch.setattr(probe.ctypes.util, "find_library", lambda _name: None)
    with pytest.raises(probe.LiveProbeConfigurationError, match="libseccomp_unavailable"):
        probe._libseccomp()


def test_standalone_wrapper_imports_repo_without_pythonpath():
    command = [sys.executable, str(probe.REPO_ROOT / "tools/dev/linux_fixed_test_live_probe.py"), "--help"]
    result = subprocess.run(command, cwd=probe.REPO_ROOT, env={"PATH": os.environ["PATH"]},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert "Prepare and optionally run" in result.stdout
    assert "ModuleNotFoundError" not in result.stderr


@pytest.mark.parametrize("payload", ["", "frozen 0\n", "populated 2\n", "populated 0\npopulated 0\n"])
def test_cgroup_empty_observation_requires_exact_populated_zero(payload):
    with pytest.raises(probe.LiveProbeConfigurationError, match="events_invalid"):
        probe._require_empty_events(payload)


def test_report_cannot_truncate_existing_hardlink(tmp_path):
    original = tmp_path / "original.json"
    original.write_bytes(b"retained evidence")
    original.chmod(0o600)
    alias = tmp_path / "report.json"
    os.link(original, alias)
    with pytest.raises(probe.LiveProbeConfigurationError):
        probe._write_report(alias, {"qualified": False})
    assert original.read_bytes() == b"retained evidence"


@pytest.mark.parametrize("status", ["skipped", "error", "failure"])
def test_outer_junit_rejects_skipped_or_failed_probes(tmp_path, status):
    junit = tmp_path / "probe.xml"
    name = "test_live_failing_pytest_retains_failure_evidence"
    junit.write_text(f'<testsuites><testsuite><testcase name="{name}"><{status}/></testcase></testsuite></testsuites>')
    with pytest.raises(probe.LiveProbeConfigurationError):
        probe._validate_probe_evidence(junit, {}, (name,))


def test_report_writes_only_through_retained_parent_after_path_swap(tmp_path):
    original = tmp_path / "evidence"
    original.mkdir(mode=0o700)
    report = original / "report.json"
    fd = _directory_fd(original)
    retained = tmp_path / "retained"
    original.rename(retained)
    original.mkdir(mode=0o700)
    try:
        probe._write_report(report, {"qualified": False}, parent_fd=fd)
    finally:
        os.close(fd)
    assert not report.exists()
    assert (retained / "report.json").read_bytes() == b'{"qualified":false}'
