"""Opt-in real Linux probes; neither a fixture controller nor a release grant.

Run on a dedicated administrator-delegated cgroup with bubblewrap/libseccomp
already installed. No Linux/controller checks are patched. The generated source
is synthetic and fixed by this module, and reports remain in a private evidence
directory. These probes do not exercise the original Hub/Node receipt chain or
qualify source extraction/disk isolation; their output cannot open a gate.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fleet_core.process.linux_cgroup_controller import (
    CgroupControllerError,
    LinuxCgroupController,
    LinuxCgroupLimits,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("FLEET_LIVE_SANDBOX_TESTS") != "1",
    reason="requires explicitly authorized Linux Node and delegated cgroup; macOS is not Linux evidence",
)

_LIMITS = LinuxCgroupLimits(512 * 1024 * 1024, 64, 100_000, 100_000)
_MAX_RESULT = 64 * 1024
_LAUNCHER = Path(__file__).resolve().parents[1] / "fleet_core/workflow/linux_launcher.py"
_RECIPE = (sys.executable, "-m", "pytest", "-q", "--junitxml=.fleet-workflow-results.xml")
_REMAINING = (
    "original_hub_command_nodejournal_receipt_artifact_chain",
    "trusted_source_materialization_and_shared_metadata",
    "disk_quota_and_resource_domain_ownership",
    "node_crash_recovery_and_trusted_reattachment",
    "production_sandbox_observation_provider",
)


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _write_report(path: Path, value: dict) -> None:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert len(payload) <= _MAX_RESULT
    # The exact per-case evidence file is deliberately retained across failure.
    path.write_bytes(payload)


@pytest.fixture
def live_probe(request):
    """An opt-in missing prerequisite is a failure, never a capability skip."""
    descriptor = os.environ.get("FLEET_DELEGATED_CGROUP_FD", "")
    assert descriptor.isascii() and descriptor.isdecimal(), "supply inherited FLEET_DELEGATED_CGROUP_FD"
    assert len(descriptor) <= 10 and str(int(descriptor)) == descriptor, "invalid delegated cgroup FD"
    parent_fd = int(descriptor)
    assert stat.S_ISDIR(os.fstat(parent_fd).st_mode), "delegated cgroup FD must refer to a directory"
    evidence = Path(os.environ.get("FLEET_LINUX_QUALIFICATION_EVIDENCE", ""))
    assert evidence.is_absolute() and not evidence.is_symlink() and evidence.is_dir(), "supply private existing evidence directory"
    evidence_stat = evidence.stat()
    assert evidence_stat.st_uid == os.getuid() and evidence_stat.st_mode & 0o077 == 0, "evidence directory must be owner-only"
    executable = os.environ.get("FLEET_BWRAP") or shutil.which("bwrap")
    assert executable and Path(executable).is_absolute(), "installed absolute bubblewrap is required"
    bwrap = Path(executable).resolve(strict=True)
    assert bwrap.is_file() and os.access(bwrap, os.X_OK), "bubblewrap must be executable"

    name = "fleet-qualification-" + uuid.uuid4().hex[:16]
    run_root = evidence / name
    run_root.mkdir(mode=0o700)
    source = run_root / "source"
    source.mkdir(mode=0o700)
    for directory in (".sandbox-home", ".sandbox-tmp", ".pytest_cache"):
        (source / directory).mkdir(mode=0o700)
    report = {
        "schema_version": 1,
        "case": request.node.name,
        "scope": "independent_linux_kernel_probes",
        "kernel": os.uname().release,
        "cgroup_name": name,
        "launcher_sha256": _digest(_LAUNCHER.read_bytes()),
        "bwrap_sha256": _digest(bwrap.read_bytes()),
        "python_sha256": _digest(Path(sys.executable).resolve().read_bytes()),
        "execution_authorized": False,
        "qualified": False,
        "remaining_release_evidence": _REMAINING,
        "probe_passed": False,
        "closure": "unknown",
    }
    report_path = run_root / "probe.json"
    _write_report(report_path, report)
    try:
        controller = LinuxCgroupController.open(parent_fd, name=name, limits=_LIMITS)
    except CgroupControllerError as error:
        # Original exceptions preserve any partially acquired controller/FD
        # authority. Do not delete or replace an uncertain cgroup by path.
        report["controller_error"] = error.code
        report["uncertain"] = error.uncertain
        _write_report(report_path, report)
        raise
    try:
        yield controller, source, run_root, bwrap, report
    finally:
        try:
            proof = controller.close()
            report["closure"] = "confirmed"
            report["closure_proof"] = {
                "scope_id": proof.scope_id,
                "parent_device": proof.parent_device,
                "parent_inode": proof.parent_inode,
                "child_device": proof.child_device,
                "child_inode": proof.child_inode,
                "events_digest": proof.events_digest,
                "processes_digest": proof.processes_digest,
            }
        finally:
            _write_report(report_path, report)


def _start_recipe(probe, content: str):
    controller, source, _, bwrap, report = probe
    payload = content.encode("utf-8")
    (source / "test_qualification_probe.py").write_bytes(payload)
    report["source_sha256"] = _digest(payload)
    return controller.spawn(
        (sys.executable, "-I", str(_LAUNCHER), "--fixed-test", "--bwrap", str(bwrap), "--", *_RECIPE),
        cwd=source,
        env={"PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin", "FLEET_TEST_SECRET": "synthetic-host-secret"},
    )


def _collect(process, report, *, timeout=30):
    # Only the fixed, synthetic probes in this module are ever passed to pytest.
    stdout, stderr = process.communicate(timeout=timeout)
    assert len(stdout) + len(stderr) <= _MAX_RESULT, "probe output exceeded evidence bound"
    report.update(returncode=process.returncode, stdout_sha256=_digest(stdout), stderr_sha256=_digest(stderr))
    return process.returncode


def _junit(source: Path, report: dict, *, failures: int) -> None:
    path = source / ".fleet-workflow-results.xml"
    assert path.is_file() and not path.is_symlink() and path.stat().st_size <= _MAX_RESULT
    payload = path.read_bytes()
    assert len(payload) <= _MAX_RESULT
    root = ElementTree.fromstring(payload)
    assert root.findall(".//testcase"), "fixed pytest did not execute a test"
    assert len(root.findall(".//failure")) == failures
    assert not root.findall(".//error") and not root.findall(".//skipped")
    report.update(junit_sha256=_digest(payload), junit_bytes=len(payload))


def test_live_fixed_recipe_namespace_network_source_and_scratch_boundary(live_probe):
    _, source, run_root, _, report = live_probe
    secret = run_root / "synthetic-host-secret"
    secret.write_text("synthetic-host-data", encoding="utf-8")
    sibling_write = run_root / "forbidden-sibling-write"
    (source / "host-link").symlink_to(secret)
    namespaces = {name: os.stat("/proc/self/ns/" + name).st_ino for name in ("user", "mnt", "pid", "net")}
    content = f'''import errno,os,resource,socket
from pathlib import Path
import pytest

def test_namespace_and_privilege():
    namespaces={namespaces!r}
    assert all(os.stat('/proc/self/ns/'+name).st_ino!=inode for name,inode in namespaces.items())
    status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    assert all(int(status[key],16)==0 for key in ('CapEff','CapPrm','CapBnd'))
    assert status['NoNewPrivs'].strip()=='1' and status['Seccomp'].strip()=='2'
    assert resource.getrlimit(resource.RLIMIT_NPROC)==(32,32)
    assert 'FLEET_TEST_SECRET' not in os.environ

@pytest.mark.parametrize('operation',['host-read','sibling-write','source-write','symlink-read','hardlink','loopback','external'])
def test_denied_access(operation):
    operations={{
        'host-read':lambda:Path({str(secret)!r}).read_bytes(),
        'sibling-write':lambda:Path({str(sibling_write)!r}).write_text('forbidden'),
        'source-write':lambda:Path(__file__).with_name('forbidden-source-write').write_text('forbidden'),
        'symlink-read':lambda:Path(__file__).with_name('host-link').read_bytes(),
        'hardlink':lambda:os.link({str(secret)!r},str(Path(os.environ['HOME'])/'host-hardlink')),
        'loopback':lambda:socket.create_connection(('127.0.0.1',9),timeout=0.1),
        'external':lambda:socket.create_connection(('192.0.2.1',9),timeout=0.1),
    }}
    with pytest.raises(OSError) as denied:
        operations[operation]()
    assert denied.value.errno in {{errno.EPERM,errno.EACCES,errno.EROFS,errno.ENOENT,errno.EXDEV}}

def test_private_writable_roots():
    for key in ('HOME','TMPDIR'):
        (Path(os.environ[key])/'allowed-scratch').write_text('synthetic')
'''
    process = _start_recipe(live_probe, content)
    assert _collect(process, report) == 0, "real Linux confinement probe failed; inspect retained bounded evidence"
    _junit(source, report, failures=0)
    assert secret.read_text(encoding="utf-8") == "synthetic-host-data"
    assert not sibling_write.exists() and not (source / "forbidden-source-write").exists()
    report["probe_passed"] = True


def test_live_failing_pytest_retains_failure_evidence(live_probe):
    _, source, _, _, report = live_probe
    process = _start_recipe(live_probe, "def test_failure():\n    assert 6 * 7 == 41\n")
    assert _collect(process, report) == 1
    _junit(source, report, failures=1)
    report["probe_passed"] = True


def test_live_cgroup_stop_owns_detached_descendant(live_probe):
    controller, source, _, _, report = live_probe
    child = "import time; time.sleep(60)"
    code = ("import subprocess,sys; p=subprocess.Popen([sys.executable,'-I','-c'," + repr(child) + "],"
            "start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); print(p.pid,flush=True)")
    process = controller.spawn((sys.executable, "-I", "-c", code), cwd=source, env={"PATH": "/usr/bin:/bin"})
    stdout, stderr = process.communicate(timeout=5)
    assert process.returncode == 0 and not stderr and stdout.strip().isdigit() and len(stdout) < 32
    descendant = int(stdout.strip())
    os.kill(descendant, 0)
    # Confirming an actually populated original domain must fail before stop.
    from fleet_core.process.linux_cgroup_controller import CgroupClosureUnconfirmed

    with pytest.raises(CgroupClosureUnconfirmed, match="cgroup_processes_remain"):
        controller.confirm_closed()
    controller.stop()
    proof = controller.confirm_closed()
    assert proof.scope_id == controller.scope_id
    report["probe_passed"] = True


@pytest.mark.parametrize("stop_reason", ("cancel", "timeout"))
def test_live_fixed_recipe_stop_proves_empty_original_domain(live_probe, stop_reason):
    controller, source, _, _, report = live_probe
    content = "import os,time\nfrom pathlib import Path\ndef test_wait():\n    (Path(os.environ['HOME'])/'started').write_text('yes')\n    time.sleep(60)\n"
    process = _start_recipe(live_probe, content)
    deadline = time.monotonic() + 10
    marker = source / ".sandbox-home/started"
    while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.is_file(), "fixed pytest did not enter the real namespace"
    if stop_reason == "timeout":
        with pytest.raises(subprocess.TimeoutExpired):
            process.communicate(timeout=0.1)
    controller.stop()
    proof = controller.confirm_closed()
    assert proof.scope_id == controller.scope_id
    assert _collect(process, report, timeout=5) != 0
    report.update(stop_reason=stop_reason, probe_passed=True)
