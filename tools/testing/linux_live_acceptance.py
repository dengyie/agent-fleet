"""Run and verify the ten mandatory Linux live acceptance cases.

The driver is deliberately small and fail-closed.  It expects to be launched
inside a systemd service with ``Delegate=yes``.  It creates one child cgroup,
enables the required controllers, passes an inherited directory FD for an empty
``probes`` child to pytest, and rejects a report unless the exact ten cases pass
with zero skips, failures, and errors.  It never installs packages or changes a
production service.  The ``verify`` command is an offline package/release gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from fleet_core.process.linux_runtime_inventory import (
    RuntimeDependencyError,
    discover_runtime_dependencies,
)

MAX_BYTES = 256 * 1024
REQUIRED_CONTROLLERS = ("cpu", "memory", "pids")
EXPECTED_CASES = frozenset({
    "test_live_linux_cgroup_controller_requires_external_delegated_parent",
    "test_live_fixed_recipe_namespace_network_source_and_scratch_boundary",
    "test_live_failing_pytest_retains_failure_evidence",
    "test_live_cgroup_stop_owns_detached_descendant",
    "test_live_fixed_recipe_stop_proves_empty_original_domain[cancel]",
    "test_live_fixed_recipe_stop_proves_empty_original_domain[timeout]",
    "test_live_retained_fixed_recipe_boundary",
    "test_live_retained_failed_recipe_evidence",
    "test_live_retained_stopped_execution[cancel]",
    "test_live_retained_stopped_execution[timeout]",
})
SELECTORS = (
    "tests/test_linux_cgroup_controller.py::test_live_linux_cgroup_controller_requires_external_delegated_parent",
    "tests/test_workflow_dag_fixed_test_linux.py::test_live_fixed_recipe_namespace_network_source_and_scratch_boundary",
    "tests/test_workflow_dag_fixed_test_linux.py::test_live_failing_pytest_retains_failure_evidence",
    "tests/test_workflow_dag_fixed_test_linux.py::test_live_cgroup_stop_owns_detached_descendant",
    "tests/test_workflow_dag_fixed_test_linux.py::test_live_fixed_recipe_stop_proves_empty_original_domain",
    "tests/test_linux_sandbox_controller_live.py::test_live_retained_fixed_recipe_boundary",
    "tests/test_linux_sandbox_controller_live.py::test_live_retained_failed_recipe_evidence",
    "tests/test_linux_sandbox_controller_live.py::test_live_retained_stopped_execution",
)
_HEX = re.compile(r"^[0-9a-f]{64}$")


class AcceptanceError(ValueError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json(path: Path) -> dict:
    try:
        data = path.read_bytes()
        if len(data) > MAX_BYTES:
            raise ValueError
        value = json.loads(data.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise AcceptanceError("evidence_json_invalid") from exc
    if not isinstance(value, dict):
        raise AcceptanceError("evidence_json_invalid")
    return value


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise AcceptanceError("cgroup_control_unreadable") from exc


def _own_cgroup(*, marker: str | None = None) -> Path:
    try:
        rows = [line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                if line.startswith("0::")]
    except OSError as exc:
        raise AcceptanceError("cgroup_membership_unavailable") from exc
    if len(rows) != 1 or not rows[0].startswith("/"):
        raise AcceptanceError("cgroup_membership_invalid")
    relative = rows[0].lstrip("/")
    if marker and marker not in relative:
        raise AcceptanceError("cgroup_unit_marker_mismatch")
    path = Path("/sys/fs/cgroup") / relative
    try:
        info = path.stat()
    except OSError as exc:
        raise AcceptanceError("cgroup_unit_unavailable") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise AcceptanceError("cgroup_unit_not_directory")
    return path


def _write_control(path: Path, value: str) -> None:
    try:
        path.write_text(value, encoding="ascii")
    except OSError as exc:
        raise AcceptanceError("cgroup_controller_delegation_failed") from exc


def _verify_parent(path: Path, *, require_empty: bool = True,
                   allowed_pids: frozenset[str] = frozenset()) -> None:
    controllers = set(_read(path / "cgroup.controllers").split())
    enabled = set(_read(path / "cgroup.subtree_control").split())
    missing = sorted(set(REQUIRED_CONTROLLERS) - controllers.intersection(enabled))
    if missing:
        raise AcceptanceError("cgroup_controller_missing:" + ",".join(missing))
    events = dict(line.split() for line in _read(path / "cgroup.events").splitlines() if line.split())
    processes = frozenset(item for item in _read(path / "cgroup.procs").split() if item)
    if require_empty and events.get("populated") != "0":
        raise AcceptanceError("cgroup_unit_not_empty")
    if not require_empty and not processes.issubset(allowed_pids):
        raise AcceptanceError("cgroup_unit_has_foreign_process")
    if require_empty and processes:
        raise AcceptanceError("cgroup_unit_has_processes")


def _validate_junit(path: Path) -> dict:
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_BYTES:
            raise ValueError
        root = ET.fromstring(raw)
    except (OSError, ValueError, ET.ParseError) as exc:
        raise AcceptanceError("junit_invalid") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise AcceptanceError("junit_invalid")
    cases = list(root.iter("testcase"))
    names = [case.attrib.get("name") for case in cases]
    if len(cases) != len(EXPECTED_CASES) or set(names) != EXPECTED_CASES:
        raise AcceptanceError("junit_case_set_mismatch")
    if list(root.iter("failure")) or list(root.iter("error")) or list(root.iter("skipped")):
        raise AcceptanceError("junit_nonpassing_case")
    suites = list(root.iter("testsuite"))
    for suite in suites:
        for attr in ("failures", "errors", "skipped"):
            try:
                if int(suite.attrib.get(attr, "0")) != 0:
                    raise AcceptanceError("junit_nonzero_summary")
            except ValueError as exc:
                raise AcceptanceError("junit_summary_invalid") from exc
        if "tests" in suite.attrib and int(suite.attrib["tests"]) < len(list(suite.iter("testcase"))):
            raise AcceptanceError("junit_summary_invalid")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "tests": len(cases),
            "skipped": 0, "failures": 0, "errors": 0}


def _validate_report(report: Path, *, expected_revision: str | None = None) -> dict:
    value = _json(report)
    if value.get("schema_version") != 1 or value.get("qualified") is not False:
        raise AcceptanceError("acceptance_report_invalid")
    if expected_revision is not None and value.get("revision") != expected_revision:
        raise AcceptanceError("acceptance_revision_mismatch")
    junit = Path(value.get("junit", ""))
    if not junit.is_absolute():
        junit = report.parent / junit
    checked = _validate_junit(junit)
    if value.get("junit_sha256") != checked["sha256"]:
        raise AcceptanceError("acceptance_junit_digest_mismatch")
    if value.get("case_count") != len(EXPECTED_CASES):
        raise AcceptanceError("acceptance_case_count_mismatch")
    return value


def run(args: argparse.Namespace) -> int:
    if sys.platform != "linux":
        raise AcceptanceError("linux_required")
    python = Path(args.python or sys.executable).resolve(strict=True)
    if python != Path(sys.executable).resolve():
        raise AcceptanceError("python_runtime_mismatch")
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        raise AcceptanceError("revision_invalid")
    try:
        runtime_inventory = discover_runtime_dependencies(executable=str(python), prefix=sys.prefix)
    except (RuntimeDependencyError, OSError, ValueError) as exc:
        raise AcceptanceError("python_runtime_inventory_invalid") from exc
    bwrap = Path(args.bwrap).resolve(strict=True) if args.bwrap else None
    if bwrap is None or not bwrap.is_file() or not os.access(bwrap, os.X_OK):
        raise AcceptanceError("bubblewrap_required")
    unit = _own_cgroup(marker=args.unit_marker)
    # The service root is empty before this process creates its private child.
    _verify_parent(unit, require_empty=False, allowed_pids=frozenset({str(os.getpid())}))
    driver = unit / "driver"
    probes = unit / "probes"
    try:
        driver.mkdir(mode=0o755)
        _write_control(unit / "cgroup.subtree_control", "+" + " +".join(REQUIRED_CONTROLLERS))
        (probes).mkdir(mode=0o755)
        _write_control(probes / "cgroup.subtree_control", "+" + " +".join(REQUIRED_CONTROLLERS))
        # Move the driver out of the service root before handing that root's
        # empty child to pytest; no external process may share the parent.
        (driver / "cgroup.procs").write_text(str(os.getpid()), encoding="ascii")
        # The driver remains alive in its sibling child cgroup, so the unit's
        # aggregate ``populated`` bit is expected to stay set.  Its direct
        # process list must nevertheless be empty before the probe starts.
        _verify_parent(unit, require_empty=False)
        fd = os.open(probes, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as exc:
        raise AcceptanceError("cgroup_child_setup_failed") from exc
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    if evidence.stat().st_uid != os.getuid() or evidence.stat().st_mode & 0o077:
        raise AcceptanceError("evidence_directory_not_private")
    junit = evidence / "pytest-results.xml"
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith("PYTEST_") or key in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}:
            env.pop(key, None)
    env.update({"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "FLEET_LIVE_CGROUP_TESTS": "1",
                "FLEET_LIVE_SANDBOX_TESTS": "1", "FLEET_DELEGATED_CGROUP_FD": str(fd),
                "FLEET_LINUX_QUALIFICATION_EVIDENCE": str(evidence), "FLEET_BWRAP": str(bwrap)})
    command = [str(python), "-m", "pytest", "-q", "--tb=short", *SELECTORS,
               "--junitxml=" + str(junit)]
    started = time.monotonic()
    try:
        completed = subprocess.run(command, cwd=ROOT, env=env, pass_fds=(fd,), timeout=args.timeout)
    finally:
        os.close(fd)
    checked = _validate_junit(junit) if completed.returncode == 0 else None
    # Both the unit's original service root and the dedicated probe subtree
    # must close after pytest returns. This catches detached descendants.
    _verify_parent(probes)
    events = dict(line.split() for line in _read(probes / "cgroup.events").splitlines() if line.split())
    if events.get("populated") != "0" or _read(probes / "cgroup.procs").strip():
        raise AcceptanceError("probe_cgroup_not_empty")
    report = {"schema_version": 1, "qualified": False, "execution_authorized": False,
              "revision": args.revision, "unit_cgroup": str(unit), "probe_cgroup": str(probes),
              "python": str(python), "python_prefix": sys.prefix, "python_base_prefix": sys.base_prefix,
              "python_sha256": _sha256(python), "bwrap": str(bwrap), "bwrap_sha256": _sha256(bwrap),
              "runtime_inventory_entries": len(runtime_inventory),
              "command": command, "elapsed_seconds": round(time.monotonic() - started, 3),
              "returncode": completed.returncode, "case_count": checked["tests"] if checked else 0,
              "junit": str(junit), "junit_sha256": checked["sha256"] if checked else None,
              "skipped": 0 if checked else None, "failure": None if completed.returncode == 0 else "pytest_failed"}
    report_path = evidence / "linux-live-acceptance.json"
    report_path.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return completed.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    runp = sub.add_parser("run")
    runp.add_argument("--evidence", required=True)
    runp.add_argument("--python")
    runp.add_argument("--bwrap", required=True)
    runp.add_argument("--revision", required=True)
    runp.add_argument("--unit-marker", required=True)
    runp.add_argument("--timeout", type=int, default=1800)
    verp = sub.add_parser("verify")
    verp.add_argument("--evidence", required=True)
    verp.add_argument("--revision", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return run(args)
        _validate_report(Path(args.evidence) / "linux-live-acceptance.json", expected_revision=args.revision)
        return 0
    except AcceptanceError as exc:
        print(f"linux-live-acceptance: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
