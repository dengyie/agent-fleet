from pathlib import Path
import shlex
import sys
import xml.etree.ElementTree as ET

import pytest

from tools.testing import linux_live_acceptance as live


def test_ci_portable_prefix_accepts_exact_home_and_rejects_escape(tmp_path, monkeypatch):
    workflow = (live.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    command = next(line for line in workflow.splitlines() if "assert prefix == base" in line)
    code = shlex.split(command)[-1]
    prefix = tmp_path.resolve() / "private-python"
    monkeypatch.setenv("PYTHONHOME", str(prefix))
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", str(prefix / "bin/python3"))
    exec(code, {})
    monkeypatch.setattr(sys, "base_prefix", "/opt/hostedtoolcache/Python")
    with pytest.raises(AssertionError):
        exec(code, {})
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", str(prefix.parent / "foreign/bin/python3"))
    with pytest.raises(AssertionError):
        exec(code, {})


def _junit(path: Path, names):
    root = ET.Element("testsuite", tests=str(len(names)), failures="0", errors="0", skipped="0")
    for name in names:
        ET.SubElement(root, "testcase", name=name)
    path.write_bytes(ET.tostring(root))


def test_validate_junit_requires_exact_ten_cases(tmp_path):
    path = tmp_path / "results.xml"
    _junit(path, sorted(live.EXPECTED_CASES))
    assert live._validate_junit(path)["tests"] == 10


@pytest.mark.parametrize("kind", ["skipped", "failure", "error"])
def test_validate_junit_rejects_nonpassing_cases(tmp_path, kind):
    path = tmp_path / "results.xml"
    root = ET.Element("testsuite", tests="10", failures="0", errors="0", skipped="0")
    for name in sorted(live.EXPECTED_CASES):
        case = ET.SubElement(root, "testcase", name=name)
        if name == sorted(live.EXPECTED_CASES)[0]:
            ET.SubElement(case, kind)
    path.write_bytes(ET.tostring(root))
    with pytest.raises(live.AcceptanceError, match="junit_nonpassing_case"):
        live._validate_junit(path)


def test_validate_report_binds_revision_and_junit_digest(tmp_path):
    junit = tmp_path / "pytest-results.xml"
    _junit(junit, sorted(live.EXPECTED_CASES))
    digest = live._validate_junit(junit)["sha256"]
    report = tmp_path / "linux-live-acceptance.json"
    report.write_text(__import__("json").dumps({
        "schema_version": 1, "qualified": False, "junit": str(junit),
        "junit_sha256": digest, "case_count": 10, "revision": "a" * 40,
    }), encoding="utf-8")
    assert live._validate_report(report, expected_revision="a" * 40)["case_count"] == 10
