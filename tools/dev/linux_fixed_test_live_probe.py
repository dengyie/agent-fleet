#!/usr/bin/env python3
"""Prepare and optionally run the real Linux fixed-test qualification probe.

This command is intentionally a thin operator-facing wrapper around
``tests/test_workflow_dag_fixed_test_linux.py``.  It never creates a cgroup,
installs a runtime, downloads software, or infers qualification from a local
fixture.  A delegated cgroup directory FD must be supplied by the administrator
or service supervisor; the wrapper only validates and passes that FD to pytest.

Typical use on a dedicated Linux node::

    python3 tools/dev/linux_fixed_test_live_probe.py check \
      --delegated-cgroup-fd 3 --evidence-dir /var/lib/agent-fleet/evidence
    python3 tools/dev/linux_fixed_test_live_probe.py run \
      --delegated-cgroup-fd 3 --evidence-dir /var/lib/agent-fleet/evidence

The ``run`` command executes only the existing opt-in Linux probe module.  Its
reports remain in the owner-only evidence directory and do not grant execution,
settlement, or release authority.  Exit code zero means the selected probe
process returned zero; it is not a production qualification decision.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

REPO_ROOT = Path(__file__).resolve().parents[2]
# When invoked as ``python tools/dev/linux_fixed_test_live_probe.py`` Python
# places only ``tools/dev`` on sys.path.  Resolve the repository import root
# before importing the existing cgroup helper; the wrapper must be runnable in
# the documented standalone form even when PYTHONPATH is empty.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fleet_core.process import local_process
from fleet_core.process.linux_cgroup_controller import (
    _is_cgroup2 as _controller_is_cgroup2,
)

LIVE_TEST = REPO_ROOT / "tests/test_workflow_dag_fixed_test_linux.py"
LAUNCHER = REPO_ROOT / "fleet_core/workflow/linux_launcher.py"
REQUIRED_CGROUP_CONTROLLERS = frozenset({"cpu", "memory", "pids"})
MAX_JSON_BYTES = 64 * 1024
FIXED_PROBE_SELECTORS = frozenset({
    "test_live_fixed_recipe_namespace_network_source_and_scratch_boundary",
    "test_live_failing_pytest_retains_failure_evidence",
    "test_live_cgroup_stop_owns_detached_descendant",
    "test_live_fixed_recipe_stop_proves_empty_original_domain",
})


class LiveProbeConfigurationError(ValueError):
    """A bounded operator-input or host-capability error."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _absolute_executable(value: str | None, *, name: str) -> Path:
    if value:
        candidate = Path(value)
    else:
        resolved = shutil.which(name)
        candidate = Path(resolved) if resolved else Path("")
    if not candidate.is_absolute():
        raise LiveProbeConfigurationError(f"{name}_absolute_required")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise LiveProbeConfigurationError(f"{name}_unavailable") from exc
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise LiveProbeConfigurationError(f"{name}_not_executable")
    return resolved


def _fd(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or str(int(value)) != value:
        raise LiveProbeConfigurationError("delegated_cgroup_fd_invalid")
    descriptor = int(value)
    if descriptor < 0 or descriptor > 1 << 20:
        raise LiveProbeConfigurationError("delegated_cgroup_fd_invalid")
    try:
        info = os.fstat(descriptor)
    except OSError as exc:
        raise LiveProbeConfigurationError("delegated_cgroup_fd_unavailable") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise LiveProbeConfigurationError("delegated_cgroup_fd_not_directory")
    return descriptor


def _is_cgroup2(descriptor: int) -> bool:
    """Use the kernel filesystem type, never a path or fixture convention."""
    try:
        return bool(_controller_is_cgroup2(descriptor))
    except Exception as exc:
        raise LiveProbeConfigurationError("delegated_cgroup_fs_unavailable") from exc


def _require_cgroup2(descriptor: int) -> None:
    if not _is_cgroup2(descriptor):
        raise LiveProbeConfigurationError("delegated_cgroup_not_cgroup2")


def _require_delegated_controllers(controllers: set[str] | frozenset[str],
                                   enabled: set[str] | frozenset[str]) -> None:
    missing = sorted(REQUIRED_CGROUP_CONTROLLERS - (set(controllers) & set(enabled)))
    if missing:
        raise LiveProbeConfigurationError("delegated_cgroup_controller_missing", ",".join(missing))


def _require_writable_control(descriptor: int, name: str) -> None:
    try:
        control = os.open(name, os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                          dir_fd=descriptor)
    except OSError as exc:
        raise LiveProbeConfigurationError(f"delegated_cgroup_{name.replace('.', '_')}_unwritable") from exc
    try:
        if not stat.S_ISREG(os.fstat(control).st_mode):
            raise LiveProbeConfigurationError(f"delegated_cgroup_{name.replace('.', '_')}_invalid")
    finally:
        os.close(control)


def _read_fd_file(descriptor: int, name: str, *, limit: int = 16 * 1024) -> str:
    try:
        child = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=descriptor)
    except OSError as exc:
        raise LiveProbeConfigurationError(f"delegated_cgroup_{name.replace('.', '_')}_unavailable") from exc
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(child, min(4096, limit + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > limit:
                raise LiveProbeConfigurationError("delegated_cgroup_control_too_large")
    except OSError as exc:
        raise LiveProbeConfigurationError("delegated_cgroup_control_unreadable") from exc
    finally:
        os.close(child)
    try:
        return b"".join(chunks).decode("ascii")
    except UnicodeDecodeError as exc:
        raise LiveProbeConfigurationError("delegated_cgroup_control_invalid") from exc


def _require_empty_events(value: str) -> None:
    populated = [line for line in value.splitlines() if line.startswith("populated ")]
    if populated != ["populated 0"]:
        raise LiveProbeConfigurationError("delegated_cgroup_events_invalid")


def _libseccomp() -> str:
    library = ctypes.util.find_library("seccomp")
    if not library:
        raise LiveProbeConfigurationError("libseccomp_unavailable")
    try:
        ctypes.CDLL(library)
    except OSError as exc:
        raise LiveProbeConfigurationError("libseccomp_unloadable") from exc
    return library


def _evidence_dir(value: str | None) -> tuple[Path, bool]:
    created = False
    if value is None:
        path = Path(tempfile.mkdtemp(prefix="fleet-linux-qualification-"))
        created = True
    else:
        path = Path(value)
        if not path.is_absolute() or path.is_symlink():
            raise LiveProbeConfigurationError("evidence_directory_invalid")
        if path.exists() and not path.is_dir():
            raise LiveProbeConfigurationError("evidence_directory_not_directory")
        if not path.exists():
            path.mkdir(mode=0o700, parents=True)
            created = True
    try:
        info = path.stat()
    except OSError as exc:
        raise LiveProbeConfigurationError("evidence_directory_unavailable") from exc
    if info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise LiveProbeConfigurationError("evidence_directory_owner_only_required")
    return path, created


def _report_path(value: str, evidence: Path) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        raise LiveProbeConfigurationError("report_path_absolute_required")
    if candidate.exists() and candidate.is_symlink():
        raise LiveProbeConfigurationError("report_path_symlink")
    try:
        evidence_root = evidence.resolve(strict=True)
        parent = candidate.parent
        if not parent.exists() or parent.is_symlink():
            raise LiveProbeConfigurationError("report_path_parent_invalid")
        resolved_parent = parent.resolve(strict=True)
    except OSError as exc:
        raise LiveProbeConfigurationError("report_path_parent_invalid") from exc
    if resolved_parent != evidence_root:
        raise LiveProbeConfigurationError("report_path_outside_evidence")
    if candidate.exists() and not candidate.is_file():
        raise LiveProbeConfigurationError("report_path_not_regular")
    return candidate


def _validate_selectors(values: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    selectors = tuple(values or ())
    for selector in selectors:
        if selector not in FIXED_PROBE_SELECTORS:
            raise LiveProbeConfigurationError("probe_selector_invalid", selector)
    return selectors


def _pytest_environment() -> dict[str, str]:
    environment = os.environ.copy()
    # The outer host must not select plugins, inject options, or alter the
    # fixed probe through pytest's environment hooks. The launcher applies the
    # same boundary inside the namespace.
    for key in tuple(environment):
        if key.startswith("PYTEST_") or key in {
            "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONWARNINGS",
        }:
            environment.pop(key, None)
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return environment


def inspect_host(*, delegated_fd: int, bwrap: str | None, evidence: str | None,
                 python: str | None = None) -> dict[str, Any]:
    """Validate prerequisites without mutating the cgroup or running code."""
    if sys.platform != "linux":
        raise LiveProbeConfigurationError("linux_required")
    descriptor = _fd(str(delegated_fd))
    _require_cgroup2(descriptor)
    cgroup_type = _read_fd_file(descriptor, "cgroup.type").strip()
    if cgroup_type != "domain":
        raise LiveProbeConfigurationError("delegated_cgroup_parent_not_domain")
    controllers = frozenset(_read_fd_file(descriptor, "cgroup.controllers").split())
    enabled = frozenset(_read_fd_file(descriptor, "cgroup.subtree_control").split())
    _require_delegated_controllers(controllers, enabled)
    _require_empty_events(_read_fd_file(descriptor, "cgroup.events"))
    if _read_fd_file(descriptor, "cgroup.procs").strip():
        raise LiveProbeConfigurationError("delegated_cgroup_parent_has_processes")
    _require_writable_control(descriptor, "cgroup.kill")
    bwrap_path = _absolute_executable(bwrap, name="bwrap")
    evidence_path, created = _evidence_dir(evidence)
    seccomp = _libseccomp()
    python_path = _absolute_executable(python, name="python") if python else Path(sys.executable).resolve(strict=True)
    if not python_path.is_file() or not os.access(python_path, os.X_OK):
        raise LiveProbeConfigurationError("python_runtime_invalid")
    try:
        pytest_check = local_process.run(
            (str(python_path), "-m", "pytest", "--version"),
            cwd=REPO_ROOT, check=False, capture_output=True, text=True,
            env=_pytest_environment(),
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LiveProbeConfigurationError("pytest_probe_failed") from exc
    if pytest_check.returncode != 0:
        raise LiveProbeConfigurationError("pytest_runtime_unavailable", pytest_check.stderr.strip()[-256:])
    return {
        "schema_version": 1,
        "host": {"platform": sys.platform, "kernel": os.uname().release,
                 "machine": os.uname().machine, "uid": os.getuid()},
        "delegated_cgroup": {"fd": descriptor, "type": cgroup_type,
                             "controllers": sorted(controllers), "subtree_control": sorted(enabled)},
        "runtime": {"python": str(python_path), "python_sha256": _sha256(python_path),
                    "pytest": pytest_check.stdout.strip(), "libseccomp": seccomp},
        "bwrap": {"path": str(bwrap_path), "sha256": _sha256(bwrap_path)},
        "source": {"repo": str(REPO_ROOT), "live_test": str(LIVE_TEST),
                    "live_test_sha256": _sha256(LIVE_TEST),
                    "launcher": str(LAUNCHER), "launcher_sha256": _sha256(LAUNCHER),
                    "recipe": [str(python_path), "-m", "pytest", "-q", "--junitxml=.fleet-workflow-results.xml"]},
        "evidence": {"directory": str(evidence_path), "created_by_wrapper": created},
        "execution_authorized": False,
        "qualified": False,
    }


def _run(args: argparse.Namespace, report: dict[str, Any], delegated_fd: int, evidence: Path) -> int:
    selectors = _validate_selectors(args.select)
    run_evidence = Path(tempfile.mkdtemp(prefix="run-", dir=evidence))
    junit = run_evidence / "pytest-results.xml"
    environment = _pytest_environment()
    environment.update({
        "FLEET_LIVE_SANDBOX_TESTS": "1",
        "FLEET_DELEGATED_CGROUP_FD": str(delegated_fd),
        "FLEET_LINUX_QUALIFICATION_EVIDENCE": str(run_evidence),
        "FLEET_BWRAP": report["bwrap"]["path"],
    })
    command = [report["runtime"]["python"], "-m", "pytest", "-q", "--tb=short",
               f"--junitxml={junit}"]
    command.extend(f"{LIVE_TEST}::{selector}" for selector in selectors)
    if not selectors:
        command.append(str(LIVE_TEST))
    report["command"] = command
    report["run_evidence_directory"] = str(run_evidence)
    report["selection"] = list(selectors)
    report["probe_scope"] = "selected_subset" if selectors else "complete_fixed_probe_module"
    report["execution_authorized"] = False
    try:
        completed = local_process.run(command, cwd=REPO_ROOT, env=environment,
                                   pass_fds=(delegated_fd,), check=False,
                                   timeout=args.timeout)
    except subprocess.TimeoutExpired:
        report["returncode"] = None
        report["timeout_seconds"] = args.timeout
        return 124
    report["returncode"] = completed.returncode
    if completed.returncode == 0:
        try:
            _validate_probe_evidence(junit, report, selectors)
        except LiveProbeConfigurationError as exc:
            report["evidence_error"] = exc.code
            return 2
        report["probe_passed"] = True
    return completed.returncode


def _write_report(path: Path, report: dict[str, Any], *, parent_fd: int | None = None) -> None:
    payload = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    if len(payload) > MAX_JSON_BYTES:
        raise LiveProbeConfigurationError("probe_report_too_large")
    owned_parent = parent_fd is None
    try:
        if owned_parent:
            parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        parent_info = os.fstat(parent_fd)
        if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.getuid()
                or parent_info.st_mode & 0o077):
            raise LiveProbeConfigurationError("report_path_parent_invalid")
        descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
                             0o600, dir_fd=parent_fd)
    except OSError as exc:
        raise LiveProbeConfigurationError("report_path_not_regular") from exc
    finally:
        if owned_parent and parent_fd is not None:
            os.close(parent_fd)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise LiveProbeConfigurationError("report_path_not_regular")
        written = os.write(descriptor, payload)
        if written != len(payload):
            raise LiveProbeConfigurationError("report_write_failed")
    except OSError as exc:
        raise LiveProbeConfigurationError("report_write_failed") from exc
    finally:
        os.close(descriptor)


def _validate_probe_evidence(evidence: Path, report: dict[str, Any],
                             selectors: tuple[str, ...] = ()) -> None:
    """Read this invocation's outer JUnit, never historical inner results."""
    try:
        fd = os.open(evidence, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON_BYTES:
                raise ValueError("junit must be bounded regular file")
            payload = os.read(fd, MAX_JSON_BYTES + 1)
        finally:
            os.close(fd)
        if len(payload) > MAX_JSON_BYTES or b"<!" in payload:
            raise ValueError("junit structure invalid")
        root = ElementTree.fromstring(payload)
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        raise LiveProbeConfigurationError("probe_junit_invalid") from exc
    if any(root.findall(f".//{kind}") for kind in ("skipped", "error", "failure")):
        raise LiveProbeConfigurationError("probe_junit_not_passed")
    expected = []
    for name in selectors or sorted(FIXED_PROBE_SELECTORS):
        expected.extend([f"{name}[cancel]", f"{name}[timeout]"]
                        if name == "test_live_fixed_recipe_stop_proves_empty_original_domain" else [name])
    observed = [case.attrib.get("name") for case in root.findall(".//testcase")]
    if sorted(observed) != sorted(expected):
        raise LiveProbeConfigurationError("probe_junit_case_mismatch")
    report["junit"] = {"path": str(evidence), "sha256": hashlib.sha256(payload).hexdigest(),
                       "testcases": len(observed), "skipped": 0, "failures": 0, "errors": 0}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "run"):
        child = subparsers.add_parser(name, help=f"{name} Linux qualification prerequisites")
        child.add_argument("--delegated-cgroup-fd", required=True,
                           help="Inherited directory FD for an administrator-delegated cgroup parent")
        child.add_argument("--bwrap", help="Absolute bubblewrap path; otherwise resolve bwrap from PATH")
        child.add_argument("--python", help="Absolute portable Python runtime containing pytest; defaults to this interpreter")
        child.add_argument("--evidence-dir", help="Owner-only evidence directory (created if absent)")
        if name == "run":
            child.add_argument("--timeout", type=int, default=1800,
                               help="Maximum pytest runtime in seconds")
            child.add_argument("--select", action="append",
                               help="Optional pytest selector, repeatable")
            child.add_argument("--report", help="Write bounded wrapper report JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    report_parent_fd = None
    try:
        delegated_fd = _fd(args.delegated_cgroup_fd)
        report = inspect_host(delegated_fd=delegated_fd, bwrap=args.bwrap,
                              evidence=args.evidence_dir, python=args.python)
        evidence = Path(report["evidence"]["directory"])
        report_path = (_report_path(args.report, evidence)
                       if args.command == "run" and args.report else None)
        if report_path is not None:
            report_parent_fd = os.open(evidence, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
            retained = os.fstat(report_parent_fd)
            observed = report_path.parent.stat()
            if ((retained.st_dev, retained.st_ino) != (observed.st_dev, observed.st_ino)
                    or retained.st_uid != os.getuid() or retained.st_mode & 0o077):
                raise LiveProbeConfigurationError("report_path_parent_invalid")
        if args.command == "run":
            result = _run(args, report, delegated_fd, evidence)
        else:
            result = 0
        report.setdefault("probe_passed", False)
        report["qualification_decision"] = "external_review_required"
        if args.command == "run":
            report["pytest_returncode"] = report.get("returncode")
        if report_path is not None:
            _write_report(report_path, report, parent_fd=report_parent_fd)
        print(json.dumps(report, sort_keys=True, indent=2))
        return result
    except LiveProbeConfigurationError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "code": "live_probe_configuration_error", "detail": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2
    finally:
        if report_parent_fd is not None:
            os.close(report_parent_fd)


if __name__ == "__main__":
    raise SystemExit(main())
