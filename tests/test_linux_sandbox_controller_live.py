"""Opt-in original retained-controller probes; never production gate authority."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
from dataclasses import replace
from xml.etree import ElementTree

import pytest

from fleet_core.process.linux_sandbox_controller import LinuxSandboxController, SandboxControllerError
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits
from tools.platform.workflow_sandbox_qualification import RetainedSandboxRoot

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("FLEET_LIVE_SANDBOX_TESTS") != "1",
    reason="requires authorized Linux Node and inherited delegated cgroup FD",
)


@pytest.fixture
def retained_probe(request):
    parent_fd = int(os.environ["FLEET_DELEGATED_CGROUP_FD"])
    evidence = Path(os.environ["FLEET_LINUX_QUALIFICATION_EVIDENCE"])
    info = evidence.stat()
    assert evidence.is_absolute() and not evidence.is_symlink() and stat.S_ISDIR(info.st_mode)
    assert info.st_uid == os.getuid() and info.st_mode & 0o077 == 0
    run = evidence / ("retained-" + os.urandom(8).hex())
    run.mkdir(mode=0o700)
    source = run / "source"
    source.mkdir(mode=0o700)
    (source / ".pytest_cache").mkdir(mode=0o700)
    (source / ".fleet-workflow-results.xml").write_bytes(b"")
    report = {"case": request.node.name, "qualified": False, "execution_authorized": False,
              "scope": "original_retained_controller", "closure": "unknown", "probe_passed": False}
    root = RetainedSandboxRoot(source, host_ref="isolated-linux", namespace_ref="qualification")
    controllers = []

    def acquire(content):
        (source / "test_probe.py").write_text(content, encoding="utf-8")
        report["source_sha256"] = hashlib.sha256(content.encode()).hexdigest()
        try:
            value = LinuxSandboxController.acquire(root, delegated_parent_fd=parent_fd,
                limits=DagFixedTestResourceLimits("linux", False, 512 * 1024 * 1024,
                    64 * 1024 * 1024, 64, 30, 30))
        except SandboxControllerError as error:
            if error.retained_controller is not None:
                controllers.append(error.retained_controller)
            raise
        controllers.append(value)
        report["scope_id"] = value.scope_id
        return value

    try:
        yield acquire, run, report
    finally:
        try:
            for controller in controllers:
                controller.stop()
                proof = controller.confirm_closed()
                report["closure"] = "confirmed"
                report["closure_facts"] = controller._snapshot(proof)
                controller.release()
                report["released"] = True
        finally:
            root._close()
            (run / "probe.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def test_live_retained_fixed_recipe_boundary(retained_probe):
    acquire, run, report = retained_probe
    secret = run / "host-secret"
    secret.write_text("synthetic", encoding="utf-8")
    content = f'''import os,socket,stat
from pathlib import Path
import pytest

def test_fixed_boundary():
    assert not Path('/proc').exists()
    assert stat.S_ISCHR(os.stat('/dev/null').st_mode)
    assert os.stat('/dev/null').st_rdev == os.makedev(1,3)
    with open('/dev/null','wb') as sink:
        assert sink.write(b'private probe') == 13
    with pytest.raises(OSError):
        Path({str(secret)!r}).read_bytes()
    with pytest.raises(OSError):
        Path(__file__).with_name('forbidden').write_bytes(b'x')
    with pytest.raises(OSError):
        socket.socket()
    for key in ('HOME','TMPDIR'):
        directory=Path(os.environ[key])
        (directory/'allowed').write_text('yes')
        fs=os.statvfs(directory)
        assert fs.f_blocks*fs.f_frsize == 4*1024*1024
'''
    controller = acquire(content)
    result = controller.execute()
    assert result.returncode == 0, result.stderr
    parsed = ElementTree.fromstring(result.junit)
    assert len(parsed.findall(".//testcase")) == 1
    assert not parsed.findall(".//failure") and not parsed.findall(".//error")
    (run / "inner-results.xml").write_bytes(result.junit)
    report.update(probe_passed=True, returncode=result.returncode,
                  junit_sha256=hashlib.sha256(result.junit).hexdigest())


def test_live_retained_failed_recipe_evidence(retained_probe):
    acquire, run, report = retained_probe
    controller = acquire("def test_failure():\n    assert 6 * 7 == 41\n")
    result = controller.execute()
    assert result.returncode == 1
    parsed = ElementTree.fromstring(result.junit)
    assert len(parsed.findall(".//failure")) == 1
    assert not parsed.findall(".//error") and not parsed.findall(".//skipped")
    (run / "inner-results.xml").write_bytes(result.junit)
    report.update(probe_passed=True, returncode=result.returncode,
                  junit_sha256=hashlib.sha256(result.junit).hexdigest())


@pytest.mark.parametrize("reason", ["cancel", "timeout"])
def test_live_retained_stopped_execution(retained_probe, reason):
    acquire, _run, report = retained_probe
    controller = acquire("import os,time,subprocess,sys\nfrom pathlib import Path\ndef test_wait():\n"
        "    subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(60)'],"
        "start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
        "    (Path(os.environ['HOME'])/'started').write_text('yes')\n    time.sleep(60)\n")
    errors = []

    def execute():
        try:
            controller.execute()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        started = False
        while worker.is_alive() and time.monotonic() < deadline:
            try:
                fd = controller._open_keeper_path("/fleet/home/started", directory=False)
                try:
                    started = os.read(fd, 3) == b"yes"
                finally:
                    os.close(fd)
            except FileNotFoundError:
                pass
            if started:
                break
            time.sleep(0.01)
        assert started, "fixed recipe did not enter the retained sandbox"
        assert len(controller._read_cgroup_control("cgroup.procs").split()) >= 4
        if reason == "timeout":
            deadline = time.monotonic() + 0.1
            while time.monotonic() < deadline:
                assert worker.is_alive()
                time.sleep(0.01)
        controller.request_stop(reason)
        worker.join(5)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], SandboxControllerError)
        proof = controller.confirm_stopped_execution()
        controller.validate_stopped_execution(proof)
        assert proof.reason == reason and proof.scope_id == controller.scope_id
        assert proof.closure is controller.confirm_closed()
        with pytest.raises(SandboxControllerError):
            controller.validate_stopped_execution(replace(proof))
        report.update(probe_passed=True, stop_reason=reason, stopped_scope_id=proof.scope_id)
    finally:
        controller.stop()
        worker.join(5)
        assert not worker.is_alive()
